"""모델·외부 서버 없이 저장 캡처의 데이터 계약과 보고서를 검증한다."""

from copy import deepcopy
import json
from pathlib import Path
import sys

import pandas as pd
import pandera.pandas as pa
import pytest

HERE = Path(__file__).resolve().parents[4] / "pipelines/evals/support_program_evidence/datasets"
from support_program_evidence.reports import reporting
from govbiz_ai_runtime.config import LangfuseSettings

FIXTURE = HERE / "target-coverage-fixture.json"
CAPTURE = HERE / "runs/target-coverage-20260907-v1/capture.json"


def test_replay_preserves_existing_metrics_and_unknown_usage():
    result = reporting.load_results(FIXTURE, CAPTURE)
    original = json.loads(CAPTURE.with_name("report.json").read_text())
    assert result["summary"] == original
    assert result["frame"].shape == (6, 11)
    assert result["frame"].input_tokens.isna().all()
    assert result["summary"]["semanticFaithfulness"] is None
    assert result["frame"].semantic_answer_relevancy.isna().all()
    assert result["run_id"] == reporting.load_results(FIXTURE, CAPTURE)["run_id"]


@pytest.mark.parametrize("mutation", ["duplicate", "out-of-range", "missing-status", "wrong-failure"])
def test_result_schema_rejects_invalid_rows(mutation):
    frame = reporting.load_results(FIXTURE, CAPTURE)["frame"].copy()
    if mutation == "duplicate":
        frame = pd.concat([frame, frame.iloc[:1]])
    elif mutation == "out-of-range":
        frame.loc[0, "citation_recall"] = 1.1
    elif mutation == "missing-status":
        frame.loc[0, "status_match"] = float("nan")
    else:
        frame.loc[0, "failed"] = 1.0
    with pytest.raises(pa.errors.SchemaErrors):
        reporting.RESULT_SCHEMA.validate(frame, lazy=True)


def partial_capture(tmp_path):
    capture = json.loads(CAPTURE.read_text())
    capture["completed"] = False
    capture["cases"] = [capture["cases"][0], {
        "caseId": capture["cases"][1]["caseId"], "requestSha256": capture["cases"][1]["requestSha256"],
        "outcome": "error", "errorType": "SupportProgramEvidenceError",
    }]
    target = tmp_path / "partial.json"
    target.write_text(json.dumps(capture))
    return target


def test_partial_capture_preserves_missing_rows_and_no_overall_quality(tmp_path):
    current = reporting.load_results(FIXTURE, partial_capture(tmp_path))
    assert current["frame"].outcome.tolist() == ["success", "error", "missing", "missing", "missing", "missing"]
    assert current["summary"]["statusAccuracy"] is None
    assert current["frame"].status_match.notna().sum() == 1
    report = reporting.create_report(current, reporting.load_results(FIXTURE, CAPTURE), tmp_path)
    assert "status_match" not in report["reported_columns"]
    assert "citation_recall" not in report["reported_columns"]
    assert report["current"]["completed"] is False


def test_report_detects_known_change_and_preserves_run_ids(tmp_path):
    baseline = reporting.load_results(FIXTURE, CAPTURE)
    capture = json.loads(CAPTURE.read_text())
    capture["cases"][0]["response"].update(answerStatus="INSUFFICIENT_EVIDENCE", citationChunkIds=[])
    candidate = tmp_path / "candidate.json"
    candidate.write_text(json.dumps(capture))
    current = reporting.load_results(FIXTURE, candidate)
    report = reporting.create_report(current, baseline, tmp_path)
    assert report["scope"] == "fixed-answer-context-only"
    assert report["retrieval_evaluated"] is False
    assert report["current"]["statusAccuracy"] == pytest.approx(5 / 6)
    assert report["reference"]["statusAccuracy"] == 1
    assert report["evaluation_run_id"] != report["reference_run_id"]
    metric = next(item for item in report["metrics"] if item["key"] == "statusAccuracy")
    assert metric["delta"] == pytest.approx(-1 / 6)
    assert report["cases"][0]["candidate"]["status_match"] == 0
    assert report["cases"][0]["reference"]["status_match"] == 1
    unmeasured = next(item for item in report["metrics"] if item["key"] == "semanticFaithfulness")
    assert unmeasured["delta"] is unmeasured["candidate"] is unmeasured["reference"] is None
    relevancy = next(item for item in report["metrics"] if item["key"] == "semanticAnswerRelevancy")
    assert relevancy["delta"] is relevancy["candidate"] is relevancy["reference"] is None
    assert report["artifact_sha256"] == {}
    assert not (tmp_path / "report.html").exists()
    assert not (tmp_path / "evidently.json").exists()


