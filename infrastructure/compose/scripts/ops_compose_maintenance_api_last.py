"""Restore a paused Compose installation with the admin API started last.

This remains unavailable until the parent maintenance safety guard is verified.
"""

import time
from uuid import uuid4

from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_maintenance_schedule as schedule

storage = quiet.storage


def _code_matches(api, sync):
    if api["Image"] != sync["Image"]:
        return False

    def mounts(item):
        return sorted(
            (
                m.get("Destination"),
                m.get("Type"),
                quiet._host_path(m.get("Source")) if m.get("Type") == "bind" else m.get("Source"),
                m.get("RW"),
            )
            for m in item["Mounts"]
            if m.get("Destination") == "/app" or m.get("Destination", "").startswith("/app/")
        )

    def environment(item):
        values = dict(value.split("=", 1) for value in item["Config"].get("Env", []))
        names = (
            "DB_HOST",
            "DB_PORT",
            "DB_NAME",
            "DB_USER",
            "DB_PASSWORD",
            "DJANGO_SECRET_KEY",
        )
        return {name: values.get(name) for name in names}

    api_env, sync_env = environment(api), environment(sync)
    return mounts(api) == mounts(sync) and api_env == sync_env and all(api_env.values())


def _running(identity, *, require_health=False, seconds=30):
    deadline = time.monotonic() + seconds
    stable_since = None
    while time.monotonic() < deadline:
        item = storage.inspect(identity)
        state = item["State"]
        if item["Id"] != identity or not state.get("Running") or state.get("Restarting"):
            raise ValueError("A pinned service did not remain running")
        health = state.get("Health")
        if health is not None:
            if health.get("Status") == "unhealthy":
                raise ValueError("A pinned service is unhealthy")
            if health.get("Status") != "healthy":
                time.sleep(0.5)
                continue
        elif require_health:
            raise ValueError("A required service has no healthcheck")
        if stable_since is None:
            stable_since = time.monotonic()
        if time.monotonic() - stable_since >= 2:
            return
        time.sleep(0.5)
    raise ValueError("A pinned service did not become ready")


def _start(identity, *, require_health=False):
    item = storage.inspect(identity)
    if item["Id"] != identity:
        raise ValueError("Pinned service identity changed")
    if not item["State"]["Running"]:
        try:
            storage.run(["docker", "start", identity], timeout=30)
        except ValueError:
            # A lost response can follow a successful start. Do not assume either.
            item = storage.inspect(identity)
            if item["Id"] != identity or not item["State"]["Running"]:
                raise ValueError("Service start is uncertain; gate remains closed") from None
    _running(identity, require_health=require_health)


def _stop(identity):
    item = storage.inspect(identity)
    if item["Id"] != identity:
        raise ValueError("Pinned service identity changed")
    if item["State"]["Running"]:
        try:
            storage.run(["docker", "stop", "--time", "30", identity], timeout=45)
        except ValueError:
            pass
    current = storage.inspect(identity)
    if current["Id"] != identity or current["State"]["Running"]:
        raise ValueError("Service stop is uncertain; gate remains closed")


def _api_ready(identity, *, seconds=30):
    code = (
        "import urllib.request; "
        "r=urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/ready',timeout=4); "
        "assert r.status == 200"
    )
    deadline = time.monotonic() + seconds
    while True:
        item = storage.inspect(identity)
        state = item.get("State") or {}
        if item.get("Id") != identity or not state.get("Running") or state.get("Restarting"):
            raise ValueError("API stopped before becoming ready")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("API readiness timed out")
        try:
            storage.run(
                ["docker", "exec", identity, "python", "-c", code],
                timeout=min(10, max(1, remaining)),
            )
            return
        except ValueError:
            if time.monotonic() >= deadline:
                raise ValueError("API readiness timed out") from None
            time.sleep(min(0.5, max(0, deadline - time.monotonic())))


