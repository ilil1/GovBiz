"""질문 관련성의 판정·예산·출처 검증을 유료 API 없이 확인한다."""
import json
from types import SimpleNamespace

import pytest

from support_program_evidence.evaluators.answer_relevancy import (
    evaluate_answer_relevancy, judge_fingerprint, judge_settings,
)
from test_faithfulness import FakeBudget, FakeClient, input_case


@pytest.mark.parametrize("in_memory", [False, True])
def test_relevancy_uses_question_and_approved_two_calls(tmp_path, in_memory):
    from pipelines.orchestration.memory_results import MemoryResults
    if in_memory:
        tmp_path = MemoryResults() / "capture"
    prepared, capture = input_case()
    budget = FakeBudget()
    client = FakeClient([
        {"statements": ["서울 기업도 신청할 수 있습니다."]},
        {"verdicts": [{"verdict": "no", "reason": "질문과 관련이 없습니다."}]},
    ], budget)
    result = evaluate_answer_relevancy(prepared, capture, tmp_path, budget, "test-model", client=client)
    assert [e[:3] for e in budget.events if e[0] == "authorize"] == [
        ("authorize", 4, "answer_relevancy:case-1:statements"),
        ("authorize", 5, "answer_relevancy:case-1:verdicts"),
    ]
    assert [e[0] for e in budget.events] == ["authorize", "receipt", "settle"] * 2
    assert "서울 기업도 신청할 수 있습니다." in client.prompts[0]
    assert "신청할 수 있나요?" in client.prompts[1]
    assert "Write every verdict reason in Korean." in client.prompts[1]
    assert result["cases"][0]["semanticAnswerRelevancy"] == 0
    assert result["cases"][0]["semanticAnswerRelevancyReasons"] == ["질문과 관련이 없습니다."]
    assert result["answerRelevancyJudgeSha256"] == judge_fingerprint(judge_settings("test-model"))
    assert json.loads((tmp_path / "capture.json").read_text(encoding="utf-8"))["answerRelevancyCompleted"] is True


def test_no_statements_are_unmeasured_and_skip_verdict(tmp_path):
    prepared, capture = input_case()
    budget = FakeBudget()
    evaluate_answer_relevancy(prepared, capture, tmp_path, budget, "test-model", client=FakeClient([{"statements": []}], budget))
    assert capture["cases"][0]["semanticAnswerRelevancy"] is None
    assert len([e for e in budget.events if e[0] == "authorize"]) == 1


def test_multiple_cases_have_distinct_pinned_sequences(tmp_path):
    prepared, capture = input_case()
    prepared.append(({"id": "case-2"}, SimpleNamespace(question="지원금은?")))
    capture["cases"].append({"caseId": "case-2", "outcome": "success", "response": {"answer": "70만원입니다."}})
    budget = FakeBudget()
    outputs = [{"statements": ["지원 내용"]}, {"verdicts": [{"verdict": "yes"}]}] * 2
    evaluate_answer_relevancy(prepared, capture, tmp_path, budget, "test-model", client=FakeClient(outputs, budget))
    assert [e[:3] for e in budget.events if e[0] == "authorize"] == [
        ("authorize", 8, "answer_relevancy:case-1:statements"),
        ("authorize", 9, "answer_relevancy:case-1:verdicts"),
        ("authorize", 10, "answer_relevancy:case-2:statements"),
        ("authorize", 11, "answer_relevancy:case-2:verdicts"),
    ]


def test_missing_budget_or_failed_authorization_never_sends_model_request(tmp_path):
    prepared, capture = input_case()
    with pytest.raises(ValueError, match="active budget"):
        evaluate_answer_relevancy(prepared, capture, tmp_path, None, "test-model")

    class DeniedBudget(FakeBudget):
        async def authorize(self, *args, **kwargs):
            raise RuntimeError("budget denied")

    budget = DeniedBudget()
    client = FakeClient([], budget)
    with pytest.raises(RuntimeError, match="budget denied"):
        evaluate_answer_relevancy(prepared, capture, tmp_path, budget, "test-model", client=client)
    assert client.prompts == []
    assert capture["answerRelevancyCompleted"] is False


def test_incomplete_call_keeps_judgment_unfinished(tmp_path):
    prepared, capture = input_case()
    budget = FakeBudget()
    with pytest.raises(StopIteration):
        evaluate_answer_relevancy(prepared, capture, tmp_path, budget, "test-model", client=FakeClient([], budget))
    saved = json.loads((tmp_path / "capture.json").read_text(encoding="utf-8"))
    assert saved["answerRelevancyCompleted"] is False
    assert "semanticAnswerRelevancy" not in saved["cases"][0]


