"""보존 답변의 유료 판정 재개. 확인되지 않은 원본이나 기존 판정 호출은 재실행하지 않는다."""

import hashlib
import json
import re

from django.db import transaction

from .admission import lock_admission, require_open
from .artifact_store import ResultsUnavailable, read_db_artifact
from .budget import BudgetUnavailable, operation_plan, reserve
from .execution_spec import digest, make_spec, read_release
from .models import (
    EvaluationArtifactWriter,
    EvaluationBudgetReservation,
    EvaluationJudgeResume,
    EvaluationRun,
)
from .schedule_settings import live_enabled
from .services import RequestConflict, dispatch_run, read_request, sync_run
from .usage_correction import CorrectionUnavailable, read_receipt


class JudgeResumeUnavailable(ValueError):
    """원본 답변·사용량·종료 상태가 안전한 유료 재개 조건을 충족하지 않는다."""


def _source_inputs(source):
    try:
        if (
            source.status not in {"FAILED", "CRASHED"}
            or source.error_code == "PREFECT_STATUS_UNAVAILABLE"
            or source.cancel_requested_at is not None
            or source.execution_mode != "live"
            or source.source_run_id is not None
            or source.prefect_flow_run_id is None
            or not EvaluationArtifactWriter.objects.filter(
                run_id=source.pk, journal_synced=True
            ).exists()
        ):
            raise JudgeResumeUnavailable
        if (
            not source.execution_spec
            or digest(source.execution_spec) != source.execution_spec_sha256
            or source.execution_spec.get("dataset_id") != source.dataset_id
            or source.execution_spec.get("execution_mode") != "live"
            or source.execution_spec.get("live_config") != source.live_config
            or source.execution_spec.get("evaluation_scope") != "fixed-answer-context-only"
            or source.live_config.get("faithfulness_enabled") is not True
            or source.live_config.get("answer_relevancy_enabled") is not True
        ):
            raise JudgeResumeUnavailable
        marker = read_request(source)
        request_raw = read_db_artifact(source.pk, "request.json")
        capture_raw = read_db_artifact(source.pk, "capture/capture.json")
        if request_raw is None or capture_raw is None:
            raise JudgeResumeUnavailable
        capture = json.loads(capture_raw)
        spec = source.execution_spec
        dataset = spec["dataset"]
        ids = dataset["case_ids"]
        generation = spec["generation"]
        reservation = EvaluationBudgetReservation.objects.filter(run=source).first()
        if (
            reservation is None
            or not isinstance(ids, list)
            or not 1 <= len(ids) <= 12
            or len(ids) != len(set(ids))
            or reservation.closed_at is None
            or reservation.worker_id is None
            or capture.get("completed") is not True
            or capture.get("caseIds") != ids
            or type(capture.get("modelApiCalls")) is not int
            or capture.get("modelApiCalls") != len(ids)
            or type(capture.get("maxModelCalls")) is not int
            or capture.get("maxModelCalls") != len(ids)
            or capture.get("fixtureSha256") != dataset["fixture_sha256"]
            or source.live_config.get("fixture_sha256") != dataset["fixture_sha256"]
            or capture.get("model") != source.live_config["model"]
            or capture.get("promptSha256") != generation["prompt_sha256"]
            or capture.get("runnerSha256")
            != generation["files"]["evaluation/support-program-evidence/evaluate.py"]
            or capture.get("maxOutputTokens") != source.live_config["max_output_tokens"]
            or capture.get("maxInputTokens") != source.live_config["max_input_tokens"]
            or any(
                key in capture
                for key in (
                    "faithfulnessJudge",
                    "faithfulnessJudgeSha256",
                    "faithfulnessCompleted",
                    "answerRelevancyJudge",
                    "answerRelevancyJudgeSha256",
                    "answerRelevancyCompleted",
                )
            )
            or marker.get("request_id") != str(source.pk)
        ):
            raise JudgeResumeUnavailable
        plan = operation_plan(source)
        calls = list(reservation.calls.select_related("correction").order_by("sequence"))
        if (
            plan is None
            or len(calls) != len(ids)
            or [call.sequence for call in calls] != list(range(len(ids)))
        ):
            raise JudgeResumeUnavailable
        cases, responses = capture["cases"], capture["apiResponses"]
        if (
            not isinstance(cases, list)
            or not isinstance(responses, list)
            or len(cases) != len(ids)
            or len(responses) != len(ids)
        ):
            raise JudgeResumeUnavailable
        receipt_hashes = []
        for index, (case_id, call, case, response) in enumerate(
            zip(ids, calls, cases, responses, strict=True)
        ):
            receipt_raw, receipt_hash, receipt, observed_at = read_receipt(source.pk, index)
            output_texts = response.get("outputTexts")
            if (
                plan[index]["kind"] != "answer"
                or call.operation_id != f"answer:{case_id}"
                or receipt.get("version") != 3
                or receipt.get("operation_id") != call.operation_id
                or receipt.get("worker_id") != str(reservation.worker_id)
                or receipt.get("flow_id") != str(source.prefect_flow_run_id)
                or receipt.get("spec_hash") != source.execution_spec_sha256
                or receipt.get("model") != source.live_config["model"]
                or receipt.get("max_output_tokens") != source.live_config["max_output_tokens"]
                or call.max_input_tokens != source.live_config["max_input_tokens"]
                or call.max_output_tokens != source.live_config["max_output_tokens"]
                or not call.authorized_at <= observed_at <= reservation.closed_at
                or receipt.get("response_status") != "completed"
                or case.get("caseId") != case_id
                or case.get("outcome") != "success"
                or case.get("apiResponseIndexes") != [index]
                or type(case["apiResponseIndexes"][0]) is not int
                or case.get("requestSha256") != receipt.get("request_sha256")
                or response.get("responseId") != receipt.get("response_id")
                or response.get("responseStatus") != "completed"
                or response.get("httpStatus") != 200
                or response.get("hasRefusal") is not False
                or response.get("outputTextTruncated") is not False
                or not isinstance(output_texts, list)
                or len(output_texts) != 1
                or not isinstance(output_texts[0], str)
                or hashlib.sha256(output_texts[0].encode("utf-8")).hexdigest()
                != receipt.get("output_sha256")
                or response.get("usage") != receipt.get("usage")
                or any(
                    key in case
                    for key in (
                        "semanticFaithfulness",
                        "semanticFaithfulnessReasons",
                        "semanticAnswerRelevancy",
                        "semanticAnswerRelevancyReasons",
                    )
                )
                or not isinstance(case.get("response"), dict)
            ):
                raise JudgeResumeUnavailable
            usage = receipt["usage"]
            if call.settled_at is not None:
                if (call.input_tokens, call.output_tokens) != (
                    usage["input_tokens"],
                    usage["output_tokens"],
                ):
                    raise JudgeResumeUnavailable
            else:
                correction = getattr(call, "correction", None)
                if (
                    correction is None
                    or correction.response_id != receipt["response_id"]
                    or correction.evidence_sha256 != receipt_hash
                    or (correction.input_tokens, correction.output_tokens)
                    != (usage["input_tokens"], usage["output_tokens"])
                ):
                    raise JudgeResumeUnavailable
            receipt_hashes.append(hashlib.sha256(receipt_raw.encode("utf-8")).hexdigest())
        source_config = source.live_config
        config = {**source_config, "max_model_calls": 5 * len(ids)}
        inputs = {
            "kind": "saved-answer-judgement",
            "source_run_id": str(source.pk),
            "source_spec_sha256": source.execution_spec_sha256,
            "source_request_sha256": hashlib.sha256(request_raw).hexdigest(),
            "capture_sha256": hashlib.sha256(capture_raw).hexdigest(),
            "fixture_sha256": dataset["fixture_sha256"],
            "reference_capture_sha256": spec["reference_sha256"],
            "receipt_sha256": receipt_hashes,
        }
        if not all(
            isinstance(inputs[key], str) and re.fullmatch(r"[a-f0-9]{64}", inputs[key])
            for key in (
                "source_spec_sha256",
                "source_request_sha256",
                "capture_sha256",
                "fixture_sha256",
                "reference_capture_sha256",
            )
        ):
            raise JudgeResumeUnavailable
        preview = {
            "model": config["model"],
            "max_calls": config["max_model_calls"],
            "max_input_tokens": config["max_model_calls"] * config["max_input_tokens"],
            "max_output_tokens": config["max_model_calls"] * config["max_output_tokens"],
        }
        inputs["approval_sha256"] = digest({"inputs": inputs, "preview": preview})
        return inputs, config, preview
    except (
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        UnicodeError,
        ResultsUnavailable,
        CorrectionUnavailable,
        BudgetUnavailable,
    ) as error:
        raise JudgeResumeUnavailable from error


