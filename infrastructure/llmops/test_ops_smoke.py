"""완료 판정이 상세 API나 시간 초과를 통한 성공 처리에 의존하지 않는지 검증한다."""

import copy
import importlib.util
import io
import json
import socket
import threading
from http.cookiejar import CookieJar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
from urllib.request import Request
from uuid import UUID

import pytest

spec = importlib.util.spec_from_file_location(
    "ops_smoke", Path(__file__).with_name("ops_smoke.py")
)
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


def test_legacy_contract_is_only_combined_after_public_catalog_hides_it():
    public = {"datasets": [{"id": "managed-fixture"}]}
    legacy = [{"id": "old-fixture"}]
    assert smoke.with_legacy_contract(public, legacy)["datasets"] == public["datasets"] + legacy
    assert public == {"datasets": [{"id": "managed-fixture"}]}
    with pytest.raises(AssertionError):
        smoke.with_legacy_contract({"datasets": legacy}, legacy)


def test_legacy_fixture_requires_isolation_and_preserves_request(monkeypatch):
    payload = {"request_id": "fixture-id", "dataset_id": "old", "execution_profile": "profile"}
    monkeypatch.delenv("LLMOPS_ISOLATED_LEGACY_TEST", raising=False)
    with pytest.raises(RuntimeError):
        smoke.seed_legacy_run(payload)
    monkeypatch.setenv("LLMOPS_ISOLATED_LEGACY_TEST", "1")
    monkeypatch.setenv("LLMOPS_LEGACY_FIXTURE_COMMAND", json.dumps(["docker", "exec", "python", "-c"]))
    monkeypatch.setenv("CORE_ADMIN_EMAIL", "fixture@example.test")
    result = SimpleNamespace(stdout=json.dumps({"request_id": "fixture-id", "status": "REQUESTED"}))
    runner = Mock(return_value=result)
    monkeypatch.setattr(smoke.subprocess, "run", runner)
    smoke.seed_legacy_run(payload)
    assert json.loads(runner.call_args.kwargs["input"]) == {"actor": "fixture@example.test", "payload": payload}
    assert runner.call_args.args[0][:4] == ["docker", "exec", "python", "-c"]


