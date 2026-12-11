"""DeepEval의 실제 지표와 가짜 모델/예산을 연결해 유료 호출 없이 검증한다."""

import json
from types import SimpleNamespace

import pytest

from support_program_evidence.integrations.faithfulness import evaluate_faithfulness, judge_fingerprint, judge_settings


class FakeBudget:
    def __init__(self):
        self.events = []

    async def authorize(self, sequence, model, max_output_tokens, *, operation_id, input_token_count):
        self.events.append(("authorize", sequence, operation_id, input_token_count))

    def record_usage_receipt(self, directory, sequence, model, max_output_tokens, status, body):
        self.events.append(("receipt", sequence))

    async def settle(self, sequence, usage, *, operation_id):
        self.events.append(("settle", sequence, operation_id, usage))
        if (not isinstance(usage, dict) or set(usage) != {"input_tokens", "output_tokens", "total_tokens"}
                or any(type(value) is not int or value < 0 for value in usage.values())
                or usage["input_tokens"] > 32768 or usage["output_tokens"] > 2000
                or usage["total_tokens"] != usage["input_tokens"] + usage["output_tokens"]):
            raise ValueError("invalid usage")


class FakeClient:
    def __init__(self, outputs, budget):
        self.outputs = iter(outputs)
        self.budget = budget
        self.responses = self
        self.input_tokens = self
        self.with_raw_response = self
        self.http_response = self
        self.status_code = 200
        self.prompts = []
        self.usage = {"input_tokens": 123, "output_tokens": 5, "total_tokens": 128}

    def count(self, **kwargs):
        self.body = {"object": "response.input_tokens", "input_tokens": 123}
        return self

    def create(self, **kwargs):
        assert self.budget.events[-1][0] == "authorize"
        self.prompts.append(kwargs["input"])
        self.answer = next(self.outputs)
        self.body = {"id": "resp_123", "status": "completed", "usage": self.usage}
        return self

    def json(self):
        return self.body

    def parse(self):
        return SimpleNamespace(output_text=json.dumps(self.answer, ensure_ascii=False))


def input_case():
    request = SimpleNamespace(question="신청할 수 있나요?", chunks=[SimpleNamespace(text="강원 기업만 신청 가능")])
    return [({"id": "case-1"}, request)], {"completed": True, "cases": [
        {"caseId": "case-1", "outcome": "success", "response": {"answer": "서울 기업도 신청할 수 있습니다."}},
    ]}


@pytest.mark.parametrize("in_memory", [False, True])
def test_approved_calls_are_counted_settled_and_recorded(tmp_path, in_memory):
    from pipelines.flows.support_program_evidence.memory_results import MemoryResults
    if in_memory:
        tmp_path = MemoryResults() / "capture"
    prepared, capture = input_case()
    budget = FakeBudget()
    client = FakeClient([{"truths": ["강원 기업만 신청 가능"]}, {"claims": ["서울 기업 신청 가능"]},
                         {"verdicts": [{"verdict": "no", "reason": "공고와 다릅니다."}]}], budget)
    result = evaluate_faithfulness(prepared, capture, tmp_path, budget, "test-model", client=client)
    assert [event[:3] for event in budget.events if event[0] == "authorize"] == [
        ("authorize", 1, "faithfulness:case-1:truths"),
        ("authorize", 2, "faithfulness:case-1:claims"),
        ("authorize", 3, "faithfulness:case-1:verdicts"),
    ]
    assert [event[0] for event in budget.events] == ["authorize", "receipt", "settle"] * 3
    assert result["cases"][0]["semanticFaithfulness"] == 0
    assert result["cases"][0]["semanticFaithfulnessReasons"] == ["공고와 다릅니다."]
    assert "Write every verdict reason in Korean." in client.prompts[2]
    assert result["faithfulnessJudgeSha256"] == judge_fingerprint(judge_settings("test-model"))
    assert json.loads((tmp_path / "capture.json").read_text(encoding="utf-8"))["faithfulnessCompleted"] is True


def test_no_claims_are_unmeasured_and_skip_the_verdict_call(tmp_path):
    prepared, capture = input_case()
    budget = FakeBudget()
    client = FakeClient([{"truths": ["강원 기업만 신청 가능"]}, {"claims": []}], budget)
    evaluate_faithfulness(prepared, capture, tmp_path, budget, "test-model", client=client)
    assert capture["cases"][0]["semanticFaithfulness"] is None
    assert len([event for event in budget.events if event[0] == "authorize"]) == 2


def test_claim_not_supported_by_evidence_is_not_treated_as_faithful(tmp_path):
    prepared, capture = input_case()
    budget = FakeBudget()
    client = FakeClient([{"truths": ["강원 기업만 신청 가능"]}, {"claims": ["지원금은 1천만 원입니다"]},
                         {"verdicts": [{"verdict": "borderline", "reason": "금액 근거가 없습니다."}]}], budget)
    evaluate_faithfulness(prepared, capture, tmp_path, budget, "test-model", client=client)
    assert capture["cases"][0]["semanticFaithfulness"] == 0


def test_judge_requires_a_budget_before_any_call(tmp_path):
    prepared, capture = input_case()
    with pytest.raises(ValueError, match="active budget"):
        evaluate_faithfulness(prepared, capture, tmp_path, None, "test-model")


def test_failed_model_call_does_not_invent_usage_or_completed_judgment(tmp_path):
    prepared, capture = input_case()
    budget = FakeBudget()
    client = FakeClient([], budget)
    with pytest.raises(StopIteration):
        evaluate_faithfulness(prepared, capture, tmp_path, budget, "test-model", client=client)
    assert [event[0] for event in budget.events] == ["authorize"]
    assert json.loads((tmp_path / "capture.json").read_text(encoding="utf-8"))["faithfulnessCompleted"] is False


