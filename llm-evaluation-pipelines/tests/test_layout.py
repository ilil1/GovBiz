"""평가 계산의 독립 실행과 공고 답변 평가 Deployment 등록 계약을 검증한다."""

from importlib.metadata import distributions
from importlib.util import find_spec
from pathlib import Path
import subprocess
import sys
import sysconfig

import pytest


ROOT = Path(__file__).resolve().parents[2]


def test_default_pytest_discovers_shared_engine_and_orchestration_tests(tmp_path, monkeypatch):
    project = ROOT / "llm-evaluation-pipelines"
    (tmp_path / "pyproject.toml").write_bytes((project / "pyproject.toml").read_bytes())
    # 실제 평가 모듈을 불러오지 않고 기본 수집 범위만 확인한다.
    paths = ("tests/test_shared.py", "engine/tests/test_engine.py", "orchestration/tests/test_orchestration.py")
    for name in (*paths, "test_outside.py"):
        sample = tmp_path / name
        sample.parent.mkdir(parents=True, exist_ok=True)
        sample.write_text("def test_discovery(): pass\n", encoding="utf-8")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    result = subprocess.run(
        [sys.executable, "-I", "-m", "pytest", "--collect-only", "-q"],
        cwd=tmp_path, capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert all(name in result.stdout for name in paths), result.stdout
    assert "test_outside.py" not in result.stdout


@pytest.mark.parametrize("module", ["reporting"])
def test_reporting_runs_without_prefect_or_pipelines(module, tmp_path):
    script = r'''
import importlib.abc
from pathlib import Path
import sys

module = sys.argv[1]
evidence = Path(sys.argv[2])

class RejectOrchestration(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] in {"prefect", "pipelines", "app", "apps"}:
            raise AssertionError("Evaluation imported orchestration: " + fullname)
        return None

sys.meta_path.insert(0, RejectOrchestration())
reporting = importlib.import_module("support_program_evidence.reports." + module)
if module == "reporting":
    result = reporting.load_results(
        evidence / "target-coverage-fixture.json",
        evidence / "runs/target-coverage-20260907-v1/capture.json",
    )
    frame = result["frame"]
    assert len(frame) == 6
    assert set(frame.columns) == {
        "case_id", "outcome", "status_match", "citation_recall", "semantic_faithfulness", "semantic_answer_relevancy",
        "failed", "missing", "elapsed_ms", "input_tokens", "output_tokens",
    }
    # Historical captures have no AI judge verdict; they must remain unmeasured.
    assert frame["semantic_faithfulness"].isna().all()
    assert frame["semantic_answer_relevancy"].isna().all()
    assert result["summary"]["semanticFaithfulness"] is None
    assert result["summary"]["completed"] is True
assert not any(name.split(".", 1)[0] in {"prefect", "pipelines", "app", "apps"} for name in sys.modules)
'''
    completed = subprocess.run(
        [sys.executable, "-I", "-c", script, module, str(ROOT / "evaluation/answer-history")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.parametrize("registration_error", [False, True])
def test_entrypoint_serves_answer_evaluation_with_one_run(monkeypatch, caplog, registration_error):
    from pipelines import serve
    from pipelines.orchestration.flows import evaluate_saved_capture, evaluate_scheduled_answer

    assert serve.evaluate_saved_capture is evaluate_saved_capture
    assert evaluate_saved_capture.name == "govbiz-ops-evidence-evaluation"
    notifications = []

    def configure(**kwargs):
        notifications.append(kwargs)
        if registration_error:
            raise RuntimeError("private-webhook-details")

    monkeypatch.setenv("LLMOPS_EXECUTION_WEBHOOK_ENABLED", "true")
    monkeypatch.setenv("LLMOPS_OPS_API_URL", "http://ops-service:8000")
    monkeypatch.setenv("LLMOPS_BUDGET_TOKEN", "k" * 32)
    monkeypatch.setattr(serve, "configure_status_webhook", configure)
    registrations = []
    monkeypatch.setattr(evaluate_saved_capture, "to_deployment", lambda **options: ("evaluation", options))
    monkeypatch.setattr(evaluate_scheduled_answer, "to_deployment", lambda **options: ("scheduled", options))
    monkeypatch.setattr(serve, "serve_deployments", lambda *deployments, **options: registrations.append((deployments, options)))

    (installed,) = distributions(name="govbiz-orchestration", path=[sysconfig.get_path("purelib")])
    (command,) = installed.entry_points.select(group="console_scripts")
    assert command.name == "govbiz-orchestration"
    main = command.load()
    assert main is serve.main
    main()
    assert notifications == [
        {"enabled": True, "ops_url": "http://ops-service:8000", "shared_key": "k" * 32}
    ]
    assert "private-webhook-details" not in caplog.text
    assert ("상태 알림 등록 실패" in caplog.text) == registration_error

    from prefect.types.entrypoint import EntrypointType
    assert registrations == [((
        ("evaluation", {"name": "answer-evaluation", "entrypoint_type": EntrypointType.MODULE_PATH}),
        ("scheduled", {"name": "scheduled-answer-evaluation", "entrypoint_type": EntrypointType.MODULE_PATH}),
    ), {"limit": 1})]


@pytest.mark.parametrize(
    "filename,function,name",
    [
        ("flows.py", "evaluate_saved_capture", "govbiz-ops-evidence-evaluation"),
        ("flows.py", "evaluate_scheduled_answer", "govbiz-scheduled-answer-evaluation"),
        ("capture.py", "evaluate_capture", "govbiz-evidence-capture-evaluation"),
    ],
)
def test_prefect_loads_installed_module_entrypoint_in_fresh_process(
    filename, function, name, tmp_path
):
    # The deployment resolves its installed module in every fresh process.
    entrypoint = "pipelines.orchestration." + filename.removesuffix(".py") + "." + function
    completed = subprocess.run(
        [
            sys.executable, "-I", "-c",
            "import sys; from prefect.flows import load_flow_from_entrypoint; "
            "flow = load_flow_from_entrypoint(sys.argv[1], use_placeholder_flow=False); "
            "assert flow.name == sys.argv[2]",
            entrypoint, name,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_capture_command_keeps_cli_entrypoint(tmp_path):
    completed = subprocess.run(
        [sys.executable, "-I", "-m", "pipelines.orchestration.capture", "--help"],
        cwd=tmp_path, capture_output=True, text=True, timeout=60, check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "--fixture" in completed.stdout


def test_installed_package_omits_previous_pipeline_import_path(tmp_path):
    completed = subprocess.run(
        [
            sys.executable, "-I", "-c",
            'import importlib.util; assert importlib.util.find_spec("pipelines.evaluation") is None; '
            'assert importlib.util.find_spec("pipelines.flows") is None; '
            'assert importlib.util.find_spec("pipelines.orchestration.flows") is not None; '
            'assert importlib.util.find_spec("pipelines.orchestration.tests") is None',
        ],
        cwd=tmp_path, capture_output=True, text=True, timeout=60, check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_installed_evaluation_package_omits_flat_compatibility_modules(tmp_path):
    completed = subprocess.run(
        [
            sys.executable, "-I", "-c",
            "import importlib.util; "
            "names = ('evaluate', 'reporting', "
            "'budget_client', 'embedding_budget', 'rag_budget', 'preparation'); "
            "assert all(importlib.util.find_spec('support_program_evidence.' + n) is None for n in names)",
        ],
        cwd=tmp_path, capture_output=True, text=True, timeout=60, check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_installed_evaluation_package_uses_the_current_name(tmp_path):
    completed = subprocess.run(
        [
            sys.executable, "-I", "-c",
            'import importlib.util; '
            'assert importlib.util.find_spec("govbiz_evaluation") is None; '
            'assert importlib.util.find_spec("support_program_evidence.evaluators.evaluate") is not None; '
            'assert importlib.util.find_spec("support_program_evidence.setup") is None; '
            'assert importlib.util.find_spec("support_program_evidence.tests") is None',
        ],
        cwd=tmp_path, capture_output=True, text=True, timeout=60, check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_engine_installs_shared_evaluators_and_prompt_comparison():
    for judge in ("faithfulness", "answer_relevancy"):
        assert find_spec(f"support_program_evidence.evaluators.{judge}") is not None
    for module in ("question_generation", "pair_judge"):
        assert find_spec(f"support_program_evidence.prompt_comparison.{module}") is not None
        assert find_spec(f"support_program_evidence.evaluators.{module}") is None
    for client in ("artifact_client", "budget_client", "openai_client"):
        assert find_spec(f"support_program_evidence.integrations.{client}") is not None
    for module in ("faithfulness", "answer_relevancy", "rag_budget", "embedding_budget", "journal"):
        assert find_spec(f"support_program_evidence.integrations.{module}") is None
