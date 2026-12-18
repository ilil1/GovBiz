"""Guarded streaming copy of an authenticated backup outside Docker storage.

The caller must independently pin and authenticate the source helper, and pass
its verified archive hash and length. This module never starts Docker or logs data.
"""

import hashlib
import os
import re
import stat
from pathlib import Path
from uuid import uuid4

from infrastructure.compose.scripts import ops_compose_maintenance_key as keys

EXTERNAL_COPY_VERIFIED = True
_HEX = re.compile(r"^[a-f0-9]{64}$")
_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")


def _private_directory(path):
    path = Path(path)
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("Private directory must be an absolute non-symlink path")
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError("Private directory permissions are invalid")
        actual = Path(f"/proc/self/fd/{fd}").resolve(strict=True)
        if keys.mount_type(actual, Path("/proc/self/mountinfo").read_text()) != "ext4":
            raise ValueError("External copy must use WSL/Linux ext4")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _publish_stream(directory, name, source, expected_size, expected_digest):
    if (
        not _NAME.fullmatch(name)
        or type(expected_size) is not int
        or expected_size <= 0
        or not _HEX.fullmatch(expected_digest)
    ):
        raise ValueError("Invalid external copy parameters")
    temporary = ".external-copy-" + uuid4().hex
    fd = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
        dir_fd=directory,
    )
    linked = False
    try:
        digest = hashlib.sha256()
        size = 0
        while chunk := source.read(65536):
            if not isinstance(chunk, bytes):
                raise ValueError("Invalid byte stream")
            size += len(chunk)
            if size > expected_size:
                raise ValueError("External source exceeds verified size")
            digest.update(chunk)
            view = memoryview(chunk)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise OSError("Incomplete copy")
                view = view[written:]
        if size != expected_size or digest.hexdigest() != expected_digest:
            raise ValueError("External source differs from verified backup")
        os.fsync(fd)
        # Hard-link creation refuses to replace a pre-existing destination.
        os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        linked = True
        os.fsync(directory)
    finally:
        os.close(fd)
        os.unlink(temporary, dir_fd=directory)
        os.fsync(directory)
    # Reopen and hash the published bytes independently of the input stream.
    check = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
    try:
        info = os.fstat(check)
        if (
            not linked
            or not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("External copy identity is invalid")
        digest = hashlib.sha256()
        size = 0
        while chunk := os.read(check, 65536):
            size += len(chunk)
            digest.update(chunk)
        after = os.fstat(check)
        if (
            size != expected_size
            or digest.hexdigest() != expected_digest
            or (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
        ):
            raise ValueError("External copy verification failed")
    finally:
        os.close(check)


def publish(
    archive_dir,
    key_dir,
    *,
    archive_name,
    key_name,
    archive_stream,
    key_stream,
    archive_size,
    archive_sha256,
    key_sha256,
    host_free_bytes,
    docker_free_bytes,
    authenticated_source=False,
):
    """Copy a previously authenticated encrypted archive and its separately stored key.

    On failure, any committed complete copy is preserved; temporary files are
    removed. The caller must verify the copied archive with the copied key and
    perform a real restore before using it as an operational backup.
    """
    if not EXTERNAL_COPY_VERIFIED or authenticated_source is not True:
        raise ValueError("External backup copy is disabled until independently verified")
    archive_fd = _private_directory(archive_dir)
    try:
        key_fd = _private_directory(key_dir)
    except BaseException:
        os.close(archive_fd)
        raise
    try:
        a, b = os.fstat(archive_fd), os.fstat(key_fd)
        if (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino):
            raise ValueError("Backup and key require separate private directories")
        if (
            type(host_free_bytes) is not int
            or type(docker_free_bytes) is not int
            or type(archive_size) is not int
            or archive_size <= 0
        ):
            raise ValueError("Verified available space is required")
        available = os.fstatvfs(archive_fd)
        external_free = available.f_bavail * available.f_frsize
        # The original archive already consumes space when free space is measured.
        # Only the external copy and the verifier staging file remain to allocate.
        headroom = 128 * 1024 * 1024
        required = 2 * archive_size + headroom
        if min(host_free_bytes, external_free) < required or docker_free_bytes < headroom:
            raise ValueError("Insufficient free space for backup copies and restore")
        key = key_stream.read(258)
        if not isinstance(key, bytes) or re.fullmatch(rb"[a-f0-9]{64}\n?", key) is None:
            raise ValueError("Invalid backup key")
        if not isinstance(key_sha256, str) or hashlib.sha256(key).hexdigest() != key_sha256:
            raise ValueError("Source key differs")
        import io

        _publish_stream(archive_fd, archive_name, archive_stream, archive_size, archive_sha256)
        _publish_stream(key_fd, key_name, io.BytesIO(key), len(key), key_sha256)
        return {"status": "COPIED", "archive_bytes": archive_size}
    finally:
        os.close(key_fd)
        os.close(archive_fd)