def test_faithfulness_records_coverage_and_never_compares_different_cases(tmp_path):
    from support_program_evidence.integrations.faithfulness import judge_fingerprint, judge_settings
    base = json.loads(CAPTURE.read_text(encoding="utf-8"))
    settings = judge_settings(base["model"])
    base.update(faithfulnessJudge=settings, faithfulnessJudgeSha256=judge_fingerprint(settings), faithfulnessCompleted=True)
    for index, record in enumerate(base["cases"]):
        record["semanticFaithfulness"] = 0.5 if index == 0 else None
        record["semanticFaithfulnessReasons"] = ["근거 확인"] if index == 0 else []
    before_file = tmp_path / "before.json"
    before_file.write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
    before = reporting.load_results(FIXTURE, before_file)
    assert before["summary"]["semanticFaithfulness"] == 0.5
    assert before["summary"]["faithfulnessMeasuredCount"] == 1
    base["cases"][0]["semanticFaithfulness"] = None
    base["cases"][1]["semanticFaithfulness"] = 1.0
    after_file = tmp_path / "after.json"
    after_file.write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
    after = reporting.load_results(FIXTURE, after_file)
    report = reporting.create_report(after, before, tmp_path)
    metric = next(item for item in report["metrics"] if item["key"] == "semanticFaithfulness")
    assert metric["candidate"] == 1.0 and metric["reference"] == 0.5
    assert metric["delta"] is None
    assert report["candidate_execution"]["faithfulness_judge_sha256"] == judge_fingerprint(settings)
    assert report["cases"][1]["candidate"]["semantic_faithfulness"] == 1.0


def test_relevancy_preserves_case_coverage_and_judge_identity(tmp_path):
    from support_program_evidence.integrations.answer_relevancy import judge_fingerprint, judge_settings

    capture = json.loads(CAPTURE.read_text(encoding="utf-8"))
    settings = judge_settings(capture["model"])
    capture.update(answerRelevancyJudge=settings, answerRelevancyJudgeSha256=judge_fingerprint(settings),
                   answerRelevancyCompleted=True)
    for index, record in enumerate(capture["cases"]):
        record["semanticAnswerRelevancy"] = 0.5 if index == 0 else None
        record["semanticAnswerRelevancyReasons"] = ["질문과 관련됨"] if index == 0 else []
    before_file = tmp_path / "before-relevancy.json"
    before_file.write_text(json.dumps(capture, ensure_ascii=False), encoding="utf-8")
    before = reporting.load_results(FIXTURE, before_file)
    assert before["summary"]["semanticAnswerRelevancy"] == 0.5
    same = reporting.create_report(before, before, tmp_path)
    same_metric = next(item for item in same["metrics"] if item["key"] == "semanticAnswerRelevancy")
    assert same_metric["delta"] == 0
    capture["cases"][0]["semanticAnswerRelevancy"] = None
    capture["cases"][0]["semanticAnswerRelevancyReasons"] = []
    capture["cases"][1]["semanticAnswerRelevancy"] = 1.0
    after_file = tmp_path / "after-relevancy.json"
    after_file.write_text(json.dumps(capture, ensure_ascii=False), encoding="utf-8")
    after = reporting.load_results(FIXTURE, after_file)
    report = reporting.create_report(after, before, tmp_path)
    metric = next(item for item in report["metrics"] if item["key"] == "semanticAnswerRelevancy")
    assert metric["candidate"] == 1.0 and metric["reference"] == 0.5
    assert metric["delta"] is None  # Different measured cases are not comparable.
    assert report["candidate_execution"]["answer_relevancy_judge_sha256"] == judge_fingerprint(settings)
    assert report["cases"][1]["candidate"]["semantic_answer_relevancy"] == 1.0


