"""POSIX-only legacy report verification and cleanup, disabled by default."""

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from uuid import UUID, uuid4

MAX_FILE_BYTES = 8 * 1024 * 1024
DIGEST = re.compile(r"^[a-f0-9]{64}$")
IMAGE_CLEANUP_VERIFIED = False
TERMINAL_INCOMPLETE = {"FAILED", "CANCELLED", "CRASHED", "RESULT_ERROR"}


def _digest(value):
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def html_hash(root, run_id):
    """Hash a singly linked regular file through non-symlink directory handles."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptors = []
    try:
        current = os.open(root, flags)
        descriptors.append(current)
        for part in (run_id, "evaluation"):
            current = os.open(part, flags, dir_fd=current)
            descriptors.append(current)
        fd = os.open("report.html", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=current)
        descriptors.append(fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE_BYTES:
            raise ValueError("Invalid legacy HTML file")
        digest = hashlib.sha256()
        size = 0
        while chunk := os.read(fd, 65536):
            size += len(chunk)
            if size > MAX_FILE_BYTES:
                raise ValueError("Legacy HTML exceeds size limit")
            digest.update(chunk)
        after = os.fstat(fd)
        if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
        ) or size != info.st_size:
            raise ValueError("Legacy HTML changed while reading")
        return digest.hexdigest(), size
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def quarantine_and_remove(root, candidate, *, recheck, verified_window=False):
    """Prepare removal; incomplete attempts retain the private quarantined file.

    This internal helper is deliberately disabled until the caller can prove that
    the mounted source volume and all writers are held in a validated window.
    """
    if not IMAGE_CLEANUP_VERIFIED or not verified_window:
        raise ValueError("HTML removal is disabled until maintenance is verified")
    if (
        not isinstance(candidate, dict)
        or set(candidate) != {"run_id", "sha256", "size", "category"}
        or not _digest(candidate["sha256"])
        or type(candidate["size"]) is not int
        or not 0 <= candidate["size"] <= MAX_FILE_BYTES
        or candidate["category"] not in {"completed_verified", "incomplete", "orphan"}
    ):
        raise ValueError("Invalid cleanup candidate")
    try:
        if str(UUID(candidate["run_id"])) != candidate["run_id"]:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Invalid cleanup candidate") from None
    if not recheck(candidate):
        raise ValueError("DB or backup evidence changed")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptors = []
    quarantine = ".html-quarantine-" + uuid4().hex
    try:
        directory = os.open(root, flags)
        descriptors.append(directory)
        for part in (candidate["run_id"], "evaluation"):
            directory = os.open(part, flags, dir_fd=directory)
            descriptors.append(directory)
        source = os.open(
            "report.html", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory
        )
        descriptors.append(source)
        before = os.fstat(source)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_size != candidate["size"]
        ):
            raise ValueError("Original report differs")
        digest, size = html_hash(root, candidate["run_id"])
        if (digest, size) != (candidate["sha256"], candidate["size"]):
            raise ValueError("Original report differs")
        observed = os.stat("report.html", dir_fd=directory, follow_symlinks=False)
        if (before.st_dev, before.st_ino) != (observed.st_dev, observed.st_ino):
            raise ValueError("Original report changed")
        os.mkdir(quarantine, 0o700, dir_fd=directory)
        isolated = os.open(quarantine, flags, dir_fd=directory)
        descriptors.append(isolated)
        os.rename("report.html", "report.html", src_dir_fd=directory, dst_dir_fd=isolated)
        os.fsync(directory)
        quarantined = os.stat("report.html", dir_fd=isolated, follow_symlinks=False)
        if (before.st_dev, before.st_ino) != (quarantined.st_dev, quarantined.st_ino):
            raise ValueError("Quarantined report changed")
        digest = hashlib.sha256()
        while chunk := os.read(source, 65536):
            digest.update(chunk)
        after = os.fstat(source)
        if (
            digest.hexdigest() != candidate["sha256"]
            or after.st_size != before.st_size
            or after.st_mtime_ns != before.st_mtime_ns
            or not recheck(candidate)
        ):
            raise ValueError("Quarantined report or DB evidence changed")
        os.unlink("report.html", dir_fd=isolated)
        os.fsync(isolated)
        os.rmdir(quarantine, dir_fd=directory)
        os.fsync(directory)
    finally:
        # Never delete or overwrite a quarantined report after an incomplete attempt.
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def verify_inventory(proof, artifacts):
    if not isinstance(proof, dict) or proof.get("complete") is not True:
        raise ValueError("A complete DB import proof is required")
    inventory = proof.get("inventory")
    if not isinstance(inventory, list) or len(inventory) > 10000:
        raise ValueError("Invalid DB import inventory")
    canonical = json.dumps(inventory, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if hashlib.sha256(canonical.encode("utf-8")).hexdigest() != proof.get("inventory_sha256"):
        raise ValueError("DB import inventory hash differs")
    seen = set()
    for item in inventory:
        if not isinstance(item, dict) or set(item) != {
            "run_id",
            "name",
            "sha256",
            "byte_size",
        }:
            raise ValueError("Invalid DB import item")
        run_id, name, expected, size = (
            item[key] for key in ("run_id", "name", "sha256", "byte_size")
        )
        if (
            not isinstance(run_id, str)
            or re.fullmatch(r"[0-9a-f]{32}", run_id) is None
            or not isinstance(name, str)
            or not name
            or len(name) > 255
            or name.startswith("/")
            or "\\" in name
            or any(part in {"", ".", ".."} for part in name.split("/"))
            or not _digest(expected)
            or type(size) is not int
            or not 0 <= size <= MAX_FILE_BYTES
            or (run_id, name) in seen
        ):
            raise ValueError("Invalid DB import item")
        seen.add((run_id, name))
        row = artifacts.get((run_id, name))
        if not isinstance(row, dict) or not isinstance(row.get("content"), bytes):
            raise ValueError("An imported DB artifact is missing")
        raw = row["content"]
        if (
            row.get("sha256") != expected
            or row.get("byte_size") != size
            or len(raw) != size
            or hashlib.sha256(raw).hexdigest() != expected
        ):
            raise ValueError("An imported DB artifact differs")
    return seen


def db_allows(snapshot, candidate, archived):
    """Recheck the entire imported DB inventory and the candidate's live run status."""
    inventory = verify_inventory(snapshot["proof"], snapshot["artifacts"])
    run_id = candidate["run_id"]
    expected = candidate["sha256"]
    if (
        not isinstance(archived, dict)
        or archived.get("kind") != "file"
        or archived.get("stream_verified") is not True
        or archived.get("sha256") != expected
        or type(archived.get("size")) is not int
        or archived.get("size") != candidate["size"]
    ):
        return False
    status = snapshot["runs"].get(run_id)
    category = candidate["category"]
    if category == "orphan":
        return run_id not in snapshot["runs"]
    if category == "incomplete":
        return status in TERMINAL_INCOMPLETE
    if category != "completed_verified" or status != "COMPLETED":
        return False
    key = (UUID(run_id).hex, "evaluation/manifest.json")
    manifest = snapshot["artifacts"].get(key)
    cert = snapshot["certificates"].get(run_id)
    if key not in inventory or not isinstance(manifest, dict) or not isinstance(cert, dict):
        return False
    try:
        value = json.loads(manifest["content"])
        return (
            value["status"] == "completed"
            and value["artifact_sha256"]["report.html"] == expected
            and cert.get("manifest_sha256") == manifest["sha256"]
            and cert.get("report_sha256") == expected
        )
    except (ValueError, TypeError, KeyError, UnicodeDecodeError):
        return False


