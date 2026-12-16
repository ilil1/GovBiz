import json
import re
from datetime import timedelta
from hashlib import sha256

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from . import orchestration
from .admission import lock_admission, require_open
from .artifact_files import MAX_FILE_BYTES, RUN_COMPARISON_FORMAT
from .artifact_store import (
    ResultsUnavailable,
    read_artifact,
    read_evidence,
    stored_comparison_bytes,
)
from .baselines import lock_baseline
from .budget import BudgetUnavailable, close_after_cancellation, execution_capacity, reserve
from .catalog import (
    DATASETS,
    LEGACY_DATASET_ID,
    RAG_SCOPE,
    evaluation_scope,
    get_dataset,
    reference_run_id,
    selection,
    validate_execution,
    validate_reference_config,
)
from .execution_contract import (
    CANCEL_UNCONFIRMED,
    DISPATCH_UNCONFIRMED,
    REQUEST_EXECUTION_ID,
    STATUS_UNAVAILABLE,
    TERMINAL,
    ExecutionUnavailable,
    historical_judgement,
)
from .execution_spec import EVALUATION_SCOPE, digest, make_spec, profile, read_release
from .models import (
    EvaluationArtifactWriter,
    EvaluationBaseline,
    EvaluationBudget,
    EvaluationLegacyReportVerification,
    EvaluationRun,
)
from .review_eligibility import current_approval

DATASET_ID = LEGACY_DATASET_ID
DATASET_LABEL = DATASETS[DATASET_ID]["label"]
PENDING_SYNC = {"REQUESTED", "QUEUED", "RUNNING", "CANCELLING", "RESULT_ERROR"}
WEBHOOK_RECOVERY_SECONDS = 120


class RequestConflict(Exception):
    pass


class BuiltinDatasetRetired(Exception):
    pass


class RagEvaluationRetired(ValueError):
    """기존 기록은 보존하되 검색·답변 평가의 새 실행은 접수하지 않는다."""


RAG_RETIRED_MESSAGE = "고정 원문의 근거 검색과 답변 평가는 더 이상 지원하지 않습니다."


def require_supported_evaluation(dataset_id, rag):
    if rag:
        raise RagEvaluationRetired(RAG_RETIRED_MESSAGE)


def require_new_dataset(dataset_id):
    if dataset_id in DATASETS:
        raise BuiltinDatasetRetired


