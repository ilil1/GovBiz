"""Disabled committed-cutover marker. Never starts writers or opens admission."""

import hmac
import os

from infrastructure.compose.scripts import ops_compose_maintenance_key as keys
from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_maintenance_recovery as recovery
from infrastructure.compose.scripts import ops_compose_release_journal as journal
from infrastructure.compose.scripts import ops_compose_release_target as target
from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper
from infrastructure.compose.scripts.ops_compose_upgrade_handoff import _archive_fingerprint

COMMITTED_CUTOVER_VERIFIED = True


def _context(output, key, project, identities, source, *, stop_output=None, committed_resume=False):
    if not COMMITTED_CUTOVER_VERIFIED:
        raise ValueError("Committed cutover verification remains disabled")
    saved = helper._read(recovery.private_path(str(output) + ".compose-cutover"), key)
    if saved["project"] != project or set(identities) != set(quiet.ALL_SERVICES):
        raise ValueError("Cutover project or identities differ")
    marker_path = recovery.private_path(str(output) + ".compose-cutover-commit")
    if os.path.lexists(marker_path):
        marker = helper._read(marker_path, key)
        origin_path = recovery.private_path(str(output) + ".compose-cutover-origin")
        if not isinstance(marker, dict) or _archive_fingerprint(origin_path)[1] != marker.get(
            "origin_sha256"
        ):
            raise ValueError("Committed origin evidence differs")
        record = recovery._validate(helper._read(origin_path, key))
    else:
        record, _ = recovery.read_journal(str(output) + ".recovery", key)
    if record["project"] != project:
        raise ValueError("Maintenance journal project differs")
    if any(record["running"].get(name) is not True for name in quiet.WRITER_SERVICES):
        raise ValueError("All original writers must have been running")
    for name in journal.SERVICES:
        if record["identities"][name] != saved["original_services"][name]["id"]:
            raise ValueError("Original maintenance identity differs")
    for name in ("prefect", "ops-mysql"):
        if identities[name] != record["identities"][name]:
            raise ValueError("Retained service identity differs")
    current = quiet.inspect_source(
        project, identities, record["results_volume"], record["prefect_volume"]
    )
    quiet._check_volume_fingerprints(source, current)
    if any(current[name]["State"]["Running"] is not False for name in quiet.WRITER_SERVICES):
        raise ValueError("Cutover requires stopped writers")
    actual, original = recovery.fingerprints(current), record["fingerprints"]
    for name in ("evaluation-runner", "prefect", "ops-mysql"):
        if not isinstance(original.get(name), dict) or not isinstance(actual.get(name), dict):
            raise ValueError("Volume fingerprint missing")
        old, new = dict(original[name]), dict(actual[name])
        if name == "evaluation-runner":
            if (
                old.pop("owner", None) != record["identities"][name]
                or new.pop("owner", None) != identities[name]
            ):
                raise ValueError("Result volume owner differs")
        if old != new:
            raise ValueError("Cutover volume fingerprint differs")
    stopped_context = None
    if stop_output is not None:
        stopped_context = {"identities": identities, "source": current, "stop_output": stop_output}
    target.verify_targets(
        output,
        key,
        {name: identities[name] for name in journal.SERVICES},
        stopped_context=stopped_context,
        committed_resume=committed_resume,
    )
    return saved, record, current


def _old_containers_absent(saved):
    ids = (
        helper.storage.run(["docker", "ps", "-aq", "--no-trunc"], timeout=30)
        .decode("ascii")
        .split()
    )
    if any(saved["original_services"][service]["id"] in ids for service in journal.SERVICES):
        raise ValueError("An original container still exists")


def commit(output, key, *, image, project, identities, source, query, key_file):
    """Serialize a verified commit with all old recovery entry points."""
    if not COMMITTED_CUTOVER_VERIFIED:
        raise ValueError("Committed cutover verification remains disabled")
    with recovery.journal_lock(str(output) + ".recovery"):
        return _commit_locked(
            output,
            key,
            image=image,
            project=project,
            identities=identities,
            source=source,
            query=query,
            key_file=key_file,
        )


def _commit_locked(output, key, *, image, project, identities, source, query, key_file):
    """Internal only: caller must already own the nonblocking recovery journal lock."""
    recovery.require_journal_lock(str(output) + ".recovery")
    from infrastructure.compose.scripts.ops_compose_cutover_proof import verify_precommit

    saved, record, current = _context(output, key, project, identities, source)
    if not hmac.compare_digest(keys.read_private_key(key_file), key):
        raise ValueError("Cutover key differs")
    if (
        image != saved["target_images"]["ops-service"]
        or image != saved["target_images"]["ops-sync"]
    ):
        raise ValueError("Cutover Ops image differs")
    marker_path = recovery.private_path(str(output) + ".compose-cutover-commit")
    if os.path.lexists(marker_path):
        raise ValueError("Cutover marker already exists")
    archive = _archive_fingerprint(output)
    proof_path = recovery.private_path(str(output) + ".precommit-proof")
    proof = _archive_fingerprint(proof_path)
    if archive[1] != saved["backup_sha256"]:
        raise ValueError("Verified backup changed")
    _old_containers_absent(saved)
    verify_precommit(
        image=image,
        project=project,
        identities=identities,
        results_volume=record["results_volume"],
        prefect_volume=record["prefect_volume"],
        source=current,
        query=query,
        archive=output,
        key_file=key_file,
    )
    saved_after, _record, final = _context(output, key, project, identities, current)
    if (
        saved_after != saved
        or _archive_fingerprint(output) != archive
        or _archive_fingerprint(proof_path) != proof
    ):
        raise ValueError("Cutover inputs changed before commit")
    _old_containers_absent(saved)
    origin_path = recovery.private_path(str(output) + ".compose-cutover-origin")
    helper._write(origin_path, key, record)
    origin = _archive_fingerprint(origin_path)
    marker = {
        "version": 1,
        "project": project,
        "backup": archive[1],
        "identities": identities,
        "fingerprints": recovery.fingerprints(final),
        "image": image,
        "precommit_sha256": proof[1],
        "origin_sha256": origin[1],
    }
    # Partial writes are visible, so original recovery remains blocked on failure.
    helper._write(marker_path, key, marker)
    return marker


def verify(output, key, *, project, identities, source, stop_output=None):
    saved, _record, current = _context(
        output, key, project, identities, source, stop_output=stop_output, committed_resume=True
    )
    marker = helper._read(recovery.private_path(str(output) + ".compose-cutover-commit"), key)
    if (
        not isinstance(marker, dict)
        or set(marker)
        != {
            "version",
            "project",
            "backup",
            "identities",
            "fingerprints",
            "image",
            "precommit_sha256",
            "origin_sha256",
        }
        or marker["version"] != 1
        or marker["project"] != project
        or marker["backup"] != saved["backup_sha256"]
        or marker["identities"] != identities
        or marker["fingerprints"] != recovery.fingerprints(current)
        or marker["image"] != saved["target_images"]["ops-service"]
        or _archive_fingerprint(output)[1] != saved["backup_sha256"]
        or _archive_fingerprint(recovery.private_path(str(output) + ".precommit-proof"))[1]
        != marker["precommit_sha256"]
        or _archive_fingerprint(recovery.private_path(str(output) + ".compose-cutover-origin"))[1]
        != marker["origin_sha256"]
    ):
        raise ValueError("Committed cutover marker differs")
    if not os.path.lexists(str(output) + ".compose-cutover-commit"):
        raise ValueError("Committed cutover marker missing")
    _old_containers_absent(saved)
