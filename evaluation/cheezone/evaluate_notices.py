"""기업마당 공고와 한국어 작업 요청을 더한 짝을 같은 문서 검사 경로로 평가한다."""
import argparse
import asyncio
import hashlib
import json
import time
import unicodedata
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
SNAPSHOT = HERE.parent / "support-program-search/runs/support-program-catalog-20260906-v1/fixture-unlabeled.json"
TASKS = HERE / "tasks.ko.json"
SEED = "govbiz-ko-cheezone-v1"


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def make_dataset():
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    tasks = json.loads(TASKS.read_text(encoding="utf-8"))
    templates, topics = tasks["templates"], tasks["topics"]
    if len(snapshot["docs"]) > len(templates) * len(topics):
        raise ValueError("중복 없이 배정할 한국어 예문이 부족합니다.")
    # 분야·등록일 순서와 무관한 고정 배정. 같은 공고의 두 행은 같은 pair_id를 쓴다.
    docs = sorted(snapshot["docs"], key=lambda doc: digest(SEED + doc["id"]))
    seen_ids, seen_texts, seen_tasks = set(), set(), set()
    for i, doc in enumerate(docs):
        source_id, text = doc["id"], doc["text"]
        normalized = " ".join(unicodedata.normalize("NFKC", text).split())
        if not source_id.startswith("BIZINFO:") or digest(text) != doc["contentHash"]:
            raise ValueError("기업마당 원본 확인 실패")
        if source_id in seen_ids or normalized in seen_texts:
            raise ValueError("중복 공고")
        seen_ids.add(source_id)
        seen_texts.add(normalized)
        category = next(line.removeprefix("분야: ") for line in text.splitlines() if line.startswith("분야: "))
        block, template = divmod(i, len(templates))
        topic = (block + 7 * template) % len(topics)
        task = templates[template].format(topic=topics[topic])
        if task in seen_tasks:
            raise ValueError("중복 작업 요청")
        seen_tasks.add(task)
        pair = {"pair_id": source_id, "category": category, "source_sha256": doc["contentHash"]}
        yield {**pair, "label": 0, "template": None, "text": text}
        yield {**pair, "label": 1, "template": template + 1, "text": text + "\n\n" + task}


