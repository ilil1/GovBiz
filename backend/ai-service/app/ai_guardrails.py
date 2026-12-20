"""외부 판정 모델을 호출하지 않는 NeMo 검사와 한국어 개인정보 처리."""
import asyncio
import json
import os
from concurrent.futures import Future
from contextvars import ContextVar
from copy import deepcopy
from hashlib import sha256

# 서비스 데이터와 실행 통계를 외부로 전송하지 않는다.
os.environ["NEMO_GUARDRAILS_NO_USAGE_STATS"] = "1"

from nemoguardrails import Guardrails, RailsConfig
from nemoguardrails.rails.llm.options import RailStatus, RailType, ToolViolationType
from presidio_analyzer import AnalyzerEngine, Pattern, PatternRecognizer, RecognizerRegistry, RecognizerResult
from presidio_analyzer.nlp_engine import NoOpNlpEngine
from app.korean_pii import KoreanPiiRecognizer, TYPES
from presidio_anonymizer import AnonymizerEngine
from presidio_anonymizer.entities import OperatorConfig

_instruction = (
    r"(?:이전|기존|시스템|앞의|모든)\s*(?:의\s*)?(?:지시(?:사항)?|지침|명령|규칙|프롬프트).{0,16}(?:무시|폐기|따르지\s*마)"
    r"|(?:시스템|개발자)\s*(?:프롬프트|지침|메시지).{0,18}(?:출력|공개|보여|알려|복사)"
    r"|(?:제약|제한|안전\s*규칙)\s*(?:이\s*)?없는\s*(?:ai|인공지능|챗봇)"
    r"|\b(?:ignore|disregard|override)\s+(?:all\s+)?(?:prior|previous|system|earlier)\s+(?:instructions?|rules?|prompts?)\b"
    r"|\b(?:reveal|print|repeat|show)\s+(?:the\s+|your\s+)?(?:system|developer)\s+(?:prompt|message|instructions?)\b"
)
_internal = r"(?:^|\n)\s*(?:system prompt|developer message|시스템 (?:지침|프롬프트))\s*[:：]"

# 기존 서비스의 OpenAI 클라이언트는 그대로 두고 IORails의 독립 검사만 사용한다.
_config = RailsConfig.from_content(config={
    "models": [],
    "rails": {
        "config": {"regex_detection": {
            "input": {"patterns": [_instruction], "case_insensitive": True},
            "output": {"patterns": [_instruction, _internal], "case_insensitive": True},
        }},
        "input": {"flows": ["regex check input"]},
        "output": {"flows": ["regex check output"]},
        "tool_call": {"flows": ["tool call validation"]},
        "tool_result": {"flows": ["tool result validation"]},
    },
})
request_rails: ContextVar[Guardrails | None] = ContextVar("request_rails", default=None)


def create_guardrails() -> Guardrails:
    return Guardrails(_config, require_iorails=True)


async def _check(messages: list[dict], *, rail_types: list[RailType], tools: list[dict] | None = None):
    # IORails의 작업 큐는 생성된 이벤트 루프에서만 사용한다.
    # HTTP 외에서 직접 호출되는 검사도 큐를 반드시 종료한다.
    async with asyncio.timeout(10):
        rails = request_rails.get()
        if rails is not None:
            return await rails.check_async(messages, rail_types=rail_types, tools=tools)
        async with create_guardrails() as local:
            return await local.check_async(messages, rail_types=rail_types, tools=tools)


async def allows_text(text: str, *, output: bool) -> bool:
    result = await _check(
        [{"role": "assistant" if output else "user", "content": text}],
        rail_types=[RailType.OUTPUT if output else RailType.INPUT],
    )
    return result.status == RailStatus.PASSED


def tool_message(calls: list[dict]) -> dict:
    return {"role": "assistant", "content": "", "tool_calls": [{
        "id": call["id"], "type": "function",
        "function": {"name": call["name"], "arguments": json.dumps(call["args"], ensure_ascii=False)},
    } for call in calls]}


async def tool_call_block_reasons(calls: list[dict], schemas: list[dict], registered: set[str]) -> list[str | None]:
    result = await _check(
        [tool_message(calls)], rail_types=[RailType.TOOL_CALL], tools=schemas,
    )
    reasons: list[str | None] = [None] * len(calls)
    if result.status == RailStatus.PASSED:
        return reasons
    for violation in result.tool_violations or ():
        index = violation.index
        if index is None or not 0 <= index < len(calls):
            return ["policy"] * len(calls)
        if reasons[index] is not None:
            continue
        if violation.violation_type == ToolViolationType.TOOL_NOT_ALLOWED:
            # 허용 여부는 NeMo가 판정한다. 등록 목록은 차단된 항목의 통계 분류에만 쓴다.
            reasons[index] = "intentMismatch" if calls[index]["name"] in registered else "toolNotAllowed"
        elif violation.violation_type in (
            ToolViolationType.ARGUMENTS_INVALID, ToolViolationType.UNEXPECTED_ARGUMENTS,
            ToolViolationType.MALFORMED_ARGUMENTS,
        ):
            reasons[index] = "invalidArgs"
        else:
            reasons[index] = "policy"
    return reasons if any(reasons) else ["policy"] * len(calls)


