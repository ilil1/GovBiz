"""운영 표본의 무료 구조 검사와 사람 검토. 모델 호출이나 자동 품질 합격은 없다."""

import hashlib
import json
import re
import uuid
from datetime import UTC, timedelta
from unicodedata import category
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.db.models.functions import TruncDate
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import (
    ProductionQualitySample,
    ProductionRegressionCandidate,
    ProductionSampleDay,
    ProductionSampleReview,
)

SCOPE = "support-program-evidence-answer"
OPERATION_SCOPES = {
    "assistant-agent",
    "support-program-search",
    "application-document-generation",
    "combination-review",
}
SCOPES = {SCOPE, *OPERATION_SCOPES}
OPERATION_STATUSES = {"COMPLETED", "NO_RESULTS", "INSUFFICIENT_EVIDENCE"}
REVIEW_CRITERIA = {
    SCOPE: (
        ("근거 일치", "답변의 주장이 저장된 근거에 의해 뒷받침됩니까?"),
        ("질문 관련성", "질문에 필요한 내용을 답했습니까?"),
        ("중요 조건 포함", "지원 자격·제한 등 중요한 조건을 빠뜨리지 않았습니까?"),
    ),
    "assistant-agent": (
        ("근거·실행 일치", "응답이 제공된 근거와 실제 선택한 작업에 부합합니까?"),
        ("작업 선택 적절성", "사용자의 요청에 맞는 기능을 선택하고 응답했습니까?"),
        ("안내 완전성", "필요한 확인·다음 단계·제한 사항을 빠뜨리지 않았습니까?"),
    ),
    "support-program-search": (
        ("결과·공고 일치", "결과의 추천 사유와 조건이 저장된 공고 정보로 뒷받침됩니까?"),
        ("검색 관련성", "검색어와 공개된 검색 조건에 맞는 결과입니까?"),
        (
            "조건·한계 안내",
            "확인 가능한 조건과 미확인 조건을 구분했습니까? 전체 검색 재현율은 판단하지 않습니다.",
        ),
    ),
    "application-document-generation": (
        ("작성 사실 일치", "초안이 제공된 사실에 기반하며 확인되지 않은 실적을 만들지 않았습니까?"),
        ("문항 적합성", "초안이 문항의 작성 요구에 답합니까?"),
        ("작성 요구 충족", "필수 항목과 분량 등 확인 가능한 작성 조건을 충족합니까?"),
    ),
    "combination-review": (
        ("판단 근거 일치", "중복 검토의 판단이 두 공고의 공개 조건과 제공된 상황에 근거합니까?"),
        ("비교 적절성", "사용자가 선택한 두 공고와 검토 상황에 맞게 비교했습니까?"),
        (
            "주의사항 완전성",
            "불확실한 조건·추가 확인 사항을 명시하고 기관의 확정 판단처럼 표현하지 않았습니까?",
        ),
    ),
}
MAX_BODY_BYTES = 100 * 1024
HEX64 = re.compile(r"^[a-f0-9]{64}$")
STATUSES = {"ANSWERED", "INSUFFICIENT_EVIDENCE"}
DECISIONS = {"yes", "no", "unknown"}
# 고정 패턴만 사용한다. 원문·예외를 로그로 내보내지 않으며 의미 기반 PII 검출을 주장하지 않는다.
PRIVATE_PATTERNS = (
    re.compile(r"https?://[^\s]*[?&](?:X-Amz-[^=]*|signature|token|credential)=[^\s]+", re.I),
    re.compile(r"\b(?:set-cookie|cookie)\s*:\s*[^\r\n]+", re.I),
    re.compile(r"[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I),
    re.compile(r"(?<!\d)\d{6}\s*[-–]?\s*[1-8]\d{6}(?!\d)"),
    re.compile(
        r"(?<!\w)(?:\+82[- .]?|0)(?:1[016789]|2|[3-6][1-5]|70)[- .]?\d{3,4}[- .]?\d{4}(?!\d)"
    ),
    re.compile(r"\bBearer\s+[A-Za-z0-9_.~+/=-]+", re.I),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)\b"),
    re.compile(
        r"\b(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|password|secret|token"
        r"|set-cookie|cookie)"
        r"\s*[=:]\s*[\"']?[^\s\"',;]+",
        re.I,
    ),
)


