"""Exercise the real HTTP serialization without any provider, SDK or network calls."""

import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import httpx2
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from openai import OpenAIError

from app import openai_usage
from app.ai_security import SecurityMetricsMiddleware
from app.bootstrap import build_application_container
from app.config import Settings, SettingsConfigurationError
from app.gov_agent.models import GovAgentRequest
from app.main import create_app
from app.saas_traces import request_event
from tests.langchain_stub import response_message
from tests.test_openai_usage import EMBEDDING, RESPONSE


GATEWAY = "https://ops.invalid/api/v1/openai"
KEY = "gw_" + "a" * 43


@pytest.fixture(autouse=True)
def gateway(monkeypatch):
    for name, value in {
        "ENABLED": "true", "REQUESTS": "true", "URL": "https://ops.invalid/",
        "API_KEY": "llm_synthetic", "GATEWAY_ENABLED": "true", "GATEWAY_KEY": KEY,
    }.items():
        monkeypatch.setenv("GOVBIZ_SAAS_" + name, value)
    monkeypatch.setenv("OPENAI_ORG_ID", "sensitive-org")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "sensitive-project")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://other.invalid/v1")
    monkeypatch.setenv("OPENAI_API_BASE", "https://other.invalid/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-provider-should-not-leave")
    sender = Mock()
    monkeypatch.setattr(openai_usage, "TraceSender", sender)
    calls = []

    def answer(request):
        calls.append(request)
        if request.url.path.endswith("embeddings"):
            return httpx2.Response(200, json=EMBEDDING)
        if request.url.path.endswith("completions"):
            return httpx2.Response(200, json=dict(
                id="chatcmpl_test", model="test-model", choices=[], created=1, object="chat.completion",
                usage={"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            ))
        return httpx2.Response(200, json={
            **RESPONSE, "output": [response_message('{"action":"SEARCH","partnerConditions":null}')],
        })

    result = SimpleNamespace(calls=calls, sender=sender, handle=answer)
    monkeypatch.setattr(httpx2.AsyncClient, "_transport_for_url",
                        lambda *_: httpx2.MockTransport(result.handle))
    return result


@pytest.mark.parametrize("name,value", [
    ("GATEWAY_ENABLED", "treu"), ("GATEWAY_KEY", ""), ("GATEWAY_KEY", "sk-direct"),
    ("GATEWAY_KEY", "gw_ newline\n"), ("ENABLED", "false"), ("REQUESTS", "false"),
    ("API_KEY", "bad"), ("URL", "http://remote.invalid"), ("URL", "https://other.invalid:bad"),
    ("URL", "https://user:pw@ops.invalid"), ("URL", "https://ops.invalid/?key=secret"),
])
def test_gateway_config_fails_closed(monkeypatch, name, value):
    monkeypatch.setenv("GOVBIZ_SAAS_" + name, value)
    with pytest.raises(SettingsConfigurationError) as exc:
        openai_usage.usage_http_client()
    assert KEY not in str(exc.value) and "sk-direct" not in str(exc.value)


@pytest.mark.anyio
async def test_gateway_startup_needs_no_provider_secret(monkeypatch, gateway):
    monkeypatch.delenv("OPENAI_API_KEY")
    container = create_app().state.container
    try:
        assert str(container.openai_client.base_url) == GATEWAY + "/"
        assert container.openai_client.max_retries == 0
        assert not container.openai_client._client.follow_redirects
        await container.openai_client.responses.create(model="test-model", input="sample")
        assert "X-LLMOps-Parent-ID" not in gateway.calls[0].headers
    finally:
        await container.close()


def request_app(container, events):
    app = FastAPI()
    app.add_middleware(openai_usage.OpenAIUsageMiddleware)
    app.add_middleware(SecurityMetricsMiddleware)
    app.state.saas_requests = SimpleNamespace(enqueue=events.append)

    @app.post("/internal/v1/check")
    async def check():
        client = container.openai_client
        embedding = await client.embeddings.with_raw_response.create(
            model="text-embedding-3-small", input=["example"], dimensions=2, encoding_format="float"
        )
        assert embedding.http_response.json() == EMBEDDING
        try:
            await client.chat.completions.create(
                model="test-model", messages=[{"role": "user", "content": "sample"}],
                extra_headers={"Authorization": "Bearer sk-override", "Cookie": "auth=private",
                               "X-LLMOps-Parent-ID": "forged", "OpenAI-Project": "private"},
            )
            result = await container.gov_agent_supervisor.decide(
                GovAgentRequest(message="공고 검색", hasSelectedProgram=False)
            )
            return {"action":result.action}
        except OpenAIError as error:
            raise HTTPException(status_code=503, detail="model unavailable") from error

    return app


def test_gateway_real_sdk_langchain_headers_usage_and_request_only(gateway):
    container = build_application_container(Settings.from_environment())
    events = []
    try:
        with TestClient(request_app(container, events)) as app:
            response = app.post("/internal/v1/check")
    finally:
        asyncio.run(container.close())
    assert response.json() == {"action":"SEARCH"}
    assert len(events) == 1 and request_event.get() is None
    assert len(events[0]["steps"]) == 3
    gateway.sender.assert_not_called()
    assert [str(r.url) for r in gateway.calls] == [
        GATEWAY + p for p in ("/embeddings", "/chat/completions", "/responses")
    ]
    assert len({uuid.UUID(r.headers["X-LLMOps-Request-ID"]) for r in gateway.calls}) == 3
    for request in gateway.calls:
        assert request.headers["X-LLMOps-Parent-ID"] == events[0]["event_id"]
        assert request.headers["Authorization"] == "Bearer " + KEY
        assert not set(request.headers).intersection({"openai-organization","openai-project","cookie"})
        assert "sk-" not in str(dict(request.headers)) and "private" not in str(dict(request.headers))
    assert [u["inputTokens"] for u in json.loads(response.headers[openai_usage.USAGE_HEADER])] == [42,3,1200]


@pytest.mark.parametrize("reason", ["budget_exceeded", "price_missing", "call_limit", None])
def test_only_explicit_gateway_blocks_return_429_with_prior_usage(gateway,reason):
    def answer(request):
        gateway.calls.append(request)
        if request.url.path.endswith("embeddings"):
            return httpx2.Response(200, json=EMBEDDING)
        return httpx2.Response(429, headers={"X-LLMOps-Block":reason} if reason else {},
                               json={"error":{"message":"private details"}})

    gateway.handle = answer
    container = build_application_container(Settings.from_environment())
    events = []
    try:
        with TestClient(request_app(container, events)) as app:
            response = app.post("/internal/v1/check")
    finally:
        asyncio.run(container.close())
    assert len(gateway.calls) == 2
    assert response.status_code == (429 if reason else 503)
    if reason:
        assert response.json() == {"detail":{"code": "LLMOPS_"+reason.upper()}}
    assert json.loads(response.headers[openai_usage.USAGE_HEADER])[0]["inputTokens"] == 42
    assert events[0]["http_status"] == response.status_code
    assert events[0]["steps"][-1]["state"] == "failed"
    assert "private" not in str(events) + response.text


@pytest.mark.anyio
async def test_redirect_or_unapproved_endpoint_never_receives_the_gateway_key(gateway):
    def redirect(request):
        gateway.calls.append(request)
        return httpx2.Response(307,headers={"Location":"https://outside.invalid/payload"})
    gateway.handle = redirect
    async with openai_usage.usage_http_client() as client:
        response = await client.post(GATEWAY + "/responses",json={},follow_redirects=True)
        assert response.status_code == 307
        for path in ("https://outside.invalid/responses",GATEWAY + "/files",GATEWAY + "/responses?key=bad"):
            with pytest.raises(OpenAIError):
                await client.post(path,json={})
        assert len(gateway.calls) == 1


def test_gateway_mode_rejects_unshared_langchain_clients():
    from app.bootstrap import _chat_model

    with pytest.raises(SettingsConfigurationError):
        _chat_model(Settings.from_environment(), "test-model", "none")


@pytest.mark.anyio
async def test_connection_failure_stops_after_one_attempt(gateway):
    def timeout(request):
        gateway.calls.append(request)
        raise httpx2.ReadTimeout("gateway unavailable", request=request)

    gateway.handle = timeout
    container = build_application_container(Settings.from_environment())
    try:
        with pytest.raises(OpenAIError):
            await container.openai_client.responses.create(model="test-model", input="sample")
        assert [str(request.url) for request in gateway.calls] == [GATEWAY + "/responses"]
        gateway.sender.assert_not_called()
    finally:
        await container.close()