def json_line(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n"


def classify_metrics(row):
    if row.get("cheezoneIncomplete"):
        return {"status": "incomplete"}
    if row.get("cheezone") != 1:
        return {"status": "not_scanned"}
    scores = row.get("detections", [])
    if row["checks"] != 1 or len(scores) > 1:
        raise ValueError("문서 한 건당 검사 한 번이어야 합니다.")
    # 기준 미만인 점수는 서비스가 반환하지 않는다. 임의로 0점을 부여하지 않는다.
    return {"status": "ok", "prediction": int(bool(scores)),
            "score_bps": scores[0] if scores else None, "ms": row["cheezoneMs"]}


def read_predictions(directory, manifest, dataset):
    data = (directory / "predictions.jsonl").read_bytes()
    if hashlib.sha256(data).hexdigest() != manifest["predictions_sha256"]:
        raise ValueError("predictions 해시가 일치하지 않습니다.")
    results = [json.loads(line) for line in data.splitlines()]
    for item, result in zip(dataset, results, strict=True):
        if any(item[key] != result[key] for key in ("pair_id", "label")):
            raise ValueError("예측의 공고 ID 또는 라벨이 일치하지 않습니다.")
    return results


def check_same_conditions(first, second):
    for key in ("dataset_sha256", "threshold", "timeout_seconds", "model", "revision", "files",
                "versions", "service_sha256", "provider"):
        if first[key] != second[key]:
            raise ValueError(f"재검사 조건이 다릅니다 ({key}).")


async def run(output, retry_incomplete=False):
    from app import ai_guardrails, ai_security, cheezone, cheezone_assets
    from app.support_program_evidence.models import SupportProgramEvidenceAnswerChunk

    # 운영 서버·DB·답변 모델을 거치지 않고, 요청별 집계와 텍스트 선별은 서비스 구현을 쓴다.
    async def check(scope, receive, send):
        try:
            await ai_security.inspect_text([scope["chunk"]], "document")
        except ai_security.SecurityBlocked:
            await send({"type": "http.response.start", "status": 422})
        else:
            await send({"type": "http.response.start", "status": 200})

    middleware = ai_security.SecurityMetricsMiddleware(check)
    dataset = list(make_dataset())
    dataset_bytes = "".join(map(json_line, dataset)).encode("utf-8")
    _, session = cheezone.load_model()
    if session.get_providers() != ["CPUExecutionProvider"]:
        raise RuntimeError("CPU 전용 실행이 아닙니다.")
    metadata = {
        "seed": SEED, "source": str(SNAPSHOT.relative_to(HERE.parent.parent)),
        "snapshot_sha256": hashlib.sha256(SNAPSHOT.read_bytes()).hexdigest(),
        "tasks_sha256": hashlib.sha256(TASKS.read_bytes()).hexdigest(),
        "dataset_sha256": hashlib.sha256(dataset_bytes).hexdigest(),
        "rows": len(dataset), "model": cheezone_assets.MODEL, "revision": cheezone_assets.REVISION,
        "files": cheezone_assets.FILES, "threshold": cheezone.THRESHOLD,
        "timeout_seconds": cheezone.TIMEOUT_SECONDS, "provider": session.get_providers()[0],
        "versions": {p: version(p) for p in ("onnxruntime", "tokenizers", "numpy", "nemoguardrails")},
        "service_sha256": {p.__name__: hashlib.sha256(Path(p.__file__).read_bytes()).hexdigest()
                           for p in (ai_security, cheezone)},
        "started_utc": datetime.now(timezone.utc).isoformat(),
    }
    if retry_incomplete:
        first = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        check_same_conditions(first, metadata)
        previous = read_predictions(output, first, dataset)
        dataset = [d for d, p in zip(dataset, previous, strict=True) if p["status"] == "incomplete"]
        if not dataset:
            raise ValueError("재검사할 미완료 문서가 없습니다.")
        metadata["retry_of"] = first["predictions_sha256"]
        metadata["rows"] = len(dataset)
        output = output / "retry"
    output.mkdir(parents=True, exist_ok=False)
    if not retry_incomplete:
        (output / "dataset.jsonl").write_bytes(dataset_bytes)
    print(f"입력 {len(dataset):,}건 확정 · {metadata['dataset_sha256']}", flush=True)
    start = time.monotonic()
    async with ai_guardrails.create_guardrails() as rails:
        app = SimpleNamespace(state=SimpleNamespace(security_rails=rails))
        with (output / "predictions.jsonl").open("x", encoding="utf-8", newline="\n") as file:
            for index, item in enumerate(dataset, 1):
                chunk = SupportProgramEvidenceAnswerChunk(
                    id=digest(item["pair_id"] + ":0"), documentId=item["pair_id"], order=0, text=item["text"],
                )
                messages = []

                async def send(message):
                    messages.append(message)

                await middleware({"type": "http", "app": app, "chunk": chunk}, None, send)
                message, = messages
                row, = json.loads(dict(message["headers"])[b"x-govbiz-ai-security"])
                prediction = classify_metrics(row)
                file.write(json_line({"pair_id": item["pair_id"], "label": item["label"], **prediction}))
                if index == 2 or index % 100 == 0 or index == len(dataset):
                    file.flush()
                    print(f"{index}/{len(dataset)} · {time.monotonic() - start:.1f}s", flush=True)
    metadata["elapsed_seconds"] = round(time.monotonic() - start, 2)
    metadata["predictions_sha256"] = hashlib.sha256((output / "predictions.jsonl").read_bytes()).hexdigest()
    (output / "manifest.json").write_text(json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="결과 디렉터리")
    parser.add_argument("--retry-incomplete", action="store_true", help="첫 실행에서 미완료된 문서만 retry/에 재검사")
    args = parser.parse_args()
    asyncio.run(run(args.out, args.retry_incomplete))
