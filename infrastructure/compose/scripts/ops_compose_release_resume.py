"""Disabled resume of verified new writers after a committed cutover."""

import copy
import json
import os
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from infrastructure.compose.scripts import ops_compose_cutover_proof as proof
from infrastructure.compose.scripts import ops_compose_maintenance_api_last as api_last
from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_maintenance_recovery as recovery
from infrastructure.compose.scripts import ops_compose_release_commit as commit
from infrastructure.compose.scripts import ops_compose_release_journal as journal
from infrastructure.compose.scripts import ops_compose_release_runtime as runtime
from infrastructure.compose.scripts import ops_compose_release_target as target
from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper
from infrastructure.compose.scripts import ops_compose_upgrade_runner as runner
from infrastructure.compose.scripts.ops_compose_cutover_state import STATE_CODE
from infrastructure.compose.scripts.ops_compose_upgrade_handoff import _archive_fingerprint

RESUME_NEW_VERIFIED = True
DRIVER = (
    "import hashlib,json,os\nfrom pathlib import Path\n"
    "expected=json.loads(os.environ['GOVBIZ_UPGRADE_FILE_HASHES'])\n"
    "assert isinstance(expected,dict) and expected\n"
    "for name,digest in expected.items():\n"
    " p=Path('/app')/name\n"
    " assert p.is_file() and not p.is_symlink() "
    "and hashlib.sha256(p.read_bytes()).hexdigest()==digest\n"
    "os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings')\n"
    "import django\ndjango.setup()\nfrom django.db import connection\n"
    "with connection.cursor() as c: c.execute('SET SESSION TRANSACTION READ ONLY')\n"
    + STATE_CODE
    + "\nprint(json.dumps(cutover_state(), sort_keys=True))\n"
)


def _running_snapshot(service, saved, baseline, project, identity):
    api_last._running(identity)
    item = helper.storage.inspect(identity)
    state = item.get("State") or {}
    labels = item["Config"].get("Labels") or {}
    expected = saved["original_services"][service]
    if (
        item.get("Id") != identity
        or item.get("Image") != saved["target_images"][service]
        or labels.get("com.docker.compose.config-hash")
        != saved["target_render"]["service_hashes"][service]
        or not journal._matches_replacement(labels, expected["id"], expected["compose_name"])
        or journal._compose_name(item, project, service) != expected["compose_name"]
        or state.get("Running") is not True
        or state.get("Restarting") is not False
        or item.get("RestartCount") != 0
        or not isinstance(state.get("StartedAt"), str)
        or not state["StartedAt"]
        or state["StartedAt"].startswith("0001-")
        or target._projection(item, service) != baseline["projections"][service]
    ):
        raise ValueError("Running target configuration differs")
    return {
        "image": item["Image"],
        "started_at": state["StartedAt"],
        "restart_count": item["RestartCount"],
    }


def _same_data_access(api, sync):
    expected = {"LLMOPS_RESULTS_DIR": "/results", "LLMOPS_EVIDENCE_DIR": "/evaluation-data"}
    for item in (api, sync):
        env = dict(
            value.split("=", 1) for value in item.get("Config", {}).get("Env", []) if "=" in value
        )
        if any(env.get(name) != value for name, value in expected.items()):
            raise ValueError("API and sync data locations differ")
    for destination in expected.values():
        matches = [
            [mount for mount in item.get("Mounts", []) if mount.get("Destination") == destination]
            for item in (api, sync)
        ]
        if any(len(value) != 1 for value in matches):
            raise ValueError("API or sync data mount is missing")
        left, right = matches[0][0], matches[1][0]
        fields = ("Type", "Destination", "RW", "Name")
        if any(left.get(name) != right.get(name) for name in fields):
            raise ValueError("API and sync data access differs")
        left_source, right_source = left.get("Source"), right.get("Source")
        if left.get("Type") == "bind":
            left_source = quiet._host_path(left_source)
            right_source = quiet._host_path(right_source)
        if left_source != right_source:
            raise ValueError("API and sync data access differs")
        if destination == "/evaluation-data" and left.get("RW") is not False:
            raise ValueError("Evaluation evidence is not read-only")


