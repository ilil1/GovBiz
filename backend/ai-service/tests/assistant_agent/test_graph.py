import asyncio
import json
import logging
import re

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage, SystemMessage

from app.assistant_agent.errors import AssistantAgentError, AssistantAgentTimeoutError
from app.assistant_agent.graph import build_assistant_agent_graph
from app.assistant_agent.models import SCHEMA_VERSION, AssistantAgentRequest
from app.assistant_agent.nodes.verify import NO_COMPANY_ANSWER, TOOL_FAILURE_ANSWER
from app.assistant_agent.service import AssistantAgentService
from app.assistant_agent.tools import CoreToolClient
from app.main import create_app
from tests.assistant_agent.fakes import (
    COMPANY_PROFILE,
    HANG,
    FakeCoreTools,
    FakeRetriever,
    ScriptedChatModel,
    tool_call_message,
)
from tests.assistant_agent.test_router import PATH, SETTINGS

PROFILE_CALL = ("get_my_company_profile", {})
SEARCH_CALL = ("search_partner_recruitments", {"region": "서울", "seekingRole": "PARTICIPANT"})


def partner_answer(*ids: str, navigation: str = "PARTNERS") -> dict:
    return {
        "answer": "지역과 역할이 맞는 모집글을 찾았어요. 카드에서 상세를 확인해 보세요.",
        "cards": [{"kind": "RECRUITMENT", "id": identifier, "reason": "서울 참여기관 모집이고 라벨링 역량이 맞습니다."} for identifier in ids],
        "navigation": navigation,
    }


class Harness:
    def __init__(self, *, classify: list, agent: list, max_tool_calls: int = 3, timeout: float = 5, fake: FakeCoreTools | None = None, tracing=None) -> None:
        self.fake = fake or FakeCoreTools()
        self.classify_model = ScriptedChatModel(responses=classify)
        self.agent_model = ScriptedChatModel(responses=agent)
        self.client = CoreToolClient(base_url="http://core-service:8080", secret=self.fake.secret, timeout_seconds=1, transport=self.fake.transport())
        self.retriever = FakeRetriever()
        graph = build_assistant_agent_graph(
            classify_model=self.classify_model, agent_model=self.agent_model, tool_client=self.client, max_tool_calls=max_tool_calls,
            retriever=self.retriever, tracing=tracing,
        )
        self.service = AssistantAgentService(graph=graph, timeout_seconds=timeout, tracing=tracing)

    async def run(self, request_data: dict):
        try:
            return await self.service.answer(AssistantAgentRequest.model_validate(request_data))
        finally:
            await self.client.aclose()

    def assert_complete(self) -> None:
        self.classify_model.assert_complete()
        self.agent_model.assert_complete()


@pytest.mark.parametrize("valid", [True, False])
def test_tool_policy_and_redaction_are_counted_at_the_http_boundary(
    request_data, empty_classification, monkeypatch, valid,
):
    private = "sample@example.invalid"
    monkeypatch.setitem(COMPANY_PROFILE, "introduction", private)
    call = SEARCH_CALL if valid else ("search_partner_recruitments", {"region": []})
    harness = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[tool_call_message(call), partner_answer()] if valid else [tool_call_message(call)],
    )
    try:
        with TestClient(create_app(settings=SETTINGS, assistant_agent_service=harness.service)) as client:
            response = client.post(PATH, json=request_data)
    finally:
        asyncio.run(harness.client.aclose())
    header = response.headers["x-govbiz-ai-security"]
    rows = {row.pop("stage"): row for row in json.loads(header)}
    assert private not in header + response.text
    assert "document" not in rows
    if valid:
        assert response.status_code == 200
        assert rows["tool_call"] == {"checks": 2, "nemo": 2, "joint": 0}
        # 기업 정보와 모집글 본문을 각각 검사하고, 기업 정보에 포함된 이메일만 가린다.
        assert rows["tool"] == {"checks": 4, "nemo": 4, "presidio": 2, "joint": 2, "masked": 1, "email": 1}
        content = harness.agent_model.calls[0][1].content
        assert "[이메일]" in content and private not in content
    else:
        assert response.status_code == 422
        assert rows["tool_call"] == {"checks": 2, "nemo": 2, "joint": 0, "policy": 1, "invalidArgs": 1}
        assert rows["tool"]["checks"] == 2
        assert [r.url.path.split("/")[-1] for r in harness.fake.requests] == ["company-profile"]


