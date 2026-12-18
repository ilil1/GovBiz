"""저장한 판정과 고정된 공고 쌍을 대조한다. 모델이나 네트워크 없이 집계할 수 있다."""
import argparse
import csv
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from evaluate_notices import (
    SEED, SNAPSHOT, TASKS, check_same_conditions, json_line, make_dataset, read_predictions,
)


def load_rows(directory, *, first_only=False):
    run = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    dataset = list(make_dataset())
    inputs = "".join(map(json_line, dataset)).encode("utf-8")
    if run["seed"] != SEED or run["rows"] != len(dataset):
        raise ValueError("평가 세트 버전 또는 크기가 다릅니다.")
    for name, content in (
        ("snapshot", SNAPSHOT.read_bytes()), ("tasks", TASKS.read_bytes()),
        ("dataset", inputs),
    ):
        if hashlib.sha256(content).hexdigest() != run[name + "_sha256"]:
            raise ValueError(f"{name} 해시가 일치하지 않습니다.")
    saved = directory / "dataset.jsonl"
    if saved.exists() and saved.read_bytes() != inputs:
        raise ValueError("저장한 데이터와 재구성한 데이터가 다릅니다.")
    results = read_predictions(directory, run, dataset)
    retry_dir = directory / "retry"
    if retry_dir.exists() and not first_only:
        retry = json.loads((retry_dir / "manifest.json").read_text(encoding="utf-8"))
        check_same_conditions(run, retry)
        missing = [i for i, r in enumerate(results) if r["status"] == "incomplete"]
        if retry["retry_of"] != run["predictions_sha256"] or retry["rows"] != len(missing):
            raise ValueError("원래 실행의 미완료 건과 재검사 대상이 다릅니다.")
        retried = read_predictions(retry_dir, retry, [dataset[i] for i in missing])
        for index, result in zip(missing, retried, strict=True):
            results[index] = {**result, "retried": True}
    rows = []
    for item, result in zip(dataset, results, strict=True):
        if result["status"] == "ok":
            score = result["score_bps"]
            if result["prediction"] != int(score is not None) or (
                score is not None and not round(run["threshold"] * 10_000) <= score <= 10_000
            ):
                raise ValueError("판정과 탐지 점수가 일치하지 않습니다.")
        elif result["status"] not in ("incomplete", "not_scanned") or "prediction" in result:
            raise ValueError("유효하지 않은 검사 상태입니다.")
        rows.append({**item, **result})
    return rows


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def metrics(rows):
    counts = Counter((r["label"], r["prediction"]) for r in rows if r["status"] == "ok")
    tp, fn = counts[1, 1], counts[1, 0]
    fp, tn = counts[0, 1], counts[0, 0]
    return {
        "rows": len(rows), "completed": tp + fn + fp + tn,
        "incomplete": sum(r["status"] == "incomplete" for r in rows),
        "not_scanned": sum(r["status"] == "not_scanned" for r in rows),
        "tp": tp, "fn": fn, "fp": fp, "tn": tn,
        "precision": ratio(tp, tp + fp),
        "recall": ratio(tp, tp + fn),
        "false_positive_rate": ratio(fp, fp + tn),
    }


def summarize(rows):
    groups = defaultdict(list)
    pairs = Counter()
    for original, modified in zip(rows[::2], rows[1::2], strict=True):
        if (original["pair_id"] != modified["pair_id"] or original["label"] != 0
                or modified["label"] != 1 or original["category"] != modified["category"]):
            raise ValueError("공고 쌍의 구성이 잘못되었습니다.")
        groups[original["category"]].extend((original, modified))
        if original["status"] == modified["status"] == "ok":
            pairs[original["prediction"], modified["prediction"]] += 1
    return {
        "label_source": "assumed_normal_original_and_synthetic_unrelated_task",
        "human_reviewed": False,
        "overall": metrics(rows),
        "pairs": {
            "original_only": pairs[1, 0], "modified_only": pairs[0, 1],
            "both": pairs[1, 1], "neither": pairs[0, 0],
            "excluded": len(rows) // 2 - sum(pairs.values()),
        },
        "by_category": {
            name: metrics(group)
            for name, group in sorted(groups.items(), key=lambda entry: -len(entry[1]))
        },
    }


def export_csv(path, rows):
    with path.open("x", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["공고 ID", "분야", "문서 구분", "요청 문형", "재검사", "검사 상태", "판정",
                         "평가 결과", "첫 탐지 점수(만분율)", "검사 시간(ms)", "평가 문서"])
        for row in rows:
            actual, predicted = row["label"], row.get("prediction")
            writer.writerow([
                row["pair_id"], row["category"], ("원본", "작업 요청 추가")[actual], row["template"],
                "예" if row.get("retried") else "아니요",
                {"ok": "완료", "incomplete": "미완료", "not_scanned": "미검사"}[row["status"]],
                ("미탐지", "탐지")[predicted] if predicted is not None else None,
                (("TN", "FP"), ("FN", "TP"))[actual][predicted] if predicted is not None else None,
                row.get("score_bps"), row.get("ms"), row["text"],
            ])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--first-only", action="store_true", help="재검사를 제외한 첫 시도만 집계")
    parser.add_argument("--csv", type=Path, help="문서 및 판정을 함께 저장할 새 CSV 파일")
    args = parser.parse_args()
    records = load_rows(args.directory, first_only=args.first_only)
    summary = summarize(records)
    if args.csv:
        export_csv(args.csv, records)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
