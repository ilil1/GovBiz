"""Read-only checks and explicit writer suspension for Compose maintenance backups.

This module does not change admission, schedules, reservations or database rows.
The caller must close admission through the audited management command first.
"""

import posixpath
import re
from contextlib import contextmanager

import ops_compose_maintenance_schedule as schedule
import ops_db_snapshot as database

storage = database.storage
WRITER_SERVICES = ("evaluation-runner", "ops-service", "ops-sync", "prefect")
ALL_SERVICES = (*WRITER_SERVICES, "ops-mysql")
HEX_ID = re.compile(r"[a-f0-9]{64}")
PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")


def _host_path(value):
    """Normalize Docker Desktop's Windows bind-source paths without touching them."""
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("Invalid evidence bind source")
    value = value.replace("\\", "/")
    match = re.match(r"^/(?:run/desktop/mnt/host|mnt)/([a-zA-Z])(?:/|$)", value)
    if match:
        value = match.group(1) + ":/" + value[match.end() :]
    if re.match(r"^[a-zA-Z]:/", value):
        value = posixpath.normpath(value).casefold()
    elif value.startswith("/"):
        value = posixpath.normpath(value)
    else:
        raise ValueError("Evidence bind source must be absolute")
    return value.rstrip("/")


def _evidence_source(items):
    """Require the local project evidence bind, not an image directory or remote store."""
    expected = None
    for service in ("ops-service", "ops-sync"):
        item = items[service]
        labels = item["Config"].get("Labels") or {}
        workdir = _host_path(labels.get("com.docker.compose.project.working_dir"))
        if not workdir.endswith("/infrastructure/llmops"):
            raise ValueError("Unexpected Compose project directory")
        root = workdir[: -len("/infrastructure/llmops")]
        source = root + "/pipelines/evals/support_program_evidence/datasets"
        env = item["Config"].get("Env") or []
        evidence = [row.split("=", 1)[1] for row in env if row.startswith("LLMOPS_EVIDENCE_DIR=")]
        remote = [row.split("=", 1)[1] for row in env if row.startswith("LLMOPS_ARTIFACT_URL=")]
        if evidence != ["/evaluation-data"] or len(remote) > 1 or any(remote):
            raise ValueError("Unsupported evaluation evidence configuration")
        mounts = [row for row in item["Mounts"] if row.get("Destination") == "/evaluation-data"]
        if any(
            isinstance(row.get("Destination"), str)
            and row["Destination"].startswith("/evaluation-data/")
            for row in item["Mounts"]
        ):
            raise ValueError("Nested evidence mounts are unsupported")
        if (
            len(mounts) != 1
            or mounts[0].get("Type") != "bind"
            or mounts[0].get("RW") is not False
            or _host_path(mounts[0].get("Source")) != source
        ):
            raise ValueError("Expected read-only project evidence bind is missing")
        if expected is not None and expected != source:
            raise ValueError("Compose evidence sources differ")
        expected = source
    return expected


def _check_evidence_writers(source):
    """Reject overlapping writable Docker binds; host writes are detected by rescanning."""
    identities = storage.run(["docker", "ps", "-q", "--no-trunc"]).decode().split()
    for identity in identities:
        if not HEX_ID.fullmatch(identity):
            raise ValueError("Invalid container identity during evidence inspection")
        item = storage.inspect(identity)
        if not item["State"]["Running"]:
            continue
        for mount in item["Mounts"]:
            if mount.get("Type") != "bind" or not mount.get("RW"):
                continue
            other = _host_path(mount.get("Source"))
            if other == source or other.startswith(source + "/") or source.startswith(other + "/"):
                raise ValueError("A running container can write the evidence source")