@pytest.mark.parametrize("prefix", [(), (SEARCH_CALL,)])
def test_nemo_rejects_unregistered_tool_before_search(request_data, empty_classification, prefix):
    from app.ai_security import security_summary

    unknown = ("unregistered_example", {"query": "test-only-value"})
    harness = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[tool_call_message(*prefix, unknown)],
    )
    before = security_summary()
    try:
        with TestClient(create_app(settings=SETTINGS, assistant_agent_service=harness.service)) as client:
            response = client.post(PATH, json=request_data, headers={"X-GovBiz-AI-Review": "v1"})
    finally:
        asyncio.run(harness.client.aclose())

    assert response.status_code == 422
    harness.assert_complete()
    assert [r.url.path.split("/")[-1] for r in harness.fake.requests] == ["company-profile"]
    header = response.headers["x-govbiz-ai-security"]
    assert "x-govbiz-ai-review" in response.headers
    assert unknown[0] not in header and unknown[1]["query"] not in header
    rows = {row.pop("stage"): row for row in json.loads(header)}
    checked = len(prefix) + 2
    assert rows["tool_call"] == {"checks": checked, "nemo": checked, "joint": 0, "policy": 1, "toolNotAllowed": 1}
    assert rows["tool"]["checks"] == 2 and "output" not in rows
    after = security_summary()
    assert after["policy"] == before["policy"] + 1
    assert after["tool_call"] == before["tool_call"] + 1


@pytest.mark.anyio
async def test_partner_match_runs_profile_then_search_then_answers_with_verified_cards(request_data, empty_classification, caplog):
    harness = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[tool_call_message(SEARCH_CALL), partner_answer("21")],
    )
    with caplog.at_level(logging.INFO, logger="app.assistant_agent"):
        response = await harness.run(request_data)
    harness.assert_complete()

    assert response.intent == "PARTNER_MATCH"
    assert response.answer.startswith("지역과 역할이 맞는")
    assert [card.model_dump() for card in response.cards] == [{
        "kind": "RECRUITMENT", "id": "21", "title": "AI 실증 참여기관 구합니다", "subtitle": "서울AI 주식회사 · 서울 · 2026-09-20",
        "reason": "서울 참여기관 모집이고 라벨링 역량이 맞습니다.", "quote": None, "to": "/app/partners/detail?recruitmentId=21",
    }]
    assert response.navigation.model_dump() == {"label": "파트너 모집 열기", "to": "/app/partners"}
    assert [(call.name, call.ok) for call in response.tool_calls] == [("get_my_company_profile", True), ("search_partner_recruitments", True)]
    assert all(call.ms >= 0 for call in response.tool_calls)
    # Core는 공유 비밀과 계정 토큰이 붙은 요청만 받았다.
    assert [request.url.path.rsplit("/", 1)[1] for request in harness.fake.requests] == ["company-profile", "recruitments"]
    assert dict(harness.fake.requests[1].url.params) == {"accountId": "7", "region": "서울", "seekingRole": "PARTICIPANT"}
    assert harness.agent_model.bound_tool_names == [["search_partner_recruitments"]]
    search_plan = harness.agent_model.calls[0]
    assert [type(message) for message in search_plan] == [SystemMessage, HumanMessage]
    assert json.loads(search_plan[1].content)["companyProfile"]["companyName"] == "데이터브릿지 주식회사"
    # 답 모델은 도구 결과만 data로 받았다.
    answer_payload = json.loads(harness.agent_model.calls[1][1].content)
    assert answer_payload["step"] == "answer" and answer_payload["intent"] == "PARTNER_MATCH"
    assert [item["id"] for item in answer_payload["data"]["recruitments"]] == [21]
    assert answer_payload["data"]["companyProfile"]["registered"] is True
    # 어떤 모델 호출에도 토큰·계정 번호가 실리지 않았다.
    for call in harness.classify_model.calls + harness.agent_model.calls:
        for message in call:
            assert "7.1900000000.sig" not in str(message.content)
            assert "toolToken" not in str(message.content)
    record = next(record for record in caplog.records if record.name == "app.assistant_agent.service")
    assert re.fullmatch(
        r"assistant_agent_run outcome=completed intent=PARTNER_MATCH model_calls=3 tool_calls=2 tool_failures=0 "
        r"answer_attempts=1 input_tokens=500 output_tokens=50 observed_input_tokens=500 "
        r"observed_output_tokens=50 usage_unknown_calls=0 elapsed_ms=\d+ trace_id=[0-9a-f]{32}", record.getMessage(),
    )
    assert request_data["message"] not in record.getMessage()


