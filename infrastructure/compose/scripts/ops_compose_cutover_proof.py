"""Disabled proof of verified image cutover and preserved evaluation data."""

import hashlib
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from infrastructure.compose.scripts import ops_compose_maintenance_key as keys
from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_maintenance_recovery as recovery
from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper
from infrastructure.compose.scripts import ops_compose_upgrade_runner as runner
from infrastructure.compose.scripts.ops_compose_cutover_state import STATE_CODE
from infrastructure.compose.scripts.ops_compose_upgrade_handoff import _archive_fingerprint

CUTOVER_PROOF_VERIFIED = True
storage = helper.storage
HEX = re.compile(r"^[a-f0-9]{64}$")
IMAGE = re.compile(r"^sha256:[a-f0-9]{64}$")
ENV_NAMES = ("DJANGO_SECRET_KEY", "DB_NAME", "DB_USER", "DB_PASSWORD")
DRIVER = (
    r"""
import hashlib, json, os
from pathlib import Path
expected = json.loads(os.environ['GOVBIZ_UPGRADE_FILE_HASHES'])
if not isinstance(expected, dict) or not expected:
    raise SystemExit(2)
for name, digest in expected.items():
    path = Path('/app') / name
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise SystemExit(3)
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django
django.setup()
from django.db import connection
with connection.cursor() as cursor:
    cursor.execute('SET SESSION TRANSACTION READ ONLY')
"""
    + STATE_CODE
    + r"""
print(json.dumps(cutover_state(), sort_keys=True))
"""
)


def _committed(output, key, project, identities, source, *, stop_output=None):
    try:
        from infrastructure.compose.scripts.ops_compose_release_journal import verify_committed_cutover
    except ImportError:
        raise ValueError("Committed cutover verification is unavailable") from None
    options = {"project": project, "identities": identities, "source": source}
    if stop_output is not None:
        options["stop_output"] = stop_output
    if verify_committed_cutover(output, key, **options) is not None:
        raise ValueError("Committed cutover verification returned an unexpected result")


def _db_fingerprint(query):
    names = query(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema=DATABASE() AND table_type='BASE TABLE' ORDER BY table_name;"
    ).splitlines()
    if (
        not names
        or len(names) > 1000
        or any(not re.fullmatch(r"[a-zA-Z0-9_]+", n) for n in names)
    ):
        raise ValueError("Database table inventory is invalid")
    # The maintenance gate changes on pause/resume and authenticated browsing can
    # update session rows. They do not change evaluation or budget preservation.
    volatile = {
        "django_session",
        "evaluations_evaluationadmission",
        "evaluations_evaluationadmissionchange",
    }
    rows = []
    for name in names:
        if name in volatile:
            continue
        value = query("CHECKSUM TABLE `" + name + "`;").split("\t")
        if len(value) != 2 or not value[1].isdecimal():
            raise ValueError("Database checksum is unavailable")
        rows.append((name, value[1]))
    if not rows:
        raise ValueError("Database table inventory is empty")
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


def _context(image, project, identities, results_volume, prefect_volume, source, query):
    if not isinstance(image, str) or not IMAGE.fullmatch(image):
        raise ValueError("An immutable target image is required")
    current = quiet.inspect_source(project, identities, results_volume, prefect_volume)
    quiet._check_volume_fingerprints(source, current)
    if any(current[name]["State"]["Running"] for name in quiet.WRITER_SERVICES):
        raise ValueError("Writers must remain stopped for cutover verification")
    if any(current[name]["Image"] != image for name in ("ops-service", "ops-sync")):
        raise ValueError("Current API and sync images differ from the target")
    from infrastructure.compose.scripts.ops_compose_maintenance_api_last import _code_matches

    if not _code_matches(current["ops-service"], current["ops-sync"]):
        raise ValueError("Current API and sync configurations differ")
    quiet.check_quiet(query)
    return current