def _pre_resume(output, key, project, identities, query):
    saved = helper._read(recovery.private_path(str(output) + ".compose-cutover"), key)
    baseline = helper._read(recovery.private_path(str(output) + ".compose-cutover-baseline"), key)
    marker = helper._read(recovery.private_path(str(output) + ".compose-cutover-commit"), key)
    migration = helper._read(recovery.private_path(str(output) + ".migration-success"), key)
    if (
        not isinstance(baseline, dict)
        or baseline.get("version") != 1
        or baseline.get("project") != project
        or baseline.get("backup") != saved["backup_sha256"]
        or set(baseline.get("projections", {})) != set(journal.SERVICES)
        or not isinstance(marker, dict)
        or marker.get("project") != project
        or marker.get("backup") != saved["backup_sha256"]
        or marker.get("identities") != identities
        or not isinstance(migration, dict)
        or not isinstance(migration.get("state_sha256"), str)
        or type(migration.get("runs")) is not int
    ):
        raise ValueError("Runtime evidence binding differs")
    api = helper.storage.inspect(identities["ops-service"])
    if (
        api.get("Id") != identities["ops-service"]
        or api.get("State", {}).get("Running") is not False
    ):
        raise ValueError("API must remain stopped before admission resumes")
    sync = helper.storage.inspect(identities["ops-sync"])
    _same_data_access(api, sync)
    target._verify_rendered_mounts(saved)
    snapshots = {
        name: _running_snapshot(name, saved, baseline, project, identities[name])
        for name in ("ops-sync", "evaluation-runner")
    }
    before = proof._db_fingerprint(query)
    raw = helper.storage.run(
        [
            "docker",
            "exec",
            "-i",
            "--env",
            "GOVBIZ_UPGRADE_FILE_HASHES=" + json.dumps(runner._file_hashes(), sort_keys=True),
            identities["ops-sync"],
            "python",
            "-B",
            "-",
        ],
        data=DRIVER.encode(),
        timeout=300,
    )
    if len(raw) > 1024:
        raise ValueError("Runtime inspection is too large")
    observed = json.loads(raw)
    after = proof._db_fingerprint(query)
    if (
        not isinstance(observed, dict)
        or set(observed) != {"state_sha256", "runs", "completed"}
        or before != after
        or observed.get("state_sha256") != migration.get("state_sha256")
        or observed.get("runs") != migration.get("runs")
        or _archive_fingerprint(output)[1] != saved["backup_sha256"]
    ):
        raise ValueError("Running evaluation state differs")
    quiet.check_quiet(query)
    return {
        "saved": saved,
        "baseline": baseline,
        "marker": marker,
        "snapshots": snapshots,
        "observed": observed,
    }


def _post_ready(output, key, project, identities, pending):
    if not isinstance(pending, dict) or not pending:
        raise ValueError("Pre-resume inspection is missing")
    saved, baseline = pending["saved"], pending["baseline"]
    snapshots = {
        name: _running_snapshot(name, saved, baseline, project, identities[name])
        for name in journal.SERVICES
    }
    if any(
        snapshots[name] != pending["snapshots"][name] for name in ("ops-sync", "evaluation-runner")
    ):
        raise ValueError("A new writer restarted during admission resume")
    observed = pending["observed"]
    payload = {
        "version": 1,
        "project": project,
        "backup": pending["marker"]["backup"],
        "identities": identities,
        "snapshots": snapshots,
        "state_sha256": observed["state_sha256"],
        "runs": observed["runs"],
    }
    path = recovery.private_path(str(output) + ".compose-cutover-runtime")
    if os.path.lexists(path):
        if helper._read(path, key) != payload:
            raise ValueError("Existing runtime proof differs")
    else:
        helper._write(path, key, payload)


