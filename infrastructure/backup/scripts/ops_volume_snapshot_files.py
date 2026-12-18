"""Bounded volume payloads; run only in a networkless helper with explicit mounts."""

import base64
import hashlib
import json
import os
import sys
from pathlib import Path, PurePosixPath

if __package__:
    from infrastructure.backup.scripts.ops_volume_restore_probe import (
        MAX_BYTES,
        MAX_ENTRIES,
        check_prefect,
        expected_runs,
        tree,
    )
else:  # Standalone probe injected into an isolated container.
    from ops_volume_restore_probe import MAX_BYTES, MAX_ENTRIES, check_prefect, expected_runs, tree


def validate(entries, *, allow_empty=False):
    if not isinstance(entries, dict) or not entries or len(entries) > MAX_ENTRIES:
        raise ValueError("Invalid volume inventory")
    total = 0
    files = 0
    for name, row in entries.items():
        path = PurePosixPath(name)
        if (
            path.as_posix() != name
            or path.is_absolute()
            or ".." in path.parts
            or "\\" in name
            or "\x00" in name
            or not isinstance(row, dict)
            or row.get("kind") not in {"file", "directory"}
        ):
            raise ValueError("Invalid volume path or entry")
        if (
            any(
                type(row.get(key)) is not int or row[key] < 0
                for key in ("mode", "uid", "gid", "mtime_ns", "size")
            )
            or row["mode"] > 0o777
        ):
            raise ValueError("Invalid volume metadata")
        if row["kind"] == "directory":
            if row.get("data") is not None or row.get("sha256") is not None or row["size"] != 0:
                raise ValueError("Directory cannot contain file data")
        else:
            raw = base64.b64decode(row["data"], validate=True)
            total += len(raw)
            files += 1
            if len(raw) != row["size"] or hashlib.sha256(raw).hexdigest() != row["sha256"]:
                raise ValueError("Invalid volume file digest")
        if total > MAX_BYTES:
            raise ValueError("Volume exceeds the supported size")
        for parent in path.parents:
            if entries.get(str(parent), {}).get("kind") != "directory":
                raise ValueError("Missing directory or file used as a directory")
    if entries.get(".", {}).get("kind") != "directory" or (not files and not allow_empty):
        raise ValueError("Volume needs a root directory and at least one file")
    return entries


def collect(root, *, allow_empty=False):
    before = tree(root)
    entries = {}
    for name, row in before.items():
        entries[name] = dict(row)
        if row["kind"] == "file":
            entries[name]["data"] = base64.b64encode((root / name).read_bytes()).decode()
    validate(entries, allow_empty=allow_empty)
    if tree(root) != before:
        raise ValueError("Source volume changed during collection")
    return entries


def restore(root, entries, kind, expected=None):
    validate(entries, allow_empty=kind == "results")
    if kind == "results" and results_inventory_empty(entries):
        if expected is None or any(
            row.get("result_store") != "database" for row in expected.values()
        ):
            raise ValueError("Empty result volume requires verified database evidence")
    if expected is not None:
        expected_runs(expected, allow_empty=True)
    if kind not in {"results", "prefect"}:
        raise ValueError("Unsupported store")
    if root.is_symlink() or not root.is_dir() or any(root.iterdir()):
        raise ValueError("Restore requires an empty separate directory")
    order = sorted(entries, key=lambda name: (len(PurePosixPath(name).parts), name))
    for name in order:
        row = entries[name]
        target = root / name
        if row["kind"] == "directory":
            target.mkdir(exist_ok=True)
        else:
            with target.open("xb") as outgoing:
                outgoing.write(base64.b64decode(row["data"], validate=True))
    for name in reversed(order):
        row = entries[name]
        target = root / name
        target.chmod(row["mode"])
        os.utime(target, ns=(row["mtime_ns"], row["mtime_ns"]))
        # After chown the helper no longer owns a non-root file. Preserve mode/time
        # first so restoration works with CHOWN and DAC_OVERRIDE, without FOWNER.
        os.chown(target, row["uid"], row["gid"])
    if collect(root, allow_empty=kind == "results") != entries:
        raise ValueError("Restored volume differs from the archive")
    result = {
        "status": "VERIFIED",
        "files": sum(row["kind"] == "file" for row in entries.values()),
        "bytes": sum(row["size"] for row in entries.values()),
        "tree_sha256": hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest(),
        "permissions_verified": True,
    }
    if kind == "prefect":
        # Inspect the writable disposable copy. Read-only SQLite still needs WAL/SHM;
        # immutable=1 would silently omit committed WAL data. No server is started.
        result.update(check_prefect(root, expected or {}))
    elif expected is not None:
        for request, evidence in expected.items():
            store = evidence.get("result_store", "filesystem-html")
            if store == "database":
                continue  # DB bytes were checked in the separately restored MySQL.
            names = (
                (("manifest.json", "manifest_sha256"), ("comparison.json", "comparison_sha256"))
                if store == "filesystem-json"
                else (("report.html", "report_sha256"),)
            )
            for name, digest_key in names:
                report = entries.get(request + "/evaluation/" + name, {})
                if report.get("sha256") != evidence[digest_key]:
                    raise ValueError(
                        "Restored completed report differs from the DB-linked artifact"
                    )
        result["matched_executions"] = len(expected)
    return result


def results_inventory_empty(entries):
    """A retained lock is not evidence that prior result bytes still exist."""
    import re
    from uuid import UUID

    def is_lock(name, row):
        match = re.fullmatch(r"\.journal/\.locks/([0-9a-f-]{36})\.lock", name)
        if not match or row.get("size") != 0:
            return False
        try:
            return str(UUID(match.group(1))) == match.group(1)
        except ValueError:
            return False

    return not any(
        row["kind"] == "file" and not is_lock(name, row) for name, row in entries.items()
    )


if __name__ == "__main__":
    if sys.argv[1] == "collect":
        print(
            json.dumps(
                collect(Path("/source"), allow_empty=sys.argv[2] == "results"), sort_keys=True
            )
        )
    elif sys.argv[1] == "restore":
        value = json.load(sys.stdin)
        print(
            json.dumps(
                restore(Path("/restore"), value["entries"], sys.argv[2], value.get("expected"))
            )
        )
    else:
        raise ValueError("Unsupported volume action")
