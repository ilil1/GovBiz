from unittest.mock import patch

import pytest
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient

from app.canary_metrics import CanaryMetricsMiddleware, SLOW_SECONDS
from app.main import create_app

METRICS = "/internal/ai-metrics"
DECIDE = "/internal/v1/gov-agent/decide"


def test_metrics_are_opt_in_and_match_real_ai_routes(monkeypatch):
    with patch("app.main.build_application_container"), patch("app.main.Settings.from_environment"):
        monkeypatch.delenv("GOVBIZ_CANARY_METRICS", raising=False)
        assert TestClient(create_app()).get(METRICS).status_code == 404
        monkeypatch.setenv("GOVBIZ_CANARY_METRICS", "true")
        app = create_app()
    assert SLOW_SECONDS.keys() <= {path for path, methods in app.openapi()["paths"].items() if "post" in methods}
    client = TestClient(app)
    assert client.get("/internal/v1/health").status_code == 200
    assert client.get(METRICS).text.splitlines() == [
        "govbiz_ai_requests_total 0", "govbiz_ai_errors_total 0", "govbiz_ai_slow_total 0",
        "govbiz_ai_duration_seconds_total 0.0",
    ]


@pytest.mark.parametrize("path,limit", [(DECIDE, 25), ("/internal/v1/support-program-rankings/rank", 45),
                                        ("/internal/v1/combination-reviews/analyze", 65)])
def test_status_latency_and_exceptions_are_counted_once(path, limit):
    app = FastAPI()
    app.add_middleware(CanaryMetricsMiddleware)

    @app.post(path)
    async def respond(status: int):
        if status == 0:
            raise RuntimeError("private text")
        return Response(status_code=status)

    client = TestClient(app)
    with patch("app.canary_metrics.monotonic", side_effect=[0, limit, 0, limit + 1, 0, 1, 0, 2]):
        for status in (200, 503, 422):
            assert client.post(path, params={"status": status}).status_code == status
        with pytest.raises(RuntimeError, match="private text"):
            client.post(path, params={"status": 0})
        client.post("/internal/v1/support-program-index/prune")
        client.options(path)
    assert client.get(METRICS).text.splitlines() == [
        "govbiz_ai_requests_total 4", "govbiz_ai_errors_total 2", "govbiz_ai_slow_total 1",
        f"govbiz_ai_duration_seconds_total {2 * limit + 4}.0",
    ]
