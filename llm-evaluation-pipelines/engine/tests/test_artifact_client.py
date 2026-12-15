import hashlib
import json
from uuid import uuid4

import pytest

from support_program_evidence.integrations.artifact_client import ArtifactClient, ArtifactUnavailable


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("LLMOPS_BUDGET_TOKEN", "offline-test-budget-token-32-characters")
    monkeypatch.setenv("LLMOPS_OPS_API_URL", "http://ops-service:8000")
    return ArtifactClient(str(uuid4()), str(uuid4()), "a" * 64)


def test_fresh_worker_uses_conditional_writes_without_reading_back(client, monkeypatch):
    second = ArtifactClient(client.run_id, client.flow_id, client.spec_hash)
    assert client.worker_id != second.worker_id
    calls = []
    def request(method, suffix, data=None, headers=None, **kwargs):
        assert method == "PUT"
        calls.append(headers)
        return json.dumps({"accepted": True, "sha256": hashlib.sha256(data).hexdigest(), "version": len(calls)}).encode()
    monkeypatch.setattr(client, "_request", request)
    first = client.put("capture/capture.json", b'{"completed":false}')
    final = client.put("capture/capture.json", b'{"completed":true}')
    assert client.put("capture/capture.json", b'{"completed":true}') == final
    assert len(calls) == 2
    assert calls[0]["If-None-Match"] == "*"
    assert calls[1]["If-Match"] == first and final != first


def test_new_artifact_requires_create_condition_and_valid_ack(client, monkeypatch):
    def request(method, suffix, data=None, headers=None, **kwargs):
        assert headers["If-None-Match"] == "*"
        return b'{"accepted":true,"sha256":"wrong","version":1}'
    monkeypatch.setattr(client, "_request", request)
    with pytest.raises(ArtifactUnavailable):
        client.put("request.json", b"{}")
    assert "request.json" not in client.digests


@pytest.mark.parametrize("name", ["../secret", "/absolute", "capture/../request.json", "a\\b", "a//b"])
def test_invalid_artifact_names_are_rejected(client, name):
    with pytest.raises(ArtifactUnavailable):
        client.put(name, b"{}")


def test_finish_sends_one_batch_without_resending_saved_answers(client, monkeypatch):
    checkpoint = b'{"answer":"saved"}'
    client.digests["capture/capture.json"] = hashlib.sha256(checkpoint).hexdigest()
    rows = '[{"case_id":"신청 자격"}]\n'
    records = {"capture/capture.json": checkpoint, "evaluation/results.json": rows.encode()}
    comparison = {"labels": ["검토"], "case_count": 1}
    calls = []

    def request(method, suffix, data, headers):
        calls.append((method, suffix))
        assert headers == {"Content-Type": "application/json", "X-Artifact-Sha256": hashlib.sha256(data).hexdigest()}
        assert json.loads(data) == {
            "stored": client.digests, "records": {"evaluation/results.json": rows}, "comparison": comparison,
        }
        return b'{"accepted":true}'

    monkeypatch.setattr(client, "_request", request)
    client.finish_results(records, comparison)
    assert calls == [("POST", "artifact-writer/finish")]


def test_finish_includes_updated_checkpoint_and_previous_digest(client, monkeypatch):
    client.digests["capture/capture.json"] = "a" * 64
    def request(method, suffix, data, headers):
        assert json.loads(data) == {
            "stored": client.digests, "records": {"capture/capture.json": '{"completed":true}'}, "comparison": None,
        }
        return b'{"accepted":true}'
    monkeypatch.setattr(client, "_request", request)
    client.finish_results({"capture/capture.json": b'{"completed":true}'}, None)


@pytest.mark.parametrize("reply", [
    b'{"accepted":false}', b'{"accepted":1}', b'{"accepted":"true"}', b'{}', b'null', b'[]', b'invalid',
])
def test_finish_requires_explicit_storage_confirmation(client, monkeypatch, reply):
    monkeypatch.setattr(client, "_request", lambda *args: reply)
    with pytest.raises(ArtifactUnavailable, match="Result acknowledgement is invalid"):
        client.finish_results({"request.json": b"{}"}, None)