def test_authorization_failure_stops_before_model_request(tmp_path):
    prepared, capture = input_case()

    class DeniedBudget(FakeBudget):
        async def authorize(self, *args, **kwargs):
            raise RuntimeError("budget denied")

    budget = DeniedBudget()
    client = FakeClient([], budget)
    with pytest.raises(RuntimeError, match="budget denied"):
        evaluate_faithfulness(prepared, capture, tmp_path, budget, "test-model", client=client)
    assert client.prompts == []
    assert capture["faithfulnessCompleted"] is False


def test_openai_sdk_requests_are_counted_authorized_and_settled_offline(tmp_path):
    import httpx2
    from openai import OpenAI

    prepared, capture = input_case()
    budget = FakeBudget()
    outputs = iter([{"truths": ["강원 기업만 신청 가능"]}, {"claims": ["서울 기업 신청 가능"]},
                    {"verdicts": [{"verdict": "no", "reason": "공고와 다릅니다."}]}])
    requests = []

    def handle(request):
        body = json.loads(request.content)
        requests.append((request.url.path, body))
        if request.url.path.endswith("/responses/input_tokens"):
            return httpx2.Response(200, json={"object": "response.input_tokens", "input_tokens": 123})
        assert budget.events[-1][0] == "authorize"
        assert body["store"] is False and body["max_output_tokens"] == 2000
        answer = json.dumps(next(outputs), ensure_ascii=False)
        return httpx2.Response(200, json={
            "id": "resp_test", "object": "response", "created_at": 0, "model": "test-model", "status": "completed",
            "output": [{"id": "msg", "type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "annotations": [], "text": answer}]}],
            "usage": {"input_tokens": 123, "output_tokens": 5, "total_tokens": 128,
                      "input_tokens_details": {"cached_tokens": 4},
                      "output_tokens_details": {"reasoning_tokens": 0}},
        })

    with OpenAI(api_key="offline", base_url="https://api.openai.com/v1", max_retries=0,
                http_client=httpx2.Client(transport=httpx2.MockTransport(handle))) as client:
        evaluate_faithfulness(prepared, capture, tmp_path, budget, "test-model", client=client)
    assert [path.rsplit("/", 1)[-1] for path, _ in requests] == ["input_tokens", "responses"] * 3
    assert len([event for event in budget.events if event[0] == "settle"]) == 3
    assert all(event[3] == {"input_tokens": 123, "output_tokens": 5, "total_tokens": 128}
               for event in budget.events if event[0] == "settle")


@pytest.mark.parametrize("usage", [
    None,
    {"input_tokens": 123, "output_tokens": 5},
    {"input_tokens": 123, "output_tokens": 5, "total_tokens": 129},
    {"input_tokens": True, "output_tokens": 5, "total_tokens": 6},
    {"input_tokens": 123, "output_tokens": 2001, "total_tokens": 2124},
])
def test_invalid_usage_stops_before_another_judge_call(tmp_path, usage):
    prepared, capture = input_case()
    budget = FakeBudget()
    client = FakeClient([{"truths": ["강원 기업만 신청 가능"]}], budget)
    client.usage = usage
    with pytest.raises(ValueError, match="invalid usage"):
        evaluate_faithfulness(prepared, capture, tmp_path, budget, "test-model", client=client)
    assert len(client.prompts) == 1
    assert [event[0] for event in budget.events] == ["authorize", "receipt", "settle"]
    assert capture["faithfulnessCompleted"] is False


def test_judgments_flow_from_existing_fixture_into_comparison(tmp_path):
    from pathlib import Path
    from support_program_evidence.evaluators.evaluate import load_fixture
    from support_program_evidence.reports.reporting import create_report, load_results

    here = Path(__file__).resolve().parents[1] / "datasets"
    fixture = here / "target-coverage-fixture.json"
    reference = here / "runs/target-coverage-20260907-v1/capture.json"
    capture = json.loads(reference.read_text(encoding="utf-8"))
    _, prepared, _ = load_fixture(fixture)
    budget = FakeBudget()
    outputs = [{"truths": ["공고 근거"]}, {"claims": ["검토할 답변"]},
               {"verdicts": [{"verdict": "no", "reason": "근거와 다릅니다."}]}] * len(prepared)
    output = tmp_path / "judged"
    evaluate_faithfulness(prepared, capture, output, budget, capture["model"], client=FakeClient(outputs, budget))
    current = load_results(fixture, output / "capture.json")
    before = load_results(fixture, reference)
    report = create_report(current, before, tmp_path)
    metric = next(item for item in report["metrics"] if item["key"] == "semanticFaithfulness")
    assert metric["candidate"] == 0 and metric["reference"] is None and metric["delta"] is None
    assert report["candidate_execution"]["faithfulness_judge_sha256"] == capture["faithfulnessJudgeSha256"]
    assert report["cases"][0]["candidate"]["semantic_faithfulness_reasons"] == ["근거와 다릅니다."]


def test_saved_answer_judgment_uses_new_reservation_sequences(tmp_path):
    prepared, capture = input_case()
    budget = FakeBudget()
    outputs = [{"truths": ["강원 기업만 신청 가능"]}, {"claims": ["서울 기업 신청 가능"]},
               {"verdicts": [{"verdict": "no", "reason": "공고와 다릅니다."}]}]
    evaluate_faithfulness(prepared, capture, tmp_path, budget, "test-model",
                          client=FakeClient(outputs, budget), sequence_base=0)
    assert [e[1] for e in budget.events if e[0] == "authorize"] == [0, 1, 2]
