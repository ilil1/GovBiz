from datetime import UTC, datetime
from types import SimpleNamespace
from urllib.error import HTTPError
import uuid

import pytest

from app import saas_delivery as spool, saas_metrics as daily


@pytest.fixture
def sdk(tmp_path, monkeypatch):
    monkeypatch.setenv("GOVBIZ_SAAS_STATE_DIR", str(tmp_path))
    spool.initialize()
    return SimpleNamespace(_url="https://test.invalid", _key="llm_test")


@pytest.mark.parametrize("failure", [429, 503, 408, "lost", "bad receipt"])
def test_retry_preserves_id_and_target_across_restart(sdk, failure, monkeypatch):
    now = 100.0
    monkeypatch.setattr(spool.time, "time", lambda: now)
    sent = []

    def send(**event):
        sent.append(event)
        if len(sent) == 1:
            if failure == "lost":
                raise TimeoutError
            if failure == "bad receipt":
                return {"event_id": "different"}
            raise HTTPError(sdk._url, failure, "", {}, None)
        return event

    sdk.trace = send
    target = spool.destination(sdk)
    event = {"event_id": str(uuid.uuid4())}
    spool.enqueue(target, event)
    assert spool.deliver(sdk, target, False)
    assert not spool.deliver(sdk, target, False)
    now += 3
    spool.initialize()
    other = SimpleNamespace(_url=sdk._url, _key="llm_other")
    assert not spool.deliver(other, spool.destination(other), False)
    assert spool.deliver(sdk, target, False)
    assert sent == [event, event]
    assert not spool.deliver(sdk, target, False)


def test_permanent_failure_and_consent_withdrawal(sdk):
    sent = []

    def send(**event):
        sent.append(event)
        raise HTTPError(sdk._url, 403, "", {}, None)

    sdk.trace = send
    target = spool.destination(sdk)
    spool.enqueue(target, {"event_id": "1", "content": {"question": "private"}})
    spool.enqueue(target, {"event_id": "2"})
    assert spool.deliver(sdk, target, False)
    assert spool.deliver(sdk, target, False)
    assert sent == [{"event_id": "2"}]
    with spool.database() as db:
        assert not db.execute("SELECT * FROM pending").fetchall()


def test_daily_utc_retry_catchup_and_project_isolation(sdk, monkeypatch):
    now = datetime(2026, 12, 23, 23, 59, tzinfo=UTC).timestamp()
    sent = []
    monkeypatch.setattr(daily, "read_day", lambda day, automatic: {})
    def save(day, metrics):
        sent.append(day)
        return {"day": "wrong" if len(sent) == 1 else day}
    sdk.daily_metrics = save
    assert daily.tick(sdk, now) == 10
    spool.initialize()
    daily.tick(sdk, now + 1)
    assert sent == ["2026-12-22"]
    daily.tick(sdk, now + 10)
    daily.tick(sdk, now + 20)
    daily.tick(sdk, now + 86460)
    daily.tick(sdk, now + 86461)
    assert sent == ["2026-12-22", "2026-12-22", "2026-12-23", "2026-12-24"]
    sdk._key = "llm_other"
    daily.tick(sdk, now + 86461)
    assert sent[-2:] == ["2026-12-24", "2026-12-24"]


def test_automatic_export_never_uses_admin_cookie(sdk, monkeypatch):
    monkeypatch.setenv("GOVBIZ_CORE_URL", "http://127.0.0.1:8080")
    monkeypatch.setenv("GOVBIZ_ADMIN_COOKIE", "private")
    monkeypatch.delenv("GOVBIZ_METRICS_TOKEN", raising=False)
    with pytest.raises(ValueError, match="credential"):
        daily.read_day("2026-12-22")
    monkeypatch.setenv("GOVBIZ_METRICS_TOKEN", "k" * 32)
    monkeypatch.setenv("GOVBIZ_CORE_URL", "http://other.invalid")
    with pytest.raises(ValueError, match="origin"):
        daily.read_day("2026-12-22")


def test_expiry_and_masked_excerpts_after_capture_disabled(sdk, monkeypatch):
    target = spool.destination(sdk)
    sent = []
    sdk.trace = lambda **event: sent.append(event) or event
    spool.enqueue(target, {"event_id": "private", "security": [{"excerpt": "masked"}]})
    assert spool.deliver(sdk, target, False)
    spool.enqueue(target, {"event_id": "expired"})
    monkeypatch.setattr(spool.time, "time", lambda: 10**10)
    spool.initialize()
    assert not spool.deliver(sdk, target, True)
    assert not sent


def test_core_service_contract_and_no_cookie(sdk, monkeypatch):
    import io
    import json

    day = "2026-12-18"
    monkeypatch.setenv("GOVBIZ_CORE_URL", "http://127.0.0.1:8080")
    monkeypatch.setenv("GOVBIZ_METRICS_TOKEN", "k" * 32)
    monkeypatch.setenv("GOVBIZ_ADMIN_COOKIE", "private")
    section = {"from": day, "to": day, "features": []}

    def read(request, timeout):
        assert request.full_url == "http://127.0.0.1:8080/internal/v1/llmops/daily?day=" + day
        assert request.headers == {"Authorization": "Bearer " + "k" * 32}
        return io.BytesIO(json.dumps({
            "requests": section, "jobs": section, "coverage": section,
            "security": {"daily": [{"date": day, "checks": 9, "blocked": 2}],
                         "protection": {"masked": 1, "nemoChecks": 7, "presidioChecks": 3, "jointChecks": 1}},
            "costs": {**section, "actualUsd": None, "byFeature": [], "byModel": [],
                      "totals": {"calls": 17, "inputTokens": 10, "outputTokens": 30,
                                 "cachedInputTokens": 0, "estimatedUsd": "0.000001", "unpricedCalls": 0}},
        }).encode())

    monkeypatch.setattr(daily, "build_opener", lambda *args: SimpleNamespace(open=read))
    metrics = daily.read_day(day)
    assert metrics["costs"][0]["calls"] == 17
    assert metrics["security"][0]["checks"] == 9
