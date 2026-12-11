"""Explicit, versioned admission wrapper for Compose maintenance snapshots.

Preview is read-only. Apply is opt-in and never edits schedules or reservations.
On uncertain admission state or a concurrent operator change, it fails closed
and leaves the scheduler stopped for manual inspection.
"""

import json
import os
import re
import signal
import threading
from functools import wraps
from pathlib import Path
from uuid import UUID, uuid4

import ops_compose_maintenance_capture as capture
import ops_compose_maintenance_quiesce as quiet
import ops_compose_maintenance_schedule as schedule

storage = quiet.storage
# Remain fail-closed until scheduler/gate concurrency and full capture are verified.
SYNC_RECOVERY_VERIFIED = True
ACTOR = "maintenance-backup"
PAUSE_REASON = "평가 결과 백업을 위한 임시 접수 중지"
RESUME_REASON = "평가 결과 백업 종료 후 접수 상태 복원"


def admission_status(api):
    raw = storage.run(
        [
            "docker",
            "exec",
            api,
            "python",
            "manage.py",
            "evaluation_admission",
            "status",
        ],
        timeout=30,
    )
    result = json.loads(raw)
    if (
        not isinstance(result, dict)
        or type(result.get("accepting")) is not bool
        or type(result.get("version")) is not int
        or result["version"] < 0
    ):
        raise ValueError("Cannot determine admission status")
    return result


def change_admission(api, query, *, accepting, expected_version, request_id):
    """Retry the same UUID after response loss; confirm current state and audit."""
    identity = UUID(str(request_id))
    action = "resume" if accepting else "pause"
    reason = RESUME_REASON if accepting else PAUSE_REASON
    command = [
        "docker",
        "exec",
        api,
        "python",
        "manage.py",
        "evaluation_admission",
        action,
        "--expected-version",
        str(expected_version),
        "--request-id",
        str(identity),
        "--actor",
        ACTOR,
        "--reason",
        reason,
    ]
    for _ in range(2):
        try:
            storage.run(command, timeout=30)
            break
        except ValueError:
            pass
    # Never assume a lost response means either success or failure.
    raw = query(
        "SELECT JSON_OBJECT('version', version, 'previous', previous_accepting, "
        "'accepting', accepting, 'actor', actor, 'reason', reason) "
        "FROM evaluations_evaluationadmissionchange "
        f"WHERE request_id='{identity.hex}';"
    )
    if not raw or "\n" in raw:
        raise ValueError("Admission change could not be confirmed")
    change = json.loads(raw)
    status = admission_status(api)
    if (
        change
        != {
            "version": expected_version + 1,
            "previous": int(not accepting),
            "accepting": int(accepting),
            "actor": ACTOR,
            "reason": reason,
        }
        or status["version"] != expected_version + 1
        or status["accepting"] is not accepting
    ):
        raise ValueError("Admission change conflicts with current state")
    return status


def require_no_active(query):
    checks = (
        "SELECT COUNT(*) FROM evaluations_evaluationrun WHERE status NOT IN "
        "('COMPLETED','FAILED','CANCELLED','CRASHED','RESULT_ERROR');",
        "SELECT COUNT(*) FROM information_schema.EVENTS "
        "WHERE EVENT_SCHEMA=DATABASE() AND STATUS='ENABLED';",
    )
    if any(query(statement) != "0" for statement in checks):
        raise ValueError("Active evaluations or database events prevent maintenance")


def preview(*, project, identities, results_volume, prefect_volume, window_minutes=30):
    source = quiet.inspect_source(project, identities, results_volume, prefect_volume)
    if not source["ops-service"]["State"]["Running"]:
        raise ValueError("The pinned Ops API must be running")
    query = capture.mysql_query(identities["ops-mysql"], "govbiz_ops_llmops")
    status = admission_status(identities["ops-service"])
    require_no_active(query)
    schedule.guard_window(query, minutes=window_minutes)
    return {
        "status": "READY",
        "admission_accepting": status["accepting"],
        "admission_version": status["version"],
        "sync_running": source["ops-sync"]["State"]["Running"],
        "window_minutes": window_minutes,
    }


