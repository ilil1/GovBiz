import asyncio
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx2
import pytest

from app.openai_usage import OpenAIUsageMiddleware, _MonitoredClient, USAGE_HEADER
from app.saas_traces import TraceSender, configured_sdk


@pytest.fixture(autouse=True)
def isolated_delivery(tmp_path, monkeypatch):
    monkeypatch.setenv("GOVBIZ_SAAS_STATE_DIR", str(tmp_path))


def test_disabled_by_default_and_reject_insecure(monkeypatch):
    monkeypatch.delenv("GOVBIZ_SAAS_ENABLED", raising=False)
    monkeypatch.setenv("GOVBIZ_SAAS_API_KEY", "llm_test")
    monkeypatch.setenv("GOVBIZ_SAAS_URL", "https://example.invalid")
    assert configured_sdk() is None
    monkeypatch.setenv("GOVBIZ_SAAS_ENABLED", "true")
    monkeypatch.setenv("GOVBIZ_SAAS_URL", "http://example.invalid")
    assert configured_sdk() is None


async def call_models(sdk):
    def handle(request):
        if request.url.path.endswith("embeddings"):
            raise httpx2.ReadTimeout("synthetic")
        if request.url.path.endswith("completions"):
            return httpx2.Response(429, json={"message": "private"})
        return httpx2.Response(
            200, json={"model": "test-model", "output": "private", "usage": {"input_tokens": 7, "output_tokens": 3}}
        )

    async with _MonitoredClient(sdk, transport=httpx2.MockTransport(handle)) as client:

        async def app(scope, receive, send):
            root = "https://model.invalid/v1/"
            response = await client.post(root + "responses", json={"input": "private"})
            assert response.json()["output"] == "private"
            assert (await client.post(root + "chat/completions")).status_code == 429
            with pytest.raises(httpx2.ReadTimeout):
                await client.post(root + "embeddings")
            await send({"type": "http.response.start", "status": 200})

        async def collect(message):
            usage = json.loads(dict(message["headers"])[USAGE_HEADER.encode()])
            assert len(usage) == 1 and usage[0]["inputTokens"] == 7

        await OpenAIUsageMiddleware(app)({"type": "http", "path": "/internal/test"}, None, collect)


def test_sdk_http_and_existing_core_header(monkeypatch):
    received = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((self.path, self.headers["Authorization"], data))
            self.send_response(201)
            self.end_headers()
            self.wfile.write(json.dumps({"event_id": data["event_id"]}).encode())

    with HTTPServer(("127.0.0.1", 0), Receiver) as server:
        monkeypatch.setenv("GOVBIZ_SAAS_ENABLED", "true")
        monkeypatch.setenv("GOVBIZ_SAAS_API_KEY", "llm_test")
        monkeypatch.setenv("GOVBIZ_SAAS_URL", f"http://127.0.0.1:{server.server_port}")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            asyncio.run(call_models(configured_sdk()))
        finally:
            server.shutdown()
            thread.join()
    assert len(received) == 3
    assert all(r[:2] == ("/api/v1/traces", "Bearer llm_test") for r in received)
    rows = [r[2] for r in received]
    assert [r["operation"] for r in rows] == ["openai.responses", "openai.chat.completions", "openai.embeddings"]
    assert [r["failed"] for r in rows] == [False, True, True]
    assert len({uuid.UUID(r["event_id"]) for r in rows}) == 3
    assert rows[0]["input_tokens"] == 7 and rows[0]["output_tokens"] == 3
    assert rows[0]["model"] == "test-model"
    assert all("content" not in r and r["latency_ms"] >= 0 for r in rows)
    assert "private" not in json.dumps(rows)


def test_saas_error_does_not_change_model_response(caplog):
    class Down:
        _url, _key = "https://example.invalid", "test"

        def trace(self, **kwargs):
            raise TimeoutError("sensitive details")

    asyncio.run(call_models(Down()))
    assert "llmops_saas_delivery_failed" in caplog.text
    assert "sensitive details" not in caplog.text


def test_slow_receiver_drops_overflow_without_blocking(caplog):
    release = threading.Event()

    from app import saas_delivery
    from unittest.mock import patch

    class Slow:
        _url, _key = "https://example.invalid", "test"

        def trace(self, **event):
            release.wait(timeout=5)
            return event

    with patch.object(saas_delivery, "CAPACITY", 3):
        sender = TraceSender(Slow())
        try:
            for _ in range(4):
                sender.submit("openai.responses", 1, False, None)
            assert "queue_full" in caplog.text
            with saas_delivery.database() as db:
                assert db.execute("SELECT count(*) FROM pending").fetchone()[0] == 3
        finally:
            release.set()
            asyncio.run(sender.close())


