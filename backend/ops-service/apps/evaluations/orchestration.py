"""Ops가 사용할 실행·일정 구현을 여기서만 연결한다."""

from uuid import UUID

from . import prefect_client as executions
from . import prefect_schedules as schedules
from .execution_contract import TERMINAL, ExecutionStatus

__all__ = ["executions", "schedules", "observe_execution"]


def observe_execution(execution_id: UUID, *, cancel_requested: bool) -> ExecutionStatus:
    """취소 요청의 응답만으로 종료를 확정하지 않고 최신 상태를 다시 확인한다."""
    status = executions.read_status(execution_id)
    if cancel_requested and status.status not in TERMINAL | {"CANCELLING"}:
        executions.cancel_run(execution_id)
        status = executions.read_status(execution_id)
    return status
