"""Read verified storage Pods over private, temporary loopback forwards."""

import base64
import hashlib
import json
import re
import subprocess
import tempfile
import time
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from infrastructure.gitops.scripts.release import evaluation_release as release
from infrastructure.gitops.scripts.local import network_status
from infrastructure.backup.scripts import ops_volume_restore_probe as probe

FILES = (
    "request.json",
    "evaluation/manifest.json",
    "evaluation/comparison.json",
    "evaluation/report.html",
)


def require_pod(kube, expected):
    pod = release.pvc_restore.run(
        kube
        + [
            "--request-timeout=15s",
            "-n",
            release.NAMESPACE,
            "get",
            "pod",
            expected["name"],
            "-o",
            "json",
        ]
    )
    meta = pod["metadata"]
    containers = {
        row["name"]: {
            key: row[key] for key in ("imageID", "containerID", "restartCount")
        }
        for field in ("containerStatuses", "initContainerStatuses")
        for row in pod.get("status", {}).get(field, [])
    }
    if (
        meta.get("uid") != expected["uid"]
        or meta.get("name") != expected["name"]
        or meta.get("namespace") != release.NAMESPACE
        or not network_status.pod_ready(pod)
        or release.digest(release.encoded(pod["spec"])) != expected["specSha256"]
        or containers != expected["containers"]
    ):
        raise ValueError("Storage HTTP target changed or is no longer ready")


@contextmanager
def forward(kube, expected, remote):
    """Use kubectl's allocated port, never an existing listener or a Service selector."""
    if remote != 4200 or not re.fullmatch(
        r"[a-z0-9][a-z0-9.-]{0,252}", expected["name"]
    ):
        raise ValueError("Invalid storage forward target")
    require_pod(kube, expected)
    process = None
    with tempfile.TemporaryFile(mode="w+t") as log:
        try:
            process = subprocess.Popen(
                [str(p) for p in kube]
                + [
                    "-n",
                    release.NAMESPACE,
                    "port-forward",
                    "--address=127.0.0.1",
                    "pod/" + expected["name"],
                    f"0:{remote}",
                ],
                stdout=log,
                stderr=log,
            )
            deadline = time.monotonic() + 20
            while True:
                if process.poll() is not None:
                    raise ValueError("Storage forward exited before readiness")
                log.seek(0)
                ports = re.findall(
                    rf"^Forwarding from 127\.0\.0\.1:(\d+) -> {remote}$",
                    log.read(4096),
                    re.MULTILINE,
                )
                if len(ports) == 1 and 1024 <= int(ports[0]) <= 65535:
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError("Storage forward readiness timed out")
                time.sleep(0.1)
            require_pod(kube, expected)
            yield int(ports[0]), process
            if process.poll() is not None:
                raise ValueError("Storage forward stopped during verification")
            require_pod(kube, expected)
        finally:
            if process is not None:
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def response(port, path, *, limit=8 * 1024 * 1024):
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    if (
        type(port) is not int
        or not 1024 <= port <= 65535
        or not path.startswith("/api/")
        or any(c in path for c in ("\r", "\n", "\\", "#"))
    ):
        raise ValueError("Invalid storage HTTP route")
    request = Request(
        f"http://127.0.0.1:{port}" + path,
        method="GET",
    )
    deadline = time.monotonic() + 10
    try:
        incoming = build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=3)
    except HTTPError as error:
        incoming = error
    with incoming:
        chunks, size = [], 0
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError("Storage response deadline exceeded")
            chunk = incoming.read1(min(65536, limit + 1 - size))
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                raise ValueError("Storage response exceeds its limit")
            chunks.append(chunk)
        raw = b"".join(chunks)
        if incoming.headers.get("Content-Length") is not None and incoming.headers[
            "Content-Length"
        ] != str(size):
            raise ValueError("Storage response length differs")
        return incoming.status, incoming.headers, raw


def verify(kube, pods, expected, entries, *, database_markers=None, allow_empty_database=False):
    """Verify filesystem artifacts, DB-bound markers and completed Prefect history."""
    probe.expected_runs(expected, allow_empty=allow_empty_database)
    database_markers = database_markers or {}
    database_runs = {request for request, row in expected.items() if row.get("result_store") == "database"}
    if not isinstance(database_markers, dict) or set(database_markers) != database_runs:
        raise ValueError("Missing or unexpected database request markers")
    for request in database_runs:
        raw = database_markers[request]
        digest = expected[request].get("request_sha256", "")
        if (not isinstance(raw, bytes) or not 0 < len(raw) <= 8 * 1024 * 1024
                or not re.fullmatch(r"[a-f0-9]{64}", digest)
                or hashlib.sha256(raw).hexdigest() != digest):
            raise ValueError("Database request marker differs from verified evidence")
        marker = json.loads(raw)
        if not isinstance(marker, dict) or marker.get("request_id") != request:
            raise ValueError("Database request marker identity differs")
    files = {}
    legacy_reports = 0
    for request, row in expected.items():
        store = row.get("result_store", "filesystem-html")
        if store == "database":
            continue
        names = FILES[:3] if store == "filesystem-json" else FILES
        legacy_reports += store == "filesystem-html"
        for name in names:
            file = entries[request + "/" + name]
            if (
                file["kind"] != "file"
                or not 0 < file["size"] <= 8 * 1024 * 1024
                or not re.fullmatch(r"[a-f0-9]{64}", file["sha256"])
            ):
                raise ValueError("Completed artifact is missing or exceeds its limit")
            expected_hash = {
                "evaluation/report.html": row.get("report_sha256"),
                "evaluation/manifest.json": row.get("manifest_sha256") if store == "filesystem-json" else None,
                "evaluation/comparison.json": row.get("comparison_sha256") if store == "filesystem-json" else None,
            }.get(name)
            if expected_hash is not None and file["sha256"] != expected_hash:
                raise ValueError("Completed artifact differs from authenticated evidence")
            files[request + "/" + name] = file
    deadline = time.monotonic() + 120

    def read(port, process, path):
        if time.monotonic() >= deadline or process.poll() is not None:
            raise ValueError("Prefect HTTP session expired or stopped")
        status, _, raw = response(port, path)
        return status, raw

    local = probe.prefect_runs(expected)
    with forward(kube, pods["prefect"], 4200) as (port, process):

        def prefect(path):
            status, raw = read(port, process, "/api" + path)
            if status != 200:
                raise ValueError("Prefect HTTP retrieval failed")
            return json.loads(raw)

        if prefect("/health") is not True:
            raise ValueError("Prefect health response differs")
        for request, row in local.items():
            flow = probe.completed_prefect_execution(prefect, request, row["flow_id"])
            marker_raw = (
                database_markers[request]
                if row.get("result_store") == "database"
                else base64.b64decode(entries[request + "/request.json"]["data"], validate=True)
            )
            marker = json.loads(marker_raw)
            if any(
                flow["parameters"].get(key) != marker.get(key)
                for key in (
                    "request_id",
                    "dataset_id",
                    "execution_mode",
                    "execution_spec",
                    "execution_spec_sha256",
                )
            ):
                raise ValueError("Prefect completed execution differs from the archive")
    return {
        "status": "VERIFIED",
        "scope": "pod_loopback_port_forward",
        "matchedReports": legacy_reports,
        "matchedEvaluations": len(expected),
        "matchedDatabaseEvaluations": len(database_runs),
        "matchedArtifacts": len(files),
        "matchedPrefectExecutions": len(local),
        "sharedReviewCopies": len(expected) - len(local),
        "prefectHealthVerified": True,
        "forwardsClosed": True,
        "modelApiCalls": 0,
    }
