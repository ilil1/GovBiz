"""Bounded JSONL volume stream. CLI restoration is confined to a tmpfs mount.

The stream is plaintext and must only be piped to the authenticated encryption
process or into a disposable networkless helper, never written as a file.
"""

import base64
import hashlib
import json
import os
import stat
import sys
from pathlib import Path, PurePosixPath

CHUNK = 256 * 1024
MAX_BYTES = 256 * 1024 * 1024
MAX_ENTRIES = 10000
MAX_LINE = 512 * 1024


def inventory(root):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Expected a regular source directory")
    entries = {}
    total = 0
    for path in [root, *sorted(root.rglob("*"))]:
        info = path.lstat()
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise ValueError("Links and special files are unsupported")
        if info.st_mode & 0o7000 or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1):
            raise ValueError("Unsafe source permissions or hard link")
        name = path.relative_to(root).as_posix()
        if (
            len(name.encode()) > 1024
            or "\\" in name
            or "\x00" in name
            or PurePosixPath(name).as_posix() != name
            or len(entries) >= MAX_ENTRIES
        ):
            raise ValueError("Volume entry limit exceeded")
        size = info.st_size if stat.S_ISREG(info.st_mode) else 0
        total += size
        if total > MAX_BYTES:
            raise ValueError("Volume size limit exceeded")
        entries[name] = {
            "kind": "file" if stat.S_ISREG(info.st_mode) else "directory",
            "mode": stat.S_IMODE(info.st_mode),
            "uid": info.st_uid,
            "gid": info.st_gid,
            "mtime_ns": info.st_mtime_ns,
            "size": size,
        }
    return entries


def _write(stream, value):
    stream.write(json.dumps(value, sort_keys=True, separators=(",", ":")).encode() + b"\n")


def capture(root, stream):
    """Write source metadata and bytes incrementally; reject concurrent changes."""
    root = Path(root)
    before = inventory(root)
    for name, info in before.items():
        _write(stream, {"entry": name, **info})
        if info["kind"] != "file":
            continue
        digest = hashlib.sha256()
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(root / name, flags), "rb") as source:
            opened = os.fstat(source.fileno())
            if not stat.S_ISREG(opened.st_mode) or opened.st_size != info["size"]:
                raise ValueError("Source file changed before read")
            read = 0
            while True:
                chunk = source.read(CHUNK)
                if not chunk:
                    break
                read += len(chunk)
                digest.update(chunk)
                _write(stream, {"chunk": base64.b64encode(chunk).decode("ascii")})
            after = os.fstat(source.fileno())
            if read != info["size"] or (opened.st_ino, opened.st_mtime_ns, opened.st_size) != (
                after.st_ino,
                after.st_mtime_ns,
                after.st_size,
            ):
                raise ValueError("Source file changed during read")
        _write(stream, {"sha256": digest.hexdigest()})
    if inventory(root) != before:
        raise ValueError("Source volume changed during capture")
    _write(stream, {"end": len(before)})


def _record(stream):
    raw = stream.readline(MAX_LINE + 1)
    if not raw or len(raw) > MAX_LINE or not raw.endswith(b"\n"):
        raise ValueError("Invalid volume stream record")
    record = json.loads(raw)
    if not isinstance(record, dict):
        raise ValueError("Invalid volume stream record")
    return record


def restore(root, stream):
    """Restore validated input into a new empty disposable directory."""
    root = Path(root)
    if root.is_symlink() or not root.is_dir() or any(root.iterdir()):
        raise ValueError("Restore needs an empty separate directory")
    seen = {}
    total = 0
    while True:
        row = _record(stream)
        if set(row) == {"end"}:
            if row["end"] != len(seen) or "." not in seen or stream.read(1):
                raise ValueError("Incomplete or trailing volume stream")
            break
        if set(row) != {"entry", "kind", "mode", "uid", "gid", "mtime_ns", "size"}:
            raise ValueError("Invalid volume stream entry")
        name = row["entry"]
        if not isinstance(name, str) or len(name.encode()) > 1024:
            raise ValueError("Invalid volume path")
        path = PurePosixPath(name)
        if (
            path.as_posix() != name
            or path.is_absolute()
            or ".." in path.parts
            or "\\" in name
            or "\x00" in name
            or name in seen
            or len(seen) >= MAX_ENTRIES
            or row["kind"] not in {"directory", "file"}
            or any(
                type(row[key]) is not int or row[key] < 0
                for key in ("mode", "uid", "gid", "mtime_ns", "size")
            )
            or row["mode"] > 0o777
            or (name == "." and row["kind"] != "directory")
            or (name != "." and seen.get(path.parent.as_posix(), {}).get("kind") != "directory")
        ):
            raise ValueError("Unsafe volume path or metadata")
        if row["kind"] == "directory" and row["size"] != 0:
            raise ValueError("Invalid directory size")
        total += row["size"]
        if total > MAX_BYTES:
            raise ValueError("Volume size limit exceeded")
        seen[name] = row
        target = root / name
        if row["kind"] == "directory":
            target.mkdir(exist_ok=name == ".")
            continue
        digest = hashlib.sha256()
        written = 0
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(target, flags, 0o600), "wb") as destination:
            while True:
                part = _record(stream)
                if set(part) == {"sha256"}:
                    if written != row["size"] or part["sha256"] != digest.hexdigest():
                        raise ValueError("Restored file digest differs")
                    break
                if set(part) != {"chunk"} or not isinstance(part["chunk"], str):
                    raise ValueError("Invalid volume chunk")
                data = base64.b64decode(part["chunk"], validate=True)
                if not data or len(data) > CHUNK or written + len(data) > row["size"]:
                    raise ValueError("Invalid volume chunk size")
                written += len(data)
                digest.update(data)
                destination.write(data)
    for name, row in reversed(list(seen.items())):
        target = root / name
        target.chmod(row["mode"])
        os.utime(target, ns=(row["mtime_ns"], row["mtime_ns"]))
        os.chown(target, row["uid"], row["gid"])
    if inventory(root) != {
        name: {key: value for key, value in row.items() if key != "entry"}
        for name, row in seen.items()
    }:
        raise ValueError("Restored volume inventory differs")
    return {"entries": len(seen), "bytes": total}


def assert_tmpfs(path):
    resolved = Path(path).resolve()
    matches = []
    for line in Path("/proc/mounts").read_text().splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        mount = Path(parts[1].replace("\\040", " "))
        if resolved == mount or mount in resolved.parents:
            matches.append((len(mount.parts), parts[2]))
    if not matches or max(matches)[1] != "tmpfs":
        raise ValueError("Restore destination must be on tmpfs")


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] in {
        "capture",
        "capture-results",
        "capture-evidence",
        "capture-prefect",
    }:
        root = {
            "capture": "/source",
            "capture-results": "/results",
            "capture-evidence": "/evaluation-data",
            "capture-prefect": "/var/lib/prefect",
        }[sys.argv[1]]
        capture(root, sys.stdout.buffer)
    elif sys.argv[1:] == ["restore"]:
        assert_tmpfs("/restore")
        result = restore("/restore", sys.stdin.buffer)
        print(json.dumps(result, sort_keys=True))
    else:
        raise ValueError("Unsupported volume operation")