@pytest.mark.anyio
@pytest.mark.parametrize("classification", [
    {"intent": "PRODUCT_HELP", "answer": "점수는 관련도입니다.", "citations": ["search-score-meaning"]},
    {"intent": "SEARCH", "searchQuery": "서울 제조업 R&D 지원"},
    {"intent": "OUT_OF_SCOPE", "answer": "세무 대행은 할 수 없어요."},
    {"intent": "UNCLEAR", "clarificationQuestion": "사용법인가요, 검색인가요?"},
    {"intent": "PROGRAM_QUESTION"},
    {"intent": "ACCOUNT_STATE", "accountTopic": "RECEIVED_PROPOSALS"},
])
async def test_intents_without_tools_finish_after_one_classification_call(request_data, empty_classification, classification):
    harness = Harness(classify=[{**empty_classification, **classification}], agent=[])
    response = await harness.run(request_data)
    harness.assert_complete()
    assert response.model_dump(by_alias=True) == {
        "schemaVersion": SCHEMA_VERSION, **empty_classification, **classification, "cards": [], "navigation": None, "toolCalls": [],
        "needsDocuments": False,
    }
    assert harness.fake.requests == []
    payload = json.loads(harness.classify_model.calls[0][1].content)
    assert payload["schemaVersion"] == SCHEMA_VERSION and payload["step"] == "classify"
    assert [entry["id"] for entry in payload["helpEntries"]] == ["search-score-meaning", "partner-write-requires-company"]


@pytest.mark.anyio
async def test_anonymous_tool_intent_returns_the_classification_only(request_data, empty_classification):
    request_data["principal"] = None
    request_data["session"] = {"authenticated": False, "hasCompany": False}
    harness = Harness(classify=[{**empty_classification, "intent": "PARTNER_MATCH"}], agent=[])
    response = await harness.run(request_data)
    harness.assert_complete()
    assert response.intent == "PARTNER_MATCH" and response.answer is None and response.cards == [] and response.tool_calls == []


@pytest.mark.anyio
async def test_partner_match_without_a_company_answers_deterministically(request_data, empty_classification):
    request_data["principal"]["hasCompany"] = False
    request_data["session"]["hasCompany"] = False
    harness = Harness(classify=[{**empty_classification, "intent": "PARTNER_MATCH"}], agent=[])
    response = await harness.run(request_data)
    harness.assert_complete()
    assert response.answer == NO_COMPANY_ANSWER
    assert response.navigation.to == "/app/profile"
    assert harness.fake.requests == []


@pytest.mark.anyio
async def test_account_state_uses_saved_programs_tool_and_program_cards(request_data, empty_classification):
    request_data["message"] = "관심 공고 마감 언제야?"
    harness = Harness(
        classify=[{**empty_classification, "intent": "ACCOUNT_STATE", "accountTopic": "SAVED_PROGRAMS"}],
        agent=[
            {"answer": "관심 공고 두 건 중 서울 AI 실증 지원사업이 9월 30일에 마감돼요.",
             "cards": [{"kind": "PROGRAM", "id": "BIZINFO:PBLN_000000000000001", "reason": "가장 빨리 마감됩니다."}], "navigation": "SAVED_PROGRAMS"},
        ],
    )
    response = await harness.run(request_data)
    harness.assert_complete()
    assert response.intent == "ACCOUNT_STATE" and response.account_topic == "SAVED_PROGRAMS"
    assert harness.agent_model.bound_tool_names == []
    assert response.cards[0].to == "/app/support-programs/detail?sourceCode=BIZINFO&sourceProgramId=PBLN_000000000000001"
    assert response.cards[0].subtitle == "서울경제진흥원 · 2026-09-30"
    assert response.navigation.to == "/app/saved-programs"


@pytest.mark.anyio
async def test_tool_failure_is_reported_and_the_answer_is_degraded_without_cards(request_data, empty_classification, caplog):
    fake = FakeCoreTools()
    fake.fail_with = 401
    harness = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[{"answer": "지금은 기업 정보를 확인하지 못했어요.", "cards": [], "navigation": "PARTNERS"}],
        fake=fake,
    )
    with caplog.at_level(logging.WARNING, logger="app.assistant_agent"):
        response = await harness.run(request_data)
    harness.assert_complete()
    assert [(call.name, call.ok) for call in response.tool_calls] == [("get_my_company_profile", False)]
    assert response.answer == "지금은 기업 정보를 확인하지 못했어요." and response.cards == []
    # 실패한 도구 뒤에는 다시 계획하지 않고 바로 답했다.
    assert len(harness.agent_model.calls) == 1
    assert json.loads(harness.agent_model.calls[0][1].content)["data"]["errors"] == ["get_my_company_profile"]
    warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert warnings == ["assistant_agent_tool_failed name=get_my_company_profile error_type=ToolCallError"]


