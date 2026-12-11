"""Read-only schedule safety window for a paused Compose maintenance operation."""

import json
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

SEOUL = ZoneInfo("Asia/Seoul")
DEFAULT_MINUTES = 30
MIN_MINUTES = 5
MAX_MINUTES = 120


def guard_window(query, *, now=None, minutes=DEFAULT_MINUTES):
    """Fail if a due slot is unprocessed or any active slot falls in the window."""
    if type(minutes) is not int or not MIN_MINUTES <= minutes <= MAX_MINUTES:
        raise ValueError("Maintenance window must be between 5 and 120 minutes")
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("Maintenance time must include a timezone")
    local_now = now.astimezone(SEOUL)
    today = local_now.date()
    today_sql = today.isoformat()
    pending = query(
        "SELECT COUNT(*) FROM evaluations_evaluationscheduleoccurrence WHERE status='PENDING';"
    )
    if pending != "0":
        raise ValueError("An unprocessed schedule occurrence blocks maintenance")
    rows = query(
        "SELECT JSON_OBJECT('starts_on', s.starts_on, 'ends_on', s.ends_on, "
        "'daily_at', s.daily_at, 'today_status', "
        "(SELECT o.status FROM evaluations_evaluationscheduleoccurrence o "
        f"WHERE o.schedule_id=s.id AND o.scheduled_on='{today_sql}')) "
        "FROM evaluations_evaluationschedule s WHERE s.paused_at IS NULL LIMIT 10001;"
    ).splitlines()
    if len(rows) > 10000:
        raise ValueError("Too many active schedules")
    deadline = local_now + timedelta(minutes=minutes)
    for raw in rows:
        row = json.loads(raw)
        start = date.fromisoformat(row["starts_on"])
        end = date.fromisoformat(row["ends_on"])
        daily = time.fromisoformat(row["daily_at"])
        status = row["today_status"]
        if (
            start > end
            or daily.tzinfo is not None
            or status not in {None, "PENDING", "BLOCKED", "SUBMITTED"}
        ):
            raise ValueError("Invalid active schedule")
        for day in (today, today + timedelta(days=1)):
            if not start <= day <= end:
                continue
            scheduled = datetime.combine(day, daily, tzinfo=SEOUL)
            if day == today and scheduled <= local_now and status not in {"BLOCKED", "SUBMITTED"}:
                raise ValueError("An already due schedule is unprocessed")
            if local_now < scheduled <= deadline:
                raise ValueError("A schedule is due during the maintenance window")
