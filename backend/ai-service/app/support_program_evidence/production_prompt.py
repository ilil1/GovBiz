"""공고 답변 요청마다 해당 환경에 배포된 지시문을 한 번만 선택한다."""

import asyncio
from hashlib import sha256
from os import environ

import httpx
from langchain_openai import ChatOpenAI
from langfuse.api import AsyncLangfuseAPI
from langfuse.api.commons.errors.not_found_error import NotFoundError

from app.saas_traces import configured_sdk
from app.config import Settings, SettingsConfigurationError
from app.support_program_evidence.agent import SupportProgramEvidenceAnswerAgent
from app.support_program_evidence.answer_service import SupportProgramEvidenceAnswerService
from app.support_program_evidence.errors import SupportProgramEvidenceError
from app.tracing import LLMTracing


class ProductionEvidencePrompts:
    """기존 모델 연결을 공유하되 요청 간 Agent 지시문은 공유하지 않는다."""

    @classmethod
    def from_environment(
        cls, settings: Settings, model: ChatOpenAI, tracing: LLMTracing,
    ) -> "ProductionEvidencePrompts | None":
        enabled = environ.get("LLMOPS_PROMPT_RELEASES_ENABLED", "false").strip().lower()
        remote = environ.get("GOVBIZ_SAAS_EVIDENCE_PROMPT", "").strip()
        if remote:
            if enabled != "false" or not configured_sdk() or len(remote) > 80:
                raise SettingsConfigurationError("Choose a single prompt source and configure the SaaS SDK")
            return cls(settings, model, tracing, remote)
        if enabled == "false":
            return None
        if enabled != "true" or not settings.langfuse.enabled:
            raise SettingsConfigurationError(
                "LLMOPS_PROMPT_RELEASES_ENABLED must be true or false and requires LANGFUSE_ENABLED=true when active"
            )
        return cls(settings, model, tracing)

    def __init__(self, settings: Settings, model: ChatOpenAI, tracing: LLMTracing, remote: str = ""):
        self._model = model
        self._model_timeout = settings.llm_model_timeout_seconds
        self._run_timeout = settings.llm_run_timeout_seconds
        self._tracing = tracing

        self._sdk = configured_sdk() if remote else None
        if remote:
            self._name = remote
            return
        config = settings.langfuse
        assert config.base_url and config.public_key and config.secret_key
        self._name = f"govbiz-evidence-serving-{config.environment}"
        self._http = httpx.AsyncClient(timeout=2, follow_redirects=False, trust_env=False)
        self._api = AsyncLangfuseAPI(
            base_url=config.base_url.rstrip("/"), username=config.public_key,
            password=config.secret_key, httpx_client=self._http,
        )
    async def close(self) -> None:
        if not self._sdk:
            await self._http.aclose()

    async def _instructions(self) -> str | None:
        if self._sdk:
            row = await asyncio.to_thread(self._sdk.prompt, self._name)
            if (row["name"] != self._name or type(row["version"]) is not int or row["version"] < 1
                    or not isinstance(row["body"], str) or not row["body"].strip() or len(row["body"]) > 12000):
                raise ValueError
            return row["body"]
        options = {"max_retries": 0}
        try:
            prompt = await self._api.prompts.get(
                self._name, label="production", resolve=False, request_options=options,
            )
        except NotFoundError:
            # 배포 전에는 기본 지시문을 쓴다. 이미 버전이 있는데 라벨만 없으면 중단한다.
            page = await self._api.prompts.list(name=self._name, limit=100, request_options=options)
            if page.data or page.meta.total_items:
                raise ValueError
            return None
        release = prompt.config["govbiz_release"]
        if (prompt.name != self._name or prompt.type != "text" or "production" not in prompt.labels
                or type(release["previous_version"]) is not int
                or not 0 <= release["previous_version"] < prompt.version
                or not prompt.prompt.strip() or len(prompt.prompt) > 12000
                or sha256(prompt.prompt.encode()).hexdigest() != release["sha256"]):
            raise ValueError
        return prompt.prompt

    async def resolve(
        self, default: SupportProgramEvidenceAnswerService,
    ) -> SupportProgramEvidenceAnswerService:
        try:
            async with asyncio.timeout(2):
                instructions = await self._instructions()
        except Exception:
            # 외부 응답 원문이나 인증 정보가 오류 응답에 포함되지 않도록 한다.
            raise SupportProgramEvidenceError("EVIDENCE_PROMPT_UNAVAILABLE") from None
        if instructions is None:
            return default
        agent = SupportProgramEvidenceAnswerAgent(
            model=self._model, model_timeout_seconds=self._model_timeout,
            run_timeout_seconds=self._run_timeout, tracing=self._tracing, instructions=instructions,
        )
        return SupportProgramEvidenceAnswerService(agent, self._tracing)
