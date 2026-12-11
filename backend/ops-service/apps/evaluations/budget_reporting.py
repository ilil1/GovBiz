"""관리자용 예산 장부 조회와 한도 변경 감사. 모델 호출·예약 환급은 하지 않는다."""

import re
from uuid import UUID

from django.db import transaction
from django.db.models import BigIntegerField, Count, F, Q, Sum
from django.db.models.functions import Coalesce

from .budget import call_limits, reservation_limits
from .daily_budget import daily_summary
from .execution_spec import digest
from .models import (
    EvaluationBudget,
    EvaluationBudgetCall,
    EvaluationBudgetChange,
    EvaluationBudgetReservation,
    EvaluationLegacyUsage,
    EvaluationPreservedUsage,
    EvaluationRun,
)


def ledger_totals(reservations):
    """기존 전체 예약과 호출별 토큰 예약을 같은 장부에서 집계한다."""
    opened = reservations.filter(closed_at__isnull=True).aggregate(
        calls=Sum("max_calls", default=0),
        output=Sum(
            Coalesce(
                "reserved_output_tokens",
                F("max_calls") * F("max_output_tokens"),
                output_field=BigIntegerField(),
            ),
            filter=Q(incremental_tokens=False),
            default=0,
        ),
        input=Sum(
            Coalesce(
                "reserved_input_tokens",
                F("max_calls") * F("max_input_tokens"),
                output_field=BigIntegerField(),
            ),
            filter=Q(incremental_tokens=False),
            default=0,
        ),
        unbounded=Count("pk", filter=Q(max_input_tokens__isnull=True)),
    )
    calls = EvaluationBudgetCall.objects.filter(reservation__in=reservations).annotate(
        input_cap=Coalesce("max_input_tokens", "reservation__max_input_tokens"),
        output_cap=Coalesce("max_output_tokens", "reservation__max_output_tokens"),
        effective_input=Coalesce("correction__input_tokens", "input_tokens"),
        effective_output=Coalesce("correction__output_tokens", "output_tokens"),
    )
    settled = Q(settled_at__isnull=False) | Q(correction__isnull=False)
    open_call = Q(reservation__closed_at__isnull=True)
    open_legacy_call = open_call & Q(reservation__incremental_tokens=False)
    counts = calls.aggregate(
        settled_calls=Count("pk", filter=settled),
        confirmed_input_tokens=Sum("effective_input", filter=settled, default=0),
        confirmed_output_tokens=Sum("effective_output", filter=settled, default=0),
        unknown_calls=Count("pk", filter=~settled),
        unbounded_input_calls=Count("pk", filter=~settled & Q(input_cap__isnull=True)),
        unknown_input_tokens=Sum("input_cap", filter=~settled, default=0),
        open_input=Sum("input_cap", filter=open_legacy_call, default=0),
        open_settled_input_capacity=Sum("input_cap", filter=open_legacy_call & settled, default=0),
        open_settled_input=Sum(
            "effective_input",
            filter=open_legacy_call & settled & Q(input_cap__isnull=False),
            default=0,
        ),
        unknown_output_tokens=Sum("output_cap", filter=~settled, default=0),
        open_calls=Count("pk", filter=open_call),
        open_output=Sum("output_cap", filter=open_legacy_call, default=0),
        open_settled_capacity=Sum("output_cap", filter=open_legacy_call & settled, default=0),
        open_settled_output=Sum("effective_output", filter=open_legacy_call & settled, default=0),
    )
    # Subtract in Python: MySQL's unsigned subtraction can fail on inconsistent historical rows.
    counts["unbounded_input_reservations"] = opened["unbounded"]
    counts["unapproved_input_tokens"] = opened["input"] - counts.pop("open_input")
    counts["pending_release_input_tokens"] = counts.pop("open_settled_input_capacity") - counts.pop(
        "open_settled_input"
    )
    counts["allocated_input_tokens"] = sum(
        counts[key]
        for key in (
            "confirmed_input_tokens",
            "unknown_input_tokens",
            "unapproved_input_tokens",
            "pending_release_input_tokens",
        )
    )
    counts["unapproved_calls"] = opened["calls"] - counts.pop("open_calls")
    counts["unapproved_output_tokens"] = opened["output"] - counts.pop("open_output")
    counts["pending_release_output_tokens"] = counts.pop("open_settled_capacity") - counts.pop(
        "open_settled_output"
    )
    counts["allocated_calls"] = (
        counts["settled_calls"] + counts["unknown_calls"] + counts["unapproved_calls"]
    )
    counts["allocated_output_tokens"] = sum(
        counts[key]
        for key in (
            "confirmed_output_tokens",
            "unknown_output_tokens",
            "unapproved_output_tokens",
            "pending_release_output_tokens",
        )
    )
    return counts


