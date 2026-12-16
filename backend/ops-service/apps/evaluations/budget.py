"""Ops DB가 소유하는 누적 호출·입력·출력 토큰 예약. 금액 상한으로 해석하지 않는다."""

import re

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from govbiz_evaluation_contracts.execution_spec import EVALUATION_SCOPE
from govbiz_evaluation_contracts.model_operations import (
    DEEPEVAL_VERSION,
    MAX_INPUT_TOKENS,
    model_operations,
)
from govbiz_evaluation_contracts.question_materials import check_preparation

from .execution_contract import SEOUL
from .models import (
    EvaluationBudget,
    EvaluationBudgetCall,
    EvaluationBudgetReservation,
    EvaluationLegacyUsage,
)


class BudgetUnavailable(Exception):
    pass


def operation_plan(run):
    """공고별 자료 준비와 실제 답변 평가의 호출 명세를 구분한다."""
    if run.execution_mode == "prepare":
        if not run.experiment_id:
            raise BudgetUnavailable
        try:
            return check_preparation(run.execution_spec, run.execution_spec_sha256, run.live_config)
        except (ValueError, KeyError, TypeError):
            raise BudgetUnavailable from None
    if run.execution_mode != "live":
        raise BudgetUnavailable
    return _fixed_operations(run.execution_spec, run.live_config)