@pytest.fixture
def loopback_server():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", self.server.redirect)
                self.end_headers()
                return
            self.send_response(401 if self.path == "/unauthorized" else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header(
                "Set-Cookie", "govbiz_session=fixture; Path=/; HttpOnly; SameSite=Lax"
            )
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "host": self.headers.get("Host"),
                        "origin": self.headers.get("Origin"),
                        "cookie": self.headers.get("Cookie"),
                    }
                ).encode()
            )

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        yield server, requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        assert not thread.is_alive()


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1"])
def test_loopback_transport_uses_ipv4_without_changing_origin_host_or_cookies(
    monkeypatch, loopback_server, host
):
    server, requests = loopback_server
    base = f"http://{host}:{server.server_port}"
    original = socket.getaddrinfo
    addresses = []

    def only_ipv4(address, *args, **kwargs):
        addresses.append(address)
        assert address == "127.0.0.1", "Do not resolve localhost or a proxy address"
        return original(address, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", only_ipv4)
    monkeypatch.setenv("http_proxy", "http://unreachable-proxy.invalid:8080")
    monkeypatch.setenv("HTTP_PROXY", "http://unreachable-proxy.invalid:8080")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    cookies = CookieJar()
    client = smoke.loopback_client(base, cookies)
    for path in ("/login", "/report"):
        with client.open(
            Request(base + path, headers={"Origin": base}), timeout=1
        ) as response:
            payload = json.load(response)
            assert response.status == 200 and payload["host"] == base.removeprefix(
                "http://"
            )
            assert payload["origin"] == base
    assert payload["cookie"] == "govbiz_session=fixture"
    assert all(cookie.has_nonstandard_attr("HttpOnly") for cookie in cookies)
    assert addresses == ["127.0.0.1", "127.0.0.1"]
    assert requests == ["/login", "/report"]


@pytest.mark.parametrize(
    "base",
    [
        "https://localhost:5173",
        "http://remote.invalid:5173",
        "http://[::1]:5173",
        "http://name:password@localhost:5173",
        "http://localhost:5173/api",
        "http://localhost:5173?target=x",
        "http://localhost:5173#fragment",
        "http://localhost:0",
        "http://localhost:65536",
        "ftp://localhost:5173",
    ],
)
def test_invalid_smoke_origin_never_opens_a_connection(monkeypatch, base):
    connect = Mock(side_effect=AssertionError("Unexpected connection"))
    monkeypatch.setattr(socket, "create_connection", connect)
    with pytest.raises(ValueError):
        smoke.loopback_client(base, CookieJar())
    connect.assert_not_called()


@pytest.mark.parametrize(
    "location",
    [
        "http://outside.invalid/report",
        "https://outside.invalid/report",
        "ftp://outside.invalid/file",
        "http://localhost:1/report",
        "/report",
    ],
)
def test_smoke_redirects_are_not_followed(loopback_server, location):
    server, requests = loopback_server
    server.redirect = location
    base = f"http://localhost:{server.server_port}"
    client = smoke.loopback_client(base, CookieJar())
    with pytest.raises(URLError, match="redirects are not allowed"):
        client.open(Request(base + "/redirect", headers={"Origin": base}), timeout=1)
    assert requests == ["/redirect"]


def test_loopback_transport_preserves_auth_errors_and_timeout(
    monkeypatch, loopback_server
):
    server, _ = loopback_server
    base = f"http://localhost:{server.server_port}"
    client = smoke.loopback_client(base, CookieJar())
    with pytest.raises(HTTPError) as rejected:
        client.open(base + "/unauthorized", timeout=1)
    assert rejected.value.code == 401
    rejected.value.close()
    connect = Mock(side_effect=TimeoutError("fixture timeout"))
    monkeypatch.setattr(socket, "create_connection", connect)
    with pytest.raises(URLError) as failed:
        client.open(base + "/report", timeout=0.25)
    assert isinstance(failed.value.reason, TimeoutError)
    assert connect.call_args.args[:2] == (("127.0.0.1", server.server_port), 0.25)
    assert connect.call_count == 1


@pytest.fixture
def replay_session():
    return {
        "live_enabled": False,
    }


@pytest.fixture
def replay_catalog():
    return {
        "datasets": [{
            "id": "rag-synthetic-multichunk-v1",
            "live_config": {"answer_model": "metadata-only"},
            "execution_profiles": {"replay": "a" * 64, "live": "b" * 64},
        }],
    }


@pytest.mark.parametrize("has_live_metadata", [False, True])
def test_free_request_does_not_select_advertised_live_profile(replay_session, replay_catalog, has_live_metadata):
    dataset = replay_catalog["datasets"][0]
    if not has_live_metadata:
        dataset["live_config"] = dataset["execution_profiles"]["live"] = None
    before = copy.deepcopy(replay_catalog)
    assert smoke.replay_selection(replay_session, replay_catalog, dataset["id"]) == {
        "execution_mode": "replay", "execution_profile": "a" * 64,
        "live_config": {}, "confirm_paid_run": False,
    }
    assert replay_catalog == before


@pytest.mark.parametrize("flag", ["live_enabled"])
@pytest.mark.parametrize("value", [True, None, 0, "false"])
def test_free_smoke_rejects_enabled_or_unconfirmed_live_execution(replay_session, replay_catalog, flag, value):
    replay_session[flag] = value
    with pytest.raises(AssertionError):
        smoke.replay_selection(replay_session, replay_catalog, "rag-synthetic-multichunk-v1")


@pytest.mark.parametrize("profile", [None, "", "a" * 63, "z" * 64, 123])
def test_missing_replay_profile_never_falls_back_to_live(replay_session, replay_catalog, profile):
    replay_catalog["datasets"][0]["execution_profiles"]["replay"] = profile
    with pytest.raises(AssertionError):
        smoke.replay_selection(replay_session, replay_catalog, "rag-synthetic-multichunk-v1")


@pytest.fixture
def main_replay(monkeypatch, tmp_path):
    """Exercise the CLI success report with API responses, without a model or server."""
    run_id = "11111111-1111-4111-8111-111111111111"
    report = "/api/v1/ops/evaluations/" + run_id + "/report"
    output = tmp_path / "smoke.json"
    run = {
        "id": run_id, "status": "COMPLETED", "model_api_calls": 0,
        "prefect_flow_run_id": "flow", "evaluation_run_id": "evaluation",
        "execution_spec_sha256": "a" * 64, "execution_profile": "b" * 64,
        "execution_spec": {"generation": None, "dataset": {"case_ids": ["case"]}},
        "comparison": {"case_ids": ["case"], "comparison": "self-replay", "metrics": []},
        "summary": {"caseCount": 6, "statusAccuracy": 1,
                    "referenceCitationRecall": 1, "semanticFaithfulness": None},
        "report_url": report, "detail_url": "/ops/evaluations/" + run_id,
    }
    logged_in, submissions = False, 0
    calls = []

    def open_request(request, **kwargs):
        nonlocal logged_in, submissions
        path = request.selector
        calls.append(path)
        status, value = 200, {}
        if path == "/api/v1/auth/login":
            logged_in = True
            value = {"account": {"role": "ADMIN"}}
        elif path == "/api/v1/auth/logout":
            logged_in = False
            status = 204
        elif path == "/api/v1/ops/session":
            value = {
                "user": {"username": "fixture-admin"},
                "live_enabled": False,
            }
        elif path == "/api/v1/health":
            pass
        elif not logged_in:
            status = 401
        elif path == "/api/v1/ops/evaluation-catalog":
            value = {"datasets": [{"id": "target-coverage-20260907-v1",
                                   "execution_profiles": {"replay": "b" * 64}}]}
        elif request.data:
            payload = json.loads(request.data)
            if not request.has_header("X-csrftoken"):
                status = 403
            elif payload["dataset_id"] == "../../invalid":
                status = 400
            else:
                submissions += 1
                status = 202 if submissions == 1 else 200
                value = {"prefect_flow_run_id": "flow", "execution_spec_sha256": "a" * 64}
        elif path == report:
            value = "<html>" + "x" * 1100 + "</html>"
        else:
            raise AssertionError("Unexpected HTTP path in CLI fixture")
        response = io.BytesIO(value.encode() if isinstance(value, str) else json.dumps(value).encode())
        response.status = status
        response.headers = {"Content-Security-Policy": "sandbox allow-scripts;"}
        return response

    monkeypatch.setattr(smoke, "loopback_client", lambda *args: SimpleNamespace(open=open_request))
    monkeypatch.setattr(smoke, "CookieJar", lambda: [SimpleNamespace(name="govbiz_ops_csrf", value="fixture")])
    monkeypatch.setattr(smoke, "uuid4", lambda: UUID(run_id))
    monkeypatch.setattr(smoke, "wait_for_list_state", Mock(return_value=run))
    runtime = Mock(return_value={"status": "PASS"})
    monkeypatch.setattr(smoke, "verify_runtime", runtime)
    monkeypatch.setenv("CORE_ADMIN_EMAIL", "fixture-admin")
    monkeypatch.setenv("CORE_ADMIN_PASSWORD", "fixture-only")
    monkeypatch.setattr("sys.argv", ["ops_smoke.py", "--output", str(output)])
    return run, output, calls, runtime


@pytest.mark.parametrize("count", [None, False, True, 0.0, "0", -1, 1, 7, "missing"])
def test_cli_never_reports_zero_when_api_call_count_is_unconfirmed(main_replay, count):
    run, output, calls, runtime = main_replay
    if count == "missing":
        run.pop("model_api_calls")
    else:
        run["model_api_calls"] = count
    with pytest.raises(ValueError, match="confirmed zero model API calls"):
        smoke.main()
    assert not output.exists()
    assert run["report_url"] not in calls
    runtime.assert_not_called()


def test_cli_report_requires_actual_integer_zero_from_api(main_replay, capsys):
    run, output, calls, runtime = main_replay
    smoke.main()
    report = json.loads(output.read_text())
    assert report["model_api_calls"] == 0 and type(report["model_api_calls"]) is int
    assert json.loads(capsys.readouterr().out) == report
    assert report["request_id"] == run["id"] and report["core_logout_revokes_ops"] is True
    assert calls.count(run["report_url"]) == 2
    runtime.assert_called_once()


def response(state, **overrides):
    return 200, json.dumps({"results": [{"id": "run", "status": state,
        "error_code": "", "synced_at": "confirmed", "sync_attempted_at": "attempted",
        "status_stale": False, **overrides}]}).encode(), {}


def test_waits_using_list_only(monkeypatch):
    monkeypatch.setattr(smoke.time, "sleep", Mock())
    request = Mock(side_effect=[response("QUEUED"), response("RUNNING"), response("COMPLETED")])
    assert smoke.wait_for_list_state(request, "run")["status"] == "COMPLETED"
    assert request.call_count == 3
    assert all(call.args == ("/api/v1/ops/evaluations?page=1",) for call in request.call_args_list)


@pytest.mark.parametrize("state", ["FAILED", "CRASHED", "CANCELLED", "RESULT_ERROR"])
def test_unexpected_terminal_state_fails(state):
    with pytest.raises(RuntimeError, match="Unexpected evaluation state"):
        smoke.wait_for_list_state(Mock(return_value=response(state)), "run")


def test_failure_fixture_is_observed_without_detail():
    assert smoke.wait_for_list_state(Mock(return_value=response("FAILED")), "run", "FAILED")["status"] == "FAILED"


@pytest.mark.parametrize("overrides", [{"synced_at": None}, {"sync_attempted_at": None}, {"status_stale": True}])
def test_unconfirmed_or_stale_completion_does_not_pass(overrides):
    with pytest.raises(AssertionError):
        smoke.wait_for_list_state(Mock(return_value=response("COMPLETED", **overrides)), "run")


def test_unavailable_api_and_timeout_fail(monkeypatch):
    with pytest.raises(AssertionError):
        smoke.wait_for_list_state(Mock(return_value=(503, b"{}", {})), "run")
    monkeypatch.setattr(smoke.time, "monotonic", Mock(side_effect=[0, 361]))
    with pytest.raises(RuntimeError, match="synchronization timed out"):
        smoke.wait_for_list_state(Mock(return_value=response("RUNNING")), "run")


def test_runtime_verification_requires_all_checks_and_correlated_result():
    result = {"status": "PASS", "storage_transport": "filesystem", "checks": {key: "PASS" for key in
              ("evidence", "results_directory", "prefect_deployment", "result_artifact")},
              "result_artifact_verified": True, "evaluation_executed": False}
    request = Mock(return_value=(200, json.dumps(result).encode(), {}))
    assert smoke.verify_runtime(request, "fixture-run") == result
    request.assert_called_once_with("/api/v1/ops/runtime?run_id=fixture-run")
    invalid = [
        {**result, "status": "FAIL"},
        {**result, "checks": {**result["checks"], "result_artifact": "NOT_CHECKED"}},
        {**result, "checks": {}},
        {**result, "result_artifact_verified": False},
        {**result, "evaluation_executed": True},
    ]
    for payload in invalid:
        with pytest.raises(AssertionError):
            smoke.verify_runtime(Mock(return_value=(200, json.dumps(payload).encode(), {})), "fixture-run")
    with pytest.raises(AssertionError):
        smoke.verify_runtime(Mock(return_value=(503, json.dumps(result).encode(), {})), "fixture-run")


def test_http_runtime_verification_rejects_filesystem_shortcut():
    result = {"status": "PASS", "storage_transport": "filesystem",
              "checks": {key: "PASS" for key in
              ("evidence", "results_directory", "prefect_deployment", "result_artifact")},
              "result_artifact_verified": True, "evaluation_executed": False}
    with pytest.raises(AssertionError):
        smoke.verify_runtime(Mock(return_value=(200, json.dumps(result).encode(), {})), "run", "http")
    result["storage_transport"] = "http"
    assert smoke.verify_runtime(Mock(return_value=(200, json.dumps(result).encode(), {})), "run", "http") == result