def test_openai_sdk_requests_are_counted_and_settled_offline(tmp_path):
    import httpx2
    from openai import OpenAI

    prepared, capture = input_case()
    budget = FakeBudget()
    outputs = iter([{"statements": ["서울 기업도 신청 가능"]},
                    {"verdicts": [{"verdict": "yes", "reason": "질문과 관련됩니다."}]}])
    requests = []

    def handle(request):
        body = json.loads(request.content)
        requests.append((request.url.path, body))
        if request.url.path.endswith("/responses/input_tokens"):
            return httpx2.Response(200, json={"object": "response.input_tokens", "input_tokens": 123})
        assert budget.events[-1][0] == "authorize"
        assert body["store"] is False and body["max_output_tokens"] == 2000
        return httpx2.Response(200, json={
            "id": "resp_test", "object": "response", "created_at": 0, "model": "test-model", "status": "completed",
            "output": [{"id": "msg", "type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "annotations": [], "text": json.dumps(next(outputs))}]}],
            "usage": {"input_tokens": 123, "output_tokens": 5, "total_tokens": 128,
                      "input_tokens_details": {"cached_tokens": 4}, "output_tokens_details": {"reasoning_tokens": 0}},
        })

    with OpenAI(api_key="offline", base_url="https://api.openai.com/v1", max_retries=0,
                http_client=httpx2.Client(transport=httpx2.MockTransport(handle))) as client:
        evaluate_answer_relevancy(prepared, capture, tmp_path, budget, "test-model", client=client)
    assert [path.rsplit("/", 1)[-1] for path, _ in requests] == ["input_tokens", "responses"] * 2
    assert capture["cases"][0]["semanticAnswerRelevancy"] == 1
    assert len([e for e in budget.events if e[0] == "settle"]) == 2


def test_report_accepts_verified_judgments_and_preserves_legacy_output(tmp_path):
    from pathlib import Path
    from support_program_evidence.evaluators.evaluate import load_fixture, report

    data = Path(__file__).resolve().parents[3] / "evaluation/answer-history"
    fixture, prepared, fixture_hash = load_fixture(data / "target-coverage-fixture.json")
    capture = json.loads((data / "runs/target-coverage-20260907-v1/capture.json").read_text(encoding="utf-8"))
    legacy = report(fixture, prepared, fixture_hash, capture)
    assert "semanticAnswerRelevancy" not in legacy
    budget = FakeBudget()
    outputs = [{"statements": ["검토할 답변"]},
               {"verdicts": [{"verdict": "no", "reason": "질문에 답하지 않습니다."}]}] * len(prepared)
    evaluate_answer_relevancy(prepared, capture, tmp_path, budget, capture["model"], client=FakeClient(outputs, budget))
    measured = report(fixture, prepared, fixture_hash, capture)
    assert measured["semanticAnswerRelevancy"] == 0
    assert measured["answerRelevancyMeasuredCount"] == len(prepared)
    assert measured["cases"][0]["semanticAnswerRelevancyReasons"] == ["질문에 답하지 않습니다."]
    capture["answerRelevancyJudgeSha256"] = "0" * 64
    with pytest.raises(ValueError, match="invalid answer relevancy judge provenance"):
        report(fixture, prepared, fixture_hash, capture)


def test_judge_sequences_follow_preceding_model_operations(tmp_path):
    prepared, capture = input_case()
    budget = FakeBudget()
    outputs = [{"statements": ["서울 기업"]}, {"verdicts": [{"verdict": "yes"}]}]
    evaluate_answer_relevancy(prepared, capture, tmp_path, budget, "test-model",
                              client=FakeClient(outputs, budget))
    assert [e[1] for e in budget.events if e[0] == "authorize"] == [4, 5]


def test_skipped_first_case_keeps_both_judges_aligned_with_ops_plan(tmp_path):
    from govbiz_evaluation_contracts.model_operations import model_operations
    from support_program_evidence.evaluators.faithfulness import evaluate_faithfulness

    prepared, capture = input_case()
    prepared.append(({"id": "case-2"}, prepared[0][1]))
    capture["cases"].append({**capture["cases"][0], "caseId": "case-2"})
    capture["cases"][0]["response"] = {"answer": ""}
    budget = FakeBudget()
    client = FakeClient([
        {"truths": ["강원 기업만 신청 가능"]},
        {"claims": ["서울 기업도 신청 가능"]},
        {"verdicts": [{"verdict": "no", "reason": "공고와 다릅니다."}]},
        {"statements": ["서울 기업도 신청 가능합니다."]},
        {"verdicts": [{"verdict": "yes"}]},
    ], budget)
    for judge in (evaluate_faithfulness, evaluate_answer_relevancy):
        judge(prepared, capture, tmp_path, budget, "test-model", client=client)
    plan = model_operations(["case-1", "case-2"], {
        "model": "test-model", "max_input_tokens": 32768, "max_output_tokens": 2000,
        "faithfulness_enabled": True, "answer_relevancy_enabled": True,
    })
    assert [(e[1], e[2]) for e in budget.events if e[0] == "authorize"] == [
        (index, plan[index]["id"]) for index in (5, 6, 7, 10, 11)
    ]
    for key in ("semanticFaithfulness", "semanticAnswerRelevancy"):
        assert capture["cases"][0][key] is None
        assert capture["cases"][1][key] is not None
