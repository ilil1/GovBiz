"""Disabled authentication of stopped post-cutover writer identities."""

from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_maintenance_recovery as recovery
from infrastructure.compose.scripts import ops_compose_release_journal as journal
from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper
from infrastructure.compose.scripts.ops_compose_upgrade_handoff import _archive_fingerprint

RUNTIME_EVIDENCE_VERIFIED = True


def _state(output, key, identities, source, stop_output):
    if not RUNTIME_EVIDENCE_VERIFIED:
        raise ValueError("Post-cutover runtime verification remains disabled")
    marker = helper._read(recovery.private_path(str(output) + ".compose-cutover-commit"), key)
    runtime_path = recovery.private_path(str(output) + ".compose-cutover-runtime")
    runtime = helper._read(runtime_path, key)
    completion = helper._read(
        recovery.private_path(str(output) + ".compose-cutover-resume-success"), key
    )
    record, _ = recovery.read_journal(str(stop_output) + ".recovery", key)
    if (
        not isinstance(runtime, dict)
        or not isinstance(completion, dict)
        or set(completion)
        != {"version", "project", "backup", "identities", "runtime_sha256", "gate_version"}
        or completion["version"] != 1
        or completion["project"] != runtime.get("project")
        or completion["backup"] != runtime.get("backup")
        or completion["identities"] != identities
        or completion["runtime_sha256"] != _archive_fingerprint(runtime_path)[1]
        or type(completion["gate_version"]) is not int
        or not isinstance(marker, dict)
        or not isinstance(runtime, dict)
        or set(runtime)
        != {"version", "project", "backup", "identities", "snapshots", "state_sha256", "runs"}
        or runtime["version"] != 1
        or runtime["project"] != marker.get("project")
        or runtime["backup"] != marker.get("backup")
        or runtime["identities"] != identities
        or marker.get("identities") != identities
        or record["project"] != runtime["project"]
        or record["identities"] != identities
        or set(runtime["snapshots"]) != set(journal.SERVICES)
        or any(record["running"][name] is not True for name in journal.SERVICES)
        or _archive_fingerprint(output)[1] != runtime["backup"]
    ):
        raise ValueError("Runtime or maintenance evidence differs")
    current = quiet.inspect_source(
        runtime["project"], identities, record["results_volume"], record["prefect_volume"]
    )
    quiet._check_volume_fingerprints(source, current)
    snapshots = {}
    for service in journal.SERVICES:
        item = current[service]
        state = item.get("State") or {}
        prior = runtime["snapshots"][service]
        if (
            not isinstance(prior, dict)
            or set(prior) != {"image", "started_at", "restart_count"}
            or item.get("Id") != identities[service]
            or item.get("Image") != prior["image"]
            or state.get("Status") != "exited"
            or state.get("Running") is not False
            or state.get("Restarting") is not False
            or state.get("StartedAt") != prior["started_at"]
            or not isinstance(prior["started_at"], str)
            or not prior["started_at"]
            or item.get("RestartCount") != prior["restart_count"]
            or type(prior["restart_count"]) is not int
            or state.get("ExitCode") not in (0, 143)
            or type(state.get("ExitCode")) is not int
            or not isinstance(state.get("FinishedAt"), str)
            or state["FinishedAt"] <= prior["started_at"]
        ):
            raise ValueError("Stopped runtime identity or state differs")
        snapshots[service] = {
            "started_at": prior["started_at"],
            "finished_at": state["FinishedAt"],
            "restart_count": prior["restart_count"],
            "exit_code": state["ExitCode"],
        }
    return runtime, record, current, snapshots


def record_stopped_runtime(output, key, *, identities, source, stop_output):
    """Record a stopped boundary under the same nonblocking maintenance lock."""
    if not RUNTIME_EVIDENCE_VERIFIED:
        raise ValueError("Post-cutover runtime verification remains disabled")
    with recovery.journal_lock(str(stop_output) + ".recovery"):
        return _record_stopped_locked(
            output, key, identities=identities, source=source, stop_output=stop_output
        )


def _record_stopped_locked(output, key, *, identities, source, stop_output):
    """Internal only: caller owns the stop maintenance lock."""
    recovery.require_journal_lock(str(stop_output) + ".recovery")
    runtime, _record, current, snapshots = _state(output, key, identities, source, stop_output)
    runtime_hash = _archive_fingerprint(
        recovery.private_path(str(output) + ".compose-cutover-runtime")
    )[1]
    journal_hash = _archive_fingerprint(recovery.private_path(str(stop_output) + ".recovery"))[1]
    payload = {
        "version": 1,
        "project": runtime["project"],
        "backup": runtime["backup"],
        "identities": identities,
        "runtime_sha256": runtime_hash,
        "journal_sha256": journal_hash,
        "fingerprints": recovery.fingerprints(current),
        "snapshots": snapshots,
    }
    helper._write(recovery.private_path(str(stop_output) + ".postcutover-stop-proof"), key, payload)


def verify_stopped_runtime(output, key, *, identities, source, stop_output):
    """Recheck the signed stop boundary and exact Docker state."""
    runtime, _record, current, snapshots = _state(output, key, identities, source, stop_output)
    proof = helper._read(recovery.private_path(str(stop_output) + ".postcutover-stop-proof"), key)
    expected = {
        "version": 1,
        "project": runtime["project"],
        "backup": runtime["backup"],
        "identities": identities,
        "runtime_sha256": _archive_fingerprint(
            recovery.private_path(str(output) + ".compose-cutover-runtime")
        )[1],
        "journal_sha256": _archive_fingerprint(
            recovery.private_path(str(stop_output) + ".recovery")
        )[1],
        "fingerprints": recovery.fingerprints(current),
        "snapshots": snapshots,
    }
    if proof != expected:
        raise ValueError("Post-cutover stopped runtime proof differs")
