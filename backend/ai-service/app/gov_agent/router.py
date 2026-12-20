from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from openai import APITimeoutError, OpenAIError
from pydantic import Field

from app.ai_security import inspect_input
from app.gov_agent.agent import GovAgentSupervisor
from app.gov_agent.models import GovAgentDecision, GovAgentRequest

router = APIRouter(prefix="/internal/v1/gov-agent", tags=["internal"])


def get_supervisor(request: Request) -> GovAgentSupervisor:
    return request.app.state.container.gov_agent_supervisor


class GovAgentRoutingResult(GovAgentDecision):
    # 모델 출력 스키마와 분리한다. 후속 공고 질문과 운영 표본에는 검사한 값만 재사용한다.
    masked_input: GovAgentRequest | None = Field(default=None, alias="maskedInput", exclude_if=lambda v: v is None)


@router.post("/decide", response_model=GovAgentRoutingResult)
async def decide(
    payload: GovAgentRequest, supervisor: Annotated[GovAgentSupervisor, Depends(get_supervisor)],
) -> GovAgentRoutingResult:
    safe = await inspect_input(
        payload, "message", "search_query", "pending_search_question", previous_message=payload.pending_search_question,
    )
    try:
        decision = await supervisor.decide(safe)
        return GovAgentRoutingResult(
            action=decision.action, partner_conditions=decision.partner_conditions,
            masked_input=safe if safe != payload else None,
        )
    except (APITimeoutError, TimeoutError) as error:
        raise HTTPException(status_code=504, detail="Gov agent decision timed out.") from error
    except (OpenAIError, ValueError) as error:
        raise HTTPException(status_code=503, detail="Gov agent decision is unavailable.") from error
