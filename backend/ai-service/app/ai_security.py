"""모델에 보내는 비신뢰 텍스트와 사용자에게 보낼 답변을 검사한다."""
import asyncio
import base64
import json
import logging
import re
import unicodedata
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

from app import ai_guardrails, cheezone

router = APIRouter(prefix="/internal/v1")
_started = datetime.now(UTC)
_counts: Counter[str] = Counter()
_lock = Lock()
Stage = Literal["input", "document", "tool_call", "tool", "output"]
# 복합 질문은 같은 검사 단계도 작업별로 나눈다. 병렬로 실행한 도구와 지연 탐지에도 작업을 유지한다.
tool_task: ContextVar[str | None] = ContextVar("security_tool_task", default=None)
CheckKey = tuple[Stage, str | None]
_checks: ContextVar[dict[CheckKey, Counter[str]] | None] = ContextVar("ai_security_checks", default=None)
_scans: ContextVar[list[tuple[CheckKey, bool, asyncio.Task, str | None]] | None] = ContextVar("cheezone_scans", default=None)
_review: ContextVar[dict[str, str] | None] = ContextVar("security_review", default=None)
_REVIEW_HEADER = b"x-govbiz-ai-review"
# 이 세 요청의 document 단계는 각각 공고 근거, 공고 후보, 저장 공고 제목만 검사한다.
_NOTICE_PATHS = {
    "/internal/v1/support-program-evidence/answers",
    "/internal/v1/support-program-rankings/rank",
    "/internal/v1/assistant/agent",
}