def submit_run(
    user,
    request_id,
    dataset_id,
    candidate_capture_id=DATASET_ID,
    reference_capture_id=DATASET_ID,
    execution_mode="replay",
    live_config=None,
    confirm_paid_run=False,
    baseline_version=None,
    execution_profile=None,
    schedule_occurrence_id=None,
    scheduled_execution_id=None,
    *,
    experiment=None,
    experiment_prompt=None,
):
    if execution_mode not in {"live", "replay"}:
        raise ValueError("평가 실행 방식을 확인하세요.")
    config = live_config or {}
    if not isinstance(config, dict) or ("experiment" in config) != (experiment is not None):
        raise ValueError("자동 비교는 전용 접수에서만 실행할 수 있습니다.")
    if experiment is not None and (
        execution_mode != "live"
        or schedule_occurrence_id is not None
        or not transaction.get_connection().in_atomic_block
        or reference_capture_id != "manual"
    ):
        raise ValueError("자동 비교의 실행 조건이 잘못되었습니다.")
    if (schedule_occurrence_id is None) != (scheduled_execution_id is None):
        raise RequestConflict

    def check_request(run, expected_profile=execution_profile):
        if (
            run.requested_by_id != user.pk
            or run.dataset_id != dataset_id
            or run.candidate_capture_id != candidate_capture_id
            or run.reference_capture_id != reference_capture_id
            or run.execution_mode != execution_mode
            or run.live_config != config
            or run.baseline_version != baseline_version
            or run.execution_spec.get("profile_sha256") != expected_profile
        ):
            raise RequestConflict

    existing = EvaluationRun.objects.filter(pk=request_id).first()
    if existing:
        if experiment is not None or existing.experiment_id:
            raise RequestConflict
        check_request(existing)
        if scheduled_execution_id is not None:
            if existing.execution_id != scheduled_execution_id:
                raise RequestConflict
            return existing, False
        return dispatch_run(existing), False

    if execution_mode == "live" and (
        not isinstance(config, dict)
        or config.get("faithfulness_enabled") is not True
        or config.get("answer_relevancy_enabled") is not True
    ):
        raise ValueError(
            "새 모델 평가에는 답변의 근거 충실도와 질문 관련성 평가가 필요합니다. "
            "화면을 새로고침하세요."
        )

    # 이미 승인된 일정은 트랜잭션에서 occurrence와 승인 조건을 잠가 검증한다.
    if schedule_occurrence_id is None:
        require_new_dataset(dataset_id)

    try:
        rag = evaluation_scope(dataset_id) == RAG_SCOPE
    except KeyError:
        raise ValueError("등록된 평가 자료를 선택하세요.") from None
    require_supported_evaluation(dataset_id, rag)

    # Resolve the immutable external version before acquiring database locks.
    verified_prompt = None
    if schedule_occurrence_id is not None:
        from .prompt_releases import scheduled_prompt

        if execution_mode != "live" or "prompt" in config:
            raise ValueError("정기 평가의 프롬프트는 서비스 운영 설정에서 가져옵니다.")
        verified_prompt = scheduled_prompt()
    elif isinstance(config, dict) and "prompt" in config:
        if execution_mode != "live":
            raise ValueError("저장 응답 재평가에는 프롬프트를 지정할 수 없습니다.")
        from govbiz_evaluation_contracts.catalog import validate_prompt_snapshot

        from .catalog import prompt_snapshot

        validate_prompt_snapshot(config["prompt"])
        verified_prompt = (
            experiment_prompt if experiment is not None else prompt_snapshot(config["prompt"]["id"])
        )
        if verified_prompt != config["prompt"]:
            raise ValueError("선택한 프롬프트 버전이 변경되었거나 존재하지 않습니다.")

    # 파일 검증은 잠금 밖에서 수행하고 기준 버전·승인 기록을 잠금 안에서 재확인한다.
    prepared_baseline = None
    capture_hash = None
    if reference_capture_id.startswith("run:"):
        prepared_baseline = (
            EvaluationBaseline.objects.select_related("review__run")
            .filter(dataset_id=dataset_id, review__run_id=reference_run_id(reference_capture_id))
            .first()
        )
        if prepared_baseline is not None:
            _, capture_hash, _ = read_candidate(prepared_baseline.review.run)
            if capture_hash != prepared_baseline.review.capture_sha256:
                raise ResultsUnavailable

    with transaction.atomic():
        occurrence = None
        if schedule_occurrence_id is not None:
            from .schedules import lock_occurrence

            occurrence = lock_occurrence(
                schedule_occurrence_id,
                user,
                request_id,
                {
                    "dataset_id": dataset_id,
                    "candidate_capture_id": candidate_capture_id,
                    "reference_capture_id": reference_capture_id,
                    "execution_mode": execution_mode,
                    "live_config": config,
                    "confirm_paid_run": confirm_paid_run,
                    "baseline_version": baseline_version,
                    "execution_profile": execution_profile,
                },
            )
            if verified_prompt is not None:
                # 계획 원본을 보존하고 해당 회차에만 운영 프롬프트를 반영한다.
                config = {**config, "prompt": verified_prompt}
        if dataset_id.startswith("managed-"):
            from .dataset_management import lock_for_submission

            lock_for_submission(dataset_id)
        baseline = lock_baseline(dataset_id)
        existing = EvaluationRun.objects.filter(pk=request_id).first()
        if existing:
            check_request(existing)
            if occurrence is not None:
                raise RequestConflict
            run, created = existing, False
        else:
            validate_execution(
                dataset_id,
                candidate_capture_id,
                reference_capture_id,
                execution_mode,
                config,
                verified_prompt=verified_prompt,
            )
            if execution_mode == "live":
                from .schedule_settings import live_enabled

                if not live_enabled() or not confirm_paid_run:
                    raise ValueError(
                        "새 모델 평가는 활성화와 전송 자료·호출 예산 확인이 필요합니다."
                    )
            reference_config = {}
            if reference_capture_id.startswith("run:"):
                if (
                    prepared_baseline is None
                    or baseline.review_id != prepared_baseline.review_id
                    or baseline.version != baseline_version
                    or baseline.version != prepared_baseline.version
                ):
                    raise ValueError("현재 자료의 검토 기준이 변경되었습니다. 다시 선택하세요.")
                source = EvaluationRun.objects.select_for_update().get(
                    pk=prepared_baseline.review.run_id
                )
                if source.status != "COMPLETED":
                    raise ResultsUnavailable
                if not current_approval(prepared_baseline.review, source):
                    raise ValueError("기준의 사례별 검토가 필요합니다. 다시 선택하세요.")
                from .quality import quality_pass

                if not quality_pass(source):
                    raise ValueError("기준의 유효한 품질 판정이 필요합니다. 다시 선택하세요.")
                reference_config = {
                    "run_id": str(prepared_baseline.review.run_id),
                    "capture_sha256": capture_hash,
                    "fixture_sha256": get_dataset(dataset_id)["fixture_sha256"],
                }
            elif baseline_version is not None:
                raise ValueError("저장 캡처에는 검토 기준 버전을 지정할 수 없습니다.")
            validate_reference_config(dataset_id, reference_capture_id, reference_config)
            release = read_release(dataset_id)
            spec = make_spec(
                release,
                dataset_id,
                execution_mode,
                config,
                candidate_capture_id,
                reference_capture_id,
                reference_config,
                baseline_version,
                baseline.review_id if reference_config else None,
            )
            approved_profile = spec["profile_sha256"]
            if occurrence is not None and verified_prompt is not None:
                # 운영 버전만 달라질 수 있다. 계획 승인 당시의 나머지 조건은 그대로 대조한다.
                approved_profile = digest(profile(release, dataset_id, execution_mode, live_config))
            if execution_profile != approved_profile:
                raise ValueError("실행 명세가 변경되었습니다. 새로고침 후 다시 확인하세요.")
            # Acquire only after reference/artifact checks. Pause must not wait
            # for their HTTP reads; committing a new row still holds this lock.
            if occurrence is not None:
                from .schedule_settings import lock_settings
                from .schedules import require_enabled

                # 관리자 비활성화와 새 정기 접수를 같은 잠금으로 직렬화한다.
                # 이미 커밋된 실행의 재전송·종료는 이 정책으로 취소하지 않는다.
                require_enabled(dataset_id, locked_policy=lock_settings())
            require_open(lock_admission())
            if occurrence is not None:
                from .schedules import (
                    ScheduleBlocked,
                    require_budget,
                    require_previous_finished,
                )

                require_previous_finished(dataset_id)
                required = execution_capacity(spec, config)
                if required != occurrence.schedule.max_usage:
                    raise ScheduleBlocked("EXECUTION_PROFILE_CHANGED")
                require_budget(required)
            run, created = EvaluationRun.objects.get_or_create(
                id=request_id,
                defaults={
                    "requested_by": user,
                    "experiment": experiment,
                    "dataset_id": dataset_id,
                    "candidate_capture_id": candidate_capture_id,
                    "reference_capture_id": reference_capture_id,
                    "reference_config": reference_config,
                    "baseline_version": baseline_version,
                    "baseline_review_id": baseline.review_id if reference_config else None,
                    "execution_mode": execution_mode,
                    "live_config": config,
                    "execution_spec": spec,
                    "execution_spec_sha256": digest(spec),
                    "model_api_calls": None if execution_mode == "live" else 0,
                },
            )
            check_request(run, spec["profile_sha256"])
            if occurrence is not None:
                if not created:
                    raise RequestConflict
                # 정기 평가는 이미 시작된 실행에 연결하며 다시 접수하지 않는다.
                run.bind_scheduled_execution(scheduled_execution_id)
            reserve(run, scheduled_on=occurrence.scheduled_on if occurrence else None)
            if occurrence is not None:
                occurrence.run = run
                occurrence.status = "SUBMITTED"
                occurrence.save(update_fields=["run", "status", "updated_at"])
    if occurrence is not None or experiment is not None:
        return run, created
    # 외부 전송은 기준 검증과 접수를 커밋한 다음 수행한다.
    return dispatch_run(run), created


