"""과거 평가 벡터의 조회와 이관 검증. 서비스 검색 색인과 무관하다."""

import json
import math
import re
from hashlib import sha256
from uuid import UUID

MAX_BYTES = 32 * 1024 * 1024


def cache_name(key):
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key):
        raise ValueError("Invalid evaluation vector key")
    return f"vector-cache/{key}.json"


def validate(raw, key):
    value = json.loads(raw)
    if (
        len(raw) > MAX_BYTES
        or not isinstance(value, dict)
        or set(value) != {"schema_version", "key", "dimensions", "points"}
        or value["schema_version"] != 1
        or value["key"] != key
        or type(value["dimensions"]) is not int
        or not 1 <= value["dimensions"] <= 3072
        or not isinstance(value["points"], list)
        or not value["points"]
    ):
        raise ValueError("Invalid evaluation vectors")
    seen = set()
    for point in value["points"]:
        if (
            not isinstance(point, dict)
            or set(point) != {"id", "vector", "payload"}
            or not isinstance(point["id"], str)
            or str(UUID(point["id"])) != point["id"]
            or point["id"] in seen
            or not isinstance(point["payload"], dict)
            or not isinstance(point["vector"], list)
            or len(point["vector"]) != value["dimensions"]
            or any(type(x) not in {int, float} or not math.isfinite(x) for x in point["vector"])
            or not any(point["vector"])
        ):
            raise ValueError("Invalid evaluation vector point")
        seen.add(point["id"])
    return value


def read(root, key, expected_hash=None):
    from .artifact_files import read_file

    raw = read_file(root, cache_name(key), max_bytes=MAX_BYTES)
    if expected_hash is not None and sha256(raw).hexdigest() != expected_hash:
        raise ValueError("Pinned evaluation vectors changed")
    return validate(raw, key), sha256(raw).hexdigest()


def status(root, key):
    """정상적인 파일 부재만 miss다. 손상·권한·전송 실패는 재임베딩으로 숨기지 않는다."""
    cache_name(key)
    try:
        _, fingerprint = read(root, key)
        return {"key": key, "sha256": fingerprint}
    except FileNotFoundError:
        return {"key": key, "sha256": None}
