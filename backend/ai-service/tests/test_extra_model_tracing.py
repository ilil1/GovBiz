import asyncio
import json

import pytest

from app.application_preparation.agent import ApplicationPreparationAgent
from app.application_preparation.models import InterpretRequest
from app.gov_agent.agent import GovAgentSupervisor
from app.gov_agent.models import GovAgentRequest
from app.tracing import LLMTracing
from tests.application_preparation.model_fixture import make_model
from tests.application_preparation.test_interpretation import request_data, selection_data
from tests.langchain_stub import ResponsesChatStub, response_message
from tests.support_program_evidence.test_tracing import trace_environment as trace_environment


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["application", "gov_agent"])
@pytest.mark.parametrize("outcome", ["completed", "failed", "timeout", "cancelled"])
async def test_model_trace_outcomes_and_no_private_content(trace_environment, kind, outcome):
    settings, exporter = trace_environment
    tracing = LLMTracing(settings)
    private = "비공개 모델 요청 텍스트"

    if kind == "application":
        options = {"http_status": 500} if outcome == "failed" else {"delay": 1} if outcome in {"timeout", "cancelled"} else {}
        model = make_model(selection_data(), **options)
        agent = ApplicationPreparationAgent(model=model, run_timeout_seconds=0.05 if outcome == "timeout" else 3, tracing=tracing)
        payload = request_data()
        payload["userMessage"] = private
        call = agent.interpret(InterpretRequest.model_validate(payload))
    else:
        async def delayed(_):
            await asyncio.sleep(1)
            return [response_message('{"action":"SEARCH"}')]

        output = [response_message('{"action":"SHELL"}')] if outcome == "failed" else [response_message('{"action":"SEARCH"}')]
        model = ResponsesChatStub([delayed if outcome in {"timeout", "cancelled"} else output])
        agent = GovAgentSupervisor(model=model.model, timeout_seconds=0.05 if outcome == "timeout" else 3, tracing=tracing)
        call = agent.decide(GovAgentRequest(message=private, hasSelectedProgram=False))

    try:
        if outcome == "cancelled":
            task = asyncio.create_task(call)
            await asyncio.sleep(0.02)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        elif outcome == "timeout":
            with pytest.raises(TimeoutError):
                await call
        elif outcome == "failed":
            with pytest.raises(Exception):
                await call
        else:
            await call
    finally:
        await tracing.close()

    spans = [span for span in exporter.get_finished_spans() if span.name == f"{kind}.model"]
    assert len(spans) == 1
    span = spans[0]
    assert span.attributes["langfuse.observation.metadata.outcome"] == outcome
    assert span.attributes["langfuse.observation.metadata.record_kind"] == "model_call"
    assert span.attributes.get("langfuse.observation.model.name")
    assert private not in json.dumps(span.to_json(), ensure_ascii=False)
    assert not span.events
