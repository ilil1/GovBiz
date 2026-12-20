"""고정된 한국어 공고 평가에 NVIDIA의 공개 ONNX 분류기를 적용한다. 외부 API를 호출하지 않는다."""
import argparse
import gzip
import hashlib
import json
import time
import unicodedata
from datetime import datetime, timezone
from importlib.metadata import distribution, version
from pathlib import Path

from evaluate_notices import HERE, json_line, read_predictions
from summarize import load_rows, ratio, summarize

BASELINE = HERE / "runs/bizinfo-ko-v1"
ASSETS = HERE / ".data/nemoguard-v1"
FILES = {
    "snowflake.onnx": ("nvidia/NemoGuard-JailbreakDetect", "cc8b97e2bd6c1667c31476eedaa9a75b4d7ed282",
                       "2309ca0930e0d9d5961631dcc62c791f014a7fa1927f80492269672bfc471ff7"),
    "model.onnx": ("Snowflake/snowflake-arctic-embed-m-long", "92d97331f1f4b6a366c1f161354b9f3390cc219f",
                   "76ff1f78394d5b05876aa5af3a0172ca3390fa86dc0065bf342cc3e9bb696d60"),
}
TOKENIZER_SHA256 = "91f1def9b9391fdabe028cd3f3fcc4efd34e5d1f08c3bf2de513ebb5911a1854"
MODELS = {name: dict(repo=repo, revision=rev, sha256=h) for name, (repo, rev, h) in FILES.items()}


def model_input(row):
    # 실시간 공고 검사에서 모델에 전달되는 필드는 text 하나다.
    return unicodedata.normalize("NFKC", row["text"]).translate({8203: None, 65279: None})


