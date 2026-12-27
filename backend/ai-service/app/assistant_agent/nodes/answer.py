from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from app.assistant_agent.models import AssistantAgentAnswer, MultiTaskAnswer
from app.assistant_agent.nodes.common import request_payload, structured_call
from app.assistant_agent.prompts import ANSWER_INSTRUCTIONS
from app.assistant_agent.state import AgentState, ToolResult
from app.assistant_agent.tools import TASK_TOOLS, company_available


MAX_RECRUITMENTS_IN_DATA = 30


def data_block(results: list[ToolResult]) -> dict[str, Any]:
    """도구 결과를 답 모델이 읽는 한 덩어리로 합친다. 같은 도구를 여러 번 불렀으면 합치고 중복 id는 앞의 것을 남긴다."""
    data: dict[str, Any] = {"companyProfile": None, "recruitments": [], "savedPrograms": [], "errors": []}
    seen_recruitments: set[Any] = set()
    for result in results:
        if not result["ok"]:
            data["errors"].append(result["name"])
            continue
        if result["name"] == "get_my_company_profile" and isinstance(result["data"], dict):
            data["companyProfile"] = result["data"]
        elif result["name"] == "search_partner_recruitments" and isinstance(result["data"], list):
            for item in result["data"]:
                if isinstance(item, dict) and item.get("id") not in seen_recruitments and len(data["recruitments"]) < MAX_RECRUITMENTS_IN_DATA:
                    seen_recruitments.add(item.get("id"))
                    data["recruitments"].append(item)
        elif result["name"] == "list_saved_programs" and isinstance(result["data"], list):
            data["savedPrograms"] = [item for item in result["data"] if isinstance(item, dict)]
    return data


TASK_LABELS = {"SAVED_PROGRAMS": "관심 공고", "COMPANY_PROFILE": "내 기업 정보", "PARTNER_MATCH": "파트너 검색"}


async def _multi_answer(state: AgentState, model: BaseChatModel) -> dict:
    """성공한 작업만 모델이 요약한다. 누락·실패한 조회를 빈 목록으로 오인하지 않게 한다."""
    request = state["request"]
    tasks = state["classification"].tasks
    results = state.get("tool_results", [])
    done = {item["name"]: item["ok"] for item in results}
    texts: dict[str, str] = {}
    for task in tasks:
        if task == "PARTNER_MATCH" and not company_available(request.principal, results):
            texts[task] = "기업을 등록한 뒤 맞는 모집글을 찾을 수 있습니다."
        elif any(done.get(name) is False for name in TASK_TOOLS[task]):
            texts[task] = "조회에 실패했습니다. 잠시 후 다시 요청해 주세요."
        elif not all(name in done for name in TASK_TOOLS[task]):
            texts[task] = "질문당 도구 호출 한도에 도달했습니다. 따로 요청해 주세요."
    ready = [task for task in tasks if task not in texts]
    counts = {}
    cards = []
    if ready:
        names = {name for task in ready for name in TASK_TOOLS[task]}
        data = data_block([item for item in results if item["name"] in names])
        messages = [
            SystemMessage(ANSWER_INSTRUCTIONS),
            HumanMessage(request_payload(request, "answer", intent="MULTI_TASK", tasks=ready, data=data)),
        ]
        output, counts = await structured_call(model, MultiTaskAnswer, messages)
        if (output is None or sorted(item.task for item in output.answers) != sorted(ready)
                or len({(c.kind, c.id) for c in output.cards}) != len(output.cards)):
            return {"answer_output": None, "answer_attempts": 1, **counts}
        texts.update({item.task: item.text for item in output.answers})
        cards = output.cards
    combined = "\n".join(f"{TASK_LABELS[task]} · {texts[task]}" for task in tasks)
    answer = AssistantAgentAnswer(answer=combined, cards=cards, navigation="NONE")
    return {"answer_output": answer, "answer_attempts": 1, **counts}


async def answer(state: AgentState, *, model: BaseChatModel) -> dict:
    """도구 결과만 근거로 구조화 답을 만든다. 스키마에 맞지 않으면 None을 남겨 verify가 재시도·강등을 정한다."""
    request = state["request"]
    classification = state["classification"]
    if classification.intent == "MULTI_TASK":
        return await _multi_answer(state, model)
    results = state.get("tool_results", [])
    data = data_block(results)
    if classification.intent == "PARTNER_MATCH":
        data["searchPerformed"] = any(r["name"] == "search_partner_recruitments" for r in results)
    messages = [
        SystemMessage(ANSWER_INSTRUCTIONS),
        HumanMessage(request_payload(
            request, "answer", intent=classification.intent, accountTopic=classification.account_topic,
            data=data,
        )),
    ]
    parsed, counts = await structured_call(model, AssistantAgentAnswer, messages)
    return {"answer_output": parsed, "answer_attempts": 1, **counts}
