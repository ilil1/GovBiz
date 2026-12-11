import asyncio
import json
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from uuid import uuid4

import pytest

from support_program_evidence.integrations import budget_client
@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("LLMOPS_BUDGET_TOKEN", "offline-test-budget-token-32-characters")
    monkeypatch.setenv("LLMOPS_OPS_API_URL", "http://ops-service:8000")
    return budget_client.BudgetClient(str(uuid4()), str(uuid4()), "a" * 64)


@pytest.mark.parametrize("url", ["https://attacker:secret@ops", "ftp://ops", "http://ops?x=1", "http://ops/path", "http://ops#x"])
def test_untrusted_budget_url_is_rejected(monkeypatch, client, url):
    monkeypatch.setenv("LLMOPS_OPS_API_URL", url)
    with pytest.raises(budget_client.BudgetUnavailable):
        budget_client.BudgetClient(str(uuid4()), str(uuid4()), "a" * 64)


def test_secret_is_required_and_redirects_are_not_followed(monkeypatch, client):
    monkeypatch.delenv("LLMOPS_BUDGET_TOKEN")
    with pytest.raises(budget_client.BudgetUnavailable):
        budget_client.BudgetClient(str(uuid4()), str(uuid4()), "a" * 64)
    assert budget_client.NoRedirect().redirect_request(None, None, 302, "", {}, "https://other") is None


@pytest.mark.parametrize("outcome", ["success", "denied", "timeout", "invalid-json", "wrong-result"])
def test_http_contract_does_not_retry_or_expose_secrets(monkeypatch, client, outcome):
    calls = []
    class Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read(self, limit):
            assert limit == 8193
            return b"{" if outcome == "invalid-json" else json.dumps(
                {"accepted": False} if outcome == "wrong-result" else {"accepted": True}).encode()
    def send(request, timeout):
        calls.append(request)
        assert timeout == 3
        assert request.headers["Authorization"] == "Bearer " + client.token
        assert json.loads(request.data) == client.identity
        if outcome == "denied":
            raise HTTPError(request.full_url, 409, "private", {}, None)
        if outcome == "timeout":
            raise URLError("private")
        return Response()
    monkeypatch.setattr(budget_client, "build_opener", lambda *_: SimpleNamespace(open=send))
    if outcome == "success":
        client.claim()
    else:
        with pytest.raises(budget_client.BudgetUnavailable) as error:
            client.claim()
        assert client.token not in str(error.value) and "private" not in str(error.value)
    assert len(calls) == 1


def test_unknown_usage_is_recorded_but_never_allows_more_calls(monkeypatch, client):
    calls = []
    monkeypatch.setattr(client, "request", lambda action, **fields: calls.append((action, fields)))
    with pytest.raises(budget_client.BudgetUnavailable):
        asyncio.run(client.settle(0, None, operation_id="answer:TC01"))
    assert calls == [("settle", {"sequence": 0, "usage": None, "operation_id": "answer:TC01"})]


def test_approval_and_settlement_send_the_same_explicit_operation(monkeypatch, client):
    calls = []
    monkeypatch.setattr(client, "request", lambda action, **fields: calls.append((action, fields)))
    usage = {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30}
    asyncio.run(client.authorize(0, "test-model", 2000, operation_id="answer:TC01", input_token_count=10))
    asyncio.run(client.settle(0, usage, operation_id="answer:TC01"))
    assert calls == [
        ("authorize", {"sequence": 0, "model": "test-model", "max_output_tokens": 2000,
                       "operation_id": "answer:TC01", "input_token_count": 10}),
        ("settle", {"sequence": 0, "usage": usage, "operation_id": "answer:TC01"}),
    ]


def test_receipt_is_exclusive_signed_and_omits_response_content(client, tmp_path):
    import hashlib
    import hmac
    body = {"id": "resp_test", "status": "completed", "usage": {
        "input_tokens": 10, "output_tokens": 20, "total_tokens": 30,
    }, "output": [{"text": "private-answer"}], "secret": "private-key"}
    client.record_usage_receipt(tmp_path, 0, "test-model", 2000, 200, body)
    raw = (tmp_path / "usage-0.json").read_bytes()
    envelope = json.loads(raw)
    canonical = json.dumps(envelope["payload"], sort_keys=True, separators=(",", ":")).encode()
    assert hmac.compare_digest(envelope["signature"], hmac.new(
        client.token.encode(), b"govbiz-budget-usage-v1\n" + canonical, hashlib.sha256).hexdigest())
    assert envelope["payload"]["run_id"] == client.run_id
    assert b"private" not in raw and client.token.encode() not in raw
    with pytest.raises(budget_client.BudgetUnavailable):
        client.record_usage_receipt(tmp_path, 0, "test-model", 2000, 200, body)
    assert (tmp_path / "usage-0.json").read_bytes() == raw
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("change", [
    {"usage": None}, {"id": "bad"}, {"status": "in_progress"},
    {"usage": {"input_tokens": True, "output_tokens": 1, "total_tokens": 2}},
    {"usage": {"input_tokens": 0, "output_tokens": 2001, "total_tokens": 2001}},
])
def test_invalid_response_never_creates_usage_evidence(client, tmp_path, change):
    body = {"id": "resp_test", "status": "completed", "usage": {
        "input_tokens": 10, "output_tokens": 20, "total_tokens": 30,
    }, **change}
    client.record_usage_receipt(tmp_path, 0, "test-model", 2000, 200, body)
    assert not list(tmp_path.iterdir())


