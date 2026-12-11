"""Preview legacy HTML cleanup; the guarded deletion path is disabled by default.

Archive entries must come from an authenticated, independently restored backup.
The caller remains responsible for establishing that origin; this preview is not
an authorization or a replacement for the backup verifier.
"""

import base64
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import threading
from pathlib import Path

MAX_FILE_BYTES = 8 * 1024 * 1024
DIGEST = re.compile(r"^[a-f0-9]{64}$")
TERMINAL_INCOMPLETE = {"FAILED", "CANCELLED", "CRASHED", "RESULT_ERROR"}
MAX_DB_OUTPUT = 96 * 1024 * 1024
# Never enable until live writer quiescence, source mount identity and recovery are verified.
HTML_CLEANUP_VERIFIED = False
# Direct host deletion cannot verify cutover or pin a named-volume mount.
HOST_DIRECT_CLEANUP_VERIFIED = False

# Load exactly the same stdlib-only file-safety implementation packaged in Ops.
_files_path = (
    Path(__file__).resolve().parents[3]
    / "backend/ops-service/apps/evaluations/legacy_html_cleanup_files.py"
)
if _files_path.is_symlink() or not _files_path.is_file():
    raise RuntimeError("Legacy cleanup implementation is unavailable")
_spec = importlib.util.spec_from_file_location(
    "govbiz_legacy_html_cleanup_files", _files_path
)
if _spec is None or _spec.loader is None:
    raise RuntimeError("Legacy cleanup implementation cannot be loaded")
_files = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_files)


def _digest(value):
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def _verify_inventory(proof, artifacts):
    return _files.verify_inventory(proof, artifacts)


def _html_hash(root, run_id):
    return _files.html_hash(root, run_id)


def preview(root, *, proof, artifacts, runs, certificates, verified_archive_entries):
    return _files.preview(
        root,
        proof=proof,
        artifacts=artifacts,
        runs=runs,
        certificates=certificates,
        verified_archive_entries=verified_archive_entries,
    )


def preview_archive(
    root,
    *,
    archive,
    key_file,
    mysql_image,
    helper_image,
    host_free_bytes,
    proof,
    artifacts,
    runs,
    certificates,
):
    """Restore and authenticate a private backup before preparing a read-only plan."""
    _, entries = _archive_evidence(
        archive, key_file, mysql_image, helper_image, host_free_bytes
    )
    return preview(
        root,
        proof=proof,
        artifacts=artifacts,
        runs=runs,
        certificates=certificates,
        verified_archive_entries=entries,
    )


def _archive_evidence(archive, key_file, mysql_image, helper_image, host_free_bytes):
    import ops_compose_maintenance_key as keys
    import ops_compose_maintenance_restore as restore

    key_file = Path(key_file)
    key = keys.read_private_key(key_file)
    archive = restore._private_archive(Path(archive), key_file, host_free_bytes)
    verified = restore.verify_archive(
        archive, key, mysql_image, helper_image, include_html_evidence=True
    )
    if verified.get("status") != "VERIFIED" or not isinstance(
        verified.get("html_evidence"), dict
    ):
        raise ValueError("A verified backup with report evidence is required")
    return archive, verified["html_evidence"]


