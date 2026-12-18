"""Disabled preparation and ownership proof for a new cache recovery volume."""

import json
import re
from pathlib import Path
from uuid import uuid4
import sys

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from infrastructure.compose.scripts import ops_compose_maintenance_key as keys
from infrastructure.compose.scripts import ops_compose_maintenance_recovery as recovery
from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper

VOLUME_PREPARATION_VERIFIED = True
storage = helper.storage
IMAGE = re.compile(r"^sha256:[a-f0-9]{64}$")
ID = re.compile(r"^[a-f0-9]{64}$")
INIT = r"""
import os,stat
p='/recovery'
fd=os.open(p,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
 info=os.fstat(fd)
 if info.st_uid != 0 or os.listdir(fd): raise SystemExit(2)
 os.fchmod(fd,0o700);os.fchown(fd,10001,10001);os.fsync(fd)
 info=os.fstat(fd)
 if info.st_uid != 10001 or info.st_gid != 10001: raise SystemExit(3)
 if stat.S_IMODE(info.st_mode)!=0o700: raise SystemExit(3)
finally: os.close(fd)
print('READY')
"""
PROBE = r"""
import os,stat
fd=os.open('/recovery',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
 info=os.fstat(fd)
 if info.st_uid != 10001 or info.st_gid != 10001: raise SystemExit(2)
 if stat.S_IMODE(info.st_mode)!=0o700 or os.listdir(fd): raise SystemExit(2)
finally: os.close(fd)
print('READY')
"""


def _path(journal, suffix):
    return recovery.private_path(str(journal) + suffix)


def _inspect(volume, owner):
    value = json.loads(storage.run(["docker", "volume", "inspect", volume], timeout=30))
    if not isinstance(value, list) or len(value) != 1:
        raise ValueError("Invalid cache volume inspection")
    item = value[0]
    if (
        item.get("Name") != volume
        or item.get("Driver") != "local"
        or item.get("Options") not in (None, {})
        or item.get("Mountpoint") != "/var/lib/docker/volumes/" + volume + "/_data"
        or (item.get("Labels") or {}).get("ai.govbiz.cache-owner") != owner
    ):
        raise ValueError("Cache volume ownership differs")
    if storage.run(["docker", "ps", "-q", "--filter", "volume=" + volume], timeout=30).strip():
        raise ValueError("Cache volume has a running holder")


def _check_init(identity, image, volume, owner, *, finished):
    item = storage.inspect(identity)
    state = item.get("State") or {}
    cfg = item.get("Config") or {}
    host = item.get("HostConfig") or {}
    mounts = item.get("Mounts") or []
    matches = [m for m in mounts if m.get("Destination") == "/recovery"]
    if (
        item.get("Id") != identity
        or item.get("Image") != image
        or item.get("Name") != "/govbiz-cache-init-" + owner
        or (cfg.get("Labels") or {}).get("ai.govbiz.cache-init-owner") != owner
        or cfg.get("User") != "0:0"
        or cfg.get("Entrypoint") != ["python"]
        or cfg.get("Cmd") != ["-B", "-c", INIT]
        or set(host.get("CapDrop") or []) != {"ALL"}
        or {cap.removeprefix("CAP_") for cap in (host.get("CapAdd") or [])} != {"CHOWN"}
        or "no-new-privileges:true" not in (host.get("SecurityOpt") or [])
        or item.get("RestartCount") != 0
        or host.get("NetworkMode") != "none"
        or not host.get("ReadonlyRootfs")
        or host.get("RestartPolicy", {}).get("Name") not in {"", "no"}
        or len(mounts) != 1
        or len(matches) != 1
        or matches[0].get("Type") != "volume"
        or matches[0].get("Name") != volume
        or matches[0].get("RW") is not True
        or state.get("Running") is not False
    ):
        raise ValueError("Cache init helper identity differs")
    if finished and (
        state.get("Status") != "exited"
        or state.get("ExitCode") != 0
        or not state.get("FinishedAt")
        or state["FinishedAt"].startswith("0001-")
    ):
        raise ValueError("Cache init helper did not finish safely")
    if not finished and state.get("Status") != "created":
        raise ValueError("Cache init helper is not newly created")
    return state.get("FinishedAt")


def verify_identity(journal, key_file, *, volume, owner, expected_image=None):
    """Authenticate the exact volume and finished init helper without requiring emptiness."""
    key = keys.read_private_key(key_file)
    record = helper._read(_path(journal, ".cache-volume-ready"), key)
    if (
        not isinstance(record, dict)
        or set(record) != {"version", "owner", "volume", "image", "id", "finished_at"}
        or record["version"] != 1
        or record["owner"] != owner
        or record["volume"] != volume
        or not IMAGE.fullmatch(record["image"])
        or (expected_image is not None and record["image"] != expected_image)
        or not ID.fullmatch(record["id"])
    ):
        raise ValueError("Invalid cache volume readiness evidence")
    _inspect(volume, owner)
    if (
        _check_init(record["id"], record["image"], volume, owner, finished=True)
        != record["finished_at"]
    ):
        raise ValueError("Cache init helper has changed")
    return record


def verify_ready(journal, key_file, *, volume, owner, expected_image=None):
    """Also require the authenticated recovery volume to be empty and private."""
    record = verify_identity(
        journal, key_file, volume=volume, owner=owner, expected_image=expected_image
    )
    result = storage.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--user=10001:10001",
            "--mount",
            "type=volume,src=" + volume + ",dst=/recovery,readonly",
            "--entrypoint",
            "python",
            record["image"],
            "-B",
            "-c",
            PROBE,
        ],
        timeout=60,
    )
    if result.strip() != b"READY":
        raise ValueError("Cache recovery volume is not empty and private")
    _inspect(volume, owner)
    if (
        _check_init(record["id"], record["image"], volume, owner, finished=True)
        != record["finished_at"]
    ):
        raise ValueError("Cache init helper changed during verification")
    return {"status": "VERIFIED", "volume": volume, "owner": owner}