def test_receipt_write_failure_is_explicit_and_does_not_attempt_settlement(client, tmp_path, monkeypatch):
    from unittest.mock import Mock
    request = Mock()
    monkeypatch.setattr(client, "request", request)
    def fail(*args):
        raise OSError("disk full")
    monkeypatch.setattr(budget_client.os, "fsync", fail)
    with pytest.raises(budget_client.BudgetUnavailable, match="preserved"):
        client.record_usage_receipt(tmp_path, 0, "test-model", 2000, 200, {
            "id": "resp_test", "status": "completed", "usage": {
                "input_tokens": 10, "output_tokens": 20, "total_tokens": 30,
            },
        })
    request.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_embedding_approval_sends_hash_dimensions_and_zero_output(monkeypatch, client):
    calls = []
    monkeypatch.setattr(client, "request", lambda action, **fields: calls.append((action, fields)))
    asyncio.run(client.authorize(12, "text-embedding-3-small", 0,
        operation_id="document_embedding:D1:12", input_token_count=500,
        input_sha256="a" * 64, dimensions=1536))
    assert calls == [("authorize", {"sequence": 12, "model": "text-embedding-3-small", "max_output_tokens": 0,
        "operation_id": "document_embedding:D1:12", "input_token_count": 500,
        "input_sha256": "a" * 64, "dimensions": 1536})]


def test_receipt_remains_recoverable_when_database_upload_fails(client, tmp_path):
    from support_program_evidence.integrations.artifact_client import ArtifactUnavailable

    class UnavailableArtifacts:
        def put(self, name, raw):
            assert name == "capture/usage-0.json"
            assert (tmp_path / "usage-0.json").read_bytes() == raw
            raise ArtifactUnavailable("database unavailable")

    client.artifacts = UnavailableArtifacts()
    with pytest.raises(ArtifactUnavailable):
        client.record_usage_receipt(tmp_path, 0, "test-model", 2000, 200, {
            "id": "resp_test", "status": "completed", "usage": {
                "input_tokens": 10, "output_tokens": 20, "total_tokens": 30,
            },
        })
    assert json.loads((tmp_path / "usage-0.json").read_bytes())["payload"]["usage"]["total_tokens"] == 30


def test_answer_receipt_v3_binds_operation_request_and_exact_output_without_text(client, tmp_path):
    import hashlib
    import hmac

    output = '{"answer":"민감한 질문 답변","citationChunkIndexes":[0]}'
    body = {"id": "resp_answer", "status": "completed", "usage": {
        "input_tokens": 10, "output_tokens": 20, "total_tokens": 30,
    }, "output": [{"type": "message", "role": "assistant", "status": "completed",
                  "content": [{"type": "output_text", "text": output}]}]}
    client.record_usage_receipt(tmp_path, 0, "test-model", 2000, 200, body,
                                operation_id="answer:case1", request_sha256="b" * 64)
    raw = (tmp_path / "usage-0.json").read_bytes()
    envelope = json.loads(raw)
    payload = envelope["payload"]
    assert payload["version"] == 3
    assert payload["operation_id"] == "answer:case1"
    assert payload["request_sha256"] == "b" * 64
    assert payload["output_sha256"] == hashlib.sha256(output.encode("utf-8")).hexdigest()
    assert output.encode("utf-8") not in raw
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    assert hmac.compare_digest(envelope["signature"], hmac.new(
        client.token.encode(), b"govbiz-budget-usage-v3\n" + canonical, hashlib.sha256).hexdigest())


@pytest.mark.parametrize("content", [
    [],
    [{"type": "refusal", "refusal": "private"}],
    [{"type": "output_text", "text": "a"}, {"type": "output_text", "text": "b"}],
    [{"type": "output_text", "text": "a" * 20001}],
])
def test_ambiguous_answer_keeps_v1_usage_without_claiming_text_proof(client, tmp_path, content):
    body = {"id": "resp_answer", "status": "completed", "usage": {
        "input_tokens": 10, "output_tokens": 20, "total_tokens": 30,
    }, "output": [{"type": "message", "role": "assistant", "status": "completed", "content": content}]}
    client.record_usage_receipt(tmp_path, 0, "test-model", 2000, 200, body,
                                operation_id="answer:case1", request_sha256="b" * 64)
    payload = json.loads((tmp_path / "usage-0.json").read_bytes())["payload"]
    assert payload["version"] == 1
    assert "output_sha256" not in payload


def test_database_receipt_is_kept_in_memory_and_stored(client):
    from pipelines.flows.support_program_evidence.memory_results import MemoryResults

    class Artifacts:
        records = {}
        def put(self, name, raw):
            self.records[name] = raw

    directory = MemoryResults() / "capture"
    client.artifacts = Artifacts()
    client.record_usage_receipt(directory, 0, "test-model", 2000, 200, {
        "id": "resp_test", "status": "completed", "usage": {
            "input_tokens": 10, "output_tokens": 20, "total_tokens": 30,
        },
    })
    assert client.artifacts.records["capture/usage-0.json"] == (directory / "usage-0.json").read_bytes()


def test_database_receipt_failure_does_not_write_files_or_settle(client, tmp_path):
    from pipelines.flows.support_program_evidence.memory_results import MemoryResults
    from support_program_evidence.integrations.artifact_client import ArtifactUnavailable

    class UnavailableArtifacts:
        def put(self, name, raw):
            raise ArtifactUnavailable("database unavailable")

    directory = MemoryResults() / "capture"
    client.artifacts = UnavailableArtifacts()
    with pytest.raises(ArtifactUnavailable):
        client.record_usage_receipt(directory, 0, "test-model", 2000, 200, {
            "id": "resp_test", "status": "completed", "usage": {
                "input_tokens": 10, "output_tokens": 20, "total_tokens": 30,
            },
        })
    assert (directory / "usage-0.json").read_bytes()
    assert list(tmp_path.iterdir()) == []
