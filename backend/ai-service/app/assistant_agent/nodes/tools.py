import logging
from contextlib import nullcontext
from time import perf_counter

from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool

from app.ai_security import inspect_tool_calls, inspect_tool_replies, tool_task
from app.assistant_agent.errors import AssistantAgentError
from app.assistant_agent.state import AgentState, ToolResult
from app.assistant_agent.tools import CoreToolClient, build_tools, next_tool
from app.tracing import LLMTracing


logger = logging.getLogger(__name__)


async def run_tools(
    state: AgentState, *, tool_client: CoreToolClient, max_tool_calls: int, tracing: LLMTracing | None = None,
) -> dict:
    """실행 직전에도 현재 단계의 허용 도구 하나만 NeMo에 전달한다."""
    principal = state["request"].principal
    if principal is None:
        raise AssistantAgentError("tools require a principal")
    registered = build_tools(tool_client, principal)
    results = state.get("tool_results", [])
    task, tool = next_tool(registered, state["classification"], principal, results)
    calls = state.get("pending_tool_calls", [])
    if tool is None or not calls or len(results) >= max_tool_calls:
        raise AssistantAgentError("invalid tool execution step")
    token = tool_task.set(task)
    try:
        # 모델이 여러 호출을 제안해도 위반 사유는 기록하고 어느 것도 실행하지 않는다.
        await inspect_tool_calls(calls, [convert_to_openai_tool(tool)], {item.name for item in registered})
        if len(calls) != 1:
            raise AssistantAgentError("expected exactly one tool call")
        result = await _execute(tool, calls[0], tracing)
        return {"tool_results": [result], "pending_tool_calls": []}
    finally:
        tool_task.reset(token)


async def _execute(tool: StructuredTool, call: dict, tracing: LLMTracing | None) -> ToolResult:
    started = perf_counter()
    try:
        with tracing.observation("assistant.tool", metadata={"tool": tool.name}) if tracing else nullcontext():
            message = await tool.ainvoke(call)
            if not isinstance(message, ToolMessage):
                raise AssistantAgentError("tool must return a ToolMessage")
    except Exception as error:  # noqa: BLE001 - 조회·본문 검사 실패는 해당 작업에만 표시한다.
        logger.warning("assistant_agent_tool_failed name=%s error_type=%s", tool.name, type(error).__name__)
        return ToolResult(name=tool.name, args=dict(call["args"]), ms=round((perf_counter() - started) * 1000), ok=False, data=None)

    # 실제 응답의 연결 오류는 조회 실패로 바꾸지 않고 다음 모델 호출 전에 중단한다.
    ms = round((perf_counter() - started) * 1000)
    await inspect_tool_replies(
        [call], [{"role": "tool", "tool_call_id": message.tool_call_id, "name": message.name, "content": message.content}],
    )
    return ToolResult(name=tool.name, args=dict(call["args"]), ms=ms, ok=True, data=message.artifact)


def route_after_tools(state: AgentState, *, max_tool_calls: int) -> str:
    results = state.get("tool_results", [])
    if len(results) >= max_tool_calls:
        return "answer"
    if state["classification"].intent == "MULTI_TASK":
        return "plan"
    return "plan" if results[-1]["ok"] else "answer"