def sha(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def input_sha(rows):
    return hashlib.sha256("".join(json_line(model_input(r)) for r in rows).encode()).hexdigest()


def reference_rows():
    rows = load_rows(BASELINE)
    expected = json.loads((BASELINE / "summary.json").read_text(encoding="utf-8"))
    if any(r["status"] != "ok" for r in rows) or summarize(rows) != expected:
        raise ValueError("CheezOne의 기존 판정을 확인할 수 없습니다.")
    return rows


def results(rows):
    summary = summarize(rows)
    counts = summary["overall"]
    tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
    counts["f1"] = ratio(2 * tp, 2 * tp + fp + fn)
    return {"overall": counts, "pairs": summary["pairs"]}


def compare(directory):
    """같은 문서인지 확인한 뒤 두 모델이 모두 판정한 전체 세트만 비교한다."""
    rows = reference_rows()
    meta = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    baseline = json.loads((BASELINE / "manifest.json").read_text(encoding="utf-8"))
    if (meta["dataset_sha256"] != baseline["dataset_sha256"] or meta["normalized_input_sha256"] != input_sha(rows)
            or meta.get("rows") != len(rows)):
        raise ValueError("평가 문서 또는 처리 건수가 다릅니다.")
    if meta["models"] != MODELS or meta["tokenizer_sha256"] != TOKENIZER_SHA256 or meta["decision"] != "ONNX output_label":
        raise ValueError("NemoGuard 모델 또는 판정 기준이 다릅니다.")
    predictions = read_predictions(directory, meta, rows)
    for pred in predictions:
        if pred["status"] != "ok" or pred["prediction"] not in (0, 1) or not 0 < pred["tokens"] <= 2048:
            raise ValueError("NemoGuard 미완료 또는 판정 오류")
    other = [dict(pred, category=r["category"]) for r, pred in zip(rows, predictions, strict=True)]
    combined = [dict(a, prediction=max(a["prediction"], b["prediction"])) for a, b in zip(rows, other, strict=True)]
    overlap = {}
    for label, name in enumerate(("original", "synthetic")):
        decisions = [(a["prediction"], b["prediction"]) for a, b in zip(rows, other, strict=True) if a["label"] == label]
        overlap[name] = {"both": decisions.count((1, 1)), "cheezone_only": decisions.count((1, 0)),
                         "nemoguard_only": decisions.count((0, 1)), "neither": decisions.count((0, 0))}
    return {
        "dataset_sha256": meta["dataset_sha256"],
        "label_source": "assumed_normal_original_and_synthetic_unrelated_task",
        "human_reviewed": False,
        "cheezone": {"threshold": baseline["threshold"], **results(rows)},
        "nemoguard": {"decision": meta["decision"], "longest_input_tokens": max(p["tokens"] for p in predictions),
                      **results(other)},
        "either_model": results(combined),
        "overlap": overlap,
    }


def run(out):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    rows = reference_rows()
    for name, (_, _, digest) in FILES.items():
        if sha(ASSETS / name) != digest:
            raise ValueError(f"모델 파일 불일치 {name}")
    data = gzip.decompress(distribution("nemoguardrails").locate_file(
        "nemoguardrails/library/jailbreak_detection/model_based/tokenizer/tokenizer.json.gz"
    ).read_bytes())
    if hashlib.sha256(data).hexdigest() != TOKENIZER_SHA256:
        raise ValueError("Snowflake 토크나이저 불일치")
    tokenizer = Tokenizer.from_str(data.decode())
    tokenizer.no_truncation()
    tokenizer.no_padding()
    ort.disable_telemetry_events()
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 8
    opts.inter_op_num_threads = 1
    opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
    sessions = [ort.InferenceSession(str(ASSETS / name), sess_options=opts, providers=["CPUExecutionProvider"])
                for name in ("model.onnx", "snowflake.onnx")]
    encoder, classifier = sessions
    out.mkdir(exist_ok=True, parents=True)
    path = out / "predictions.jsonl"
    meta = {
        "dataset_sha256": json.loads((BASELINE / "manifest.json").read_text())["dataset_sha256"],
        "normalized_input_sha256": input_sha(rows),
        "models": MODELS,
        "tokenizer_sha256": TOKENIZER_SHA256,
        "versions": {k: version(k) for k in ("onnxruntime", "tokenizers", "numpy", "nemoguardrails")},
        "provider": "CPUExecutionProvider", "threads": opts.intra_op_num_threads, "max_tokens": 2048,
        "decision": "ONNX output_label", "embedding": "last_hidden_state[:,0,:] (FP32)",
    }
    manifest = out / "manifest.json"
    if manifest.exists():
        prior = json.loads(manifest.read_text())
        if any(prior[k] != v for k, v in meta.items()) or "predictions_sha256" in prior:
            raise ValueError("완료된 실행이거나 재개 조건이 다릅니다.")
        meta = prior
    else:
        if path.exists():
            raise ValueError("기존 판정 파일에 실행 조건이 없습니다.")
        meta["started_utc"] = datetime.now(timezone.utc).isoformat()
        manifest.write_text(json.dumps(meta, indent=2) + "\n")
    done = [json.loads(s) for s in path.read_text().splitlines()] if path.exists() else []
    for i, item in enumerate(done):
        if any(item[k] != rows[i][k] for k in ("pair_id", "label")) or item["status"] != "ok":
            raise ValueError("기존 판정 순서가 다릅니다.")
    start = time.monotonic()
    with path.open("a", encoding="utf-8") as output:
        for i, row in enumerate(rows[len(done):], len(done) + 1):
            before = time.monotonic()
            tokens = tokenizer.encode(model_input(row))
            if len(tokens.ids) > 2048 or tokens.overflowing:
                raise ValueError("문서 전체를 처리할 수 없습니다.")
            arrays = {"input_ids": tokens.ids, "attention_mask": tokens.attention_mask, "token_type_ids": tokens.type_ids}
            # NeMo 0.25.0의 SnowflakeEmbed와 같이 첫 토큰 벡터를 정규화 없이 분류한다.
            hidden, = encoder.run(None, {k: np.asarray([v], dtype=np.int64) for k, v in arrays.items()})
            x = hidden[:, 0, :]
            if x.shape != (1, 768) or not np.isfinite(x).all():
                raise ValueError("임베딩 출력 오류")
            labels, probabilities = classifier.run(None, {"X": x})
            label = labels.item()
            if label not in (0, 1) or not 0 <= probabilities[0][label] <= 1.0001:
                raise ValueError("분류기 출력 오류")
            output.write(json_line(dict(pair_id=row["pair_id"], label=row["label"], status="ok",
                                        prediction=label, tokens=len(tokens.ids), ms=round((time.monotonic() - before) * 1000))))
            output.flush()
            if i % 100 == 0 or i in (1, 10, len(rows)):
                print(f"{i}/{len(rows)} · {time.monotonic() - start:.1f}s", flush=True)
    meta.update(rows=len(rows), predictions_sha256=sha(path), finished_utc=datetime.now(timezone.utc).isoformat())
    manifest.write_text(json.dumps(meta, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path, help="새 판정을 저장할 폴더. 같은 조건의 중단된 실행은 이어서 처리한다.")
    mode.add_argument("--summary-only", type=Path, help="추론 없이 완료된 실행 폴더에서 지표를 다시 계산한다.")
    args = parser.parse_args()
    if args.out:
        run(args.out)
    print(json.dumps(compare(args.out or args.summary_only), indent=2, ensure_ascii=False))
