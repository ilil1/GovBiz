from dataclasses import replace
from hashlib import sha256
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import LangfuseSettings, SettingsConfigurationError
from app.main import create_app
from app.support_program_evidence.prompt import SUPPORT_PROGRAM_EVIDENCE_ANSWER_INSTRUCTIONS
from app.tracing import LLMTracing
from tests.langchain_stub import ResponsesChatStub, response_message
from tests.support_program_evidence.test_agent import valid_selection
from tests.support_program_evidence.test_router import TEST_SETTINGS, valid_answer_body


NAME = "govbiz-evidence-serving-development"
ENDPOINT = "/internal/v1/support-program-evidence/answers"


def version(number, text):
    return {
        "name": NAME, "type": "text", "version": number, "prompt": text,
        "labels": ["production"], "tags": [],
        "config": {"govbiz_release": {
            "previous_version": number - 1, "sha256": sha256(text.encode()).hexdigest(),
        }},
    }


@pytest.fixture
def serving(monkeypatch):
    monkeypatch.setenv("LLMOPS_PROMPT_RELEASES_ENABLED", "true")
    requests = []
    replies = []
    model = ResponsesChatStub([[response_message(valid_selection().model_dump_json(by_alias=True))]] * 4)
    config = LangfuseSettings(enabled=True, base_url="http://langfuse.test", public_key="pk-lf-demo",
                              secret_key="sk-lf-demo", environment="development")
    settings = replace(TEST_SETTINGS, langfuse=config)

    def read(request):
        requests.append(request)
        return replies.pop(0)

    # Use the installed SDK and application wiring, with offline HTTP transports at both edges.
    tracing = LLMTracing(LangfuseSettings())
    monkeypatch.setattr("app.bootstrap.LLMTracing", lambda _: tracing)
    monkeypatch.setattr("app.bootstrap.ChatOpenAI", lambda **kwargs: model.model)
    from app.support_program_evidence import production_prompt
    original = production_prompt.ProductionEvidencePrompts.__init__
    async_client = httpx.AsyncClient

    def build(self, settings, general_model, tracing):
        with patch.object(httpx, "AsyncClient", side_effect=lambda **kw: async_client(
            transport=httpx.MockTransport(read), **kw,
        )):
            original(self, settings, general_model, tracing)

    monkeypatch.setattr(production_prompt.ProductionEvidencePrompts, "__init__", build)
    app = create_app(settings=settings)
    with TestClient(app) as client:
        yield client, model, replies, requests


def test_managed_prompts_require_langfuse(monkeypatch):
    monkeypatch.setenv("LLMOPS_PROMPT_RELEASES_ENABLED", "true")
    with pytest.raises(SettingsConfigurationError, match="LANGFUSE_ENABLED"):
        create_app(settings=TEST_SETTINGS)


def test_default_switch_and_rollback_change_only_subsequent_evidence_requests(serving):
    client, model, replies, requests = serving
    replies.extend([
        httpx.Response(404, json={"message": "Not found"}),
        httpx.Response(200, json={"data": [], "meta": {"totalItems": 0, "totalPages": 0, "page": 1, "limit": 100}}),
        httpx.Response(200, json=version(1, "첫 버전")),
        httpx.Response(200, json=version(2, "다음 버전")),
        httpx.Response(200, json=version(3, "첫 버전")),
    ])
    for _ in range(4):
        response = client.post(ENDPOINT, json=valid_answer_body())
        assert response.status_code == 200, response.text
    assert [item.system_instructions for item in model.calls] == [
        SUPPORT_PROGRAM_EVIDENCE_ANSWER_INSTRUCTIONS, "첫 버전", "다음 버전", "첫 버전",
    ]
    assert all(request.method == "GET" for request in requests)
    assert all(request.url.path.endswith("/" + NAME) and request.url.params["label"] == "production"
               and request.url.params["resolve"] == "false" for request in (requests[0], *requests[2:]))


@pytest.mark.parametrize("fault", ["tampered", "draft", "outage", "missing_label"])
def test_invalid_production_version_stops_before_model_call(serving, fault):
    client, model, replies, _ = serving
    item = version(1, "입력 지침")
    if fault == "outage":
        replies.append(httpx.Response(503, json={"message": "offline"}))
    elif fault == "missing_label":
        replies.extend([
            httpx.Response(404, json={"message": "Label not found"}),
            httpx.Response(200, json={"data": [], "meta": {"totalItems": 1, "totalPages": 1, "page": 1, "limit": 100}}),
        ])
    else:
        item.update({"labels": ["latest"]} if fault == "draft" else {"prompt": "변경된 지침"})
        replies.append(httpx.Response(200, json=item))
    response = client.post(ENDPOINT, json=valid_answer_body())
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "EVIDENCE_PROMPT_UNAVAILABLE"
    assert not model.calls
