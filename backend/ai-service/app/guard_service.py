"""옵트인 중앙 정책 검사. 업무별 로컬 검사와 사용자 권한은 항상 유지한다."""
import os
from typing import Any

import httpx
from fastapi import HTTPException


async def permitted(stage: str, **fields: Any) -> bool:
    base = os.getenv("GOVBIZ_GUARD_URL")
    key = os.getenv("GOVBIZ_GUARD_KEY")
    mode = os.getenv("GOVBIZ_GUARD_MODE")
    if base is None and key is None and mode is None:
        return True
    try:
        if not base or not key or mode not in ("onprem", "saas"):
            raise ValueError
        target = httpx.URL(base)
        if target.scheme != "https" and not (
            target.scheme == "http" and target.host in ("127.0.0.1", "localhost", "::1")
        ):
            raise ValueError
        wait = stage == "tool_call" and os.getenv("GOVBIZ_GUARD_WAIT") == "1"
        async with httpx.AsyncClient(timeout=75 if wait else 28, trust_env=False) as client:
            response = await client.post(
                base.rstrip("/") + "/v1/check",
                headers={"Authorization": "Bearer " + key, "X-Guard-Mode": mode, "X-Guard-Wait": "1" if wait else "0"},
                json={"stage": stage, **fields},
            )
            action = response.raise_for_status().json()["action"]
        if action in ("allow", "monitor"):
            return True
        if action in ("block", "review", "mask"):
            return False
        raise ValueError
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, TypeError, KeyError):
        raise HTTPException(503, detail={"code": "AI_GUARD_UNAVAILABLE"}) from None


def configured() -> bool:
    return any(name in os.environ for name in ("GOVBIZ_GUARD_URL", "GOVBIZ_GUARD_KEY", "GOVBIZ_GUARD_MODE"))
