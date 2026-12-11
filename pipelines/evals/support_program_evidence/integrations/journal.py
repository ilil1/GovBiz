"""Retry run-owned evaluation journals without making another model call."""

import hashlib
import json
import logging
import re
import shutil
from pathlib import Path
from uuid import UUID

from filelock import FileLock, Timeout
from govbiz_evaluation_contracts.artifact_files import RESULT_FILES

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
    for name, path in paths:
        if unsupported and name == "evaluation/manifest.json":
            continue
        raw = path.read_bytes()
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