def restore_on_sigterm(function):
    """Run finally blocks on SIGTERM; SIGKILL and host loss require a runbook."""

    @wraps(function)
    def wrapped(*args, **kwargs):
        if os.name != "posix" or threading.current_thread() is not threading.main_thread():
            raise ValueError("Maintenance must run on the POSIX main thread")
        previous = signal.getsignal(signal.SIGTERM)
        if previous != signal.SIG_DFL:
            raise ValueError("SIGTERM handling is already in use")

        def stop(_signum, _frame):
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            raise InterruptedError("Maintenance was terminated")

        signal.signal(signal.SIGTERM, stop)
        try:
            return function(*args, **kwargs)
        finally:
            signal.signal(signal.SIGTERM, previous)

    return wrapped


def exclusive_apply(function):
    """Keep apply and recovery from acting on the same journal concurrently."""

    @wraps(function)
    def wrapped(*args, **kwargs):
        if not kwargs.get("stop_and_pause"):
            raise ValueError("Explicit scheduler stop and admission pause are required")
        if not SYNC_RECOVERY_VERIFIED:
            raise ValueError("Maintenance apply is disabled until scheduler recovery is verified")
        _check_cleanup_options(
            kwargs.get("cleanup_image"),
            kwargs.get("cleanup_archive"),
            kwargs.get("cutover_proof"),
            kwargs.get("upgrade_image"),
        )
        if kwargs.get("upgrade_image") is not None:
            from ops_compose_cleanup_runner import CLEANUP_HELPER_VERIFIED
            from ops_compose_upgrade_handoff import UPGRADE_HANDOFF_VERIFIED
            from ops_compose_upgrade_runner import UPGRADE_EXECUTION_VERIFIED

            if (
                not UPGRADE_HANDOFF_VERIFIED
                or not UPGRADE_EXECUTION_VERIFIED
                or not CLEANUP_HELPER_VERIFIED
            ):
                raise ValueError("Upgrade handoff remains disabled until independently verified")
        if kwargs.get("web_plan") is not None:
            if kwargs.get("release_plan") is None:
                raise ValueError("Web cutover requires a verified Ops release plan")
            from ops_compose_web_switch import preflight as web_preflight

            web_preflight(**kwargs["web_plan"])
        if kwargs.get("release_plan") is not None:
            if kwargs.get("upgrade_image") is None:
                raise ValueError("A release plan requires an upgrade image")
            from ops_compose_release_switch import preflight as release_preflight

            source = quiet.inspect_source(
                kwargs["project"],
                kwargs["identities"],
                kwargs["results_volume"],
                kwargs["prefect_volume"],
            )
            release_preflight(
                kwargs["project"],
                kwargs["identities"],
                source,
                kwargs["release_plan"],
                kwargs["upgrade_image"],
            )
        _check_upgrade_storage(
            kwargs.get("upgrade_image"),
            kwargs.get("external_copy"),
            kwargs.get("vector_cache"),
            kwargs.get("output"),
            kwargs.get("key_file"),
            kwargs.get("results_volume"),
        )
        from ops_compose_maintenance_key import read_private_key
        from ops_compose_maintenance_recovery import journal_lock

        read_private_key(kwargs["key_file"])
        with journal_lock(str(kwargs["output"]) + ".recovery"):
            return function(*args, **kwargs)

    return wrapped


