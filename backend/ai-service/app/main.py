import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
import logging
import os

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from app import korean_pii, saas_metrics
from app.ai_guardrails import create_guardrails
from app.saas_traces import TraceSender, configured_sdk, enabled
from app.ai_security import SecurityMetricsMiddleware, router as security_router
from app.combination_review.router import router as combination_review_router
from app.application_preparation.agent import ApplicationPreparationAgent
from app.application_preparation.router import router as application_preparation_router
from app.assistant.agent import AssistantAgent
from app.assistant.router import router as assistant_router
from app.assistant_agent.router import router as assistant_agent_router
from app.assistant_agent.service import AssistantAgentService

from app.health.router import router as health_router
from app.gov_agent.router import router as gov_agent_router
from app.support_program_evidence.agent import SupportProgramEvidenceAnswerAgent
from app.support_program_evidence.router import router as support_program_evidence_router
from app.support_program_ranking.agent import SupportProgramRecommendationAgent
from app.support_program_ranking.router import router as support_program_rankings_router
from app.bootstrap import build_application_container
from app.canary_metrics import CanaryMetricsMiddleware
from app.config import Settings
from app.openai_usage import GATEWAY_PLACEHOLDER, OpenAIUsageMiddleware, gateway_enabled
from app.support_program_index.router import router as support_program_index_router
from app.support_program_conversation.agent import SupportProgramConversationAgent
from app.support_program_conversation.router import router as support_program_conversation_router


def create_app(
    *,
    settings: Settings | None = None,
    support_program_recommendation_agent: SupportProgramRecommendationAgent | None = None,
    support_program_evidence_answer_agent: SupportProgramEvidenceAnswerAgent | None = None,
    support_program_conversation_agent: SupportProgramConversationAgent | None = None,
    application_preparation_agent: ApplicationPreparationAgent | None = None,
    assistant_agent: AssistantAgent | None = None,
    assistant_agent_service: AssistantAgentService | None = None,
) -> FastAPI:
    """FastAPI 객체를 조립하는 애플리케이션 팩토리다."""
    if settings is None:
        settings = (Settings.from_environment(openai_api_key=GATEWAY_PLACEHOLDER)
                    if gateway_enabled() else Settings.from_environment())
    container = build_application_container(
        settings,
        support_program_recommendation_agent=support_program_recommendation_agent,
        support_program_evidence_answer_agent=support_program_evidence_answer_agent,
        support_program_conversation_agent=support_program_conversation_agent,
        application_preparation_agent=application_preparation_agent,
        assistant_agent=assistant_agent,
        assistant_agent_service=assistant_agent_service,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncGenerator[None]:
        # Uvicorn 기본 설정은 app 로그를 출력하지 않는다. 외부 라이브러리의 로그 수준은 유지한다.
        application_logger = logging.getLogger("app")
        application_logger.setLevel(logging.INFO)
        if not application_logger.hasHandlers():
            handler = logging.StreamHandler()
            handler.set_name("govbiz_application")
            handler.setLevel(logging.INFO)
            handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
            application_logger.addHandler(handler)
        try:
            await asyncio.to_thread(korean_pii.load_model)
            async with create_guardrails() as guardrails:
                application.state.security_rails = guardrails
                sdk = configured_sdk()
                application.state.saas_requests = TraceSender(sdk) if sdk and enabled("REQUESTS") else None
                daily = asyncio.create_task(saas_metrics.schedule(sdk)) if sdk and enabled("DAILY") else None
                try:
                    yield
                finally:
                    if daily:
                        daily.cancel()
                        await asyncio.gather(daily, return_exceptions=True)
                    if application.state.saas_requests:
                        await application.state.saas_requests.close()
                    application.state.saas_requests = None
        finally:
            application.state.security_rails = None
            await application.state.container.close()

    application = FastAPI(
        title="GovBiz AI Service",
        description="GovBiz Core API가 내부에서 호출하는 AI 분석 서비스",
        version="0.1.0",
        lifespan=lifespan,
    )
    application.state.container = container

    @application.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _error: RequestValidationError) -> JSONResponse:
        # 요청 검증은 Presidio보다 먼저 실행된다. 기본 오류의 input·ctx·사용자 필드명을 반환하지 않는다.
        return JSONResponse(status_code=422, content={"detail": {"code": "INVALID_REQUEST"}})

    application.add_middleware(OpenAIUsageMiddleware)
    application.add_middleware(SecurityMetricsMiddleware)
    if os.getenv("GOVBIZ_CANARY_METRICS") == "true":
        application.add_middleware(CanaryMetricsMiddleware)
    application.include_router(health_router)
    application.include_router(security_router)
    application.include_router(gov_agent_router)
    application.include_router(combination_review_router)
    application.include_router(application_preparation_router)
    application.include_router(support_program_rankings_router)
    application.include_router(support_program_index_router)
    application.include_router(support_program_evidence_router)
    application.include_router(support_program_conversation_router)
    application.include_router(assistant_router)
    application.include_router(assistant_agent_router)
    return application
