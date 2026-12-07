"""Core 검색·답변 기록의 RAG 변환을 외부 모델 호출 없이 검증한다."""

import json
from pathlib import Path

from support_program_evidence.preparation import core_flow_rag as importer
import pytest

SOURCE_ROOT = Path(__file__).resolve().parents[4]
CORE_FIXTURE = SOURCE_ROOT / "backend/core-service/src/test/resources/support-program-evidence/official-sources.json"
RUN = SOURCE_ROOT / "pipelines/evals/support_program_evidence/datasets/runs/official-flow-20260907-v2"


@pytest.fixture
def records():
    return (
        (RUN / "core/capture.json").read_bytes(),
        (RUN / "api/api-capture.json").read_bytes(),
    )



def test_preserves_actual_core_search_answers_and_historical_usage(records):
    fixture, capture, provenance = importer.convert(*records, fixture_path=CORE_FIXTURE)
    original = json.loads(records[0])
    assert len(fixture["documents"]) == 2
    assert all(len(doc["chunks"]) == 1 for doc in fixture["documents"])
    for current, saved in zip(capture["cases"], original["cases"], strict=True):
        assert current["search"] == {
            key: saved["aiCalls"][1][key] for key in ("request", "response")
        }
        assert current["answer"] == {
            key: saved["aiCalls"][2][key] for key in ("request", "response")
        }
        assert current["traceId"] is None
    assert provenance["coreHttpExecuted"] and provenance["importModelApiCalls"] == 0
    assert provenance["recordedApiCalls"] == 14
    assert provenance["recordedTokens"]["answers"]["input_tokens"] == 7446
    assert provenance["recordedStartedAt"] == original["startedAt"]
    assert provenance["rankingSelectionCaseCount"] == 0
    assert not provenance["humanReviewInherited"]
    assert capture["execution"]["model"] == "gpt-5.6-luna"


def test_http_fixture_cannot_claim_a_model_or_usage(records):
    core = json.loads(records[0])
    core["aiTransport"] = "http-fixture"
    references = [
        case for document in core["fixture"]["documents"] for case in document["cases"]
    ]
    for observed, case in zip(core["cases"], references, strict=True):
        observed["publicResponse"]["answer"] = case["stubAnswer"]
        observed["aiCalls"][2]["response"]["answer"] = case["stubAnswer"]
    raw = importer.encode(core)
    _, capture, provenance = importer.convert(raw, fixture_path=CORE_FIXTURE)
    assert capture["execution"] == {
        "kind": "synthetic",
        "model": None,
        "embeddingModel": None,
        "promptSha256": None,
        "recorderSha256": None,
    }
    assert provenance["recordedApiCalls"] == 0 and provenance["recordedTokens"] is None
    with pytest.raises(ValueError, match="transport"):
        importer.convert(raw, records[1], fixture_path=CORE_FIXTURE)
    with pytest.raises(ValueError, match="transport"):
        importer.convert(records[0], fixture_path=CORE_FIXTURE)


def _http_fixture_core(records, source_label):
    core = json.loads(records[0])
    core["aiTransport"] = "http-fixture"
    references = [
        case for document in core["fixture"]["documents"] for case in document["cases"]
    ]
    for observed, case in zip(core["cases"], references, strict=True):
        observed["publicResponse"]["answer"] = case["stubAnswer"]
        observed["aiCalls"][2]["response"]["answer"] = case["stubAnswer"]
        for citation in observed["publicResponse"]["citations"]:
            citation["sourceLabel"] = source_label
    return core


def test_http_fixture_accepts_core_citations_with_the_bizinfo_source_label(records):
    _, capture, _ = importer.convert(importer.encode(_http_fixture_core(records, "기업마당 상세 본문")), fixture_path=CORE_FIXTURE)
    assert capture["execution"]["kind"] == "synthetic"


def test_http_fixture_rejects_core_citations_with_another_source_label(records):
    with pytest.raises(ValueError):
        importer.convert(importer.encode(_http_fixture_core(records, "K-Startup 상세 본문")), fixture_path=CORE_FIXTURE)


@pytest.mark.parametrize(
    "change",
    [
        lambda c: c.update(completed=False),
        lambda c: c["cases"].pop(),
        lambda c: c["cases"][0].update(publicStatus=503),
        lambda c: c["cases"][0]["publicRequest"].update(question="다른 질문"),
        lambda c: c["cases"][0]["publicResponse"]["citations"][0].update(
            excerpt="다른 근거"
        ),
        lambda c: c["cases"][0]["aiCalls"][1]["response"]["matches"][0].update(
            documentId="OTHER:X"
        ),
        lambda c: c["cases"][0]["aiCalls"][2]["request"]["chunks"][0].update(
            text="검색하지 않은 근거"
        ),
        lambda c: c["cases"][0]["sourceDocument"].update(contentHash="0" * 64),
    ],
)
def test_partial_or_tampered_capture_is_rejected_without_output(records, change):
    core = json.loads(records[0])
    change(core)
    with pytest.raises(ValueError):
        importer.convert(importer.encode(core), records[1], fixture_path=CORE_FIXTURE)


def test_unknown_usage_stays_unknown(records):
    api = json.loads(records[1])
    api["calls"][2]["response"]["usage"] = None
    _, _, provenance = importer.convert(records[0], importer.encode(api), fixture_path=CORE_FIXTURE)
    assert provenance["recordedTokens"]["combinedTotal"] is None