def prepare(journal, key_file, image):
    """Create only a new random labelled volume; uncertain work is never deleted."""
    if not VOLUME_PREPARATION_VERIFIED:
        raise ValueError("Cache volume preparation remains disabled")
    if not isinstance(image, str) or not IMAGE.fullmatch(image):
        raise ValueError("A pinned image is required")
    key = keys.read_private_key(key_file)
    owner = uuid4().hex
    volume = "govbiz-cache-" + owner
    with recovery.journal_lock(str(journal) + ".cache-volume"):
        if (
            storage.run(["docker", "image", "inspect", "--format", "{{.Id}}", image], timeout=30)
            .decode()
            .strip()
            != image
        ):
            raise ValueError("Cache helper image differs")
        names = (
            storage.run(
                [
                    "docker",
                    "volume",
                    "ls",
                    "--format",
                    "{{.Name}}",
                    "--filter",
                    "name=^" + volume + "$",
                ],
                timeout=30,
            )
            .decode()
            .splitlines()
        )
        if volume in names:
            raise ValueError("Cache recovery volume already exists")
        intent = {"version": 1, "owner": owner, "volume": volume, "image": image}
        helper._write(_path(journal, ".cache-volume-intent"), key, intent)
        created = (
            storage.run(
                ["docker", "volume", "create", "--label", "ai.govbiz.cache-owner=" + owner, volume],
                timeout=60,
            )
            .decode()
            .strip()
        )
        if created != volume:
            raise ValueError("Cache volume creation is uncertain")
        _inspect(volume, owner)
        helper._write(_path(journal, ".cache-volume-created"), key, intent)
        identity = (
            storage.run(
                [
                    "docker",
                    "create",
                    "--name",
                    "govbiz-cache-init-" + owner,
                    "--label",
                    "ai.govbiz.cache-init-owner=" + owner,
                    "--network",
                    "none",
                    "--read-only",
                    "--cap-drop=ALL",
                    "--cap-add=CHOWN",
                    "--security-opt=no-new-privileges:true",
                    "--user=0:0",
                    "--mount",
                    "type=volume,src=" + volume + ",dst=/recovery",
                    "--entrypoint",
                    "python",
                    image,
                    "-B",
                    "-c",
                    INIT,
                ],
                timeout=60,
            )
            .decode()
            .strip()
        )
        if not ID.fullmatch(identity):
            raise ValueError("Cache init helper creation is uncertain")
        helper._write(_path(journal, ".cache-volume-helper"), key, {**intent, "id": identity})
        _check_init(identity, image, volume, owner, finished=False)
        result = storage.run(["docker", "start", "--attach", identity], timeout=60)
        if result.strip() != b"READY":
            raise ValueError("Cache init helper failed")
        finished = _check_init(identity, image, volume, owner, finished=True)
        _inspect(volume, owner)
        ready = {**intent, "id": identity, "finished_at": finished}
        helper._write(_path(journal, ".cache-volume-ready"), key, ready)
        return verify_ready(journal, key_file, volume=volume, owner=owner, expected_image=image)


def inspect_preparation(journal, key_file):
    """Read authenticated pending evidence without changing any resources."""
    key = keys.read_private_key(key_file)
    intent = helper._read(_path(journal, ".cache-volume-intent"), key)
    if (
        not isinstance(intent, dict)
        or set(intent) != {"version", "owner", "volume", "image"}
        or intent["version"] != 1
        or not re.fullmatch(r"[a-f0-9]{32}", intent["owner"])
        or intent["volume"] != "govbiz-cache-" + intent["owner"]
        or not IMAGE.fullmatch(intent["image"])
    ):
        raise ValueError("Invalid cache volume preparation intent")
    status = "INTENT_RECORDED"
    missing = False
    for suffix, next_status in (
        (".cache-volume-created", "VOLUME_CREATED"),
        (".cache-volume-helper", "HELPER_RECORDED"),
        (".cache-volume-ready", "READY_RECORDED"),
    ):
        path = _path(journal, suffix)
        if path.is_symlink():
            raise ValueError("Invalid cache preparation record")
        if not path.exists():
            missing = True
            continue
        if missing:
            raise ValueError("Cache volume preparation records have a gap")
        record = helper._read(path, key)
        if not isinstance(record, dict) or any(
            record.get(field) != value for field, value in intent.items()
        ):
            raise ValueError("Cache volume preparation records disagree")
        status = next_status
    return {"status": status, "volume": intent["volume"], "owner": intent["owner"]}


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image")
    parser.add_argument("--journal", required=True, type=Path)
    parser.add_argument("--key-file", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--inspect", action="store_true")
    args = parser.parse_args()
    if not args.apply and not args.inspect:
        print(json.dumps({"status": "DISABLED_PREVIEW", "ready_to_create": False}))
        return
    if args.apply and args.image is None:
        parser.error("--apply requires --image")
    try:
        result = (
            inspect_preparation(args.journal, args.key_file)
            if args.inspect
            else prepare(args.journal, args.key_file, args.image)
        )
        print(json.dumps(result, sort_keys=True))
    except (ValueError, OSError):
        parser.exit(1, "Cache recovery volume preparation did not complete.\n")


if __name__ == "__main__":
    main()