def test_factory_only_activates_for_explicit_configuration(monkeypatch):
    from app.openai_usage import usage_http_client

    async def check():
        async with usage_http_client() as default:
            assert not isinstance(default, _MonitoredClient)
        monkeypatch.setenv("GOVBIZ_SAAS_ENABLED", "true")
        async with usage_http_client() as monitored:
            assert isinstance(monitored, _MonitoredClient)

    monkeypatch.setenv("GOVBIZ_SAAS_ENABLED", "false")
    monkeypatch.setenv("GOVBIZ_SAAS_API_KEY", "llm_test")
    monkeypatch.setenv("GOVBIZ_SAAS_URL", "https://example.invalid")
    asyncio.run(check())


def test_request_link_and_masked_chunks(monkeypatch):
    from types import SimpleNamespace
    from app import ai_security
    from app.saas_traces import request_event

    monkeypatch.setenv("GOVBIZ_SAAS_CAPTURE_CONTENT", "true")
    monkeypatch.setattr(ai_security.ai_guardrails, "mask_tool_text", lambda text: text.replace("PRIVATE", "***"))
    sent = []
    sender = SimpleNamespace(enqueue=sent.append)
    scope = dict(type="http", method="POST", path="/internal/v1/test",
                 app=SimpleNamespace(state=SimpleNamespace(saas_requests=sender)),
                 route=SimpleNamespace(name="test"))

    async def app(scope, receive, send):
        ai_security._record("input", None, nemo=True, presidio=True)
        TraceSender.submit(sender, "openai.responses", 12, False, {"traceId": "a"*32}, 200)
        chunks = [SimpleNamespace(id=i, text="PRIVATE", document_id="doc") for i in (1, 2)]
        await ai_security.capture_evidence(SimpleNamespace(question="PRIVATE", chunks=chunks),
                                           SimpleNamespace(answer="password: abcdefghi", citation_chunk_ids=[2]))
        await send(dict(type="http.response.start", status=200))

    async def collect(message):
        assert message["status"] == 200

    asyncio.run(ai_security.SecurityMetricsMiddleware(app)(scope, None, collect))
    model, request = sent
    assert model["details"]["request_id"] == request["event_id"]
    assert request["content"]["cited"] == [2]
    assert request["details"]["trace_id"] == "a"*32
    assert request["security"][0]["engine"] == "NeMo+Presidio"
    assert "PRIVATE" not in str(sent) and "abcdefghi" not in str(sent)
    assert request_event.get() is None


def test_remote_prompt_is_explicit_and_validated(monkeypatch):
    from types import SimpleNamespace
    from app.support_program_evidence.production_prompt import ProductionEvidencePrompts
    from app.config import SettingsConfigurationError
    import pytest
    monkeypatch.setenv("GOVBIZ_SAAS_EVIDENCE_PROMPT", "demo")
    monkeypatch.setenv("GOVBIZ_SAAS_ENABLED", "true")
    monkeypatch.setenv("GOVBIZ_SAAS_API_KEY", "llm_test")
    monkeypatch.setenv("GOVBIZ_SAAS_URL", "https://example.org")
    settings = SimpleNamespace(llm_model_timeout_seconds=3, llm_run_timeout_seconds=5)
    monkeypatch.setenv("LLMOPS_PROMPT_RELEASES_ENABLED", "true")
    with pytest.raises(SettingsConfigurationError):
        ProductionEvidencePrompts.from_environment(settings, None, None)
    monkeypatch.setenv("LLMOPS_PROMPT_RELEASES_ENABLED", "false")
    source = ProductionEvidencePrompts.from_environment(settings, None, None)
    source._sdk.prompt = lambda name: dict(name=name, version=2, body="test")
    assert asyncio.run(source._instructions()) == "test"


def test_daily_metrics_only_forward_aggregates():
    from app.saas_metrics import collect

    day = "2026-12-01"
    def read(path):
        return {"from": day, "to": day, "features": [], "daily": [{"date": day, "checks": 3, "blocked": 1}],
                "events": [{"question": "private"}], "protection": {"masked": 0, "nemoChecks": 3, "presidioChecks": 1},
                "byFeature": [], "byModel": [], "topAccounts": [{"email": "private"}], "actualUsd": None,
                "totals": {"calls": 2, "inputTokens": 100, "outputTokens": 50, "cachedInputTokens": 5,
                           "estimatedUsd": "0.123456", "unpricedCalls": 0}}

    metrics = collect(day, read)
    assert metrics["security"][0]["checks"] == 3
    assert metrics["costs"][0]["estimatedUsd"] == "0.123456"
    assert "private" not in str(metrics)
    with pytest.raises(ValueError):
        collect("2026-12-02", read)
