"""Ops의 실행 요청, 상태, 정기 일정 계약. 실행 도구의 응답 형식과 분리한다."""

from dataclasses import dataclass
from datetime import date, datetime, time
from uuid import UUID
from zoneinfo import ZoneInfo

SEOUL = ZoneInfo("Asia/Seoul")
TERMINAL = frozenset({"COMPLETED", "FAILED", "CANCELLED", "CRASHED"})

# 기존 실행 기록과 웹 클라이언트가 읽는 필드명·오류 코드를 유지한다.
REQUEST_EXECUTION_ID = "prefect_flow_run_id"
CANCEL_UNCONFIRMED = "PREFECT_CANCEL_UNCONFIRMED"
DISPATCH_UNCONFIRMED = "PREFECT_DISPATCH_UNCONFIRMED"
STATUS_UNAVAILABLE = "PREFECT_STATUS_UNAVAILABLE"


class ExecutionUnavailable(Exception):
    """외부 실행 결과를 확인할 수 없다. 실패나 취소 완료를 추정하지 않는다."""


@dataclass(frozen=True)
class ExecutionStatus:
    status: str
    started_at: datetime | None = None
    finished_at: datetime | None = None

    def __post_init__(self):
        if self.status not in TERMINAL | {"QUEUED", "RUNNING", "CANCELLING"}:
            raise ExecutionUnavailable


@dataclass(frozen=True)
class DailySchedule:
    id: UUID
    starts_on: date
    ends_on: date
    daily_at: time


def run_parameters(run):
    return {
        "request_id": str(run.id),
        "dataset_id": run.dataset_id,
        "candidate_capture_id": run.candidate_capture_id,
        "reference_capture_id": run.reference_capture_id,
        "reference_config": run.reference_config,
        "execution_mode": run.execution_mode,
        "live_config": run.live_config,
        **({"recovery_config": run.recovery_config} if run.recovery_config else {}),
        **(
            {
                "execution_spec": run.execution_spec,
                "execution_spec_sha256": run.execution_spec_sha256,
            }
            if run.execution_spec
            else {}
        ),
    }


def historical_judgement(config):
    """과거 판정 기록과 대시보드가 같은 원본 식별 정보를 대조한다."""
    return {
        "source_run_id": config["source_run_id"],
        "source_spec_sha256": config["source_spec_sha256"],
        "source_capture_sha256": config["capture_sha256"],
        "approval_sha256": config["approval_sha256"],
    }
