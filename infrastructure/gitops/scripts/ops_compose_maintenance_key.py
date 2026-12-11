"""Read a private snapshot key only from POSIX-protected WSL/Linux storage."""

import os
import re
import stat
from pathlib import Path


def mount_type(path, mountinfo):
    """Return the filesystem of the deepest containing Linux mount."""
    path = Path(path).resolve(strict=True)
    matches = []
    for line in mountinfo.splitlines():
        left, separator, right = line.partition(" - ")
        fields = left.split()
        if not separator or len(fields) < 5 or not right.split():
            raise ValueError("Malformed mount information")
        name = re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), fields[4])
        mount = Path(name)
        if path == mount or mount in path.parents:
            matches.append((len(mount.parts), right.split()[0]))
    if not matches:
        raise ValueError("Cannot verify key filesystem")
    return max(matches)[1]


def read_private_key(path):
    """Read without exposing bytes; reject DrvFs, links and shared directories."""
    if os.name != "posix":
        raise ValueError("Use a private WSL/Linux ext4 directory for the key")
    path = Path(path)
    parent = path.parent.resolve(strict=True)
    info = parent.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError("Key directory must be private and owned by the current user")
    if mount_type(parent, Path("/proc/self/mountinfo").read_text()) != "ext4":
        raise ValueError("Key directory must use a private WSL/Linux ext4 filesystem")
    fd = os.open(parent / path.name, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as source:
        actual_path = Path(f"/proc/self/fd/{source.fileno()}").resolve(strict=True)
        if mount_type(actual_path, Path("/proc/self/mountinfo").read_text()) != "ext4":
            raise ValueError("Key file must use a private WSL/Linux ext4 filesystem")
        info = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("Key must be an owned private 0600 regular file")
        value = source.read(257)
    if not re.fullmatch(rb"[a-f0-9]{64}\n?", value):
        raise ValueError("Invalid private snapshot key")
    return value
