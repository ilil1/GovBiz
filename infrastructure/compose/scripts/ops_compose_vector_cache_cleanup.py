"""Read-only preview for the retired evaluation-only vector cache.

Only a separately authenticated and fully restored archive can establish evidence.
Deletion is deliberately unavailable until stopped-writer and mount boundaries are
verified by a production-equivalent integration test.
"""

import hashlib
import os
import re
import stat
from pathlib import Path

KEY = re.compile(r"^[a-f0-9]{64}\.json$")
DIGEST = re.compile(r"^[a-f0-9]{64}$")
MAX_FILE = 32 * 1024 * 1024


def preview(root, *, verified_archive_entries):
    """Compare only well-formed cache files and their authenticated backup hashes."""
    from govbiz_evaluation_contracts.vector_cache import validate

    root = Path(root)
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ValueError("An absolute non-symlink results directory is required")
    if not isinstance(verified_archive_entries, dict):
        raise TypeError("Authenticated cache evidence is required")
    evidence = {}
    for path, entry in verified_archive_entries.items():
        if not isinstance(path, str) or not path.startswith("vector-cache/"):
            raise ValueError("Invalid archived vector cache path")
        name = path.removeprefix("vector-cache/")
        if (
            not KEY.fullmatch(name)
            or not isinstance(entry, dict)
            or set(entry) != {"kind", "size", "sha256", "stream_verified"}
            or entry["kind"] != "file"
            or entry["stream_verified"] is not True
            or type(entry["size"]) is not int
            or not 0 < entry["size"] <= MAX_FILE
            or not isinstance(entry["sha256"], str)
            or not DIGEST.fullmatch(entry["sha256"])
        ):
            raise ValueError("Invalid authenticated cache evidence")
        evidence[name] = entry
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    root_fd = os.open(root, flags)
    try:
        try:
            cache_fd = os.open("vector-cache", flags, dir_fd=root_fd)
        except FileNotFoundError:
            if evidence:
                raise ValueError("Archived cache is missing from source") from None
            return {"files": [], "total_bytes": 0, "deletion_supported": False}
        try:
            before = os.fstat(cache_fd)
            names = sorted(entry.name for entry in os.scandir(cache_fd))
            if len(names) > 10000 or set(names) != set(evidence):
                raise ValueError("Source and authenticated cache inventories differ")
            files = []
            for name in names:
                if not KEY.fullmatch(name):
                    raise ValueError("Unknown vector cache entry")
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=cache_fd)
                try:
                    info = os.fstat(fd)
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_nlink != 1
                        or not 0 < info.st_size <= MAX_FILE
                    ):
                        raise ValueError("Invalid source vector cache file")
                    data = bytearray()
                    while chunk := os.read(fd, 65536):
                        data.extend(chunk)
                        if len(data) > MAX_FILE:
                            raise ValueError("Source vector cache exceeds size limit")
                    after = os.fstat(fd)

                    def fingerprint(value):
                        return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns)

                    digest = hashlib.sha256(data).hexdigest()
                    archived = evidence[name]
                    if (
                        fingerprint(info) != fingerprint(after)
                        or len(data) != info.st_size
                        or archived["size"] != info.st_size
                        or archived["sha256"] != digest
                    ):
                        raise ValueError("Source cache differs from authenticated backup")
                    validate(bytes(data), name.removesuffix(".json"))
                    files.append({"name": name, "sha256": digest, "size": len(data)})
                finally:
                    os.close(fd)
            after = os.fstat(cache_fd)
            if (before.st_dev, before.st_ino, before.st_mtime_ns) != (
                after.st_dev,
                after.st_ino,
                after.st_mtime_ns,
            ) or names != sorted(entry.name for entry in os.scandir(cache_fd)):
                raise ValueError("Source cache changed during verification")
            return {
                "files": files,
                "total_bytes": sum(item["size"] for item in files),
                "deletion_supported": False,
            }
        finally:
            os.close(cache_fd)
    finally:
        os.close(root_fd)


def preview_archive(root, *, archive, key_file, mysql_image, helper_image, host_free_bytes):
    """Authenticate and restore before deriving a read-only cleanup plan."""
    from infrastructure.compose.scripts import ops_compose_maintenance_key as keys
    from infrastructure.compose.scripts import ops_compose_maintenance_restore as restore

    key = keys.read_private_key(key_file)
    archive = restore._private_archive(Path(archive), Path(key_file), host_free_bytes)
    fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        before = os.fstat(fd)
        verified = restore.verify_archive(
            archive, key, mysql_image, helper_image, include_vector_cache_evidence=True
        )
        after, path_info = os.fstat(fd), archive.lstat()

        def fingerprint(value):
            return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns

        if verified.get("status") != "VERIFIED" or not (
            fingerprint(before) == fingerprint(after) == fingerprint(path_info)
        ):
            raise ValueError("Authenticated backup changed during verification")
        return preview(root, verified_archive_entries=verified["vector_cache_evidence"])
    finally:
        os.close(fd)
