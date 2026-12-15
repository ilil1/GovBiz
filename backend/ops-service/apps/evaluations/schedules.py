"""서울 날짜당 한 번, 관리자가 승인한 종료일 안에서만 평가를 접수한다."""

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid5

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import orchestration
from .admission import AdmissionUnavailable, lock_admission, require_open
from .artifact_store import ResultsUnavailable
from .baselines import lock_baseline
from .budget import BudgetUnavailable, operation_plan
from .budget_reporting import budget_summary
from .catalog import LIVE_CAPTURE_ID, RAG_SCOPE, evaluation_scope, validate_execution
from .dataset_management import lock_for_submission
from .execution_contract import SEOUL, DailySchedule, ExecutionUnavailable, run_parameters
from .execution_spec import digest, profile, read_release
from .langfuse_prompts import PromptUnavailable
from .models import (
    EvaluationBudget,
    EvaluationRun,
    EvaluationSchedule,
    EvaluationScheduleOccurrence,
)
from .reviews import baseline_choices
from .schedule_settings import (
    effective_enabled,
    effective_live_enabled,
    enabled,
    live_enabled,
    lock_settings,
)
from .services import (
    PENDING_SYNC,
    RagEvaluationRetired,
    RequestConflict,
    require_new_dataset,
    submit_run,
)


def approved_schedules(today):
    if not enabled():
        return ()
    plans = (
        EvaluationSchedule.objects.filter(paused_at__isnull=True, ends_on__gte=today)
        .order_by("id")
        .values_list("id", "starts_on", "ends_on", "daily_at")
    )
    return tuple(DailySchedule(*plan) for plan in plans)


def apply_schedules():
    """DB에 저장한 현재 승인 상태만 전달한다. 외부 호출 동안 DB 잠금을 잡지 않는다."""
    if not EvaluationSchedule.objects.exists():
        return
    for _ in range(2):
        today = timezone.now().astimezone(SEOUL).date()
        plans = approved_schedules(today)
        orchestration.schedules.apply_schedules(plans, today)
        # 통신 중 중지·활성화가 경합하면 최신 승인 상태로 한 번 더 반영한다.
        if plans == approved_schedules(today):
            return
    raise ExecutionUnavailable


