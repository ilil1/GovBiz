"""Conservative storage preflight for encrypted Compose snapshots."""

import os
import stat
from pathlib import Path

from infrastructure.compose.scripts import ops_compose_maintenance_key as keys
from infrastructure.compose.scripts import ops_compose_maintenance_sections as sections
from infrastructure.compose.scripts import ops_compose_maintenance_volume as volume

# Leave room for filesystem metadata and concurrent non-backup activity.
HEADROOM = 128 * 1024 * 1024
MAX_SQL = 128 * 1024 * 1024


def estimate(mysql_bytes, stores, *, metadata_bytes):
    """Bound base64/JSON records, section framing, ciphertext and a staged copy."""
    if type(mysql_bytes) is not int or not 0 < mysql_bytes <= MAX_SQL:
        raise ValueError("Invalid database dump size")
    if set(stores) != {"results", "evidence", "prefect"}:
        raise ValueError("All three store sizes are required")
    if type(metadata_bytes) is not int or not 0 <= metadata_bytes <= MAX_SQL:
        raise ValueError("Invalid encrypted metadata size")
    plain = mysql_bytes + metadata_bytes + 4096
    for entry in stores.values():
        if not isinstance(entry, dict) or set(entry) != {"bytes", "entries"}:
            raise ValueError("Invalid store size")
        size, count = entry["bytes"], entry["entries"]
        if (
            type(size) is not int
            or not 0 <= size <= volume.MAX_BYTES
            or type(count) is not int
            or not 1 <= count <= volume.MAX_ENTRIES
        ):
            raise ValueError("Store exceeds the safe archive bounds")
        # JSON escaped path/metadata up to 8192 bytes per entry, base64 padding
        # up to 4 bytes per data chunk, and per-chunk JSON syntax up to 32 bytes.
        chunks = (size + volume.CHUNK - 1) // volume.CHUNK + count
        plain += 4 * ((size + 2) // 3) + 8192 * count + 36 * chunks
    # Each encrypted plaintext chunk also has a 4-byte frame and each section a trailer.
    plain += 4 * ((plain + sections.CHUNK - 1) // sections.CHUNK) + 512
    if plain > sections.MAX_BYTES:
        raise ValueError("Estimated archive exceeds streaming plaintext limit")
    ciphertext = plain + 512
    return {
        "max_plain_bytes": plain,
        "max_ciphertext_bytes": ciphertext,
        "required_free_bytes": 2 * ciphertext + HEADROOM,
    }


def check_destination(directory, key_file, output, *, host_free_bytes, required_free_bytes):
    """Require a private ext4 directory and both WSL and host free-space bounds."""
    directory = Path(directory).resolve(strict=True)
    info = directory.stat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & 0o077
        or keys.mount_type(directory, Path("/proc/self/mountinfo").read_text()) != "ext4"
    ):
        raise ValueError("Archive directory must be private WSL/Linux ext4")
    output = Path(output)
    if output.parent.resolve(strict=True) != directory or output.exists() or output.is_symlink():
        raise ValueError("Choose a new file inside the private archive directory")
    key_file = Path(key_file).resolve(strict=True)
    if output == key_file:
        raise ValueError("Archive and key must be separate files")
    if type(required_free_bytes) is not int or required_free_bytes < HEADROOM:
        raise ValueError("A bounded archive size estimate is required")
    if type(host_free_bytes) is not int or host_free_bytes < 0:
        raise ValueError("An independently checked host free-space value is required")
    stats = os.statvfs(directory)
    filesystem_free = stats.f_bavail * stats.f_frsize
    if min(filesystem_free, host_free_bytes) < required_free_bytes:
        raise ValueError("Insufficient space for encrypted archive and verification staging")
    return {"filesystem_free_bytes": filesystem_free, "host_free_bytes": host_free_bytes}