def judge_resume_preview(source):
    result = {
        "can_resume": False,
        "blocked_reason": "저장된 답변과 판정 재개 조건을 확인할 수 없습니다.",
        "model": None,
        "max_calls": None,
        "max_input_tokens": None,
        "max_output_tokens": None,
        "approval_sha256": None,
    }
    if EvaluationJudgeResume.objects.filter(source=source).exists():
        result["blocked_reason"] = "이미 접수된 판정 재개 이력이 있습니다."
        return result
    if not live_enabled():
        result["blocked_reason"] = "유료 모델 평가가 비활성화되어 있습니다."
        return result
    if source.execution_mode == "live" and source.status in {"FAILED", "CRASHED"}:
        reservation = EvaluationBudgetReservation.objects.filter(run=source).first()
        if reservation is not None and reservation.closed_at is None:
            result["blocked_reason"] = (
                "원본 평가의 종료를 확인하고 예산 예약을 정리한 뒤 다시 확인해 주세요."
            )
            return result
        if (
            reservation is not None
            and reservation.calls.filter(settled_at__isnull=True, correction__isnull=True).exists()
        ):
            result["blocked_reason"] = "원본 호출의 사용량 보정을 마친 뒤 다시 확인해 주세요."
            return result
    try:
        inputs, _, preview = _source_inputs(source)
    except JudgeResumeUnavailable:
        return result
    return {
        **preview,
        "can_resume": True,
        "blocked_reason": "",
        "approval_sha256": inputs["approval_sha256"],
    }