class ScheduleBlocked(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def require_enabled(dataset_id, *, locked_policy=None):
    if evaluation_scope(dataset_id) == RAG_SCOPE:
        raise ScheduleBlocked("RAG_EVALUATION_RETIRED")
    if not (effective_enabled(locked_policy) if locked_policy is not None else enabled()) or not (
        effective_live_enabled(locked_policy) if locked_policy is not None else live_enabled()
    ):
        raise ScheduleBlocked("SCHEDULE_DISABLED")


def required_capacity(request):
    if (
        not isinstance(request.get("live_config"), dict)
        or request["live_config"].get("faithfulness_enabled") is not True
        or request["live_config"].get("answer_relevancy_enabled") is not True
    ):
        raise ScheduleBlocked("EXECUTION_PROFILE_CHANGED")
    if "prompt" in request["live_config"]:
        raise ScheduleBlocked("CUSTOM_PROMPT_SCHEDULE_UNSUPPORTED")
    validate_execution(
        request["dataset_id"],
        LIVE_CAPTURE_ID,
        request["reference_capture_id"],
        "live",
        request["live_config"],
    )
    spec = profile(
        read_release(request["dataset_id"]), request["dataset_id"], "live", request["live_config"]
    )
    if digest(spec) != request["execution_profile"]:
        raise ScheduleBlocked("EXECUTION_PROFILE_CHANGED")
    return execution_capacity(spec, request["live_config"])


def execution_capacity(spec, config):
    plan = operation_plan(
        SimpleNamespace(execution_mode="live", execution_spec=spec, live_config=config)
    )
    if not plan or any(item.get("max_input_tokens") is None for item in plan):
        raise BudgetUnavailable
    return {
        "calls": len(plan),
        "input_tokens": sum(item["max_input_tokens"] for item in plan),
        "output_tokens": sum(item["max_output_tokens"] for item in plan),
    }


def require_budget(required):
    """접수 잠금 다음에 전역 예산을 잠근다. reserve도 같은 잠금을 유지한다."""
    budget = EvaluationBudget.objects.select_for_update().filter(pk=1).first()
    summary = budget_summary(budget)
    if (
        len(settings.LLMOPS_BUDGET_TOKEN) < 32
        or summary["state"] != "consistent"
        or summary["input_state"] != "enforced"
    ):
        raise ScheduleBlocked("SCHEDULE_BUDGET_UNAVAILABLE")
    if any(required[key] > summary["remaining"][key] for key in required):
        raise BudgetUnavailable


def create_schedule(user, *, request_id, daily_at, starts_on, ends_on, reason, **request):
    request = {**request, "candidate_capture_id": LIVE_CAPTURE_ID, "execution_mode": "live"}

    def retry(existing):
        if (
            existing.requested_by_id != user.pk
            or existing.request != request
            or existing.daily_at != daily_at
            or existing.starts_on != starts_on
            or existing.ends_on != ends_on
            or existing.reason != reason
        ):
            raise RequestConflict
        return existing, False

    existing = EvaluationSchedule.objects.filter(pk=request_id).first()
    if existing:
        return retry(existing)
    require_new_dataset(request["dataset_id"])
    today = timezone.now().astimezone(SEOUL).date()
    if (
        not user.is_active
        or request.get("confirm_paid_run") is not True
        or not today <= starts_on <= ends_on <= starts_on + timedelta(days=30)
        or starts_on > today + timedelta(days=30)
        or daily_at.second
        or daily_at.microsecond
    ):
        raise ValueError(
            "오늘부터 30일 안에 시작하는 최대 31일 계획과 유료 실행 동의가 필요합니다."
        )
    dataset_id = request["dataset_id"]
    require_enabled(dataset_id)
    required = required_capacity(request)
    # 검토된 기준은 승인과 버전을 확인하고, 자료의 비교 답변은 프로필로 고정한다.
    choice = None
    if request["reference_capture_id"].startswith("run:"):
        choice = baseline_choices().get(dataset_id)
        if not choice or (choice["id"], choice["version"]) != (
            request["reference_capture_id"],
            request["baseline_version"],
        ):
            raise ScheduleBlocked("REVIEWED_BASELINE_REQUIRED")
    elif request["baseline_version"] is not None:
        raise ValueError("저장 캡처에는 검토 기준 버전을 지정할 수 없습니다.")
    with transaction.atomic():
        if dataset_id.startswith("managed-"):
            lock_for_submission(dataset_id)
        baseline = lock_baseline(dataset_id) if choice else None
        existing = EvaluationSchedule.objects.filter(pk=request_id).first()
        if existing:
            return retry(existing)
        if baseline is not None and baseline.version != choice["version"]:
            raise RequestConflict
        if EvaluationSchedule.objects.filter(active_dataset=dataset_id).exists():
            raise ScheduleBlocked("ACTIVE_SCHEDULE_EXISTS")
        require_enabled(dataset_id, locked_policy=lock_settings())
        require_open(lock_admission())
        require_budget(required)
        return EvaluationSchedule.objects.create(
            id=request_id,
            dataset_id=dataset_id,
            active_dataset=dataset_id,
            requested_by=user,
            request=request,
            max_usage=required,
            daily_at=daily_at,
            starts_on=starts_on,
            ends_on=ends_on,
            reason=reason,
        ), True


def pause_schedule(schedule_id, user, *, request_id, reason):
    with transaction.atomic():
        schedule = EvaluationSchedule.objects.select_for_update().get(pk=schedule_id)
        if schedule.paused_at is not None:
            if (schedule.pause_request_id, schedule.paused_by_id, schedule.pause_reason) != (
                request_id,
                user.pk,
                reason,
            ):
                raise RequestConflict
        else:
            if EvaluationSchedule.objects.filter(pause_request_id=request_id).exists():
                raise RequestConflict
            schedule.active_dataset = None
            schedule.paused_at = timezone.now()
            schedule.paused_by = user
            schedule.pause_request_id = request_id
            schedule.pause_reason = reason
            schedule.save(
                update_fields=[
                    "active_dataset",
                    "paused_at",
                    "paused_by",
                    "pause_request_id",
                    "pause_reason",
                ]
            )
        # submit_run also locks the schedule before its occurrence. Close only
        # unsubmitted slots in the same transaction as the authenticated pause.
        # A matching retry can repair slots left pending by an older app version.
        schedule.occurrences.filter(status="PENDING", run__isnull=True).update(
            status="BLOCKED", reason_code="SCHEDULE_CLOSED", updated_at=timezone.now()
        )
        return schedule


def lock_occurrence(occurrence_id, user, request_id, request):
    """일정 → 기준·자료 검증 → 정기 정책 → 접수 → 예산 순서로 잠근다."""
    schedule_id = EvaluationScheduleOccurrence.objects.values_list("schedule_id", flat=True).get(
        pk=occurrence_id
    )
    schedule = EvaluationSchedule.objects.select_for_update().get(pk=schedule_id)
    occurrence = EvaluationScheduleOccurrence.objects.select_for_update().get(pk=occurrence_id)
    now = timezone.now().astimezone(SEOUL)
    if (
        occurrence.pk != request_id
        or occurrence.status != "PENDING"
        or schedule.paused_at is not None
        or not schedule.starts_on <= now.date() <= schedule.ends_on
        or occurrence.scheduled_on != now.date()
        or now.time() < schedule.daily_at
        or not user.is_active
        or schedule.requested_by_id != user.pk
        or schedule.request != request
    ):
        raise ScheduleBlocked("SCHEDULE_CLOSED")
    require_enabled(schedule.dataset_id)
    return occurrence


def require_previous_finished(dataset_id):
    if (
        EvaluationRun.objects.filter(dataset_id=dataset_id, execution_mode="live")
        .filter(status__in=PENDING_SYNC)
        .exists()
    ):
        raise ScheduleBlocked("PREVIOUS_RUN_UNFINISHED")
    if EvaluationRun.objects.filter(
        dataset_id=dataset_id,
        execution_mode="live",
        budget_reservation__closed_at__isnull=True,
        budget_reservation__isnull=False,
    ).exists():
        raise ScheduleBlocked("PREVIOUS_BUDGET_UNSETTLED")
    if EvaluationRun.objects.filter(
        dataset_id=dataset_id,
        execution_mode="live",
        budget_reservation__calls__settled_at__isnull=True,
        budget_reservation__calls__isnull=False,
    ).exists():
        raise ScheduleBlocked("PREVIOUS_BUDGET_UNSETTLED")


def admit_scheduled_run(schedule_id, execution_id, scheduled_at):
    """예약된 시각에 시작한 한 회차만 승인한다. 지연된 다른 날짜의 실행은 넘겨받지 않는다."""
    now = timezone.now().astimezone(SEOUL)
    slot = scheduled_at.astimezone(SEOUL)
    skipped = {"status": "SKIPPED"}
    if not enabled() or slot.date() != now.date() or slot > now:
        return skipped
    with transaction.atomic():
        schedule = EvaluationSchedule.objects.select_for_update().get(pk=schedule_id)
        if (
            schedule.paused_at is not None
            or not schedule.starts_on <= slot.date() <= schedule.ends_on
            or slot.time() != schedule.daily_at
        ):
            return skipped
        schedule.occurrences.filter(status="PENDING", scheduled_on__lt=slot.date()).update(
            status="BLOCKED", reason_code="MISSED_SCHEDULE_DAY", updated_at=timezone.now()
        )
        occurrence, _ = EvaluationScheduleOccurrence.objects.get_or_create(
            id=uuid5(schedule_id, slot.date().isoformat()),
            defaults={"schedule": schedule, "scheduled_on": slot.date()},
        )
        if occurrence.status == "SUBMITTED":
            # 승인 응답을 받지 못한 동일 실행만 같은 명세를 다시 받을 수 있다.
            run = occurrence.run
            if (
                run.execution_id == execution_id
                and run.status == "RUNNING"
                and not run.cancel_requested_at
            ):
                return {"status": "SUBMITTED", "parameters": run_parameters(run)}
            return skipped
        if occurrence.status != "PENDING":
            return skipped
    try:
        run, _ = submit_run(
            schedule.requested_by,
            occurrence.pk,
            **schedule.request,
            schedule_occurrence_id=occurrence.pk,
            scheduled_execution_id=execution_id,
        )
    except (
        ScheduleBlocked,
        BudgetUnavailable,
        AdmissionUnavailable,
        PromptUnavailable,
        ResultsUnavailable,
        RequestConflict,
        ValueError,
    ) as error:
        if isinstance(error, RagEvaluationRetired):
            code = "RAG_EVALUATION_RETIRED"
        elif isinstance(error, (ScheduleBlocked, AdmissionUnavailable)):
            code = error.code
        elif isinstance(error, BudgetUnavailable):
            code = "LIVE_BUDGET_UNAVAILABLE"
        elif isinstance(error, PromptUnavailable):
            code = "PRODUCTION_PROMPT_UNAVAILABLE"
        elif isinstance(error, ResultsUnavailable):
            code = "RESULTS_UNAVAILABLE"
        else:
            code = "BASELINE_OR_PROFILE_CHANGED"
        changed = EvaluationScheduleOccurrence.objects.filter(
            pk=occurrence.pk, status="PENDING"
        ).update(status="BLOCKED", reason_code=code, updated_at=timezone.now())
        return {"status": "BLOCKED", "code": code} if changed else skipped
    return {"status": "SUBMITTED", "parameters": run_parameters(run)}
