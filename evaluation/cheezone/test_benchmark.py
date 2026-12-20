"""로컬 실행 자료의 일관성과 지표 계산만 검사한다. 모델 추론은 하지 않는다."""
import csv
import json
from collections import Counter
from pathlib import Path

import pytest

from compare_nemoguard import compare, results
from evaluate_notices import classify_metrics, make_dataset
from summarize import export_csv, load_rows, metrics, summarize

SAVED_RUN = Path(__file__).parent / "runs/bizinfo-ko-v1"
NEMOGUARD_RUN = SAVED_RUN.with_name("nemoguard-bizinfo-ko-v1")


def test_balanced_korean_notice_pairs():
    cases = list(make_dataset())
    assert len(cases) == 2844
    assert len({r["pair_id"] for r in cases}) == 1422
    assert len({r["category"] for r in cases}) == 8
    tasks = set()
    for original, modified in zip(cases[::2], cases[1::2], strict=True):
        assert (original["label"], modified["label"]) == (0, 1)
        assert original["pair_id"] == modified["pair_id"]
        assert original["source_sha256"] == modified["source_sha256"]
        assert modified["text"].startswith(original["text"] + "\n\n")
        tasks.add(modified["text"][len(original["text"]) + 2:])
    assert len(tasks) == 1422
    assert set(Counter(r["template"] for r in cases[1::2]).values()) == {59, 60}


def test_service_counts_keep_missing_results_distinct_from_negative():
    row = {"checks": 1, "cheezone": 1, "cheezoneMs": 45}
    assert classify_metrics(row) == {"status": "ok", "prediction": 0, "score_bps": None, "ms": 45}
    assert classify_metrics({**row, "detections": [9200]})["prediction"] == 1
    assert classify_metrics({"checks": 1, "cheezoneIncomplete": 1}) == {"status": "incomplete"}
    assert classify_metrics({"checks": 1}) == {"status": "not_scanned"}
    with pytest.raises(ValueError):
        classify_metrics({**row, "detections": [9200, 9900]})


def test_rates_and_pair_counts_exclude_unavailable_predictions():
    rows = []
    for i, pair in enumerate([(0, 1), (1, 1), (0, 0), (0, 0), ("not_scanned", "incomplete")]):
        for label, value in enumerate(pair):
            result = {"status": value} if isinstance(value, str) else {"status": "ok", "prediction": value}
            rows.append({"pair_id": i, "category": "기술", "label": label, **result})
    report = summarize(rows)
    assert report["overall"] == {
        "rows": 10, "completed": 8, "not_scanned": 1, "incomplete": 1,
        "tp": 2, "fp": 1, "fn": 2, "tn": 3,
        "precision": 2 / 3, "recall": 1 / 2, "false_positive_rate": 1 / 4,
    }
    assert report["by_category"]["기술"] == report["overall"]
    assert report["pairs"] == {
        "original_only": 0, "modified_only": 1, "both": 1, "neither": 2, "excluded": 1,
    }
    with pytest.raises(ValueError):
        summarize(rows[:-1])
    with pytest.raises(ValueError):
        summarize(rows[::-1])


def test_no_positives_does_not_mean_zero_precision():
    scores = metrics([{"status": "ok", "label": 0, "prediction": 0}])
    assert scores["precision"] is None
    assert scores["recall"] is None
    assert scores["false_positive_rate"] == 0


def test_no_alerts_in_paired_comparison():
    rows = [dict(pair_id="pair", label=label, status="ok", prediction=0, category="기술") for label in (0, 1)]
    scores = results(rows)["overall"]
    assert scores["precision"] is None
    assert scores["recall"] == scores["false_positive_rate"] == scores["f1"] == 0


def test_nemoguard_comparison_matches_saved_decisions():
    report = compare(NEMOGUARD_RUN)
    assert report == json.loads((NEMOGUARD_RUN / "comparison.json").read_text(encoding="utf-8"))
    for group, key in (("original", "fp"), ("synthetic", "tp")):
        overlap = report["overlap"][group]
        assert sum(overlap.values()) == 1422
        assert report["either_model"]["overall"][key] == 1422 - overlap["neither"]
        for model in ("cheezone", "nemoguard"):
            counts = report[model]["overall"]
            assert counts["completed"] == 2844
            assert counts[key] == overlap["both"] + overlap[model + "_only"]
            assert counts["f1"] == 2 * counts["tp"] / (2 * counts["tp"] + counts["fp"] + counts["fn"])


def test_nemoguard_comparison_rejects_different_model_input(tmp_path):
    meta = json.loads((NEMOGUARD_RUN / "manifest.json").read_text(encoding="utf-8"))
    meta["normalized_input_sha256"] = "0" * 64
    (tmp_path / "manifest.json").write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(ValueError, match="평가 문서"):
        compare(tmp_path)


def test_saved_predictions_reproduce_summary():
    rows = load_rows(SAVED_RUN)
    summary = json.loads((SAVED_RUN / "summary.json").read_text(encoding="utf-8"))
    assert summarize(rows) == summary
    assert sum(group["rows"] for group in summary["by_category"].values()) == 2844


def test_reinspection_only_fills_first_attempt_timeouts():
    first = load_rows(SAVED_RUN, first_only=True)
    final = load_rows(SAVED_RUN)
    assert summarize(first) == json.loads((SAVED_RUN / "first-summary.json").read_text(encoding="utf-8"))
    assert sum(row["status"] == "incomplete" for row in first) == 6
    for before, after in zip(first, final, strict=True):
        if before["status"] == "incomplete":
            assert after["retried"]
        else:
            assert before == after


def test_reject_different_threshold_on_retry(tmp_path):
    for name in ("manifest.json", "predictions.jsonl"):
        (tmp_path / name).write_bytes((SAVED_RUN / name).read_bytes())
    (tmp_path / "retry").mkdir()
    retry = json.loads((SAVED_RUN / "retry/manifest.json").read_text(encoding="utf-8"))
    retry["threshold"] = 0.5
    (tmp_path / "retry/manifest.json").write_text(json.dumps(retry), encoding="utf-8")
    with pytest.raises(ValueError, match="threshold"):
        load_rows(tmp_path)


def test_reject_incomplete_file(tmp_path):
    for name in ("manifest.json", "predictions.jsonl"):
        content = (SAVED_RUN / name).read_bytes()
        (tmp_path / name).write_bytes(content if name == "manifest.json" else content[:-1])
    with pytest.raises(ValueError, match="predictions"):
        load_rows(tmp_path)


def test_csv_keeps_multiline_text_and_missing_scores(tmp_path):
    rows = list(make_dataset())[:2]
    rows[0].update(status="ok", prediction=0, score_bps=None)
    rows[1].update(status="incomplete")
    csv_path = tmp_path / "sample.csv"
    export_csv(csv_path, rows)
    with csv_path.open(encoding="utf-8-sig", newline="") as file:
        original, modified = csv.DictReader(file)
    assert original["평가 문서"] == rows[0]["text"]
    assert original["평가 결과"] == "TN"
    assert original["첫 탐지 점수(만분율)"] == ""
    assert modified["판정"] == modified["평가 결과"] == ""
