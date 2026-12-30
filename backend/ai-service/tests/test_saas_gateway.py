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
    for name in ("GOVBIZ_SAAS_GATEWAY_ROUTES","GOVBIZ_SAAS_EVIDENCE_DEPLOYMENT","GOVBIZ_SAAS_EVIDENCE_PROMPT","LLMOPS_PROMPT_RELEASES_ENABLED"):
        monkeypatch.delenv(name, raising=False)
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


@pytest.mark.parametrize("value", ["missing-name", "m=bad/name", "m=a,m=b", "=route", "m=x\ninvalid"])
def test_gateway_rejects_ambiguous_routing_configuration(monkeypatch, value):
    monkeypatch.setenv("GOVBIZ_SAAS_GATEWAY_ROUTES", value)
    with pytest.raises(SettingsConfigurationError):
        openai_usage.usage_http_client()


@pytest.mark.anyio
async def test_routes_only_configured_generation_models(monkeypatch, gateway):
    monkeypatch.setenv("GOVBIZ_SAAS_GATEWAY_ROUTES", "test-model=answers,other-model=assistant")
    async with openai_usage.usage_http_client() as client:
        for path, model in [("responses", "test-model"), ("chat/completions", "other-model"),
                            ("embeddings", "test-model"), ("responses", "unmapped")]:
            await client.post(GATEWAY + "/" + path, json={"model": model}, timeout=25,
                              headers={"X-LLMOps-Route": "untrusted"})
    assert [r.headers.get("X-LLMOps-Route") for r in gateway.calls] == [
        "answers", "assistant", None, None,
    ]
    assert json.loads(gateway.calls[0].content) == {"model": "test-model"}
    assert gateway.calls[0].headers["X-LLMOps-Timeout-Ms"] == "22500"
    assert "X-LLMOps-Timeout-Ms" not in gateway.calls[2].headers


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


@pytest.mark.parametrize("setting,value", [
    ("GOVBIZ_SAAS_GATEWAY_ENABLED", "false"),
    ("GOVBIZ_SAAS_EVIDENCE_DEPLOYMENT", "bad/name"),
    ("GOVBIZ_SAAS_EVIDENCE_PROMPT", "prompt"),
    ("LLMOPS_PROMPT_RELEASES_ENABLED", "true"),
])
def test_evidence_deployment_requires_single_prompt_owner(monkeypatch, setting, value):
    monkeypatch.setenv("GOVBIZ_SAAS_EVIDENCE_DEPLOYMENT", "notice")
    monkeypatch.setenv(setting, value)
    with pytest.raises(SettingsConfigurationError):
        openai_usage.usage_http_client()


@pytest.mark.anyio
@pytest.mark.parametrize("valid", [True, False])
async def test_only_evidence_generation_uses_release_and_reports_validation(monkeypatch, gateway, valid):
    from app.support_program_evidence.errors import SupportProgramEvidenceError

    monkeypatch.setenv("GOVBIZ_SAAS_GATEWAY_ROUTES", "test-model=other")
    monkeypatch.setenv("GOVBIZ_SAAS_EVIDENCE_DEPLOYMENT", "notice")
    event = str(uuid.uuid4())
    calls = []
    def answer(request):
        calls.append(request)
        if request.url.path.endswith("canary-feedback"):
            return httpx2.Response(201, json={"recorded":True})
        return httpx2.Response(200, json=RESPONSE, headers={
            "X-LLMOps-Event-ID": event, "X-LLMOps-Canary-Quality-Min": "90",
        })

    gateway.handle = answer
    async with openai_usage.usage_http_client() as client:
        async def run():
            async with openai_usage.evidence_generation():
                await client.post(GATEWAY+"/responses",json={"model":"test-model","input":"synthetic"})
                if not valid:
                    raise SupportProgramEvidenceError()
        if valid:
            await run()
        else:
            with pytest.raises(SupportProgramEvidenceError):
                await run()
        await client.post(GATEWAY+"/responses",json={"model":"test-model","input":"other"})
    generation, feedback, ordinary = calls
    assert json.loads(generation.content) == {"model":"@deployment/notice","input":"synthetic"}
    assert "X-LLMOps-Route" not in generation.headers
    assert generation.headers["X-LLMOps-Require-Provider"] == "openai"
    assert str(feedback.url) == "https://ops.invalid/api/v1/canary-feedback"
    assert feedback.headers["authorization"] == "Bearer " + KEY
    assert json.loads(feedback.content) == {"event_id":event,"passed":valid}
    assert ordinary.headers.get("X-LLMOps-Route") == "other"
    assert json.loads(ordinary.content)["model"] == "test-model"


@pytest.mark.anyio
async def test_validation_network_failure_does_not_resend_answer_or_fail_request(monkeypatch, gateway, caplog):
    monkeypatch.setenv("GOVBIZ_SAAS_EVIDENCE_DEPLOYMENT", "notice")
    calls = []
    def answer(request):
        calls.append(request)
        if request.url.path.endswith("canary-feedback"):
            raise httpx2.ReadTimeout("synthetic", request=request)
        return httpx2.Response(200, json=RESPONSE, headers={
            "X-LLMOps-Event-ID": str(uuid.uuid4()), "X-LLMOps-Canary-Quality-Min": "90",
        })
    gateway.handle = answer
    async with openai_usage.usage_http_client() as client:
        async with openai_usage.evidence_generation():
            reply = await client.post(GATEWAY+"/responses",json={"model":"test-model","input":"synthetic"})
    assert reply.status_code == 200
    assert [r.url.path for r in calls] == ["/api/v1/openai/responses","/api/v1/canary-feedback"]
    assert "llmops_canary_feedback_unavailable error=ReadTimeout" in caplog.text
    assert KEY not in caplog.text
