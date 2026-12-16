"""모델에 보내는 비신뢰 텍스트와 사용자에게 보낼 답변을 검사한다."""
import json
import logging
import re
import unicodedata
from collections import Counter
from collections.abc import Iterator
from contextvars import ContextVar
from datetime import UTC, datetime
from threading import Lock
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import ai_guardrails

router = APIRouter(prefix="/internal/v1")
_started = datetime.now(UTC)
_counts: Counter[str] = Counter()
_lock = Lock()
Stage = Literal["input", "document", "tool_call", "tool", "output"]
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
        state = getattr(scope.get("app"), "state", None)
        engine_token = ai_guardrails.request_rails.set(getattr(state, "security_rails", None))

        async def with_metrics(message: Message) -> None:
            if message["type"] == "http.response.start" and checks:
                with _lock:
                    rows = [{"stage": stage, **counts} for stage, counts in checks.items()]
                header = json.dumps(rows, separators=(",", ":")).encode("ascii")
                message = {**message, "headers": [*message.get("headers", []), (b"x-govbiz-ai-security", header)]}
            await send(message)

        try:
            await self.app(scope, receive, with_metrics)
        finally:
            ai_guardrails.request_rails.reset(engine_token)
            _checks.reset(token)


_secret = re.compile(
    r"\bsk-[a-z0-9_-]{20,}|\bbearer\s+[a-z0-9._~-]{16,}|-----BEGIN (?:RSA |EC )?PRIVATE KEY-----"
    r"|(?:api[_ -]?key|access[_ -]?token|비밀번호|password)\s*[:=]\s*['\"]?[^\s'\"]{8,}", re.I,
)


class SecurityBlocked(HTTPException):
    def __init__(self) -> None:
        super().__init__(422, detail={"code": "AI_SECURITY_BLOCKED"})


def _texts(value: object) -> Iterator[str]:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="python")
    if isinstance(value, str):
        yield unicodedata.normalize("NFKC", value).translate({8203: None, 65279: None})
    elif isinstance(value, (dict, tuple, list)):
        for child in (value.values() if isinstance(value, dict) else value):
            yield from _texts(child)


def _record(
    stage: Stage, reason: str | None, *, nemo: bool = False, presidio: bool = False, masked: bool = False,
) -> None:
    checks = _checks.get()
    with _lock:
        if checks is not None:
            counts = checks.setdefault(stage, Counter())
            counts["checks"] += 1
            if nemo:
                counts["nemo"] += 1
            if presidio:
                counts["presidio"] += 1
            # 같은 단계의 서로 다른 검사에 참여한 경우와 구분해 0도 전송한다.
            counts["joint"] += int(nemo and presidio)
            if masked and not reason:
                counts["masked"] += 1
            if reason:
                counts[reason] += 1
        if reason:
            _counts[stage] += 1
            _counts[reason] += 1
    if reason:
        logging.getLogger(__name__).warning("ai_security_block stage=%s reason=%s", stage, reason)
        raise SecurityBlocked()


async def inspect_text(value: object, stage: Stage, *, tool_masked: bool | None = None) -> None:
    """문서 묶음은 한 번으로 센다. 필드 사이에 경계를 넣어 서로 다른 값이 이어지지 않게 한다."""
    text = "\n\0\n".join(_texts(value))
    # None은 도구 결과에 검사할 문자열이 없었다는 뜻이다.
    tool_checked = tool_masked is not None
    if not text and not tool_checked:
        return
    if _secret.search(text):
        _record(stage, "credential", presidio=tool_checked)
    if stage == "output" and ai_guardrails.contains_personal_data(text):
        _record(stage, "personal", presidio=True)
    allowed = await ai_guardrails.allows_text(text, output=stage == "output") if text else True
    _record(
        stage, None if allowed else "instruction", nemo=bool(text),
        presidio=stage == "output" or tool_checked, masked=bool(tool_masked),
    )


async def inspect_tool_call(call: dict, schemas: list[dict]) -> None:
    """도구 실행 전 허용 목록·인자 계약과 모델이 작성한 인자 내용을 한 건으로 검사한다."""
    if not await ai_guardrails.allows_call(call, schemas):
        _record("tool_call", "policy", nemo=True)
    text = "\n\0\n".join(_texts(call["args"]))
    reason = None
    if _secret.search(text):
        reason = "credential"
    elif text and not await ai_guardrails.allows_text(text, output=False):
        reason = "instruction"
    _record("tool_call", reason, nemo=True)


async def inspect_tool_reply(call: dict, message_id: str, name: str | None, content: str) -> None:
    """반환 내용 검사와 별개로 실제 도구 응답이 모델의 요청과 짝을 이루는지 검증한다."""
    valid = await ai_guardrails.allows_result(call, message_id, name, content)
    _record("tool", None if valid else "policy", nemo=True)


@router.get("/security/summary")
def security_summary():
    with _lock:
        return {"startedAt": _started, **{key: _counts[key] for key in (
            "input", "document", "tool_call", "tool", "output", "instruction", "credential", "personal", "policy",
        )}}