def submit_judge_resume(user, source, request_id, approval_sha256, confirm_paid_run):
    if (
        confirm_paid_run is not True
        or not isinstance(approval_sha256, str)
        or not re.fullmatch(r"[a-f0-9]{64}", approval_sha256)
    ):
        raise JudgeResumeUnavailable
    existing = EvaluationRun.objects.filter(pk=request_id).first()
    if existing:
        if (
            existing.source_run_id != source.pk
            or existing.requested_by_id != user.pk
            or existing.execution_mode != "judge"
            or existing.recovery_config.get("approval_sha256") != approval_sha256
        ):
            raise RequestConflict
        return dispatch_run(existing), False
    sync_run(source)
    inputs, config, _ = _source_inputs(source)
    if inputs["approval_sha256"] != approval_sha256:
        raise RequestConflict
    spec = make_spec(
        read_release(source.dataset_id),
        source.dataset_id,
        "judge",
        config,
        source.candidate_capture_id,
        source.reference_capture_id,
        source.reference_config,
        source.baseline_version,
        source.baseline_review_id,
        recovery_config=inputs,
    )
    with transaction.atomic():
        locked = EvaluationRun.objects.select_for_update().get(pk=source.pk)
        existing = EvaluationRun.objects.filter(pk=request_id).first()
        if existing:
            if (
                existing.source_run_id != locked.pk
                or existing.requested_by_id != user.pk
                or existing.execution_mode != "judge"
                or existing.recovery_config.get("approval_sha256") != approval_sha256
            ):
                raise RequestConflict
            run, created = existing, False
        else:
            require_open(lock_admission())
            if (
                locked.status not in {"FAILED", "CRASHED"}
                or locked.cancel_requested_at is not None
                or locked.error_code == "PREFECT_STATUS_UNAVAILABLE"
                or locked.execution_spec_sha256 != inputs["source_spec_sha256"]
                or locked.execution_spec != source.execution_spec
                or locked.live_config != source.live_config
                or locked.dataset_id != source.dataset_id
                or locked.candidate_capture_id != source.candidate_capture_id
                or locked.reference_capture_id != source.reference_capture_id
                or locked.reference_config != source.reference_config
                or locked.baseline_version != source.baseline_version
                or locked.baseline_review_id != source.baseline_review_id
                or locked.prefect_flow_run_id != source.prefect_flow_run_id
                or EvaluationJudgeResume.objects.filter(source=locked).exists()
                or not EvaluationArtifactWriter.objects.select_for_update()
                .filter(run_id=locked.pk, journal_synced=True)
                .exists()
                or not live_enabled()
            ):
                raise RequestConflict
            run = EvaluationRun.objects.create(
                id=request_id,
                requested_by=user,
                source_run=locked,
                dataset_id=locked.dataset_id,
                candidate_capture_id=locked.candidate_capture_id,
                reference_capture_id=locked.reference_capture_id,
                reference_config=locked.reference_config,
                baseline_version=locked.baseline_version,
                baseline_review_id=locked.baseline_review_id,
                execution_mode="judge",
                live_config=config,
                recovery_config=inputs,
                execution_spec=spec,
                execution_spec_sha256=digest(spec),
                model_api_calls=None,
            )
            reserve(run)
            EvaluationJudgeResume.objects.create(source=locked, run=run)
            created = True
    return dispatch_run(run), created