def test_recovery_ignores_incomplete_faithfulness_without_changing_capture(tmp_path):
    from hashlib import sha256
    from support_program_evidence.integrations.faithfulness import judge_fingerprint, judge_settings

    capture = json.loads(CAPTURE.read_text(encoding="utf-8"))
    settings = judge_settings(capture["model"])
    capture.update(faithfulnessJudge=settings, faithfulnessJudgeSha256=judge_fingerprint(settings),
                   faithfulnessCompleted=False)
    capture["cases"][0].update(semanticFaithfulness=0.0, semanticFaithfulnessReasons=["부분 판정"])
    path = tmp_path / "partial-judge.json"
    path.write_text(json.dumps(capture, ensure_ascii=False), encoding="utf-8")
    original = path.read_bytes()

    current = reporting.load_results(FIXTURE, path)
    report = reporting.create_report(current, reporting.load_results(FIXTURE, CAPTURE), tmp_path)
    metric = next(item for item in report["metrics"] if item["key"] == "semanticFaithfulness")
    assert metric["candidate"] is None and metric["delta"] is None
    assert report["candidate_execution"]["faithfulness_judge_sha256"] is None
    assert report["cases"][0]["candidate"]["semantic_faithfulness"] is None
    assert report["cases"][0]["candidate"]["semantic_faithfulness_reasons"] == []
    assert current["capture_sha256"] == sha256(original).hexdigest()
    assert path.read_bytes() == original


def test_comparison_rejects_different_cases_before_writing(tmp_path):
    current = reporting.load_results(FIXTURE, CAPTURE)
    other = deepcopy(current)
    other["frame"] = other["frame"].iloc[:1]
    with pytest.raises(ValueError, match="cases differ"):
        reporting.create_report(current, other, tmp_path)
    assert not (tmp_path / "report.html").exists()


@pytest.mark.parametrize("scope", [None, "full-rag", "core-http-mysql-frozen-html-ai-evidence-flow"])
def test_other_capture_scopes_are_not_relabeled_as_fixed_context(tmp_path, scope):
    capture = json.loads(CAPTURE.read_text())
    capture["scope"] = scope
    target = tmp_path / "capture.json"
    target.write_text(json.dumps(capture))
    with pytest.raises(ValueError, match="capture scope"):
        reporting.load_results(FIXTURE, target)


def test_mixed_scopes_never_produce_reports_or_scores(tmp_path):
    fixed = reporting.load_results(FIXTURE, CAPTURE)
    other = deepcopy(fixed)
    other["summary"]["scope"] = "full-rag"
    with pytest.raises(ValueError, match="scopes"):
        reporting.create_report(fixed, other, tmp_path)
    with pytest.raises(ValueError, match="score scope"):
        reporting.score_payloads(other, LangfuseSettings())
    assert not (tmp_path / "report.html").exists()


def test_other_fixture_scope_is_rejected_before_loading_capture(tmp_path):
    fixture = json.loads(FIXTURE.read_text())
    fixture["scope"] = "full-rag"
    target = tmp_path / "fixture.json"
    target.write_text(json.dumps(fixture))
    with pytest.raises(ValueError, match="fixture scope"):
        reporting.load_results(target, tmp_path / "absent-capture.json")