def cancel_run(run, user):
    with transaction.atomic():
        locked = EvaluationRun.objects.select_for_update().get(pk=run.pk)
        if locked.requested_by_id != user.pk:
            raise PermissionError
        if locked.cancel_requested_at is not None:
            return locked
        if locked.status not in {"REQUESTED", "QUEUED", "RUNNING", "CANCELLING"}:
            raise RequestConflict
        # run → budget 순서. worker는 run 행을 잠그지 않으며, 이 커밋 뒤 승인을 거절한다.
        if locked.execution_mode in {"live", "prepare"}:
            EvaluationBudget.objects.select_for_update().filter(pk=1).first()
        locked.cancel_requested_at = timezone.now()
        locked.cancel_requested_by = user
        locked.status = "CANCELLING"
        locked.error_code = ""
        locked.save(
            update_fields=[
                "cancel_requested_at",
                "cancel_requested_by",
                "status",
                "error_code",
            ]
        )
        if locked.experiment_id and not locked.execution_id and locked.sync_attempted_at is None:
            # 아직 Prefect로 보내지 않은 실험은 외부 취소 없이 예약 전액을 반환한다.
            locked.status = "CANCELLED"
            locked.finished_at = timezone.now()
            locked.model_api_calls = 0
            locked.save(update_fields=["status", "finished_at", "model_api_calls"])
            close_after_cancellation(locked)
    return locked


