"""Authenticated worker access to bounded, run-owned evaluation artifacts."""

import hashlib
import json
import re
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.http import HttpResponse
from django.utils.crypto import constant_time_compare
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from .artifact_files import (
    MAX_FILE_BYTES,
    MAX_RECEIPT_BYTES,
    RESULT_FILES,
    RUN_COMPARISON_FORMAT,
    comparison_bytes,
)
from .artifact_store import ResultsUnavailable, read_artifact, read_db_artifact
from .execution_spec import digest as json_digest
from .models import EvaluationArtifact, EvaluationArtifactWriter, EvaluationRun

_HASH = re.compile(r"[0-9a-f]{64}\Z")
_RECEIPT = re.compile(r"capture/usage-(0|[1-9][0-9]{0,2})\.json\Z")
_WRITABLE = (RESULT_FILES - {"evaluation/report.html"}) | {"evaluation/results.json"}
_MUTABLE = {"capture/capture.json", "evaluation/manifest.json"}
_ACTIVE = {"REQUESTED", "QUEUED", "RUNNING", "CANCELLING"}
_SOURCE_FILES = {
    "request.json",
    "evaluation/manifest.json",
    "capture/capture.json",
    "reference-capture.json",
    "recovery-fixture.json",
}


class InvalidWriter(Exception):
    pass


def _identity(request):
    token = settings.LLMOPS_BUDGET_TOKEN
    if len(token) < 32 or not constant_time_compare(
        request.headers.get("Authorization", ""), "Bearer " + token
    ):
        raise InvalidWriter
    try:
        flow = UUID(request.headers["X-Evaluation-Flow-Id"])
        worker = UUID(request.headers["X-Evaluation-Worker-Id"])
    except (KeyError, ValueError, TypeError):
        raise InvalidWriter from None
    return flow, worker, request.headers.get("X-Evaluation-Spec-Sha256", "")


def _name_limit(name):
    receipt = _RECEIPT.fullmatch(name)
    if receipt and int(receipt.group(1)) <= 511:
        return MAX_RECEIPT_BYTES
    if name in _WRITABLE:
        return MAX_FILE_BYTES
    raise InvalidWriter


def _verified_body(request, limit):
    length = int(request.headers.get("Content-Length", "-1"))
    if length < 0 or length > limit or request.headers.get("Content-Encoding"):
        raise InvalidWriter
    raw = request._request.read(length + 1)
    digest = hashlib.sha256(raw).hexdigest()
    if len(raw) != length or digest != request.headers.get("X-Artifact-Sha256"):
        raise InvalidWriter
    return raw, digest


def _locked_writer(run_id, identity, *, create=False):
    run = EvaluationRun.objects.select_for_update().filter(pk=run_id).first()
    if run is None:
        raise InvalidWriter
    flow, worker, spec = identity
    if run.prefect_flow_run_id != flow or run.execution_spec_sha256 != spec:
        raise InvalidWriter
    if (spec and not _HASH.fullmatch(spec)) or (
        run.execution_mode in {"live", "judge"} and not _HASH.fullmatch(spec)
    ):
        raise InvalidWriter
    owner = EvaluationArtifactWriter.objects.select_for_update().filter(run_id=run_id).first()
    if owner is None:
        if not create or run.status not in _ACTIVE:
            raise InvalidWriter
        owner = EvaluationArtifactWriter.objects.create(
            run_id=run_id, worker_id=worker, flow_id=flow, spec_hash=spec
        )
    if (owner.worker_id, owner.flow_id, owner.spec_hash) != (worker, flow, spec):
        raise InvalidWriter
    return run


