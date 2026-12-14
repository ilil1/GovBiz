"""Read-only deployment diagnostics; never starts an evaluation or repairs files."""

from hashlib import sha256

from django.conf import settings
from django.db import DatabaseError

from . import orchestration
from .artifact_store import ResultsUnavailable, check_results, read_evidence
from .catalog import DATASETS
from .execution_contract import ExecutionUnavailable
from .execution_spec import read_release


def check_evidence():
    pinned = read_release()["datasets"]
    if set(pinned) != set(DATASETS):
        return False
    for dataset_id, dataset in DATASETS.items():
        expected = pinned[dataset_id]
        if (
            expected["fixture_sha256"] != dataset["fixture_sha256"]
            or expected["case_ids"] != dataset["case_ids"]
            or set(expected["captures"]) != {item["id"] for item in dataset["captures"]}
        ):
            return False
        files = [(dataset["fixture"], expected["fixture_sha256"])]
        files.extend(
            (item["path"], expected["captures"][item["id"]]) for item in dataset["captures"]
        )
        for name, fingerprint in files:
            if sha256(read_evidence(name)).hexdigest() != fingerprint:
                return False
    return True


def inspect_runtime(run_id=None):
    checks = {}
    try:
        checks["evidence"] = "PASS" if check_evidence() else "FAIL"
    except (OSError, ValueError, KeyError, TypeError, ResultsUnavailable):
        checks["evidence"] = "FAIL"
    checks["results_directory"] = "PASS" if check_results() else "FAIL"
    try:
        orchestration.executions.check_connection()
        checks["prefect_deployment"] = "PASS"
    except ExecutionUnavailable:
        checks["prefect_deployment"] = "FAIL"
    checks["result_artifact"] = "NOT_CHECKED"
    if run_id is not None:
        from .models import EvaluationRun
        from .services import read_result

        try:
            run = EvaluationRun.objects.get(pk=run_id)
            if run.status != "COMPLETED":
                raise ResultsUnavailable
            read_result(run)
            checks["result_artifact"] = "PASS"
        except (EvaluationRun.DoesNotExist, DatabaseError, ResultsUnavailable):
            checks["result_artifact"] = "FAIL"
    return {
        "scope": "deployment_configuration",
        "storage_transport": "http" if settings.LLMOPS_ARTIFACT_URL else "filesystem",
        "status": "FAIL" if "FAIL" in checks.values() else "PASS",
        "checks": checks,
        "evaluation_executed": False,
        "runner_liveness_verified": False,
        "shared_volume_identity_verified": False,
        "result_artifact_verified": checks["result_artifact"] == "PASS",
    }
