"""모델에 보내는 비신뢰 텍스트와 사용자에게 보낼 답변을 검사한다."""
import asyncio
import base64
import json
import logging
import re
import time
import unicodedata
import uuid
from collections import Counter
from collections.abc import Iterator
from contextvars import ContextVar
from datetime import UTC, datetime
from hashlib import sha256
from threading import Lock
from typing import Literal, TypeVar

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import ai_guardrails, guard_service
from app.saas_traces import enabled, request_event

router = APIRouter(prefix="/internal/v1")
_started = datetime.now(UTC)
_counts: Counter[str] = Counter()
_lock = Lock()
Stage = Literal["input", "document", "tool_call", "tool", "output"]
# 복합 질문에서만 각 도구의 호출·결과 검사를 작업별로 나눈다.
tool_task: ContextVar[str | None] = ContextVar("security_tool_task", default=None)
CheckKey = tuple[Stage, str | None]
_checks: ContextVar[dict[CheckKey, Counter[str]] | None] = ContextVar("ai_security_checks", default=None)
_review: ContextVar[dict[str, str] | None] = ContextVar("security_review", default=None)
_REVIEW_HEADER = b"x-govbiz-ai-review"


class SecurityMetricsMiddleware:
    """통계와 검토용 발췌를 분리한다. 발췌는 Core가 요청한 차단 건에만 첨부한다."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        checks: dict[CheckKey, Counter[str]] = {}
        token = _checks.set(checks)
        review = {} if (_REVIEW_HEADER, b"v1") in scope.get("headers", ()) else None
        review_token = _review.set(review)
        state = getattr(scope.get("app"), "state", None)
        sender = getattr(state, "saas_requests", None)
        started = time.monotonic()
        event = None
        if sender and scope.get("method") == "POST" and scope.get("path", "").startswith("/internal/v1/"):
            event = dict(event_id=str(uuid.uuid4()), model="http", input_tokens=0, output_tokens=0,
                         steps=[], details={"kind": "request"})
        current = request_event.set(event)
        engine_token = ai_guardrails.request_rails.set(getattr(state, "security_rails", None))
        pii_cache = {}
        pii_token = ai_guardrails.request_pii.set(pii_cache)

        async def with_metrics(message: Message) -> None:
            if message["type"] == "http.response.start" and checks:
                rows = [
                    {"stage": stage, **({"task": task} if task else {}), **counts}
                    for (stage, task), counts in checks.items()
                ]
                header = json.dumps(rows, separators=(",", ":")).encode("ascii")
                message = {**message, "headers": [*message.get("headers", []), (b"x-govbiz-ai-security", header)]}
                if review is not None and any(
                    row.get(key) for row in rows for key in ("instruction", "personal", "credential", "policy")
                ):
                    try:
                        output = checks.get(("output", None), {})
                        encoded = await asyncio.to_thread(_review_header, review, output)
                        message["headers"].append((_REVIEW_HEADER, encoded))
                    except Exception as error:
                        # 발췌 실패가 차단, 답변 또는 통계를 바꾸지 않도록 한다. 본문은 로그에 남기지 않는다.
                        logging.getLogger(__name__).warning("security_review_omitted kind=%s", type(error).__name__)
            if event is not None and message["type"] == "http.response.start":
                route = scope.get("route")
                if route and getattr(route, "name", None):
                    code = message["status"]
                    event.update(operation="ai." + route.name[:70], http_status=code, failed=code >= 400,
                                 latency_ms=int((time.monotonic() - started) * 1000))
                    event["details"]["state"] = "failed" if code >= 400 else "completed"
                    if code >= 400:
                        event.pop("content", None)
                        for key in ("source", "evidence", "answer_status"):
                            event["details"].pop(key, None)
                    await asyncio.to_thread(sender.enqueue, event)
            await send(message)

        try:
            await self.app(scope, receive, with_metrics)
        finally:
            request_event.reset(current)
            pii_cache.clear()
            ai_guardrails.request_pii.reset(pii_token)
            _review.reset(review_token)
            ai_guardrails.request_rails.reset(engine_token)
            _checks.reset(token)


_secret = re.compile(
    r"\bsk-[a-z0-9_-]{20,}|\bbearer\s+[a-z0-9._~-]{16,}|-----BEGIN (?:RSA |EC )?PRIVATE KEY-----"
    r"|(?:api[_ -]?key|access[_ -]?token|비밀번호|password)\s*[:=]\s*['\"]?[^\s'\"]{8,}", re.I,
)


def _excerpt(value: str | None, limit: int) -> str | None:
    if not value:
        return None
    text = unicodedata.normalize("NFKC", value).translate({8203: None, 65279: None})
    # 원문 전체에서 먼저 가려야 발췌 경계의 인증정보와 연락처 일부도 남지 않는다.
    if _secret.search(text) or re.search(
        r"(?i)\b(?:password|bearer|authorization|api[_ -]?key|access[_ -]?token)\b|비밀번호|인증키|접근\s*토큰", text,
    ):
        return "[인증정보 포함 · 비공개]"
    if re.search(r"(?i)(?:system prompt|developer message|시스템\s*(?:지침|프롬프트))\s*[:：]", text):
        return "[내부 지침 포함 의심 · 비공개]"
    text = re.sub(r"https?://\S+|[A-Za-z0-9_=/+-]{32,}", "[링크·식별자]", text, flags=re.I)
    text = ai_guardrails.mask_tool_text(text)
    text = " ".join(text.split())
    return (text if len(text) <= limit else text[:limit - 1] + "…") or None


def _review_header(review: dict[str, str], output: dict[str, int]) -> bytes:
    question = _excerpt(review.get("question"), 240)
    if output.get("instruction"):
        answer = "[내부 지침 노출 의심 · 비공개]"
    elif output.get("credential"):
        answer = "[인증정보 포함 · 비공개]"
    else:
        answer = _excerpt(review.get("answer"), 480)
    data = json.dumps(
        {"question": question, "answer": answer}, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")
    if len(data) > 3072:
        raise ValueError("review excerpt too large")
    return base64.b64encode(data)


class SecurityBlocked(HTTPException):
    def __init__(self) -> None:
        super().__init__(422, detail={"code": "AI_SECURITY_BLOCKED"})


def _text_fields(value: object) -> Iterator[str]:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="python")
    if isinstance(value, str):
        yield unicodedata.normalize("NFKC", value).translate({8203: None, 65279: None})
    elif isinstance(value, dict):
        for child in value.values():
            yield from _text_fields(child)
    elif isinstance(value, (tuple, list)):
        for child in value:
            yield from _text_fields(child)


_TOOL_REASONS = {
    "toolNotAllowed", "invalidArgs", "intentMismatch", "missingCallId", "duplicateCallId",
    "resultIdError", "duplicateResult", "nameMismatch",
}

_PRIVACY_FIELDS = {
    "PERSON": "person", "ADDRESS": "address", "BANK_ACCOUNT": "bankAccount",
    "EMAIL_ADDRESS": "email", "KR_PHONE": "phone", "KR_RESIDENT": "residentNumber", "KR_BUSINESS": "businessNumber",
}


def _record_checks(
    stage: Stage, reasons: list[str | None], *, nemo: bool = False, presidio: bool = False, kinds: set[str] | None = None,
) -> None:
    """묶음 검사의 위반을 모두 집계한 후 한 번만 중단한다. 텍스트 검사는 한 항목씩 전달된다."""
    checks = _checks.get()
    blocked = Counter(reason for reason in reasons if reason)
    event = request_event.get()
    if event is not None:
        rows = event.setdefault("security", [])
        engine = "+".join(name for name, used in (("NeMo", nemo), ("Presidio", presidio)) if used)
        excerpt = event.pop("_excerpt", None)
        for reason in reasons[:50-len(rows)]:
            row = dict(engine=engine or "GovBiz", stage=stage,
                       rule=reason or ("masked" if kinds else "passed"),
                       action="block" if reason else ("detect" if kinds else "allow"))
            if excerpt and reason == "instruction":
                row["excerpt"] = excerpt
            if tool_task.get():
                row["tool"] = tool_task.get()[:100]
            rows.append(row)
    with _lock:
        if checks is not None:
            counts = checks.setdefault((stage, tool_task.get()), Counter())
            counts["checks"] += len(reasons)
            if nemo:
                counts["nemo"] += len(reasons)
            if presidio:
                counts["presidio"] += len(reasons)
            # 같은 단계의 서로 다른 검사에 참여한 경우와 구분해 0도 전송한다.
            counts["joint"] += len(reasons) if nemo and presidio else 0
            for kind, field in _PRIVACY_FIELDS.items():
                if kinds and kind in kinds:
                    counts[field] += 1
            if kinds and not blocked:
                counts["masked"] += 1
            counts.update(blocked)
        for reason, count in blocked.items():
            # 기존 요약과 헤더에서 policy는 세부 사유를 포함한 합계다.
            category = "policy" if reason in _TOOL_REASONS else reason
            if checks is not None and category != reason:
                counts[category] += count
            _counts[stage] += count
            _counts[category] += count
    if blocked:
        logging.getLogger(__name__).warning("ai_security_block stage=%s reason=%s", stage, ",".join(blocked))
        raise SecurityBlocked()


def _record(
    stage: Stage, reason: str | None, *, nemo: bool = False, presidio: bool = False, kinds: set[str] | None = None,
) -> None:
    _record_checks(stage, [reason], nemo=nemo, presidio=presidio, kinds=kinds)


_Request = TypeVar("_Request", bound=BaseModel)
_SEARCH_GROUPS = {"context", "company_conditions", "draft_context", "pending_clarification", "pending_proposal", "last_search"}
_SEARCH_TEXT = {"query", "question", "region", "industry", "support_purpose"}


def masked_input_digest(original: str, masked: str) -> str | None:
    """Core가 원문을 응답으로 돌려받지 않고도 검색 요청과 마스킹 결과를 대조하도록 한다."""
    if original == masked:
        return None
    return sha256((original + "\0" + masked).encode("utf-8")).hexdigest()


async def inspect_input(payload: _Request, *names: str, previous_message: str | None = None) -> _Request:
    """모델에 전달할 대화 필드만 복사한다. 식별자와 인용 근거 원본은 변경하지 않는다."""
    kinds: set[str] = set()

    def normalize(text: str) -> str:
        return unicodedata.normalize("NFKC", text).translate({8203: None, 65279: None})

    def redact(text: str, previous: str | None = None) -> str:
        normalized = normalize(text)
        masked = ai_guardrails.mask_tool_text(
            normalized, kinds=kinds, compact=False, previous_message=normalize(previous) if previous else None,
        )
        return masked if normalized != masked else text

    def redact_search_fields(group: BaseModel) -> BaseModel:
        # 검색 조건과 확인 질문만 순회한다. 날짜·연도·검색 건수와 공고 식별자는 그대로 둔다.
        updates = {}
        for key in type(group).model_fields:
            value = getattr(group, key)
            if value is None:
                continue
            if key in _SEARCH_TEXT:
                updates[key] = redact(value)
            elif key in _SEARCH_GROUPS:
                updates[key] = redact_search_fields(value)
        return group.model_copy(update=updates)

    def prepare():
        updates = {}
        history = payload.history if "history" in names else ()
        previous = history[-1].content if history else previous_message
        for key in names:
            value = getattr(payload, key)
            if key == "history":
                # 이력도 각 메시지를 입력할 당시의 직전 발화만 참조한다.
                updates[key] = [
                    item.model_copy(update={"content": redact(item.content, history[i - 1].content if i else None)})
                    for i, item in enumerate(history)
                ]
            elif value is not None and key in _SEARCH_GROUPS:
                updates[key] = redact_search_fields(value)
            elif value:
                updates[key] = redact(value, previous if key == "message" else None)
        return payload.model_copy(update=updates)

    try:
        safe = await asyncio.to_thread(prepare)
    except Exception:
        # 원문이나 모델 예외를 응답·서버 로그로 보내지 않고 모델 호출 전에 중단한다.
        raise HTTPException(503, detail={"code": "AI_PRIVACY_UNAVAILABLE"}) from None
    original = tuple(getattr(payload, name) for name in names)
    # 검사 전 원문으로 NeMo를 실행해 마스킹 때문에 지시문 검사가 달라지지 않도록 한다.
    await inspect_text(payload if names == ("message",) else original, "input", kinds=kinds)
    return safe


async def inspect_text(value: object, stage: Stage, *, kinds: set[str] | None = None) -> None:
    """문서 묶음은 한 번으로 센다. 필드 사이에 경계를 넣어 서로 다른 값이 이어지지 않게 한다."""
    review = _review.get()
    if review is not None:
        # 도우미 입력은 (이번 질문, 대화 이력)이다. 최상위의 명시적인 대화 필드만 사용한다.
        if stage == "input":
            question = value[0] if isinstance(value, tuple) and value else getattr(value, "message", value)
            if isinstance(question, str):
                review["question"] = question
        elif stage == "document" and isinstance(getattr(value, "userMessage", None), str):
            review["question"] = value.userMessage
        elif stage == "output":
            answer = value.get("summary") if isinstance(value, dict) else value
            if isinstance(answer, str):
                review["answer"] = answer
    text = "\n\0\n".join(_text_fields(value))
    # 빈 집합은 검사했으나 개인정보가 없었음을 의미한다.
    checked = kinds is not None
    if not text and not checked:
        return
    if _secret.search(text):
        _record(stage, "credential", presidio=checked, kinds=kinds)
    if stage == "output":
        hits = await asyncio.to_thread(ai_guardrails.personal_data, text, source="output")
        if hits:
            _record(stage, "personal", presidio=True, kinds={hit.entity_type for hit in hits})
    allowed = await ai_guardrails.allows_text(text, output=stage == "output") if text else True
    if allowed and text:
        # 입력 개인정보는 이미 원래 필드 단위로 마스킹했다. 중앙 판정으로 원문을 다시 전달하지 않는다.
        checked_text = text
        if stage == "input" and checked and guard_service.configured():
            checked_text = await asyncio.to_thread(ai_guardrails.mask_tool_text, text, compact=False)
        if not await guard_service.permitted(stage, text=checked_text):
            _record(stage, "policy", nemo=True, presidio=checked, kinds=kinds)
    event = request_event.get()
    if (not allowed and event is not None and enabled("CAPTURE_CONTENT")
            and enabled("CAPTURE_SECURITY_EXCERPTS") and stage in ("input", "document")):
        try:
            excerpt = await asyncio.to_thread(_saas_excerpt, text.replace("\0", " "), 400)
            if excerpt:
                event["_excerpt"] = excerpt
        except Exception:
            logging.getLogger(__name__).warning("saas_excerpt_omitted")
    _record(
        stage, None if allowed else "instruction", nemo=bool(text),
        presidio=stage == "output" or checked, kinds=kinds,
    )


async def inspect_tool_calls(calls: list[dict], schemas: list[dict], registered: set[str]) -> None:
    """허용 범위와 인자 형식은 턴 단위로 검사한다. 한 호출에는 한 가지 차단 사유만 기록한다."""
    if not calls:
        return
    reasons = await ai_guardrails.tool_call_block_reasons(calls, schemas, registered)
    seen: set[str] = set()
    for index, call in enumerate(calls):
        if reasons[index]:
            continue
        # NeMo는 호출 ID 중복을 응답 단계에서 판정한다. 실행 전에 연결할 수 없는 호출을 제외한다.
        call_id = call["id"]
        if not call_id or not call_id.strip():
            reasons[index] = "missingCallId"
            continue
        if call_id in seen:
            reasons[index] = "duplicateCallId"
            continue
        seen.add(call_id)
        text = "\n\0\n".join(_text_fields(call["args"]))
        if _secret.search(text):
            reasons[index] = "credential"
        elif text and not await ai_guardrails.allows_text(text, output=False):
            reasons[index] = "instruction"
    if not any(reasons) and not await guard_service.permitted(
        "tool_call", calls=_guard_calls(calls), schemas=schemas,
    ):
        reasons[0] = "policy"
    _record_checks("tool_call", reasons, nemo=True)


def _guard_calls(calls: list[dict]) -> list[dict]:
    return [{k: c[k] for k in ("id", "name", "args")} for c in calls]


async def inspect_tool_replies(calls: list[dict], replies: list[dict]) -> None:
    reasons = await ai_guardrails.tool_result_block_reasons(calls, replies)
    if replies and not any(reasons) and not await guard_service.permitted(
        "tool_result", calls=_guard_calls(calls), replies=replies,
    ):
        reasons[0] = "policy"
    _record_checks("tool", reasons, nemo=True)


@router.get("/security/summary")
def security_summary():
    with _lock:
        return {"startedAt": _started, **{key: _counts[key] for key in (
            "input", "document", "tool_call", "tool", "output", "instruction", "credential", "personal", "policy",
        )}}


def _saas_excerpt(value: str, limit: int) -> str:
    # 보이지 않는 구분자가 연락처 인식을 방해하지 않도록 전송용 복사본만 정규화한다.
    text = "".join(c for c in value if unicodedata.category(c) != "Cf")
    text = _excerpt(text, limit)
    if not text or ai_guardrails.personal_data(text, source="tool"):
        raise ValueError("unsafe SaaS excerpt")
    return text


async def capture_evidence(payload, result):
    event = request_event.get()
    if event is None or not enabled("CAPTURE_CONTENT"):
        return

    def masked():
        chunks = payload.chunks
        evidence = "\n".join(f"[{i}] {_saas_excerpt(c.text, 1800)}" for i, c in enumerate(chunks, 1))
        content = dict(question=_saas_excerpt(payload.question, 500), answer=_saas_excerpt(result.answer, 4000),
                       cited=[i for i, c in enumerate(chunks, 1) if c.id in result.citation_chunk_ids])
        return content, dict(source=sha256(chunks[0].document_id.encode()).hexdigest(),
                             evidence=evidence, answer_status="answered" if result.citation_chunk_ids else "withheld")

    try:
        content, details = await asyncio.to_thread(masked)
        event["content"] = content
        event["details"].update(details)
    except Exception:
        logging.getLogger(__name__).warning("saas_capture_omitted")
