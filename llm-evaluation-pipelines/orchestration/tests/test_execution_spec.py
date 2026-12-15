"""전송된 해시 문자열이 아닌 실행 파일 변경을 감지하며 유료 경로는 호출하지 않는다."""

import json
import shutil
from types import SimpleNamespace
from pathlib import Path
from govbiz_evaluation_contracts.resources import source_path
from uuid import uuid4

import pytest

from pipelines.orchestration import flows as ops_flow
from govbiz_evaluation_contracts.execution_spec import (
    AI, OPS, EVIDENCE, PIPELINES, ExecutionSpecMismatch, build_release, digest, make_spec, read_release, verify_spec,
)
from govbiz_evaluation_contracts.catalog import live_config


@pytest.fixture
def runner(monkeypatch, tmp_path):
    release = read_release()
    root = tmp_path / "image"
    names = {name for group in ("generation", "evaluation", "pipeline")
             for name in release[group]["files"]}
    names.add(OPS + "capture_catalog.json")
    catalog = json.loads(source_path(OPS + "capture_catalog.json").read_text())
    for dataset in catalog:
        names.add(EVIDENCE + dataset["fixture"])
        names.update(EVIDENCE + capture["path"] for capture in dataset["captures"])
    for name in names:
        source_root = Path(__file__).resolve().parents[3]
        destination = root / source_path(name, source_root).relative_to(source_root)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_path(name, source_root), destination)
    monkeypatch.setattr(ops_flow, "ROOT", root)
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path / "results"))
    monkeypatch.setenv("LLMOPS_LIVE_ENABLED", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "unused-test-key")
    monkeypatch.setattr(ops_flow.evaluate, "execute", lambda *a, **k: pytest.fail("No model calls"))
    return root, tmp_path / "results"


def parameters(mode="live"):
    dataset = ops_flow.DATASET_ID
    config = live_config(dataset) if mode == "live" else {}
    candidate = "new-model-response" if mode == "live" else dataset
    spec = make_spec(read_release(), dataset, mode, config, candidate, dataset)
    return dict(request_id=str(uuid4()), dataset_id=dataset, execution_mode=mode,
                candidate_capture_id=candidate, reference_capture_id=dataset, live_config=config,
                execution_spec=spec, execution_spec_sha256=digest(spec))


def test_checked_in_release_matches_repository():
    assert build_release(ops_flow.ROOT) == read_release()
    from hashlib import sha256
    from govbiz_ai_runtime.support_program_evidence.prompt import SUPPORT_PROGRAM_EVIDENCE_ANSWER_INSTRUCTIONS

    release = read_release()
    assert release["default_prompt"]["text"] == SUPPORT_PROGRAM_EVIDENCE_ANSWER_INSTRUCTIONS
    assert sha256(release["default_prompt"]["text"].encode()).hexdigest() == release["generation"]["prompt_sha256"]


def test_release_fingerprints_implementations_without_removed_wrappers():
    pipeline_files = read_release()["pipeline"]["files"]
    assert not any(name.startswith(EVIDENCE + "_compat/") for name in pipeline_files)
    assert EVIDENCE + "budget_client.py" in pipeline_files


def test_langfuse_version_is_pinned_and_mismatch_is_rejected():
    from hashlib import sha256

    dataset = ops_flow.DATASET_ID
    text = "평가용 근거만 사용하세요."
    prompt = {"id": str(uuid4()), "name": "평가", "text": text,
              "sha256": sha256(text.encode()).hexdigest(), "version": 7}
    config = {**live_config(dataset), "prompt": prompt}
    spec = make_spec(read_release(), dataset, "live", config, "new-model-response", dataset)
    assert spec["generation"]["prompt"]["version"] == 7
    selection = dict(dataset_id=dataset, mode="live", config=config,
                     candidate_id="new-model-response", reference_id=dataset)
    verify_spec(spec, digest(spec), read_release(), **selection)
    changed = {**config, "prompt": {**prompt, "version": 8}}
    with pytest.raises(ExecutionSpecMismatch):
        verify_spec(spec, digest(spec), read_release(), **{**selection, "config": changed})


