"""Fail-closed recovery journal for staged retired vector cache."""

import hashlib
import json
import os
import re

from infrastructure.compose.scripts import ops_compose_maintenance_recovery as recovery
from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper

VECTOR_JOURNAL_VERIFIED = True
_OWNER = re.compile(r"^[a-f0-9]{32}$")
_DIGEST = re.compile(r"^[a-f0-9]{64}$")


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    if len(encoded) > 900_000:
        raise ValueError("Vector recovery evidence exceeds limit")
    return hashlib.sha256(encoded).hexdigest()


def _state_path(output):
    return recovery.private_path(str(output) + ".vector-state")


def begin(output, key, *, volume, owner, archive_sha256, evidence):
    """Persist backup evidence and exact recovery volume before creating a helper."""
    if not VECTOR_JOURNAL_VERIFIED:
        raise ValueError("Vector journal remains disabled")
    if (
        not isinstance(owner, str)
        or not _OWNER.fullmatch(owner)
        or volume != "govbiz-cache-" + owner
    ):
        raise ValueError("Invalid cache recovery volume")
    if not isinstance(archive_sha256, str) or not _DIGEST.fullmatch(archive_sha256):
        raise ValueError("Invalid authenticated backup digest")
    from infrastructure.compose.scripts.ops_compose_maintenance_restore import _vector_cache_evidence

    validated = _vector_cache_evidence(evidence)
    if not validated:
        raise ValueError("Authenticated cache evidence is empty")
    state = {
        "version": 1,
        "volume": volume,
        "owner": owner,
        "archive_sha256": archive_sha256,
        "evidence": validated,
    }
    _digest(state)
    helper._write(_state_path(output), key, state)
    return state


def _load(output, key):
    state = helper._read(_state_path(output), key)
    if (
        not isinstance(state, dict)
        or set(state) != {"version", "volume", "owner", "archive_sha256", "evidence"}
        or state["version"] != 1
    ):
        raise ValueError("Invalid vector recovery journal")
    if (
        not isinstance(state["owner"], str)
        or not _OWNER.fullmatch(state["owner"])
        or state["volume"] != "govbiz-cache-" + state["owner"]
    ):
        raise ValueError("Invalid vector recovery ownership")
    if not isinstance(state["archive_sha256"], str) or not _DIGEST.fullmatch(
        state["archive_sha256"]
    ):
        raise ValueError("Invalid vector backup identity")
    from infrastructure.compose.scripts.ops_compose_maintenance_restore import _vector_cache_evidence

    if not _vector_cache_evidence(state["evidence"]):
        raise ValueError("Vector recovery evidence is missing")
    _digest(state)
    return state


def conclude(output, key, query, mysql, *, outcome):
    """Record a verified migration or separately verified cache restoration."""
    if not VECTOR_JOURNAL_VERIFIED or outcome not in {"migrated", "restored"}:
        raise ValueError("Vector recovery conclusion remains disabled")
    state = _load(output, key)
    # The exact labelled, exited helper and its DB sessions are checked here.
    suffix = ".vector-stage" if outcome == "migrated" else ".vector-restore"
    helper._require(str(output) + suffix, key, query, mysql, require_success=True)
    if not os.path.lexists(str(output) + suffix + ".migration-success"):
        raise ValueError("Vector helper success evidence is missing")
    if outcome == "migrated":
        helper._require(output, key, query, mysql, require_success=True)
        if not os.path.lexists(str(output) + ".migration-success"):
            raise ValueError("Migration success evidence is missing")
    marker = {"version": 1, "state_sha256": _digest(state), "outcome": outcome}
    helper._write(recovery.private_path(str(output) + ".vector-outcome"), key, marker)


def require_outcome(output, key, query, mysql):
    """Never resume a writer while a cache stage has an uncertain outcome."""
    path = str(output) + ".vector-state"
    if not os.path.lexists(path):
        return
    state = _load(output, key)
    if not os.path.lexists(str(output) + ".vector-outcome"):
        raise ValueError("Vector cleanup outcome is unverified; writers remain stopped")
    marker = helper._read(recovery.private_path(str(output) + ".vector-outcome"), key)
    if (
        not isinstance(marker, dict)
        or set(marker) != {"version", "state_sha256", "outcome"}
        or marker["version"] != 1
        or marker["state_sha256"] != _digest(state)
        or marker["outcome"] not in {"migrated", "restored"}
    ):
        raise ValueError("Vector cleanup outcome is unverified; writers remain stopped")
    suffix = ".vector-stage" if marker["outcome"] == "migrated" else ".vector-restore"
    helper._require(str(output) + suffix, key, query, mysql, require_success=True)
    if not os.path.lexists(str(output) + suffix + ".migration-success"):
        raise ValueError("Vector cleanup helper is unverified; writers remain stopped")
