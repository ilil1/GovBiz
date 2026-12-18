"""Disabled staging primitives for backup-verified retired evaluation cache.

The caller must pin both mount identities and hold all writers stopped. The
recovery directory must reside on a separately durable, private test/backup
volume; it must outlive the helper container and any lost Docker response.
"""

import hashlib
import os
import stat
from pathlib import Path

if __package__:
    from infrastructure.compose.scripts import ops_compose_vector_cache_cleanup as cache
else:  # Standalone probe injected into an isolated container.
    import ops_compose_vector_cache_cleanup as cache

CACHE_STAGING_VERIFIED = False
_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _open_directory(path, *, private=False):
    path = Path(path)
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("An absolute non-symlink directory is required")
    fd = os.open(path, _FLAGS)
    info = os.fstat(fd)
    if private and (info.st_mode & 0o077 or info.st_uid != os.geteuid()):
        os.close(fd)
        raise ValueError("Recovery directory is not private")
    return fd


def _copy(source_dir, target_dir, name, size):
    source = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=source_dir)
    try:
        before = os.fstat(source)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size != size:
            raise ValueError("Cache source changed")
        target = os.open(
            name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=target_dir
        )
        try:
            count = 0
            while chunk := os.read(source, 65536):
                count += len(chunk)
                if count > size:
                    raise ValueError("Cache source grew")
                view = memoryview(chunk)
                while view:
                    view = view[os.write(target, view) :]
            os.fsync(target)
            after = os.fstat(source)
            if count != size or (
                before.st_dev,
                before.st_ino,
                before.st_size,
                before.st_mtime_ns,
            ) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
                raise ValueError("Cache source changed during copy")
        finally:
            os.close(target)
    finally:
        os.close(source)


def _check_enabled(verified_window):
    if not CACHE_STAGING_VERIFIED or verified_window is not True:
        raise ValueError("Cache staging is disabled until maintenance is verified")


def restore(root, recovery_root, *, evidence, verified_window=False):
    """Restore absent cache files without overwriting any existing file.

    A conflict or I/O error preserves recovery copies and must keep all writers
    stopped for manual recovery. An authenticated archive is still retained.
    """
    _check_enabled(verified_window)
    saved = cache.preview(recovery_root, verified_archive_entries=evidence)
    root_fd = _open_directory(root)
    recovery_fd = _open_directory(recovery_root, private=True)
    try:
        try:
            os.mkdir("vector-cache", 0o700, dir_fd=root_fd)
            os.fsync(root_fd)
        except FileExistsError:
            pass
        dst = os.open("vector-cache", _FLAGS, dir_fd=root_fd)
        src = os.open("vector-cache", _FLAGS, dir_fd=recovery_fd)
        try:
            present = set(os.listdir(dst))
            expected = {item["name"] for item in saved["files"]}
            if not present <= expected:
                raise ValueError("Unexpected source cache entry")
            # Validate all existing files before copying any missing files.
            for item in saved["files"]:
                if item["name"] not in present:
                    continue
                fd = os.open(item["name"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dst)
                try:
                    before = os.fstat(fd)
                    if (
                        not stat.S_ISREG(before.st_mode)
                        or before.st_nlink != 1
                        or before.st_size != item["size"]
                    ):
                        raise ValueError("Existing cache conflicts with recovery")
                    digest = hashlib.sha256()
                    while chunk := os.read(fd, 65536):
                        digest.update(chunk)
                    after = os.fstat(fd)
                    if digest.hexdigest() != item["sha256"] or (
                        before.st_dev,
                        before.st_ino,
                        before.st_size,
                        before.st_mtime_ns,
                    ) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
                        raise ValueError("Existing cache conflicts with recovery")
                finally:
                    os.close(fd)
            # Never overwrite or delete a pre-existing file, even if it differs.
            for item in saved["files"]:
                if item["name"] not in present:
                    _copy(src, dst, item["name"], item["size"])
            os.fsync(dst)
        finally:
            os.close(src)
            os.close(dst)
        cache.preview(root, verified_archive_entries=evidence)
    finally:
        os.close(recovery_fd)
        os.close(root_fd)


def stage(root, recovery_root, *, evidence, verified_window=False):
    """Durably copy verified files before removal; restore on any caught failure."""
    _check_enabled(verified_window)
    original = cache.preview(root, verified_archive_entries=evidence)
    root_fd = _open_directory(root)
    recovery_fd = _open_directory(recovery_root, private=True)
    removal_started = False
    try:
        if (
            os.fstat(root_fd).st_dev == os.fstat(recovery_fd).st_dev
            and os.fstat(root_fd).st_ino == os.fstat(recovery_fd).st_ino
        ):
            raise ValueError("Recovery directory aliases the results root")
        os.mkdir("vector-cache", 0o700, dir_fd=recovery_fd)
        os.fsync(recovery_fd)
        src = os.open("vector-cache", _FLAGS, dir_fd=root_fd)
        dst = os.open("vector-cache", _FLAGS, dir_fd=recovery_fd)
        try:
            for item in original["files"]:
                _copy(src, dst, item["name"], item["size"])
            os.fsync(dst)
        finally:
            os.close(dst)
            os.close(src)
        cache.preview(recovery_root, verified_archive_entries=evidence)
        cache.preview(root, verified_archive_entries=evidence)
        src = os.open("vector-cache", _FLAGS, dir_fd=root_fd)
        try:
            for item in original["files"]:
                removal_started = True
                os.unlink(item["name"], dir_fd=src)
            os.fsync(src)
        finally:
            os.close(src)
        removal_started = True
        os.rmdir("vector-cache", dir_fd=root_fd)
        os.fsync(root_fd)
        return {
            "status": "STAGED",
            "files": len(original["files"]),
            "bytes": original["total_bytes"],
        }
    except BaseException:
        if removal_started:
            restore(root, recovery_root, evidence=evidence, verified_window=verified_window)
        raise
    finally:
        os.close(recovery_fd)
        os.close(root_fd)
