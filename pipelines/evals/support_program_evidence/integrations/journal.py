"""Retry run-owned evaluation journals without making another model call."""

import hashlib
import json
import logging
import re
import shutil
from pathlib import Path
from uuid import UUID

from filelock import FileLock, Timeout
from govbiz_evaluation_contracts.artifact_files import MAX_FILE_BYTES, RESULT_FILES, RUN_COMPARISON_FORMAT, comparison_bytes

from support_program_evidence.integrations.artifact_client import ArtifactClient, ArtifactUnavailable

LOGGER = logging.getLogger(__name__)
_FILES = (RESULT_FILES - {"evaluation/report.html"}) | {"evaluation/results.json"}
_RECEIPT = re.compile(r"capture/usage-(0|[1-9][0-9]{0,2})\.json\Z")
_SCRATCH = re.compile(r"inputs/managed/[^/]+/(?:fixture|capture)\.json\Z")


def _identifier(value):
    identifier = str(UUID(str(value)))
    if str(value) != identifier:
        raise ArtifactUnavailable("Invalid journal identity")
    return identifier


def journal_lock(journal_root, run_id):
    identifier = _identifier(run_id)
    journal = Path(journal_root)
    if journal.is_symlink() or not journal.is_dir():
        raise ArtifactUnavailable("Invalid journal directory")
    locks = journal / ".locks"
    if locks.is_symlink():
        raise ArtifactUnavailable("Invalid journal lock directory")
    locks.mkdir(exist_ok=True)
    target = locks / f"{identifier}.lock"
    if target.is_symlink():
        raise ArtifactUnavailable("Invalid journal lock")
    return FileLock(str(target), timeout=0)