class ProductionQualityError(Exception):
    def __init__(self, code, status=400):
        self.code = code
        self.status = status
        super().__init__(code)


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def redact(value):
    for pattern in PRIVATE_PATTERNS:
        value = pattern.sub("[REDACTED]", value)
    return value


def cutoff():
    return timezone.now() - timedelta(days=settings.LLMOPS_PRODUCTION_SAMPLE_RETENTION_DAYS)


def retained_samples():
    return ProductionQualitySample.objects.filter(received_at__gte=cutoff())


def exact_fields(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys():
        raise ProductionQualityError("INVALID_SAMPLE_FIELDS")
    if value.keys() - set(required) - set(optional):
        raise ProductionQualityError("UNKNOWN_SAMPLE_FIELDS")


def text(value, maximum, *, blank=False):
    if not isinstance(value, str) or len(value) > maximum or (not blank and not value.strip()):
        raise ProductionQualityError("INVALID_TEXT")
    if any(category(c).startswith("C") and c not in "\n\r\t" for c in value):
        raise ProductionQualityError("INVALID_TEXT")
    return value


def identifier(value):
    text(value, 320)
    source, separator, original = value.partition(":")
    if (
        not separator
        or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", source)
        or not 1 <= len(original) <= 255
        or value != value.strip()
        or original != original.strip()
        or any(category(c).startswith("C") for c in value)
        or redact(value) != value
    ):
        raise ProductionQualityError("INVALID_DOCUMENT_ID")
    return value


def request_uuid(value):
    if not isinstance(value, str):
        raise ProductionQualityError("INVALID_REQUEST_ID")
    try:
        return uuid.UUID(value)
    except ValueError:
        raise ProductionQualityError("INVALID_REQUEST_ID") from None


def integer(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ProductionQualityError("INVALID_INTEGER")
    return value


def citation_ids(value):
    if (
        not isinstance(value, list)
        or len(value) > 5
        or any(not isinstance(item, str) or not HEX64.fullmatch(item) for item in value)
        or len(set(value)) != len(value)
    ):
        raise ProductionQualityError("INVALID_CITATION_IDS")
    return value


def validate_sample(payload):
    exact_fields(
        payload,
        {
            "schema_version",
            "id",
            "captured_at",
            "scope",
            "sample_rate_bps",
            "source_document_id",
            "trace_id",
            "release",
            "material",
        },
        {"evidence_redacted"},
    )
    evidence_redacted = payload.get("evidence_redacted", False)
    if type(evidence_redacted) is not bool:
        raise ProductionQualityError("INVALID_EVIDENCE_REDACTION")
    version = integer(payload["schema_version"], 1, 2)
    request_uuid(payload["id"])
    scope = payload["scope"]
    if not isinstance(scope, str) or scope not in SCOPES:
        raise ProductionQualityError("UNSUPPORTED_SAMPLE_SCOPE")
    if (scope == SCOPE) != (version == 1):
        raise ProductionQualityError("SAMPLE_SCHEMA_SCOPE_MISMATCH")
    integer(payload["sample_rate_bps"], 1, 10000)
    if version == 1 or payload["source_document_id"] != "":
        identifier(payload["source_document_id"])
    if not isinstance(payload["captured_at"], str):
        raise ProductionQualityError("INVALID_CAPTURE_TIME")
    try:
        captured = parse_datetime(payload["captured_at"])
    except ValueError:
        captured = None
    if captured is None or timezone.is_naive(captured):
        raise ProductionQualityError("INVALID_CAPTURE_TIME")
    if payload["trace_id"] is not None and (
        not isinstance(payload["trace_id"], str)
        or not re.fullmatch(r"[a-f0-9]{32}", payload["trace_id"])
    ):
        raise ProductionQualityError("INVALID_TRACE_ID")
    if payload["release"] is not None and (
        not isinstance(payload["release"], str)
        or not re.fullmatch(r"[a-f0-9]{40}", payload["release"])
    ):
        raise ProductionQualityError("INVALID_RELEASE")
    material = payload["material"]
    clean = (
        validate_evidence_material(material, payload["source_document_id"])
        if version == 1
        else validate_operation_material(material, scope)
    )
    return {
        "id": request_uuid(payload["id"]),
        "captured_at": captured,
        "scope": scope,
        "source_document_id": payload["source_document_id"],
        "sample_rate_bps": payload["sample_rate_bps"],
        "trace_id": payload["trace_id"],
        "release": payload["release"],
        "payload_sha256": digest(payload),
        "material": clean,
        "material_sha256": digest(clean),
        "redacted": evidence_redacted or clean != material,
    }


def validate_evidence_material(material, document_id):
    exact_fields(material, {"question", "chunks", "answer", "answer_status", "citation_chunk_ids"})
    text(material["question"], 500)
    text(material["answer"], 1200)
    if not isinstance(material["answer_status"], str) or material["answer_status"] not in STATUSES:
        raise ProductionQualityError("INVALID_ANSWER_STATUS")
    citation_ids(material["citation_chunk_ids"])
    chunks = material["chunks"]
    if not isinstance(chunks, list) or not 1 <= len(chunks) <= 5:
        raise ProductionQualityError("INVALID_CHUNKS")
    for chunk in chunks:
        exact_fields(chunk, {"id", "document_id", "order", "text"})
        if not isinstance(chunk["id"], str) or not HEX64.fullmatch(chunk["id"]):
            raise ProductionQualityError("INVALID_CHUNK_ID")
        if chunk["document_id"] != document_id:
            raise ProductionQualityError("CHUNK_DOCUMENT_MISMATCH")
        integer(chunk["order"], 0, 2147483647)
        text(chunk["text"], 12000)
    if len({chunk["id"] for chunk in chunks}) != len(chunks):
        raise ProductionQualityError("DUPLICATE_CHUNK_ID")
    return {
        **material,
        "question": redact(material["question"]),
        "answer": redact(material["answer"]),
        "chunks": [{**chunk, "text": redact(chunk["text"])} for chunk in chunks],
    }


def validate_operation_material(material, scope):
    """기능별로 선별한 검토용 사본만 허용한다. 원본 업무 DTO는 받지 않는다."""
    exact_fields(
        material,
        {
            "question",
            "contexts",
            "output",
            "output_status",
            "context_truncated",
            "output_truncated",
        },
    )
    text(material["question"], 4000)
    text(material["output"], 16000)
    if (
        not isinstance(material["output_status"], str)
        or material["output_status"] not in OPERATION_STATUSES
    ):
        raise ProductionQualityError("INVALID_OPERATION_STATUS")
    if any(type(material[key]) is not bool for key in ("context_truncated", "output_truncated")):
        raise ProductionQualityError("INVALID_TRUNCATION_FLAGS")
    contexts = material["contexts"]
    # 공고 검색은 검색 조건 한 건과 검색 후보 최대 20건을 함께 보관한다.
    max_contexts = 21 if scope == "support-program-search" else 20
    if not isinstance(contexts, list) or len(contexts) > max_contexts:
        raise ProductionQualityError("INVALID_CONTEXTS")
    for context in contexts:
        exact_fields(context, {"id", "label", "text"})
        if (
            not isinstance(context["id"], str)
            or not re.fullmatch(r"[A-Za-z0-9_:.\-]{1,128}", context["id"])
            or redact(context["id"]) != context["id"]
        ):
            raise ProductionQualityError("INVALID_CONTEXT_ID")
        text(context["label"], 200)
        text(context["text"], 12000)
    if len({context["id"] for context in contexts}) != len(contexts):
        raise ProductionQualityError("DUPLICATE_CONTEXT_ID")
    clean = {
        **material,
        "question": redact(material["question"]),
        "output": redact(material["output"]),
        "contexts": [
            {**context, "label": redact(context["label"]), "text": redact(context["text"])}
            for context in contexts
        ],
    }
    # 마스킹으로 길어진 값은 수신 때 거절한다. worker에서 뒤늦게 오류가 되지 않게 한다.
    text(clean["question"], 4000)
    text(clean["output"], 16000)
    for context in clean["contexts"]:
        text(context["label"], 200)
        text(context["text"], 12000)
    return clean


def ingest_sample(payload):
    if not settings.LLMOPS_PRODUCTION_SAMPLES_ENABLED:
        raise ProductionQualityError("PRODUCTION_SAMPLING_DISABLED", 503)
    values = validate_sample(payload)
    # 기존 ID 재전송을 먼저 확인해 같은 응답 재전송이 날짜·상한 검사를 다시 소비하지 않는다.
    with transaction.atomic():
        day = timezone.localdate()
        ProductionSampleDay.objects.get_or_create(day=day)
        counter = ProductionSampleDay.objects.select_for_update().get(day=day)
        existing = ProductionQualitySample.objects.filter(pk=values["id"]).first()
        if existing:
            if existing.payload_sha256 != values["payload_sha256"]:
                raise ProductionQualityError("SAMPLE_REQUEST_CONFLICT", 409)
            return existing, False
        now = timezone.now()
        if not now - timedelta(hours=24) <= values["captured_at"] <= now + timedelta(minutes=5):
            raise ProductionQualityError("CAPTURE_TIME_OUT_OF_RANGE")
        if counter.accepted >= settings.LLMOPS_PRODUCTION_SAMPLE_DAILY_LIMIT:
            raise ProductionQualityError("PRODUCTION_DAILY_LIMIT_REACHED", 429)
        try:
            with transaction.atomic():
                sample = ProductionQualitySample.objects.create(**values)
        except IntegrityError:
            # 자정 전후 다른 날짜 잠금을 획득한 같은 ID도 중복 저장하지 않는다.
            existing = ProductionQualitySample.objects.filter(pk=values["id"]).first()
            if existing is not None and existing.payload_sha256 == values["payload_sha256"]:
                return existing, False
            raise ProductionQualityError("SAMPLE_REQUEST_CONFLICT", 409) from None
        counter.accepted += 1
        counter.save(update_fields=["accepted"])
    return sample, True


def structural_checks(material, scope=SCOPE):
    """인용 참조와 응답 상태의 구조만 확인한다. 원문에 대한 의미적 지지는 판단하지 않는다."""
    if scope in OPERATION_SCOPES:
        validate_operation_material(material, scope)
        codes = []
        if not material["contexts"]:
            codes.append("CONTEXT_NOT_CAPTURED")
        if material["context_truncated"]:
            codes.append("CONTEXT_TRUNCATED")
        if material["output_truncated"]:
            codes.append("OUTPUT_TRUNCATED")
        return codes
    if scope != SCOPE:
        raise ProductionQualityError("UNSUPPORTED_SAMPLE_SCOPE")
    chunk_ids = {chunk["id"] for chunk in material["chunks"]}
    cited = material["citation_chunk_ids"]
    codes = []
    if not set(cited) <= chunk_ids:
        codes.append("CITATION_NOT_IN_CONTEXT")
    if material["answer_status"] == "ANSWERED" and not cited:
        codes.append("ANSWER_WITHOUT_CITATION")
    if material["answer_status"] == "INSUFFICIENT_EVIDENCE" and cited:
        codes.append("INSUFFICIENT_WITH_CITATION")
    return codes


def process_pending_samples(batch_size=25):
    integer(batch_size, 1, 1000)
    processed = 0
    # 각 행을 짧게 잠가 여러 워커가 같은 결과를 덮어쓰지 않는다. 외부 호출은 없다.
    for _ in range(batch_size):
        with transaction.atomic():
            sample = (
                retained_samples()
                .select_for_update(skip_locked=True)
                .filter(checks_status="pending")
                .order_by("received_at", "id")
                .first()
            )
            if sample is None:
                break
            try:
                if digest(sample.material) != sample.material_sha256:
                    raise ValueError("MATERIAL_CHANGED")
                sample.check_codes = structural_checks(sample.material, sample.scope)
                sample.checks_status = "checked"
            except Exception:
                # 저장 자료 손상 등은 정상 checked로 바꾸지 않고 고정 오류만 보관한다.
                sample.checks_status = "error"
                sample.check_codes = ["STRUCTURAL_CHECK_FAILED"]
            sample.checked_at = timezone.now()
            sample.save(update_fields=["checks_status", "check_codes", "checked_at"])
            processed += 1
    return processed


def prune_expired_samples():
    # 검토·회귀후보의 원문 사본도 CASCADE로 만료시켜 별도 보관 경로를 남기지 않는다.
    expired = cutoff()
    removed, _ = ProductionQualitySample.objects.filter(received_at__lt=expired).delete()
    ProductionSampleDay.objects.filter(day__lt=timezone.localdate(expired)).delete()
    return removed


def review_data(review):
    if review is None:
        return None
    return {
        "id": str(review.pk),
        "version": review.version,
        "verdict": review.verdict,
        "grounded": review.grounded,
        "relevant": review.relevant,
        "complete": review.complete,
        "note": review.note,
        "reference_answer": review.reference_answer,
        "expected_status": review.expected_status,
        "expected_citation_ids": review.expected_citation_ids,
        "reviewer": review.reviewed_by.get_username(),
        "created_at": review.created_at.isoformat(),
    }


def sample_data(sample, *, detail=False):
    reviews = list(sample.reviews.select_related("reviewed_by").order_by("-version"))
    candidate = ProductionRegressionCandidate.objects.filter(sample=sample).first()
    value = {
        "id": str(sample.pk),
        "scope": sample.scope,
        "regression_supported": sample.scope == SCOPE,
        "review_criteria": [
            {"key": key, "label": label, "description": description}
            for key, (label, description) in zip(
                ("grounded", "relevant", "complete"), REVIEW_CRITERIA[sample.scope], strict=True
            )
        ],
        "captured_at": sample.captured_at.isoformat(),
        "source_document_id": sample.source_document_id,
        "sample_rate_bps": sample.sample_rate_bps,
        "checks_status": sample.checks_status,
        "check_codes": sample.check_codes,
        "review_version": sample.review_version,
        "review": review_data(reviews[0] if reviews else None),
        "regression_candidate_id": str(candidate.pk) if candidate else None,
    }
    if detail:
        value.update(
            material=sample.material,
            material_sha256=sample.material_sha256,
            redacted=sample.redacted,
            trace_id=sample.trace_id,
            trace_url=trace_url(sample),
            release=sample.release,
            scope=sample.scope,
            review_history=[review_data(review) for review in reviews],
        )
    return value


def trace_url(sample):
    base = settings.LANGFUSE_PROJECT_URL
    try:
        parsed = urlsplit(base)
    except ValueError:
        return None
    if not sample.trace_id or parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return None
    return (
        base.rstrip("/")
        + "/traces?"
        + urlencode(
            {
                "filter": f"traceId;string;;equals;{sample.trace_id}",
                "dateRange": f"0-{int(timezone.now().timestamp() * 1000)}",
            }
        )
    )


def sample_dashboard(page, scope="", *, from_time=None, to_time=None):
    integer(page, 1, 1000000)
    if not isinstance(scope, str) or scope not in {"", "all", *SCOPES}:
        raise ProductionQualityError("INVALID_SAMPLE_SCOPE")
    queryset = retained_samples()
    if scope in SCOPES:
        queryset = queryset.filter(scope=scope)
    if from_time is not None and to_time is not None:
        queryset = queryset.filter(received_at__gte=from_time, received_at__lt=to_time)
    # 최신 검토만 집계한다. 검토 이력이 많은 요청에 가중치가 생기지 않도록 한다.
    current = Q(reviews__version=F("review_version"))
    totals = queryset.aggregate(
        stored=Count("id", distinct=True),
        checked=Count("id", filter=Q(checks_status="checked"), distinct=True),
        pending=Count("id", filter=Q(checks_status="pending"), distinct=True),
        reviewed=Count("id", filter=current, distinct=True),
        issues=Count("id", filter=current & Q(reviews__verdict="issue"), distinct=True),
        unassessable=Count(
            "id", filter=current & Q(reviews__verdict="unassessable"), distinct=True
        ),
    )
    days = list(
        queryset.order_by()
        .annotate(date=TruncDate("received_at", tzinfo=UTC if from_time is not None else None))
        .values("date")
        .annotate(
            samples=Count("id", distinct=True),
            reviewed=Count("id", filter=current, distinct=True),
            acceptable=Count(
                "id", filter=current & Q(reviews__verdict="acceptable"), distinct=True
            ),
            issues=Count("id", filter=current & Q(reviews__verdict="issue"), distinct=True),
            unassessable=Count(
                "id", filter=current & Q(reviews__verdict="unassessable"), distinct=True
            ),
        )
        .order_by("date")
    )
    for day in days:
        day["date"] = day["date"].isoformat()
    start = (page - 1) * 20
    return {
        "scope": scope or "all",
        "enabled": settings.LLMOPS_PRODUCTION_SAMPLES_ENABLED,
        "retention_days": settings.LLMOPS_PRODUCTION_SAMPLE_RETENTION_DAYS,
        "daily_limit": settings.LLMOPS_PRODUCTION_SAMPLE_DAILY_LIMIT,
        "summary": totals,
        "days": days,
        "results": [sample_data(sample) for sample in queryset[start : start + 20]],
        "count": totals["stored"],
        "next": start + 20 < totals["stored"],
        "page": page,
    }


def locked_sample(sample_id):
    sample = retained_samples().select_for_update().filter(pk=sample_id).first()
    if sample is None:
        raise ProductionQualityError("PRODUCTION_SAMPLE_NOT_FOUND", 404)
    if digest(sample.material) != sample.material_sha256:
        raise ProductionQualityError("SAMPLE_MATERIAL_CHANGED", 409)
    return sample


def validate_review(payload):
    exact_fields(
        payload,
        {"request_id", "version", "material_sha256", "grounded", "relevant", "complete", "note"},
        {"reference_answer", "expected_status", "expected_citation_ids"},
    )
    request_uuid(payload["request_id"])
    integer(payload["version"], 0, 2147483647)
    if not isinstance(payload["material_sha256"], str) or not HEX64.fullmatch(
        payload["material_sha256"]
    ):
        raise ProductionQualityError("INVALID_MATERIAL_HASH")
    if any(
        not isinstance(payload[key], str) or payload[key] not in DECISIONS
        for key in ("grounded", "relevant", "complete")
    ):
        raise ProductionQualityError("INVALID_REVIEW_DECISION")
    text(
        payload["note"],
        1000,
        blank=all(payload[key] == "yes" for key in ("grounded", "relevant", "complete")),
    )
    text(payload.get("reference_answer", ""), 2000, blank=True)
    if payload.get("expected_status") is not None and (
        not isinstance(payload["expected_status"], str)
        or payload["expected_status"] not in STATUSES
    ):
        raise ProductionQualityError("INVALID_EXPECTED_STATUS")
    citation_ids(payload.get("expected_citation_ids", []))
    return {
        **payload,
        "reference_answer": payload.get("reference_answer", ""),
        "expected_status": payload.get("expected_status"),
        "expected_citation_ids": payload.get("expected_citation_ids", []),
    }


def save_review(sample_id, user, payload):
    values = validate_review(payload)
    stamp = digest({**values, "actor": user.pk, "sample_id": str(sample_id)})
    with transaction.atomic():
        sample = locked_sample(sample_id)
        previous = ProductionSampleReview.objects.filter(request_id=values["request_id"]).first()
        if previous:
            if previous.sample_id != sample.pk or previous.request_sha256 != stamp:
                raise ProductionQualityError("REVIEW_REQUEST_CONFLICT", 409)
            return sample
        if (
            sample.review_version != values["version"]
            or sample.material_sha256 != values["material_sha256"]
        ):
            raise ProductionQualityError("REVIEW_VERSION_CONFLICT", 409)
        if sample.checks_status != "checked":
            raise ProductionQualityError("SAMPLE_CHECKS_REQUIRED", 409)
        decisions = [values[key] for key in ("grounded", "relevant", "complete")]
        verdict = (
            "issue"
            if "no" in decisions
            else ("acceptable" if all(value == "yes" for value in decisions) else "unassessable")
        )
        if verdict == "acceptable" and sample.check_codes:
            raise ProductionQualityError("STRUCTURAL_ISSUES_REQUIRE_REVIEW")
        if sample.scope == SCOPE:
            if not set(values["expected_citation_ids"]) <= {
                chunk["id"] for chunk in sample.material["chunks"]
            }:
                raise ProductionQualityError("EXPECTED_CITATION_NOT_IN_CONTEXT")
        elif (
            values["reference_answer"]
            or values["expected_status"]
            or values["expected_citation_ids"]
        ):
            raise ProductionQualityError("REGRESSION_SCOPE_UNSUPPORTED")
        sample.review_version += 1
        try:
            with transaction.atomic():
                ProductionSampleReview.objects.create(
                    sample=sample,
                    request_id=values["request_id"],
                    request_sha256=stamp,
                    version=sample.review_version,
                    material_sha256=sample.material_sha256,
                    verdict=verdict,
                    grounded=values["grounded"],
                    relevant=values["relevant"],
                    complete=values["complete"],
                    note=redact(values["note"])[:1000],
                    reference_answer=redact(values["reference_answer"])[:2000],
                    expected_status=values["expected_status"],
                    expected_citation_ids=values["expected_citation_ids"],
                    reviewed_by=user,
                )
        except IntegrityError:
            raise ProductionQualityError("REVIEW_REQUEST_CONFLICT", 409) from None
        sample.save(update_fields=["review_version"])
    return sample


def validate_candidate(payload):
    reference_fields = {"reference_answer", "expected_status", "expected_citation_ids"}
    exact_fields(payload, {"request_id", "version", "material_sha256"}, reference_fields)
    request_uuid(payload["request_id"])
    integer(payload["version"], 1, 2147483647)
    if not isinstance(payload["material_sha256"], str) or not HEX64.fullmatch(
        payload["material_sha256"]
    ):
        raise ProductionQualityError("INVALID_MATERIAL_HASH")
    supplied = reference_fields & payload.keys()
    if supplied and supplied != reference_fields:
        raise ProductionQualityError("INVALID_CANDIDATE_REFERENCE")
    if supplied:
        text(payload["reference_answer"], 2000)
        if (
            not isinstance(payload["expected_status"], str)
            or payload["expected_status"] not in STATUSES
        ):
            raise ProductionQualityError("INVALID_EXPECTED_STATUS")
        citation_ids(payload["expected_citation_ids"])
    return bool(supplied)


def save_regression_candidate(sample_id, user, payload):
    explicit_reference = validate_candidate(payload)
    stamp = digest({**payload, "actor": user.pk, "sample_id": str(sample_id)})
    with transaction.atomic():
        sample = locked_sample(sample_id)
        if sample.scope != SCOPE:
            raise ProductionQualityError("REGRESSION_SCOPE_UNSUPPORTED")
        previous = ProductionRegressionCandidate.objects.filter(
            request_id=payload["request_id"]
        ).first()
        if previous:
            if previous.sample_id != sample.pk or previous.request_sha256 != stamp:
                raise ProductionQualityError("CANDIDATE_REQUEST_CONFLICT", 409)
            return sample
        if (
            sample.review_version != payload["version"]
            or sample.material_sha256 != payload["material_sha256"]
        ):
            raise ProductionQualityError("REVIEW_VERSION_CONFLICT", 409)
        review = sample.reviews.filter(version=sample.review_version).first()
        if review is None or review.verdict == "unassessable":
            raise ProductionQualityError("REGRESSION_REFERENCE_REQUIRED")
        if explicit_reference and review.verdict != "acceptable":
            raise ProductionQualityError("REGRESSION_REFERENCE_REQUIRED")
        if explicit_reference and (sample.checks_status != "checked" or sample.check_codes):
            raise ProductionQualityError("STRUCTURAL_ISSUES_REQUIRE_REVIEW")
        reference_answer = (
            payload["reference_answer"] if explicit_reference else review.reference_answer
        )
        expected_status = (
            payload["expected_status"] if explicit_reference else review.expected_status
        )
        expected_citation_ids = (
            payload["expected_citation_ids"] if explicit_reference else review.expected_citation_ids
        )
        if not reference_answer.strip() or expected_status not in STATUSES:
            raise ProductionQualityError("REGRESSION_REFERENCE_REQUIRED")
        if (expected_status == "ANSWERED" and not expected_citation_ids) or (
            expected_status == "INSUFFICIENT_EVIDENCE" and expected_citation_ids
        ):
            raise ProductionQualityError("REGRESSION_CITATIONS_REQUIRED")
        if explicit_reference and not set(expected_citation_ids) <= {
            chunk["id"] for chunk in sample.material["chunks"]
        }:
            raise ProductionQualityError("EXPECTED_CITATION_NOT_IN_CONTEXT")
        if ProductionRegressionCandidate.objects.filter(sample=sample).exists():
            raise ProductionQualityError("REGRESSION_CANDIDATE_EXISTS", 409)
        try:
            with transaction.atomic():
                ProductionRegressionCandidate.objects.create(
                    sample=sample,
                    review=review,
                    request_id=payload["request_id"],
                    request_sha256=stamp,
                    created_by=user,
                    snapshot={
                        "schemaVersion": "production-regression-candidate-v1",
                        "scope": SCOPE,
                        "sample_id": str(sample.pk),
                        "review_id": str(review.pk),
                        "review_version": review.version,
                        "material_sha256": sample.material_sha256,
                        "source_document_id": sample.source_document_id,
                        "captured_at": sample.captured_at.isoformat(),
                        "release": sample.release,
                        "material": sample.material,
                        "redacted": sample.redacted,
                        "reference_answer": redact(reference_answer)[:2000],
                        "expected_status": expected_status,
                        "expected_citation_ids": expected_citation_ids,
                        **({"reference_origin": "candidate_input"} if explicit_reference else {}),
                        "review": review_data(review),
                        "fixture_registered": False,
                        "baseline_eligible": False,
                    },
                )
        except IntegrityError:
            raise ProductionQualityError("CANDIDATE_REQUEST_CONFLICT", 409) from None
    return sample