def _fixed_operations(spec, config, mode="live"):
    if (
        not isinstance(spec, dict)
        or spec.get("evaluation_scope", EVALUATION_SCOPE) != EVALUATION_SCOPE
    ):
        raise BudgetUnavailable
    if "model_operations" not in spec:
        return None
    dataset = spec.get("dataset")
    if not isinstance(config, dict) or not isinstance(dataset, dict):
        raise BudgetUnavailable
    cases = dataset.get("case_ids")
    faithfulness = config.get("faithfulness_enabled", False)
    relevancy = config.get("answer_relevancy_enabled", False)
    if (
        spec.get("evaluation_scope") != EVALUATION_SCOPE
        or spec.get("execution_mode") not in {"live", "judge"}
        or spec.get("execution_mode") != mode
        or spec.get("live_config") != config
        or not isinstance(cases, list)
        or not 1 <= len(cases) <= 12
        or any(
            not isinstance(case, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", case)
            for case in cases
        )
        or len(set(cases)) != len(cases)
        or type(config.get("max_model_calls")) is not int
        or type(faithfulness) is not bool
        or type(relevancy) is not bool
        or (relevancy and not faithfulness)
        or (relevancy and config.get("answer_relevancy_version") != DEEPEVAL_VERSION)
        or (not relevancy and "answer_relevancy_version" in config)
        or (faithfulness and config.get("faithfulness_version") != DEEPEVAL_VERSION)
        or (not faithfulness and "faithfulness_version" in config)
        or (mode == "judge" and not (faithfulness and relevancy))
        or type(config.get("max_output_tokens")) is not int
        or config["max_output_tokens"] <= 0
        or not isinstance(config.get("model"), str)
        or not config["model"]
    ):
        raise BudgetUnavailable
    if "max_input_tokens" in config and (
        type(config["max_input_tokens"]) is not int
        or not 1 <= config["max_input_tokens"] <= MAX_INPUT_TOKENS
    ):
        raise BudgetUnavailable
    try:
        expected = model_operations(cases, config, include_answers=mode == "live")
    except ValueError:
        raise BudgetUnavailable from None
    if config["max_model_calls"] != len(expected) or spec["model_operations"] != expected:
        raise BudgetUnavailable
    return expected


def verify_recorded_calls(run, reservation, calls):
    """정리와 보정은 저장된 순서대로 확인한다. 생략할 수 있는 호출은 AI 판정뿐이다."""
    if run.execution_mode == "prepare":
        plan = operation_plan(run)
        limit = len(plan)
    else:
        plan = _fixed_operations(run.execution_spec, run.live_config, run.execution_mode)
        limit = reservation.max_calls
    if (plan is not None and len(plan) != limit) or len(calls) > limit:
        raise BudgetUnavailable
    if plan is None and run.live_config.get("faithfulness_enabled"):
        raise BudgetUnavailable
    expected = 0
    for call in calls:
        if not expected <= call.sequence < limit:
            raise BudgetUnavailable
        if plan is not None and call.operation_id != plan[call.sequence]["id"]:
            raise BudgetUnavailable
        if call.sequence != expected and (
            plan is None
            or any(
                item["kind"] in {"answer", "generate"} for item in plan[expected : call.sequence]
            )
        ):
            raise BudgetUnavailable
        expected = call.sequence + 1
    return plan


def call_limits(call):
    """새 승인 상한을 사용하고 기존 승인에는 당시 예약 상한을 유지한다."""
    reservation = call.reservation
    return (
        call.max_input_tokens
        if call.max_input_tokens is not None
        else reservation.max_input_tokens,
        call.max_output_tokens
        if call.max_output_tokens is not None
        else reservation.max_output_tokens,
    )


def reservation_limits(reservation):
    return (
        reservation.reserved_input_tokens
        if reservation.reserved_input_tokens is not None
        else reservation.max_calls * reservation.max_input_tokens
        if reservation.max_input_tokens is not None
        else None,
        reservation.reserved_output_tokens
        if reservation.reserved_output_tokens is not None
        else reservation.max_calls * reservation.max_output_tokens,
    )


def execution_capacity(spec, config):
    """고정 근거 평가의 수동 미리보기와 정기 실행이 같은 최대 사용량을 사용한다."""
    plan = _fixed_operations(spec, config)
    if not plan or "max_input_tokens" not in config:
        raise BudgetUnavailable
    return {
        "calls": len(plan),
        "input_tokens": len(plan) * config["max_input_tokens"],
        "output_tokens": len(plan) * config["max_output_tokens"],
    }


def _allocate(budget, calls, input_tokens, output_tokens):
    """접수 시 평가 전체의 최대 사용량을 누적 한도 안에서 한 번에 확보한다."""
    if (
        budget.allocated_calls + calls > budget.call_limit
        or budget.allocated_output_tokens + output_tokens > budget.output_token_limit
        or (
            budget.input_token_limit is not None
            and (
                input_tokens is None
                or budget.allocated_input_tokens + input_tokens > budget.input_token_limit
            )
        )
    ):
        raise BudgetUnavailable
    budget.allocated_calls += calls
    budget.allocated_input_tokens += input_tokens or 0
    budget.allocated_output_tokens += output_tokens
    budget.save(
        update_fields=[
            "allocated_calls",
            "allocated_input_tokens",
            "allocated_output_tokens",
            "updated_at",
        ]
    )


def reserve(run, *, scheduled_on=None):
    """접수 transaction 안에서 호출한다. DB 한도 잠금은 모든 데이터셋이 공유한다."""
    if run.execution_mode == "replay":
        return
    plan = operation_plan(run)
    budget = EvaluationBudget.objects.select_for_update().filter(pk=1).first()
    if budget is None or len(settings.LLMOPS_BUDGET_TOKEN) < 32:
        raise BudgetUnavailable
    if EvaluationLegacyUsage.objects.filter(run=run).exists():
        raise BudgetUnavailable
    if EvaluationBudgetReservation.objects.filter(run=run).exists():
        return
    from .budget_reporting import budget_summary

    # 접수 중인 실행만 제외하고 누적 원장 불일치와 미확인 과거 사용량을 확인한다.
    if budget_summary(budget, exclude_run_id=run.pk)["state"] != "consistent":
        raise BudgetUnavailable
    calls, output = run.live_config["max_model_calls"], run.live_config["max_output_tokens"]
    max_input = run.live_config.get("max_input_tokens") if plan else None
    reserved_input = calls * max_input if max_input is not None else None
    reserved_output = calls * output
    if run.execution_mode == "prepare":
        if budget.input_token_limit is None:
            raise BudgetUnavailable
        reserved_output = run.execution_spec["capacity"]["output_tokens"]
    if plan and run.live_config.get("faithfulness_enabled") and budget.input_token_limit is None:
        raise BudgetUnavailable
    admitted_at = timezone.now()
    if scheduled_on is not None and admitted_at.astimezone(SEOUL).date() != scheduled_on:
        raise BudgetUnavailable
    _allocate(budget, calls, reserved_input, reserved_output)
    EvaluationBudgetReservation.objects.create(
        run=run,
        budget=budget,
        max_calls=calls,
        max_output_tokens=output,
        max_input_tokens=max_input,
        reserved_input_tokens=reserved_input,
        reserved_output_tokens=reserved_output,
        created_at=admitted_at,
    )


def _check_reservation(reservation, plan):
    if plan is None:
        if reservation.max_input_tokens is not None:
            raise BudgetUnavailable
        return
    input_cap = plan[0].get("max_input_tokens")
    output_cap = plan[0]["max_output_tokens"]
    if (reservation.max_calls, reservation.max_input_tokens, reservation.max_output_tokens) != (
        len(plan),
        input_cap,
        output_cap,
    ):
        raise BudgetUnavailable
    count = len(plan)
    expected = (count * input_cap if input_cap is not None else None, count * output_cap)
    if reservation_limits(reservation) != expected:
        raise BudgetUnavailable


def validate_usage(usage, max_output, max_input=None):
    if (
        not isinstance(usage, dict)
        or set(usage) != {"input_tokens", "output_tokens", "total_tokens"}
        or any(type(value) is not int or not 0 <= value <= 2**53 - 1 for value in usage.values())
        or usage["total_tokens"] != usage["input_tokens"] + usage["output_tokens"]
        or usage["output_tokens"] > max_output
        or (max_input is not None and usage["input_tokens"] > max_input)
    ):
        raise BudgetUnavailable
    return usage["input_tokens"], usage["output_tokens"]


@transaction.atomic
def worker_action(
    run_id,
    worker_id,
    flow_id,
    spec_hash,
    action,
    *,
    sequence=None,
    usage=None,
    model=None,
    max_output_tokens=None,
    operation_id=None,
    input_token_count=None,
):
    # 모든 작업은 budget → reservation 순서로 잠근다. 외부 통신은 transaction 밖이다.
    budget = EvaluationBudget.objects.select_for_update().filter(pk=1).first()
    reservation = (
        EvaluationBudgetReservation.objects.select_for_update().filter(run_id=run_id).first()
    )
    if budget is None or reservation is None:
        raise BudgetUnavailable
    run = reservation.run
    from .schedule_settings import live_enabled

    if (
        run.execution_mode not in {"live", "prepare"}
        or not isinstance(run.execution_spec, dict)
        or run.execution_spec.get("evaluation_scope", EVALUATION_SCOPE) != EVALUATION_SCOPE
        or run.execution_id != flow_id
        or run.execution_spec_sha256 != spec_hash
        or not spec_hash
        or not run.execution_spec
    ):
        raise BudgetUnavailable
    if action in {"claim", "authorize"}:
        plan = operation_plan(run)
        if run.execution_mode == "prepare":
            capacity = run.execution_spec["capacity"]
            if reservation.max_calls != capacity["calls"] or reservation_limits(reservation) != (
                capacity["input_tokens"],
                capacity["output_tokens"],
            ):
                raise BudgetUnavailable
        else:
            _check_reservation(reservation, plan)
    if action == "claim":
        if (
            not live_enabled()
            or run.cancel_requested_at is not None
            or run.status not in {"REQUESTED", "QUEUED", "RUNNING"}
            or reservation.closed_at
            or (budget.input_token_limit is not None and reservation.max_input_tokens is None)
            or reservation.worker_id not in (None, worker_id)
        ):
            raise BudgetUnavailable
        reservation.worker_id = worker_id
        reservation.save(update_fields=["worker_id"])
        return
    if reservation.worker_id != worker_id:
        raise BudgetUnavailable
    if action == "close" and reservation.closed_at:
        return
    if reservation.closed_at:
        raise BudgetUnavailable
    if action == "authorize":
        previous = reservation.calls.order_by("-sequence").first()
        if (
            not live_enabled()
            or run.cancel_requested_at is not None
            or run.status not in {"REQUESTED", "QUEUED", "RUNNING"}
            or type(sequence) is not int
            or sequence < 0
            or (previous is not None and sequence <= previous.sequence)
            or (
                run.execution_mode != "prepare"
                and not run.live_config.get("faithfulness_enabled", False)
                and sequence != reservation.calls.count()
            )
            or sequence >= reservation.max_calls
            or (plan is not None and sequence >= len(plan))
            or reservation.calls.filter(settled_at__isnull=True).exists()
            or type(max_output_tokens) is not int
        ):
            raise BudgetUnavailable
        if plan is not None and any(
            item["kind"] in {"answer", "generate"}
            for item in plan[(previous.sequence + 1 if previous else 0) : sequence]
        ):
            raise BudgetUnavailable  # 응답 생성은 건너뛸 수 없다.
        if operation_id != (plan[sequence]["id"] if plan is not None else None):
            raise BudgetUnavailable
        item = plan[sequence] if plan is not None else None
        input_cap = item.get("max_input_tokens") if item else reservation.max_input_tokens
        output_cap = item["max_output_tokens"] if item else reservation.max_output_tokens
        if (
            model != (item["model"] if item else run.live_config["model"])
            or max_output_tokens != output_cap
            or (
                input_cap is not None
                and (type(input_token_count) is not int or not 0 <= input_token_count <= input_cap)
            )
            or (budget.input_token_limit is not None and input_cap is None)
        ):
            raise BudgetUnavailable
        # 같은 sequence의 승인을 재발급하지 않는다. 응답 유실도 미확인 시도로 보존한다.
        EvaluationBudgetCall.objects.create(
            reservation=reservation,
            sequence=sequence,
            operation_id=operation_id,
            max_input_tokens=input_cap,
            max_output_tokens=output_cap,
            counted_input_tokens=input_token_count if input_cap is not None else None,
        )
    elif action == "settle":
        call = reservation.calls.filter(sequence=sequence).first()
        if call is None or call.operation_id != operation_id:
            raise BudgetUnavailable
        if usage is None:
            return  # 응답/사용량을 확인하지 못한 호출은 예약을 유지한다.
        input_cap, output_cap = call_limits(call)
        input_tokens, output_tokens = validate_usage(usage, output_cap, input_cap)
        if call.settled_at:
            if (call.input_tokens, call.output_tokens) != (input_tokens, output_tokens):
                raise BudgetUnavailable
            return
        if input_cap is None:
            budget.allocated_input_tokens += input_tokens
            budget.save(update_fields=["allocated_input_tokens", "updated_at"])
        call.input_tokens, call.output_tokens, call.settled_at = (
            input_tokens,
            output_tokens,
            timezone.now(),
        )
        call.save(update_fields=["input_tokens", "output_tokens", "settled_at"])
    elif action == "close" and run.execution_mode != "prepare":
        _close_reservation(budget, reservation)
    else:
        raise BudgetUnavailable


def close_after_cancellation(run):
    """종료를 확인한 취소 요청만 정리한다. 호출자는 run 행 잠금을 먼저 소유한다."""
    if run.execution_mode not in {"live", "prepare"} or run.cancel_requested_at is None:
        return
    close_run_reservation(run)


def close_run_reservation(run):
    """취소 또는 문항 준비 종료 시 남은 예약을 같은 트랜잭션에서 반환한다."""
    budget = EvaluationBudget.objects.select_for_update().filter(pk=1).first()
    reservation = EvaluationBudgetReservation.objects.select_for_update().filter(run=run).first()
    if budget is not None and reservation is not None and reservation.closed_at is None:
        _close_reservation(budget, reservation)


def _close_reservation(budget, reservation):
    calls = list(reservation.calls.all())
    input_capacity, output_capacity = reservation_limits(reservation)
    # 미승인 몫과 정산된 호출의 차액을 반환하고 사용량 미확인 호출은 상한을 유지한다.
    charged_output = sum(
        call.output_tokens if call.settled_at else call_limits(call)[1] for call in calls
    )
    budget.allocated_calls -= reservation.max_calls - len(calls)
    budget.allocated_output_tokens -= output_capacity - charged_output
    if input_capacity is not None:
        charged_input = sum(
            call.input_tokens if call.settled_at else call_limits(call)[0] for call in calls
        )
        budget.allocated_input_tokens -= input_capacity - charged_input
    budget.save(
        update_fields=[
            "allocated_calls",
            "allocated_output_tokens",
            "allocated_input_tokens",
            "updated_at",
        ]
    )
    reservation.closed_at = timezone.now()
    reservation.save(update_fields=["closed_at"])