@pytest.mark.parametrize("name", [
    AI + "app/support_program_evidence/prompt.py",
    AI + "app/support_program_evidence/agent.py",
    AI + "app/support_program_evidence/answer_service.py",
    AI + "app/tracing.py",
    AI + "app/support_program_llm.py",
    AI + "app/support_program_identity.py",
    "packages/govbiz-ai-runtime/pyproject.toml",
    "packages/govbiz-evaluation-contracts/pyproject.toml",
    "evaluation/pyproject.toml",
    PIPELINES + "pyproject.toml",
    PIPELINES + "uv.lock",
    PIPELINES + "__init__.py",
    PIPELINES + "serve.py",
    PIPELINES + "evaluation/flows.py",
    PIPELINES + "evaluation/capture.py",
    PIPELINES + "evaluation/tasks.py",
    PIPELINES + "evaluation/clients.py",
    EVIDENCE + "reporting.py",
    EVIDENCE + "budget_client.py",
    EVIDENCE + "evaluators/__init__.py",
    EVIDENCE + "reports/__init__.py",
    EVIDENCE + "integrations/__init__.py",
    EVIDENCE + "evaluate.py",
    OPS + "quality_policy.py",
    EVIDENCE + "target-coverage-fixture.json",
    EVIDENCE + "runs/target-coverage-20260907-v1/capture.json",
])
def test_changed_actual_bytes_block_before_model_and_preserve_receipt(runner, name):
    root, results = runner
    params = parameters()
    path = source_path(name, root)
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ExecutionSpecMismatch, match="EXECUTION_SPEC_MISMATCH"):
        ops_flow.evaluate_saved_capture.fn(**params)
    folder = results / params["request_id"]
    assert json.loads((folder / "request.json").read_text())["execution_spec"] == params["execution_spec"]
    assert json.loads((folder / "preflight.json").read_text())["model_api_calls"] == 0
    assert not (folder / "capture").exists()
    with pytest.raises(FileExistsError):
        ops_flow.evaluate_saved_capture.fn(**params)


def test_reordered_cases_block_even_when_all_cases_are_present(runner):
    root, _ = runner
    path = source_path(OPS + "capture_catalog.json", root)
    catalog = json.loads(path.read_text())
    catalog[0]["case_ids"].reverse()
    path.write_text(json.dumps(catalog))
    with pytest.raises(ExecutionSpecMismatch):
        ops_flow.evaluate_saved_capture.fn(**parameters())



def test_generation_change_does_not_prevent_free_replay(runner, monkeypatch):
    root, _ = runner
    params = parameters("replay")
    path = source_path(AI + "app/support_program_evidence/prompt.py", root)
    path.write_bytes(path.read_bytes() + b"\n# future generation version\n")
    monkeypatch.setenv("LLMOPS_LIVE_MODEL", "future-model")
    calls = []
    monkeypatch.setattr(ops_flow, "evaluate_capture", lambda *a, **k: calls.append(k) or {"comparison": {"completed": True}})
    ops_flow.evaluate_saved_capture.fn(**params)
    assert calls[0]["execution_spec_sha256"] == params["execution_spec_sha256"]


@pytest.mark.parametrize("change", ["missing", "digest", "model", "settings", "scope", "operations", "no-operations"])
def test_missing_or_altered_spec_never_uses_latest_defaults(runner, change):
    params = parameters()
    if change == "missing":
        params.pop("execution_spec")
        params.pop("execution_spec_sha256")
    elif change == "digest":
        params["execution_spec_sha256"] = "0" * 64
    elif change == "model":
        params["live_config"] = {**params["live_config"], "model": "different-model"}
    elif change == "scope":
        params["execution_spec"]["evaluation_scope"] = "full-rag"
        params["execution_spec_sha256"] = digest(params["execution_spec"])
    elif change in {"operations", "no-operations"}:
        if change == "operations":
            params["execution_spec"]["model_operations"].reverse()
        else:
            params["execution_spec"].pop("model_operations")
        params["execution_spec_sha256"] = digest(params["execution_spec"])
    else:
        params["execution_spec"]["generation"]["settings"]["run_timeout_seconds"] = 999
        params["execution_spec_sha256"] = digest(params["execution_spec"])
    with pytest.raises(ExecutionSpecMismatch):
        ops_flow.evaluate_saved_capture.fn(**params)


