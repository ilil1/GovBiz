from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from app.assistant_agent.errors import AssistantAgentError
from app.assistant_agent.nodes.common import request_payload, usage_update
from app.assistant_agent.prompts import PLAN_INSTRUCTIONS
from app.assistant_agent.state import AgentState
from app.assistant_agent.tools import CoreToolClient, build_tools, next_tool


async def plan(state: AgentState, *, model: BaseChatModel, tool_client: CoreToolClient, max_tool_calls: int) -> dict:
    """인자 없는 조회는 직접 구성하고, 기업 정보 확인 후에만 모델에 모집글 검색 조건을 요청한다."""
    request = state["request"]
    principal = request.principal
    if principal is None:
        raise AssistantAgentError("plan requires a principal")
    results = state.get("tool_results", [])
    _, tool = next_tool(build_tools(tool_client, principal), state["classification"], principal, results)
    if tool is None or len(results) >= max_tool_calls:
        return {"pending_tool_calls": []}
    if tool.name != "search_partner_recruitments":
        return {"pending_tool_calls": [{
            "name": tool.name, "args": {}, "id": f"task_{len(results)}", "type": "tool_call",
        }]}

    profile = next(r["data"] for r in results if r["name"] == "get_my_company_profile")
    previous = next((r["args"] for r in results if r["name"] == tool.name), None)
    messages = [
        SystemMessage(PLAN_INSTRUCTIONS),
        HumanMessage(request_payload(
            request, "partner_search", intent="PARTNER_MATCH", companyProfile=profile, previousSearch=previous,
        )),
    ]
    response = await model.bind_tools([tool], tool_choice=tool.name, parallel_tool_calls=False).ainvoke(messages)
    if not isinstance(response, AIMessage) or not response.tool_calls or response.invalid_tool_calls:
        raise AssistantAgentError("expected a partner search call")
    calls = response.tool_calls
    if previous and len(calls) == 1 and calls[0]["name"] == tool.name:
        # Core는 null과 빈 문자열을 모두 생략한다. 실제로 조건 하나를 뺀 경우만 재검색한다.
        before = {k: v for k, v in previous.items() if v}
        after = {k: v for k, v in calls[0]["args"].items() if v}
        if len(after) != len(before) - 1 or any(before.get(k) != v for k, v in after.items()):
            return {"pending_tool_calls": [], **usage_update(response)}
    return {"pending_tool_calls": calls, **usage_update(response)}


def route_after_plan(state: AgentState) -> str:
    return "tools" if state.get("pending_tool_calls") else "answer"