def _monotonic(name, before, after):
    """Reject completed data being replaced by an earlier partial snapshot."""
    try:
        old, new = json.loads(before), json.loads(after)
        if not isinstance(old, dict) or not isinstance(new, dict):
            return False
        for key in ("completed", "faithfulnessCompleted", "answerRelevancyCompleted"):
            if old.get(key) is True and new.get(key) is not True:
                return False
        for key in ("model_api_calls", "modelApiCalls"):
            if key in old and (not isinstance(new.get(key), int) or new[key] < old[key]):
                return False
        if name == "evaluation/manifest.json" and old.get("status") in {"completed", "failed"}:
            return False
        if name == "capture/capture.json":
            old_cases, new_cases = old.get("cases", []), new.get("cases", [])
            if (
                not isinstance(old_cases, list)
                or not isinstance(new_cases, list)
                or len(new_cases) < len(old_cases)
            ):
                return False
            for previous, current in zip(old_cases, new_cases, strict=False):
                if not isinstance(previous, dict) or not isinstance(current, dict):
                    return False
                for key in ("caseId", "requestSha256", "outcome", "response"):
                    if key in previous and previous[key] != current.get(key):
                        return False
        return True
    except (ValueError, TypeError):
        return False


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def claim(request, run_id):
    try:
        identity = _identity(request)
        with transaction.atomic():
            _locked_writer(run_id, identity, create=True)
    except InvalidWriter:
        return Response({"code": "ARTIFACT_WRITER_DENIED"}, status=409)
    return Response({"accepted": True})


@api_view(["PUT"])
@authentication_classes([])
@permission_classes([AllowAny])
def put_comparison(request, run_id):
    try:
        identity = _identity(request)
        raw, digest = _verified_body(request, MAX_FILE_BYTES)
        comparison = json.loads(raw)
        if not isinstance(comparison, dict) or not comparison:
            raise InvalidWriter
        # The producer sends canonical JSON. Check before MySQL normalizes key order.
        if raw != comparison_bytes(comparison):
            raise InvalidWriter
        with transaction.atomic():
            run = _locked_writer(run_id, identity)
            if run.comparison:
                if json_digest(run.comparison) != digest:
                    raise InvalidWriter
            else:
                if (
                    run.status == "COMPLETED"
                    or EvaluationArtifact.objects.filter(
                        run_id=run_id, name="evaluation/comparison.json"
                    ).exists()
                ):
                    raise InvalidWriter
                if EvaluationArtifactWriter.objects.filter(
                    run_id=run_id, journal_synced=True
                ).exists():
                    raise InvalidWriter
                run.comparison = comparison
                run.save(update_fields=["comparison"])
    except (InvalidWriter, ValueError, TypeError, RecursionError):
        return Response({"code": "COMPARISON_WRITE_CONFLICT"}, status=409)
    return Response({"accepted": True, "sha256": digest})


