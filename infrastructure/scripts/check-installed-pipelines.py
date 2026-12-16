"""Exercise installed worker packages from outside the repository, without model calls."""

import importlib.abc
import json
import os
import sys
import tempfile
from pathlib import Path


class RejectServiceImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] in {"app", "apps", "django"}:
            raise AssertionError("Worker imported a backend service: " + fullname)
        return None


def main():
    sys.meta_path.insert(0, RejectServiceImports())
    from govbiz_evaluation_contracts.artifact_files import comparison_bytes
    from govbiz_evaluation_contracts.execution_spec import build_release, read_release
    from govbiz_evaluation_contracts.managed_materials import build_snapshot, materialize
    from govbiz_evaluation_contracts import resources

    from pipelines import serve
    from pipelines.orchestration import tasks

    actual = build_release()
    if actual != read_release():
        raise ValueError("Installed code or resources differ from the accepted release")
    inputs = Path(resources.__file__).parent / "_inputs"
    if list(inputs.rglob("*.json")):
        raise ValueError("Evaluation data must not be shipped in the runner")
    # The source of this example is the test harness, never the installed package.
    sample = Path(__file__).resolve().parents[2] / "llm-evaluation-pipelines/tests/fixtures/managed-answer.json"
    snapshot = build_snapshot(json.loads(sample.read_bytes()), "managed-" + "1" * 32 + "-v1")
    with tempfile.TemporaryDirectory(prefix="govbiz-installed-report-") as temporary:
        root = materialize(snapshot, temporary)
        current = tasks.prepare.fn(
            str(root / snapshot["catalog"]["fixture"]),
            str(root / snapshot["catalog"]["captures"][0]["path"]),
        )
        assert current["summary"]["completed"]
        report = json.loads(comparison_bytes(tasks.compare.fn(current, current)))
        assert report["evaluation_run_id"] == report["reference_run_id"] == current["run_id"]
        assert [case["case_id"] for case in report["cases"]] == current["frame"].case_id.tolist()
        assert report["comparison"] == "self-replay"
        assert report["metrics"] and all(item["delta"] in (0, None) for item in report["metrics"])
    # Build the real Prefect definition, stopping before it is registered with the server.
    registration = {}

    def capture_serve(*deployments, **options):
        registration["deployments"] = deployments
        registration["serve_options"] = options

    serve.serve_deployments = capture_serve
    serve.main()
    deployment, scheduled = registration["deployments"]
    deployment_path = f"{deployment.flow_name}/{deployment.name}"
    assert deployment_path == "govbiz-ops-evidence-evaluation/answer-evaluation"
    assert deployment.entrypoint == "pipelines.orchestration.flows.evaluate_saved_capture"
    assert scheduled.flow_name == "govbiz-scheduled-answer-evaluation"
    assert scheduled.name == "scheduled-answer-evaluation"
    assert scheduled.entrypoint == "pipelines.orchestration.flows.evaluate_scheduled_answer"
    assert registration["serve_options"] == {"limit": 1}
    assert not any(name.split(".", 1)[0] in {"app", "apps", "django"} for name in sys.modules)
    print(
        json.dumps(
            {
                "status": "PASS",
                "installed_release_verified": True,
                "cases": len(current["frame"]),
                "comparison_verified": True,
                "model_api_calls": 0,
                "deployment": deployment_path,
            }
        )
    )


if __name__ == "__main__":
    os.environ["DO_NOT_TRACK"] = "1"
    main()