def _post_complete(output, key, project, identities, query, record):
    runtime_path = recovery.private_path(str(output) + ".compose-cutover-runtime")
    runtime_proof = helper._read(runtime_path, key)
    marker = helper._read(recovery.private_path(str(output) + ".compose-cutover-commit"), key)
    gate = recovery._gate_state(query)
    expected_version = record["admission_version"] + (2 if record["accepting"] else 0)
    if (
        not isinstance(runtime_proof, dict)
        or runtime_proof.get("project") != project
        or runtime_proof.get("identities") != identities
        or runtime_proof.get("backup") != marker.get("backup")
        or gate != {"version": expected_version, "accepting": int(record["accepting"])}
    ):
        raise ValueError("New writer completion state differs")
    payload = {
        "version": 1,
        "project": project,
        "backup": marker["backup"],
        "identities": identities,
        "runtime_sha256": _archive_fingerprint(runtime_path)[1],
        "gate_version": expected_version,
    }
    path = recovery.private_path(str(output) + ".compose-cutover-resume-success")
    if os.path.lexists(path):
        if helper._read(path, key) != payload:
            raise ValueError("Existing writer completion record differs")
    else:
        helper._write(path, key, payload)


def _completed_after_lost_reply(output, key, project, identities, source, query):
    """Acknowledge an authenticated completed start without starting writers again."""
    marker_path = recovery.private_path(str(output) + ".compose-cutover-commit")
    runtime_path = recovery.private_path(str(output) + ".compose-cutover-runtime")
    receipt_path = recovery.private_path(str(output) + ".compose-cutover-resume-success")
    origin_path = recovery.private_path(str(output) + ".compose-cutover-origin")
    marker = helper._read(marker_path, key)
    receipt = helper._read(receipt_path, key)
    runtime_proof = helper._read(runtime_path, key)
    record = recovery._validate(helper._read(origin_path, key))
    saved = helper._read(recovery.private_path(str(output) + ".compose-cutover"), key)
    baseline = helper._read(recovery.private_path(str(output) + ".compose-cutover-baseline"), key)
    if (
        not isinstance(marker, dict)
        or not isinstance(receipt, dict)
        or not isinstance(runtime_proof, dict)
        or marker.get("project") != project
        or marker.get("identities") != identities
        or marker.get("origin_sha256") != _archive_fingerprint(origin_path)[1]
        or marker.get("precommit_sha256")
        != _archive_fingerprint(recovery.private_path(str(output) + ".precommit-proof"))[1]
        or not isinstance(saved, dict)
        or saved.get("project") != project
        or saved.get("backup_sha256") != marker.get("backup")
        or not isinstance(baseline, dict)
        or baseline.get("project") != project
        or baseline.get("backup") != marker.get("backup")
        or marker.get("backup") != _archive_fingerprint(output)[1]
        or receipt.get("project") != project
        or receipt.get("identities") != identities
        or receipt.get("backup") != marker["backup"]
        or receipt.get("runtime_sha256") != _archive_fingerprint(runtime_path)[1]
        or runtime_proof.get("project") != project
        or runtime_proof.get("identities") != identities
        or runtime_proof.get("backup") != marker["backup"]
        or record["project"] != project
    ):
        raise ValueError("Completed writer evidence differs; manual inspection required")
    current = quiet.inspect_source(
        project, identities, record["results_volume"], record["prefect_volume"]
    )
    quiet._check_volume_fingerprints(source, current)
    if recovery.fingerprints(current) != marker.get("fingerprints"):
        raise ValueError("Completed writer volumes changed; manual inspection required")
    for service in journal.SERVICES:
        snapshot = _running_snapshot(service, saved, baseline, project, identities[service])
        if snapshot != runtime_proof.get("snapshots", {}).get(service):
            raise ValueError("Completed writer runtime changed; manual inspection required")
    api_last._running(identities["prefect"], require_health=True)
    api_last._api_ready(identities["ops-service"])
    replacement = copy.deepcopy(record)
    replacement["identities"] = identities
    replacement["fingerprints"] = recovery.fingerprints(current)
    if recovery.recovery_plan(replacement, current, query)["needs_resume"]:
        raise ValueError("Admission is not restored; manual inspection required")
    journal_path = str(output) + ".recovery"
    if os.path.lexists(journal_path):
        stored, journal_id = recovery.read_journal(journal_path, key)
        if stored != record:
            raise ValueError("Original recovery journal changed")
        recovery.remove_journal(journal_path, journal_id)
    return {"status": "RESTORED_NEW"}


