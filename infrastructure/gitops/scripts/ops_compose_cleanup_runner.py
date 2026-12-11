"""Pinned in-image HTML cleanup; both preview and deletion are disabled by default."""

import hashlib
import json
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import ops_compose_maintenance_operation as operation
import ops_compose_maintenance_quiesce as quiet
import ops_compose_maintenance_schedule as schedule
import ops_compose_upgrade_helper as helper

storage = quiet.storage
ROOT = Path(__file__).resolve().parents[3]
CLEANUP_HELPER_VERIFIED = True
FILES = (
    "apps/evaluations/legacy_html_cleanup_files.py",
    "apps/evaluations/management/commands/cleanup_legacy_html.py",
    "apps/evaluations/management/commands/inspect_legacy_html_cleanup.py",
    "apps/evaluations/management/commands/migrate_evaluation_artifacts.py",
    "apps/evaluations/models.py",
)
ENV_NAMES = ("DJANGO_SECRET_KEY", "DB_NAME", "DB_USER", "DB_PASSWORD")
DRIVER = r"""
import hashlib, json, os, sys
from pathlib import Path
expected = json.loads(os.environ['GOVBIZ_CLEANUP_FILE_HASHES'])
if not isinstance(expected, dict) or not expected:
    raise SystemExit(2)
for name, digest in expected.items():
    path = Path('/app') / name
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise SystemExit(3)
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django
django.setup()
from django.core.management import call_command
call_command('cleanup_legacy_html', '--preview')
"""


