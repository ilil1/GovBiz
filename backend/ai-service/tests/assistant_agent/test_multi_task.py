"""복합 질문의 분류 계약, 작업별 권한, 합산 한도와 보안 통계. 외부 모델과 Core만 대체한다."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import ai_guardrails
from app.assistant_agent.models import AssistantClassification
from app.main import create_app
from tests.assistant_agent.fakes import SAVED_PROGRAMS, tool_call_message
from tests.assistant_agent.test_graph import Harness, SEARCH_CALL
from tests.assistant_agent.test_router import PATH, SETTINGS

SAVED = "SAVED_PROGRAMS"
PARTNER = "PARTNER_MATCH"
PROFILE = "COMPANY_PROFILE"


def multi(empty, *tasks):
    return {**empty, "intent": "MULTI_TASK", "tasks": list(tasks)}


def answer(*tasks):
    texts = {SAVED: "관심 공고가 두 건입니다.", PROFILE: "기업을 등록하셨습니다.", PARTNER: "서울에서 한 곳을 찾았습니다."}
    return {"answers": [{"task": task, "text": texts[task]} for task in tasks], "cards": []}


def send(harness, request_data, status=200):
    request_data["message"] = "내가 저장한 관심 공고를 확인하고 우리 회사와 협업할 기업도 찾아줘."
    try:
        with TestClient(create_app(settings=SETTINGS, assistant_agent_service=harness.service)) as client:
            response = client.post(PATH, json=request_data, headers={"X-GovBiz-AI-Review": "v1"})
    finally:
        asyncio.run(harness.client.aclose())
    assert response.status_code == status, response.text
    harness.assert_complete()
    header = response.headers["x-govbiz-ai-security"]
    assert not any(term in header for term in ("PBLN_", "task_", "우리 회사", "list_saved_programs"))
    assert len(header) <= 2048
    rows = json.loads(header)
    return response.json(), {(row["stage"], row.get("task")): row for row in rows}


@pytest.mark.parametrize("tasks", [[], [SAVED], [SAVED, SAVED], [PARTNER, "UNKNOWN"], [SAVED, "RECEIVED_PROPOSALS"]])
def test_invalid_multi_task_classification_is_rejected(empty_classification, tasks):
    with pytest.raises(ValidationError):
        AssistantClassification.model_validate(multi(empty_classification, *tasks))
    with pytest.raises(ValidationError):
        AssistantClassification.model_validate({**empty_classification, "intent": "PARTNER_MATCH", "tasks": [SAVED]})


def test_task_scopes_are_separate_and_only_validated_results_are_combined(request_data, empty_classification, monkeypatch):
    scopes = []
    original = ai_guardrails.tool_call_block_reasons

    async def observe(calls, schemas, registered):
        scopes.append([schema["function"]["name"] for schema in schemas])
        return await original(calls, schemas, registered)

    monkeypatch.setattr(ai_guardrails, "tool_call_block_reasons", observe)
    result = answer(PARTNER, SAVED)
    result["cards"] = [
        {"kind": "PROGRAM", "id": SAVED_PROGRAMS[0]["documentId"], "reason": "관심 공고입니다."},
        {"kind": "RECRUITMENT", "id": "21", "reason": "라벨링 분야 모집입니다."},
    ]
    h = Harness(classify=[multi(empty_classification, SAVED, PARTNER)], agent=[tool_call_message(SEARCH_CALL), result])
    body, rows = send(h, request_data)
    assert body["intent"] == "MULTI_TASK" and "tasks" not in body
    assert body["answer"] == "관심 공고 · 관심 공고가 두 건입니다.\n파트너 검색 · 서울에서 한 곳을 찾았습니다."
    assert [card["kind"] for card in body["cards"]] == ["PROGRAM", "RECRUITMENT"]
    assert scopes == [["list_saved_programs"], ["get_my_company_profile"], ["search_partner_recruitments"]]
    assert len(h.fake.requests) == 3 and h.agent_model.bound_tool_names == [scopes[-1]]
    search = h.agent_model.calls[0][-1].content
    assert "PBLN_" not in search and "companyProfile" in search
    assert json.loads(h.agent_model.calls[1][-1].content)["data"]["savedPrograms"]
    assert rows["tool_call", SAVED]["checks"] == 1 and rows["tool_call", PARTNER]["checks"] == 2
    assert rows["tool", SAVED]["checks"] == 2 and rows["tool", PARTNER]["checks"] == 4
    assert ("output", None) in rows


def test_tool_permitted_in_another_task_is_blocked_before_dispatch(request_data, empty_classification):
    h = Harness(classify=[multi(empty_classification, SAVED, PARTNER)], agent=[tool_call_message(("list_saved_programs", {}))])
    _, rows = send(h, request_data, 422)
    assert len(h.fake.requests) == 2
    assert rows["tool_call", PARTNER]["intentMismatch"] == 1
    assert "policy" not in rows["tool_call", SAVED]
    assert ("output", None) not in rows


@pytest.mark.anyio
@pytest.mark.parametrize("field", ["text", "reason"])
async def test_multi_partner_claim_is_rewritten_without_losing_saved_programs(request_data, empty_classification, field):
    first = answer(SAVED, PARTNER)
    first["cards"] = [{"kind": "RECRUITMENT", "id": "21", "reason": "라벨링 분야 모집입니다."}]
    target = first["answers"][1] if field == "text" else first["cards"][0]
    target[field] = "별도의 자격 확인은 필요 없어요."
    corrected = answer(SAVED, PARTNER)
    corrected["answers"][1]["text"] = "라벨링 역량이 맞습니다. 상세 참여 조건은 모집글에서 확인해 주세요."
    h = Harness(
        classify=[multi(empty_classification, SAVED, PARTNER)],
        agent=[tool_call_message(SEARCH_CALL), first, corrected],
    )
    response = await h.run(request_data)
    assert "관심 공고가 두 건" in response.answer
    assert corrected["answers"][1]["text"] in response.answer
    assert not response.cards
    assert len(h.fake.requests) == 3
    h.assert_complete()


@pytest.mark.anyio
async def test_share_profile_and_retry_missing_answer_without_repeating_reads(request_data, empty_classification):
    tasks = [PARTNER, PROFILE, SAVED]
    h = Harness(classify=[multi(empty_classification, *tasks)],
                agent=[tool_call_message(SEARCH_CALL), answer(SAVED), answer(*tasks)])
    body = await h.run(request_data)
    h.assert_complete()
    assert len(h.fake.requests) == len(body.tool_calls) == 3
    assert sum(item.name == "get_my_company_profile" for item in body.tool_calls) == 1
    assert body.answer.startswith("파트너 검색") and "내 기업 정보" in body.answer


@pytest.mark.anyio
async def test_combined_limit_is_not_reset_for_each_task(request_data, empty_classification):
    h = Harness(classify=[multi(empty_classification, SAVED, PARTNER)], agent=[answer(SAVED)], max_tool_calls=1)
    body = await h.run(request_data)
    h.assert_complete()
    assert len(h.fake.requests) == 1 and "호출 한도" in body.answer
    assert "관심 공고가 두 건" in body.answer


@pytest.mark.anyio
async def test_guest_never_reads_member_data_and_missing_company_only_skips_partner(request_data, empty_classification):
    request_data["session"]["hasCompany"] = request_data["principal"]["hasCompany"] = False
    h = Harness(classify=[multi(empty_classification, PARTNER, SAVED)], agent=[answer(SAVED)])
    body = await h.run(request_data)
    assert "기업을 등록" in body.answer and len(h.fake.requests) == 1
    request_data["principal"] = None
    request_data["session"]["authenticated"] = False
    h = Harness(classify=[multi(empty_classification, PARTNER, SAVED)], agent=[])
    assert (await h.run(request_data)).answer is None
    assert h.fake.requests == []


@pytest.mark.anyio
async def test_company_removed_since_login_does_not_start_partner_search(request_data, empty_classification, monkeypatch):
    from tests.assistant_agent.fakes import COMPANY_PROFILE

    monkeypatch.setitem(COMPANY_PROFILE, "registered", False)
    h = Harness(classify=[multi(empty_classification, SAVED, PARTNER)], agent=[answer(SAVED)])
    body = await h.run(request_data)
    h.assert_complete()
    assert "기업을 등록" in body.answer
    assert len(h.fake.requests) == 2 and h.agent_model.bound_tool_names == []


@pytest.mark.anyio
async def test_failed_read_does_not_suppress_independent_task(request_data, empty_classification):
    h = Harness(classify=[multi(empty_classification, PROFILE, SAVED)], agent=[answer(SAVED)])
    get = h.client.get

    async def partial(path, *args, **kwargs):
        if path == "/company-profile":
            raise RuntimeError("private")
        return await get(path, *args, **kwargs)

    h.client.get = partial
    result = await h.run(request_data)
    assert "조회에 실패" in result.answer and "두 건" in result.answer
    assert [item.ok for item in result.tool_calls] == [False, True]
