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
    MAX_RESULT_BATCH_BYTES,
    RESULT_FILES,
    RUN_COMPARISON_FORMAT,
)
from .artifact_store import (
    ResultsUnavailable,
    read_artifact,
    read_db_artifact,
)
from .execution_spec import EVALUATION_SCOPE
from .execution_spec import digest as json_digest
from .models import EvaluationArtifact, EvaluationArtifactWriter, EvaluationRun
from .services import read_result

_HASH = re.compile(r"[0-9a-f]{64}\Z")
_RECEIPT = re.compile(r"capture/usage-(0|[1-9][0-9]{0,2})\.json\Z")
_WRITABLE = (RESULT_FILES - {"evaluation/report.html"}) | {"evaluation/results.json"}
_CHECKPOINTS = {"request.json", "capture/capture.json"}
_ACTIVE = {"REQUESTED", "QUEUED", "RUNNING", "CANCELLING"}
_SOURCE_FILES = {
    "request.json",
    "evaluation/manifest.json",
    "capture/capture.json",
    "reference-capture.json",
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
    if (
        run is None
        or run.execution_mode not in {"live", "replay", "prepare"}
        or (
            run.execution_mode == "prepare" and (not run.experiment_id or run.status not in _ACTIVE)
        )
        or not isinstance(run.execution_spec, dict)
        or run.execution_spec.get("evaluation_scope", EVALUATION_SCOPE) != EVALUATION_SCOPE
    ):
        raise InvalidWriter
    flow, worker, spec = identity
    if run.execution_id != flow or run.execution_spec_sha256 != spec:
        raise InvalidWriter
    if (spec or run.execution_mode in {"live", "prepare"}) and not _HASH.fullmatch(spec):
        raise InvalidWriter
    owner = EvaluationArtifactWriter.objects.select_for_update().filter(run_id=run_id).first()
    if owner is None:
        if not create or run.status not in _ACTIVE:
            raise InvalidWriter
        owner = EvaluationArtifactWriter.objects.create(
            run_id=run_id, worker_id=worker, flow_id=flow, spec_hash=spec, result_verified=False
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


def _save_record(run, record, name, raw, digest, previous, *, sealed):
    """Keep the same conditional-write rules for early and batched records."""
    if record is None:
        if sealed or previous is not None:
            raise InvalidWriter
        return EvaluationArtifact.objects.create(
            run_id=run.pk, name=name, content=raw, sha256=digest, byte_size=len(raw)
        )
    current = bytes(record.content)
    if len(current) != record.byte_size or hashlib.sha256(current).hexdigest() != record.sha256:
        raise InvalidWriter
    if current == raw:
        return record
    if (
        sealed
        or name != "capture/capture.json"
        or run.status == "COMPLETED"
        or previous != record.sha256
        or not _monotonic(name, current, raw)
    ):
        raise InvalidWriter
    record.content, record.sha256, record.byte_size = raw, digest, len(raw)
    record.version += 1
    record.save(update_fields=["content", "sha256", "byte_size", "version", "updated_at"])
    return record


@api_view(["PUT"])
@authentication_classes([])
@permission_classes([AllowAny])
def put_artifact(request, run_id, name):
    try:
        identity = _identity(request)
        if name not in _CHECKPOINTS and not _RECEIPT.fullmatch(name):
            raise InvalidWriter
        raw, digest = _verified_body(request, _name_limit(name))
        json.loads(raw)
        with transaction.atomic():
            run = _locked_writer(run_id, identity)
            if run.execution_mode == "prepare" and name == "request.json":
                raise InvalidWriter
            owner = EvaluationArtifactWriter.objects.get(run_id=run_id)
            record = (
                EvaluationArtifact.objects.select_for_update()
                .filter(run_id=run_id, name=name)
                .first()
            )
            if record is None and request.headers.get("If-None-Match") != "*":
                raise InvalidWriter
            record = _save_record(
                run,
                record,
                name,
                raw,
                digest,
                request.headers.get("If-Match"),
                sealed=owner.journal_synced,
            )
    except (InvalidWriter, ValueError, TypeError, RecursionError):
        return Response({"code": "ARTIFACT_WRITE_CONFLICT"}, status=409)
    return Response({"accepted": True, "sha256": record.sha256, "version": record.version})


def _result_batch(request):
    """Decode and validate the payload before acquiring any database locks."""
    raw, _ = _verified_body(request, MAX_RESULT_BATCH_BYTES)
    batch = json.loads(raw)
    if not isinstance(batch, dict) or set(batch) != {"stored", "records", "comparison"}:
        raise InvalidWriter
    stored, records, comparison = batch["stored"], batch["records"], batch["comparison"]
    if not isinstance(stored, dict) or not isinstance(records, dict):
        raise InvalidWriter
    names = stored.keys() | records.keys()
    if "request.json" not in names or len(names) > 600 or "evaluation/comparison.json" in names:
        raise InvalidWriter
    for name, digest in stored.items():
        _name_limit(name)
        if name not in _CHECKPOINTS and not _RECEIPT.fullmatch(name):
            raise InvalidWriter
        if not isinstance(digest, str) or not _HASH.fullmatch(digest):
            raise InvalidWriter

    pending = {}
    manifest = None
    results = None
    for name, content in records.items():
        if not isinstance(content, str):
            raise InvalidWriter
        data = content.encode("utf-8")
        if not 0 < len(data) <= _name_limit(name):
            raise InvalidWriter
        value = json.loads(data)
        if name == "evaluation/manifest.json":
            if not isinstance(value, dict):
                raise InvalidWriter
            manifest = value
        elif name == "evaluation/results.json":
            if not isinstance(value, list) or not value:
                raise InvalidWriter
            results = value
        pending[name] = (data, hashlib.sha256(data).hexdigest())

    # Preflight or execution failures may have diagnostics but no completed evaluation.
    if comparison is None:
        if results is not None or (manifest is not None and manifest.get("status") != "failed"):
            raise InvalidWriter
    elif (
        not manifest
        or manifest.get("report_format") != RUN_COMPARISON_FORMAT
        or not isinstance(comparison, dict)
        or not results
        or any(not isinstance(row, dict) or not row.get("case_id") for row in results)
        or [row["case_id"] for row in results] != comparison.get("case_ids")
    ):
        raise InvalidWriter
    return stored, pending, comparison


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def finish_results(request, run_id):
    """Commit final records, comparison and the write seal together."""
    try:
        identity = _identity(request)
        stored, pending, comparison = _result_batch(request)
        inputs = {}
        if comparison and comparison.get("judge_resume"):
            raise InvalidWriter
        with transaction.atomic():
            run = _locked_writer(run_id, identity)
            if run.execution_mode == "prepare":
                raise InvalidWriter
            owner = EvaluationArtifactWriter.objects.get(run_id=run_id)
            existing = {
                row.name: row
                for row in EvaluationArtifact.objects.select_for_update().filter(run_id=run_id)
            }
            if existing.keys() - stored.keys() - pending.keys() or stored.keys() - existing.keys():
                raise InvalidWriter
            for name in stored.keys() - pending.keys():
                row = existing[name]
                raw = bytes(row.content)
                if (
                    stored[name] != row.sha256
                    or len(raw) != row.byte_size
                    or hashlib.sha256(raw).hexdigest() != row.sha256
                ):
                    raise InvalidWriter
                inputs[name] = raw

            if owner.journal_synced or run.comparison:
                if json_digest(run.comparison) != json_digest(comparison or {}):
                    raise InvalidWriter
            if comparison is not None and not owner.journal_synced:
                if run.status == "COMPLETED":
                    raise InvalidWriter
                run.comparison = comparison
                # 중간 기록과 새 원본을 함께 검증한다. 재전송은 기존 저장 내용과만 대조한다.
                for name, (data, _) in pending.items():
                    inputs[name] = data
                read_result(run, read=lambda _target, name: inputs[name])
                run.save(update_fields=["comparison"])

            for name, (data, digest) in pending.items():
                _save_record(
                    run,
                    existing.get(name),
                    name,
                    data,
                    digest,
                    stored.get(name),
                    sealed=owner.journal_synced,
                )
            if not owner.journal_synced:
                owner.journal_synced = True
                owner.result_verified = comparison is not None
                owner.save(update_fields=["journal_synced", "result_verified"])
    except (InvalidWriter, ResultsUnavailable, ValueError, TypeError, RecursionError):
        return Response({"code": "RESULT_BATCH_CONFLICT"}, status=409)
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
            if run.execution_mode == "prepare" and (
                target_run_id != run_id or name != "request.json"
            ):
                raise InvalidWriter
            paired = (getattr(run, "live_config", {}).get("experiment") or {}).get("before_id")
            if paired and str(target_run_id) == paired:
                if (
                    not run.experiment_id
                    or name != "capture/capture.json"
                    or not EvaluationRun.objects.filter(
                        pk=target_run_id,
                        experiment_id=run.experiment_id,
                        dataset_id=run.dataset_id,
                        status="COMPLETED",
                    ).exists()
                ):
                    raise InvalidWriter
            elif target_run_id != run_id and (
                str(target_run_id) != (run.reference_config or {}).get("run_id")
                or name not in _SOURCE_FILES
                or not EvaluationRun.objects.filter(
                    pk=target_run_id, dataset_id=run.dataset_id
                ).exists()
            ):
                raise InvalidWriter
        raw = read_db_artifact(target_run_id, name, max_bytes=_name_limit(name))
        if (
            raw is None
            and target_run_id != run_id
            and str(target_run_id) != paired
            and name in RESULT_FILES
        ):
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