def inspect_source(project, identities, results_volume, prefect_volume):
    """Pin service identity, mounts and writable-volume consumers without outputting env."""
    if not PROJECT.fullmatch(project) or set(identities) != set(ALL_SERVICES):
        raise ValueError("Invalid Compose maintenance target")
    if len(set(identities.values())) != len(ALL_SERVICES) or any(
        not HEX_ID.fullmatch(value) for value in identities.values()
    ):
        raise ValueError("Each service requires a distinct full container ID")
    if results_volume != project + "_ops-results" or prefect_volume != project + "_prefect-data":
        raise ValueError("Unexpected Compose volume names")
    items = {}
    for service, identity in identities.items():
        item = storage.inspect(identity)
        labels = item["Config"].get("Labels") or {}
        if (
            item["Id"] != identity
            or labels.get("com.docker.compose.project") != project
            or labels.get("com.docker.compose.service") != service
            or str(labels.get("com.docker.compose.oneoff", "false")).lower() != "false"
            or item["State"].get("Paused")
            or item["State"].get("Restarting")
        ):
            raise ValueError("Compose service identity or state changed")
        items[service] = item
    project_ids = (
        storage.run(
            [
                "docker",
                "ps",
                "-aq",
                "--no-trunc",
                "--filter",
                "label=com.docker.compose.project=" + project,
            ]
        )
        .decode()
        .split()
    )
    for identity in project_ids:
        if not HEX_ID.fullmatch(identity):
            raise ValueError("Invalid Compose project container identity")
        item = storage.inspect(identity)
        labels = item["Config"].get("Labels") or {}
        service = labels.get("com.docker.compose.service")
        if (
            labels.get("com.docker.compose.project") != project
            or item["Id"] != identity
            or (
                item["State"]["Running"]
                and service in {*WRITER_SERVICES, "ops-bootstrap", "runner"}
                and identity != identities.get(service)
            )
        ):
            raise ValueError("Unknown running Compose writer")
    if not items["ops-mysql"]["State"]["Running"]:
        raise ValueError("The source MySQL must remain running")
    evidence_source = _evidence_source(items)
    _check_evidence_writers(evidence_source)
    for name, service, target in (
        (results_volume, "evaluation-runner", "/results"),
        (prefect_volume, "prefect", "/var/lib/prefect"),
        (project + "_ops-mysql-data", "ops-mysql", "/var/lib/mysql"),
    ):
        volume = database.read_json(["docker", "volume", "inspect", name])[0]
        labels = volume.get("Labels") or {}
        if (
            volume.get("Name") != name
            or volume.get("Driver") != "local"
            or volume.get("Options")
            or not isinstance(volume.get("CreatedAt"), str)
            or not volume["CreatedAt"]
            or not isinstance(volume.get("Mountpoint"), str)
            or not volume["Mountpoint"]
        ):
            raise ValueError("Compose volume identity changed")
        project_label = labels.get("com.docker.compose.project")
        volume_label = labels.get("com.docker.compose.volume")
        expected_label = name[len(project) + 1 :]
        if not (
            (
                "com.docker.compose.project" not in labels
                and "com.docker.compose.volume" not in labels
            )
            or (project_label == project and volume_label == expected_label)
        ):
            raise ValueError("Compose volume ownership labels conflict")
        if any(
            isinstance(mount.get("Destination"), str)
            and mount["Destination"].startswith(target + "/")
            for mount in items[service]["Mounts"]
        ):
            raise ValueError("Nested source volume mounts are unsupported")
        mounted = [
            mount
            for mount in items[service]["Mounts"]
            if mount.get("Name") == name and mount.get("Destination") == target
        ]
        if (
            len(mounted) != 1
            or mounted[0].get("Type") != "volume"
            or mounted[0].get("RW") is not True
            or mounted[0].get("Source") != volume["Mountpoint"]
        ):
            raise ValueError("Expected writable owner mount is missing")
        items[service]["_maintenance_volume_fingerprint"] = {
            "name": volume["Name"],
            "driver": volume["Driver"],
            "created_at": volume["CreatedAt"],
            "mountpoint": volume["Mountpoint"],
            "labels": labels,
            "owner": identities[service],
            "source": mounted[0]["Source"],
        }
        consumers = (
            storage.run(["docker", "ps", "-aq", "--no-trunc", "--filter", "volume=" + name])
            .decode()
            .split()
        )
        for consumer in consumers:
            item = storage.inspect(consumer)
            attached = [mount for mount in item["Mounts"] if mount.get("Name") == name]
            if item["State"]["Running"] and any(mount.get("RW") for mount in attached):
                if consumer != identities[service]:
                    raise ValueError("An unexpected running container can write a source volume")
    return items


def _check_volume_fingerprints(initial, current):
    for service in ("evaluation-runner", "prefect", "ops-mysql"):
        original = initial[service].get("_maintenance_volume_fingerprint")
        observed = current[service].get("_maintenance_volume_fingerprint")
        if not isinstance(original, dict) or not original or original != observed:
            raise ValueError("Source volume fingerprint changed during maintenance")


