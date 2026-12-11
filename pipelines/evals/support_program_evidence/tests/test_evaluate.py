"""평가 도구 자체의 테스트. 네트워크와 실제 모델을 사용하지 않는다."""

import asyncio
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
from uuid import uuid4

import httpx2
import pytest


HERE = Path(__file__).resolve().parents[4] / "pipelines/evals/support_program_evidence/datasets"
ENGINE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("evidence_evaluate", ENGINE / "evaluators" / "evaluate.py")
evaluate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluate)


@pytest.fixture
def loaded():
    return evaluate.load_fixture(HERE / "fixture.json")


def capture_for(loaded):
    _, prepared, fixture_hash = loaded
    return {
        "schemaVersion": "support-program-evidence-capture-v1",
        "fixtureSha256": fixture_hash,
        "promptSha256": "a" * 64,
        "runnerSha256": "b" * 64,
        "model": "recorded-model-not-current-default",
        "modelTimeoutSeconds": 25, "runTimeoutSeconds": 30,
        "completed": True,
        "cases": [{
            "caseId": case["id"], "requestSha256": evaluate.request_digest(request),
            "outcome": "success", "response": {
                "answer": "테스트용 고정 응답으로 실제 모델 출력이 아닙니다.",
                "answerStatus": case["expectedStatus"],
                "citationChunkIds": [request.chunks[order].id for order in case["expectedCitationOrders"]],
            },
        } for case, request in prepared],
    }


def test_default_reports_no_measurement(loaded):
    result = evaluate.report(*loaded)
    assert result["documentCount"] == 3
    assert result["caseCount"] == result["maxApiCallsOnExecute"] == 12
    assert not result["measured"] and not result["completed"]
    assert result["referenceSource"] == "ai-authored"
    assert result["statusAccuracy"] is result["semanticFaithfulness"] is None


def test_correct_citation_ids_do_not_prove_true_answer(loaded):
    capture = capture_for(loaded)
    capture["cases"][0]["response"]["answer"] = "서울 밖의 개인사업자도 신청 가능합니다."
    result = evaluate.report(*loaded, capture)
    assert result["statusAccuracy"] == result["referenceCitationRecall"] == 1
    assert result["semanticFaithfulness"] is None
    assert result["semanticReviewRequired"]
    assert result["execution"]["model"] == "recorded-model-not-current-default"


@pytest.mark.parametrize("mutation", [
    lambda f: f.update(dataType="real"),
    lambda f: f.update(referenceSource="human"),
    lambda f: f["cases"].append(deepcopy(f["cases"][0])),
    lambda f: f["cases"][1].update(id="E01"),
    lambda f: f["cases"][0].update(documentId=[]),
    lambda f: f["cases"][0].update(question=" "),
    lambda f: f["cases"][0].update(expectedStatus=[]),
    lambda f: f["cases"][0].update(expectedCitationOrders=[]),
    lambda f: f["cases"][0].update(expectedCitationOrders=[99]),
    lambda f: f["cases"][0].update(expectedCitationOrders=[0, 0]),
    lambda f: f["cases"][0].update(forbiddenClaims=[]),
    lambda f: f["documents"][0]["chunks"][0].update(order=True),
    lambda f: f["documents"][0]["chunks"][0].update(text="\x00"),
    lambda f: f["documents"][0].update(id="not-canonical"),
])
def test_rejects_invalid_fixture(loaded, tmp_path, mutation):
    fixture = deepcopy(loaded[0])
    mutation(fixture)
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(fixture), encoding="utf-8")
    with pytest.raises(ValueError):
        evaluate.load_fixture(path)


