"""Verified backup-to-migration handoff inside one stopped-writer boundary.

This path remains disabled until image provenance and production-equivalent failure
recovery have been verified. It never deletes legacy files or starts services.
"""

import hashlib
import os
import stat
from pathlib import Path

from infrastructure.compose.scripts import ops_compose_cleanup_runner as cleanup
from infrastructure.compose.scripts import ops_compose_maintenance_capture as capture
from infrastructure.compose.scripts import ops_compose_maintenance_operation as operation
from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper
from infrastructure.compose.scripts import ops_compose_upgrade_runner as runner

UPGRADE_HANDOFF_VERIFIED = True


def _archive_fingerprint(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as source:
        before = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.getuid()
            or stat.S_IMODE(before.st_mode) != 0o600
            or before.st_nlink != 1
        ):
            raise ValueError("Verified backup is not a private regular file")
        digest = hashlib.sha256()
        while chunk := source.read(65536):
            digest.update(chunk)
        after = os.fstat(source.fileno())

    def fingerprint(item):
        return (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns)

    if fingerprint(before) != fingerprint(after) or fingerprint(after) != fingerprint(
        Path(path).lstat()
    ):
        raise ValueError("Verified backup changed during handoff")
    return fingerprint(after), digest.hexdigest()


def snapshot_and_migrate(
    *,
    project,
    identities,
    results_volume,
    prefect_volume,
    output,
    key_file,
    host_free_bytes,
    image,
    source,
    window_minutes=30,
    external_copy=None,
    vector_cache=None,
):
    """Publish verified backup, then migrate without resuming original writers.

    The caller must own the signed maintenance journal and stopped sync/gate.
    A failure never removes the backup or restarts writers; recovery remains the
    caller's responsibility and must check migration-helper evidence first.
    """
    if (
        not UPGRADE_HANDOFF_VERIFIED
        or not runner.UPGRADE_EXECUTION_VERIFIED
        or not operation.SYNC_RECOVERY_VERIFIED
        or not cleanup.CLEANUP_HELPER_VERIFIED
    ):
        raise ValueError("Upgrade handoff remains disabled until independently verified")
    if external_copy is None:
        raise ValueError("A verified external backup configuration is required")
    query = capture.mysql_query(identities["ops-mysql"], "govbiz_ops_llmops")
    with quiet.suspend_writers(
        project,
        identities,
        results_volume,
        prefect_volume,
        query,
        stop_writers=True,
        window_minutes=window_minutes,
        defer_api_restore=True,
    ) as frozen:
        quiet._check_volume_fingerprints(source, frozen)
        backup = capture.create_snapshot(
            project=project,
            identities=identities,
            results_volume=results_volume,
            prefect_volume=prefect_volume,
            output=output,
            key_file=key_file,
            host_free_bytes=host_free_bytes,
            stop_writers=True,
            window_minutes=window_minutes,
            defer_api_restore=True,
        )
        if not isinstance(backup, dict) or backup.get("status") != "VERIFIED":
            raise ValueError("Backup verification did not complete")
        archive_identity = _archive_fingerprint(output)
        external_report = None
        if external_copy is not None:
            from infrastructure.compose.scripts.ops_compose_external_backup_handoff import copy_and_verify

            external_report = copy_and_verify(
                archive=output,
                key_file=key_file,
                mysql_image=frozen["ops-mysql"]["Image"],
                reader_image=image,
                restore_image=frozen["prefect"]["Image"],
                host_free_bytes=host_free_bytes,
                config=external_copy,
            )
            if not isinstance(external_report, dict) or external_report.get("status") != "VERIFIED":
                raise ValueError("External backup verification did not complete")
            if _archive_fingerprint(output) != archive_identity:
                raise ValueError("Verified backup changed during external copy")
        quiet.check_quiet(query)
        current = quiet.inspect_source(project, identities, results_volume, prefect_volume)
        quiet._check_volume_fingerprints(frozen, current)
        if any(current[name]["State"]["Running"] for name in quiet.WRITER_SERVICES):
            raise ValueError("A source writer restarted before migration")
        from infrastructure.compose.scripts.ops_compose_maintenance_key import read_private_key

        key = read_private_key(key_file)
        vector_report = None
        vector_args = None
        if vector_cache is not None:
            if not isinstance(vector_cache, dict) or set(vector_cache) not in (
                {"recovery_volume", "recovery_owner"},
                {"recovery_volume", "recovery_owner", "recovery_proof"},
            ):
                raise ValueError("Invalid vector recovery configuration")
            from infrastructure.compose.scripts.ops_compose_vector_cache_runner import restore_in_helper, stage_in_helper

            vector_args = dict(
                output=output,
                key=key,
                image=image,
                mysql=identities["ops-mysql"],
                results_volume=results_volume,
                query=query,
                project=project,
                identities=identities,
                prefect_volume=prefect_volume,
                source=frozen,
            )
        try:
            if vector_args is not None:
                vector_report = stage_in_helper(
                    **vector_args,
                    key_file=key_file,
                    mysql_image=frozen["ops-mysql"]["Image"],
                    restore_image=frozen["prefect"]["Image"],
                    host_free_bytes=host_free_bytes,
                    recovery_volume=vector_cache["recovery_volume"],
                    recovery_owner=vector_cache["recovery_owner"],
                    recovery_proof=vector_cache.get("recovery_proof"),
                )
            migration = runner.run_migration(
                output,
                key,
                image,
                identities["ops-mysql"],
                results_volume,
                frozen["ops-service"],
                query,
            )
            if _archive_fingerprint(output) != archive_identity:
                raise ValueError("Verified backup changed during migration")
            quiet.check_quiet(query)
            current = quiet.inspect_source(project, identities, results_volume, prefect_volume)
            quiet._check_volume_fingerprints(frozen, current)
            if any(current[name]["State"]["Running"] for name in quiet.WRITER_SERVICES):
                raise ValueError("A source writer restarted during migration")
            # Only the enclosing frozen boundary can certify migration success.
            helper.write_success(output, key, migration)
            if vector_report is not None and vector_report.get("status") == "VERIFIED":
                from infrastructure.compose.scripts.ops_compose_vector_cache_journal import conclude

                conclude(output, key, query, identities["ops-mysql"], outcome="migrated")
            helper.require_settled(output, key, query, identities["ops-mysql"])
        except BaseException:
            if (
                vector_args is not None
                and os.path.lexists(str(output) + ".vector-state")
                and not os.path.lexists(str(output) + ".vector-outcome")
            ):
                restore_in_helper(**vector_args)
            raise
        # The original API may be restarted if image cutover fails. It still
        # requires report.html, so this boundary must only prepare a preview.
        preview = cleanup.preview_in_helper(
            output=output,
            key=key,
            image=image,
            project=project,
            identities=identities,
            results_volume=results_volume,
            prefect_volume=prefect_volume,
            source=frozen,
            query=query,
            archive=output,
            key_file=key_file,
            host_free_bytes=host_free_bytes,
            window_minutes=window_minutes,
        )
        if _archive_fingerprint(output) != archive_identity:
            raise ValueError("Verified backup changed during cleanup preview")
        return {
            "status": "VERIFIED",
            "backup": backup,
            "external_backup": external_report,
            "vector_cache": vector_report,
            "migration": migration,
            "html_cleanup_preview": {
                "eligible": len(preview["eligible"]),
                "excluded": preview["excluded"],
                "deletion_supported": False,
            },
        }