def test_paid_failure_never_writes_zero_call_preflight_receipt(runner, monkeypatch):
    from unittest.mock import Mock
    budget = Mock()
    monkeypatch.setattr(ops_flow, "BudgetClient", lambda *args: budget)
    _, results = runner
    params = parameters()

    async def failed(*args, **kwargs):
        raise TimeoutError("unknown transmission outcome")

    monkeypatch.setattr(ops_flow.evaluate, "execute", failed)
    with pytest.raises(TimeoutError):
        ops_flow.evaluate_saved_capture.fn(**params)
    assert not (results / params["request_id"] / "preflight.json").exists()
    budget.claim.assert_called_once()
    budget.close.assert_called_once()


def test_scheduled_flow_passes_the_pinned_production_prompt_to_generation(runner, monkeypatch):
    from hashlib import sha256
    from unittest.mock import AsyncMock, Mock

    params = parameters()
    dataset = params["dataset_id"]
    instructions = "운영 지시문에 따라 지원 대상과 신청 기간을 인용하세요."
    config = live_config(dataset, faithfulness_enabled=True, answer_relevancy_enabled=True)
    config["prompt"] = {
        "id": str(uuid4()), "name": "상세 공고", "version": 8,
        "text": instructions, "sha256": sha256(instructions.encode()).hexdigest(),
    }
    spec = make_spec(read_release(), dataset, "live", config, params["candidate_capture_id"], dataset)
    params.update(live_config=config, execution_spec=spec, execution_spec_sha256=digest(spec))
    admission = Mock(return_value={"status": "SUBMITTED", "parameters": params})
    monkeypatch.setattr(ops_flow, "admit_schedule", admission)
    budget = Mock()
    monkeypatch.setattr(ops_flow, "BudgetClient", lambda *args: budget)
    generate = AsyncMock(return_value={"completed": False})
    monkeypatch.setattr(ops_flow.evaluate, "execute", generate)
    # 실제 모델과 심판을 호출하지 않고 답변 생성 함수에 전달한 내용을 확인한다.
    with pytest.raises(ValueError, match="partial capture preserved"):
        ops_flow.evaluate_scheduled_answer.fn(str(uuid4()))
    budget.claim.assert_called_once()
    generate.assert_awaited_once()
    assert generate.await_args.kwargs["instructions"] == instructions


@pytest.mark.parametrize("invalid", [None, "text", "sha256", "generation_sha256"])
def test_selected_prompt_is_checked_before_budget_claim(runner, monkeypatch, invalid):
    from hashlib import sha256
    from unittest.mock import Mock

    _, results = runner
    params = parameters()
    instructions = "공고 근거만 사용해 간결하게 답하세요."
    prompt_hash = sha256(instructions.encode()).hexdigest()
    generation = params["execution_spec"]["generation"]
    generation["prompt"] = {"id": "p1", "name": "평가 프롬프트", "text": instructions, "sha256": prompt_hash}
    generation["prompt_sha256"] = prompt_hash
    if invalid == "text":
        generation["prompt"]["text"] += " 변조"
    elif invalid == "sha256":
        generation["prompt"]["sha256"] = "0" * 64
    elif invalid == "generation_sha256":
        generation["prompt_sha256"] = "0" * 64
    params["execution_spec_sha256"] = digest(params["execution_spec"])
    # Isolate the runner's own preflight check; signature validation is covered separately.
    monkeypatch.setattr(ops_flow, "verify_spec", lambda *a, **kw: None)
    monkeypatch.setattr(ops_flow, "build_release", lambda *a: read_release())
    monkeypatch.setattr(ops_flow, "EVALUATOR_VERSION", params["execution_spec"]["evaluation"]["version"])
    budget = Mock()
    monkeypatch.setattr(ops_flow, "BudgetClient", lambda *a: budget)

    async def execute(*args, **kwargs):
        assert kwargs["instructions"] == instructions
        return {"completed": False}

    monkeypatch.setattr(ops_flow.evaluate, "execute", execute)
    if invalid:
        with pytest.raises(ExecutionSpecMismatch):
            ops_flow.evaluate_saved_capture.fn(**params)
        budget.claim.assert_not_called()
        assert json.loads((results / params["request_id"] / "preflight.json").read_text())["model_api_calls"] == 0
    else:
        with pytest.raises(ValueError, match="partial capture preserved"):
            ops_flow.evaluate_saved_capture.fn(**params)
        budget.claim.assert_called_once()
