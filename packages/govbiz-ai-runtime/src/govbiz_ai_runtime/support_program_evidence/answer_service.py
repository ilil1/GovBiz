from pydantic import ValidationError
from uuid import uuid4

from govbiz_ai_runtime.support_program_evidence.agent import SupportProgramEvidenceAnswerAgent
from govbiz_ai_runtime.support_program_evidence.errors import SupportProgramEvidenceError
from govbiz_ai_runtime.config import LangfuseSettings
from govbiz_ai_runtime.tracing import LLMTracing
from govbiz_ai_runtime.support_program_evidence.models import (
    SupportProgramEvidenceAnswerRequest,
    SupportProgramEvidenceAnswerResponse,
)


class SupportProgramEvidenceAnswerService:
    """Agent 인용이 요청한 근거 청크 집합을 벗어나지 않도록 검증한다."""

    def __init__(self, agent: SupportProgramEvidenceAnswerAgent, tracing: LLMTracing | None = None) -> None:
        self._agent = agent
        self._tracing = tracing or LLMTracing(LangfuseSettings())

    async def answer(
        self,
        request: SupportProgramEvidenceAnswerRequest,
        *,
        trace_id: str | None = None,
        parent_span_id: str | None = None,
    ) -> SupportProgramEvidenceAnswerResponse:
        with self._tracing.observation(
            "evidence.answer", trace_id=trace_id or uuid4().hex, parent_span_id=parent_span_id,
            metadata={"prompt_sha256": self._agent.prompt_sha256},
        ) as observation:
            self._tracing.update(observation, metadata={
                "chunk_ids": [chunk.id for chunk in request.chunks], "chunk_count": len(request.chunks),
            })
            answer = await self._answer(request)
            self._tracing.update(observation, metadata={
                "outcome": "completed", "answer_status": answer.answer_status.value,
                "validation_passed": True, "citation_count": len(answer.citation_chunk_ids),
            })
            return answer

    async def _answer(self, request: SupportProgramEvidenceAnswerRequest) -> SupportProgramEvidenceAnswerResponse:
        output = await self._agent.answer(request)
        with self._tracing.observation(
            "evidence.validate_response", metadata={"prompt_sha256": self._agent.prompt_sha256}
        ):
            try:
                answer = SupportProgramEvidenceAnswerResponse.model_validate(
                    output.model_dump(by_alias=True)
                )
            except ValidationError as error:
                raise SupportProgramEvidenceError() from error
            eligible_chunk_ids = {chunk.id for chunk in request.chunks}
            if not set(answer.citation_chunk_ids).issubset(eligible_chunk_ids):
                raise SupportProgramEvidenceError()
            return answer
