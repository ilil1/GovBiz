import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from app import ai_security, guard_service


def test_central_policy_and_outage(monkeypatch):
    monkeypatch.setenv("GOVBIZ_GUARD_URL", "http://localhost:8214")
    monkeypatch.setenv("GOVBIZ_GUARD_KEY", "test")
    monkeypatch.setenv("GOVBIZ_GUARD_MODE", "onprem")
    post = AsyncMock(return_value=httpx.Response(
        200, json={"action": "review"}, request=httpx.Request("POST", "http://localhost")
    ))
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setattr(ai_security.ai_guardrails, "allows_text", AsyncMock(return_value=True))
    with pytest.raises(ai_security.SecurityBlocked):
        asyncio.run(ai_security.inspect_text("가상 자료", "document"))
    assert post.call_args.kwargs["json"]["stage"] == "document"
    post.side_effect = httpx.ReadTimeout("unavailable")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(guard_service.permitted("input", text="가상 질문"))
    assert exc.value.status_code == 503


def test_central_tool_denial(monkeypatch):
    monkeypatch.setattr(ai_security.ai_guardrails, "tool_call_block_reasons", AsyncMock(return_value=[None]))
    check = AsyncMock(return_value=False)
    monkeypatch.setattr(guard_service, "permitted", check)
    with pytest.raises(ai_security.SecurityBlocked):
        asyncio.run(ai_security.inspect_tool_calls([dict(id="a", name="lookup", args={})], [{}], {"lookup"}))
    assert check.call_args.args == ("tool_call",)


def test_approval_only_waits_before_tool_execution(monkeypatch):
    for field, value in {"MODE": "saas", "URL": "http://localhost", "WAIT": "1", "KEY": "dummy"}.items():
        monkeypatch.setenv("GOVBIZ_GUARD_" + field, value)
    post = AsyncMock(return_value=httpx.Response(
        200, json={"action": "allow"}, request=httpx.Request("POST", "http://localhost")
    ))
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    for stage, expected in [("tool_call", "1"), ("output", "0")]:
        assert asyncio.run(guard_service.permitted(stage))
        assert post.call_args.kwargs["headers"]["X-Guard-Wait"] == expected
