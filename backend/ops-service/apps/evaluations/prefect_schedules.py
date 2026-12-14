"""승인한 T6 계획을 Prefect의 유한한 일별 일정으로 동기화한다."""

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


def sync_schedules(previous=None):
    """시각 계산과 Flow Run 생성은 Prefect에 맡긴다. 재시작 시 누락된 예약도 복원한다."""
    today = timezone.now().astimezone(SEOUL).date()
    plans = EvaluationSchedule.objects.only("id", "starts_on", "ends_on", "daily_at")
    if not plans.exists():
        return None
    desired = {}
    if enabled():
        for plan in plans.filter(paused_at__isnull=True, ends_on__gte=today):
            spec = schedule_definition(plan)
            desired[spec["slug"]] = spec
    deployment_id, data = deployment()
    path = f"/deployments/{deployment_id}"
    rows = data.get("schedules")
    if not isinstance(rows, list):
        raise PrefectUnavailable
    missing = dict(desired)
    changed = False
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
        changed = True
    if missing:
        request_json(path + "/schedules", list(missing.values()), expected_type=list)
        changed = True
    revision = (deployment_id, data.get("updated"), today, frozenset(desired))
    if not desired or data.get("paused"):
        return None
    if changed or previous != revision:
        # Prefect가 일정 변경 시 대기 중인 자동 실행을 지울 수 있다. 오늘부터 승인 종료일까지
        # RRule을 다시 반영한다. Prefect가 일정 ID와 예정 시각으로 중복 생성을 막는다.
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
    return revision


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
