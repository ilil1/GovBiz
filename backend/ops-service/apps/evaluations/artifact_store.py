"""Ops DB의 평가 결과와 기존 파일 기반 기록 및 공고 근거를 읽는다."""

import hashlib
import json

from django.conf import settings
from django.db import DatabaseError

from .artifact_files import (
    EVIDENCE_FILES,
    MAX_FILE_BYTES,
    MAX_RECEIPT_BYTES,
    RUN_COMPARISON_FORMAT,
    comparison_bytes,
    read_file,
    receipt_name,
    result_name,
)


class ResultsUnavailable(Exception):
    pass


def read_db_artifact(run_id, name, *, max_bytes=MAX_FILE_BYTES):
    """Return verified original bytes; None alone means a legacy row is absent."""
    from .models import EvaluationArtifact

    try:
        artifact = EvaluationArtifact.objects.filter(run_id=run_id, name=name).first()
    except DatabaseError as exc:
        raise ResultsUnavailable from exc
    if artifact is None:
        return None
    raw = bytes(artifact.content)
    if len(raw) > max_bytes or len(raw) != artifact.byte_size:
        raise ResultsUnavailable
    if hashlib.sha256(raw).hexdigest() != artifact.sha256:
        raise ResultsUnavailable
    return raw


def legacy_fallback_allowed(run_id):
    """A DB-owned run must never silently read a coincidentally stale file."""
    from .models import EvaluationArtifactWriter

    try:
        return not EvaluationArtifactWriter.objects.filter(run_id=run_id).exists()
    except DatabaseError as exc:
        raise ResultsUnavailable from exc


def stored_comparison_bytes(comparison, manifest):
    """Verify the canonical bytes hashed by the worker, independent of MySQL key order."""
    if not isinstance(comparison, dict) or not comparison:
        raise ResultsUnavailable
    raw = comparison_bytes(comparison)
    if hashlib.sha256(raw).hexdigest() != manifest.get("comparison_sha256"):
        raise ResultsUnavailable
    return raw


def read_artifact(run_id, name):
    try:
        qualified_name = result_name(run_id, name)
        # Existing consumers, including historical quality assessment fingerprints, use bytes.
        if name == "evaluation/comparison.json":
            manifest = json.loads(read_db_artifact(run_id, "evaluation/manifest.json") or b"{}")
            if (
                isinstance(manifest, dict)
                and manifest.get("report_format") == RUN_COMPARISON_FORMAT
            ):
                from .models import EvaluationRun

                comparison = (
                    EvaluationRun.objects.values_list("comparison", flat=True)
                    .filter(pk=run_id)
                    .first()
                )
                return stored_comparison_bytes(comparison, manifest)
        raw = read_db_artifact(run_id, name)
        if raw is not None:
            return raw
        if not legacy_fallback_allowed(run_id):
            raise ResultsUnavailable
        return read_file(settings.LLMOPS_RESULTS_DIR, qualified_name)
    except (DatabaseError, OSError, ValueError) as exc:
        raise ResultsUnavailable from exc


def read_usage_receipt(run_id, sequence):
    try:
        name = receipt_name(run_id, sequence)
        raw = read_db_artifact(run_id, name.split("/", 1)[1], max_bytes=MAX_RECEIPT_BYTES)
        if raw is not None:
            return raw
        if not legacy_fallback_allowed(run_id):
            raise ResultsUnavailable
        return read_file(settings.LLMOPS_RESULTS_DIR, name, max_bytes=MAX_RECEIPT_BYTES)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise ResultsUnavailable from exc


def read_evidence(name):
    try:
        if name.startswith("managed/"):
            from .catalog import read_managed_evidence

            return read_managed_evidence(name)
        if name not in EVIDENCE_FILES:
            raise ValueError("Unknown evidence")
        return read_file(settings.LLMOPS_EVIDENCE_DIR, name)
    except (OSError, ValueError, KeyError) as exc:
        raise ResultsUnavailable from exc


def check_results():
    try:
        from .models import EvaluationArtifact

        EvaluationArtifact.objects.exists()
        return True
    except DatabaseError:
        return False