@pytest.mark.parametrize("mutation", [
    lambda c: c.update(fixtureSha256="0" * 64),
    lambda c: c.pop("model"),
    lambda c: c.update(promptSha256="invalid"),
    lambda c: c.update(runTimeoutSeconds=float("nan")),
    lambda c: c["cases"][0].update(caseId="E02"),
    lambda c: c["cases"][0].update(requestSha256="0" * 64),
    lambda c: c["cases"][0]["response"].update(citationChunkIds=["0" * 64]),
    lambda c: c["cases"][0]["response"].update(answerStatus="INSUFFICIENT_EVIDENCE"),
    lambda c: c["cases"].pop(),
    lambda c: c["cases"][0].update(outcome="error"),
    lambda c: c.update(completed=False),
])
def test_rejects_invalid_capture(loaded, mutation):
    capture = capture_for(loaded)
    mutation(capture)
    with pytest.raises(ValueError):
        evaluate.report(*loaded, capture)


def test_incomplete_run_does_not_publish_partial_accuracy(loaded):
    capture = capture_for(loaded)
    capture["completed"] = False
    capture["cases"] = capture["cases"][:2]
    capture["cases"][-1].update(outcome="error")
    result = evaluate.report(*loaded, capture)
    assert result["observedCaseCount"] == 2
    assert result["measured"] and not result["completed"]
    assert result["statusAccuracy"] is result["referenceCitationRecall"] is None


def test_single_case_capture_is_reproducible_without_claiming_full_coverage(loaded):
    capture = capture_for(loaded)
    capture["caseIds"] = ["E01"]
    capture["cases"] = capture["cases"][:1]
    result = evaluate.report(*loaded, capture)
    assert result["caseCount"] == 1 and result["fixtureCaseCount"] == 12
    assert result["selectedCaseIds"] == ["E01"]
    assert result["completed"]
    with pytest.raises(ValueError):
        evaluate.select_cases(loaded[1], ["not-a-case"])


def test_cli_default_never_executes_or_writes(loaded, monkeypatch, capsys):
    def forbidden(*args):
        pytest.fail("default mode must not execute")
    monkeypatch.setattr(evaluate, "execute", forbidden)
    monkeypatch.setattr(evaluate.sys, "argv", ["evaluate.py"])
    assert evaluate.main() == 0
    assert not json.loads(capsys.readouterr().out)["measured"]


def test_saved_capture_cli_reads_utf8_with_a_legacy_locale(loaded, tmp_path, monkeypatch, capsys):
    capture = capture_for(loaded)
    capture["cases"][0]["response"]["answer"] = "지원 대상 확인 🔎"
    path = tmp_path / "capture.json"
    path.write_bytes(json.dumps(capture, ensure_ascii=False).encode("utf-8"))
    original_read = Path.read_text

    def read_with_legacy_default(path, encoding=None, **kwargs):
        return original_read(path, encoding=encoding or "cp949", **kwargs)

    def forbidden(*args):
        pytest.fail("saved capture verification must not execute model calls")

    monkeypatch.setattr(Path, "read_text", read_with_legacy_default)
    monkeypatch.setattr(evaluate, "execute", forbidden)
    monkeypatch.setattr(evaluate.sys, "argv", ["evaluate.py", "--capture", str(path)])

    assert evaluate.main() == 0
    assert json.loads(capsys.readouterr().out)["completed"]


