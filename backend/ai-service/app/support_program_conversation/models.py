import re
import unicodedata
from datetime import date
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


SCHEMA_VERSION = "govbiz-support-program-conversation-v1"


def validate_text(value: str, maximum: int, *, allow_layout: bool = False) -> str:
    if not value.strip():
        raise ValueError("text must not be blank")
    if sum(2 if ord(character) > 0xFFFF else 1 for character in value) > maximum:
        raise ValueError("text exceeds the UTF-16 length limit")
    if any(
        unicodedata.category(character).startswith("C")
        and not (allow_layout and character in "\n\r\t")
        for character in value
    ):
        raise ValueError("text contains a forbidden control character")
    return value


# Bidirectional controls can make shown text differ from what is stored (Trojan Source, CVE-2021-42574).
BIDI_CONTROLS = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def validate_message(value: str) -> str:
    """The user's own words. Unlike other text it keeps format characters such as the joiner (ZWJ) inside 👩‍💻 or a
    zero-width space pasted from a web page, and emoji newer than this Unicode version (unassigned here). Control,
    bidirectional, surrogate, private-use and noncharacter code points are still refused."""
    if not "".join(character for character in value if unicodedata.category(character) != "Cf").strip():
        raise ValueError("text must not be blank")
    if sum(2 if ord(character) > 0xFFFF else 1 for character in value) > 500:
        raise ValueError("text exceeds the UTF-16 length limit")
    for character in value:
        category, code = unicodedata.category(character), ord(character)
        if (
            (category == "Cc" and character not in "\n\r\t") or category in {"Cs", "Co"} or character in BIDI_CONTROLS
            or 0xFDD0 <= code <= 0xFDEF or code & 0xFFFE == 0xFFFE
        ):
            raise ValueError("text contains a forbidden control character")
    return value


def validate_calendar_date(value: str) -> str:
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None:
        raise ValueError("date must be YYYY-MM-DD")
    date.fromisoformat(value)
    return value


QueryText = Annotated[str, Field(min_length=1, max_length=500), AfterValidator(
    lambda value: validate_text(value, 500, allow_layout=True)
)]
MessageText = Annotated[str, Field(min_length=1, max_length=500), AfterValidator(validate_message)]
RegionText = Annotated[str, Field(min_length=1, max_length=50), AfterValidator(
    lambda value: validate_text(value, 50)
)]
ConditionText = Annotated[str, Field(min_length=1, max_length=100), AfterValidator(
    lambda value: validate_text(value, 100)
)]
ShortText = Annotated[str, Field(min_length=1, max_length=160), AfterValidator(
    lambda value: validate_text(value, 160)
)]
AnswerText = Annotated[str, Field(min_length=1, max_length=1000), AfterValidator(
    lambda value: validate_text(value, 1000, allow_layout=True)
)]
DateText = Annotated[str, Field(min_length=10, max_length=10), AfterValidator(validate_calendar_date)]
UpdateField = Literal["QUERY", "REGION", "INDUSTRY", "ESTABLISHED_ON", "FOUNDED_YEAR", "SUPPORT_PURPOSE", "ACCEPTING_ONLY"]


class ConversationCompanyConditions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    region: RegionText | None
    industry: ConditionText | None
    established_on: DateText | None = Field(alias="establishedOn")
    support_purpose: ConditionText | None = Field(alias="supportPurpose")
    founded_year: int | None = Field(default=None, alias="foundedYear", strict=True, ge=1900, le=9999, exclude_if=lambda value: value is None)


class ConversationContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    query: QueryText | None
    accepting_only: bool = Field(alias="acceptingOnly", strict=True)
    company_conditions: ConversationCompanyConditions = Field(alias="companyConditions")

    def validate_reference_date(self, reference_date: str) -> None:
        founded_year = self.company_conditions.founded_year
        established_on = self.company_conditions.established_on
        if founded_year is not None and founded_year > int(reference_date[:4]):
            raise ValueError("foundedYear must not be in the future")
        if founded_year is not None and established_on is not None:
            raise ValueError("provide either foundedYear or establishedOn")
        if established_on is not None and not "1900-01-01" <= established_on <= reference_date:
            raise ValueError("establishedOn must be between 1900-01-01 and referenceDate")


