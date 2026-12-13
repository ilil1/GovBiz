"""모델에 보내는 비신뢰 텍스트와 사용자에게 보낼 답변을 검사한다."""
import logging
import re
import unicodedata
from collections import Counter
from datetime import UTC, datetime
from threading import Lock
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter(prefix="/internal/v1")
_started = datetime.now(UTC)
_counts: Counter[str] = Counter()
_lock = Lock()
Stage = Literal["input", "document", "tool", "output"]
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


def inspect_text(value: object, stage: Stage) -> None:
    """검증된 계약의 텍스트 값만 순회한다. 사용자 원문과 탐지 문자열은 기록하지 않는다."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="python")
    if isinstance(value, dict):
        for child in value.values():
            inspect_text(child, stage)
    elif isinstance(value, (tuple, list)):
        for child in value:
            inspect_text(child, stage)
    elif isinstance(value, str):
        text = unicodedata.normalize("NFKC", value).translate({8203: None, 65279: None})
        if _secret.search(text):
            reason = "credential"
        elif stage == "output" and _personal.search(text):
            reason = "personal"
        elif _instruction.search(text) or (stage == "output" and _internal.search(text)):
            reason = "instruction"
        else:
            return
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