def plan_digest(plan):
    """Bind an operator-reviewed candidate list without publishing report contents."""
    data = json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def load_db_snapshot(api_id):
    """Privately re-read all DB runs, proofs and imported bytes from a pinned API."""
    if not isinstance(api_id, str) or re.fullmatch(r"[0-9a-f]{64}", api_id) is None:
        raise ValueError("A pinned API container identity is required")
    process = subprocess.Popen(
        [
            "docker",
            "exec",
            api_id,
            "python",
            "manage.py",
            "inspect_legacy_html_cleanup",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    timer = threading.Timer(90, process.kill)
    timer.daemon = True
    timer.start()
    try:
        raw = process.stdout.read(MAX_DB_OUTPUT + 1)
        if len(raw) > MAX_DB_OUTPUT or process.wait(timeout=5) != 0:
            raise ValueError("Unable to confirm DB cleanup evidence")
        result = json.loads(raw)
        if (
            not isinstance(result, dict)
            or set(result)
            != {"admission_version", "proof", "artifacts", "runs", "certificates"}
            or type(result["admission_version"]) is not int
            or result["admission_version"] < 0
            or not isinstance(result["artifacts"], list)
            or not isinstance(result["runs"], dict)
            or not isinstance(result["certificates"], dict)
        ):
            raise ValueError("Invalid DB cleanup evidence")
        artifacts = {}
        for item in result["artifacts"]:
            if not isinstance(item, dict) or set(item) != {
                "run_id",
                "name",
                "sha256",
                "byte_size",
                "content_base64",
            }:
                raise ValueError("Invalid DB cleanup artifact")
            key = (item["run_id"], item["name"])
            if key in artifacts:
                raise ValueError("Duplicate DB cleanup artifact")
            try:
                content = base64.b64decode(item["content_base64"], validate=True)
            except (ValueError, TypeError):
                raise ValueError("Invalid DB cleanup artifact") from None
            artifacts[key] = {
                "content": content,
                "sha256": item["sha256"],
                "byte_size": item["byte_size"],
            }
        result["artifacts"] = artifacts
        _verify_inventory(result["proof"], artifacts)
        return result
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        raise ValueError("Unable to confirm DB cleanup evidence") from None
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdout.close()


def _db_allows(snapshot, candidate, archived):
    return _files.db_allows(snapshot, candidate, archived)


def _quarantine_and_remove(root, candidate, *, recheck):
    from ops_compose_maintenance_operation import SYNC_RECOVERY_VERIFIED

    if not HTML_CLEANUP_VERIFIED or not SYNC_RECOVERY_VERIFIED:
        raise ValueError("HTML removal is disabled until maintenance is verified")
    return _files.quarantine_and_remove(
        root, candidate, recheck=recheck, verified_window=True
    )


def execute_archive(
    root,
    *,
    archive,
    key_file,
    mysql_image,
    helper_image,
    host_free_bytes,
    api_id,
    expected_plan_sha256,
):
    """Revalidate backup and DB before each deletion; currently blocked by design.

    Production use additionally requires a proven source mount and stopped-writer
    lifecycle. Both feature guards stay false until those boundaries are tested.
    """
    from ops_compose_maintenance_operation import SYNC_RECOVERY_VERIFIED

    if (
        not HOST_DIRECT_CLEANUP_VERIFIED
        or not HTML_CLEANUP_VERIFIED
        or not SYNC_RECOVERY_VERIFIED
    ):
        raise ValueError("HTML removal is disabled until maintenance is verified")
    if not _digest(expected_plan_sha256):
        raise ValueError("A reviewed cleanup plan hash is required")
    source = Path(root)
    if not source.is_absolute() or source.is_symlink() or not source.is_dir():
        raise ValueError("An absolute non-symlink source directory is required")
    archive_path = Path(archive)
    archive_fd = os.open(archive_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        original = os.fstat(archive_fd)
        archive_path, entries = _archive_evidence(
            archive_path, key_file, mysql_image, helper_image, host_free_bytes
        )

        def backup_unchanged():
            current = os.fstat(archive_fd)
            path_info = archive_path.lstat()

            def fingerprint(item):
                return (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns)

            return (
                fingerprint(original) == fingerprint(current) == fingerprint(path_info)
            )

        if not backup_unchanged():
            raise ValueError("Verified backup changed")
        initial = load_db_snapshot(api_id)
        plan = preview(
            source,
            proof=initial["proof"],
            artifacts=initial["artifacts"],
            runs=initial["runs"],
            certificates=initial["certificates"],
            verified_archive_entries=entries,
        )
        if plan["excluded"] or plan_digest(plan) != expected_plan_sha256:
            raise ValueError("Cleanup plan changed or contains unverified reports")
        version = initial["admission_version"]
        for candidate in plan["eligible"]:
            archived = entries.get(candidate["run_id"] + "/evaluation/report.html")

            def recheck(item, archived_entry=archived):
                if not backup_unchanged():
                    return False
                current = load_db_snapshot(api_id)
                return current["admission_version"] == version and _db_allows(
                    current, item, archived_entry
                )

            _quarantine_and_remove(source, candidate, recheck=recheck)
        return {"deleted": len(plan["eligible"])}
    finally:
        os.close(archive_fd)
