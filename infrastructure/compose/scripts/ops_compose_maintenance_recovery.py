"""Authenticated recovery journal for interrupted Compose maintenance."""

import json
import os
import stat
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from uuid import UUID

from infrastructure.compose.scripts import ops_compose_maintenance_key as keys
from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_maintenance_schedule as schedule

storage = quiet.storage
SERVICES = quiet.WRITER_SERVICES
_HELD_LOCKS = ContextVar("govbiz_maintenance_locks", default={})


def _validate(record):
    required = {
        "version",
        "project",
        "identities",
        "results_volume",
        "prefect_volume",
        "running",
        "fingerprints",
        "accepting",
        "admission_version",
        "pause_id",
        "resume_id",
        "window_minutes",
    }
    if not isinstance(record, dict) or set(record) != required or record["version"] != 1:
        raise ValueError("Unsupported maintenance recovery journal")
    if (
        type(record["accepting"]) is not bool
        or type(record["admission_version"]) is not int
        or record["admission_version"] < 0
        or set(record["running"]) != set(SERVICES)
        or any(type(value) is not bool for value in record["running"].values())
        or not record["running"]["ops-service"]
        or type(record["window_minutes"]) is not int
        or not 5 <= record["window_minutes"] <= 120
    ):
        raise ValueError("Invalid maintenance recovery state")
    for key in ("pause_id", "resume_id"):
        if str(UUID(record[key])) != record[key]:
            raise ValueError("Invalid maintenance request identity")
    if record["pause_id"] == record["resume_id"]:
        raise ValueError("Maintenance request identities must differ")
    if not isinstance(record["fingerprints"], dict):
        raise ValueError("Missing source fingerprints")
    return record


def private_path(path):
    path = Path(path)
    parent = path.parent.resolve(strict=True)
    info = parent.stat()
    if (
        info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & 0o077
        or keys.mount_type(parent, Path("/proc/self/mountinfo").read_text()) != "ext4"
    ):
        raise ValueError("Recovery journal needs a private ext4 directory")
    return parent / path.name


@contextmanager
def journal_lock(path):
    """Serialize apply and recovery without deleting or replacing their lock inode."""
    import fcntl

    path = private_path(str(path) + ".lock")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
            or info.st_size != 0
        ):
            raise ValueError("Invalid maintenance journal lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Maintenance journal is already in use") from None
        try:
            current = path.lstat()
            if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
                raise ValueError("Maintenance journal lock changed")
            held = dict(_HELD_LOCKS.get())
            held[str(path)] = (fd, info.st_dev, info.st_ino, os.getpid())
            token = _HELD_LOCKS.set(held)
            try:
                yield
            finally:
                _HELD_LOCKS.reset(token)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def require_journal_lock(path):
    """Require this process to hold the exact journal lock inode."""
    lock = private_path(str(path) + ".lock")
    held = _HELD_LOCKS.get().get(str(lock))
    if held is None or held[3] != os.getpid():
        raise ValueError("The maintenance journal lock is not held")
    try:
        info = os.fstat(held[0])
        named = lock.lstat()
    except OSError:
        raise ValueError("The maintenance journal lock is unavailable") from None
    if (
        (info.st_dev, info.st_ino) != (held[1], held[2])
        or (named.st_dev, named.st_ino) != (held[1], held[2])
        or not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
        or info.st_size != 0
    ):
        raise ValueError("The maintenance journal lock changed")


def write_journal(path, key, record):
    path = private_path(path)
    raw = storage.seal(_validate(record), key)
    storage.exclusive(path, raw)
    info = path.lstat()
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return (info.st_dev, info.st_ino)


def read_journal(path, key):
    path = private_path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as source:
        actual_path = Path(f"/proc/self/fd/{source.fileno()}").resolve(strict=True)
        if keys.mount_type(actual_path, Path("/proc/self/mountinfo").read_text()) != "ext4":
            raise ValueError("Recovery journal must use ext4")
        info = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
        ):
            raise ValueError("Invalid private recovery journal")
        raw = source.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("Recovery journal exceeds size limit")
    return _validate(storage.open_payload(raw, key)), (info.st_dev, info.st_ino)


def remove_journal(path, identity):
    path = private_path(path)
    info = path.lstat()
    if (info.st_dev, info.st_ino) != tuple(identity) or not stat.S_ISREG(info.st_mode):
        raise ValueError("Recovery journal identity changed")
    path.unlink()


def fingerprints(source):
    return {
        name: source[name].get("_maintenance_volume_fingerprint")
        for name in ("evaluation-runner", "prefect", "ops-mysql")
    }