def _hashes():
    base = ROOT / "backend/ops-service"
    result = {}
    for name in FILES:
        path = base / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("Required cleanup source is unavailable")
        result[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def _require_cutover(proof, **context):
    """Require independently produced cutover evidence before removing HTML."""
    if proof is None:
        raise ValueError("Verified image cutover evidence is required")
    try:
        from ops_compose_cutover_proof import verify_cutover
    except ImportError:
        raise ValueError("Image cutover verification is not available") from None
    if verify_cutover(proof, **context) is not None:
        raise ValueError("Image cutover verification returned an unexpected result")


@contextmanager
def _pinned_archive(path):
    """Detect replacement or mutation of the authenticated backup throughout cleanup."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        initial = os.fstat(fd)
        if not stat.S_ISREG(initial.st_mode) or initial.st_nlink != 1:
            raise ValueError("Backup must be a singly linked regular file")

        def identity(value):
            return (
                value.st_dev,
                value.st_ino,
                value.st_size,
                value.st_mtime_ns,
                value.st_ctime_ns,
            )

        def digest():
            os.lseek(fd, 0, os.SEEK_SET)
            value = hashlib.sha256()
            for chunk in iter(lambda: os.read(fd, 1024 * 1024), b""):
                value.update(chunk)
            return value.digest()

        expected = digest()

        def check():
            try:
                before = os.fstat(fd)
                named = os.stat(path, follow_symlinks=False)
                actual = digest()
                after = os.fstat(fd)
            except OSError:
                raise ValueError("Verified backup is unavailable") from None
            if (
                identity(initial) != identity(before)
                or identity(initial) != identity(after)
                or identity(initial) != identity(named)
                or after.st_nlink != 1
                or actual != expected
            ):
                raise ValueError("Verified backup changed during cleanup")

        check()
        yield check
    finally:
        os.close(fd)


def _run_in_helper(
    *,
    output,
    key,
    image,
    project,
    identities,
    results_volume,
    prefect_volume,
    source,
    query,
    archive,
    key_file,
    host_free_bytes,
    window_minutes=30,
    reviewed_plan=None,
    archive_check=None,
    cutover_proof=None,
):
    """Run a separately pinned helper after validating a restored backup."""
    if not CLEANUP_HELPER_VERIFIED or not operation.SYNC_RECOVERY_VERIFIED:
        raise ValueError("Cleanup helper is disabled until maintenance is verified")
    from ops_compose_html_cleanup import HTML_CLEANUP_VERIFIED

    deleting = reviewed_plan is not None
    if deleting and not HTML_CLEANUP_VERIFIED:
        raise ValueError("HTML removal is disabled until maintenance is verified")
    if deleting and cutover_proof is None:
        raise ValueError("Verified image cutover evidence is required")
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise ValueError("An immutable cleanup image is required")
    mysql = identities["ops-mysql"]
    if not re.fullmatch(r"[a-f0-9]{64}", mysql):
        raise ValueError("A pinned MySQL identity is required")
    pinned = quiet.inspect_source(project, identities, results_volume, prefect_volume)
    quiet._check_volume_fingerprints(source, pinned)
    if any(pinned[name]["State"]["Running"] for name in quiet.WRITER_SERVICES):
        raise ValueError("All original writers must remain stopped")
    quiet.check_quiet(query)
    schedule.guard_window(query, minutes=window_minutes)
    if (
        storage.run(["docker", "image", "inspect", "--format", "{{.Id}}", image])
        .decode()
        .strip()
        != image
    ):
        raise ValueError("Cleanup image identity differs")
    values = dict(
        item.split("=", 1)
        for item in pinned["ops-service"]["Config"].get("Env", [])
        if "=" in item
    )
    if values.get("DB_NAME") != "govbiz_ops_llmops" or any(
        not values.get(k) for k in ENV_NAMES
    ):
        raise ValueError("Source database configuration is unavailable")
    from ops_compose_html_cleanup import _archive_evidence

    _, html_evidence = _archive_evidence(
        archive,
        key_file,
        pinned["ops-mysql"]["Image"],
        pinned["prefect"]["Image"],
        host_free_bytes,
    )
    if archive_check:
        archive_check()
    if not isinstance(html_evidence, dict) or len(html_evidence) > 10000:
        raise ValueError("Invalid restored HTML evidence")
    if deleting:
        from ops_compose_html_cleanup import plan_digest

        if (
            not isinstance(reviewed_plan, dict)
            or set(reviewed_plan) != {"eligible", "excluded", "deletion_supported"}
            or not isinstance(reviewed_plan["eligible"], list)
            or reviewed_plan["excluded"] != 0
            or reviewed_plan["deletion_supported"] is not False
        ):
            raise ValueError("A complete reviewed cleanup plan is required")
        payload_data = {
            "version": 1,
            "plan": reviewed_plan,
            "plan_sha256": plan_digest(reviewed_plan),
            "html_evidence": html_evidence,
        }
    else:
        payload_data = {"version": 1, "html_evidence": html_evidence}
    payload = json.dumps(payload_data, separators=(",", ":")).encode("utf-8")
    if len(payload) > 4 * 1024 * 1024:
        raise ValueError("Cleanup preview evidence exceeds limit")
    cutover_context = {
        "image": image,
        "project": project,
        "identities": identities,
        "results_volume": results_volume,
        "prefect_volume": prefect_volume,
        "source": source,
        "query": query,
        "archive": archive,
        "key_file": key_file,
        "stop_output": output,
    }
    if deleting:
        _require_cutover(cutover_proof, **cutover_context)
    env = dict(os.environ)
    env.update({name: values[name] for name in ENV_NAMES})
    env.update(
        {
            "DB_HOST": "127.0.0.1",
            "DB_PORT": "3306",
            "LLMOPS_RESULTS_DIR": "/results",
            "GOVBIZ_CLEANUP_FILE_HASHES": json.dumps(_hashes(), sort_keys=True),
        }
    )
    names = (
        *ENV_NAMES,
        "DB_HOST",
        "DB_PORT",
        "LLMOPS_RESULTS_DIR",
        "GOVBIZ_CLEANUP_FILE_HASHES",
    )
    if env.get("WSL_DISTRO_NAME"):
        prior = [item for item in env.get("WSLENV", "").split(":") if item]
        prior = [item for item in prior if item.split("/", 1)[0] not in names]
        env["WSLENV"] = ":".join([*prior, *(name + "/w" for name in names)])
    owner = uuid4().hex
    record = str(output) + (".cleanup-apply" if deleting else ".cleanup-preview")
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
        "type=volume,src="
        + results_volume
        + ",dst=/results"
        + ("" if deleting else ",readonly"),
    ]
    for name in names:
        args.extend(["--env", name])
    driver = (
        DRIVER.replace(
            "call_command('cleanup_legacy_html', '--preview')",
            "call_command('cleanup_legacy_html')",
        )
        if deleting
        else DRIVER
    )
    args.extend(["--entrypoint", "python", image, "-B", "-c", driver])
    identity = storage.run(args, env=env, timeout=60).decode("ascii").strip()
    if not re.fullmatch(r"[a-f0-9]{64}", identity):
        raise ValueError("Cleanup preview helper identity is uncertain")
    helper.write_identity(record, key, owner, identity)
    if archive_check:
        archive_check()
    if deleting:
        _require_cutover(cutover_proof, **cutover_context)
    try:
        raw = storage.run(
            ["docker", "start", "--attach", "--interactive", identity],
            data=payload,
            timeout=300,
        )
    finally:
        helper.require_stopped(record, key, query, mysql)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("Cleanup preview exceeds size limit")
    plan = json.loads(raw)
    if deleting:
        if (
            not isinstance(plan, dict)
            or set(plan) != {"status", "deleted"}
            or plan["status"] != "VERIFIED"
            or type(plan["deleted"]) is not int
            or plan["deleted"] != len(reviewed_plan["eligible"])
        ):
            raise ValueError("Cleanup execution was not verified")
        audit = {
            "status": "VERIFIED",
            "completed": len(reviewed_plan["eligible"]),
            "copied_files": plan["deleted"],
        }
    elif (
        not isinstance(plan, dict)
        or set(plan) != {"eligible", "excluded", "deletion_supported"}
        or not isinstance(plan["eligible"], list)
        or len(plan["eligible"]) > 10000
        or type(plan["excluded"]) is not int
        or plan["excluded"] != 0
        or plan["deletion_supported"] is not False
    ):
        raise ValueError("Cleanup preview is incomplete")
    else:
        audit = {
            "status": "VERIFIED",
            "completed": len(plan["eligible"]),
            "copied_files": 0,
        }
    if archive_check:
        archive_check()
    # Reuse the authenticated helper lifecycle record; this is read-only work.
    helper.write_success(record, key, audit)
    current = quiet.inspect_source(project, identities, results_volume, prefect_volume)
    quiet._check_volume_fingerprints(source, current)
    if any(current[name]["State"]["Running"] for name in quiet.WRITER_SERVICES):
        raise ValueError("A writer restarted during cleanup preview")
    quiet.check_quiet(query)
    schedule.guard_window(query, minutes=window_minutes)
    return plan


def preview_in_helper(**kwargs):
    return _run_in_helper(**kwargs)


def cleanup_in_helper(*, reviewed_plan, cutover_proof=None, **kwargs):
    from ops_compose_html_cleanup import HTML_CLEANUP_VERIFIED

    if (
        not CLEANUP_HELPER_VERIFIED
        or not operation.SYNC_RECOVERY_VERIFIED
        or not HTML_CLEANUP_VERIFIED
    ):
        raise ValueError("Cleanup helper is disabled until maintenance is verified")
    if cutover_proof is None:
        raise ValueError("Verified image cutover evidence is required")
    with _pinned_archive(kwargs["archive"]) as check:
        return _run_in_helper(
            reviewed_plan=reviewed_plan,
            archive_check=check,
            cutover_proof=cutover_proof,
            **kwargs,
        )
