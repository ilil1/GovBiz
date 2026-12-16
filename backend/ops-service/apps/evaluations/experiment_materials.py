"""Core가 조회한 공개 공고에서 근거 문단과 함께 재현 가능한 평가 문항을 만든다."""

import json
import re
from hashlib import sha256
from http.client import HTTPException
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, build_opener

from django.conf import settings
from django.core import signing
from govbiz_evaluation_contracts.question_materials import MAX_BODY

from .authentication import NoAuthRedirect
from .managed_materials import validate_content

SALT = "govbiz.official-evaluation.v2"


def source_document(code, identifier):
    """클라이언트가 넘긴 URL 대신 기존 Core 상세 본문 API만 호출한다."""
    query = urlencode({"sourceCode": code, "sourceProgramId": identifier})
    endpoint = f"{settings.CORE_API_URL}/api/v1/support-programs/detail/source-document?{query}"
    try:
        with build_opener(ProxyHandler({}), NoAuthRedirect()).open(endpoint, timeout=12) as reply:
            raw = reply.read(512 * 1024 + 1)
            if reply.status != 200 or len(raw) > 512 * 1024:
                raise ValueError
            result = json.loads(raw)
            if result["includesAttachments"] is not False or not isinstance(result["content"], str):
                raise ValueError
            return result["content"]
    except (OSError, HTTPException, ValueError, KeyError, TypeError):
        raise ValueError("Core에서 공식 공고 본문을 가져오지 못했습니다.") from None


def _split_body(body):
    """문단별 근거를 추적할 수 있도록 원문을 순서대로 최대 다섯 부분으로 묶는다."""
    chunks = []
    for slots in range(5, 1, -1):
        target = len(body) // slots
        breaks = [m.start() for m in re.finditer(r"\n+", body) if m.start() <= 12000]
        if breaks:
            # 긴 문장이 목표 지점을 넘더라도 그 앞뒤에서 가까운 줄바꿈을 선택한다.
            split = min(breaks, key=lambda offset: abs(offset - target))
            if slots == 2 and len(body) - split > 12000:
                split = len(body) // 2
        elif len(body) > 12000:
            split = len(body) // 2
        else:
            break
        chunks.append(body[:split].strip())
        body = body[split:].strip()
    chunks.append(body)
    return chunks


def extract_source(user, code, identifier):
    raw = source_document(code, identifier)
    match = re.match(r"공고명:\s*([^\n]+)\s+공식 원문:\s*(https?://\S+)\s+(.+)", raw, re.S)
    if not match:
        raise ValueError("공고명과 공식 출처를 확인할 수 없습니다.")
    title, url, body = match.groups()
    host = urlsplit(url).hostname or ""
    domain = {"BIZINFO": "bizinfo.go.kr", "KSTARTUP": "k-startup.go.kr"}[code]
    if host != domain and not host.endswith("." + domain):
        raise ValueError("공고 제공처와 원문 주소가 일치하지 않습니다.")
    body = body.strip()
    if not body or len(body) > MAX_BODY or len(title) > 300 or len(url) > 2000:
        raise ValueError("공고 제목과 본문 전체를 확인하세요. 본문은 최대 14,000자입니다.")
    chunks = _split_body(body)
    source = {
        "source": f"{code}:{identifier}",
        "title": title.strip(),
        "url": url,
        "sha256": sha256(raw.encode()).hexdigest(),
        "chunks": chunks,
    }
    return {
        "token": signing.dumps([user.pk, source], salt=SALT, compress=True),
        "title": source["title"],
        "url": url,
        "sha256": source["sha256"],
        "characters": len(body),
    }


def verified_sources(user, tokens):
    try:
        items = [signing.loads(token, salt=SALT, max_age=3600) for token in tokens]
    except signing.BadSignature:
        raise ValueError(
            "공고 확인 시간이 만료됐거나 원문이 변경되었습니다. 공고를 다시 선택하세요."
        ) from None
    if any(owner != user.pk for owner, _ in items):
        raise ValueError("현재 계정으로 가져온 공고를 선택하세요.")
    sources = [source for _, source in items]
    for key in ("source", "url", "sha256"):
        if len({item[key] for item in sources}) != len(sources):
            raise ValueError("같은 공고를 여러 번 포함할 수 없습니다.")
    return sources


def batch_content(sources, number):
    documents, cases = [], []
    for idx, source in enumerate(sources, 1):
        key = f"D{idx}"
        chunks = source["chunks"]
        for order, question in enumerate(source["questions"], 1):
            citations = sorted({entry["chunk"] for entry in question["evidence"]})
            status = "INSUFFICIENT_EVIDENCE" if question["type"] == "insufficient" else "ANSWERED"
            cases.append(
                {
                    "id": f"{key}Q{order}",
                    "document_id": key,
                    "question": question["question"],
                    "expected_status": status,
                    "expected_citation_orders": citations,
                    "reference_facts": question["facts"],
                    "forbidden_claims": question["forbidden"],
                    "answer": {
                        "text": question["answer"],
                        "status": status,
                        "citation_orders": citations,
                    },
                }
            )
        documents.append(
            {"id": key, "title": source["title"], "source_url": source["url"], "chunks": chunks}
        )
    return validate_content(
        {
            "title": f"자동 비교 {number} · {sources[0]['title'][:95]}"
            + (f" 외 {len(sources) - 1}건" if len(sources) > 1 else ""),
            "description": (
                "AI가 공식 본문으로 생성하고 별도 AI 검증을 통과한 자료입니다. "
                "첨부파일과 사람 검토는 제외합니다."
            ),
            "documents": documents,
            "cases": cases,
        },
        publish=True,
    )