def resume(output, key, *, project, identities, source, query):
    """Resume new writers only; public callers obtain the recovery lock."""
    if not RESUME_NEW_VERIFIED or not runtime.RUNTIME_EVIDENCE_VERIFIED:
        raise ValueError("New writer recovery remains disabled")
    with recovery.journal_lock(str(output) + ".recovery"):
        return _resume_locked(
            output, key, project=project, identities=identities, source=source, query=query
        )


def _resume_locked(output, key, *, project, identities, source, query):
    """Internal only: the caller must own the recovery lock."""
    recovery.require_journal_lock(str(output) + ".recovery")
    if not RESUME_NEW_VERIFIED or not runtime.RUNTIME_EVIDENCE_VERIFIED:
        raise ValueError("New writer recovery remains disabled")
    if os.path.lexists(str(output) + ".compose-cutover-resume-success"):
        return _completed_after_lost_reply(output, key, project, identities, source, query)
    commit.verify(output, key, project=project, identities=identities, source=source)
    old_record = recovery._validate(
        helper._read(recovery.private_path(str(output) + ".compose-cutover-origin"), key)
    )
    journal_record, journal_id = recovery.read_journal(str(output) + ".recovery", key)
    if old_record != journal_record:
        raise ValueError("Original recovery journal changed")
    record = copy.deepcopy(old_record)
    record["identities"] = identities
    record["fingerprints"] = recovery.fingerprints(source)
    pending = {}

    def before_resume():
        pending.update(_pre_resume(output, key, project, identities, query))

    def after_ready():
        _post_ready(output, key, project, identities, pending)

    def after_complete():
        _post_complete(output, key, project, identities, query, record)

    api_last.restore_api_last(
        record,
        query,
        before_resume=before_resume,
        after_ready=after_ready,
        after_complete=after_complete,
    )
    recovery.remove_journal(str(output) + ".recovery", journal_id)
    return {"status": "RESTORED_NEW"}


def main():
    """Retry only an authenticated cutover; preserve evidence on uncertainty."""
    import argparse
    from pathlib import Path

    from infrastructure.compose.scripts.ops_compose_maintenance_capture import mysql_query
    from infrastructure.compose.scripts.ops_compose_maintenance_key import read_private_key

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    args = parser.parse_args()
    try:
        if not RESUME_NEW_VERIFIED or not runtime.RUNTIME_EVIDENCE_VERIFIED:
            raise ValueError("New writer recovery remains disabled")
        key = read_private_key(args.key_file)
        marker = helper._read(
            recovery.private_path(str(args.archive) + ".compose-cutover-commit"), key
        )
        record = recovery._validate(
            helper._read(recovery.private_path(str(args.archive) + ".compose-cutover-origin"), key)
        )
        if not isinstance(marker, dict) or marker.get("project") != record["project"]:
            raise ValueError("Cutover identity differs")
        identities = marker.get("identities")
        if not isinstance(identities, dict) or set(identities) != set(record["identities"]):
            raise ValueError("Cutover identities differ")
        source = quiet.inspect_source(
            record["project"], identities, record["results_volume"], record["prefect_volume"]
        )
        query = mysql_query(identities["ops-mysql"], "govbiz_ops_llmops")
        result = resume(
            args.archive,
            key,
            project=record["project"],
            identities=identities,
            source=source,
            query=query,
        )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    except (ValueError, OSError, KeyError, TypeError, KeyboardInterrupt):
        parser.exit(
            1, "Writer recovery is incomplete; preserve the journal and inspect manually.\n"
        )


if __name__ == "__main__":
    main()
