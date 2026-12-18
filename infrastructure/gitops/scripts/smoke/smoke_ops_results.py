"""Check persisted results and rollback in the disposable Ops database."""

import hashlib
import json
import re
from http.cookiejar import CookieJar
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener
from uuid import UUID

from infrastructure.gitops.scripts.local import fork_web
from infrastructure.gitops.scripts.smoke.smoke_ops_bridge import execute

BASE = "http://localhost:5173"


def response(client, target, *, allow_error=False):
    try:
        result = client.open(target, timeout=15)
    except HTTPError as error:
        if not allow_error:
            error.close()
            raise
        result = error
    with result:
        return result.status, result.headers, result.read()


def authenticated_client(password):
    client = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
    status, _, raw = response(
        client,
        Request(
            BASE + "/api/v1/auth/login",
            data=json.dumps(
                {
                    "email": "admin@govbiz.local",
                    "password": password,
                    "rememberMe": False,
                }
            ).encode(),
            headers={"Origin": BASE, "Content-Type": "application/json"},
        ),
    )
    assert status == 200 and json.loads(raw)["account"]["role"] == "ADMIN"
    return client


def completed_run(client, run_id):
    status, _, raw = response(client, BASE + "/api/v1/ops/evaluations")
    assert status == 200
    matches = [item for item in json.loads(raw)["results"] if item["id"] == run_id]
    assert len(matches) == 1
    run = matches[0]
    assert run["status"] == "COMPLETED" and not run["status_stale"]
    return run


def report_hash(client, run):
    if run.get("comparison"):
        from govbiz_evaluation_contracts.artifact_files import comparison_bytes

        route = BASE + "/api/v1/ops/evaluations/" + str(UUID(run["id"]))
        status, headers, raw = response(client, route)
        assert status == 200 and "no-store" in headers.get("Cache-Control", "")
        detail = json.loads(raw)
        assert detail["id"] == run["id"] and detail["comparison"] == run["comparison"]
        assert detail["comparison"]["schema_version"] == 2
        assert response(client, route + "/report", allow_error=True)[0] == 410
        return hashlib.sha256(comparison_bytes(detail["comparison"])).hexdigest()
    status, headers, raw = response(client, BASE + run["report_url"])
    assert status == 200 and len(raw) > 1000
    assert "sandbox allow-scripts;" in headers["Content-Security-Policy"]
    return hashlib.sha256(raw).hexdigest()


def read_completed_report(password, run_id):
    client = authenticated_client(password)
    return report_hash(client, completed_run(client, run_id))


def check_access(password, expected_run, expected_hash):
    client = authenticated_client(password)
    run = completed_run(client, expected_run["id"])
    assert {key: run[key] for key in expected_run} == expected_run
    for path in ("/api/v1/health", "/api/v1/health/ready"):
        status, _, raw = response(client, "http://127.0.0.1:18001" + path)
        assert status == 200 and json.loads(raw)["status"] == "UP"
    status, _, raw = response(
        client,
        BASE + "/api/v1/ops/runtime?run_id=" + expected_run["id"],
        allow_error=True,
    )
    diagnostics = json.loads(raw)
    assert status == 200
    assert diagnostics["storage_transport"] == "database"
    assert diagnostics["status"] == "PASS"
    assert diagnostics["checks"] == {
        key: "PASS"
        for key in (
            "evidence",
            "results_directory",
            "prefect_deployment",
            "result_artifact",
        )
    }
    assert report_hash(client, run) == expected_hash
    return {
        "report_http_status": 410 if run.get("comparison") else 200,
        "runtime_http_status": status,
        "checks": diagnostics["checks"],
        "probes": "PASS",
        "completed_record_preserved": True,
    }


def require_disposable(nk, compose, env, project):
    if not re.fullmatch(r"govbiz-bridge-smoke-[a-f0-9]{10}", project):
        raise ValueError("Artifact faults require the generated disposable project")
    if nk[nk.index("--context") + 1] != "kind-" + project:
        raise ValueError("Artifact faults require the matching disposable cluster")
    runner = execute(compose + ["ps", "-q", "evaluation-runner"], env=env).strip()
    owner = execute(
        [
            "docker",
            "inspect",
            "--format",
            '{{index .Config.Labels "com.docker.compose.project"}}',
            runner,
        ]
    ).strip()
    if owner != project:
        raise ValueError("Artifact faults require the matching disposable runner")


def verify_database(nk, compose, env, password, expected_run, expected_hash, report):
    """Exercise missing and corrupted results without committing any fixture change."""
    require_disposable(nk, compose, env, report["compose_project"])
    evidence = report["artifact_recovery"] = {"status": "FAIL", "scenarios": {}}
    report["evaluation_phase"] = "database_artifact_recovery"
    program = """
import os,json,sys,hashlib,django
from uuid import UUID
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()
from django.db import transaction
from apps.evaluations.models import EvaluationArtifact, EvaluationRun
from apps.evaluations.artifact_store import ResultsUnavailable
from apps.evaluations.services import read_result
from govbiz_evaluation_contracts.artifact_files import comparison_bytes
value = json.load(sys.stdin)
run_id = UUID(value["id"])
for fault in ("missing", "corrupt"):
    with transaction.atomic():
        run = EvaluationRun.objects.select_for_update().get(pk=run_id)
        assert hashlib.sha256(comparison_bytes(read_result(run)[3])).hexdigest() == value["sha256"]
        row = EvaluationArtifact.objects.select_for_update().get(run_id=run_id, name="evaluation/manifest.json")
        if fault == "missing":
            row.name = "held-manifest.json"
            row.save(update_fields=["name"])
        else:
            row.content = bytes(row.content)[:-1] + b"!"
            row.save(update_fields=["content"])
        try:
            read_result(run)
        except ResultsUnavailable:
            transaction.set_rollback(True)
        else:
            raise AssertionError("Invalid manifest accepted")
    assert hashlib.sha256(comparison_bytes(read_result(EvaluationRun.objects.get(pk=run_id))[3])).hexdigest() == value["sha256"]
print(json.dumps({"missing": "rejected", "corrupt": "rejected", "rollback": "verified"}))
"""
    proof = json.loads(execute(
        nk + ["exec", "-i", "deployment/ops-service", "-c", "ops-service", "--", "python", "-c", program],
        data=json.dumps({"id": expected_run["id"], "sha256": expected_hash}),
    ))
    assert proof == {"missing": "rejected", "corrupt": "rejected", "rollback": "verified"}
    evidence["scenarios"]["database"] = proof
    with fork_web.forwards(nk):
        evidence["recovery"] = check_access(password, expected_run, expected_hash)
    evidence["status"] = "PASS"