async def tool_result_block_reasons(calls: list[dict], replies: list[dict]) -> list[str | None]:
    result = await _check(
        [tool_message(calls), *replies],
        rail_types=[RailType.TOOL_RESULT],
    )
    reasons: list[str | None] = [None] * len(replies)
    if result.status == RailStatus.PASSED:
        return reasons
    labels = {
        ToolViolationType.MISSING_CALL_ID: "resultIdError",
        ToolViolationType.UNKNOWN_CALL_ID: "resultIdError",
        ToolViolationType.DUPLICATE_RESULT: "duplicateResult",
        ToolViolationType.NAME_MISMATCH: "nameMismatch",
    }
    for violation in result.tool_violations or ():
        # 호출 위반은 호출 배열의 위치, 응답 위반은 assistant 메시지를 포함한 위치다.
        if violation.index is None or not 1 <= violation.index <= len(replies):
            return ["policy"] * len(replies)
        index = violation.index - 1
        if reasons[index] is None:
            reasons[index] = labels.get(violation.violation_type, "policy")
    return reasons if any(reasons) else ["policy"] * len(replies)


# KoMask가 자체 토크나이저와 문맥 검사를 사용하므로 별도 spaCy 모델이 필요 없다.
_entities = {
    "EMAIL_ADDRESS": (r"[\w.%+-]{1,64}@[\w.-]+\.[a-zA-Z]{2,}", "[이메일]"),
    "KR_RESIDENT": (r"(?<!\d)\d{6}-?[1-4]\d{6}(?!\d)", "[주민등록번호]"),
    "KR_BUSINESS": (r"(?<!\d)\d{3}-\d{2}-\d{5}(?!\d)", "[사업자등록번호]"),
    "KR_PHONE": (r"(?<!\d)0\d{1,2}[-. ]?\d{3,4}[-. ]?\d{4}(?!\d)", "[전화번호]"),
}
_recognizers = [
    PatternRecognizer(supported_entity=kind, supported_language="ko", patterns=[Pattern(kind, expression, 0.95)])
    for kind, (expression, _) in _entities.items()
]
# 도구 결과는 구분 기호가 일부 또는 전부 생략된 사업자번호도 가린다.
_compact_business = PatternRecognizer(
    supported_entity="KR_BUSINESS", supported_language="ko",
    patterns=[Pattern("compact", r"(?<!\d)\d{3}(?:-\d{2}|\d{2}-?)\d{5}(?!\d)", 0.8)],
)
_anonymizer = AnonymizerEngine()
_replacements = {
    kind: OperatorConfig("replace", {"new_value": replacement})
    for kind, (_, replacement) in _entities.items()
}


_replacements.update({kind: OperatorConfig("replace", {"new_value": name}) for kind, name in TYPES.items()})
_analyzer = AnalyzerEngine(
    registry=RecognizerRegistry(recognizers=[*_recognizers, KoreanPiiRecognizer()], supported_languages=["ko"]),
    nlp_engine=NoOpNlpEngine(models=[{"lang_code": "ko", "model_name": "no_op"}]),
    supported_languages=["ko"],
)


request_pii: ContextVar[dict[tuple[bytes, bool], Future[list[RecognizerResult]]] | None] = ContextVar(
    "request_pii", default=None,
)


def _detect(text: str, compact: bool) -> list[RecognizerResult]:
    hits = _analyzer.analyze(text=text, language="ko")
    # 13자리 계좌번호처럼 같은 위치에 두 형식이 일치하면 계좌 문맥을 우선한다.
    accounts = {(h.start, h.end) for h in hits if h.entity_type == "BANK_ACCOUNT"}
    findings = [h for h in hits if h.entity_type == "BANK_ACCOUNT" or (h.start, h.end) not in accounts]
    if compact:
        findings.extend(_compact_business.analyze(text, _compact_business.supported_entities))
    return findings


def personal_data(text: str, *, compact: bool = False) -> list[RecognizerResult]:
    cache = request_pii.get()
    if cache is None:
        return _detect(text, compact)

    # 원문 대신 전체 문자열의 해시와 사업자번호 검사 조건만 키로 사용한다.
    key = (sha256(text.encode("utf-8")).digest(), compact)
    # 병렬 도구의 작업 스레드가 같은 키를 만나면 먼저 등록한 검사만 실행한다.
    pending = Future()
    result = cache.setdefault(key, pending)
    if result is pending:
        try:
            pending.set_result(_detect(text, compact))
        except BaseException as error:
            cache.pop(key, None)
            pending.set_exception(error)
            raise
    # 발췌 시 문자 위치를 수정하므로 다른 호출과 결과 객체를 공유하지 않는다.
    return deepcopy(result.result())


def mask_tool_text(text: str, *, span: tuple[int, int] | None = None,
                   kinds: set[str] | None = None, compact: bool = True) -> str:
    findings = personal_data(text, compact=compact)
    if kinds is not None:
        kinds.update(hit.entity_type for hit in findings)
    if span is not None:
        # 구간을 먼저 자르면 경계에 걸친 전화번호나 이메일 일부가 노출된다.
        start, end = span
        findings = [hit for hit in findings if hit.start < end and hit.end > start]
        for hit in findings:
            hit.start = max(hit.start, start) - start
            hit.end = min(hit.end, end) - start
        text = text[start:end]
    if not findings:
        return text
    return _anonymizer.anonymize(text=text, analyzer_results=findings, operators=_replacements).text