def _inspect_state(
    output,
    key,
    image,
    identities,
    results_volume,
    source,
    query,
    *,
    record_suffix=".cutover-inspect",
):
    if record_suffix not in {
        ".precommit-inspect",
        ".cutover-inspect",
        ".runtime-inspect",
    }:
        raise ValueError("Invalid cutover inspection record")
    mysql = identities["ops-mysql"]
    item = source["ops-service"]
    values = dict(x.split("=", 1) for x in item["Config"].get("Env", []) if "=" in x)
    if values.get("DB_NAME") != "govbiz_ops_llmops" or any(
        not values.get(x) for x in ENV_NAMES
    ):
        raise ValueError("Source database configuration is unavailable")
    mounts = [m for m in item["Mounts"] if m.get("Destination") == "/evaluation-data"]
    if (
        len(mounts) != 1
        or mounts[0].get("Type") != "bind"
        or mounts[0].get("RW") is not False
    ):
        raise ValueError("Read-only evaluation evidence mount is missing")
    evidence = quiet._host_path(mounts[0].get("Source"))
    if "," in evidence or "\n" in evidence:
        raise ValueError("Unsupported evidence source")
    env = dict(os.environ)
    env.update({name: values[name] for name in ENV_NAMES})
    env.update(
        DB_HOST="127.0.0.1",
        DB_PORT="3306",
        LLMOPS_RESULTS_DIR="/results",
        LLMOPS_EVIDENCE_DIR="/evaluation-data",
        GOVBIZ_UPGRADE_FILE_HASHES=json.dumps(runner._file_hashes(), sort_keys=True),
    )
    names = (
        *ENV_NAMES,
        "DB_HOST",
        "DB_PORT",
        "LLMOPS_RESULTS_DIR",
        "LLMOPS_EVIDENCE_DIR",
        "GOVBIZ_UPGRADE_FILE_HASHES",
    )
    if env.get("WSL_DISTRO_NAME"):
        prior = [
            x
            for x in env.get("WSLENV", "").split(":")
            if x.split("/", 1)[0] not in names
        ]
        env["WSLENV"] = ":".join([*prior, *(name + "/w" for name in names)])
    record = str(output) + record_suffix
    owner = uuid4().hex
    helper.write_intent(record, key, owner, image)
    args = [
        "docker",
        "create",
        "--pull=never",
        "--name",
        "govbiz-upgrade-" + owner,
        "--label",
        "ai.govbiz.migration-owner=" + owner,
        "--network",
        "container:" + mysql,
        "--log-driver=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--tmpfs=/tmp:rw,nosuid,nodev,size=32m",
        "--user=10001:10001",
        "--mount",
        "type=volume,src=" + results_volume + ",dst=/results,readonly",
        "--mount",
        "type=bind,src=" + evidence + ",dst=/evaluation-data,readonly",
    ]
    for name in names:
        args.extend(["--env", name])
    args.extend(["--entrypoint", "python", image, "-B", "-c", DRIVER])
    identity = storage.run(args, env=env, timeout=60).decode("ascii").strip()
    if not HEX.fullmatch(identity):
        raise ValueError("Cutover inspection identity is uncertain")
    helper.write_identity(record, key, owner, identity)
    try:
        raw = storage.run(["docker", "start", "--attach", identity], timeout=300)
    finally:
        helper.require_stopped(record, key, query, mysql)
    if len(raw) > 1024:
        raise ValueError("Cutover inspection response exceeds limit")
    state = json.loads(raw)
    if (
        not isinstance(state, dict)
        or set(state) != {"state_sha256", "runs", "completed"}
        or not isinstance(state["state_sha256"], str)
        or not HEX.fullmatch(state["state_sha256"])
        or type(state["runs"]) is not int
        or type(state["completed"]) is not int
        or not 0 <= state["completed"] <= state["runs"]
    ):
        raise ValueError("Cutover inspection response is invalid")
    helper.write_success(
        record,
        key,
        {
            "status": "VERIFIED",
            "completed": state["completed"],
            "copied_files": 0,
            "state_sha256": state["state_sha256"],
            "runs": state["runs"],
        },
    )
    helper.require_settled(record, key, query, mysql)
    return state


def _baseline(archive, key, query, mysql):
    helper.require_settled(archive, key, query, mysql)
    baseline = helper._read(
        recovery.private_path(str(archive) + ".migration-success"), key
    )
    if (
        not isinstance(baseline, dict)
        or not isinstance(baseline.get("state_sha256"), str)
        or not HEX.fullmatch(baseline["state_sha256"])
        or type(baseline.get("runs")) is not int
        or baseline["runs"] < 0
    ):
        raise ValueError("Migration state evidence is unavailable")
    return baseline


def _precommit_targets(archive, key, identities):
    from infrastructure.compose.scripts.ops_compose_release_target import verify_targets

    names = ("ops-service", "ops-sync", "evaluation-runner")
    if not isinstance(identities, dict) or any(
        name not in identities for name in names
    ):
        raise ValueError("Target service identities are unavailable")
    verify_targets(archive, key, {name: identities[name] for name in names})


