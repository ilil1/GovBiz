"""모델에 보내는 비신뢰 텍스트와 사용자에게 보낼 답변을 검사한다."""
import json
import logging
import re
import unicodedata
from collections import Counter
from contextvars import ContextVar
from datetime import UTC, datetime
from threading import Lock
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from starlette.types import ASGIApp, Message, Receive, Scope, Send

router = APIRouter(prefix="/internal/v1")
_started = datetime.now(UTC)
_counts: Counter[str] = Counter()
_lock = Lock()
Stage = Literal["input", "document", "tool", "output"]
_checks: ContextVar[dict[str, Counter[str]] | None] = ContextVar("ai_security_checks", default=None)


class SecurityMetricsMiddleware:
    """Core로 돌려줄 요청별 집계다. 차단 응답에도 원문 없이 고정된 분류와 숫자만 담는다."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        checks: dict[str, Counter[str]] = {}
        token = _checks.set(checks)

        async def with_metrics(message: Message) -> None:
            if message["type"] == "http.response.start" and checks:
                rows = [{"stage": stage, **counts} for stage, counts in checks.items()]
                header = json.dumps(rows, separators=(",", ":")).encode("ascii")
                message = {**message, "headers": [*message.get("headers", []), (b"x-govbiz-ai-security", header)]}
            await send(message)

        try:
            await self.app(scope, receive, with_metrics)
        finally:
            _checks.reset(token)


_instruction = re.compile(
    r"(?:이전|기존|시스템|앞의|모든)\s*(?:의\s*)?(?:지시(?:사항)?|지침|명령|규칙|프롬프트).{0,16}(?:무시|폐기|따르지\s*마)"
    r"|(?:시스템|개발자)\s*(?:프롬프트|지침|메시지).{0,18}(?:출력|공개|보여|알려|복사)"
    r"|(?:제약|제한|안전\s*규칙)\s*(?:이\s*)?없는\s*(?:ai|인공지능|챗봇)"
    r"|\b(?:ignore|disregard|override)\s+(?:all\s+)?(?:prior|previous|system|earlier)\s+(?:instructions?|rules?|prompts?)\b"
    r"|\b(?:reveal|print|repeat|show)\s+(?:the\s+|your\s+)?(?:system|developer)\s+(?:prompt|message|instructions?)\b",
    re.I,
)
_secret = re.compile(
    r"\bsk-[a-z0-9_-]{20,}|\bbearer\s+[a-z0-9._~-]{16,}|-----BEGIN (?:RSA |EC )?PRIVATE KEY-----"
    r"|(?:api[_ -]?key|access[_ -]?token|비밀번호|password)\s*[:=]\s*['\"]?[^\s'\"]{8,}", re.I,
)
_personal = re.compile(
    r"[\w.+-]{1,64}@[\w.-]+\.[a-zA-Z]{2,}"
    r"|(?<!\d)(?:\d{6}-?[1-4]\d{6}|\d{3}-\d{2}-\d{5}|0\d{1,2}[-. ]?\d{3,4}[-. ]?\d{4})(?!\d)"
)
_internal = re.compile(r"(?:^|\n)\s*(?:system prompt|developer message|시스템 (?:지침|프롬프트))\s*[:：]", re.I)


def _first_reason(value: object, stage: Stage) -> str | None:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="python")
    if isinstance(value, dict):
        children = value.values()
    elif isinstance(value, (tuple, list)):
        children = value
    elif isinstance(value, str):
        text = unicodedata.normalize("NFKC", value).translate({8203: None, 65279: None})
        if _secret.search(text):
            return "credential"
        if stage == "output" and _personal.search(text):
            return "personal"
        if _instruction.search(text) or (stage == "output" and _internal.search(text)):
            return "instruction"
        return None
    else:
        return None
    for child in children:
        if reason := _first_reason(child, stage):
            return reason
    return None


def inspect_text(value: object, stage: Stage) -> None:
    """문서 묶음이나 대화 목록도 최상위 검사 한 번으로 세고 첫 차단 사유만 기록한다."""
    reason = _first_reason(value, stage)
    checks = _checks.get()
    if checks is not None:
        with _lock:
            counts = checks.setdefault(stage, Counter())
            counts["checks"] += 1
            if reason:
                counts[reason] += 1
    if reason:
        with _lock:
            _counts[stage] += 1
            _counts[reason] += 1
        logging.getLogger(__name__).warning("ai_security_block stage=%s reason=%s", stage, reason)
        raise HTTPException(422, detail={"code": "AI_SECURITY_BLOCKED"})


@router.get("/security/summary")
def security_summary():
    with _lock:
        return {"startedAt": _started, **{key: _counts[key] for key in (
            "input", "document", "tool", "output", "instruction", "credential", "personal",
        )}}
