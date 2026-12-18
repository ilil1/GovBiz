"""외부 판정 모델을 호출하지 않는 NeMo 검사와 한국어 개인정보 처리."""
import asyncio
import json
import os
from contextvars import ContextVar

# 서비스 데이터와 실행 통계를 외부로 전송하지 않는다.
os.environ["NEMO_GUARDRAILS_NO_USAGE_STATS"] = "1"

from nemoguardrails import Guardrails, RailsConfig
from nemoguardrails.rails.llm.options import RailStatus, RailType
from presidio_analyzer import Pattern, PatternRecognizer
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


def tool_message(call: dict) -> dict:
    return {"role": "assistant", "content": "", "tool_calls": [{
        "id": call["id"], "type": "function",
        "function": {"name": call["name"], "arguments": json.dumps(call["args"], ensure_ascii=False)},
    }]}


async def allows_call(call: dict, schemas: list[dict]) -> bool:
    result = await _check(
        [tool_message(call)], rail_types=[RailType.TOOL_CALL], tools=schemas,
    )
    return result.status == RailStatus.PASSED


async def allows_result(call: dict, message_id: str, name: str | None, content: str) -> bool:
    result = await _check(
        [tool_message(call), {"role": "tool", "tool_call_id": message_id, "name": name, "content": content}],
        rail_types=[RailType.TOOL_RESULT],
    )
    return result.status == RailStatus.PASSED


# PatternRecognizer를 직접 호출한다. spaCy 모델 다운로드나 외부 NLP 서버가 필요 없다.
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


def contains_personal_data(text: str) -> bool:
    return any(recognizer.analyze(text, recognizer.supported_entities) for recognizer in _recognizers)


def mask_tool_text(text: str, *, span: tuple[int, int] | None = None) -> str:
    findings = [
        result for recognizer in (*_recognizers, _compact_business)
        for result in recognizer.analyze(text, recognizer.supported_entities)
    ]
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