def _state_payload(
    *,
    image,
    project,
    identities,
    results_volume,
    prefect_volume,
    source,
    baseline,
    archive_sha256,
    database_sha256,
):
    return {
        "version": 1,
        "project": project,
        "identities": identities,
        "image": image,
        "results_volume": results_volume,
        "prefect_volume": prefect_volume,
        "fingerprints": recovery.fingerprints(source),
        "backup_sha256": archive_sha256,
        "state_sha256": baseline["state_sha256"],
        "runs": baseline["runs"],
        "database_sha256": database_sha256,
    }


def inspect_precommit(
    *,
    image,
    project,
    identities,
    results_volume,
    prefect_volume,
    source,
    query,
    archive,
    key_file,
):
    """Inspect stopped targets and seal state evidence before committing cutover."""
    if not CUTOVER_PROOF_VERIFIED:
        raise ValueError("Precommit inspection remains disabled")
    key = keys.read_private_key(key_file)
    current = _context(
        image, project, identities, results_volume, prefect_volume, source, query
    )
    _precommit_targets(archive, key, identities)
    baseline = _baseline(archive, key, query, identities["ops-mysql"])
    original = _archive_fingerprint(archive)
    before = _db_fingerprint(query)
    state = _inspect_state(
        archive,
        key,
        image,
        identities,
        results_volume,
        current,
        query,
        record_suffix=".precommit-inspect",
    )
    after = _db_fingerprint(query)
    if (
        before != after
        or _archive_fingerprint(archive) != original
        or state["state_sha256"] != baseline["state_sha256"]
        or state["runs"] != baseline["runs"]
    ):
        raise ValueError("Precommit data differs from the verified migration")
    _precommit_targets(archive, key, identities)
    final = _context(
        image, project, identities, results_volume, prefect_volume, current, query
    )
    payload = _state_payload(
        image=image,
        project=project,
        identities=identities,
        results_volume=results_volume,
        prefect_volume=prefect_volume,
        source=final,
        baseline=baseline,
        archive_sha256=original[1],
        database_sha256=after,
    )
    helper._write(
        recovery.private_path(str(archive) + ".precommit-proof"), key, payload
    )
    return {"status": "VERIFIED", "runs": state["runs"]}


def verify_precommit(
    *,
    image,
    project,
    identities,
    results_volume,
    prefect_volume,
    source,
    query,
    archive,
    key_file,
):
    """Recheck authenticated precommit evidence immediately before the marker."""
    if not CUTOVER_PROOF_VERIFIED:
        raise ValueError("Precommit inspection remains disabled")
    key = keys.read_private_key(key_file)
    current = _context(
        image, project, identities, results_volume, prefect_volume, source, query
    )
    _precommit_targets(archive, key, identities)
    baseline = _baseline(archive, key, query, identities["ops-mysql"])
    helper.require_settled(
        str(archive) + ".precommit-inspect", key, query, identities["ops-mysql"]
    )
    actual = helper._read(recovery.private_path(str(archive) + ".precommit-proof"), key)
    original = _archive_fingerprint(archive)
    expected = _state_payload(
        image=image,
        project=project,
        identities=identities,
        results_volume=results_volume,
        prefect_volume=prefect_volume,
        source=current,
        baseline=baseline,
        archive_sha256=original[1],
        database_sha256=_db_fingerprint(query),
    )
    if not isinstance(actual, dict) or actual != expected:
        raise ValueError("Precommit evidence no longer matches the current state")
    _precommit_targets(archive, key, identities)
    _context(image, project, identities, results_volume, prefect_volume, current, query)
    if _archive_fingerprint(archive) != original:
        raise ValueError("Backup changed during precommit verification")