def preview(root, *, proof, artifacts, runs, certificates, verified_archive_entries):
    """Identify independently matching completed reports without modifying storage."""
    root = Path(root)
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ValueError("An absolute non-symlink source directory is required")
    inventory = verify_inventory(proof, artifacts)
    eligible = []
    excluded = 0
    for path in sorted(root.iterdir(), key=lambda value: value.name):
        try:
            run_id = str(UUID(path.name))
        except ValueError:
            continue
        if path.name != run_id:
            continue
        if path.is_symlink() or not path.is_dir():
            raise ValueError("Invalid legacy run directory")
        evaluation = path / "evaluation"
        if evaluation.is_symlink():
            raise ValueError("Invalid legacy evaluation directory")
        if evaluation.is_dir() and any(
            child.name.startswith(".html-quarantine-") for child in evaluation.iterdir()
        ):
            raise ValueError("An incomplete HTML quarantine needs manual review")
        report = evaluation / "report.html"
        if not report.exists() and not report.is_symlink():
            continue
        run_hex = UUID(run_id).hex
        cert = certificates.get(run_id)
        manifest = artifacts.get((run_hex, "evaluation/manifest.json"))
        archived = verified_archive_entries.get(f"{run_id}/evaluation/report.html")
        if (
            not isinstance(archived, dict)
            or archived.get("kind") != "file"
            or archived.get("stream_verified") is not True
        ):
            excluded += 1
            continue
        status = runs.get(run_id)
        if status == "COMPLETED":
            if (
                not isinstance(cert, dict)
                or (run_hex, "evaluation/manifest.json") not in inventory
                or not isinstance(manifest, dict)
            ):
                excluded += 1
                continue
            category = "completed_verified"
        elif status in TERMINAL_INCOMPLETE:
            category = "incomplete"
        elif run_id not in runs:
            category = "orphan"
        else:
            excluded += 1
            continue
        try:
            expected = archived["sha256"]
            actual, size = html_hash(root, run_id)
            if (
                not _digest(expected)
                or actual != expected
                or type(archived.get("size")) is not int
                or archived["size"] != size
            ):
                excluded += 1
                continue
            if category == "completed_verified":
                value = json.loads(manifest["content"])
                if (
                    value["status"] != "completed"
                    or value["artifact_sha256"]["report.html"] != expected
                    or cert.get("manifest_sha256") != manifest["sha256"]
                    or cert.get("report_sha256") != expected
                ):
                    excluded += 1
                    continue
        except (OSError, TypeError, ValueError, KeyError, UnicodeDecodeError):
            excluded += 1
            continue
        eligible.append({"run_id": run_id, "sha256": actual, "size": size, "category": category})
    return {"eligible": eligible, "excluded": excluded, "deletion_supported": False}