def dispatch_run(run):
    run.refresh_from_db()
    if run.cancel_requested_at is not None or run.status not in {"REQUESTED", "QUEUED", "RUNNING"}:
        return run
    if not run.execution_spec and run.execution_id is None:
        # 기존 접수의 응답 유실 여부를 확인할 수 있으므로 호출 수는 추정하지 않는다.
        EvaluationRun.objects.filter(pk=run.pk, **run.execution_link(None)).update(
            error_code="EXECUTION_SPEC_REQUIRED"
        )
        run.refresh_from_db()
        return run
    if run.execution_mode in {"prepare", "live"} and not hasattr(run, "budget_reservation"):
        raise BudgetUnavailable
    if run.execution_id is None:
        # DB transaction 밖에서 전송한다. 응답 유실 후에도 같은 요청 키로 복구한다.
        try:
            execution_id = orchestration.executions.create_run(run)
        except ExecutionUnavailable:
            EvaluationRun.objects.filter(
                pk=run.pk,
                **run.execution_link(None),
                cancel_requested_at=None,
                status="REQUESTED",
            ).update(error_code=DISPATCH_UNCONFIRMED)
        else:
            # 전송 중 취소됐더라도 실행 ID는 연결하되 취소 의사를 덮어쓰지 않는다.
            EvaluationRun.objects.filter(pk=run.pk, **run.execution_link(None)).update(
                **run.execution_link(execution_id)
            )
            EvaluationRun.objects.filter(
                pk=run.pk,
                status="REQUESTED",
                cancel_requested_at=None,
            ).update(status="QUEUED", error_code="")
        run.refresh_from_db()
    return run


def read_request(run, *, read=None):
    request = json.loads((read or read_artifact)(run.id, "request.json"))
    if (
        request["request_id"] != str(run.id)
        or request["dataset_id"] != run.dataset_id
        or request[REQUEST_EXECUTION_ID] != str(run.execution_id)
        or request.get("execution_mode", "replay") != run.execution_mode
        or request.get("live_config", {}) != run.live_config
        or request.get("reference_config", {}) != run.reference_config
        or request.get("recovery_config", {}) != run.recovery_config
        or request.get("execution_spec", {}) != run.execution_spec
        or request.get("execution_spec_sha256", "") != run.execution_spec_sha256
        or (bool(run.execution_spec) and digest(run.execution_spec) != run.execution_spec_sha256)
    ):
        raise ResultsUnavailable
    for name in ("candidate_capture_id", "reference_capture_id"):
        if request.get(name, LEGACY_DATASET_ID) != getattr(run, name):
            raise ResultsUnavailable
    return request


def read_live_capture(run, *, verified_request=None, read=None):
    if verified_request is None:
        read_request(run, read=read)
    raw = (read or read_artifact)(run.id, "capture/capture.json")
    capture = json.loads(raw)
    if run.execution_spec.get("evaluation_scope") == RAG_SCOPE:
        raise ResultsUnavailable
    config = run.live_config
    calls = capture["modelApiCalls"]
    answer_limit = (
        len((run.execution_spec.get("dataset") or get_dataset(run.dataset_id))["case_ids"])
        if config.get("faithfulness_enabled") is True
        else config["max_model_calls"]
    )
    if (
        capture["model"] != config["model"]
        or capture.get("scope", EVALUATION_SCOPE) != EVALUATION_SCOPE
        or (
            (
                run.execution_spec.get("schema_version") == 2
                or "evaluation_scope" in run.execution_spec
            )
            and (
                run.execution_spec.get("evaluation_scope") != EVALUATION_SCOPE
                or capture.get("scope") != EVALUATION_SCOPE
            )
        )
        or capture["fixtureSha256"] != config["fixture_sha256"]
        or capture["caseIds"]
        != (run.execution_spec.get("dataset") or get_dataset(run.dataset_id))["case_ids"]
        or capture["maxModelCalls"] != answer_limit
        or capture["maxOutputTokens"] != config["max_output_tokens"]
        or type(calls) is not int
        or not 0 <= calls <= answer_limit
    ):
        raise ResultsUnavailable
    if run.execution_spec:
        generation = (
            run.source_run.execution_spec["generation"]
            if run.execution_mode == "judge" and run.source_run_id
            else run.execution_spec["generation"]
        )
        if (
            capture["promptSha256"] != generation["prompt_sha256"]
            or capture["runnerSha256"]
            != generation["files"]["evaluation/support-program-evidence/evaluate.py"]
            or capture["modelTimeoutSeconds"] != generation["settings"]["model_timeout_seconds"]
            or capture["runTimeoutSeconds"] != generation["settings"]["run_timeout_seconds"]
        ):
            raise ResultsUnavailable
    return capture, sha256(raw).hexdigest()