def check_quiet(query):
    """Require an audited, already closed gate and no active jobs/events."""
    checks = (
        "SELECT version FROM evaluations_evaluationadmission WHERE id=1 AND accepting=0;",
        "SELECT COUNT(*) FROM evaluations_evaluationrun WHERE status NOT IN "
        "('COMPLETED','FAILED','CANCELLED','CRASHED','RESULT_ERROR');",
        "SELECT COUNT(*) FROM evaluations_evaluationscheduleoccurrence "
        "WHERE status NOT IN ('SUBMITTED','BLOCKED');",
        "SELECT COUNT(*) FROM information_schema.EVENTS "
        "WHERE EVENT_SCHEMA=DATABASE() AND STATUS='ENABLED';",
    )
    values = [query(statement) for statement in checks]
    if not values[0].isdecimal() or int(values[0]) < 1 or values[1:] != ["0", "0", "0"]:
        raise ValueError("Admission must be closed with no unfinished runs or active DB events")
    return int(values[0])


def check_no_user_sessions(query):
    """Reject in-flight DB work after the known source writers have stopped."""
    value = query(
        "SELECT COUNT(*) FROM information_schema.PROCESSLIST "
        "WHERE ID<>CONNECTION_ID() AND USER NOT IN ('event_scheduler','system user');"
    )
    if value != "0":
        raise ValueError("Database sessions remain after stopping source writers")


@contextmanager
def suspend_writers(
    project,
    identities,
    results_volume,
    prefect_volume,
    query,
    *,
    stop_writers=False,
    window_minutes=schedule.DEFAULT_MINUTES,
    defer_api_restore=False,
):
    """Stop pinned writers; deferred API recovery leaves every writer stopped."""
    if not stop_writers:
        raise ValueError("Writer suspension requires the explicit stop option")
    from ops_compose_maintenance_operation import SYNC_RECOVERY_VERIFIED

    if not SYNC_RECOVERY_VERIFIED:
        raise ValueError("Writer suspension is disabled until scheduler recovery is verified")
    source = inspect_source(project, identities, results_volume, prefect_volume)
    if source["ops-sync"]["State"]["Running"]:
        raise ValueError("Stop the schedule dispatcher before closing admission")
    admission_version = check_quiet(query)
    schedule.guard_window(query, minutes=window_minutes)
    running = [service for service in WRITER_SERVICES if source[service]["State"]["Running"]]
    stopped = []
    try:
        for service in running:
            identity = identities[service]
            current = storage.inspect(identity)
            if current["Id"] != identity or not current["State"]["Running"]:
                raise ValueError("Pinned writer changed before suspension")
            # Track before stop so even a timeout or partial failure is checked in finally.
            stopped.append(service)
            storage.run(["docker", "stop", "--time", "30", identity], timeout=45)
        frozen = inspect_source(project, identities, results_volume, prefect_volume)
        _check_volume_fingerprints(source, frozen)
        if any(frozen[service]["State"]["Running"] for service in WRITER_SERVICES):
            raise ValueError("A source writer did not stop")
        if check_quiet(query) != admission_version:
            raise ValueError("Admission version changed during suspension")
        schedule.guard_window(query, minutes=window_minutes)
        check_no_user_sessions(query)
        yield frozen
        if check_quiet(query) != admission_version:
            raise ValueError("Admission version changed during capture")
        schedule.guard_window(query, minutes=window_minutes)
        final = inspect_source(project, identities, results_volume, prefect_volume)
        _check_volume_fingerprints(source, final)
        if any(final[service]["State"]["Running"] for service in WRITER_SERVICES):
            raise ValueError("A source writer restarted during capture")
        check_no_user_sessions(query)
    finally:
        errors = []
        for service in reversed(stopped):
            if defer_api_restore:
                continue
            try:
                item = storage.inspect(identities[service])
                if item["Id"] != identities[service]:
                    raise ValueError("Pinned writer identity changed")
                if not item["State"]["Running"]:
                    storage.run(["docker", "start", identities[service]])
            except (ValueError, KeyError, TypeError, OSError):
                errors.append(service)
        if errors:
            raise ValueError("Failed to restore one or more original source writers")
