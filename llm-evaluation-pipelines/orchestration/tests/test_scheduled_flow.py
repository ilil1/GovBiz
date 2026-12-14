"""T6는 이미 시작된 Prefect 실행에서 Ops 승인 후에만 평가한다."""

from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from pipelines.orchestration import flows


@pytest.mark.parametrize("status", ["SKIPPED", "BLOCKED", "SUBMITTED"])
def test_original_flow_id_and_approved_parameters(monkeypatch, status):
    plan, flow_id = str(uuid4()), str(uuid4())
    monkeypatch.setattr(flows, "flow_run", SimpleNamespace(id=flow_id))
    monkeypatch.setenv("LLMOPS_OPS_API_URL", "http://ops:8000")
    monkeypatch.setenv("LLMOPS_BUDGET_TOKEN", "x" * 36)
    parameters = dict(execution_mode="live", execution_spec={"version": 1}, request_id=str(uuid4()))
    response = Mock()
    response.json.return_value = {"status": status, "parameters": parameters}
    post = Mock(return_value=response)
    monkeypatch.setattr(flows.httpx, "post", post)
    monkeypatch.setattr(flows, "admit_schedule", flows.admit_schedule.fn)
    evaluate = Mock(return_value={"completed": True})
    monkeypatch.setattr(flows.evaluate_saved_capture, "fn", evaluate)
    result = flows.evaluate_scheduled_answer.fn(plan)
    assert post.call_args.args == (f"http://ops:8000/internal/llmops/schedules/{plan}/admit",)
    assert post.call_args.kwargs["json"] == {"flow_id": flow_id}
    assert not post.call_args.kwargs["follow_redirects"]
    if status == "SUBMITTED":
        evaluate.assert_called_once_with(**parameters)
        assert result == {"completed": True}
    else:
        evaluate.assert_not_called()
        assert result["status"] == status


@pytest.mark.parametrize("result", [{"status": "SUBMITTED"}, {"status": "unknown"},
                                    {"status": "SUBMITTED", "parameters": {"execution_mode": "replay"}}])
def test_incomplete_admission_never_starts_evaluation(monkeypatch, result):
    monkeypatch.setenv("LLMOPS_BUDGET_TOKEN", "x" * 36)
    mock = Mock()
    mock.return_value.json.return_value = result
    monkeypatch.setattr(flows.httpx, "post", mock)
    with pytest.raises(ValueError, match="admission"):
        flows.admit_schedule.fn(str(uuid4()), str(uuid4()))
