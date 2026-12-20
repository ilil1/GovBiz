"""실제 NeMo로 계획 한 턴을 검사한다. 모델과 Core만 테스트 대역을 쓴다."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from langchain_core.tools import StructuredTool

from app import ai_guardrails
from app.main import create_app
from tests.assistant_agent.fakes import tool_call_message
from tests.assistant_agent.test_graph import Harness, PROFILE_CALL, READY, SEARCH_CALL, partner_answer
from tests.assistant_agent.test_router import PATH, SETTINGS

SAVED_CALL = ("list_saved_programs", {})


def run_agent(harness, request_data, expected_status=422):
    try:
        with TestClient(create_app(settings=SETTINGS, assistant_agent_service=harness.service)) as client:
            response = client.post(PATH, json=request_data, headers={"X-GovBiz-AI-Review": "v1"})
    finally:
        asyncio.run(harness.client.aclose())
    harness.assert_complete()
    assert response.status_code == expected_status
    if expected_status == 422:
        assert "x-govbiz-ai-review" in response.headers
    header = response.headers["x-govbiz-ai-security"]
    assert all(word not in header for word in ("call_", "test-only", "search_partner", "get_my_company"))
    return {row.pop("stage"): row for row in json.loads(header)}


@pytest.mark.parametrize("topic,allowed,other", [
    ("COMPANY_PROFILE", PROFILE_CALL, SEARCH_CALL),
    ("SAVED_PROGRAMS", SAVED_CALL, PROFILE_CALL),
])
def test_model_and_rails_share_the_account_scope(request_data, empty_classification, topic, allowed, other):
    harness = Harness(
        classify=[{**empty_classification, "intent": "ACCOUNT_STATE", "accountTopic": topic}],
        agent=[tool_call_message(allowed, other)],
    )
    rows = run_agent(harness, request_data)
    assert harness.agent_model.bound_tool_names == [[allowed[0]]]
    assert harness.fake.requests == []
    assert rows["tool_call"] == {"checks": 2, "nemo": 2, "joint": 0, "policy": 1, "intentMismatch": 1}
    assert "tool" not in rows and "output" not in rows


def test_all_violations_in_one_plan_are_counted_before_execution(request_data, empty_classification):
    harness = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[tool_call_message(SAVED_CALL, ("test-only", {}), (SEARCH_CALL[0], {"region": []}))],
    )
    rows = run_agent(harness, request_data)
    assert harness.fake.requests == []
    assert rows["tool_call"] == {
        "checks": 3, "nemo": 3, "joint": 0, "policy": 3, "toolNotAllowed": 1, "invalidArgs": 1, "intentMismatch": 1,
    }


@pytest.mark.parametrize("missing", [False, True])
def test_invalid_call_ids_stop_the_batch_before_core(request_data, empty_classification, missing):
    message = tool_call_message(PROFILE_CALL, SEARCH_CALL)
    message.tool_calls[1]["id"] = None if missing else message.tool_calls[0]["id"]
    harness = Harness(classify=[{**empty_classification, "intent": "PARTNER_MATCH"}], agent=[message])
    rows = run_agent(harness, request_data)
    assert harness.fake.requests == []
    label = "missingCallId" if missing else "duplicateCallId"
    assert rows["tool_call"] == {"checks": 2, "nemo": 2, "joint": 0, "policy": 1, label: 1}


def test_parallel_calls_and_results_each_use_one_nemo_check(request_data, empty_classification, monkeypatch):
    checks = []
    original = ai_guardrails._check

    async def observe(messages, *, rail_types, tools=None):
        if rail_types == [ai_guardrails.RailType.TOOL_CALL]:
            checks.append(("call", len(messages[0]["tool_calls"]), [tool["function"]["name"] for tool in tools]))
        if rail_types == [ai_guardrails.RailType.TOOL_RESULT]:
            checks.append(("result", len(messages[0]["tool_calls"]), len(messages) - 1))
        return await original(messages, rail_types=rail_types, tools=tools)

    monkeypatch.setattr(ai_guardrails, "_check", observe)
    harness = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[tool_call_message(PROFILE_CALL, SEARCH_CALL), READY, partner_answer("21")],
    )
    rows = run_agent(harness, request_data, 200)
    assert checks == [("call", 2, [PROFILE_CALL[0], SEARCH_CALL[0]]), ("result", 2, 2)]
    assert rows["tool_call"] == {"checks": 2, "nemo": 2, "joint": 0}
    assert rows["tool"]["checks"] == 4  # 결과 내용 2건 + 호출 연결 2건


@pytest.mark.parametrize("fault,counts", [
    ("duplicate", {"duplicateResult": 1}),
    ("mismatch", {"resultIdError": 1, "nameMismatch": 1}),
])
def test_bad_replies_never_reach_another_model_call(request_data, empty_classification, monkeypatch, fault, counts):
    plan = tool_call_message(PROFILE_CALL, SEARCH_CALL)
    original = StructuredTool.ainvoke

    async def alter(self, call, *args, **kwargs):
        message = await original(self, call, *args, **kwargs)
        if fault == "duplicate":
            message.tool_call_id = plan.tool_calls[0]["id"]
        elif self.name == PROFILE_CALL[0]:
            message.tool_call_id = "test-only"
        else:
            message.name = PROFILE_CALL[0]
        return message

    monkeypatch.setattr(StructuredTool, "ainvoke", alter)
    harness = Harness(classify=[{**empty_classification, "intent": "PARTNER_MATCH"}], agent=[plan])
    rows = run_agent(harness, request_data)
    assert len(harness.fake.requests) == 2
    assert len(harness.agent_model.calls) == 1
    assert "output" not in rows
    assert rows["tool"]["checks"] == 4
    assert rows["tool"]["policy"] == sum(counts.values())
    for key, value in counts.items():
        assert rows["tool"][key] == value