@api_view(["PUT"])
@authentication_classes([])
@permission_classes([AllowAny])
def put_artifact(request, run_id, name):
    try:
        identity = _identity(request)
        if name == "evaluation/comparison.json":
            raise InvalidWriter
        raw, digest = _verified_body(request, _name_limit(name))
        json.loads(raw)
        with transaction.atomic():
            run = _locked_writer(run_id, identity)
            owner = EvaluationArtifactWriter.objects.get(run_id=run_id)
            record = (
                EvaluationArtifact.objects.select_for_update()
                .filter(run_id=run_id, name=name)
                .first()
            )
            if record is not None:
                current = bytes(record.content)
                if (
                    len(current) != record.byte_size
                    or hashlib.sha256(current).hexdigest() != record.sha256
                ):
                    raise InvalidWriter
                if current != raw:
                    if (
                        owner.journal_synced
                        or name not in _MUTABLE
                        or run.status == "COMPLETED"
                        or request.headers.get("If-Match") != record.sha256
                        or not _monotonic(name, current, raw)
                    ):
                        raise InvalidWriter
                    record.content, record.sha256, record.byte_size = raw, digest, len(raw)
                    record.version += 1
                    record.save(
                        update_fields=["content", "sha256", "byte_size", "version", "updated_at"]
                    )
            else:
                if owner.journal_synced or request.headers.get("If-None-Match") != "*":
                    raise InvalidWriter
                record = EvaluationArtifact.objects.create(
                    run_id=run_id, name=name, content=raw, sha256=digest, byte_size=len(raw)
                )
    except (InvalidWriter, ValueError, TypeError, UnicodeError):
        return Response({"code": "ARTIFACT_WRITE_CONFLICT"}, status=409)
    return Response({"accepted": True, "sha256": record.sha256, "version": record.version})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def finish_journal(request, run_id):
    """Finalize only after every journal artifact matches its durable DB bytes."""
    try:
        identity = _identity(request)
        length = int(request.headers.get("Content-Length", "-1"))
        if not 0 < length <= 131072 or request.headers.get("Content-Encoding"):
            raise InvalidWriter
        body = request._request.read(length + 1)
        if len(body) != length:
            raise InvalidWriter
        items = json.loads(body)
        if not isinstance(items, dict) or len(items) > 600 or "request.json" not in items:
            raise InvalidWriter
        for name, digest in items.items():
            _name_limit(name)
            if not isinstance(digest, str) or not _HASH.fullmatch(digest):
                raise InvalidWriter
        with transaction.atomic():
            run = _locked_writer(run_id, identity)
            owner = EvaluationArtifactWriter.objects.get(run_id=run_id)
            records = list(EvaluationArtifact.objects.select_for_update().filter(run_id=run_id))
            if len(records) != len(items):
                raise InvalidWriter
            for item in records:
                raw = bytes(item.content)
                if (
                    items.get(item.name) != item.sha256
                    or len(raw) != item.byte_size
                    or hashlib.sha256(raw).hexdigest() != item.sha256
                ):
                    raise InvalidWriter
                if item.name == "evaluation/manifest.json":
                    manifest = json.loads(raw)
                    if not isinstance(manifest, dict):
                        raise InvalidWriter
                    if (
                        manifest.get("status") == "completed"
                        and manifest.get("report_format") == RUN_COMPARISON_FORMAT
                        and (
                            not run.comparison
                            or manifest.get("comparison_sha256") != json_digest(run.comparison)
                        )
                    ):
                        raise InvalidWriter
            owner.journal_synced = True
            owner.save(update_fields=["journal_synced"])
    except (InvalidWriter, ValueError, TypeError, UnicodeError):
        return Response({"code": "JOURNAL_SYNC_CONFLICT"}, status=409)
    return Response({"accepted": True})


@api_view(["GET"])
@authentication_classes([])
@permission_classes([AllowAny])
def get_artifact(request, run_id, target_run_id, name):
    try:
        identity = _identity(request)
        _name_limit(name)
        with transaction.atomic():
            run = _locked_writer(run_id, identity)
            allowed = {
                str(run.pk),
                str(run.source_run_id),
                str((run.reference_config or {}).get("run_id")),
            }
            if str(target_run_id) not in allowed:
                raise InvalidWriter
            if target_run_id != run_id:
                receipt = _RECEIPT.fullmatch(name)
                allowed_receipt = (
                    run.execution_mode == "judge"
                    and target_run_id == run.source_run_id
                    and receipt is not None
                    and int(receipt.group(1))
                    < len((run.execution_spec.get("dataset") or {}).get("case_ids", []))
                )
                if (
                    name not in _SOURCE_FILES and not allowed_receipt
                ) or not EvaluationRun.objects.filter(
                    pk=target_run_id, dataset_id=run.dataset_id
                ).exists():
                    raise InvalidWriter
        raw = read_db_artifact(target_run_id, name, max_bytes=_name_limit(name))
        if raw is None and target_run_id != run_id and name in RESULT_FILES:
            raw = read_artifact(target_run_id, name)
        if raw is None:
            return Response({"code": "ARTIFACT_NOT_FOUND"}, status=404)
    except (InvalidWriter, ResultsUnavailable, ValueError):
        return Response({"code": "ARTIFACT_READ_DENIED"}, status=409)
    response = HttpResponse(raw, content_type="application/octet-stream")
    response["Content-Length"] = str(len(raw))
    response["X-Artifact-Sha256"] = hashlib.sha256(raw).hexdigest()
    response["Cache-Control"] = "no-store"
    return response