def issue_cutover(
    *,
    image,
    project,
    identities,
    results_volume,
    prefect_volume,
    source,
    query,
    archive,
    key_file,
):
    """Inspect real data after an authenticated committed cutover, then seal proof."""
    if not CUTOVER_PROOF_VERIFIED:
        raise ValueError("Cutover proof issuance remains disabled")
    key = keys.read_private_key(key_file)
    current = _context(
        image, project, identities, results_volume, prefect_volume, source, query
    )
    _committed(archive, key, project, identities, current)
    helper.require_settled(archive, key, query, identities["ops-mysql"])
    baseline = helper._read(
        recovery.private_path(str(archive) + ".migration-success"), key
    )
    if (
        not isinstance(baseline, dict)
        or not isinstance(baseline.get("state_sha256"), str)
        or not HEX.fullmatch(baseline["state_sha256"])
        or type(baseline.get("runs")) is not int
    ):
        raise ValueError("Migration state evidence is unavailable")
    proof_path = recovery.private_path(str(archive) + ".cutover-proof")
    if os.path.lexists(proof_path):
        verify_cutover(
            proof_path,
            image=image,
            project=project,
            identities=identities,
            results_volume=results_volume,
            prefect_volume=prefect_volume,
            source=current,
            query=query,
            archive=archive,
            key_file=key_file,
        )
        return {"status": "VERIFIED", "runs": baseline["runs"]}
    original = _archive_fingerprint(archive)
    before = _db_fingerprint(query)
    before_path = recovery.private_path(str(archive) + ".cutover-inspect-before")
    before_payload = _state_payload(
        image=image,
        project=project,
        identities=identities,
        results_volume=results_volume,
        prefect_volume=prefect_volume,
        source=current,
        baseline=baseline,
        archive_sha256=original[1],
        database_sha256=before,
    )
    if os.path.lexists(before_path):
        if helper._read(before_path, key) != before_payload:
            raise ValueError("Cutover inspection inputs changed")
    else:
        helper._write(before_path, key, before_payload)
    inspection = str(archive) + ".cutover-inspect"
    records = [
        inspection + suffix
        for suffix in (".migration-intent", ".migration-helper", ".migration-success")
    ]
    if any(os.path.lexists(path) for path in records):
        helper.require_settled(inspection, key, query, identities["ops-mysql"])
        state = helper._read(recovery.private_path(records[2]), key)
        if (
            not isinstance(state, dict)
            or not isinstance(state.get("state_sha256"), str)
            or not HEX.fullmatch(state["state_sha256"])
            or type(state.get("runs")) is not int
        ):
            raise ValueError("Cutover inspection result is unavailable")
    else:
        state = _inspect_state(
            archive, key, image, identities, results_volume, current, query
        )
    after = _db_fingerprint(query)
    if (
        before != after
        or _archive_fingerprint(archive) != original
        or state["state_sha256"] != baseline["state_sha256"]
        or state["runs"] != baseline["runs"]
    ):
        raise ValueError("Cutover data differs from the verified migration")
    _committed(archive, key, project, identities, current)
    final = _context(
        image, project, identities, results_volume, prefect_volume, current, query
    )
    payload = {
        "version": 1,
        "project": project,
        "identities": identities,
        "image": image,
        "results_volume": results_volume,
        "prefect_volume": prefect_volume,
        "fingerprints": recovery.fingerprints(final),
        "backup_sha256": original[1],
        "state_sha256": state["state_sha256"],
        "runs": state["runs"],
        "database_sha256": after,
    }
    helper._write(proof_path, key, payload)
    return {"status": "VERIFIED", "runs": state["runs"]}


def verify_cutover(
    proof,
    *,
    image,
    project,
    identities,
    results_volume,
    prefect_volume,
    source,
    query,
    archive,
    key_file,
    stop_output=None,
):
    """Revalidate the signed cutover; cleanup separately rechecks current DB artifacts."""
    if not CUTOVER_PROOF_VERIFIED:
        raise ValueError("Cutover proof verification remains disabled")
    expected_path = recovery.private_path(str(archive) + ".cutover-proof")
    if Path(proof) != expected_path:
        raise ValueError("Unexpected cutover proof path")
    key = keys.read_private_key(key_file)
    payload = helper._read(expected_path, key)
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("database_sha256"), str)
        or not HEX.fullmatch(payload["database_sha256"])
    ):
        raise ValueError("Invalid cutover database evidence")
    current = _context(
        image, project, identities, results_volume, prefect_volume, source, query
    )
    _committed(archive, key, project, identities, current, stop_output=stop_output)
    helper.require_settled(archive, key, query, identities["ops-mysql"])
    baseline = helper._read(
        recovery.private_path(str(archive) + ".migration-success"), key
    )
    if (
        not isinstance(baseline, dict)
        or not isinstance(baseline.get("state_sha256"), str)
        or not HEX.fullmatch(baseline["state_sha256"])
        or type(baseline.get("runs")) is not int
    ):
        raise ValueError("Migration state evidence is unavailable")
    expected = {
        "version": 1,
        "project": project,
        "identities": identities,
        "image": image,
        "results_volume": results_volume,
        "prefect_volume": prefect_volume,
        "fingerprints": recovery.fingerprints(current),
        "backup_sha256": _archive_fingerprint(archive)[1],
        "state_sha256": baseline.get("state_sha256"),
        "runs": baseline.get("runs"),
        # New evaluations, reviews and budget changes after cutover are valid.
        # The cleanup helper independently verifies current imported bytes and
        # each candidate immediately before removal.
        "database_sha256": payload["database_sha256"],
    }
    if not isinstance(payload, dict) or payload != expected:
        raise ValueError("Cutover proof no longer matches the current state")