def restore_api_last(record, query, *, before_resume=None, after_ready=None, after_complete=None):
    """Restore original sync and gate, then API; failures retain the journal."""
    from infrastructure.compose.scripts.ops_compose_maintenance_capture import prefect_snapshot
    from infrastructure.compose.scripts.ops_compose_maintenance_operation import (
        ACTOR,
        PAUSE_REASON,
        RESUME_REASON,
        SYNC_RECOVERY_VERIFIED,
        change_admission,
    )
    from infrastructure.compose.scripts.ops_compose_maintenance_recovery import (
        _audit,
        _gate_state,
        fingerprints,
        recovery_plan,
    )

    if not SYNC_RECOVERY_VERIFIED:
        raise ValueError("Maintenance recovery remains disabled")
    ids = record["identities"]
    if not record["running"]["ops-sync"]:
        raise ValueError("Originally stopped sync requires manual recovery")
    source = quiet.inspect_source(
        record["project"], ids, record["results_volume"], record["prefect_volume"]
    )
    if fingerprints(source) != record["fingerprints"] or not _code_matches(
        source["ops-service"], source["ops-sync"]
    ):
        raise ValueError("Pinned source, code or DB configuration changed")
    # Only a confirmed paused gate may precede shutting the admin API.
    plan = recovery_plan(record, source, query)
    if _gate_state(query)["accepting"] != 0:
        raise ValueError("Admission is not paused; manual inspection required")
    quiet.check_quiet(query)
    schedule.guard_window(query, minutes=record["window_minutes"])
    _stop(ids["ops-service"])
    try:
        if record["running"]["prefect"]:
            # Re-read the stopped SQLite volume and committed WAL before start.
            _stop(ids["evaluation-runner"])
            _stop(ids["prefect"])
            prefect_snapshot(source["prefect"]["Image"], ids["prefect"], require_no_schedules=True)
            _start(ids["prefect"], require_health=True)
        if record["running"]["evaluation-runner"]:
            _start(ids["evaluation-runner"])
        schedule.guard_window(query, minutes=record["window_minutes"])
        quiet.check_quiet(query)
        _start(ids["ops-sync"])
        # A newly started old sync must not have changed the gate or queued work.
        quiet.check_quiet(query)
        schedule.guard_window(query, minutes=record["window_minutes"])
        if before_resume is not None:
            before_resume()
            quiet.check_quiet(query)
            schedule.guard_window(query, minutes=record["window_minutes"])
        current = quiet.inspect_source(
            record["project"], ids, record["results_volume"], record["prefect_volume"]
        )
        if fingerprints(current) != record["fingerprints"]:
            raise ValueError("Source volume fingerprint changed")
        plan = recovery_plan(record, current, query)
        if plan["needs_resume"]:
            change_admission(
                ids["ops-sync"],
                query,
                accepting=True,
                expected_version=plan["resume_expected_version"],
                request_id=record["resume_id"],
            )
        _start(ids["ops-service"])
        _api_ready(ids["ops-service"])
        if after_ready is not None:
            after_ready()
        final = quiet.inspect_source(
            record["project"], ids, record["results_volume"], record["prefect_volume"]
        )
        if fingerprints(final) != record["fingerprints"] or any(
            final[name]["State"]["Running"] != record["running"][name]
            for name in quiet.WRITER_SERVICES
        ):
            raise ValueError("Original services are not restored")
        if recovery_plan(record, final, query)["needs_resume"]:
            raise ValueError("Original admission is not restored")
        if after_complete is not None:
            after_complete()
    except BaseException:
        # No new administrator changes should occur while the API is stopped.
        stop_failed = False
        try:
            _stop(ids["ops-service"])
        except ValueError:
            stop_failed = True
        try:
            if record["accepting"]:
                state = _gate_state(query)
                version = record["admission_version"]
                if state == {"version": version + 2, "accepting": 1}:
                    pause = _audit(query, record["pause_id"])
                    resume = _audit(query, record["resume_id"])
                    if pause != {
                        "version": version + 1,
                        "previous": 1,
                        "accepting": 0,
                        "actor": ACTOR,
                        "reason": PAUSE_REASON,
                    } or resume != {
                        "version": version + 2,
                        "previous": 0,
                        "accepting": 1,
                        "actor": ACTOR,
                        "reason": RESUME_REASON,
                    }:
                        raise ValueError("Admission recovery is uncertain; journal retained")
                    change_admission(
                        ids["ops-sync"],
                        query,
                        accepting=False,
                        expected_version=state["version"],
                        request_id=uuid4(),
                    )
                elif state != {"version": version + 1, "accepting": 0}:
                    raise ValueError("Admission changed; journal retained")
            elif _gate_state(query) != {
                "version": record["admission_version"],
                "accepting": 0,
            }:
                raise ValueError("Admission changed; journal retained")
        finally:
            # A paused gate must not let a live dispatcher mark future slots BLOCKED.
            _stop(ids["ops-sync"])
        if stop_failed:
            raise ValueError("API stop is uncertain; journal retained") from None
        raise