def read_comparison_report(run, manifest, manifest_raw):
    if manifest.get("report_format") == RUN_COMPARISON_FORMAT:
        if not run.comparison:
            # The worker may have published after the synchronizer loaded this run.
            run.refresh_from_db(fields=["comparison"])
        comparison = run.comparison
        raw = stored_comparison_bytes(comparison, manifest)
        if len(raw) > MAX_FILE_BYTES or comparison.get("schema_version") != 2:
            raise ResultsUnavailable
        return comparison, None

    raw = read_artifact(run.id, "evaluation/comparison.json")
    comparison = json.loads(raw)
    if not isinstance(comparison, dict):
        raise ResultsUnavailable
    json_report = manifest.get("report_format") == "comparison-json-v1"
    if comparison.get("schema_version") == 2 or json_report:
        if sha256(raw).hexdigest() != manifest["artifact_sha256"]["comparison.json"]:
            raise ResultsUnavailable
    if json_report and manifest.get("report") == "comparison.json":
        return comparison, None
    if "report_format" in manifest:
        raise ResultsUnavailable

    # A migration certificate can attest the original HTML after the file is removed.
    report_hash = manifest["artifact_sha256"]["report.html"]
    if EvaluationLegacyReportVerification.objects.filter(
        run_id=run.id, manifest_sha256=sha256(manifest_raw).hexdigest(), report_sha256=report_hash
    ).exists():
        return comparison, None
    report = read_artifact(run.id, "evaluation/report.html")
    if sha256(report).hexdigest() != report_hash:
        raise ResultsUnavailable
    return comparison, report


def _verify_archived_result(run, manifest, comparison, capture):
    """이전 방식으로 완료된 결과를 검토하거나 기준으로 지정할 때 원본을 대조한다."""
    config = run.recovery_config

    def file_hash(name):
        return sha256(read_artifact(run.id, name)).hexdigest()

    if (
        str(run.source_run_id) != config["source_run_id"]
        or manifest["fixture_sha256"] != config["fixture_sha256"]
        or manifest["reference_capture_sha256"] != config["reference_capture_sha256"]
        or file_hash("reference-capture.json") != config["reference_capture_sha256"]
    ):
        raise ResultsUnavailable
    judgement = run.execution_mode == "judge"
    provenance = historical_judgement(config) if judgement else config.get("judge_resume")
    if provenance is not None and (
        manifest.get("judge_resume") != provenance or comparison.get("judge_resume") != provenance
    ):
        raise ResultsUnavailable
    if judgement:
        source = run.source_run
        if (
            source is None
            or config.get("kind") != "saved-answer-judgement"
            or str(source.id) != config["source_run_id"]
            or source.execution_spec_sha256 != config["source_spec_sha256"]
            or digest(source.execution_spec) != config["source_spec_sha256"]
        ):
            raise ResultsUnavailable
        original_raw = read_artifact(source.id, "capture/capture.json")
        if not original_raw or sha256(original_raw).hexdigest() != config["capture_sha256"]:
            raise ResultsUnavailable
        original = json.loads(original_raw)
        if (
            not isinstance(original, dict)
            or not isinstance(capture, dict)
            or any(capture.get(key) != value for key, value in original.items() if key != "cases")
            or not isinstance(original.get("cases"), list)
            or not isinstance(capture.get("cases"), list)
            or len(original["cases"]) != len(capture["cases"])
            or any(
                not isinstance(before, dict)
                or not isinstance(after, dict)
                or any(after.get(key) != value for key, value in before.items())
                for before, after in zip(original["cases"], capture["cases"], strict=True)
            )
        ):
            raise ResultsUnavailable
        return
    if config.get("reassessment_kind") == "stored-response-reassessment":
        fields = (
            "source_run_id",
            "source_evaluator_version",
            "source_approved_evaluator_version",
            "evaluator_version",
            "capture_sha256",
            "source_manifest_sha256",
        )
        if (
            manifest.get("reassessment") != {key: config[key] for key in fields}
            or manifest.get("evaluator_version") != config["evaluator_version"]
        ):
            raise ResultsUnavailable
    if (
        manifest["capture_sha256"] != config["capture_sha256"]
        or comparison.get("schema_version") != 2
        or comparison["candidate_execution"]["capture_sha256"] != config["capture_sha256"]
        or comparison["reference_execution"]["capture_sha256"] != config["reference_capture_sha256"]
        or file_hash("capture/capture.json") != config["capture_sha256"]
        or file_hash("recovery-fixture.json") != config["fixture_sha256"]
    ):
        raise ResultsUnavailable