def _check_upgrade_storage(image, external_copy, vector_cache, output, key_file, results_volume):
    """Reject missing external backup and unowned cache storage before pausing writers."""
    if image is None:
        if external_copy is not None or vector_cache is not None:
            raise ValueError("External and vector storage require an upgrade image")
        return
    if not isinstance(external_copy, dict) or set(external_copy) != {"archive_dir", "key_dir"}:
        raise ValueError("Native WSL external backup and separate key directories are required")
    if not isinstance(vector_cache, dict) or set(vector_cache) != {
        "recovery_volume",
        "recovery_owner",
        "recovery_proof",
    }:
        raise ValueError("An owned cache recovery volume is required")
    from ops_compose_external_backup import EXTERNAL_COPY_VERIFIED
    from ops_compose_external_backup_docker import DOCKER_EXTERNAL_COPY_VERIFIED
    from ops_compose_external_backup_handoff import (
        EXTERNAL_HANDOFF_VERIFIED,
        _wsl_external_directories,
    )
    from ops_compose_vector_cache_journal import VECTOR_JOURNAL_VERIFIED
    from ops_compose_vector_cache_runner import VECTOR_HELPER_VERIFIED, _volume
    from ops_compose_vector_cache_volume import VOLUME_PREPARATION_VERIFIED, verify_ready

    if not all(
        (
            EXTERNAL_COPY_VERIFIED,
            DOCKER_EXTERNAL_COPY_VERIFIED,
            EXTERNAL_HANDOFF_VERIFIED,
            VECTOR_JOURNAL_VERIFIED,
            VECTOR_HELPER_VERIFIED,
            VOLUME_PREPARATION_VERIFIED,
        )
    ):
        raise ValueError("Upgrade backup and cache guards remain disabled")
    _wsl_external_directories(
        external_copy["archive_dir"], external_copy["key_dir"], Path(output), Path(key_file)
    )
    verify_ready(
        vector_cache["recovery_proof"],
        key_file,
        volume=vector_cache["recovery_volume"],
        owner=vector_cache["recovery_owner"],
        expected_image=image,
    )
    _volume(vector_cache["recovery_volume"], vector_cache["recovery_owner"], results_volume)


def _check_cleanup_options(image, archive, proof, upgrade_image):
    if image is None and archive is None and proof is None:
        return
    if (
        not isinstance(image, str)
        or not re.fullmatch(r"sha256:[a-f0-9]{64}", image)
        or archive is None
        or proof is None
        or upgrade_image is not None
    ):
        raise ValueError("Cleanup requires a pinned image, backup and cutover proof")
    from ops_compose_cleanup_runner import CLEANUP_HELPER_VERIFIED
    from ops_compose_html_cleanup import HTML_CLEANUP_VERIFIED

    if not CLEANUP_HELPER_VERIFIED or not HTML_CLEANUP_VERIFIED:
        raise ValueError("HTML cleanup remains disabled until independently verified")
    try:
        from ops_compose_cutover_proof import CUTOVER_PROOF_VERIFIED, verify_cutover
        from ops_compose_release_commit import COMMITTED_CUTOVER_VERIFIED
        from ops_compose_release_runtime import RUNTIME_EVIDENCE_VERIFIED, _record_stopped_locked
    except ImportError:
        raise ValueError("Image cutover verification is not available") from None
    if (
        not CUTOVER_PROOF_VERIFIED
        or not COMMITTED_CUTOVER_VERIFIED
        or not RUNTIME_EVIDENCE_VERIFIED
        or not callable(verify_cutover)
        or not callable(_record_stopped_locked)
    ):
        raise ValueError("Image cutover verification is not available")


