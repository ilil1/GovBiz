"""Exercise the Prefect scheduler and automations without a runner or model."""

import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Queue
from threading import Thread
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from govbiz_evaluation_contracts.execution_webhook import PATH, notification_token
from pipelines import serve
from prefect import get_client
from prefect.settings import PREFECT_API_URL, temporary_settings
from prefect.states import Completed, Failed, Running


def check_daily_schedule(url, deployment):
    """Allow the scheduler to run first, then replay the Ops materialization request."""
    start = (datetime.now(ZoneInfo("Asia/Seoul")) + timedelta(days=1)).replace(
        hour=9, minute=0, second=0, microsecond=0
    )
    plan_id = str(uuid4())
    plan = {
        "slug": "govbiz-t6-" + plan_id,
        "parameters": {"schedule_id": plan_id},
        "schedule": {
            "rrule": f"DTSTART:{start:%Y%m%dT%H%M%S}\nRRULE:FREQ=DAILY;COUNT=3",
            "timezone": "Asia/Seoul",
        },
        "active": True,
    }
    with httpx.Client(base_url=url, timeout=10) as http:
        path = f"/deployments/{deployment}"
        http.post(path + "/schedules", json=[plan]).raise_for_status()

        def scheduled_runs():
            response = http.post(
                "/flow_runs/filter", json={"deployments": {"id": {"any_": [str(deployment)]}}}
            )
            return [run for run in response.raise_for_status().json() if run["auto_scheduled"]]

        deadline = time.monotonic() + 30
        while len(runs := scheduled_runs()) < 3 and time.monotonic() < deadline:
            time.sleep(0.3)
        assert len(runs) == 3
        assert {datetime.fromisoformat(run["expected_start_time"]) for run in runs} == {
            start + timedelta(days=i) for i in range(3)
        }
        assert all(
            run["parameters"] == plan["parameters"]
            and run["created_by"]["display_value"] == plan["slug"]
            and run["state_type"] == "SCHEDULED"
            for run in runs
        )
        request = {
            "start_time": (start - timedelta(days=1)).isoformat(),
            "end_time": (start + timedelta(days=60)).isoformat(),
            "min_runs": 31,
            "max_runs": 31,
        }
        http.post(path + "/schedule", json=request).raise_for_status()
        assert sorted(run["id"] for run in scheduled_runs()) == sorted(run["id"] for run in runs)


def test_prefect_notifies_only_registered_evaluations(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        unused_tcp_port = sock.getsockname()[1]
    received = Queue()
    key = "offline-notification-test-only-" + "k" * 32

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            received.put((self.path, self.headers.get("Authorization"), json.loads(raw)))
            self.send_response(204)
            self.end_headers()

    url = f"http://127.0.0.1:{unused_tcp_port}/api"
    with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as receiver:
        ops = f"http://127.0.0.1:{receiver.server_port}"
        thread = Thread(target=receiver.serve_forever, daemon=True)
        thread.start()
        server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "--factory",
                "prefect.server.api.server:create_app",
                "--host",
                "127.0.0.1",
                "--port",
                str(unused_tcp_port),
            ],
            env={
                "PATH": os.environ["PATH"],
                "HOME": str(tmp_path),
                "PREFECT_HOME": str(tmp_path),
                "PREFECT_SERVER_ANALYTICS_ENABLED": "false",
                "PREFECT_SERVER_SERVICES_SCHEDULER_ENABLED": "true",
                "PREFECT_SERVER_SERVICES_SCHEDULER_LOOP_SECONDS": "1",
                "PREFECT_SERVER_SERVICES_LATE_RUNS_ENABLED": "false",
                "PREFECT_API_BLOCKS_REGISTER_ON_START": "false",
                "PREFECT_SERVER_UI_ENABLED": "false",
            },
        )
        try:
            deadline = time.monotonic() + 90
            with httpx.Client() as http:
                while server.poll() is None and time.monotonic() < deadline:
                    try:
                        if http.get(url + "/health").is_success:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(0.3)
                else:
                    raise AssertionError("Local Prefect server did not start")
            with (
                temporary_settings(updates={PREFECT_API_URL: url}),
                get_client(sync_client=True) as client,
            ):
                serve.configure_status_webhook(enabled=True, ops_url=ops, shared_key=key)
                serve.configure_status_webhook(enabled=False)
                (paused,) = client.read_automations_by_name(serve.AUTOMATION_NAME)
                assert not paused.enabled
                serve.configure_status_webhook(enabled=True, ops_url=ops, shared_key=key)
                (active,) = client.read_automations_by_name(serve.AUTOMATION_NAME)
                assert active.id == paused.id and active.enabled
                flow = client.create_flow_from_name("test-evaluation")
                for name, final in (
                    ("unrelated", Completed()),
                    (serve.MANUAL, Completed()),
                    (serve.SCHEDULED, Failed()),
                ):
                    deployment = client.create_deployment(flow_id=flow, name=name)
                    if name == serve.SCHEDULED:
                        check_daily_schedule(url, deployment)
                    run = client.create_flow_run_from_deployment(deployment)
                    for state in (Running(), final):
                        client.set_flow_run_state(run.id, state, force=True)
                        if name != "unrelated":
                            assert received.get(timeout=30) == (
                                PATH,
                                "Bearer " + notification_token(key),
                                {"execution_id": str(run.id)},
                            )
        finally:
            server.terminate()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
            receiver.shutdown()
            thread.join()
