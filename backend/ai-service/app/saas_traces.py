"""Optional, bounded, request and model delivery to the independent LLMOps API."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import uuid
from contextvars import ContextVar

from app import saas_delivery
from app._vendor.llmops_sdk import LLMOps

logger = logging.getLogger(__name__)


def configured_sdk() -> LLMOps | None:
    if os.getenv("GOVBIZ_SAAS_ENABLED", "").lower() != "true":
        return None
    key = os.getenv("GOVBIZ_SAAS_API_KEY", "")
    try:
        if not key.startswith("llm_") or not key.isascii() or not key.isprintable():
            raise ValueError
        return LLMOps(os.getenv("GOVBIZ_SAAS_URL", ""), key, timeout=2)
    except ValueError:
        logger.warning("llmops_saas_disabled invalid_configuration")
        return None


request_event: ContextVar[dict | None] = ContextVar("saas_request", default=None)


def enabled(name):
    return os.getenv("GOVBIZ_SAAS_" + name, "").lower() == "true"


def model_step(operation, latency_ms, failed, usage):
    """요청의 단계와 추적 연결만 기록한다. Gateway는 모델 기록을 별도로 저장한다."""
    event = request_event.get()
    if event is None:
        return None
    usage = usage or {}
    details = dict(kind="model", request_id=event["event_id"], state="failed" if failed else "completed",
                   cached_tokens=usage.get("cachedInputTokens", 0))
    if usage.get("serviceTier"):
        details["tier"] = usage["serviceTier"]
    if usage.get("traceId"):
        details["trace_id"] = usage["traceId"]
        event["details"].setdefault("trace_id", usage["traceId"])
    if len(event["steps"]) < 50:
        event["steps"].append(dict(name=operation, model=usage.get("model") or "unknown", latency_ms=latency_ms,
                                   state=details["state"]))
    return details


class TraceSender:
    def __init__(self, sdk: LLMOps) -> None:
        self.sdk = sdk
        self.wake = threading.Event()
        self.target = saas_delivery.destination(sdk)
        self.capture = enabled("CAPTURE_CONTENT")
        self.closed = threading.Event()
        self.worker = threading.Thread(target=self._send, name="govbiz-saas", daemon=True)
        try:
            saas_delivery.initialize()
        except Exception as exc:
            logger.warning("llmops_saas_storage_failed error=%s", type(exc).__name__)
        self.worker.start()

    def submit(self, operation, latency_ms, failed, usage, status=None):
        usage = usage or {}
        data = dict(
            event_id=str(uuid.uuid4()), operation=operation, latency_ms=latency_ms,
            failed=failed, model=usage.get("model") or "unknown",
            input_tokens=usage.get("inputTokens", 0), output_tokens=usage.get("outputTokens", 0),
        )
        details = model_step(operation, latency_ms, failed, usage)
        if details is not None:
            data["details"] = details
            if status:
                data["http_status"] = status
        self.enqueue(data)

    def enqueue(self, data):
        if self.closed.is_set():
            return
        try:
            saas_delivery.enqueue(self.target, data)
            self.wake.set()
        except Exception as exc:
            logger.warning("llmops_saas_dropped storage=%s", type(exc).__name__)

    def _send(self) -> None:
        while True:
            try:
                if saas_delivery.deliver(self.sdk, self.target, self.capture):
                    continue
            except Exception as exc:
                logger.warning("llmops_saas_storage_failed error=%s", type(exc).__name__)
            if self.closed.is_set():
                return
            self.wake.wait(1)
            self.wake.clear()

    async def close(self) -> None:
        self.closed.set()
        self.wake.set()
        await asyncio.to_thread(self.worker.join, 2.5)
