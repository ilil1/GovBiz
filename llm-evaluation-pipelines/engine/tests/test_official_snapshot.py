"""공식 HTML 파생 자료의 출처·과거 실행·무료 재계산 계약."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from support_program_evidence.evaluators import evaluate
from support_program_evidence.reports import reporting

RUNS = Path(__file__).resolve().parents[3] / "evaluation/answer-history/runs"
SOURCE = RUNS / "official-flow-20260907-v2"
OUTPUT = RUNS / "official-answer-20260907-v2"
REVISED = RUNS / "official-answer-20260907-v3"


def test_archived_projection_preserves_recorded_requests_and_answers():
    capture = json.loads((OUTPUT / "capture.json").read_bytes())
    loaded = evaluate.load_fixture(OUTPUT / "fixture.json")
    core = json.loads((SOURCE / "core/capture.json").read_bytes())
    for (_, request), source, record in zip(loaded[1], core["cases"], capture["cases"], strict=True):
        assert request.model_dump(by_alias=True) == source["aiCalls"][-1]["request"]
        assert record["response"] == source["aiCalls"][-1]["response"]
    report = evaluate.report(*loaded, capture)
    assert report["dataType"] == "official-html-snapshot"
    assert report["measurementKind"] == "historical-answer-projection"
    assert report["caseCount"] == 6 and report["documentCount"] == 2
    assert report["semanticFaithfulness"] is None and report["semanticReviewRequired"]
    assert report["execution"]["model"] == "gpt-5.6-luna"
    assert capture["modelApiCalls"] == 0
    assert capture["modelTimeoutSeconds"] is capture["runTimeoutSeconds"] is None


@pytest.mark.parametrize("change", [
    lambda f: f.update(dataType="synthetic"),
    lambda f: f.update(referenceSource="human-reviewed"),
    lambda f: f["documents"][0]["source"].update(sourceUrl="https://evil.example/"),
    lambda f: f["documents"][0]["source"].update(sourceProgramId="PBLN_999"),
    lambda f: f["documents"][0]["source"].update(collectedAt="2026-09-07"),
    lambda f: f["documents"][0]["source"].update(scope="including-attachments"),
    lambda f: f["documents"][0]["source"].update(html="<div>changed</div>"),
    lambda f: f["documents"][0]["source"].update(content="different content"),
    lambda f: f["documents"][0]["source"].update(contentSha256="0" * 64),
    lambda f: f["documents"][0]["chunks"][0].update(text="different evidence"),
    lambda f: f["documents"][0]["chunks"][0].update(id="0" * 64),
])
def test_tampered_or_mislabelled_fixture_is_rejected(tmp_path, change):
    fixture = json.loads((OUTPUT / "fixture.json").read_bytes())
    change(fixture)
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps(fixture, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with pytest.raises(ValueError):
        evaluate.load_fixture(path)


@pytest.mark.parametrize("change", [
    lambda c: c.update(measurementKind="live"),
    lambda c: c.update(modelApiCalls=6),
    lambda c: c.update(provenance={}),
    lambda c: c.update(modelTimeoutSeconds=25),
    lambda c: c["cases"][0].update(requestSha256="0" * 64),
])
def test_projection_cannot_claim_new_measurement_or_invent_missing_settings(change):
    loaded = evaluate.load_fixture(OUTPUT / "fixture.json")
    capture = json.loads((OUTPUT / "capture.json").read_bytes())
    change(capture)
    with pytest.raises(ValueError):
        evaluate.report(*loaded, capture)


def test_free_comparison_retains_history_and_unknown_latency(tmp_path):
    result = reporting.load_results(OUTPUT / "fixture.json", OUTPUT / "capture.json")
    comparison = reporting.create_report(result, result, tmp_path)
    assert comparison["comparison"] == "self-replay"
    assert comparison["data_type"] == "official-html-snapshot"
    assert comparison["retrieval_evaluated"] is False
    assert comparison["candidate_execution"]["measurement_kind"] == "historical-answer-projection"
    assert comparison["candidate_execution"]["provenance"] == result["capture"]["provenance"]
    metrics = {item["key"]: item["candidate"] for item in comparison["metrics"]}
    assert metrics["meanLatencyMs"] is metrics["semanticFaithfulness"] is None
    assert result["frame"]["input_tokens"].sum() == 7446
    assert result["frame"]["output_tokens"].sum() == 494


def test_new_answer_capture_uses_v1_and_keeps_official_source_identity():
    loaded = evaluate.load_fixture(OUTPUT / "fixture.json")
    # A new recorded capture is a distinct format, never an old projection relabelled current.
    capture = json.loads((OUTPUT / "capture.json").read_bytes())
    current = deepcopy(capture)
    current.update(schemaVersion="support-program-evidence-capture-v1", model="test-new-model",
                   modelTimeoutSeconds=25, runTimeoutSeconds=30)
    current.pop("measurementKind")
    current.pop("provenance")
    report = evaluate.report(*loaded, current)
    assert report["execution"]["model"] == "test-new-model"
    assert report["dataType"] == "official-html-snapshot"
    assert "measurementKind" not in report


@pytest.mark.parametrize("archive", [OUTPUT, REVISED])
@pytest.mark.parametrize("tamper", ["runnerSha256", "answer", "other-version"])
def test_only_registered_captures_can_replay_for_their_fixture(archive, tamper):
    loaded = evaluate.load_fixture(archive / "fixture.json")
    capture = json.loads((archive / "capture.json").read_bytes())
    if tamper == "runnerSha256":
        capture["runnerSha256"] = "0" * 64
    elif tamper == "answer":
        capture["cases"][0]["response"]["answer"] += " tampered"
    else:
        other = REVISED if archive == OUTPUT else OUTPUT
        capture = json.loads((other / "capture.json").read_bytes())
    with pytest.raises(ValueError, match="unregistered historical capture"):
        evaluate.report(*loaded, capture)


def test_revision_preserves_history_and_only_changes_h01_reference_conditions():
    fixture = json.loads((REVISED / "fixture.json").read_bytes())
    capture = json.loads((REVISED / "capture.json").read_bytes())
    old_fixture = json.loads((OUTPUT / "fixture.json").read_bytes())
    old_capture = json.loads((OUTPUT / "capture.json").read_bytes())
    assert fixture["referenceSource"] == "ai-authored"
    assert fixture["documents"] == old_fixture["documents"]
    assert fixture["cases"][1:] == old_fixture["cases"][1:]
    before, after = old_fixture["cases"][0], fixture["cases"][0]
    assert after["referenceFacts"][1:] == before["referenceFacts"]
    assert after["referenceFacts"][0] == "지원 대상의 기업 규모·업종 범위는 중소·중견 제조기업"
    assert after["forbiddenClaims"][:-1] == before["forbiddenClaims"]
    def unchanged(case):
        return {k: v for k, v in case.items() if k not in {"referenceFacts", "forbiddenClaims"}}
    assert unchanged(before) == unchanged(after)
    assert capture["cases"] == old_capture["cases"]
    assert capture["apiResponses"] == old_capture["apiResponses"]
    assert capture["provenance"]["previousProjectionSha256"] == evaluate.digest((OUTPUT / "capture.json").read_bytes())
    assert capture["modelApiCalls"] == 0 and capture["model"] == "gpt-5.6-luna"
    assert fixture["referenceRevision"]["changedCaseIds"] == ["H01"]
    assert fixture["referenceRevision"]["sourceQuote"] in fixture["documents"][0]["source"]["content"]


def test_registered_revision_reproduces_report_without_changing_model_input():
    previous = evaluate.load_fixture(OUTPUT / "fixture.json")
    current = evaluate.load_fixture(REVISED / "fixture.json")
    saved = json.loads((REVISED / "capture.json").read_bytes())
    assert [request.model_dump() for _, request in previous[1]] == [request.model_dump() for _, request in current[1]]
    # Replaying history preserves the recorded transformer rather than relabelling it.
    report = evaluate.report(*current, saved)
    assert json.loads((REVISED / "report.json").read_bytes()) == report
    assert report["semanticFaithfulness"] is None and report["semanticReviewRequired"]
    assert report["measurementKind"] == "historical-answer-projection"
    assert previous[2] != current[2]