def legacy_usage_data(record):
    return {
        "request_id": str(record.request_id),
        "run_id": str(record.run_id),
        "source": "SAVED_CAPTURE",
        "provider_receipt_verified": False,
        "actor": record.actor,
        "actor_source": record.actor_source,
        "reason": record.reason,
        "capture_sha256": record.capture_sha256,
        "evidence_sha256": record.evidence_sha256,
        "usage": {
            "calls": record.calls,
            "input_tokens": record.input_tokens,
            "output_tokens": record.output_tokens,
        },
        "before": record.before,
        "after": record.after,
        "created_at": record.created_at.isoformat(),
    }


def budget_totals(budget):
    """예약 장부와 별도로 검토해 반영한 과거 사용량을 합산한다."""
    totals = ledger_totals(EvaluationBudgetReservation.objects.filter(budget=budget))
    legacy = EvaluationLegacyUsage.objects.filter(budget=budget).aggregate(
        calls=Sum("calls", default=0),
        input_tokens=Sum("input_tokens", default=0),
        output_tokens=Sum("output_tokens", default=0),
    )
    if legacy["calls"]:
        for key, value in legacy.items():
            totals["legacy_" + key] = value
            totals["allocated_" + key] += value
    preserved = EvaluationPreservedUsage.objects.filter(budget=budget).aggregate(
        calls=Sum("calls", default=0),
        input_tokens=Sum("input_tokens", default=0),
        output_tokens=Sum("output_tokens", default=0),
    )
    if preserved["calls"]:
        totals["settled_calls"] += preserved["calls"]
        totals["confirmed_input_tokens"] += preserved["input_tokens"]
        totals["confirmed_output_tokens"] += preserved["output_tokens"]
        for key, value in preserved.items():
            totals["allocated_" + key] += value
    return totals


def change_data(change):
    return {
        "request_id": str(change.request_id),
        "actor": change.actor,
        "source": change.source,
        "reason": change.reason,
        "previous_limits": None
        if change.previous_call_limit is None
        else {
            "calls": change.previous_call_limit,
            "output_tokens": change.previous_output_token_limit,
            "input_tokens": change.previous_input_token_limit,
        },
        "limits": {
            "calls": change.call_limit,
            "output_tokens": change.output_token_limit,
            "input_tokens": change.input_token_limit,
        },
        "created_at": change.created_at.isoformat(),
    }


def limits_revision(budget):
    """예약량은 별도로 재검증하고, 한도 편집은 CLI 변경을 포함해 ABA까지 감지한다."""
    return digest(
        {
            "limits": None
            if budget is None
            else {
                "calls": budget.call_limit,
                "input_tokens": budget.input_token_limit,
                "output_tokens": budget.output_token_limit,
            },
            "last_change": None
            if budget is None
            else EvaluationBudgetChange.objects.filter(budget=budget)
            .values_list("id", flat=True)
            .first(),
        }
    )