@pytest.mark.parametrize("value", [-1, float("inf"), True, "100"])
def test_invalid_recorded_duration_is_rejected(tmp_path, value):
    data = json.loads(CAPTURE.read_text())
    data["cases"][0]["elapsedMs"] = value
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="duration"):
        reporting.load_results(FIXTURE, path)


def test_existing_prompt_versions_compare_same_case_without_editing_source(tmp_path):
    from hashlib import sha256
    fixture = HERE / "fixture.json"
    old_path = HERE / "runs/fixed-context-20260906-diagnostic-v1/capture.json"
    new_path = HERE / "runs/fixed-context-20260907-index-v1/capture.json"
    before = new_path.read_bytes()
    old = reporting.load_results(fixture, old_path, ["E01"])
    new = reporting.load_results(fixture, new_path, ["E01"])
    report = reporting.create_report(new, old, tmp_path)
    assert report["comparison"] == "candidate-reference"
    assert report["case_ids"] == ["E01"]
    assert report["current"]["caseCount"] == report["reference"]["caseCount"] == 1
    assert report["candidate_execution"]["source_case_ids"] == ["E01", "E07", "E10", "E12"]
    assert report["candidate_execution"]["prompt_sha256"] != report["reference_execution"]["prompt_sha256"]
    tokens = next(item for item in report["metrics"] if item["key"] == "meanOutputTokens")
    # 과거 캡처에는 사례→API 응답 연결이 없어 토큰을 순서로 추정하지 않는다.
    assert tokens == {"key": "meanOutputTokens", "reference": None, "candidate": None, "delta": None}
    latency = next(item for item in report["metrics"] if item["key"] == "meanLatencyMs")
    assert latency["reference"] == 4007.205 and latency["candidate"] == 4124.682
    assert latency["delta"] == pytest.approx(117.477)
    assert new["capture_sha256"] == sha256(before).hexdigest()
    assert new_path.read_bytes() == before
    full = reporting.load_results(fixture, new_path)
    assert full["run_id"] != new["run_id"]
    with pytest.raises(ValueError, match="cases differ"):
        reporting.create_report(full, old, tmp_path)
    with pytest.raises(ValueError, match="absent"):
        reporting.load_results(fixture, old_path, ["E02"])


def test_projection_cannot_hide_failed_or_tampered_source(tmp_path):
    with pytest.raises(ValueError, match="incomplete"):
        reporting.load_results(FIXTURE, partial_capture(tmp_path), ["TC01"])
    capture = json.loads(CAPTURE.read_text())
    capture["cases"][-1]["requestSha256"] = "0" * 64
    path = tmp_path / "tampered.json"
    path.write_text(json.dumps(capture))
    with pytest.raises(ValueError, match="hash"):
        reporting.load_results(FIXTURE, path, ["TC01"])


def test_unknown_usage_is_not_zero_or_a_partial_average(tmp_path):
    data = json.loads(CAPTURE.read_text())
    for index, record in enumerate(data["cases"]):
        record["apiResponseIndexes"] = [index]
    baseline = tmp_path / "mapped-usage.json"
    baseline.write_text(json.dumps(data))
    data["apiResponses"][0]["usage"] = None
    path = tmp_path / "missing-usage.json"
    path.write_text(json.dumps(data))
    result = reporting.load_results(FIXTURE, path)
    report = reporting.create_report(result, reporting.load_results(FIXTURE, baseline), tmp_path)
    metric = next(item for item in report["metrics"] if item["key"] == "meanInputTokens")
    assert metric["reference"] > 0 and metric["candidate"] is None and metric["delta"] is None
    assert "input_tokens" not in report["reported_columns"]