class PendingClarification(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    question: ShortText
    draft_context: ConversationContext = Field(alias="draftContext")


class LastConversationSearch(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    context: ConversationContext
    result_count: int = Field(alias="resultCount", strict=True, ge=0)


class SupportProgramConversationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    schema_version: Literal[SCHEMA_VERSION] = Field(alias="schemaVersion")
    message: MessageText
    context: ConversationContext
    pending_clarification: PendingClarification | None = Field(default=None, alias="pendingClarification")
    pending_proposal: ConversationContext | None = Field(default=None, alias="pendingProposal")
    last_search: LastConversationSearch | None = Field(default=None, alias="lastSearch")
    reference_date: DateText = Field(alias="referenceDate")

    @model_validator(mode="after")
    def validate_context_dates(self) -> Self:
        if self.pending_clarification is not None and self.pending_proposal is not None:
            raise ValueError("pendingClarification and pendingProposal are mutually exclusive")
        self.context.validate_reference_date(self.reference_date)
        if self.pending_clarification is not None:
            self.pending_clarification.draft_context.validate_reference_date(self.reference_date)
        if self.pending_proposal is not None:
            self.pending_proposal.validate_reference_date(self.reference_date)
        if self.last_search is not None:
            self.last_search.context.validate_reference_date(self.reference_date)
        return self


class ConversationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    field: UpdateField
    operation: Literal["SET", "CLEAR"]
    value: Annotated[str, Field(min_length=1, max_length=500)] | None
    evidence: ShortText

    @model_validator(mode="after")
    def validate_operation(self) -> Self:
        if self.operation == "CLEAR":
            if self.value is not None:
                raise ValueError("CLEAR requires a null value")
            return self
        if self.value is None:
            raise ValueError("SET requires a value")
        if self.field == "ACCEPTING_ONLY":
            if self.value not in ("true", "false"):
                raise ValueError("ACCEPTING_ONLY requires the string true or false")
        elif self.field == "FOUNDED_YEAR":
            if re.fullmatch(r"[0-9]{4}", self.value) is None or self.evidence not in (self.value, self.value + "년"):
                raise ValueError("foundedYear must equal the explicitly quoted year")
        elif self.field == "ESTABLISHED_ON":
            validate_calendar_date(self.value)
            # Quote the full date alone: YYYY-MM-DD, YYYY년 M월 D일 or the numeric date of the Korean punctuation
            # rules (2021. 3. 15.). Neither relative age nor a date mentioned only in the previous question/context
            # can authorize a new date.
            spelled_date = (
                re.fullmatch(r"([0-9]{4})년\s*([0-9]{1,2})월\s*([0-9]{1,2})일", self.evidence)
                or re.fullmatch(r"([0-9]{4})\s*\.\s*([0-9]{1,2})\s*\.\s*([0-9]{1,2})\.?", self.evidence)
            )
            if spelled_date is not None:
                explicit_date = date(*(int(part) for part in spelled_date.groups())).isoformat()
            else:
                explicit_date = validate_calendar_date(self.evidence)
            if explicit_date != self.value:
                raise ValueError("establishedOn must equal the explicitly quoted date")
        else:
            maximum = {"QUERY": 500, "REGION": 50, "INDUSTRY": 100, "SUPPORT_PURPOSE": 100}[self.field]
            validate_text(self.value, maximum, allow_layout=self.field == "QUERY")
        return self


AnswerKind = Literal["RESULT_SUMMARY", "SEARCH_HELP", "OUT_OF_SCOPE", "CANCEL_GUIDANCE"]
ClarificationKind = Literal[
    "QUERY", "REGION", "INDUSTRY", "ESTABLISHMENT", "SUPPORT_PURPOSE", "ACCEPTING_ONLY", "CHANGE_TARGET",
]


class SupportProgramConversationOutput(BaseModel):
    """모델은 조건 변경과 안내 종류만 선택한다. 사용자에게 보낼 문장은 생성하지 않는다."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    status: Literal["READY", "CLARIFICATION_REQUIRED", "ANSWERED"]
    updates: list[ConversationUpdate] = Field(max_length=7)
    answer_kind: AnswerKind | None = Field(alias="answerKind")
    clarification_kind: ClarificationKind | None = Field(alias="clarificationKind")

    @model_validator(mode="after")
    def validate_status_and_unique_fields(self) -> Self:
        if len({update.field for update in self.updates}) != len(self.updates):
            raise ValueError("each field can be updated only once")
        if (self.status == "CLARIFICATION_REQUIRED") != (self.clarification_kind is not None):
            raise ValueError("only CLARIFICATION_REQUIRED requires clarificationKind")
        if (self.status == "ANSWERED") != (self.answer_kind is not None):
            raise ValueError("only ANSWERED requires answerKind")
        if self.status == "ANSWERED" and self.updates:
            raise ValueError("ANSWERED must not change conditions")
        return self


class SupportProgramConversationResponse(BaseModel):
    """기존 Core 응답 계약. 안내문은 Service가 허용된 문구와 검색 건수로 작성한다."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    schema_version: Literal[SCHEMA_VERSION] = Field(alias="schemaVersion")
    status: Literal["READY", "CLARIFICATION_REQUIRED", "ANSWERED"]
    updates: list[ConversationUpdate] = Field(max_length=7)
    clarification_question: ShortText | None = Field(alias="clarificationQuestion")
    # 화면이 질문 종류에 맞는 선택지를 보일 수 있게 정해진 질문 문구의 종류 코드만 전달한다.
    clarification_kind: ClarificationKind | None = Field(
        default=None, alias="clarificationKind", exclude_if=lambda value: value is None,
    )
    answer: AnswerText | None = None
    # 모델 출력과 분리한 내부 응답 필드. 치환 시에만 Core가 근거 문구를 검사하는 데 사용한다.
    masked_message: str | None = Field(default=None, alias="maskedMessage", exclude_if=lambda v: v is None)
    input_digest: str | None = Field(default=None, alias="inputDigest", exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def validate_response_contract(self) -> Self:
        if len({update.field for update in self.updates}) != len(self.updates):
            raise ValueError("each field can be updated only once")
        if (self.status == "CLARIFICATION_REQUIRED") != (self.clarification_question is not None):
            raise ValueError("only CLARIFICATION_REQUIRED requires a question")
        if (self.status == "CLARIFICATION_REQUIRED") != (self.clarification_kind is not None):
            raise ValueError("only CLARIFICATION_REQUIRED carries its question kind")
        if self.status == "ANSWERED":
            if self.answer is None or self.updates:
                raise ValueError("ANSWERED requires an answer and no updates")
        elif self.answer is not None:
            raise ValueError("only ANSWERED permits an answer")
        return self