def read_result(run, *, read=None):
    """일괄 저장할 원본과 이전에 저장한 결과에 동일한 평가 조건을 적용한다."""
    read = read or read_artifact
    try:
        request = read_request(run, read=read)
        dataset, _, _ = selection(
            run.dataset_id, run.candidate_capture_id, run.reference_capture_id
        )
        dataset = run.execution_spec.get("dataset", dataset)
        manifest_raw = read(run.id, "evaluation/manifest.json")
        manifest = json.loads(manifest_raw)
        if not isinstance(manifest, dict) or dataset.get("evaluation_scope") == RAG_SCOPE:
            raise ResultsUnavailable
        comparison, report = read_comparison_report(run, manifest, manifest_raw)
        if (
            run.execution_spec.get("schema_version") == 2
            or "evaluation_scope" in run.execution_spec
        ) and (
            run.execution_spec.get("evaluation_scope") != EVALUATION_SCOPE
            or comparison.get("schema_version") != 2
            or manifest.get("scope") != EVALUATION_SCOPE
            or comparison.get("retrieval_evaluated") is not False
        ):
            raise ResultsUnavailable
        if comparison.get("schema_version") == 2 and (
            comparison.get("scope") != EVALUATION_SCOPE
            or comparison.get("retrieval_evaluated", False) is not False
            or manifest.get("scope", EVALUATION_SCOPE) != EVALUATION_SCOPE
        ):
            raise ResultsUnavailable
        if run.execution_spec and (
            manifest.get("execution_spec_sha256") != run.execution_spec_sha256
            or manifest.get("evaluator_version") != run.execution_spec["evaluation"]["version"]
            or manifest.get("fixture_sha256") != run.execution_spec["dataset"]["fixture_sha256"]
            or (
                run.execution_mode not in {"live", "judge"}
                and manifest.get("capture_sha256") != run.execution_spec["candidate_sha256"]
            )
            or manifest.get("reference_capture_sha256") != run.execution_spec["reference_sha256"]
        ):
            raise ResultsUnavailable
        if (
            manifest["status"] != "completed"
            or not re.fullmatch(r"[a-f0-9]{32}", manifest["evaluation_run_id"])
            or manifest["evaluation_run_id"] != comparison["evaluation_run_id"]
            or manifest["model_api_calls"] != 0
            or comparison["current"]["completed"] is not True
        ):
            raise ResultsUnavailable
        capture = None
        if run.execution_mode in {"live", "judge"}:
            capture, capture_hash = read_live_capture(run, verified_request=request, read=read)
            if (
                capture["completed"] is not True
                or capture["modelApiCalls"]
                != (
                    len(run.execution_spec["dataset"]["case_ids"])
                    if run.live_config.get("faithfulness_enabled") is True
                    else run.live_config["max_model_calls"]
                )
                or (
                    run.live_config.get("faithfulness_enabled") is True
                    and (
                        capture.get("faithfulnessCompleted") is not True
                        or not isinstance(capture.get("faithfulnessJudge"), dict)
                        or not re.fullmatch(
                            r"[a-f0-9]{64}", str(capture.get("faithfulnessJudgeSha256", ""))
                        )
                    )
                )
                or (
                    run.live_config.get("answer_relevancy_enabled") is True
                    and (
                        capture.get("answerRelevancyCompleted") is not True
                        or not isinstance(capture.get("answerRelevancyJudge"), dict)
                        or not re.fullmatch(
                            r"[a-f0-9]{64}", str(capture.get("answerRelevancyJudgeSha256", ""))
                        )
                    )
                )
                or capture_hash != manifest["capture_sha256"]
                or comparison.get("schema_version") != 2
                or comparison["candidate_execution"]["capture_sha256"] != capture_hash
                or comparison["candidate_execution"]["model"] != run.live_config["model"]
                or manifest["fixture_sha256"] != run.live_config["fixture_sha256"]
            ):
                raise ResultsUnavailable
        if run.execution_mode == "live" and run.live_config.get("experiment"):
            from .experiments import validate_pair

            validate_pair(run, comparison, capture)
        if run.execution_mode in {"judge", "recovery"}:
            _verify_archived_result(run, manifest, comparison, capture)
        verified_comparison = {}
        if comparison.get("schema_version") == 2:
            if (
                comparison["reference_run_id"] != manifest["reference_run_id"]
                or comparison["fixture_sha256"] != manifest["fixture_sha256"]
                or comparison["case_ids"] != dataset["case_ids"]
                or comparison["reference"]["completed"] is not True
                or comparison["candidate_execution"]["run_id"] != comparison["evaluation_run_id"]
                or comparison["reference_execution"]["run_id"] != comparison["reference_run_id"]
            ):
                raise ResultsUnavailable
            verified_comparison = comparison
            if run.reference_config:
                validate_reference_config(
                    run.dataset_id, run.reference_capture_id, run.reference_config
                )
                if (
                    manifest["reference_capture_sha256"] != run.reference_config["capture_sha256"]
                    or comparison["reference_execution"]["capture_sha256"]
                    != run.reference_config["capture_sha256"]
                    or manifest["fixture_sha256"] != run.reference_config["fixture_sha256"]
                ):
                    raise ResultsUnavailable
        elif (
            "schema_version" in comparison
            or "candidate_capture_id" in request
            or "reference_capture_id" in request
            or "comparison.json" in manifest["artifact_sha256"]
            or (run.dataset_id, run.candidate_capture_id, run.reference_capture_id)
            != (LEGACY_DATASET_ID,) * 3
        ):
            raise ResultsUnavailable
        return manifest["evaluation_run_id"], comparison["current"], report, verified_comparison
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ResultsUnavailable from exc