@restore_on_sigterm
@exclusive_apply
def apply(
    *,
    project,
    identities,
    results_volume,
    prefect_volume,
    output,
    key_file,
    host_free_bytes,
    window_minutes=30,
    stop_and_pause=False,
    upgrade_image=None,
    release_plan=None,
    web_plan=None,
    cleanup_image=None,
    cleanup_archive=None,
    cutover_proof=None,
    external_copy=None,
    vector_cache=None,
):
    if not stop_and_pause:
        raise ValueError("Explicit scheduler stop and admission pause are required")
    if not SYNC_RECOVERY_VERIFIED:
        raise ValueError("Maintenance apply is disabled until scheduler recovery is verified")
    _check_cleanup_options(cleanup_image, cleanup_archive, cutover_proof, upgrade_image)
    _check_upgrade_storage(
        upgrade_image, external_copy, vector_cache, output, key_file, results_volume
    )
    if upgrade_image is not None:
        from ops_compose_cleanup_runner import CLEANUP_HELPER_VERIFIED
        from ops_compose_upgrade_handoff import UPGRADE_HANDOFF_VERIFIED
        from ops_compose_upgrade_runner import UPGRADE_EXECUTION_VERIFIED

        if (
            not UPGRADE_HANDOFF_VERIFIED
            or not UPGRADE_EXECUTION_VERIFIED
            or not CLEANUP_HELPER_VERIFIED
        ):
            raise ValueError("Upgrade handoff remains disabled until independently verified")
        if not isinstance(upgrade_image, str) or not re.fullmatch(
            r"sha256:[a-f0-9]{64}", upgrade_image
        ):
            raise ValueError("An immutable Ops image identity is required")
    # Fail before stopping anything on invalid private paths or obviously low space.
    from pathlib import Path

    import ops_compose_maintenance_key as keys
    import ops_compose_maintenance_space as space

    key = keys.read_private_key(key_file)
    space.check_destination(
        Path(output).parent,
        key_file,
        output,
        host_free_bytes=host_free_bytes,
        required_free_bytes=space.HEADROOM,
    )
    initial = preview(
        project=project,
        identities=identities,
        results_volume=results_volume,
        prefect_volume=prefect_volume,
        window_minutes=window_minutes,
    )
    if not initial["sync_running"]:
        raise ValueError("Originally stopped sync requires manual maintenance")
    query = capture.mysql_query(identities["ops-mysql"], "govbiz_ops_llmops")
    sync = identities["ops-sync"]
    api = identities["ops-service"]
    stopped_sync = False
    pause_id = uuid4()
    resume_id = uuid4()
    import ops_compose_maintenance_recovery as recovery
    from ops_compose_maintenance_api_last import _code_matches

    source = quiet.inspect_source(project, identities, results_volume, prefect_volume)
    if upgrade_image is not None:
        from ops_compose_maintenance_restore import _image

        _image(upgrade_image)
        if upgrade_image == source["ops-service"]["Image"]:
            raise ValueError("Upgrade image must differ from the running Ops image")
    if not _code_matches(source["ops-service"], source["ops-sync"]):
        raise ValueError("Pinned API and sync code or DB configuration differ")
    current = admission_status(api)
    if (
        current["accepting"] != initial["admission_accepting"]
        or current["version"] != initial["admission_version"]
        or source["ops-sync"]["State"]["Running"] != initial["sync_running"]
    ):
        raise ValueError("Maintenance source changed before journal creation")
    journal = Path(str(output) + ".recovery")
    record = {
        "version": 1,
        "project": project,
        "identities": identities,
        "results_volume": results_volume,
        "prefect_volume": prefect_volume,
        "running": {name: source[name]["State"]["Running"] for name in quiet.WRITER_SERVICES},
        "fingerprints": recovery.fingerprints(source),
        "accepting": initial["admission_accepting"],
        "admission_version": initial["admission_version"],
        "pause_id": str(pause_id),
        "resume_id": str(resume_id),
        "window_minutes": window_minutes,
    }
    mask = {signal.SIGINT, signal.SIGTERM, signal.SIGUSR1, signal.SIGALRM}
    old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, mask)
    try:
        journal_identity = recovery.write_journal(journal, key, record)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
    pause_attempted = False
    new_writers_restored = False
    old_writers_restored = False
    switch_result = None
    try:
        if initial["sync_running"]:
            item = storage.inspect(sync)
            if item["Id"] != sync or not item["State"]["Running"]:
                raise ValueError("Pinned scheduler identity changed")
            # Record before stop: a timeout can still have stopped the service.
            stopped_sync = True
            storage.run(["docker", "stop", "--time", "30", sync], timeout=45)
        if initial["admission_accepting"]:
            pause_attempted = True
            change_admission(
                api,
                query,
                accepting=False,
                expected_version=initial["admission_version"],
                request_id=pause_id,
            )
        quiet.check_quiet(query)
        schedule.guard_window(query, minutes=window_minutes)
        if cleanup_image is not None:
            from ops_compose_postcutover_cleanup import run_frozen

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
                return run_frozen(
                    output=output,
                    key=key,
                    image=cleanup_image,
                    project=project,
                    identities=identities,
                    results_volume=results_volume,
                    prefect_volume=prefect_volume,
                    source=frozen,
                    query=query,
                    archive=cleanup_archive,
                    key_file=key_file,
                    host_free_bytes=host_free_bytes,
                    cutover_proof=cutover_proof,
                    window_minutes=window_minutes,
                )
        if upgrade_image is not None:
            from ops_compose_upgrade_handoff import snapshot_and_migrate

            handoff = snapshot_and_migrate(
                project=project,
                identities=identities,
                results_volume=results_volume,
                prefect_volume=prefect_volume,
                output=output,
                key_file=key_file,
                host_free_bytes=host_free_bytes,
                image=upgrade_image,
                source=source,
                window_minutes=window_minutes,
                external_copy=external_copy,
                vector_cache=vector_cache,
            )
            if release_plan is None:
                return handoff
            from ops_compose_release_switch import switch_locked

            frozen = quiet.inspect_source(project, identities, results_volume, prefect_volume)
            switch_result = switch_locked(
                output,
                key,
                project=project,
                identities=identities,
                source=frozen,
                query=query,
                key_file=key_file,
                results_volume=results_volume,
                prefect_volume=prefect_volume,
                plan=release_plan,
            )
            if switch_result.get("status") == "RESTORED_ORIGINAL":
                old_writers_restored = True
                return {"status": "ROLLED_BACK", "handoff": handoff}
            if switch_result.get("status") != "RESTORED_NEW":
                raise ValueError("New writer restoration is incomplete")
            new_writers_restored = True
            if web_plan is not None:
                from ops_compose_web_switch import switch as switch_web

                try:
                    web_result = switch_web(**web_plan)
                    if web_result.get("status") != "RESTORED_NEW":
                        raise ValueError("Web cutover did not complete")
                except (Exception, KeyboardInterrupt):
                    return {"status": "OPS_UPDATED_WEB_FAILED", "handoff": handoff}
            return {"status": "RESTORED_NEW", "handoff": handoff}
        return capture.create_snapshot(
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
    finally:
        if new_writers_restored:
            from ops_compose_maintenance_recovery import private_path
            from ops_compose_upgrade_helper import _read

            marker = _read(private_path(str(output) + ".compose-cutover-commit"), key)
            receipt = _read(private_path(str(output) + ".compose-cutover-resume-success"), key)
            if (
                not isinstance(marker, dict)
                or not isinstance(receipt, dict)
                or receipt.get("project") != project
                or receipt.get("identities") != switch_result.get("identities")
                or marker.get("identities") != receipt.get("identities")
                or marker.get("backup") != receipt.get("backup")
                or os.path.lexists(journal)
            ):
                raise ValueError("New writer restoration proof differs")
        elif old_writers_restored:
            from ops_compose_maintenance_recovery import private_path
            from ops_compose_upgrade_helper import _read

            receipt = _read(private_path(str(output) + ".compose-cutover-rollback-success"), key)
            if (
                not isinstance(receipt, dict)
                or receipt.get("project") != project
                or receipt.get("identities") != switch_result.get("identities")
                or os.path.lexists(str(output) + ".compose-cutover-commit")
                or os.path.lexists(journal)
            ):
                raise ValueError("Original rollback completion proof differs")
        else:
            # A migration helper may outlive a lost Docker reply. Never restart any
            # writer until its authenticated identity and DB sessions are settled.
            from ops_compose_upgrade_helper import require_settled

            for suffix in (
                "",
                ".cleanup-preview",
                ".cleanup-apply",
                ".precommit-inspect",
                ".runtime-inspect",
                ".cutover-inspect",
            ):
                require_settled(str(output) + suffix, key, query, identities["ops-mysql"])
            from ops_compose_release_journal import guard_original_recovery

            guard_original_recovery(output)
            if not pause_attempted and initial["admission_accepting"]:
                # No pause was attempted: do not invent a gate change after a failed stop.
                status = admission_status(api)
                if not status["accepting"] or status["version"] != initial["admission_version"]:
                    raise ValueError("Admission changed; scheduler remains stopped")
                if stopped_sync:
                    schedule.guard_window(query, minutes=window_minutes)
                    item = storage.inspect(sync)
                    if item["Id"] != sync:
                        raise ValueError("Pinned scheduler identity changed")
                    if not item["State"]["Running"]:
                        storage.run(["docker", "start", sync], timeout=30)
            else:
                from ops_compose_maintenance_api_last import restore_api_last

                restore_api_last(record, query)
            recovery.remove_journal(journal, journal_identity)


def host_free_bytes():
    return capture.host_c_free_bytes()


def main():
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project")
    for name in (
        "ops-service",
        "ops-sync",
        "evaluation-runner",
        "prefect",
        "ops-mysql",
    ):
        parser.add_argument("--" + name)
    parser.add_argument("--results-volume")
    parser.add_argument("--prefect-volume")
    parser.add_argument("--window-minutes", type=int, default=30)
    parser.add_argument("--recover", type=Path, help="Explicitly restore from an encrypted journal")
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--upgrade-image", help="Immutable Ops image for a verified migration handoff"
    )
    parser.add_argument("--runner-image", help="Immutable runner image for a full verified cutover")
    parser.add_argument("--web-project", help="Separate Compose project for development web")
    parser.add_argument("--web-checkout", type=Path, help="Web target checkout")
    parser.add_argument("--web-override", type=Path, help="New private web Compose override")
    parser.add_argument(
        "--external-backup-dir",
        type=Path,
        help="Private WSL directory for the external encrypted backup",
    )
    parser.add_argument(
        "--external-key-dir", type=Path, help="Separate private WSL directory for the backup key"
    )
    parser.add_argument(
        "--vector-recovery-volume", help="Owned separate volume for temporary vector-cache recovery"
    )
    parser.add_argument(
        "--vector-recovery-owner", help="Owner label of the vector-cache recovery volume"
    )
    parser.add_argument(
        "--vector-recovery-proof", type=Path, help="Authenticated volume preparation journal"
    )
    parser.add_argument("--cleanup-image", help="Immutable Ops image for post-cutover HTML cleanup")
    parser.add_argument("--cleanup-archive", type=Path, help="Previously verified encrypted backup")
    parser.add_argument(
        "--cutover-proof", type=Path, help="Authenticated completed cutover evidence"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Explicitly stop and restore owned services",
    )
    args = parser.parse_args()
    web_values = (args.web_project, args.web_checkout, args.web_override)
    if any(value is not None for value in web_values):
        if not all(value is not None for value in web_values):
            parser.error("All web project, checkout and override options are required")
        if not args.apply or args.recover is not None or args.runner_image is None:
            parser.error("Web cutover requires --apply and a full runner cutover")
    web_plan = (
        {"project": args.web_project, "checkout": args.web_checkout, "override": args.web_override}
        if all(value is not None for value in web_values)
        else None
    )
    try:
        if args.recover is not None:
            if (
                args.key_file is None
                or args.apply
                or args.output is not None
                or args.upgrade_image is not None
                or args.runner_image is not None
                or args.cleanup_image is not None
                or args.cleanup_archive is not None
                or args.cutover_proof is not None
                or args.external_backup_dir is not None
                or args.external_key_dir is not None
                or args.vector_recovery_volume is not None
                or args.vector_recovery_owner is not None
                or args.vector_recovery_proof is not None
            ):
                parser.error("--recover requires --key-file and cannot be combined with --apply")
            from ops_compose_maintenance_recovery import recover

            result = restore_on_sigterm(recover)(args.recover, args.key_file)
        else:
            identities = {
                name: getattr(args, name.replace("-", "_")) for name in quiet.ALL_SERVICES
            }
            if (
                not args.project
                or not args.results_volume
                or not args.prefect_volume
                or any(value is None for value in identities.values())
            ):
                parser.error("Preview and apply require the project, full IDs and volume names")
            common = dict(
                project=args.project,
                identities=identities,
                results_volume=args.results_volume,
                prefect_volume=args.prefect_volume,
                window_minutes=args.window_minutes,
            )
            if not args.apply:
                if any(
                    (
                        args.upgrade_image,
                        args.runner_image,
                        args.cleanup_image,
                        args.cleanup_archive,
                        args.cutover_proof,
                        args.external_backup_dir,
                        args.external_key_dir,
                        args.vector_recovery_volume,
                        args.vector_recovery_owner,
                        args.vector_recovery_proof,
                    )
                ):
                    parser.error("Upgrade and cleanup options require --apply")
                result = preview(**common)
            else:
                if not SYNC_RECOVERY_VERIFIED:
                    raise ValueError(
                        "Maintenance apply is disabled until scheduler recovery is verified"
                    )
                if args.key_file is None or args.output is None:
                    parser.error("--apply requires --key-file and --output")
                external_values = (args.external_backup_dir, args.external_key_dir)
                vector_values = (
                    args.vector_recovery_volume,
                    args.vector_recovery_owner,
                    args.vector_recovery_proof,
                )
                if any(value is not None for value in external_values) and not all(
                    value is not None for value in external_values
                ):
                    parser.error("Both external backup and separate key directories are required")
                if any(value is not None for value in vector_values) and not all(
                    value is not None for value in vector_values
                ):
                    parser.error("Vector recovery volume, owner and preparation proof are required")
                external_copy = (
                    {"archive_dir": external_values[0], "key_dir": external_values[1]}
                    if all(value is not None for value in external_values)
                    else None
                )
                vector_cache = (
                    {
                        "recovery_volume": vector_values[0],
                        "recovery_owner": vector_values[1],
                        "recovery_proof": vector_values[2],
                    }
                    if all(value is not None for value in vector_values)
                    else None
                )
                release_plan = None
                if args.runner_image is not None:
                    if args.upgrade_image is None:
                        parser.error("--runner-image requires --upgrade-image")
                    from ops_compose_release_plan import prepare as prepare_release
                    from ops_compose_release_switch import require_enabled

                    require_enabled()
                    if web_plan is not None:
                        from ops_compose_web_switch import preflight as web_preflight

                        web_preflight(**web_plan)
                    _check_upgrade_storage(
                        args.upgrade_image,
                        external_copy,
                        vector_cache,
                        args.output,
                        args.key_file,
                        args.results_volume,
                    )
                    source = quiet.inspect_source(
                        args.project, identities, args.results_volume, args.prefect_volume
                    )
                    release_plan = prepare_release(
                        args.project,
                        identities,
                        source,
                        args.output,
                        args.upgrade_image,
                        args.runner_image,
                    )
                result = apply(
                    **common,
                    output=args.output,
                    key_file=args.key_file,
                    host_free_bytes=host_free_bytes(),
                    stop_and_pause=True,
                    upgrade_image=args.upgrade_image,
                    release_plan=release_plan,
                    web_plan=web_plan,
                    cleanup_image=args.cleanup_image,
                    cleanup_archive=args.cleanup_archive,
                    cutover_proof=args.cutover_proof,
                    external_copy=external_copy,
                    vector_cache=vector_cache,
                )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        if result.get("status") == "ROLLED_BACK":
            parser.exit(1, "Cutover failed; original services were restored.\n")
        if result.get("status") == "OPS_UPDATED_WEB_FAILED":
            parser.exit(1, "Ops was updated; verify web restoration or retry web cutover.\n")
    except (ValueError, OSError, KeyboardInterrupt):
        parser.exit(
            1,
            "Maintenance snapshot did not complete; verify admission and service state.\n",
        )


if __name__ == "__main__":
    main()