@pytest.mark.anyio
@pytest.mark.parametrize(("field", "claim"), [
    ("answer", "모집글에는 별도의 업력 조건이 없어 확인할 부족한 조건은 없습니다."),
    ("answer", "추가 자격 확인이 필요하지 않습니다."),
    ("answer", "추가로 확인할 사항이 없어요."),
    ("answer", "별도로 확인해야 할 자격 요건은 없습니다."),
    ("reason", "참여 자격을 모두 충족합니다."),
    ("reason", "별도 확인 없이 바로 지원할 수 있습니다."),
], ids=["missing-age", "no-check", "no-details", "no-requirements", "eligible", "apply-directly"])
async def test_partner_rechecks_qualification_claims_without_repeating_search(
    request_data, empty_classification, field, claim,
):
    first = partner_answer("21")
    target = first if field == "answer" else first["cards"][0]
    target[field] = claim
    corrected = partner_answer("21")
    corrected["answer"] = "최소 업력 제한은 없습니다. 참여 자격은 모집글과 지원사업 공고에서 확인해 주세요."
    harness = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[tool_call_message(SEARCH_CALL), first, corrected],
    )
    response = await harness.run(request_data)
    assert response.answer == corrected["answer"]
    assert response.cards[0].reason == corrected["cards"][0]["reason"]
    assert len(harness.fake.requests) == 2
    harness.assert_complete()


@pytest.mark.anyio
async def test_partner_keeps_specific_matches_and_qualification_uncertainty(request_data, empty_classification):
    valid = partner_answer("21")
    valid["answer"] = "최소 업력은 무관합니다. 참여 자격을 모두 충족하는지는 공고에서 확인해 주세요."
    valid["cards"][0]["reason"] = "서울 지역과 라벨링 역량 조건을 모두 충족합니다."
    harness = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[tool_call_message(SEARCH_CALL), valid],
    )
    response = await harness.run(request_data)
    assert response.answer == valid["answer"]
    assert response.cards[0].reason == valid["cards"][0]["reason"]
    harness.assert_complete()


@pytest.mark.anyio
async def test_repeated_partner_claim_is_not_returned_as_cardless_text(request_data, empty_classification):
    unsafe = {**partner_answer(), "answer": "추가 확인이 필요 없습니다."}
    harness = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[tool_call_message(SEARCH_CALL), unsafe, unsafe],
    )
    with pytest.raises(AssistantAgentError):
        await harness.run(request_data)
    harness.assert_complete()


@pytest.mark.anyio
async def test_unknown_card_id_triggers_one_regeneration_then_degrades(request_data, empty_classification):
    harness = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[tool_call_message(SEARCH_CALL), partner_answer("999"), partner_answer("999", "21")],
    )
    response = await harness.run(request_data)
    harness.assert_complete()
    assert response.answer.startswith("지역과 역할이 맞는") and response.cards == []
    assert response.navigation.to == "/app/partners"
    assert len(harness.agent_model.calls) == 3


@pytest.mark.anyio
async def test_regeneration_succeeds_when_the_second_answer_is_valid(request_data, empty_classification):
    harness = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[tool_call_message(SEARCH_CALL), {"answer": "답", "cards": [], "navigation": "NOWHERE"}, partner_answer("21")],
    )
    response = await harness.run(request_data)
    harness.assert_complete()
    assert [card.id for card in response.cards] == ["21"]
    assert len(harness.agent_model.calls) == 3


@pytest.mark.anyio
async def test_unparsable_answer_twice_falls_back_to_the_failure_text(request_data, empty_classification):
    harness = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[tool_call_message(SEARCH_CALL), {"answer": "", "cards": [], "navigation": "NONE"}, {"nope": True}],
    )
    response = await harness.run(request_data)
    harness.assert_complete()
    assert response.answer == TOOL_FAILURE_ANSWER and response.cards == []
    assert response.navigation.to == "/app/partners"