@pytest.mark.parametrize("in_memory", [False, True])
@pytest.mark.parametrize("tracing_enabled", [False, True])
@pytest.mark.parametrize("status,category", [
    (200, None), (429, "unknown"), ("invalid-citation", "unknown_citation"),
    ("invalid-json", "invalid_json"), ("invalid-contract", "invalid_answer_contract"),
    ("incomplete", "incomplete_response"), ("refusal", "model_refusal"),
    ("invalid-json-unknown-metadata", "invalid_json"),
])
def test_execute_uses_production_agent_with_mock_http_only(
    loaded, tmp_path, monkeypatch, status, category, tracing_enabled, in_memory,
):
    monkeypatch.setenv("LANGFUSE_ENABLED", str(tracing_enabled).lower())
    if tracing_enabled:
        from langfuse import Langfuse
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        from govbiz_ai_runtime import tracing as tracing_module

        exporter = InMemorySpanExporter()
        monkeypatch.setattr(tracing_module, "Langfuse", lambda **kwargs: Langfuse(**kwargs, span_exporter=exporter))
        monkeypatch.setenv("LANGFUSE_BASE_URL", "http://localhost:13000")
        monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-" + uuid4().hex)
        monkeypatch.setenv("LANGFUSE_SECRET_KEY", "private-trace-test-key")
    clients = []
    requests = []
    count_requests = []
    fake_capture = capture_for(loaded)
    fake_capture["cases"][0]["response"]["answer"] = "지원 대상 확인 🔎"
    real_client = httpx2.AsyncClient
    original_write = Path.write_text

    def write_with_legacy_default(path, text, encoding=None, **kwargs):
        return original_write(path, text, encoding=encoding or "cp949", **kwargs)

    monkeypatch.setattr(Path, "write_text", write_with_legacy_default)

    def handler(request):
        if str(request.url).endswith("/responses/input_tokens"):
            count_requests.append(json.loads(request.content))
            return httpx2.Response(200, json={"object": "response.input_tokens", "input_tokens": 100})
        assert str(request.url) == "https://api.openai.com/v1/responses"
        body = json.loads(request.content)
        assert body["store"] is False
        assert body["model"] == evaluate.DEFAULT_OPENAI_MODEL
        assert body["max_output_tokens"] == 2000
        assert not body.get("tools")
        output = fake_capture["cases"][len(requests)]["response"]
        output.pop("citationChunkIds")
        output["citationChunkIndexes"] = loaded[1][len(requests)][0]["expectedCitationOrders"]
        requests.append(body)
        if status == 429:
            return httpx2.Response(status, json={"error": {"message": "SECRET-MUST-NOT-PERSIST", "type": "rate_limit_error"}})
        if status == "invalid-citation":
            output["citationChunkIndexes"] = [4]
        if status == "invalid-contract":
            output["citationChunkIndexes"] = []
        output_text = "not-json" if status in ("invalid-json", "invalid-json-unknown-metadata") else json.dumps(output)
        response_body = {
            "id": "resp_test", "created_at": 0, "object": "response",
            "model": evaluate.DEFAULT_OPENAI_MODEL, "status": "completed",
            "error": None, "incomplete_details": None,
            "output": [{"id": "msg_test", "type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "annotations": [], "text": output_text}]}],
            "parallel_tool_calls": False, "tool_choice": "none", "tools": [],
            "usage": {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
        }
        if status == "incomplete":
            response_body.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})
            response_body["output"][0]["content"][0]["text"] = "{"
        if status == "refusal":
            response_body["output"][0]["content"] = [{"type": "refusal", "refusal": "SECRET-MUST-NOT-PERSIST"}]
        if status == "invalid-json-unknown-metadata":
            response_body.update(status="SECRET-MUST-NOT-PERSIST",
                                 incomplete_details={"reason": "SECRET-MUST-NOT-PERSIST"})
        return httpx2.Response(200, json=response_body)

    class MockClient(real_client):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx2.MockTransport(handler), **kwargs)
            clients.append(self)

    monkeypatch.setattr(httpx2, "AsyncClient", MockClient)
    monkeypatch.setenv("OPENAI_API_KEY", "fake-key-never-sent")
    from pipelines.flows.support_program_evidence.memory_results import MemoryResults
    output = MemoryResults() / "new-run" if in_memory else tmp_path / "new-run"
    capture = asyncio.run(evaluate.execute(loaded[1], loaded[2], output))
    assert clients and all(client.is_closed for client in clients)
    assert len(requests) == (12 if status == 200 else 1)
    assert len(count_requests) == capture["inputTokenCountRequests"] == len(requests)
    for counted, generated in zip(count_requests, requests):
        assert counted == {key: value for key, value in generated.items()
                           if key in {"model", "input", "instructions", "text", "reasoning"}}
    assert capture["completed"] == (status == 200)
    assert len(capture["apiResponses"]) == len(requests)
    assert capture["modelApiCalls"] == len(requests)
    assert capture["maxModelCalls"] == len(loaded[1])
    assert capture["apiResponses"][0]["usage"] == (
        {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150} if status != 429 else None
    )
    if status == "invalid-citation":
        assert json.loads(capture["apiResponses"][0]["outputTexts"][0])["citationChunkIndexes"] == [4]
        assert "causeType" not in capture["cases"][0]
    if category is not None:
        assert capture["cases"][0]["diagnosticCategory"] == category
    else:
        assert "diagnosticCategory" not in capture["cases"][0]
    observation = capture["apiResponses"][0]
    assert observation["hasRefusal"] == (status == "refusal")
    assert observation["incompleteReason"] == ("max_output_tokens" if status == "incomplete" else None)
    assert observation["responseStatus"] == (
        None if status in (429, "invalid-json-unknown-metadata") else
        "incomplete" if status == "incomplete" else "completed"
    )
    if status in ("invalid-json", "invalid-contract"):
        assert isinstance(capture["cases"][0].get("causeType"), str)
    saved = (output / "capture.json").read_text(encoding="utf-8")
    assert "SECRET-MUST-NOT-PERSIST" not in saved and "fake-key" not in saved
    if status == 200:
        assert "지원 대상 확인 🔎" in saved
    assert evaluate.report(*loaded, capture)["completed"] == (status == 200)
    for index, record in enumerate(capture["cases"]):
        assert record["apiResponseIndexes"] == [index]
        assert ("traceId" in record) is tracing_enabled
    if tracing_enabled:
        spans = exporter.get_finished_spans()
        count_per_case = 4 if status == 200 else 2 if status == 429 else 3
        assert len(spans) == count_per_case * len(capture["cases"])
        roots = {format(span.context.trace_id, "032x"): span for span in spans if span.name == "evidence.answer"}
        models = {format(span.context.trace_id, "032x"): span for span in spans if span.name == "evidence.model"}
        assert len(roots) == len(capture["cases"])
        for record in capture["cases"]:
            root = roots[record["traceId"]]
            assert models[record["traceId"]].parent.span_id == root.context.span_id
            assert models[record["traceId"]].attributes["langfuse.observation.metadata.usage_reported"] is (status != 429)
            validations = [span for span in spans if span.context.trace_id == root.context.trace_id
                           and span.name.startswith("evidence.validate_")]
            expected_validations = {"evidence.validate_selection", "evidence.validate_response"} if status == 200 else (
                set() if status == 429 else {"evidence.validate_selection"}
            )
            assert {span.name for span in validations} == expected_validations
            assert all(span.parent.span_id == root.context.span_id for span in validations)
            assert all((span.attributes.get("langfuse.observation.level") == "ERROR") == (status != 200) for span in validations)
            assert root.attributes["langfuse.observation.metadata.outcome"] == (
                "completed" if record["outcome"] == "success" else "failed"
            )
        exported = json.dumps([span.to_json() for span in spans], ensure_ascii=False)
        private_values = ["private-trace-test-key", "fake-key-never-sent", "SECRET-MUST-NOT-PERSIST", "지원 대상 확인 🔎"]
        for _, request in loaded[1]:
            private_values.extend([request.question, *(chunk.text for chunk in request.chunks)])
        assert all(private not in exported for private in private_values)
        assert all(not span.events for span in spans)


