"""Ops의 로컬 또는 내부 HTTP 저장소 읽기. 원격 장애 시 로컬 사본으로 대체하지 않는다."""

import hashlib
import json
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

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
    validate_token,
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


class NoArtifactRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def remote_read(path, *, max_bytes=MAX_FILE_BYTES):
    try:
        endpoint = settings.LLMOPS_ARTIFACT_URL
        parsed = urlsplit(endpoint)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.hostname.endswith(".invalid")
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or any(char.isspace() for char in endpoint)
        ):
            raise ValueError("Invalid artifact endpoint")
        validate_token(settings.LLMOPS_ARTIFACT_TOKEN)
        request = Request(
            endpoint.rstrip("/") + path,
            headers={"Authorization": f"Bearer {settings.LLMOPS_ARTIFACT_TOKEN}"},
        )
        # Do not forward storage credentials to a redirect or environment-configured proxy.
        with build_opener(ProxyHandler({}), NoArtifactRedirect()).open(
            request, timeout=3
        ) as response:
            if response.status != 200 or response.headers.get("Content-Encoding"):
                raise ValueError("Invalid artifact response")
            raw = response.read(max_bytes + 1)
            if len(raw) > max_bytes or int(response.headers["Content-Length"]) != len(raw):
                raise ValueError("Incomplete or oversized artifact")
            return raw
    except HTTPError as exc:
        exc.close()
        raise ResultsUnavailable from None
    except (OSError, ValueError, TypeError, HTTPException) as exc:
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
        if settings.LLMOPS_ARTIFACT_URL:
            return remote_read("/v1/results/" + qualified_name)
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
        if settings.LLMOPS_ARTIFACT_URL:
            return remote_read(
                f"/v1/usage-receipts/{run_id}/{sequence}", max_bytes=MAX_RECEIPT_BYTES
            )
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
        if settings.LLMOPS_ARTIFACT_URL and not settings.LLMOPS_LOCAL_EVIDENCE:
            return remote_read("/v1/evidence/" + quote(name, safe="/"))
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
