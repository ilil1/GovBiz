"""Guarded fixed helper for retired vector-cache staging and restoration."""

import hashlib
import json
import re
from pathlib import Path
from uuid import uuid4

from infrastructure.compose.scripts import ops_compose_cleanup_runner as cleanup
from infrastructure.compose.scripts import ops_compose_maintenance_operation as operation
from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_maintenance_restore as restore
from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper
from infrastructure.compose.scripts import ops_compose_vector_cache_journal as journal

VECTOR_HELPER_VERIFIED = True
ROOT = Path(__file__).resolve().parent
storage = quiet.storage


def _driver(action):
    if action not in {"stage", "restore"}:
        raise ValueError("Invalid fixed vector helper action")
    sources = []
    for name in ("ops_compose_vector_cache_cleanup.py", "ops_compose_vector_cache_staging.py"):
        path = ROOT / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("Vector helper source is unavailable")
        raw = path.read_bytes()
        if len(raw) > 128 * 1024:
            raise ValueError("Vector helper source exceeds limit")
        sources.append(raw.decode("utf-8-sig"))
    # The fixed source is read once from this release and passed without data in argv.
    return (
        "import json,sys,types\n"
        "payload=sys.stdin.buffer.read(900001)\n"
        "if len(payload)>900000: raise SystemExit(2)\n"
        "evidence=json.loads(payload)\n"
        "cache=types.ModuleType('ops_compose_vector_cache_cleanup')\n"
        + "exec(compile("
        + repr(sources[0])
        + ",'<cache>','exec'),cache.__dict__)\n"
        + "sys.modules[cache.__name__]=cache\n"
        + "stage=types.ModuleType('ops_compose_vector_cache_staging')\n"
        + "exec(compile("
        + repr(sources[1])
        + ",'<stage>','exec'),stage.__dict__)\n"
        + "stage.CACHE_STAGING_VERIFIED=True\n"
        + (
            "value=stage.stage('/results','/recovery',evidence=evidence,verified_window=True)\n"
            "count=value['files']\n"
            if action == "stage"
            else "try:\n cache.preview('/results',verified_archive_entries=evidence)\n"
            "except (ValueError,OSError):\n"
            " stage.restore('/results','/recovery',evidence=evidence,verified_window=True)\n"
            "count=len(evidence)\n"
        )
        + "print(json.dumps({'status':'VERIFIED','completed':count,'copied_files':count}))\n"
    )


def _volume(volume, owner, results_volume):
    if (
        not re.fullmatch(r"[a-f0-9]{32}", owner)
        or volume != "govbiz-cache-" + owner
        or volume == results_volume
    ):
        raise ValueError("Invalid separate cache recovery volume")
    raw = storage.run(["docker", "volume", "inspect", volume], timeout=30)
    values = json.loads(raw)
    if not isinstance(values, list) or len(values) != 1:
        raise ValueError("Invalid cache recovery volume")
    item = values[0]
    if (
        item.get("Name") != volume
        or item.get("Driver") != "local"
        or (item.get("Labels") or {}).get("ai.govbiz.cache-owner") != owner
        or item.get("Options") not in (None, {})
        or item.get("Mountpoint") != "/var/lib/docker/volumes/" + volume + "/_data"
    ):
        raise ValueError("Cache recovery volume identity differs")
    result_values = json.loads(
        storage.run(["docker", "volume", "inspect", results_volume], timeout=30)
    )
    if not isinstance(result_values, list) or len(result_values) != 1:
        raise ValueError("Invalid results volume identity")
    result = result_values[0]
    options = result.get("Options") or {}
    safe_options = not options or (
        options.get("type") == "tmpfs" and options.get("device") == "tmpfs"
    )
    if (
        result.get("Name") != results_volume
        or result.get("Driver") != "local"
        or not safe_options
        or result.get("Mountpoint") != "/var/lib/docker/volumes/" + results_volume + "/_data"
    ):
        raise ValueError("Results volume cannot be proven separate")
    if storage.run(["docker", "ps", "-q", "--filter", "volume=" + volume], timeout=30).strip():
        raise ValueError("Cache recovery volume is in use")