def test_diagnosis_does_not_invent_unknown_or_historical_causes(loaded):
    request = loaded[1][0][1]
    assert evaluate.diagnose_response({"httpStatus": 200}, request) == "unknown"
    assert evaluate.diagnose_response({"outputTexts": []}, request) == "unknown"
    assert evaluate.diagnose_response({"outputTexts": ["{", "}"]}, request) == "unknown"
    assert evaluate.diagnose_response({"outputTexts": ["{"], "outputTextTruncated": True}, request) == "unknown"
    valid = capture_for(loaded)["cases"][0]["response"]
    assert evaluate.diagnose_response({"outputTexts": [json.dumps(valid)]}, request) == "unknown"


def test_execute_requires_explicit_key_and_new_directory(loaded, tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ValueError):
        asyncio.run(evaluate.execute(loaded[1], loaded[2], tmp_path / "absent"))
    assert not (tmp_path / "absent").exists()
    monkeypatch.setenv("OPENAI_API_KEY", "not-used")
    with pytest.raises(FileExistsError):
        asyncio.run(evaluate.execute(loaded[1], loaded[2], tmp_path))


@pytest.mark.parametrize("failure", ["partial-write", "replace"])
def test_capture_write_failure_preserves_previous_record_and_closes_client(loaded, tmp_path, monkeypatch, failure):
    import govbiz_ai_runtime.support_program_evidence.answer_service as answer_module
    import openai

    class FakeClient:
        closed = False

        def __init__(self):
            from types import SimpleNamespace
            self.chat = SimpleNamespace(completions=object())

        async def close(self):
            self.closed = True

    class FakeService:
        def __init__(self, agent, tracing=None):
            pass

        async def answer(self, request):
            return evaluate.SupportProgramEvidenceAnswerResponse(
                answer="파일 기록 실패 검증용 응답", answerStatus="ANSWERED",
                citationChunkIds=[request.chunks[0].id],
            )

    client = FakeClient()
    monkeypatch.setenv("OPENAI_API_KEY", "offline-no-api-key")
    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kwargs: client)
    monkeypatch.setattr(httpx2, "AsyncClient", lambda **kwargs: object())
    monkeypatch.setattr(answer_module, "SupportProgramEvidenceAnswerService", FakeService)
    original_write, original_replace = Path.write_text, Path.replace
    writes, replacements = [], []

    def write(path, text, **kwargs):
        writes.append(text)
        if failure == "partial-write" and len(writes) >= 2:
            original_write(path, text[:20], **kwargs)
            raise OSError("simulated partial disk write")
        return original_write(path, text, **kwargs)

    def replace(path, target):
        replacements.append(target)
        if failure == "replace" and len(replacements) >= 2:
            raise OSError("simulated replacement failure")
        return original_replace(path, target)

    monkeypatch.setattr(Path, "write_text", write)
    monkeypatch.setattr(Path, "replace", replace)
    output = tmp_path / "new-run"
    with pytest.raises(OSError):
        asyncio.run(evaluate.execute(loaded[1][:2], loaded[2], output))

    assert client.closed
    assert (output / "capture.json").read_text(encoding="utf-8") == writes[0]
    retained = json.loads((output / "capture.json").read_text(encoding="utf-8"))
    assert len(retained["cases"]) == 1
    assert retained["completed"] is False