def read_candidate(run):
    """검토와 기준 지정에 쓰는 실제 응답을 완료 보고서의 해시와 대조한다."""
    try:
        if run.status != "COMPLETED":
            raise ResultsUnavailable
        _, _, _, comparison = read_result(run)
        if not comparison:
            raise ResultsUnavailable
        dataset, candidate, _ = selection(
            run.dataset_id, run.candidate_capture_id, run.reference_capture_id
        )
        raw = (
            read_artifact(run.id, "capture/capture.json")
            if run.execution_mode in {"live", "recovery", "judge"}
            else read_evidence(candidate["path"])
        )
        capture = json.loads(raw)
        capture_hash = sha256(raw).hexdigest()
        if (
            capture_hash != comparison["candidate_execution"]["capture_sha256"]
            or capture.get("schemaVersion")
            not in {
                "support-program-evidence-capture-v1",
                "support-program-evidence-capture-v2",
                "support-program-evidence-capture-v3",
            }
            or capture.get("scope", EVALUATION_SCOPE) != EVALUATION_SCOPE
            or capture["completed"] is not True
            or capture["fixtureSha256"] != dataset["fixture_sha256"]
            or comparison["fixture_sha256"] != dataset["fixture_sha256"]
        ):
            raise ResultsUnavailable
        return capture, capture_hash, comparison
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ResultsUnavailable from exc


def _completed_result(run):
    """새 실행은 저장 때 검증했으므로 실행 상태와 함께 공개할 ID와 요약만 가져온다."""
    writer = EvaluationArtifactWriter.objects.filter(run_id=run.pk).first()
    if writer is None or writer.result_verified is None:
        # 일괄 검증 도입 전 기록에만 기존 파일 검증을 적용한다.
        evaluation_id, summary, _, comparison = read_result(run)
        return evaluation_id, summary, comparison
    if (
        not writer.result_verified
        or not writer.journal_synced
        or writer.flow_id != run.execution_id
        or writer.spec_hash != run.execution_spec_sha256
    ):
        raise ResultsUnavailable
    if not run.comparison:
        # 상태 조회를 시작한 뒤 실행기가 결과를 커밋했을 수 있다.
        run.refresh_from_db(fields=["comparison"])
    try:
        return run.comparison["evaluation_run_id"], run.comparison["current"], run.comparison
    except (KeyError, TypeError) as exc:
        raise ResultsUnavailable from exc


