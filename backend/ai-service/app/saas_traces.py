"""Optional, bounded, metadata-only delivery to the independent LLMOps API."""

from __future__ import annotations

import asyncio
import logging
import os
import queue
import threading
import uuid
from urllib.error import HTTPError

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


class TraceSender:
    def __init__(self, sdk: LLMOps) -> None:
        self.sdk = sdk
        self.pending = queue.Queue(maxsize=128)
        self.closed = threading.Event()
        self.worker = threading.Thread(target=self._send, name="govbiz-saas", daemon=True)
        self.worker.start()

    def submit(self, operation: str, latency_ms: int, failed: bool, usage: dict | None) -> None:
        if self.closed.is_set():
            return
        usage = usage or {}
        try:
            self.pending.put_nowait(
                {
                    "event_id": str(uuid.uuid4()),
                    "operation": operation,
                    "latency_ms": latency_ms,
                    "failed": failed,
                    "model": usage.get("model") or "unknown",
                    "input_tokens": usage.get("inputTokens", 0),
                    "output_tokens": usage.get("outputTokens", 0),
                }
            )
        except queue.Full:
            logger.warning("llmops_saas_dropped queue_full")

    def _send(self) -> None:
        while not self.closed.is_set() or not self.pending.empty():
            try:
                event = self.pending.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                result = self.sdk.trace(**event)
                if result.get("event_id") != event["event_id"]:
                    logger.warning("llmops_saas_delivery_failed unexpected_receipt")
            except HTTPError as error:
                logger.warning("llmops_saas_delivery_failed http=%s", error.code)
                error.close()
            except Exception as exc:
                logger.warning("llmops_saas_delivery_failed error=%s", type(exc).__name__)

    async def close(self) -> None:
        self.closed.set()
        await asyncio.to_thread(self.worker.join, 2.5)