def _audit(query, request_id):
    identity = UUID(request_id)
    raw = query(
        "SELECT JSON_OBJECT('version',version,'previous',previous_accepting,"
        "'accepting',accepting,'actor',actor,'reason',reason) "
        "FROM evaluations_evaluationadmissionchange "
        f"WHERE request_id='{identity.hex}';"
    )
    if not raw:
        return None
    if "\n" in raw:
        raise ValueError("Duplicate admission audit")
    return json.loads(raw)


def _gate_state(query):
    raw = query(
        "SELECT JSON_OBJECT('version',version,'accepting',accepting) "
        "FROM evaluations_evaluationadmission WHERE id=1;"
    )
    if not raw:
        return {"version": 0, "accepting": 1}
    if "\n" in raw:
        raise ValueError("Invalid admission state")
    row = json.loads(raw)
    if type(row.get("version")) is not int or row.get("accepting") not in (0, 1):
        raise ValueError("Invalid admission state")
    return row


def recovery_plan(record, source, query):
    """Reject conflicts before starting a service or changing a gate."""
    _validate(record)
    if fingerprints(source) != record["fingerprints"]:
        raise ValueError("Source volume fingerprint changed")
    for service in SERVICES:
        if not record["running"][service] and source[service]["State"]["Running"]:
            raise ValueError("A previously stopped service is now running")
    current = _gate_state(query)
    pause = _audit(query, record["pause_id"])
    resume = _audit(query, record["resume_id"])
    from infrastructure.compose.scripts.ops_compose_maintenance_operation import ACTOR, PAUSE_REASON, RESUME_REASON

    version = record["admission_version"]
    needs_resume = False
    if record["accepting"]:
        if current == {"version": version, "accepting": 1} and pause is None and resume is None:
            pass
        elif (
            current == {"version": version + 1, "accepting": 0}
            and pause
            == {
                "version": version + 1,
                "previous": 1,
                "accepting": 0,
                "actor": ACTOR,
                "reason": PAUSE_REASON,
            }
            and resume is None
        ):
            needs_resume = True
        elif (
            current == {"version": version + 2, "accepting": 1}
            and pause
            == {
                "version": version + 1,
                "previous": 1,
                "accepting": 0,
                "actor": ACTOR,
                "reason": PAUSE_REASON,
            }
            and resume
            == {
                "version": version + 2,
                "previous": 0,
                "accepting": 1,
                "actor": ACTOR,
                "reason": RESUME_REASON,
            }
        ):
            pass
        else:
            raise ValueError("Admission audit conflicts with the recovery journal")
    elif current != {"version": version, "accepting": 0} or pause is not None or resume is not None:
        raise ValueError("Originally paused admission changed")
    if record["running"]["ops-sync"]:
        schedule.guard_window(query, minutes=record["window_minutes"])
    return {"needs_resume": needs_resume, "resume_expected_version": version + 1}


def recover(path, key_file):
    """Explicit recovery; preserve journal on every incomplete or conflicting attempt."""
    from infrastructure.compose.scripts.ops_compose_maintenance_operation import SYNC_RECOVERY_VERIFIED

    if not SYNC_RECOVERY_VERIFIED:
        raise ValueError("Automatic recovery is disabled until scheduler concurrency is verified")
    key = keys.read_private_key(key_file)
    with journal_lock(path):
        return _recover_locked(path, key)


def _recover_locked(path, key):
    from infrastructure.compose.scripts.ops_compose_maintenance_api_last import restore_api_last
    from infrastructure.compose.scripts.ops_compose_maintenance_capture import mysql_query

    suffix = ".recovery"
    if not str(path).endswith(suffix):
        raise ValueError("Unexpected maintenance journal name")
    output = str(path)[: -len(suffix)]
    from infrastructure.compose.scripts.ops_compose_release_journal import guard_original_recovery

    guard_original_recovery(output)
    record, journal_id = read_journal(path, key)
    ids = record["identities"]
    source = quiet.inspect_source(
        record["project"], ids, record["results_volume"], record["prefect_volume"]
    )
    query = mysql_query(ids["ops-mysql"], "govbiz_ops_llmops")
    recovery_plan(record, source, query)
    from infrastructure.compose.scripts.ops_compose_upgrade_helper import require_settled

    for helper_suffix in (
        "",
        ".cleanup-preview",
        ".precommit-inspect",
        ".cutover-inspect",
        ".runtime-inspect",
    ):
        require_settled(output + helper_suffix, key, query, ids["ops-mysql"])
    restore_api_last(record, query)
    remove_journal(path, journal_id)
    return {"status": "RESTORED", "admission_accepting": record["accepting"]}