def sync_run(run):
    if run.execution_mode == "prepare" and run.status in TERMINAL:
        return run
    if run.experiment_id and not run.execution_id and run.sync_attempted_at is None:
        return run
    if run.status == "COMPLETED" and not run.error_code:
        try:
            _completed_result(run)
        except ResultsUnavailable:
            EvaluationRun.objects.filter(pk=run.pk, status="COMPLETED").update(
                status="RESULT_ERROR", error_code="RESULTS_UNAVAILABLE"
            )
            run.refresh_from_db()
        return run
    if run.status in TERMINAL and not run.error_code:
        return run
    observed = {
        "pk": run.pk,
        "status": run.status,
        "synced_at": run.synced_at,
        "sync_attempted_at": run.sync_attempted_at,
        "cancel_requested_at": run.cancel_requested_at,
        **run.execution_link(run.execution_id),
    }
    values = {"sync_attempted_at": timezone.now()}
    cancellation_ended = False
    try:
        execution_id = run.execution_id or orchestration.executions.find_run(run)
        if execution_id is None:
            values["error_code"] = (
                CANCEL_UNCONFIRMED
                if run.cancel_requested_at
                else DISPATCH_UNCONFIRMED
                if run.execution_spec
                else "EXECUTION_SPEC_REQUIRED"
            )
        else:
            run.execution_id = execution_id
            values.update(run.execution_link(execution_id))
            remote = orchestration.observe_execution(
                execution_id, cancel_requested=run.cancel_requested_at is not None
            )
            cancellation_ended = bool(run.cancel_requested_at and remote.status in TERMINAL)
            status = remote.status
            values.update(
                synced_at=timezone.now(),
                started_at=remote.started_at,
                finished_at=remote.finished_at,
                error_code="",
            )
            if run.cancel_requested_at and not cancellation_ended:
                if status != "CANCELLING":
                    values["error_code"] = CANCEL_UNCONFIRMED
                status = "CANCELLING"
            values["status"] = status
            if run.execution_mode == "prepare":
                values["model_api_calls"] = run.budget_reservation.calls.count()
                if status in TERMINAL and status != "COMPLETED":
                    values["error_code"] = f"EVALUATION_{status}"
            elif status == "COMPLETED":
                try:
                    evaluation_id, summary, comparison = _completed_result(run)
                    values.update(evaluation_run_id=evaluation_id, summary=summary)
                    # Only older workers need a first copy from a verified artifact.
                    if comparison and not run.comparison:
                        observed["comparison"] = {}
                        values["comparison"] = comparison
                except ResultsUnavailable:
                    # 실패 진단만 저장한 실행은 평가 완료로 표시하지 않는다.
                    values.update(status="RESULT_ERROR", error_code="RESULTS_UNAVAILABLE")
            elif status in TERMINAL:
                values["error_code"] = f"EVALUATION_{status}"
    except (ExecutionUnavailable, ValueError, TypeError, KeyError):
        values = {
            "sync_attempted_at": values["sync_attempted_at"],
            "error_code": CANCEL_UNCONFIRMED if run.cancel_requested_at else STATUS_UNAVAILABLE,
            **run.execution_link(run.execution_id),
        }
    if run.execution_mode == "live" and values.get("status") != "RESULT_ERROR":
        try:
            if values.get("status") != "COMPLETED":
                capture, _ = read_live_capture(run)
            if run.live_config.get("faithfulness_enabled") is True:
                if hasattr(run, "budget_reservation"):
                    values["model_api_calls"] = run.budget_reservation.calls.count()
            elif values.get("status") == "COMPLETED":
                # 판정 없는 완료 실행은 저장 시 캡처의 호출 수와 이 값의 일치를 확인했다.
                values["model_api_calls"] = run.live_config["max_model_calls"]
            else:
                values["model_api_calls"] = capture["modelApiCalls"]
        except (ResultsUnavailable, OSError, ValueError, KeyError, TypeError):
            # 파일이 없거나 확인할 수 없는 호출 수를 0으로 표시하지 않는다.
            pass
    if values.get("status") in TERMINAL and values.get("status") != "COMPLETED":
        try:
            read_request(run)
            preflight = json.loads(read_artifact(run.id, "preflight.json"))
            if (
                preflight["phase"] == "before_model_call"
                and type(preflight["model_api_calls"]) is int
                and preflight["model_api_calls"] == 0
                and preflight["execution_spec_sha256"] == run.execution_spec_sha256
                and preflight["error_code"]
                in {"EXECUTION_SPEC_MISMATCH", "EXECUTION_SPEC_REQUIRED"}
            ):
                values.update(error_code=preflight["error_code"], model_api_calls=0)
        except (ResultsUnavailable, OSError, ValueError, KeyError, TypeError):
            pass
    # 동시에 조회한 오래된 RUNNING 응답이 이미 완료된 상태를 되돌리지 않도록 한다.
    with transaction.atomic():
        updated = EvaluationRun.objects.filter(**observed).update(**values)
        if updated and run.execution_mode == "prepare" and values.get("status") in TERMINAL:
            from .experiments import finish_preparation

            run.refresh_from_db()
            finish_preparation(run)
        elif updated and cancellation_ended:
            close_after_cancellation(run)
    run.refresh_from_db()
    return run


def sync_pending_runs(*, batch_size=25, interval_seconds=10, recovery_only=False):
    """미리 승인·예약된 비교 실행을 전달하고 미완료 실행 상태를 확인한다."""
    from .experiments import dispatch_experiments

    dispatch_experiments(batch_size)
    cutoff = timezone.now() - timedelta(
        seconds=WEBHOOK_RECOVERY_SECONDS if recovery_only else interval_seconds
    )
    pending = EvaluationRun.objects.filter(
        Q(status__in=PENDING_SYNC) | Q(error_code=STATUS_UNAVAILABLE),
        Q(sync_attempted_at__isnull=True) | Q(sync_attempted_at__lte=cutoff),
    )
    pending = pending.exclude(
        experiment__isnull=False, prefect_flow_run_id__isnull=True, status="REQUESTED"
    )
    if recovery_only:
        # 방금 접수한 실행은 첫 알림이 도착할 때까지 기다린다.
        pending = pending.filter(created_at__lte=cutoff)
    runs = list(
        pending.order_by(F("sync_attempted_at").asc(nulls_first=True), "created_at", "id")[
            :batch_size
        ]
    )
    for run in runs:
        sync_run(run)
    return len(runs)