def _legacy_comparison(client, raw, manifest_path):
    """Resume an older journal without creating another comparison artifact."""
    if len(raw) > MAX_FILE_BYTES:
        raise ArtifactUnavailable("Legacy comparison is too large")
    existing = client.get(client.run_id, "evaluation/comparison.json", missing_ok=True)
    if existing is not None and existing != raw:
        raise ArtifactUnavailable("Stored legacy comparison differs from the journal")

    if manifest_path is None or manifest_path.stat().st_size > MAX_FILE_BYTES:
        raise ArtifactUnavailable("Legacy comparison has no valid manifest")
    try:
        manifest = json.loads(manifest_path.read_bytes())
        if not isinstance(manifest, dict):
            raise ValueError("Invalid manifest")
        hashes = manifest.get("artifact_sha256", {})
        if existing is not None:
            if manifest.get("status") == "completed" and (
                not isinstance(hashes, dict) or hashes.get("comparison.json") != hashlib.sha256(raw).hexdigest()
            ):
                raise ValueError("Stored comparison differs from completed manifest")
            # Leave the old manifest and its already durable bytes intact.
            return None
        comparison = json.loads(raw)
        if (
            not isinstance(comparison, dict)
            or comparison.get("schema_version") != 2
            or manifest.get("report_format") != "comparison-json-v1"
            or manifest.get("status") != "completed"
            or manifest.get("report") != "comparison.json"
            or not isinstance(hashes, dict)
            or hashes.get("comparison.json") != hashlib.sha256(raw).hexdigest()
            or not re.fullmatch(r"[a-f0-9]{32}", str(comparison.get("evaluation_run_id", "")))
            or comparison["evaluation_run_id"] != manifest.get("evaluation_run_id")
        ):
            raise ValueError("Unverified legacy comparison")
        manifest.pop("report")
        hashes.pop("comparison.json")
        manifest.update(report_format=RUN_COMPARISON_FORMAT,
                        comparison_sha256=hashlib.sha256(comparison_bytes(comparison)).hexdigest())
        # Identical retry bytes allow recovery after an acknowledgement was lost.
        updated = (json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    except (ValueError, KeyError, TypeError, RecursionError) as error:
        raise ArtifactUnavailable("Invalid legacy comparison or manifest") from error
    client.put_comparison(comparison)
    return updated


def flush_journal(client, output):
    """Upload and read back supported files, publishing a manifest only at the end."""
    output = Path(output)
    if output.is_symlink() or not output.is_dir():
        raise ArtifactUnavailable("Invalid evaluation journal")
    paths = []
    unsupported = False
    for path in output.rglob("*"):
        if path.is_symlink():
            raise ArtifactUnavailable("Journal links are not allowed")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ArtifactUnavailable("Journal contains a non-regular file")
        name = path.relative_to(output).as_posix()
        match = _RECEIPT.fullmatch(name)
        if name in _FILES or (match and int(match.group(1)) <= 511):
            paths.append((name, path))
        elif not _SCRATCH.fullmatch(name):
            unsupported = True
    paths.sort(key=lambda item: (item[0] == "evaluation/manifest.json", item[0]))
    inventory = {}
    manifest_path = dict(paths).get("evaluation/manifest.json")
    updated_manifest = None
    for name, path in paths:
        if unsupported and name in {"evaluation/comparison.json", "evaluation/manifest.json"}:
            continue
        raw = path.read_bytes()
        if name == "evaluation/comparison.json":
            updated_manifest = _legacy_comparison(client, raw, manifest_path)
            if updated_manifest is None:
                inventory[name] = hashlib.sha256(raw).hexdigest()
            continue
        if name == "evaluation/manifest.json" and updated_manifest is not None:
            raw = updated_manifest
        client.put(name, raw)
        if client.get(client.run_id, name) != raw:
            raise ArtifactUnavailable("Stored artifact verification failed")
        inventory[name] = hashlib.sha256(raw).hexdigest()
    if unsupported:
        raise ArtifactUnavailable("Unrecognized journal files were retained")
    client.finish_journal(inventory)


def replay_one(journal_root, run_id):
    """Retry one stale journal; never infer the owner of an incomplete marker."""
    identifier = _identifier(run_id)
    root = Path(journal_root)
    with journal_lock(root, identifier):
        output = root / identifier
        if output.is_symlink() or not output.is_dir():
            raise ArtifactUnavailable("Invalid evaluation journal")
        marker_path = output / "request.json"
        if marker_path.is_symlink() or not marker_path.is_file():
            raise ArtifactUnavailable("Journal identity marker is missing")
        try:
            marker = json.loads(marker_path.read_bytes())
            if not isinstance(marker, dict) or marker.get("request_id") != identifier:
                raise ValueError("run mismatch")
            flow = _identifier(marker["prefect_flow_run_id"])
            spec_hash = marker.get("execution_spec_sha256", "")
            if not isinstance(spec_hash, str):
                raise ValueError("spec mismatch")
            client = ArtifactClient(identifier, flow, spec_hash)
            client.claim()
            flush_journal(client, output)
        except (OSError, KeyError, TypeError, ValueError) as error:
            raise ArtifactUnavailable("Journal identity or contents are invalid") from error
        shutil.rmtree(output)


def replay_journals(results_root):
    """Best effort retry; one bad or active journal cannot block the rest."""
    journal = Path(results_root) / ".journal"
    if not journal.exists():
        return
    if journal.is_symlink() or not journal.is_dir():
        raise ArtifactUnavailable("Invalid journal directory")
    for output in journal.iterdir():
        try:
            identifier = _identifier(output.name)
        except (ValueError, ArtifactUnavailable):
            continue
        try:
            replay_one(journal, identifier)
        except Timeout:
            continue
        except (ArtifactUnavailable, OSError):
            LOGGER.warning("Evaluation journal retry failed; files were retained")


def replay_periodically(stop, results_root, interval=60):
    while not stop.is_set():
        try:
            replay_journals(results_root)
        except (ArtifactUnavailable, OSError):
            LOGGER.warning("Evaluation journals could not be inspected")
        if stop.wait(interval):
            return