@pytest.mark.parametrize("capture_path", sorted((HERE / "runs").glob("*/capture.json")))
def test_shared_run_reports_recalculate_without_api(capture_path):
    capture = json.loads(capture_path.read_text(encoding="utf-8"))
    fixtures = [evaluate.load_fixture(HERE / name) for name in (
        "fixture.json", "target-coverage-fixture.json", "runs/official-answer-20260907-v2/fixture.json",
        "runs/official-answer-20260907-v3/fixture.json",
    )]
    matching = [loaded for loaded in fixtures if loaded[2] == capture["fixtureSha256"]]
    assert len(matching) == 1, "shared capture must match exactly one known fixture"
    actual = evaluate.report(*matching[0], capture)
    expected = json.loads((capture_path.parent / "report.json").read_text(encoding="utf-8"))
    assert actual == expected


def test_live_timeout_counts_attempt_without_inventing_usage(loaded, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fake-key-never-sent")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    real_client = httpx2.AsyncClient
    attempts = []
    def handler(request):
        if str(request.url).endswith("/responses/input_tokens"):
            return httpx2.Response(200, json={"object": "response.input_tokens", "input_tokens": 100})
        attempts.append(request)
        assert json.loads(request.content)["model"] == "gpt-6-luna"
        raise httpx2.ReadTimeout("private-error", request=request)
    class MockClient(real_client):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx2.MockTransport(handler), **kwargs)
    monkeypatch.setattr(httpx2, "AsyncClient", MockClient)
    capture = asyncio.run(evaluate.execute(loaded[1][:1], loaded[2], tmp_path / "new",
        model="gpt-6-luna", max_model_calls=1))
    assert len(attempts) == 1
    assert capture["modelApiCalls"] == 1 and capture["completed"] is False
    assert capture["apiResponses"] == []
    assert "private-error" not in json.dumps(capture)
    assert capture["cases"][0]["apiResponseIndexes"] == []


