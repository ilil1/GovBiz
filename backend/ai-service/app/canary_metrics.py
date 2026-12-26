"""EKS 후보 Pod의 API 응답 품질을 집계한다. 요청 내용과 식별자는 저장하지 않는다."""
from time import monotonic

from opentelemetry.exporter.prometheus import PrometheusMetricReader
from opentelemetry.sdk.metrics import MeterProvider
from prometheus_client import CollectorRegistry, generate_latest
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Core의 읽기 제한(일반 35초, 검색 30초, 추천 55초, 조합 검토 75초) 전에 지연으로 집계한다.
SLOW_SECONDS = {
    "/internal/v1/gov-agent/decide": 25,
    "/internal/v1/assistant/answers": 25,
    "/internal/v1/assistant/agent": 25,
    "/internal/v1/support-program-index/search": 25,
    "/internal/v1/support-program-evidence/search": 25,
    "/internal/v1/support-program-evidence/answers": 25,
    "/internal/v1/support-program-conversation/interpret": 25,
    "/internal/v1/support-program-rankings/rank": 45,
    "/internal/v1/combination-reviews/analyze": 65,
}


class CanaryMetricsMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.registry = CollectorRegistry()
        reader = PrometheusMetricReader(
            registry=self.registry, disable_target_info=True, scope_info_enabled=False,
        )
        self.provider = MeterProvider(metric_readers=[reader], shutdown_on_exit=False)
        meter = self.provider.get_meter("govbiz.canary")
        self.requests = meter.create_counter("govbiz_ai_requests", description="Monitored AI API POST requests.")
        self.errors = meter.create_counter(
            "govbiz_ai_errors", description="AI API requests that returned 5xx or failed before completion.",
        )
        self.slow = meter.create_counter(
            "govbiz_ai_slow", description="AI API requests exceeding their route's latency threshold.",
        )
        self.duration_seconds = meter.create_counter(
            "govbiz_ai_duration_seconds", description="Cumulative AI API processing time in seconds.",
        )
        # 첫 요청 전에도 increase()의 기준값을 제공한다. Exporter가 _total을 붙인다.
        for counter in (self.requests, self.errors, self.slow, self.duration_seconds):
            counter.add(0)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            try:
                await self.app(scope, receive, send)
            finally:
                self.provider.shutdown()
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope["method"] == "GET" and scope["path"] == "/internal/ai-metrics":
            metrics = PlainTextResponse(
                generate_latest(self.registry),
                media_type="text/plain; version=0.0.4",
            )
            await metrics(scope, receive, send)
            return

        limit = SLOW_SECONDS.get(scope["path"])
        if scope["method"] != "POST" or limit is None:
            await self.app(scope, receive, send)
            return

        start = monotonic()
        status = 500
        completed = False

        async def observe(message: Message) -> None:
            nonlocal status, completed
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                completed = True
                self.record(status, monotonic() - start, limit)

        try:
            await self.app(scope, receive, observe)
        finally:
            if not completed:
                self.record(500, monotonic() - start, limit)

    def record(self, status: int, elapsed: float, limit: int) -> None:
        self.requests.add(1)
        self.duration_seconds.add(elapsed)
        if status >= 500:
            self.errors.add(1)
        if elapsed > limit:
            self.slow.add(1)