def budget_summary(budget, *, exclude_run_id=None):
    """호출자가 budget 행을 잠근다. 같은 응답의 상세도 잠금 안에서 계산한다."""
    # All reserve/authorize/settle/close/limit writes take this same budget lock first.
    missing_runs = EvaluationRun.objects.filter(
        execution_mode__in=["live", "judge"],
        budget_reservation__isnull=True,
        legacy_usage__isnull=True,
    )
    if exclude_run_id is not None:
        missing_runs = missing_runs.exclude(pk=exclude_run_id)
    missing = missing_runs.count()
    if budget is None:
        return {
            "daily": daily_summary(budget, retired=True),
            "state": "unconfigured",
            "limits_revision": limits_revision(budget),
            "input_state": "legacy_unknown" if missing else "unconfigured",
            "limits": None,
            "allocated": None,
            "remaining": None,
            "breakdown": None,
            "reservation_count": 0,
            "legacy_live_run_count": missing,
            "legacy_accounted_run_count": EvaluationLegacyUsage.objects.count(),
            "change_count": 0,
            "recent_changes": [],
        }
    reservations = EvaluationBudgetReservation.objects.filter(budget=budget)
    totals = budget_totals(budget)
    consistent = (
        all(value >= 0 for value in totals.values())
        and totals["allocated_input_tokens"] == budget.allocated_input_tokens
        and (
            budget.input_token_limit is None
            or budget.allocated_input_tokens <= budget.input_token_limit
        )
        and totals["allocated_calls"] == budget.allocated_calls <= budget.call_limit
        and totals["allocated_output_tokens"]
        == budget.allocated_output_tokens
        <= budget.output_token_limit
    )
    input_unknown = (
        missing + totals["unbounded_input_calls"] + totals["unbounded_input_reservations"]
    )
    consistent = consistent and (budget.input_token_limit is None or not input_unknown)
    # Audit rows remain intact for request retries and revision checks. Older CLI rows can
    # have NULL input limits because that field did not exist yet, so retain those rows
    # when it is unclear whether the input limit was actually unchanged.
    same_input_limit = Q(
        previous_input_token_limit__isnull=False,
        input_token_limit__isnull=False,
        previous_input_token_limit=F("input_token_limit"),
    ) | Q(
        source="CORE_ADMIN",
        previous_input_token_limit__isnull=True,
        input_token_limit__isnull=True,
    )
    changes = EvaluationBudgetChange.objects.filter(budget=budget).exclude(
        Q(
            previous_call_limit__isnull=False,
            previous_output_token_limit__isnull=False,
            previous_call_limit=F("call_limit"),
            previous_output_token_limit=F("output_token_limit"),
        )
        & same_input_limit
    )
    return {
        "daily": daily_summary(budget, retired=True),
        "state": "consistent" if consistent else "inconsistent",
        "limits_revision": limits_revision(budget),
        "input_state": "legacy_unknown"
        if input_unknown
        else "enforced"
        if budget.input_token_limit is not None
        else "unconfigured",
        "limits": {
            "calls": budget.call_limit,
            "output_tokens": budget.output_token_limit,
            "input_tokens": budget.input_token_limit,
        },
        "allocated": {
            "calls": budget.allocated_calls,
            "output_tokens": budget.allocated_output_tokens,
            "input_tokens": budget.allocated_input_tokens if not input_unknown else None,
        },
        "remaining": {
            "calls": budget.call_limit - budget.allocated_calls,
            "output_tokens": budget.output_token_limit - budget.allocated_output_tokens,
            "input_tokens": budget.input_token_limit - budget.allocated_input_tokens
            if budget.input_token_limit is not None and not input_unknown
            else None,
        }
        if consistent
        else None,
        "breakdown": totals,
        "reservation_count": reservations.count(),
        "legacy_live_run_count": missing,
        "legacy_accounted_run_count": EvaluationLegacyUsage.objects.count(),
        "change_count": changes.count(),
        "recent_changes": [change_data(change) for change in changes[:10]],
    }


