"""Langfuse 점수 등록 응답과 시간 초과 시의 선택적 재조회를 검증한다."""

from contextlib import nullcontext
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipelines.orchestration import clients, tasks
from support_program_evidence.reports import reporting
from govbiz_ai_runtime.config import LangfuseSettings

HERE = Path(__file__).resolve().parents[3] / "evaluation/answer-history"
FIXTURE = HERE / "target-coverage-fixture.json"
CAPTURE = HERE / "runs/target-coverage-20260907-v1/capture.json"


@pytest.fixture(autouse=True)
def isolated_http_transport(monkeypatch):
    # Langfuse 대역을 쓰므로 실제 HTTP 클라이언트를 만들거나 로컬 프록시 설정을 읽지 않는다.
    monkeypatch.setattr(clients.httpx, "Client", lambda *, timeout: nullcontext(object()))


def test_score_retry_uses_stable_ids_without_inventing_model_traces(monkeypatch):
    result = reporting.load_results(FIXTURE, CAPTURE)
    settings = LangfuseSettings(enabled=True, base_url="http://localhost:13000", public_key="test", secret_key="test")
    store = {}
    def create(**payload):
        assert "trace_id" not in payload
        assert payload["session_id"] == result["run_id"]
        assert payload["request_options"]["max_retries"] == 0
        store[payload["id"]] = SimpleNamespace(id=payload["id"], name=payload["name"], value=payload["value"])
        return SimpleNamespace(id=payload["id"])
    client = SimpleNamespace(
        scores=SimpleNamespace(create=create),
        scores_v3=SimpleNamespace(get_many_v3=lambda **kwargs: pytest.fail("unexpected score read")),
    )
    monkeypatch.setattr(clients, "LangfuseAPI", lambda **kwargs: client)
    first = clients.publish_scores(result, settings)
    second = clients.publish_scores(result, settings)
    assert first == second
    assert len(store) == len(first)
    payloads = json.dumps(reporting.score_payloads(result, settings))
    assert result["capture"]["cases"][0]["response"]["answer"] not in payloads


def test_score_acknowledgement_must_match_the_requested_id(monkeypatch):
    settings = LangfuseSettings(enabled=True, base_url="http://localhost:13000", public_key="test", secret_key="test")
    client = SimpleNamespace(scores=SimpleNamespace(create=lambda **_: SimpleNamespace(id="other")))
    monkeypatch.setattr(clients, "LangfuseAPI", lambda **_: client)
    with pytest.raises(RuntimeError, match="different score ID"):
        clients.publish_payloads([{"id": "score-1", "name": "accuracy", "value": 0.0}], settings)


def test_score_write_timeout_checks_stored_result_without_reposting(monkeypatch):
    assert tasks.publish.retries == 0
    settings = LangfuseSettings(enabled=True, base_url="http://localhost:13000", public_key="test", secret_key="test")
    payload = {"id": "score-1", "name": "accuracy", "value": 1.0}
    calls = {"post": 0, "read": 0}
    clock = [0.0]

    def create(**kwargs):
        calls["post"] += 1
        assert kwargs["request_options"]["timeout_in_seconds"] == 20
        if kwargs["id"] != payload["id"]:
            return SimpleNamespace(id=kwargs["id"])
        raise clients.httpx.ReadTimeout("response lost after write")

    def read(**kwargs):
        assert kwargs["id"] == "score-1"
        calls["read"] += 1
        if calls["read"] == 1:
            raise clients.httpx.ReadTimeout("temporary read delay")
        return SimpleNamespace(data=[SimpleNamespace(id="score-1", name="accuracy", value=1.0)])

    monkeypatch.setattr(clients, "LangfuseAPI", lambda **_: SimpleNamespace(
        scores=SimpleNamespace(create=create), scores_v3=SimpleNamespace(get_many_v3=read)))
    monkeypatch.setattr(clients, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
    payloads = [dict(payload, id="score-0"), payload, dict(payload, id="score-2")]
    assert clients.publish_payloads(payloads, settings) == ["score-0", "score-1", "score-2"]
    assert calls == {"post": 3, "read": 2}  # 시간 초과된 한 건의 임시 조회 실패와 저장 확인


def test_score_write_timeout_does_not_retry_or_claim_unverified_success(monkeypatch):
    settings = LangfuseSettings(enabled=True, base_url="http://localhost:13000", public_key="test", secret_key="test")
    payload = {"id": "score-1", "name": "accuracy", "value": 1.0}
    posts = []
    clock = [0.0]

    def create(**_kwargs):
        posts.append(1)
        raise clients.httpx.ReadTimeout("response lost")

    monkeypatch.setattr(clients, "LangfuseAPI", lambda **_: SimpleNamespace(
        scores=SimpleNamespace(create=create), scores_v3=SimpleNamespace(get_many_v3=lambda **_: SimpleNamespace(data=[]))))
    monkeypatch.setattr(clients, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
    with pytest.raises(clients.httpx.ReadTimeout):
        clients.publish_payloads([payload], settings)
    assert len(posts) == 1
    assert clock[0] == 60


@pytest.mark.parametrize("change", [{"id": "wrong"}, {"name": "wrong"}, {"value": 0.0}])
def test_score_readback_requires_matching_id_name_and_value_and_does_not_repost(monkeypatch, change):
    settings = LangfuseSettings(enabled=True, base_url="http://localhost:13000", public_key="test", secret_key="test")
    payload = {"id": "score-1", "name": "accuracy", "value": 1.0}
    posts = []
    clock = [0.0]

    def create(**kwargs):
        posts.append(kwargs)
        raise clients.httpx.ReadTimeout("response lost")

    found = SimpleNamespace(**{**payload, **change})
    monkeypatch.setattr(clients, "LangfuseAPI", lambda **_: SimpleNamespace(
        scores=SimpleNamespace(create=create),
        scores_v3=SimpleNamespace(get_many_v3=lambda **_: SimpleNamespace(data=[found]))))
    monkeypatch.setattr(clients, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
    with pytest.raises(clients.httpx.ReadTimeout):
        clients.publish_payloads([payload], settings)
    assert len(posts) == 1
    assert clock[0] == 60