@pytest.mark.anyio
async def test_repeated_search_is_not_executed_even_if_empty_args_are_omitted(request_data, empty_classification):
    search = ("search_partner_recruitments", {"region": "부산", "keyword": None})
    h = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[tool_call_message(search), tool_call_message((SEARCH_CALL[0], {"region": "부산"})), partner_answer()],
    )
    response = await h.run(request_data)
    h.assert_complete()
    assert [call.name for call in response.tool_calls] == [PROFILE_CALL[0], SEARCH_CALL[0]]
    assert len(h.fake.requests) == 2


@pytest.mark.anyio
async def test_tool_call_budget_stops_planning_and_answers_with_what_was_collected(request_data, empty_classification):
    harness = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}],
        agent=[{"answer": "기업 정보만 확인했어요. 파트너 모집 화면에서 직접 찾아보세요.", "cards": [], "navigation": "PARTNERS"}],
        max_tool_calls=1,
    )
    response = await harness.run(request_data)
    harness.assert_complete()
    assert [call.name for call in response.tool_calls] == ["get_my_company_profile"]
    assert len(harness.fake.requests) == 1
    # 상한에 닿으면 다시 계획하지 않고 바로 답한다.
    assert len(harness.agent_model.calls) == 1
    assert json.loads(harness.agent_model.calls[0][1].content)["data"]["searchPerformed"] is False


@pytest.mark.anyio
async def test_classification_citing_an_unknown_help_entry_is_an_error(request_data, empty_classification):
    harness = Harness(classify=[{**empty_classification, "intent": "PRODUCT_HELP", "answer": "답", "citations": ["private-entry"]}], agent=[])
    with pytest.raises(AssistantAgentError):
        await harness.run(request_data)


@pytest.mark.anyio
async def test_unparsable_classification_is_an_error(request_data):
    harness = Harness(classify=[{"intent": "PARTNER_MATCH"}], agent=[])
    with pytest.raises(AssistantAgentError):
        await harness.run(request_data)


@pytest.mark.anyio
async def test_overall_deadline_is_a_timeout_error(request_data, empty_classification):
    harness = Harness(classify=[{**empty_classification, "intent": "PARTNER_MATCH"}], agent=[HANG], timeout=0.05)
    with pytest.raises(AssistantAgentTimeoutError):
        await harness.run(request_data)


@pytest.mark.anyio
async def test_model_transport_errors_become_agent_errors(request_data):
    harness = Harness(classify=[RuntimeError("private upstream detail")], agent=[])
    with pytest.raises(AssistantAgentError) as info:
        await harness.run(request_data)
    assert "private" not in str(info.value)


@pytest.mark.anyio
@pytest.mark.parametrize("limit,expected", [(2, 1), (3, 2), (6, 2)])
async def test_single_partner_relaxes_one_filter_only_after_empty_search(request_data, empty_classification, limit, expected):
    request_data["message"] = "부산에서 협업할 파트너를 찾아줘."
    first = ("search_partner_recruitments", {"region": "부산", "seekingRole": "PARTICIPANT"})
    retry = ("search_partner_recruitments", {"seekingRole": "PARTICIPANT"})
    plans = [tool_call_message(first), tool_call_message(retry)][:expected]
    h = Harness(
        classify=[{**empty_classification, "intent": "PARTNER_MATCH"}], max_tool_calls=limit,
        agent=[*plans, partner_answer("21") if expected == 2 else partner_answer()],
    )
    result = await h.run(request_data)
    h.assert_complete()
    assert [call.name for call in result.tool_calls] == [PROFILE_CALL[0]] + [SEARCH_CALL[0]] * expected
    assert h.agent_model.bound_tool_names == [[SEARCH_CALL[0]]] * expected
    assert "부산" == h.fake.requests[1].url.params["region"]
    if expected == 2:
        assert json.loads(h.agent_model.calls[1][1].content)["previousSearch"] == first[1]
        assert "region" not in h.fake.requests[2].url.params
        assert [card.id for card in result.cards] == ["21"]


@pytest.mark.anyio
async def test_single_partner_skips_unregistered_company_after_login(request_data, empty_classification, monkeypatch):
    monkeypatch.setitem(COMPANY_PROFILE, "registered", False)
    h = Harness(classify=[{**empty_classification, "intent": "PARTNER_MATCH"}], agent=[
        {"answer": "기업을 등록해 주세요.", "cards": [], "navigation": "PROFILE"},
    ])
    result = await h.run(request_data)
    assert [c.name for c in result.tool_calls] == [PROFILE_CALL[0]]
    assert result.navigation.to == "/app/profile"
    assert h.agent_model.bound_tool_names == []