def reservation_data(reservation):
    # A page prefetches these calls once. Never expose the worker's identity or bearer token.
    calls = list(reservation.calls.all())
    known = [call for call in calls if call.settled_at is not None or hasattr(call, "correction")]
    unknown = [call for call in calls if call not in known]
    settled = [call.correction if hasattr(call, "correction") else call for call in known]
    opened = reservation.closed_at is None
    capacity, output_capacity = reservation_limits(reservation)
    input_used = sum(call.input_tokens for call in settled)
    output_used = sum(call.output_tokens for call in settled)
    input_unknown = sum((call_limits(call)[0] or 0) for call in unknown)
    output_unknown = sum(call_limits(call)[1] for call in unknown)
    token_reservation_open = opened and not reservation.incremental_tokens
    input_unapproved = (
        (capacity or 0) - sum((call_limits(call)[0] or 0) for call in calls)
        if token_reservation_open
        else 0
    )
    output_unapproved = (
        output_capacity - sum(call_limits(call)[1] for call in calls)
        if token_reservation_open
        else 0
    )
    input_pending = (
        sum(
            (call_limits(call)[0] or 0) - usage.input_tokens
            for call, usage in zip(known, settled, strict=True)
            if call_limits(call)[0] is not None
        )
        if token_reservation_open
        else 0
    )
    output_pending = (
        sum(call_limits(call)[1] for call in known) - output_used if token_reservation_open else 0
    )
    unapproved = reservation.max_calls - len(calls) if opened else 0
    totals = {
        "settled_calls": len(known),
        "confirmed_input_tokens": input_used,
        "confirmed_output_tokens": output_used,
        "unknown_calls": len(unknown),
        "unknown_input_tokens": input_unknown,
        "unknown_output_tokens": output_unknown,
        "unapproved_calls": unapproved,
        "unapproved_input_tokens": input_unapproved,
        "unapproved_output_tokens": output_unapproved,
        "pending_release_input_tokens": input_pending,
        "pending_release_output_tokens": output_pending,
        "allocated_calls": len(calls) + unapproved,
        "allocated_input_tokens": input_used + input_unknown + input_unapproved + input_pending,
        "allocated_output_tokens": output_used
        + output_unknown
        + output_unapproved
        + output_pending,
        "unbounded_input_calls": sum(call_limits(call)[0] is None for call in unknown),
        "unbounded_input_reservations": int(capacity is None and opened),
    }
    return {
        "run_id": str(reservation.run_id),
        "dataset_id": reservation.run.dataset_id,
        "created_at": reservation.created_at.isoformat(),
        "closed_at": reservation.closed_at.isoformat() if reservation.closed_at else None,
        "max_calls": reservation.max_calls,
        "reserved_input_tokens": capacity,
        "reserved_output_tokens": output_capacity,
        "incremental_tokens": reservation.incremental_tokens,
        "max_output_tokens": reservation.max_output_tokens,
        "max_input_tokens": reservation.max_input_tokens,
        "breakdown": totals,
    }


