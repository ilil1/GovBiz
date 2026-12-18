"""Fail-closed ownership evidence for a future one-shot migration container.

An intent is persisted before Docker create and a separate identity record immediately
thereafter. If the identity is missing or process/session state is uncertain, callers
must keep the existing maintenance journal and every writer stopped.
"""

import hashlib
import json
import os
import re
import stat

from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_maintenance_recovery as recovery

storage = quiet.storage
OWNER = re.compile(r"^[a-f0-9]{32}$")
IDENTITY = re.compile(r"^[a-f0-9]{64}$")
IMAGE = re.compile(r"^sha256:[a-f0-9]{64}$")


def _paths(output):
    return (
        recovery.private_path(str(output) + ".migration-intent"),
        recovery.private_path(str(output) + ".migration-helper"),
    )


def _read(path, key):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
        ):
            raise ValueError("Invalid migration helper evidence")
        raw = source.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("Migration helper evidence exceeds limit")
    return storage.open_payload(raw, key)


def _write(path, key, payload):
    storage.exclusive(path, storage.seal(payload, key))
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_intent(output, key, owner, image):
    """Persist ownership before attempting Docker create; never replace evidence."""
    if not OWNER.fullmatch(owner) or not IMAGE.fullmatch(image):
        raise ValueError("Invalid migration helper identity")
    intent, identity = _paths(output)
    if os.path.lexists(identity) or os.path.lexists(str(output) + ".migration-success"):
        raise ValueError("Migration helper evidence already exists")
    _write(
        intent,
        key,
        {
            "version": 1,
            "owner": owner,
            "name": "govbiz-upgrade-" + owner,
            "image": image,
        },
    )


def write_identity(output, key, owner, identity):
    """Record the exact created container before starting it."""
    if not OWNER.fullmatch(owner) or not IDENTITY.fullmatch(identity):
        raise ValueError("Invalid migration helper identity")
    intent_path, identity_path = _paths(output)
    intent = _read(intent_path, key)
    if intent.get("owner") != owner or intent.get("name") != "govbiz-upgrade-" + owner:
        raise ValueError("Migration helper intent differs")
    _write(identity_path, key, {"version": 1, "owner": owner, "id": identity})


