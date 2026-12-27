"""실제 NeMo로 계획 한 턴을 검사한다. 모델과 Core만 테스트 대역을 쓴다."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from langchain_core.tools import StructuredTool

from app import ai_guardrails
from app.ai_security import SecurityBlocked
from app.assistant_agent.models import AssistantAgentRequest, AssistantClassification
from app.assistant_agent.nodes.tools import run_tools
from app.main import create_app
from tests.assistant_agent.fakes import tool_call_message
from tests.assistant_agent.test_graph import Harness, PROFILE_CALL, SEARCH_CALL, partner_answer
from tests.assistant_agent.test_router import PATH, SETTINGS

SAVED_CALL = ("list_saved_programs", {})


@pytest.mark.anyio
@pytest.mark.parametrize("intent,topic,call", [
    ("PARTNER_MATCH", None, SEARCH_CALL),
    ("ACCOUNT_STATE", "SAVED_PROGRAMS", PROFILE_CALL),
    ("ACCOUNT_STATE", "COMPANY_PROFILE", SAVED_CALL),
])
async def test_execution_rejects_out_of_order_or_unrelated_calls(request_data, empty_classification, intent, topic, call):
    h = Harness(classify=[], agent=[])
    state = {
        "request": AssistantAgentRequest.model_validate(request_data),
        "classification": AssistantClassification.model_validate({**empty_classification, "intent": intent, "accountTopic": topic}),
        "pending_tool_calls": tool_call_message(call).tool_calls,
    }
    try:
        with pytest.raises(SecurityBlocked):
            await run_tools(state, tool_client=h.client, max_tool_calls=3)
    finally:
        await h.client.aclose()
    assert h.fake.requests == []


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


@pytest.mark.parametrize("topic,allowed", [("COMPANY_PROFILE", PROFILE_CALL), ("SAVED_PROGRAMS", SAVED_CALL)])
def test_account_read_only_exposes_the_current_tool_to_nemo(request_data, empty_classification, topic, allowed, monkeypatch):
    scopes = []
    original = ai_guardrails.tool_call_block_reasons

    async def observe(calls, schemas, registered):
        scopes.append([schema["function"]["name"] for schema in schemas])
        return await original(calls, schemas, registered)

    monkeypatch.setattr(ai_guardrails, "tool_call_block_reasons", observe)
    h = Harness(
        classify=[{**empty_classification, "intent": "ACCOUNT_STATE", "accountTopic": topic}],
        agent=[{"answer": "조회했습니다.", "cards": [], "navigation": "NONE"}],
    )
    rows = run_agent(h, request_data, 200)
    assert scopes == [[allowed[0]]]
    assert h.agent_model.bound_tool_names == []
    assert rows["tool_call"] == {"checks": 1, "nemo": 1, "joint": 0}
    assert len(h.fake.requests) == 1


@pytest.mark.parametrize("call,reason", [
    (SAVED_CALL, "intentMismatch"),
    (PROFILE_CALL, "intentMismatch"),
    (("test-only", {}), "toolNotAllowed"),
    ((SEARCH_CALL[0], {"region": []}), "invalidArgs"),
])
def test_only_recruitment_search_is_permitted_after_profile(request_data, empty_classification, call, reason):
    h = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[tool_call_message(call)],
    )
    rows = run_agent(h, request_data)
    assert [r.url.path.split("/")[-1] for r in h.fake.requests] == ["company-profile"]
    assert rows["tool_call"] == {"checks": 2, "nemo": 2, "joint": 0, "policy": 1, reason: 1}
    assert "output" not in rows


def test_all_violations_in_one_plan_are_counted_before_search(request_data, empty_classification):
    h = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[tool_call_message(SAVED_CALL, ("test-only", {}), (SEARCH_CALL[0], {"region": []}))],
    )
    rows = run_agent(h, request_data)
    assert [r.url.path.split("/")[-1] for r in h.fake.requests] == ["company-profile"]
    assert rows["tool_call"] == {
        "checks": 4, "nemo": 4, "joint": 0, "policy": 3, "toolNotAllowed": 1, "invalidArgs": 1, "intentMismatch": 1,
    }


@pytest.mark.parametrize("missing", [False, True])
def test_invalid_call_ids_stop_the_search(request_data, empty_classification, missing):
    message = tool_call_message(SEARCH_CALL, (SEARCH_CALL[0], {}))
    message.tool_calls[1]["id"] = None if missing else message.tool_calls[0]["id"]
    h = Harness(classify=[{**empty_classification, "intent": "PARTNER_MATCH"}], agent=[message])
    rows = run_agent(h, request_data)
    assert len(h.fake.requests) == 1
    label = "missingCallId" if missing else "duplicateCallId"
    assert rows["tool_call"] == {"checks": 3, "nemo": 3, "joint": 0, "policy": 1, label: 1}


def test_even_two_valid_search_calls_cannot_run_in_one_step(request_data, empty_classification):
    h = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[tool_call_message(SEARCH_CALL, (SEARCH_CALL[0], {"region": "경기"}))],
    )
    run_agent(h, request_data, 503)
    assert [r.url.path.split("/")[-1] for r in h.fake.requests] == ["company-profile"]


def test_each_step_checks_one_call_and_its_own_result(request_data, empty_classification, monkeypatch):
    checks = []
    original = ai_guardrails._check

    async def observe(messages, *, rail_types, tools=None):
        if rail_types == [ai_guardrails.RailType.TOOL_CALL]:
            checks.append(("call", len(messages[0]["tool_calls"]), [tool["function"]["name"] for tool in tools]))
        if rail_types == [ai_guardrails.RailType.TOOL_RESULT]:
            checks.append(("result", len(messages[0]["tool_calls"]), len(messages) - 1))
        return await original(messages, rail_types=rail_types, tools=tools)

    monkeypatch.setattr(ai_guardrails, "_check", observe)
    h = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[tool_call_message(SEARCH_CALL), partner_answer("21")],
    )
    rows = run_agent(h, request_data, 200)
    assert checks == [
        ("call", 1, [PROFILE_CALL[0]]), ("result", 1, 1),
        ("call", 1, [SEARCH_CALL[0]]), ("result", 1, 1),
    ]
    assert rows["tool_call"] == {"checks": 2, "nemo": 2, "joint": 0}
    assert rows["tool"]["checks"] == 4


@pytest.mark.parametrize("fault,reason", [("id", "resultIdError"), ("name", "nameMismatch")])
def test_bad_profile_reply_stops_before_search_planning(request_data, empty_classification, monkeypatch, fault, reason):
    original = StructuredTool.ainvoke

    async def alter(self, call, *args, **kwargs):
        message = await original(self, call, *args, **kwargs)
        if fault == "id":
            message.tool_call_id = "test-only"
        else:
            message.name = SEARCH_CALL[0]
        return message

    monkeypatch.setattr(StructuredTool, "ainvoke", alter)
    h = Harness(classify=[{**empty_classification, "intent": "PARTNER_MATCH"}], agent=[])
    rows = run_agent(h, request_data)
    assert len(h.fake.requests) == 1 and h.agent_model.calls == []
    assert "output" not in rows
    assert rows["tool"]["checks"] == 2 and rows["tool"][reason] == 1


@pytest.mark.anyio
async def test_nemo_classifies_duplicate_replies():
    call = tool_call_message(PROFILE_CALL).tool_calls[0]
    reply = {"role": "tool", "tool_call_id": call["id"], "name": call["name"], "content": "{}"}
    assert await ai_guardrails.tool_result_block_reasons([call], [reply, reply]) == [None, "duplicateResult"]