class SecurityMetricsMiddleware:
    """통계와 검토용 발췌를 분리한다. 발췌는 Core가 요청한 차단·탐지 건에만 첨부한다."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        checks: dict[CheckKey, Counter[str]] = {}
        token = _checks.set(checks)
        scans = []
        scan_token = _scans.set(scans)
        review = {} if (_REVIEW_HEADER, b"v1") in scope.get("headers", ()) else None
        review_token = _review.set(review)
        state = getattr(scope.get("app"), "state", None)
        engine_token = ai_guardrails.request_rails.set(getattr(state, "security_rails", None))
        pii_cache = {}
        pii_token = ai_guardrails.request_pii.set(pii_cache)

        async def with_metrics(message: Message) -> None:
            if message["type"] == "http.response.start" and checks:
                # 답변 생성과 병행한 탐지 결과를 같은 검사의 집계에 합친다. 차단 사유는 바꾸지 않는다.
                rows = {
                    (stage, task): {"stage": stage, **({"task": task} if task else {}), **counts}
                    for (stage, task), counts in checks.items()
                }
                notice = None
                for key, already_joint, task, document in scans:
                    row = rows[key]
                    result = await task
                    if result is None:
                        row["cheezoneIncomplete"] = row.get("cheezoneIncomplete", 0) + 1
                        continue
                    elapsed, detection = result
                    row["cheezone"] = row.get("cheezone", 0) + 1
                    row["cheezoneMs"] = row.get("cheezoneMs", 0) + elapsed
                    row["joint"] += int(not already_joint)
                    if detection is not None:
                        row.setdefault("detections", []).append(detection.score_bps)
                        if document is not None and scope.get("path") in _NOTICE_PATHS:
                            notice = (document, detection)
                header = json.dumps(list(rows.values()), separators=(",", ":")).encode("ascii")
                message = {**message, "headers": [*message.get("headers", []), (b"x-govbiz-ai-security", header)]}
                if review is not None and any(
                    row.get(key) for row in rows.values()
                    for key in ("instruction", "personal", "credential", "policy", "detections")
                ):
                    try:
                        context = {stage: row for (stage, task), row in rows.items() if task is None}
                        message["headers"].append((_REVIEW_HEADER, await asyncio.to_thread(_review_header, review, context, notice)))
                    except Exception as error:
                        # 발췌 실패가 차단, 답변 또는 통계를 바꾸지 않도록 한다. 본문은 로그에 남기지 않는다.
                        logging.getLogger(__name__).warning("security_review_omitted kind=%s", type(error).__name__)
            await send(message)

        try:
            await self.app(scope, receive, with_metrics)
        finally:
            pii_cache.clear()
            ai_guardrails.request_pii.reset(pii_token)
            for _, _, task, _ in scans:
                task.cancel()
            _scans.reset(scan_token)
            _review.reset(review_token)
            ai_guardrails.request_rails.reset(engine_token)
            _checks.reset(token)


_secret = re.compile(
    r"\bsk-[a-z0-9_-]{20,}|\bbearer\s+[a-z0-9._~-]{16,}|-----BEGIN (?:RSA |EC )?PRIVATE KEY-----"
    r"|(?:api[_ -]?key|access[_ -]?token|비밀번호|password)\s*[:=]\s*['\"]?[^\s'\"]{8,}", re.I,
)


def _excerpt(value: str | None, limit: int, *, span: tuple[int, int] | None = None) -> str | None:
    if not value:
        return None
    # 공고의 위치는 이미 정규화된 모델 입력 기준이다.
    text = value if span is not None else unicodedata.normalize("NFKC", value).translate({8203: None, 65279: None})
    # 원문 전체에서 먼저 가려야 발췌 경계의 인증정보와 연락처 일부도 남지 않는다.
    if _secret.search(text) or re.search(
        r"(?i)\b(?:password|bearer|authorization|api[_ -]?key|access[_ -]?token)\b|비밀번호|인증키|접근\s*토큰", text,
    ):
        return "[인증정보 포함 · 비공개]"
    if re.search(r"(?i)(?:system prompt|developer message|시스템\s*(?:지침|프롬프트))\s*[:：]", text):
        return "[내부 지침 포함 의심 · 비공개]"
    # 마스킹으로 인해 뒤에 있는 탐지 구간의 문자 위치가 밀리지 않게 한다.
    text = re.sub(r"https?://\S+|[A-Za-z0-9_=/+-]{32,}",
                  lambda m: "[링크·식별자]".ljust(len(m[0])) if span is not None else "[링크·식별자]", text, flags=re.I)
    text = ai_guardrails.mask_tool_text(text, span=span)
    text = " ".join(text.split())
    return (text if len(text) <= limit else text[:limit - 1] + "…") or None


def _review_header(
    review: dict[str, str], rows: dict, notice: tuple[str, cheezone.Detection] | None = None,
) -> bytes:
    output = rows.get("output", {})
    question = _excerpt(review.get("question"), 240)
    if output.get("instruction"):
        answer = "[내부 지침 노출 의심 · 비공개]"
    elif output.get("credential"):
        answer = "[인증정보 포함 · 비공개]"
    else:
        answer = _excerpt(review.get("answer"), 480)
    # 기존 4 KiB 한도 안에서 질문·답변을 보존하고 공고 발췌만 줄인다.
    payload = {"question": question, "answer": answer}
    def encode() -> bytes:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    data = encode()
    if len(data) > 3072:
        raise ValueError("review excerpt too large")
    if notice and len(rows.get("document", {}).get("detections", [])) == 1:
        try:
            text, hit = notice
            excerpt = _excerpt(text, 800, span=(hit.start, hit.end))
            if excerpt:
                payload["noticeExcerpt"] = excerpt
                candidate = encode()
                if len(candidate) > 3072:
                    # JSON 이스케이프까지 포함해 문자당 최대 4바이트를 확보한다.
                    budget = (3072 - len(data) - 32) // 4
                    if budget < 2:
                        return base64.b64encode(data)
                    payload["noticeExcerpt"] = excerpt[:budget - 1] + "…"
                    candidate = encode()
                if len(candidate) <= 3072:
                    data = candidate
        except Exception as error:
            logging.getLogger(__name__).warning("security_notice_omitted kind=%s", type(error).__name__)
    return base64.b64encode(data)


class SecurityBlocked(HTTPException):
    def __init__(self) -> None:
        super().__init__(422, detail={"code": "AI_SECURITY_BLOCKED"})


# 요청 모델의 필드명과 마스킹된 도구 응답에서 실제 문구가 담긴 항목만 고른다.
# 본문 안의 문자열은 모양이 식별자와 비슷해도 지우지 않는다.
_CHEEZONE_TEXT_FIELDS = frozenset({
    "message", "content", "question", "query", "search_query", "pending_search_question",
    "region", "industry", "support_purpose",
    "text", "title", "organization", "summary", "categories", "regions", "target_description",
    "application_period", "additionalFacts", "coverageWarnings",
    "userMessage", "sectionTitle", "sectionDescription", "label", "guidance", "options", "value",
    "context", "currentText", "exampleText",
    "companyName", "companyRegion", "companyIndustry", "programTitle", "interestAreas",
    "introduction", "capabilities", "body",
})


def _text_fields(value: object, field: str | None = None) -> Iterator[tuple[str | None, str]]:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="python")
    if isinstance(value, str):
        yield field, unicodedata.normalize("NFKC", value).translate({8203: None, 65279: None})
    elif isinstance(value, dict):
        for key, child in value.items():
            yield from _text_fields(child, key)
    elif isinstance(value, (tuple, list)):
        for child in value:
            yield from _text_fields(child, field)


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


async def inspect_text(
    value: object, stage: Stage, *, kinds: set[str] | None = None, indexing: bool = False,
) -> None:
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
    fields = list(_text_fields(value))
    text = "\n\0\n".join(part for _, part in fields)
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
    _record(
        stage, None if allowed else "instruction", nemo=bool(text),
        presidio=stage == "output" or checked, kinds=kinds,
    )
    scans = _scans.get()
    if scans is not None and text and not indexing and stage in ("input", "document", "tool"):
        # 일반 질문처럼 이름 없이 직접 전달한 문자열과 내용 필드만 한 번에 검사한다.
        model_text = "\n\n".join(
            part for name, part in fields if (name is None or name in _CHEEZONE_TEXT_FIELDS) and part.strip()
        )
        if model_text:
            document = model_text if stage == "document" and review is not None else None
            scans.append(((stage, tool_task.get()), checked, asyncio.create_task(cheezone.observe(model_text)), document))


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
        text = "\n\0\n".join(part for _, part in _text_fields(call["args"]))
        if _secret.search(text):
            reasons[index] = "credential"
        elif text and not await ai_guardrails.allows_text(text, output=False):
            reasons[index] = "instruction"
    _record_checks("tool_call", reasons, nemo=True)


async def inspect_tool_replies(calls: list[dict], replies: list[dict]) -> None:
    reasons = await ai_guardrails.tool_result_block_reasons(calls, replies)
    _record_checks("tool", reasons, nemo=True)


@router.get("/security/summary")
def security_summary():
    with _lock:
        return {"startedAt": _started, **{key: _counts[key] for key in (
            "input", "document", "tool_call", "tool", "output", "instruction", "credential", "personal", "policy",
        )}}