def write_success(output, key, report):
    """Persist proof only after a complete validated migration report was received."""
    base = {"status", "completed", "copied_files"}
    extended = base | {"state_sha256", "runs"}
    if (
        not isinstance(report, dict)
        or set(report) not in (base, extended)
        or report["status"] != "VERIFIED"
        or type(report["completed"]) is not int
        or type(report["copied_files"]) is not int
        or min(report["completed"], report["copied_files"]) < 0
    ):
        raise ValueError("Invalid migration success report")
    if set(report) == extended and (
        not isinstance(report["state_sha256"], str)
        or not re.fullmatch(r"[a-f0-9]{64}", report["state_sha256"])
        or type(report["runs"]) is not int
        or report["runs"] < report["completed"]
    ):
        raise ValueError("Invalid migration state evidence")
    intent_path, identity_path = _paths(output)
    intent = _read(intent_path, key)
    identity = _read(identity_path, key)
    if (
        not isinstance(intent, dict)
        or not isinstance(identity, dict)
        or identity.get("owner") != intent.get("owner")
    ):
        raise ValueError("Migration helper success identity differs")
    digest = hashlib.sha256(
        json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    path = recovery.private_path(str(output) + ".migration-success")
    payload = {
        "version": 1,
        "owner": identity["owner"],
        "id": identity["id"],
        "report_sha256": digest,
    }
    if set(report) == extended:
        payload.update(state_sha256=report["state_sha256"], runs=report["runs"])
    _write(path, key, payload)


def require_stopped(output, key, query, mysql_identity):
    """Confirm process and sessions ended; does not authorize writer recovery."""
    _require(output, key, query, mysql_identity, require_success=False)


def require_finished_for_recovery(output, key, query, mysql_identity):
    """Allow a separate recovery helper only after a failed helper has stopped."""
    _require(output, key, query, mysql_identity, require_success=False, allow_failure=True)


def require_settled(output, key, query, mysql_identity):
    """Authorize recovery only for a stopped helper with authenticated success."""
    from infrastructure.compose.scripts.ops_compose_vector_cache_journal import require_outcome

    require_outcome(output, key, query, mysql_identity)
    _require(output, key, query, mysql_identity, require_success=True)


def _require(output, key, query, mysql_identity, *, require_success, allow_failure=False):
    intent_name = str(output) + ".migration-intent"
    identity_name = str(output) + ".migration-helper"
    success_name = str(output) + ".migration-success"
    intent_exists = os.path.lexists(intent_name)
    identity_exists = os.path.lexists(identity_name)
    success_exists = os.path.lexists(success_name)
    if not intent_exists and not identity_exists and not success_exists:
        return
    intent_path, identity_path = _paths(output)
    if not intent_exists or not identity_exists:
        raise ValueError("Migration helper identity is uncertain; writers remain stopped")
    intent = _read(intent_path, key)
    record = _read(identity_path, key)
    if (
        not isinstance(intent, dict)
        or set(intent) != {"version", "owner", "name", "image"}
        or intent["version"] != 1
        or not isinstance(intent["owner"], str)
        or not OWNER.fullmatch(intent["owner"])
        or intent["name"] != "govbiz-upgrade-" + intent["owner"]
        or not isinstance(intent["image"], str)
        or not IMAGE.fullmatch(intent["image"])
        or not isinstance(record, dict)
        or set(record) != {"version", "owner", "id"}
        or record["version"] != 1
        or record["owner"] != intent["owner"]
        or not isinstance(record["id"], str)
        or not IDENTITY.fullmatch(record["id"])
        or not isinstance(mysql_identity, str)
        or not IDENTITY.fullmatch(mysql_identity)
    ):
        raise ValueError("Invalid migration helper evidence")

    def check_container():
        item = storage.inspect(record["id"])
        labels = item.get("Config", {}).get("Labels") or {}
        state = item.get("State") or {}
        host = item.get("HostConfig") or {}
        if (
            item.get("Id") != record["id"]
            or item.get("Name") != "/" + intent["name"]
            or item.get("Image") != intent["image"]
            or labels.get("ai.govbiz.migration-owner") != intent["owner"]
            or state.get("Running") is not False
            or state.get("Restarting") is not False
            or state.get("Status") != "exited"
            or (not allow_failure and state.get("ExitCode") != 0)
            or type(state.get("ExitCode")) is not int
            or not isinstance(state.get("FinishedAt"), str)
            or state["FinishedAt"].startswith("0001-")
            or not state["FinishedAt"]
            or host.get("RestartPolicy", {}).get("Name") not in {"", "no"}
            or host.get("NetworkMode") != "container:" + mysql_identity
        ):
            raise ValueError("Migration helper has not safely stopped; writers remain stopped")

    if require_success:
        if not success_exists:
            raise ValueError("Migration success is unverified; writers remain stopped")
        success = _read(recovery.private_path(success_name), key)
        if (
            not isinstance(success, dict)
            or set(success)
            not in (
                {"version", "owner", "id", "report_sha256"},
                {"version", "owner", "id", "report_sha256", "state_sha256", "runs"},
            )
            or success["version"] != 1
            or success["owner"] != intent["owner"]
            or success["id"] != record["id"]
            or not isinstance(success["report_sha256"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", success["report_sha256"])
            or (
                "state_sha256" in success
                and (
                    not isinstance(success["state_sha256"], str)
                    or not re.fullmatch(r"[a-f0-9]{64}", success["state_sha256"])
                    or type(success["runs"]) is not int
                    or success["runs"] < 0
                )
            )
        ):
            raise ValueError("Invalid migration success evidence")
    check_container()
    active = query(
        "SELECT COUNT(*) FROM information_schema.PROCESSLIST "
        "WHERE ID<>CONNECTION_ID() AND USER NOT IN ('event_scheduler','system user');"
    )
    if active != "0":
        raise ValueError("Database sessions remain; writers remain stopped")
    check_container()
