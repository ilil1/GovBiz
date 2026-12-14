"""Ops API에서 T6 계획의 등록·중지와 접수 정책을 Prefect에 직접 반영한다."""

from datetime import datetime, time, timedelta
from uuid import UUID

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import EvaluationSchedule
from .prefect_client import PrefectUnavailable, read_run, request_json
from .schedule_settings import enabled
from .schedules import SEOUL

DEPLOYMENT = "govbiz-scheduled-answer-evaluation/scheduled-answer-evaluation"
PREFIX = "govbiz-t6-"


def schedule_definition(plan):
    start = datetime.combine(plan.starts_on, plan.daily_at)
    count = (plan.ends_on - plan.starts_on).days + 1
    return {
        "slug": PREFIX + str(plan.pk),
        "schedule": {
            "rrule": f"DTSTART:{start:%Y%m%dT%H%M%S}\nRRULE:FREQ=DAILY;COUNT={count}",
            "timezone": SEOUL.key,
        },
        "parameters": {"schedule_id": str(plan.pk)},
        "active": True,
    }


def deployment():
    data = request_json("/deployments/name/" + DEPLOYMENT)
    try:
        return UUID(str(data["id"])), data
    except (KeyError, TypeError, ValueError) as error:
        raise PrefectUnavailable from error


def approved_schedules(today):
    if not enabled():
        return {}
    plans = EvaluationSchedule.objects.filter(paused_at__isnull=True, ends_on__gte=today).only(
        "id", "starts_on", "ends_on", "daily_at"
    )
    return {PREFIX + str(plan.pk): schedule_definition(plan) for plan in plans}


def apply_schedules():
    """저장 트랜잭션을 끝낸 뒤 호출한다. 재전송 시에도 현재 승인 상태만 반영한다."""
    if not EvaluationSchedule.objects.exists():
        return
    for _ in range(2):
        deployment_id, data = deployment()
        today = timezone.now().astimezone(SEOUL).date()
        desired = approved_schedules(today)
        _apply(deployment_id, data, desired, today)
        # 통신 중 다른 요청이 계획을 중지하거나 접수 정책을 바꿨으면 최신 상태로 보정한다.
        if desired == approved_schedules(today):
            return
    raise PrefectUnavailable


def _apply(deployment_id, data, desired, today):
    path = f"/deployments/{deployment_id}"
    rows = data.get("schedules")
    if not isinstance(rows, list):
        raise PrefectUnavailable
    missing = dict(desired)
    for row in rows:
        if not isinstance(row, dict):
            raise PrefectUnavailable
        slug = row.get("slug")
        if not isinstance(slug, str) or not slug.startswith(PREFIX):
            continue
        spec = desired.get(slug)
        if spec and all(row.get(k) == v for k, v in spec.items()):
            missing.pop(slug, None)
            continue
        try:
            schedule_id = UUID(str(row["id"]))
        except (KeyError, ValueError) as error:
            raise PrefectUnavailable from error
        request_json(f"{path}/schedules/{schedule_id}", method="DELETE", expected_type=type(None))
    if missing:
        request_json(path + "/schedules", list(missing.values()), expected_type=list)
    if not desired:
        return
    if data.get("paused"):
        raise PrefectUnavailable
    # 재전송 시에도 예약 생성을 요청한다. Prefect는 일정 ID와 예정 시각으로 중복을 방지한다.
    # 오늘부터 30일 안에 시작해서 최대 31일간 실행하는 모든 승인 기간을 포함한다.
    start = datetime.combine(today, time.min, tzinfo=SEOUL)
    request_json(
        path + "/schedule",
        {
            "start_time": start.isoformat(),
            "end_time": (start + timedelta(days=61)).isoformat(),
            "min_runs": 31,
            "max_runs": 31,
        },
        expected_type=type(None),
    )


def scheduled_start(schedule_id, flow_id):
    """실행기가 제공한 시각 대신 Prefect에 기록된 원래 예정 시각을 검증한다."""
    run = read_run(flow_id)
    deployment_id, _ = deployment()
    creator = run.get("created_by")
    if (
        run.get("deployment_id") != str(deployment_id)
        or run.get("state_type") != "RUNNING"
        or run.get("auto_scheduled") is not True
        or not isinstance(creator, dict)
        or creator.get("type") != "SCHEDULE"
        or creator.get("display_value") != PREFIX + str(schedule_id)
        or run.get("parameters") != {"schedule_id": str(schedule_id)}
    ):
        raise ValueError("정기 평가 실행 정보가 일치하지 않습니다.")
    start = parse_datetime(str(run.get("expected_start_time")))
    if start is None or timezone.is_naive(start):
        raise ValueError("예정 시각을 확인할 수 없습니다.")
    return start