@transaction.atomic
def change_limits(
    *,
    calls,
    output_tokens,
    actor,
    reason,
    request_id,
    input_tokens=None,
    authenticated_actor=None,
    expected_revision=None,
):
    """관리자 API는 인증 신원·조회 당시 revision을 전달하고, CLI는 변경자를 직접 입력한다."""
    if authenticated_actor is not None:
        actor = authenticated_actor.get_username()
        if not isinstance(expected_revision, str) or not re.fullmatch(
            r"[a-f0-9]{64}", expected_revision
        ):
            raise ValueError("조회한 한도 버전을 확인하세요.")
    elif expected_revision is not None:
        raise ValueError("CLI 요청에는 관리자 한도 버전을 지정할 수 없습니다.")
    source = "CORE_ADMIN" if authenticated_actor is not None else "CLI"
    actor_id = authenticated_actor.pk if authenticated_actor is not None else None
    if any(
        type(value) is not int or not 0 <= value <= 2**53 - 1
        for value in (calls, output_tokens, *([] if input_tokens is None else [input_tokens]))
    ):
        raise ValueError("한도는 0 이상 안전한 정수 범위여야 합니다.")
    actor, reason = actor.strip(), reason.strip()
    if not 1 <= len(actor) <= 150 or not 1 <= len(reason) <= 1000:
        raise ValueError("변경자(1~150자)와 사유(1~1000자)를 입력하세요.")
    request_id = UUID(str(request_id))
    # get_or_create handles two simultaneous first settings; re-read under the common lock.
    budget, created = EvaluationBudget.objects.get_or_create(pk=1)
    budget = EvaluationBudget.objects.select_for_update().get(pk=budget.pk)
    previous = EvaluationBudgetChange.objects.filter(request_id=request_id).first()
    if previous:
        if (
            previous.call_limit,
            previous.output_token_limit,
            previous.actor,
            previous.reason,
            previous.input_token_limit,
            previous.source,
            previous.authenticated_actor_id,
            previous.expected_revision,
        ) != (
            calls,
            output_tokens,
            actor,
            reason,
            input_tokens,
            source,
            actor_id,
            expected_revision,
        ):
            raise ValueError("같은 요청 ID의 한도·변경자·사유를 바꿀 수 없습니다.")
        return previous
    if authenticated_actor is not None and expected_revision != limits_revision(
        None if created else budget
    ):
        raise ValueError("조회 이후 한도가 변경됐습니다. 최신 한도를 조회하고 다시 검토하세요.")
    if authenticated_actor is not None:
        totals = budget_totals(budget)
        if any(value < 0 for value in totals.values()) or any(
            totals["allocated_" + key] != getattr(budget, "allocated_" + key)
            for key in ("calls", "input_tokens", "output_tokens")
        ):
            raise ValueError("전체 예산과 상세 장부가 일치하지 않습니다. 먼저 장부를 확인하세요.")
    if budget.input_token_limit is not None and input_tokens is None:
        raise ValueError("활성화한 입력 한도를 생략하거나 해제할 수 없습니다.")
    if input_tokens is not None:
        totals = budget_totals(budget)
        if (
            totals["unbounded_input_calls"]
            or totals["unbounded_input_reservations"]
            or EvaluationRun.objects.filter(
                execution_mode__in=["live", "judge"],
                budget_reservation__isnull=True,
                legacy_usage__isnull=True,
            ).exists()
        ):
            raise ValueError(
                "과거 입력 사용량·예약이 미확인입니다. 먼저 증거를 확인하고 정리하세요."
            )
        if (
            totals["allocated_input_tokens"] != budget.allocated_input_tokens
            or input_tokens < budget.allocated_input_tokens
        ):
            raise ValueError("입력 장부가 불일치하거나 기존 할당량보다 한도가 작습니다.")
    if calls < budget.allocated_calls or output_tokens < budget.allocated_output_tokens:
        raise ValueError("이미 예약·확정한 사용량보다 한도를 낮출 수 없습니다.")
    if not created and (calls, input_tokens, output_tokens) == (
        budget.call_limit,
        budget.input_token_limit,
        budget.output_token_limit,
    ):
        raise ValueError("변경된 한도가 없습니다.")
    change = EvaluationBudgetChange.objects.create(
        request_id=request_id,
        budget=budget,
        actor=actor,
        reason=reason,
        source=source,
        authenticated_actor=authenticated_actor,
        expected_revision=expected_revision,
        previous_call_limit=None if created else budget.call_limit,
        previous_output_token_limit=None if created else budget.output_token_limit,
        previous_input_token_limit=budget.input_token_limit,
        input_token_limit=input_tokens,
        call_limit=calls,
        output_token_limit=output_tokens,
    )
    budget.call_limit, budget.output_token_limit = calls, output_tokens
    budget.input_token_limit = input_tokens
    budget.save(
        update_fields=["call_limit", "output_token_limit", "input_token_limit", "updated_at"]
    )
    return change
