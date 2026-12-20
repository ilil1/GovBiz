import asyncio
import json
import logging
from contextlib import nullcontext
from time import perf_counter
from typing import Any

from langchain_core.messages import ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from app.ai_security import inspect_tool_calls, inspect_tool_replies
from app.assistant_agent.errors import AssistantAgentError
from app.assistant_agent.state import AgentState, ToolResult
from app.assistant_agent.tools import CoreToolClient, build_tools, tools_for_intent
from app.tracing import LLMTracing


logger = logging.getLogger(__name__)


async def run_tools(
    state: AgentState, *, tool_client: CoreToolClient, max_tool_calls: int, tracing: LLMTracing | None = None,
) -> dict:
    """한 턴의 호출과 응답을 각각 묶어서 검사한다. 일반 조회 실패는 ok=false로 남긴다."""
    principal = state["request"].principal
    if principal is None:
        raise AssistantAgentError("tools require a principal")
    registered = build_tools(tool_client, principal)
    tools = {tool.name: tool for tool in tools_for_intent(registered, state["classification"])}
    schemas = [convert_to_openai_tool(tool) for tool in tools.values()]
    calls = state.get("pending_tool_calls", [])

    # 모델이 제안한 호출 전체를 먼저 확인한다. 거부된 인자를 다음 모델 요청에 다시 넣지 않는다.
    await inspect_tool_calls(calls, schemas, {tool.name for tool in registered})

    async def run(call: dict[str, Any]) -> tuple[ToolMessage, ToolResult]:
        started = perf_counter()
        ok = False
        data: Any = None
        try:
            with tracing.observation("assistant.tool", metadata={"tool": call["name"]}) if tracing else nullcontext():
                message = await tools[call["name"]].ainvoke(call)
                if not isinstance(message, ToolMessage):
                    raise AssistantAgentError("tool must return a ToolMessage")
                ok = True
                data = message.artifact
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - 도구 실패는 답을 강등할 뿐 요청을 실패시키지 않는다.
            # 도구 이름과 오류 종류만 남긴다. 인자·응답 본문은 남기지 않는다.
            logger.warning("assistant_agent_tool_failed name=%s error_type=%s", call["name"], type(error).__name__)
            message = ToolMessage(
                content=json.dumps({"error": "TOOL_FAILED"}), tool_call_id=call["id"], name=call["name"], status="error",
            )
        ms = round((perf_counter() - started) * 1000)
        return message, ToolResult(name=call["name"], args=dict(call["args"]), ms=ms, ok=ok, data=data)

    outcomes = await asyncio.gather(*(run(call) for call in calls))
    # 합성한 TOOL_FAILED는 실제 응답이 아니다. 검사에 실패한 묶음은 모델이나 그래프 상태로 전달하지 않는다.
    replies = [(call, message) for call, (message, result) in zip(calls, outcomes, strict=True) if result["ok"]]
    if replies:
        await inspect_tool_replies(
            [call for call, _ in replies],
            [{"role": "tool", "tool_call_id": m.tool_call_id, "name": m.name, "content": m.content} for _, m in replies],
        )
    return {
        "messages": [message for message, _ in outcomes],
        "tool_results": [result for _, result in outcomes],
        "pending_tool_calls": [],
    }


def route_after_tools(state: AgentState, *, max_tool_calls: int) -> str:
    results = state.get("tool_results", [])
    if len(results) < max_tool_calls and all(result["ok"] for result in results):
        return "plan"
    # 실패했거나 상한에 닿았으면 더 계획하지 않고 지금 자료로 답한다.
    return "answer"