def test_live_rejects_too_small_call_budget_before_client_creation(loaded, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fake-key-never-sent")
    with pytest.raises(ValueError, match="budget"):
        asyncio.run(evaluate.execute(loaded[1], loaded[2], tmp_path / "new", max_model_calls=1))
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("failure", ["authorize", "settle", "unknown", "timeout", "none", "duplicate-case", "artifact"])
def test_ops_budget_precedes_http_and_uncertain_usage_blocks_next_case(loaded, tmp_path, monkeypatch, failure):
    from support_program_evidence.integrations.budget_client import BudgetClient, BudgetUnavailable
    monkeypatch.setenv("OPENAI_API_KEY", "offline-no-real-call")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    monkeypatch.setenv("LLMOPS_BUDGET_TOKEN", "offline-test-budget-token-32-characters")
    monkeypatch.setenv("LLMOPS_OPS_API_URL", "http://127.0.0.1:18001")
    budget = BudgetClient(str(uuid4()), str(uuid4()), "a" * 64)
    if failure == "artifact":
        from support_program_evidence.integrations.artifact_client import ArtifactUnavailable

        class FailingReceiptStore:
            def put(self, name, raw):
                if name.startswith("capture/usage-"):
                    raise ArtifactUnavailable("offline")

        budget.artifacts = FailingReceiptStore()
    events = []
    budget_fields = []
    def budget_request(action, **fields):
        events.append(action)
        budget_fields.append((action, fields))
        assert fields["operation_id"] == f"answer:{loaded[1][fields['sequence']][0]['id']}"
        if action == failure:
            raise BudgetUnavailable("simulated budget failure")
    monkeypatch.setattr(budget, "request", budget_request)
    attempts = []
    real_client = httpx2.AsyncClient
    def handler(request):
        if str(request.url).endswith("/responses/input_tokens"):
            return httpx2.Response(200, json={"object": "response.input_tokens", "input_tokens": 100})
        assert events[-1] == "authorize"
        events.append("http")
        index = len(attempts)
        attempts.append(request)
        if failure == "timeout":
            raise httpx2.ReadTimeout("offline", request=request)
        answer = {"answer": "검증용 응답", "answerStatus": "ANSWERED",
                  "citationChunkIndexes": loaded[1][index][0]["expectedCitationOrders"]}
        return httpx2.Response(200, json={
            "id": "resp_test", "created_at": 0, "object": "response",
            "model": evaluate.DEFAULT_OPENAI_MODEL, "status": "completed",
            "output": [{"id": "msg", "type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "annotations": [], "text": json.dumps(answer)}]}],
            "usage": None if failure == "unknown" else {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
        })
    class MockClient(real_client):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx2.MockTransport(handler), **kwargs)
    monkeypatch.setattr(httpx2, "AsyncClient", MockClient)
    prepared = [loaded[1][0]] * 2 if failure == "duplicate-case" else loaded[1][:2]
    if failure in {"settle", "unknown", "artifact"}:
        if failure == "artifact":
            from support_program_evidence.integrations.artifact_client import ArtifactUnavailable
            error = ArtifactUnavailable
        else:
            error = BudgetUnavailable
        with pytest.raises(error):
            asyncio.run(evaluate.execute(prepared, loaded[2], tmp_path / "budget", budget=budget))
        capture = json.loads((tmp_path / "budget/capture.json").read_text(encoding="utf-8"))
        assert capture["cases"][0]["outcome"] == "success"
        assert capture["cases"][0]["response"]["answer"] == "검증용 응답"
        if failure == "artifact":
            assert (tmp_path / "budget/usage-0.json").is_file()
    else:
        capture = asyncio.run(evaluate.execute(prepared, loaded[2], tmp_path / "budget", budget=budget))
    assert len(attempts) == (0 if failure == "authorize" else 2 if failure == "none" else 1)
    assert capture["completed"] is (failure == "none")
    assert events[0] == "authorize"
    if failure == "none":
        from hashlib import sha256
        for index, record in enumerate(capture["cases"]):
            evidence = json.loads((tmp_path / f"budget/usage-{index}.json").read_bytes())["payload"]
            observation = capture["apiResponses"][record["apiResponseIndexes"][0]]
            assert evidence["version"] == 3
            assert evidence["operation_id"] == f"answer:{record['caseId']}"
            assert evidence["request_sha256"] == record["requestSha256"]
            assert evidence["response_id"] == observation["responseId"]
            assert evidence["output_sha256"] == sha256(observation["outputTexts"][0].encode()).hexdigest()
        assert events == ["authorize", "http", "settle"] * 2
        assert [fields["operation_id"] for action, fields in budget_fields if action == "authorize"] == [
            f"answer:{case['id']}" for case, _ in loaded[1][:2]
        ]
    if failure == "duplicate-case":
        assert events == ["authorize", "http", "settle"]
        assert [case["outcome"] for case in capture["cases"]] == ["success", "error"]
    if failure == "settle":
        assert capture["apiResponses"][0]["usage"]["output_tokens"] == 50
        receipt = json.loads((tmp_path / "budget/usage-0.json").read_bytes())
        assert receipt["payload"]["usage"]["output_tokens"] == 50
        assert receipt["payload"]["worker_id"] == budget.identity["worker_id"]
    if failure in {"authorize", "unknown", "timeout"}:
        assert not list((tmp_path / "budget").glob("usage-*.json"))


@pytest.mark.parametrize("count_response", [None, True, -1, "100", 1.5, 32769, "http_error", "timeout"])
def test_input_count_failure_prevents_generation_and_approval(loaded, tmp_path, monkeypatch, count_response):
    from unittest.mock import AsyncMock, Mock
    monkeypatch.setenv("OPENAI_API_KEY", "fake-not-sent")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    requests = []
    def handler(request):
        requests.append(request)
        assert request.url.path == "/v1/responses/input_tokens"
        if count_response == "timeout":
            raise httpx2.ReadTimeout("PRIVATE", request=request)
        if count_response == "http_error":
            return httpx2.Response(503, json={"error": {"message": "PRIVATE"}})
        return httpx2.Response(200, json={"object": "response.input_tokens", "input_tokens": count_response})
    real_client = httpx2.AsyncClient
    class MockClient(real_client):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx2.MockTransport(handler), **kwargs)
    monkeypatch.setattr(httpx2, "AsyncClient", MockClient)
    budget = Mock(authorize=AsyncMock(), settle=AsyncMock())
    capture = asyncio.run(evaluate.execute(loaded[1][:1], loaded[2], tmp_path / "capture", budget=budget))
    assert len(requests) == capture["inputTokenCountRequests"] == 1
    assert capture["modelApiCalls"] == 0 and not capture["completed"]
    assert capture["inputTokenCounts"] == [] and capture["apiResponses"] == []
    budget.authorize.assert_not_called()
    budget.settle.assert_not_called()
    assert "PRIVATE" not in json.dumps(capture)
