"""요청마다 OpenAI 호출의 모델·처리 등급·토큰을 모아 Core에 응답 헤더로 돌려준다.

공유 OpenAI HTTP 클라이언트의 응답 훅이 Responses·Chat Completions·Embeddings 응답 본문의 ``usage``를 읽어 지금 요청의 목록에
더하고, ASGI 미들웨어가 응답을 보내기 직전에 (모델, 처리 등급)별 합계를 ``X-GovBiz-OpenAI-Usage`` 헤더(JSON)로 붙인다.
스트리밍 호출은 없어 본문을 미리 읽어도 SDK가 같은 본문을 그대로 쓴다. 비용 계산과 저장은 Core가 맡는다.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable, MutableMapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import urlsplit

import httpx
import httpx2
from fastapi.responses import JSONResponse
from openai import DefaultAsyncHttpxClient, OpenAIError
from opentelemetry.trace import TraceFlags, get_current_span

from app.config import SettingsConfigurationError
from app.saas_traces import TraceSender, configured_sdk, enabled, model_step, request_event
from app.support_program_evidence.errors import SupportProgramEvidenceError

USAGE_HEADER = "x-govbiz-openai-usage"
_USAGE_PATHS = ("/responses", "/chat/completions", "/embeddings")
_calls: ContextVar[list[dict[str, Any]] | None] = ContextVar("openai_usage_calls", default=None)
# LangGraph 병렬 작업에서도 같은 요청의 차단 결과만 공유한다.
_blocks: ContextVar[list[str] | None] = ContextVar("llmops_blocks", default=None)
_evidence_calls: ContextVar[list | None] = ContextVar("evidence_calls", default=None)
GATEWAY_PLACEHOLDER = "gateway-auth-at-transport"
logger = logging.getLogger(__name__)

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]


def gateway_enabled() -> bool:
    flag = os.getenv("GOVBIZ_SAAS_GATEWAY_ENABLED", "false").lower()
    if flag not in {"true", "false"}:
        raise SettingsConfigurationError("GOVBIZ_SAAS_GATEWAY_ENABLED must be true or false")
    return flag == "true"


def openai_connection(provider_key: str, client) -> dict[str, str]:
    if isinstance(client, _GatewayClient):
        # Gateway 키는 SDK·LangChain 설정에 넣지 않고 승인된 요청을 보낼 때만 붙인다.
        return {"api_key": GATEWAY_PLACEHOLDER, "base_url": str(client.base_url)}
    if gateway_enabled():
        raise SettingsConfigurationError("An enabled LLMOps gateway requires the shared HTTP client")
    return {"api_key": provider_key}


def _gateway_routes() -> dict[str, str]:
    value = os.getenv("GOVBIZ_SAAS_GATEWAY_ROUTES", "")
    routes = {}
    for entry in value.split(",") if value else ():
        model, _, policy = entry.partition("=")
        if (
            not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,99}", model)
            or model in routes or model.startswith("text-embedding-")
            or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", policy)
            or policy.startswith(("sk-", "gw_", "llm_"))
        ):
            raise SettingsConfigurationError("Invalid GOVBIZ_SAAS_GATEWAY_ROUTES")
        routes[model] = policy
    return routes


def usage_http_client() -> httpx.AsyncClient:
    """Gateway 모드에서는 SDK 인증과 요청 추적 설정까지 유효해야 기동할 수 있다."""
    sdk = configured_sdk()
    deployment = os.getenv("GOVBIZ_SAAS_EVIDENCE_DEPLOYMENT", "")
    if deployment and (
        not gateway_enabled() or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", deployment)
        or deployment.startswith(("sk-", "gw_", "llm_"))
        or os.getenv("GOVBIZ_SAAS_EVIDENCE_PROMPT", "").strip()
        or os.getenv("LLMOPS_PROMPT_RELEASES_ENABLED", "false").strip().lower() != "false"
    ):
        raise SettingsConfigurationError("공고 답변 배포에는 유효한 배포명과 Gateway 단일 프롬프트 설정이 필요합니다.")
    if gateway_enabled():
        url = os.getenv("GOVBIZ_SAAS_URL", "").rstrip("/")
        key = os.getenv("GOVBIZ_SAAS_GATEWAY_KEY", "")
        try:
            parsed = urlsplit(url)
            if (
                sdk is None or not enabled("REQUESTS")
                or not re.fullmatch(r"gw_[a-zA-Z0-9_-]+", key)
                or not re.fullmatch(r"llm_[a-zA-Z0-9_-]+", os.getenv("GOVBIZ_SAAS_API_KEY", ""))
                or parsed.username is not None or parsed.port == 0 or not parsed.hostname
                or any(c.isspace() or not c.isprintable() for c in url)
                or any(c in url for c in ("?", "#", "\\"))
                or httpx.URL(url).host != parsed.hostname
            ):
                raise ValueError
            return _GatewayClient(url + "/api/v1/openai/", key, _gateway_routes(), deployment)
        except (ValueError, httpx.InvalidURL):
            raise SettingsConfigurationError("Invalid LLMOps gateway or request trace configuration") from None
    if sdk is not None:
        return _MonitoredClient(sdk)
    return DefaultAsyncHttpxClient(event_hooks={"response": [record_openai_usage]})


async def record_openai_usage(response: httpx.Response) -> None:
    """성공한 OpenAI 응답의 사용량을 지금 요청 목록에 더한다. 요청 밖의 호출과 사용량이 없는 응답은 건너뛴다."""
    calls = _calls.get()
    if calls is None or response.status_code != 200 or not response.request.url.path.endswith(_USAGE_PATHS):
        return
    if not response.headers.get("content-type", "").startswith("application/json"):
        return
    await response.aread()
    try:
        call = usage_of(response.json())
    except ValueError:
        call = None
    if call is None:
        logger.warning("openai_usage_missing path=%s", response.request.url.path)
        return
    context = get_current_span().get_span_context()
    if context.is_valid and context.trace_flags & TraceFlags.SAMPLED:
        call["traceId"] = f"{context.trace_id:032x}"
    calls.append(call)
    if response.request.extensions.get("govbiz_monitor"):
        response.extensions["govbiz_usage"] = call


def usage_of(body: Any) -> dict[str, Any] | None:
    """입력에 포함된 캐시 읽기·쓰기를 구분한다. 쓰기 미보고는 0이 아닌 미확정으로 보낸다."""
    if not isinstance(body, dict) or not isinstance(body.get("usage"), dict) or not isinstance(body.get("model"), str):
        return None
    usage = body["usage"]
    if "input_tokens" in usage:  # Responses
        input_tokens, output_tokens = usage.get("input_tokens"), usage.get("output_tokens", 0)
        details = usage.get("input_tokens_details") or {}
    else:  # Chat Completions, Embeddings
        input_tokens, output_tokens = usage.get("prompt_tokens"), usage.get("completion_tokens", 0)
        details = usage.get("prompt_tokens_details") or {}
    if not isinstance(details, dict):
        return None
    reported_cached = details.get("cached_tokens")
    cached = 0 if reported_cached is None else reported_cached
    values = (input_tokens, cached, output_tokens or 0)
    if not all(isinstance(value, int) and not isinstance(value, bool) and value >= 0 for value in values):
        return None
    if cached > input_tokens:
        return None
    embedding = body.get("object") == "list" and body["model"].startswith("text-embedding-")
    cache_write = details.get("cache_write_tokens")
    cache_write_12h = None
    if cache_write is not None:
        if not isinstance(cache_write, int) or isinstance(cache_write, bool) or not 0 <= cache_write <= input_tokens - cached:
            return None
        # Responses/Chat은 현재 30m TTL만 지원하며 이 값은 일반 입력과 중복 과금하지 않는다.
        # 응답에 알 수 없는 TTL이 추가되면 임의로 30m 가격을 적용하지 않는다.
        options = body.get("prompt_cache_options") or {}
        if isinstance(options, dict) and options.get("ttl") in (None, "30m"):
            cache_write_12h = 0
        else:
            cache_write = None
    elif embedding:
        # Embeddings는 프롬프트 캐시를 사용하지 않는다.
        cache_write, cache_write_12h = 0, 0
    if not embedding and reported_cached is None:
        # 기존 읽기 합계 계약은 유지하되, 읽기 미보고를 완전한 토큰 분할로 가격 계산하지 않게 한다.
        cache_write, cache_write_12h = None, None
    tier = body.get("service_tier")
    return {
        "model": body["model"],
        "serviceTier": tier if isinstance(tier, str) and tier else "default",
        "inputTokens": values[0],
        "cachedInputTokens": cached,
        "cacheWriteInputTokens": cache_write,
        "cacheWrite12hInputTokens": cache_write_12h,
        "outputTokens": values[2],
    }


def usage_header(calls: list[dict[str, Any]]) -> str:
    """(모델, 처리 등급)별 호출 수와 토큰 합계를 짧은 JSON 배열로 만든다."""
    totals: dict[tuple[str, str], dict[str, Any]] = {}
    for call in calls:
        key = (call["model"], call["serviceTier"])
        total = totals.setdefault(key, {
            "model": key[0], "serviceTier": key[1], "calls": 0, "inputTokens": 0, "cachedInputTokens": 0, "outputTokens": 0,
            "cacheWriteInputTokens": 0, "cacheWrite12hInputTokens": 0,
        })
        total["calls"] += 1
        for name in ("inputTokens", "cachedInputTokens", "outputTokens"):
            total[name] += call[name]
        for name in ("cacheWriteInputTokens", "cacheWrite12hInputTokens"):
            value = call.get(name)
            total[name] = total[name] + value if total[name] is not None and value is not None else None
    return json.dumps(list(totals.values()), separators=(",", ":"), ensure_ascii=True)


class OpenAIUsageMiddleware:
    """HTTP 요청마다 사용량 목록을 열고, 응답 머리에 그 요청이 쓴 OpenAI 사용량 헤더를 붙인다."""

    def __init__(self, app: Callable[[Scope, Receive, Send], Awaitable[None]]) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        calls: list[dict[str, Any]] = []
        token = _calls.set(calls)
        blocks: list[str] = []
        budget = _blocks.set(blocks)
        started = False

        async def send_with_usage(message: Message) -> None:
            if message["type"] == "http.response.start" and calls:
                headers = list(message.get("headers", []))
                headers.append((USAGE_HEADER.encode("ascii"), usage_header(calls).encode("ascii")))
                # Core에서 부모를 전달하지 않는 두 경로만 AI 자체 추적에 연결한다.
                if scope["path"] in {"/internal/v1/gov-agent/decide", "/internal/v1/support-program-conversation/interpret"}:
                    trace_ids = {call.get("traceId") for call in calls}
                    if len(trace_ids) == 1 and None not in trace_ids:
                        headers.append((b"x-govbiz-usage-trace-id", trace_ids.pop().encode("ascii")))
                message = {**message, "headers": headers}
            await send(message)

        async def send_unless_blocked(message: Message) -> None:
            nonlocal started
            if started or not blocks:
                started = True
                await send_with_usage(message)

        try:
            try:
                await self.app(scope, receive, send_unless_blocked)
            except Exception:
                if not blocks or started:
                    raise
            # 서비스별 503 변환이나 일부 작업만 성공한 응답도 예산 차단을 숨기지 않는다.
            if blocks and not started:
                response = JSONResponse({"detail": {"code": "LLMOPS_" + blocks[0].upper()}}, status_code=429)
                await response(scope, receive, send_with_usage)
        finally:
            _blocks.reset(budget)
            _calls.reset(token)


@asynccontextmanager
async def evidence_generation():
    """공고 답변 한 건의 형식·인용 검증만 해당 모델 호출에 연결한다."""
    calls = []
    token = _evidence_calls.set(calls)
    passed = None
    try:
        yield
        passed = True
    except SupportProgramEvidenceError:
        passed = False
        raise
    finally:
        _evidence_calls.reset(token)
        if passed is not None and len(calls) == 1:
            client, event_id = calls[0]
            await client.report_validation(event_id, passed)


class _GatewayClient(DefaultAsyncHttpxClient):
    """인증한 모델 호출과 자체 검증 결과만 Gateway에 보내고 외부 헤더와 리다이렉트는 전달하지 않는다."""

    def __init__(self, base_url: str, key: str, routes: dict[str, str], deployment: str):
        super().__init__(base_url=base_url, follow_redirects=False, trust_env=False,
                         event_hooks={"response": [record_openai_usage]})
        self._key = key
        self._routes = routes
        self._deployment = deployment
        self._operations = {
            self.base_url.join(path[1:]): "openai." + path[1:].replace("/", ".") for path in _USAGE_PATHS
        }

    async def report_validation(self, event_id: str, passed: bool) -> None:
        try:
            async with asyncio.timeout(1):
                request = self.build_request(
                    "POST", self.base_url.join("../canary-feedback"),
                    headers={"Authorization": "Bearer " + self._key},
                    json={"event_id": str(uuid.UUID(event_id)), "passed": passed}, timeout=1,
                )
                response = await super().send(request, follow_redirects=False, auth=None)
                if not response.is_success:
                    logger.warning("llmops_canary_feedback_unavailable status=%s", response.status_code)
        except (TimeoutError, httpx2.HTTPError, ValueError) as exc:
            # 검증 전송 오류가 기존 답변 또는 검증 예외를 바꾸지 않도록 원인 유형만 남긴다.
            logger.warning("llmops_canary_feedback_unavailable error=%s", type(exc).__name__)

    async def send(self, request, **kwargs):
        operation = self._operations.get(request.url)
        if not operation or request.method != "POST":
            raise OpenAIError("Unsupported LLMOps gateway request")
        blocks = _blocks.get()
        if blocks:
            raise OpenAIError("LLMOps request blocked")
        headers = {
            "Authorization": "Bearer " + self._key,
            "Content-Type": "application/json",
            "X-LLMOps-Request-ID": str(uuid.uuid4()),
        }
        event = request_event.get()
        if event is not None:
            headers["X-LLMOps-Parent-ID"] = event["event_id"]
        content = request.content
        calls = _evidence_calls.get()
        deployed = bool(self._deployment and calls is not None and operation != "openai.embeddings")
        if operation != "openai.embeddings":
            payload = json.loads(content)
            model = payload.get("model")
            if model is not None and (not isinstance(model, str) or model.startswith("@deployment/")):
                raise OpenAIError("Invalid application model")
            if deployed:
                payload["model"] = "@deployment/" + self._deployment
                content = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
                headers["X-LLMOps-Require-Provider"] = "openai"
            elif model in self._routes:
                headers["X-LLMOps-Route"] = self._routes[model]
            if deployed or model in self._routes:
                # 모델 호출과 응답 전송이 호출자의 읽기 제한 시간 안에 끝나도록 여유를 둔다.
                timeout = request.extensions["timeout"].get("read")
                if timeout is not None:
                    headers["X-LLMOps-Timeout-Ms"] = str(max(1, int(min(timeout, 90) * 900)))
        # SDK의 조직·프로젝트·쿠키·별도 인증값은 버리고 HTTP 제한 시간만 유지한다.
        outbound = type(request)(
            "POST", request.url, headers=headers, content=content,
            extensions={"govbiz_monitor": True, "timeout": request.extensions["timeout"]},
        )
        start = time.monotonic()
        response = None
        try:
            response = await super().send(outbound, follow_redirects=False, auth=None)
            if deployed and response.is_success and response.headers.get("X-LLMOps-Canary-Quality-Min"):
                calls.append((self, response.headers.get("X-LLMOps-Event-ID", "")))
            # with_raw_response의 SDK 내부 표시는 전송하지 않고 파싱 시에만 복원한다.
            response.request = request
            reason = response.headers.get("X-LLMOps-Block")
            if response.is_client_error and reason in {"budget_exceeded", "price_missing", "call_limit"}:
                if blocks is not None:
                    blocks.append(reason)
                raise OpenAIError("LLMOps request blocked")
            return response
        finally:
            elapsed = int((time.monotonic() - start) * 1000)
            failed = response is None or not response.is_success
            model_step(operation, elapsed, failed, None if failed else response.extensions.get("govbiz_usage"))


class _MonitoredClient(DefaultAsyncHttpxClient):
    """측정 단위는 전체 대화가 아니라 OpenAI HTTP 호출 한 번이다."""

    def __init__(self, sdk, **kwargs):
        super().__init__(event_hooks={"response": [record_openai_usage]}, **kwargs)
        self.sender = TraceSender(sdk)

    async def send(self, request, **kwargs):
        path = request.url.path
        operation = next((p for p in _USAGE_PATHS if path.endswith(p)), None)
        if _calls.get() is None or not operation or request.method != "POST":
            return await super().send(request, **kwargs)
        request.extensions["govbiz_monitor"] = True
        start = time.monotonic()
        response = None
        try:
            response = await super().send(request, **kwargs)
            return response
        finally:
            elapsed = int((time.monotonic() - start) * 1000)
            failed = response is None or not response.is_success
            usage = None if failed else response.extensions.get("govbiz_usage")
            await asyncio.to_thread(self.sender.submit, "openai." + operation[1:].replace("/", "."), elapsed, failed, usage, response.status_code if response is not None else None)

    async def aclose(self):
        try:
            await super().aclose()
        finally:
            await self.sender.close()

    async def __aexit__(self, *args):
        try:
            return await super().__aexit__(*args)
        finally:
            await self.sender.close()
