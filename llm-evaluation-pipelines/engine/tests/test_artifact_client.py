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


@pytest.mark.parametrize("reply", [b'{"accepted":false}', b'{}', b'invalid'])
def test_finish_requires_ops_confirmation_of_the_result_inventory(client, monkeypatch, reply):
    inventory = {"request.json": hashlib.sha256(b"{}").hexdigest()}

    def request(method, suffix, data, headers):
        assert (method, suffix) == ("POST", "artifact-writer/finish")
        assert headers == {"Content-Type": "application/json"}
        assert json.loads(data) == inventory
        return reply

    monkeypatch.setattr(client, "_request", request)
    with pytest.raises(ArtifactUnavailable, match="Result acknowledgement is invalid"):
        client.finish_results(inventory)


@pytest.mark.parametrize("name", ["../secret", "/absolute", "capture/../request.json", "a\\b", "a//b"])
def test_invalid_artifact_names_are_rejected(client, name):
    with pytest.raises(ArtifactUnavailable):
        client.put(name, b"{}")


def test_put_comparison_sends_digest_and_accepts_storage_confirmation(client, monkeypatch):
    comparison = {"labels": ["검토"], "case_count": 3}
    expected = json.dumps(comparison, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(expected).hexdigest()

    def request(method, suffix, data, headers):
        assert (method, suffix, data) == ("PUT", "comparison", expected)
        assert headers == {"Content-Type": "application/json", "X-Artifact-Sha256": digest}
        return b'{"accepted":true}'

    monkeypatch.setattr(client, "_request", request)
    client.put_comparison(comparison)


def test_put_comparison_accepts_previous_ops_response(client, monkeypatch):
    monkeypatch.setattr(client, "_request", lambda *args: b'{"accepted":true,"sha256":"legacy"}')
    client.put_comparison({"score": 1})


@pytest.mark.parametrize("reply", [
    b'{"accepted":false}', b'{"accepted":1}', b'{"accepted":"true"}', b'{}', b'null', b'[]', b'invalid',
])
def test_put_comparison_requires_explicit_storage_confirmation(client, monkeypatch, reply):
    monkeypatch.setattr(client, "_request", lambda *args: reply)
    with pytest.raises(ArtifactUnavailable, match="Comparison acknowledgement is invalid"):
        client.put_comparison({"score": 1})
