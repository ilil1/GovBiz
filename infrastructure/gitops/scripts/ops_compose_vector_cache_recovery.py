"""Guarded recovery of staged retired vector cache; never restarts services."""

import hashlib
import os
import re
from pathlib import Path

import ops_compose_cleanup_runner as cleanup
import ops_compose_external_backup_handoff as external
import ops_compose_maintenance_capture as capture
import ops_compose_maintenance_key as keys
import ops_compose_maintenance_operation as operation
import ops_compose_maintenance_quiesce as quiet
import ops_compose_maintenance_recovery as recovery
import ops_compose_maintenance_restore as restore
import ops_compose_release_journal as release
import ops_compose_upgrade_helper as helper
import ops_compose_vector_cache_journal as journal
import ops_compose_vector_cache_runner as vector
import ops_compose_vector_cache_volume as cache_volume

CACHE_RECOVERY_CLI_VERIFIED = False


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        while chunk := source.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def _paths(journal_path, external_dir, external_key_dir):
    path = Path(journal_path)
    if not str(path).endswith(".recovery"):
        raise ValueError("Unexpected maintenance recovery journal")
    output = Path(str(path)[: -len(".recovery")])
    return output, Path(external_dir) / "external.snapshot", Path(external_key_dir) / "external.key"


def restore_cache(*, journal_path, key_file, external_dir, external_key_dir, volume_proof, image):
    """Restore staged cache after proving the locked maintenance window and backups.

    This operation never resumes services, alters the maintenance journal or
    repairs a partially applied DB migration. Any uncertainty remains blocked.
    """
    if not all(
        (
            CACHE_RECOVERY_CLI_VERIFIED,
            operation.SYNC_RECOVERY_VERIFIED,
            vector.VECTOR_HELPER_VERIFIED,
            journal.VECTOR_JOURNAL_VERIFIED,
            cache_volume.VOLUME_PREPARATION_VERIFIED,
        )
    ):
        raise ValueError("Cache recovery remains disabled until independently verified")
    if not isinstance(image, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise ValueError("An immutable recovery image is required")
    output, external_archive, external_key_file = _paths(
        journal_path, external_dir, external_key_dir
    )
    key_file = Path(key_file)
    key = keys.read_private_key(key_file)
    external._wsl_external_directories(external_dir, external_key_dir, output, key_file)
    with recovery.journal_lock(journal_path):
        release.guard_original_recovery(output)
        record, journal_identity = recovery.read_journal(journal_path, key)
        state = journal._load(output, key)
        if os.path.lexists(str(output) + ".vector-outcome"):
            raise ValueError("Vector cache already has a recorded outcome")
        ids = record["identities"]
        source = quiet.inspect_source(
            record["project"], ids, record["results_volume"], record["prefect_volume"]
        )
        if recovery.fingerprints(source) != record["fingerprints"]:
            raise ValueError("Source volume identities differ from maintenance journal")
        if any(source[name]["State"]["Running"] for name in quiet.WRITER_SERVICES):
            raise ValueError("All original writers must remain stopped")
        query = capture.mysql_query(ids["ops-mysql"], "govbiz_ops_llmops")
        recovery.recovery_plan(record, source, query)
        if recovery._gate_state(query)["accepting"] != 0:
            raise ValueError("Admission must remain paused")
        quiet.check_quiet(query)
        cache_volume.verify_identity(
            volume_proof,
            key_file,
            volume=state["volume"],
            owner=state["owner"],
            expected_image=image,
        )
        vector._volume(state["volume"], state["owner"], record["results_volume"])
        for suffix in (
            "",
            ".vector-stage",
            ".cleanup-preview",
            ".cleanup-apply",
            ".precommit-inspect",
            ".runtime-inspect",
            ".cutover-inspect",
        ):
            helper.require_finished_for_recovery(str(output) + suffix, key, query, ids["ops-mysql"])
        stage_intent = Path(str(output) + ".vector-stage.migration-intent")
        if stage_intent.exists():
            intent = helper._read(stage_intent, key)
            if not isinstance(intent, dict) or intent.get("image") != image:
                raise ValueError("Vector stage helper image differs")
        external_key = keys.read_private_key(external_key_file)
        if external_key != key:
            raise ValueError("External recovery key differs")
        host_free = capture.host_c_free_bytes()
        restore._private_archive(output, key_file, host_free)
        restore._private_archive(external_archive, external_key_file, host_free)
        with (
            cleanup._pinned_archive(output) as check_original,
            cleanup._pinned_archive(external_archive) as check_external,
        ):
            if (
                _sha256(output) != state["archive_sha256"]
                or _sha256(external_archive) != state["archive_sha256"]
            ):
                raise ValueError("Authenticated recovery backup differs")
            for archive, secret in ((output, key), (external_archive, external_key)):
                result = restore.verify_archive(
                    archive,
                    secret,
                    source["ops-mysql"]["Image"],
                    source["prefect"]["Image"],
                    include_vector_cache_evidence=True,
                )
                if (
                    result.get("status") != "VERIFIED"
                    or result.get("vector_cache_evidence") != state["evidence"]
                ):
                    raise ValueError("Recovery backup content differs")
                check_original()
                check_external()
            repeated, repeated_identity = recovery.read_journal(journal_path, key)
            if repeated != record or repeated_identity != journal_identity:
                raise ValueError("Maintenance journal changed")
            release.guard_original_recovery(output)
            if (
                keys.read_private_key(key_file) != key
                or keys.read_private_key(external_key_file) != external_key
            ):
                raise ValueError("Recovery key changed")
            cache_volume.verify_identity(
                volume_proof,
                key_file,
                volume=state["volume"],
                owner=state["owner"],
                expected_image=image,
            )
            result = vector.restore_in_helper(
                output=output,
                key=key,
                image=image,
                mysql=ids["ops-mysql"],
                results_volume=record["results_volume"],
                query=query,
                project=record["project"],
                identities=ids,
                prefect_volume=record["prefect_volume"],
                source=source,
            )
            check_original()
            check_external()
            repeated, repeated_identity = recovery.read_journal(journal_path, key)
            if repeated != record or repeated_identity != journal_identity:
                raise ValueError("Maintenance journal changed")
        return {"status": "CACHE_RESTORED", "services_restarted": False}


def main():
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--external-backup-dir", type=Path, required=True)
    parser.add_argument("--external-key-dir", type=Path, required=True)
    parser.add_argument("--volume-proof", type=Path, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if not args.apply:
        print(json.dumps({"status": "DISABLED_PREVIEW", "restores_cache": False}))
        return
    try:
        result = restore_cache(
            journal_path=args.journal,
            key_file=args.key_file,
            external_dir=args.external_backup_dir,
            external_key_dir=args.external_key_dir,
            volume_proof=args.volume_proof,
            image=args.image,
        )
        print(json.dumps(result, sort_keys=True))
    except (ValueError, OSError, KeyboardInterrupt):
        parser.exit(1, "Cache recovery did not complete; keep writers stopped.\n")


if __name__ == "__main__":
    main()
