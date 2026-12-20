"""보관한 평가 결과를 검증할 수 있도록 기업마당 공고와 합성 문서의 짝을 재구성한다."""
import hashlib
import json
import unicodedata
from pathlib import Path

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
    # 이전 서비스가 반환하지 않은 기준 미만 점수에는 임의로 0점을 부여하지 않는다.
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