def _run_helper(*, output, key, image, mysql, results_volume, volume, evidence, query, action):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*_ops-results", results_volume):
        raise ValueError("Invalid results volume")
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image) or not re.fullmatch(r"[a-f0-9]{64}", mysql):
        raise ValueError("Invalid pinned vector helper identity")
    if (
        storage.run(["docker", "image", "inspect", "--format", "{{.Id}}", image], timeout=30)
        .decode()
        .strip()
        != image
    ):
        raise ValueError("Vector helper image differs")
    suffix = ".vector-stage" if action == "stage" else ".vector-restore"
    record = str(output) + suffix
    owner = uuid4().hex
    payload = json.dumps(evidence, separators=(",", ":")).encode()
    if len(payload) > 900_000:
        raise ValueError("Vector cache evidence exceeds limit")
    code = _driver(action)
    helper.write_intent(record, key, owner, image)
    args = [
        "docker",
        "create",
        "--interactive",
        "--pull=never",
        "--name",
        "govbiz-upgrade-" + owner,
        "--label",
        "ai.govbiz.migration-owner=" + owner,
        "--network",
        "container:" + mysql,
        "--log-driver=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--tmpfs=/tmp:rw,nosuid,nodev,size=32m",
        "--user=10001:10001",
        "--mount",
        "type=volume,src=" + results_volume + ",dst=/results",
        "--mount",
        "type=volume,src=" + volume + ",dst=/recovery",
        "--entrypoint",
        "python",
        image,
        "-B",
        "-c",
        code,
    ]
    identity = storage.run(args, timeout=60).decode("ascii").strip()
    if not re.fullmatch(r"[a-f0-9]{64}", identity):
        raise ValueError("Vector helper identity is uncertain")
    helper.write_identity(record, key, owner, identity)
    try:
        raw = storage.run(
            ["docker", "start", "--attach", "--interactive", identity], data=payload, timeout=300
        )
    finally:
        helper.require_stopped(record, key, query, mysql)
    if len(raw) > 4096:
        raise ValueError("Vector helper response exceeds limit")
    report = json.loads(raw)
    if (
        not isinstance(report, dict)
        or set(report) != {"status", "completed", "copied_files"}
        or report["status"] != "VERIFIED"
        or type(report["completed"]) is not int
        or type(report["copied_files"]) is not int
        or report["completed"] != len(evidence)
        or report["copied_files"] != len(evidence)
    ):
        raise ValueError("Vector helper verification failed")
    helper.write_success(record, key, report)
    helper.require_settled(record, key, query, mysql)
    return report


def _window(project, identities, results_volume, prefect_volume, source, query):
    current = quiet.inspect_source(project, identities, results_volume, prefect_volume)
    quiet._check_volume_fingerprints(source, current)
    if any(current[name]["State"]["Running"] for name in quiet.WRITER_SERVICES):
        raise ValueError("Vector cleanup requires stopped source writers")
    quiet.check_quiet(query)


def stage_in_helper(
    *,
    output,
    key,
    key_file,
    image,
    mysql,
    mysql_image,
    restore_image,
    results_volume,
    recovery_volume,
    recovery_owner,
    recovery_proof=None,
    host_free_bytes,
    query,
    project,
    identities,
    prefect_volume,
    source,
):
    """Authenticate and restore backup, record recovery state, then stage exact cache."""
    if (
        not VECTOR_HELPER_VERIFIED
        or not journal.VECTOR_JOURNAL_VERIFIED
        or not operation.SYNC_RECOVERY_VERIFIED
    ):
        raise ValueError("Vector helper remains disabled")
    _window(project, identities, results_volume, prefect_volume, source, query)
    restore._private_archive(Path(output), Path(key_file), host_free_bytes)
    _volume(recovery_volume, recovery_owner, results_volume)
    if recovery_proof is not None:
        from infrastructure.compose.scripts.ops_compose_vector_cache_volume import verify_ready

        verify_ready(
            recovery_proof,
            key_file,
            volume=recovery_volume,
            owner=recovery_owner,
            expected_image=image,
        )
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image) or not re.fullmatch(r"[a-f0-9]{64}", mysql):
        raise ValueError("Invalid pinned vector helper identity")
    with cleanup._pinned_archive(output) as check_archive:
        checked = restore.verify_archive(
            output, key, mysql_image, restore_image, include_vector_cache_evidence=True
        )
        check_archive()
        if checked.get("status") != "VERIFIED":
            raise ValueError("Vector backup verification failed")
        evidence = checked.get("vector_cache_evidence")
        if not evidence:
            return {"status": "SKIPPED", "completed": 0, "copied_files": 0}
        digest = hashlib.sha256()
        with Path(output).open("rb") as archive_file:
            while chunk := archive_file.read(65536):
                digest.update(chunk)
        digest = digest.hexdigest()
        check_archive()
        _window(project, identities, results_volume, prefect_volume, source, query)
        if recovery_proof is not None:
            verify_ready(
                recovery_proof,
                key_file,
                volume=recovery_volume,
                owner=recovery_owner,
                expected_image=image,
            )
        journal.begin(
            output,
            key,
            volume=recovery_volume,
            owner=recovery_owner,
            archive_sha256=digest,
            evidence=evidence,
        )
        result = _run_helper(
            output=output,
            key=key,
            image=image,
            mysql=mysql,
            results_volume=results_volume,
            volume=recovery_volume,
            evidence=evidence,
            query=query,
            action="stage",
        )
        check_archive()
        _window(project, identities, results_volume, prefect_volume, source, query)
        return result


def restore_in_helper(
    *, output, key, image, mysql, results_volume, query, project, identities, prefect_volume, source
):
    """Use persisted evidence after an interrupted stage; never restart writers here."""
    if (
        not VECTOR_HELPER_VERIFIED
        or not journal.VECTOR_JOURNAL_VERIFIED
        or not operation.SYNC_RECOVERY_VERIFIED
    ):
        raise ValueError("Vector helper remains disabled")
    _window(project, identities, results_volume, prefect_volume, source, query)
    state = journal._load(output, key)
    _volume(state["volume"], state["owner"], results_volume)
    helper.require_finished_for_recovery(str(output) + ".vector-stage", key, query, mysql)
    report = _run_helper(
        output=output,
        key=key,
        image=image,
        mysql=mysql,
        results_volume=results_volume,
        volume=state["volume"],
        evidence=state["evidence"],
        query=query,
        action="restore",
    )
    _window(project, identities, results_volume, prefect_volume, source, query)
    journal.conclude(output, key, query, mysql, outcome="restored")
    return report