def test_comparison_keeps_unmeasured_cases_and_rejects_misaligned_ids(tmp_path):
    current = reporting.load_results(FIXTURE, CAPTURE)
    reference = deepcopy(current)
    current["frame"]["semantic_answer_relevancy"] = [0.8, None, 0.2, None, None, None]
    reference["frame"]["semantic_answer_relevancy"] = [0.5, 0.4, None, None, None, None]
    for result in (current, reference):
        result["summary"]["answerRelevancyJudgeSha256"] = "a" * 64
    current["summary"]["semanticAnswerRelevancy"] = 0.5
    reference["summary"]["semanticAnswerRelevancy"] = 0.45
    report = reporting.create_report(current, reference, tmp_path)
    metric = next(item for item in report["metrics"] if item["key"] == "semanticAnswerRelevancy")
    assert metric["candidate"] == 0.5 and metric["reference"] == 0.45
    assert metric["delta"] is None  # Different measured cases cannot be compared.
    assert report["cases"][0]["candidate"]["semantic_answer_relevancy"] == 0.8
    assert report["cases"][1]["candidate"]["semantic_answer_relevancy"] is None
    reference["frame"] = reference["frame"].iloc[::-1]
    with pytest.raises(ValueError, match="cases differ"):
        reporting.create_report(current, reference, tmp_path)



def test_unmeasured_judgments_are_not_converted_to_zero(tmp_path):
    current = reporting.load_results(FIXTURE, CAPTURE)
    comparison = reporting.create_report(current, current, tmp_path)
    metric = next(item for item in comparison["metrics"] if item["key"] == "semanticAnswerRelevancy")
    assert metric["candidate"] is None and metric["reference"] is None and metric["delta"] is None
    assert all(case["candidate"]["semantic_answer_relevancy"] is None for case in comparison["cases"])



def test_comparison_is_json_serializable_without_chart_artifacts(tmp_path):
    current = reporting.load_results(FIXTURE, CAPTURE)
    comparison = reporting.create_report(current, current, tmp_path)
    assert comparison["case_ids"] == current["frame"].case_id.tolist()
    assert comparison["metrics"] and comparison["cases"]
    assert json.loads(json.dumps(comparison, allow_nan=False))["evaluation_run_id"] == current["run_id"]
    assert comparison["artifact_sha256"] == {}
    assert not (tmp_path / "report.html").exists()
    assert not (tmp_path / "evidently.json").exists()


def test_langfuse_scores_include_only_measured_deepeval_values(tmp_path):
    from support_program_evidence.integrations import answer_relevancy, faithfulness

    capture = json.loads(CAPTURE.read_text(encoding="utf-8"))
    for key, judge in [("faithfulness", faithfulness), ("answerRelevancy", answer_relevancy)]:
        settings = judge.judge_settings(capture["model"])
        capture[key + "Judge"] = settings
        capture[key + "JudgeSha256"] = judge.judge_fingerprint(settings)
        capture[key + "Completed"] = True
    for index, record in enumerate(capture["cases"]):
        record.update(semanticFaithfulness=0.0 if index == 0 else None,
                      semanticFaithfulnessReasons=["근거 부족"] if index == 0 else [],
                      semanticAnswerRelevancy=0.75 if index == 0 else None,
                      semanticAnswerRelevancyReasons=["질문과 관련됨"] if index == 0 else [])
    capture["cases"][0]["traceId"] = "a" * 32
    path = tmp_path / "judged.json"
    path.write_text(json.dumps(capture), encoding="utf-8")
    result = reporting.load_results(FIXTURE, path)
    scores = [item for item in reporting.score_payloads(result, LangfuseSettings())
              if item["name"] in {"semanticFaithfulness", "semanticAnswerRelevancy"}]
    assert len(scores) == len({item["id"] for item in scores}) == 2
    assert {item["name"]: item["value"] for item in scores} == {
        "semanticFaithfulness": 0.0, "semanticAnswerRelevancy": 0.75,
    }
    for item in scores:
        assert item["data_type"] == "NUMERIC"
        assert item["trace_id"] == capture["cases"][0]["traceId"]
        assert item["metadata"]["case_id"] == capture["cases"][0]["caseId"]
