from govbiz_evaluation_contracts.resources import evidence_root as packaged_evidence_root
import json
import inspect
from hashlib import sha256
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
from unittest.mock import AsyncMock, Mock


@pytest.fixture
def stub_budget(monkeypatch):
    client = Mock(authorize=AsyncMock(), settle=AsyncMock())
    monkeypatch.setattr(ops_flow, "BudgetClient", lambda *args: client)
    return client

from pipelines.flows.support_program_evidence import flows as ops_flow


def run_live(*args, **kwargs):
    from govbiz_evaluation_contracts.execution_spec import digest, make_spec, read_release
    bound = inspect.signature(ops_flow.evaluate_saved_capture.fn).bind(*args, **kwargs)
    bound.apply_defaults()
    params = bound.arguments
    reference = params["reference_config"]
    if params["reference_capture_id"].startswith("run:") and not reference:
        reference = {"run_id": params["reference_capture_id"][4:], "capture_sha256": "a" * 64,
                     "fixture_sha256": params["live_config"]["fixture_sha256"]}
    spec = make_spec(read_release(), params["dataset_id"], "live", params["live_config"],
                     params["candidate_capture_id"], params["reference_capture_id"], reference)
    return ops_flow.evaluate_saved_capture.fn(*args, **kwargs, execution_spec=spec,
                                              execution_spec_sha256=digest(spec))


def reviewed_source(tmp_path):
    from govbiz_evaluation_contracts.catalog import DATASETS
    source_id = str(uuid4())
    folder = tmp_path / source_id
    (folder / "evaluation").mkdir(parents=True)
    dataset = DATASETS["fixed-context-e01-v1"]
    candidate = dataset["captures"][1]
    raw = ((packaged_evidence_root(ops_flow.ROOT)) / candidate["path"]).read_bytes()
    config = {"run_id": source_id, "capture_sha256": sha256(raw).hexdigest(),
              "fixture_sha256": dataset["fixture_sha256"]}
    (folder / "request.json").write_text(json.dumps({
        "request_id": source_id, "dataset_id": dataset["id"],
        "candidate_capture_id": candidate["id"], "reference_capture_id": candidate["id"],
        "execution_mode": "replay",
    }))
    (folder / "evaluation/manifest.json").write_text(json.dumps({
        "status": "completed", "capture_sha256": config["capture_sha256"],
        "fixture_sha256": dataset["fixture_sha256"],
    }))
    return config, candidate["id"], raw


@pytest.mark.parametrize("source_mode", ["replay", "live", "recovery"])
def test_reviewed_baseline_is_snapshotted_for_free_replay(monkeypatch, tmp_path, source_mode, comparisons):
    from pipelines.flows.support_program_evidence import capture as llmops
    from support_program_evidence.reports import reporting
    config, candidate, raw = reviewed_source(tmp_path)
    if source_mode in {"live", "recovery"}:
        folder = tmp_path / config["run_id"]
        (folder / "capture").mkdir()
        (folder / "capture/capture.json").write_bytes(raw)
        marker_path = folder / "request.json"
        marker = json.loads(marker_path.read_text())
        marker.update(execution_mode=source_mode, candidate_capture_id="new-model-response")
        marker_path.write_text(json.dumps(marker))
    request_id = str(uuid4())
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))
    monkeypatch.setattr(ops_flow.evaluate, "execute", lambda *a, **k: pytest.fail("no paid calls"))
    monkeypatch.setattr(ops_flow, "evaluate_capture", llmops.evaluate_capture.fn)
    monkeypatch.setattr(llmops, "prepare", llmops.prepare.fn)
    monkeypatch.setattr(llmops, "render", llmops.render.fn)
    monkeypatch.setattr(llmops, "publish", lambda current: [])
    result = ops_flow.evaluate_saved_capture.fn(request_id, "fixed-context-e01-v1", candidate,
        f"run:{config['run_id']}", reference_config=config)
    assert (tmp_path / request_id / "reference-capture.json").read_bytes() == raw
    assert result["status"] == "completed" and result["model_api_calls"] == 0
    assert result["reference_capture_sha256"] == config["capture_sha256"]
    assert request_id in comparisons
    assert not (tmp_path / request_id / "evaluation/comparison.json").exists()
    assert not (tmp_path / request_id / "evaluation/report.html").exists()
    marker = json.loads((tmp_path / request_id / "request.json").read_text())
    assert marker["reference_config"] == config


@pytest.mark.parametrize("failure", ["hash", "dataset", "incomplete", "path", "missing-config"])
def test_invalid_reviewed_baseline_never_spends(monkeypatch, tmp_path, failure):
    from govbiz_evaluation_contracts.catalog import LIVE_CAPTURE_ID, live_config
    config, _, _ = reviewed_source(tmp_path)
    reference_id = f"run:{config['run_id']}"
    folder = tmp_path / config["run_id"]
    if failure == "hash":
        config["capture_sha256"] = "0" * 64
    elif failure in {"dataset", "path"}:
        marker_path = folder / "request.json"
        marker = json.loads(marker_path.read_text())
        marker["dataset_id" if failure == "dataset" else "candidate_capture_id"] = "../../private"
        marker_path.write_text(json.dumps(marker))
    elif failure == "incomplete":
        path = folder / "evaluation/manifest.json"
        manifest = json.loads(path.read_text())
        manifest["status"] = "failed"
        path.write_text(json.dumps(manifest))
    else:
        config = None
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setenv("LLMOPS_LIVE_ENABLED", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-key")
    monkeypatch.setattr(ops_flow.evaluate, "execute", lambda *a, **k: pytest.fail("no paid calls"))
    request_id = str(uuid4())
    with pytest.raises(ValueError):
        run_live(request_id, "fixed-context-e01-v1", LIVE_CAPTURE_ID,
            reference_id, "live", live_config("fixed-context-e01-v1"), config)
    assert (tmp_path / request_id / "preflight.json").is_file()


@pytest.mark.parametrize("recovery_kwargs", [{}, {"recovery_config": None}], ids=["omitted", "null"])
def test_registered_entrypoint_uses_saved_inputs_and_correlates_request(monkeypatch, tmp_path, recovery_kwargs):
    request_id, flow_id = str(uuid4()), str(uuid4())
    calls = []
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=flow_id))
    monkeypatch.setattr(ops_flow, "evaluate_capture", lambda *args, **kwargs: calls.append((args, kwargs)) or {"status": "completed", "comparison": {"completed": True}})
    assert ops_flow.evaluate_saved_capture.fn(request_id, ops_flow.DATASET_ID, **recovery_kwargs)["status"] == "completed"
    marker = json.loads((tmp_path / request_id / "request.json").read_text())
    assert marker["prefect_flow_run_id"] == flow_id
    (fixture, capture, reference, output), options = calls[0]
    assert options["case_ids"] == [f"TC0{i}" for i in range(1, 7)]
    assert Path(fixture).is_file() and Path(capture).is_file()
    assert capture == reference
    assert output.name == f"{request_id}/evaluation"
    with pytest.raises(FileExistsError):
        ops_flow.evaluate_saved_capture.fn(request_id, ops_flow.DATASET_ID)
    assert len(calls) == 1


@pytest.mark.parametrize("request_id,dataset", [("../../private", ops_flow.DATASET_ID), (str(uuid4()), "unknown")])
def test_untrusted_paths_are_rejected_before_execution(monkeypatch, tmp_path, request_id, dataset):
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    with pytest.raises(ValueError):
        ops_flow.evaluate_saved_capture.fn(request_id, dataset)
    if dataset == "unknown":
        assert (tmp_path / request_id / "preflight.json").is_file()
    else:
        assert list(tmp_path.iterdir()) == []


def test_pipeline_failure_propagates_and_keeps_request_marker(monkeypatch, tmp_path):
    request_id = str(uuid4())
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))
    def fail(*args, **kwargs):
        raise ValueError("Invalid capture")
    monkeypatch.setattr(ops_flow, "evaluate_capture", fail)
    with pytest.raises(ValueError, match="Invalid capture"):
        ops_flow.evaluate_saved_capture.fn(request_id, ops_flow.DATASET_ID)
    assert (tmp_path / request_id / "request.json").is_file()


def test_different_captures_share_explicit_cases_and_reject_cross_dataset(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))
    monkeypatch.setattr(ops_flow, "evaluate_capture", lambda *args, **kwargs: calls.append((args, kwargs)) or {"comparison": {"completed": True}})
    reference = "fixed-context-20260906-diagnostic-v1"
    candidate = "fixed-context-20260907-index-v1"
    request_id = str(uuid4())
    ops_flow.evaluate_saved_capture.fn(request_id, "fixed-context-e01-v1", candidate, reference)
    args, options = calls[0]
    assert candidate in str(args[1]) and reference in str(args[2])
    assert options == {"case_ids": ["E01"]}
    marker = json.loads((tmp_path / request_id / "request.json").read_text())
    assert marker["candidate_capture_id"] == candidate and marker["reference_capture_id"] == reference
    for invalid in ["../../private", ops_flow.DATASET_ID]:
        rejected_id = str(uuid4())
        with pytest.raises(ValueError):
            ops_flow.evaluate_saved_capture.fn(rejected_id, "fixed-context-e01-v1", invalid, reference)
        assert (tmp_path / rejected_id / "preflight.json").is_file()


@pytest.mark.parametrize("recovery_kwargs", [{}, {"recovery_config": None}], ids=["omitted", "null"])
def test_live_generates_selected_cases_once_and_checks_baseline_before_spending(monkeypatch, tmp_path, stub_budget, recovery_kwargs, isolated_prefect_tasks):
    from govbiz_evaluation_contracts.catalog import LIVE_CAPTURE_ID, live_config
    request_id = str(uuid4())
    config = live_config("fixed-context-e01-v1")
    calls = []
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    # 실행기별 과거 환경 플래그가 꺼져 있어도 Ops 승인 결과를 사용한다.
    monkeypatch.setenv("LLMOPS_LIVE_ENABLED", "false")
    monkeypatch.setenv("OPENAI_API_KEY", "stub-key")
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))

    async def execute(prepared, fixture_hash, output, **options):
        assert [case["id"] for case, _ in prepared] == ["E01"]
        assert fixture_hash == config["fixture_sha256"]
        assert options == {
            "model": config["model"], "max_model_calls": 1, "budget": stub_budget,
            "instructions": ops_flow.evaluate.SUPPORT_PROGRAM_EVIDENCE_ANSWER_INSTRUCTIONS,
        }
        calls.append("model")
        output.mkdir()
        (output / "capture.json").write_text('{}')
        return {"completed": True}

    def compare(*args, **kwargs):
        assert args[1].name == f"{request_id}/capture/capture.json"
        assert "diagnostic" in str(args[2])
        calls.append("compare")
        return {"status": "completed", "comparison": {"completed": True}}

    monkeypatch.setattr(ops_flow.evaluate, "execute", execute)
    monkeypatch.setattr(ops_flow, "evaluate_capture", compare)
    args = (request_id, "fixed-context-e01-v1", LIVE_CAPTURE_ID,
            "fixed-context-20260906-diagnostic-v1", "live", config)
    assert run_live(*args, **recovery_kwargs)["status"] == "completed"
    with pytest.raises(FileExistsError):
        run_live(*args)
    assert calls == ["model", "compare"]
    assert isolated_prefect_tasks == [
        ("validate-evaluation-inputs", 0),
        ("claim-evaluation-budget", 0),
        ("generate-evaluation-responses", 0),
    ]
    stub_budget.claim.assert_called_once()
    stub_budget.close.assert_called_once()
    marker = json.loads((tmp_path / request_id / "request.json").read_text())
    assert marker["live_config"] == config and marker["execution_mode"] == "live"


@pytest.mark.parametrize("failure", ["missing-key", "budget", "fixture", "baseline", "model"])
def test_live_preflight_rejects_unapproved_or_invalid_inputs_without_calls(monkeypatch, tmp_path, failure):
    from govbiz_evaluation_contracts.catalog import DATASETS, LIVE_CAPTURE_ID, live_config
    dataset = "fixed-context-e01-v1"
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setenv("LLMOPS_LIVE_ENABLED", "false")
    monkeypatch.setenv("OPENAI_API_KEY", "" if failure == "missing-key" else "stub-key")
    config = live_config(dataset)
    if failure == "budget":
        config["max_model_calls"] = 2
    elif failure == "model":
        config["model"] = "unapproved-model"
    elif failure == "fixture":
        monkeypatch.setitem(DATASETS[dataset], "fixture_sha256", "0" * 64)
        config = live_config(dataset)
    elif failure == "baseline":
        monkeypatch.setattr(ops_flow, "load_results", lambda *args: {"summary": {"completed": False}})
    monkeypatch.setattr(ops_flow.evaluate, "execute", lambda *args, **kwargs: pytest.fail("must not spend"))
    with pytest.raises(ValueError):
        run_live(str(uuid4()), dataset, LIVE_CAPTURE_ID,
            "fixed-context-20260906-diagnostic-v1", "live", config)
    assert len(list(tmp_path.glob("*/preflight.json"))) == 1


@pytest.mark.parametrize("failure", ["claim", "configuration"])
def test_live_budget_claim_failure_does_not_generate_or_record_zero_calls(monkeypatch, tmp_path, failure):
    from govbiz_evaluation_contracts.catalog import LIVE_CAPTURE_ID, live_config
    request_id = str(uuid4())
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setenv("LLMOPS_LIVE_ENABLED", "false")
    monkeypatch.setenv("OPENAI_API_KEY", "stub-key-never-sent")
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))
    monkeypatch.setattr(ops_flow.evaluate, "execute", lambda *args, **kwargs: pytest.fail("must not send model or input token requests"))
    if failure == "claim":
        client = Mock()
        client.claim.side_effect = ops_flow.BudgetUnavailable("denied")
        monkeypatch.setattr(ops_flow, "BudgetClient", lambda *args: client)
    else:
        def missing_config(*args):
            raise ops_flow.BudgetUnavailable("not configured")
        monkeypatch.setattr(ops_flow, "BudgetClient", missing_config)

    with pytest.raises(ops_flow.BudgetUnavailable):
        run_live(request_id, "fixed-context-e01-v1", LIVE_CAPTURE_ID,
                 "fixed-context-20260906-diagnostic-v1", "live", live_config("fixed-context-e01-v1"))
    assert (tmp_path / request_id / "request.json").is_file()
    assert not (tmp_path / request_id / "preflight.json").exists()
    assert not (tmp_path / request_id / "capture").exists()


def test_live_rejects_stale_loaded_evaluator_before_budget_or_model(monkeypatch, tmp_path):
    from govbiz_evaluation_contracts.catalog import LIVE_CAPTURE_ID, live_config

    request_id = str(uuid4())
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setenv("LLMOPS_LIVE_ENABLED", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "stub-key")
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))
    monkeypatch.setattr(ops_flow, "EVALUATOR_VERSION", "0" * 64)
    monkeypatch.setattr(ops_flow, "BudgetClient", lambda *a, **k: pytest.fail("must not claim budget"))
    monkeypatch.setattr(ops_flow.evaluate, "execute", lambda *a, **k: pytest.fail("must not call model"))

    with pytest.raises(ValueError, match="EXECUTION_SPEC_MISMATCH"):
        run_live(request_id, "fixed-context-e01-v1", LIVE_CAPTURE_ID,
                 "fixed-context-20260906-diagnostic-v1", "live", live_config("fixed-context-e01-v1"))
    preflight = json.loads((tmp_path / request_id / "preflight.json").read_text())
    assert preflight["error_code"] == "EXECUTION_SPEC_MISMATCH"
    assert preflight["phase"] == "before_model_call"
    assert preflight["model_api_calls"] == 0


def test_live_failure_preserves_capture_and_never_reexecutes(monkeypatch, tmp_path, stub_budget, isolated_prefect_tasks):
    from govbiz_evaluation_contracts.catalog import LIVE_CAPTURE_ID, live_config
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setenv("LLMOPS_LIVE_ENABLED", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "stub-key")
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))
    monkeypatch.setattr(ops_flow, "evaluate_capture", lambda *args, **kwargs: pytest.fail("incomplete evaluation"))
    calls = []
    async def execute(prepared, fixture_hash, output, **options):
        calls.append(1)
        output.mkdir()
        (output / "capture.json").write_text('{"completed":false,"modelApiCalls":1}')
        return {"completed": False}
    monkeypatch.setattr(ops_flow.evaluate, "execute", execute)
    request_id = str(uuid4())
    args = (request_id, ops_flow.DATASET_ID, LIVE_CAPTURE_ID, ops_flow.DATASET_ID,
            "live", live_config(ops_flow.DATASET_ID))
    with pytest.raises(ValueError, match="partial capture preserved"):
        run_live(*args)
    with pytest.raises(FileExistsError):
        run_live(*args)
    assert calls == [1]
    assert isolated_prefect_tasks == [
        ("validate-evaluation-inputs", 0),
        ("claim-evaluation-budget", 0),
        ("generate-evaluation-responses", 0),
    ]
    assert json.loads((tmp_path / request_id / "capture/capture.json").read_text())["modelApiCalls"] == 1


@pytest.mark.parametrize("model", ["gpt-6-luna", "gpt-6-sol", "gpt-5.6-luna"])
def test_live_response_to_report_pipeline_uses_only_stub_transport(monkeypatch, tmp_path, stub_budget, model, comparisons):
    import httpx2
    from pipelines.flows.support_program_evidence import capture as llmops
    from support_program_evidence.reports import reporting
    from govbiz_evaluation_contracts.catalog import LIVE_CAPTURE_ID, live_config

    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setenv("LLMOPS_LIVE_ENABLED", "true")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-key-never-sent")
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))
    # 실제 Agent/직렬화/사용량 캡처/표 검증/보고서를 연결하되 네트워크 경계만 대체한다.
    requests = []
    def handler(request):
        if request.url.path == "/v1/responses/input_tokens":
            return httpx2.Response(200, json={"object": "response.input_tokens", "input_tokens": 120})
        body = json.loads(request.content)
        assert body["model"] == model
        assert body["max_output_tokens"] == 2000
        requests.append(body)
        return httpx2.Response(200, json={
            "id": "resp_stub", "created_at": 0, "object": "response", "status": "completed",
            "model": model, "error": None, "incomplete_details": None,
            "output": [{"id": "msg_stub", "type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "annotations": [], "text": json.dumps({
                            "answerStatus": "ANSWERED", "answer": "무료 스텁 응답", "citationChunkIndexes": [0],
                        })}]}],
            "parallel_tool_calls": False, "tool_choice": "none", "tools": [],
            "usage": {"input_tokens": 120, "output_tokens": 40, "total_tokens": 160},
        })
    real_client = httpx2.AsyncClient
    class MockClient(real_client):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx2.MockTransport(handler), **kwargs)
    monkeypatch.setattr(httpx2, "AsyncClient", MockClient)
    monkeypatch.setattr(ops_flow, "evaluate_capture", llmops.evaluate_capture.fn)
    monkeypatch.setattr(llmops, "prepare", llmops.prepare.fn)
    monkeypatch.setattr(llmops, "render", llmops.render.fn)
    monkeypatch.setattr(llmops, "publish", lambda current: [])
    request_id = str(uuid4())
    result = run_live(request_id, "fixed-context-e01-v1", LIVE_CAPTURE_ID,
        "fixed-context-20260906-diagnostic-v1", "live", live_config("fixed-context-e01-v1", model=model))
    assert len(requests) == 1 and result["status"] == "completed"
    capture = json.loads((tmp_path / request_id / "capture/capture.json").read_text())
    assert capture["modelApiCalls"] == 1 and capture["caseIds"] == ["E01"]
    assert capture["cases"][0]["apiResponseIndexes"] == [0]
    comparison = comparisons[request_id]
    assert comparison["candidate_execution"]["model"] == model
    assert comparison["reference_execution"]["model"] == "gpt-5.6-luna"
    tokens = next(metric for metric in comparison["metrics"] if metric["key"] == "meanInputTokens")
    assert tokens == {"key": "meanInputTokens", "reference": None, "candidate": 120.0, "delta": None}
    assert request_id in comparisons
    assert not (tmp_path / request_id / "evaluation/comparison.json").exists()
    assert not (tmp_path / request_id / "evaluation/report.html").exists()


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
@pytest.mark.parametrize("alter_in_agent", [False, True])
async def test_selected_prompt_reaches_openai_and_mismatch_blocks_transmission(monkeypatch, tmp_path, alter_in_agent):
    import httpx2
    from govbiz_ai_runtime.support_program_evidence.agent import SupportProgramEvidenceAnswerAgent

    monkeypatch.setenv("OPENAI_API_KEY", "fake-key-never-sent")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    instructions = "고정 근거에 따라 한국어로 간결히 답하세요."
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/v1/responses/input_tokens":
            return httpx2.Response(200, json={"object": "response.input_tokens", "input_tokens": 120})
        body = json.loads(request.content)
        assert body["input"][0]["role"] == "system"
        assert body["input"][0]["content"] == instructions
        return httpx2.Response(200, json={
            "id": "resp_stub", "created_at": 0, "object": "response", "status": "completed",
            "model": body["model"], "error": None, "incomplete_details": None,
            "output": [{"id": "msg_stub", "type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "annotations": [], "text": json.dumps({
                            "answerStatus": "ANSWERED", "answer": "무료 스텁 응답", "citationChunkIndexes": [0],
                        })}]}],
            "parallel_tool_calls": False, "tool_choice": "none", "tools": [],
            "usage": {"input_tokens": 120, "output_tokens": 40, "total_tokens": 160},
        })

    real_client = httpx2.AsyncClient
    class MockClient(real_client):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx2.MockTransport(handler), **kwargs)
    monkeypatch.setattr(httpx2, "AsyncClient", MockClient)
    if alter_in_agent:
        original_init = SupportProgramEvidenceAnswerAgent.__init__
        def alter(*args, **kwargs):
            original_init(*args, **{**kwargs, "instructions": "다른 지시문"})
        monkeypatch.setattr(SupportProgramEvidenceAnswerAgent, "__init__", alter)

    _, prepared, fixture_hash = ops_flow.evaluate.load_fixture(
        packaged_evidence_root(ops_flow.ROOT) / "fixture.json"
    )
    prepared = ops_flow.evaluate.select_cases(prepared, ["E01"])
    budget = Mock(authorize=AsyncMock(), settle=AsyncMock())
    capture = await ops_flow.evaluate.execute(
        prepared, fixture_hash, tmp_path / "capture", budget=budget, instructions=instructions,
    )
    assert capture["promptSha256"] == sha256(instructions.encode()).hexdigest()
    if alter_in_agent:
        assert not capture["completed"] and requests == []
        budget.authorize.assert_not_awaited()
    else:
        assert capture["completed"] and len(requests) == 2, (capture["cases"], len(requests))
        budget.authorize.assert_awaited_once()


def test_budget_claim_failure_blocks_model_and_does_not_close_other_owner(monkeypatch, tmp_path, stub_budget):
    from support_program_evidence.integrations.budget_client import BudgetUnavailable
    from govbiz_evaluation_contracts.catalog import LIVE_CAPTURE_ID, live_config
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setenv("LLMOPS_LIVE_ENABLED", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "offline-no-model-calls")
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))
    monkeypatch.setattr(ops_flow.evaluate, "execute", lambda *a, **k: pytest.fail("must not spend"))
    stub_budget.claim.side_effect = BudgetUnavailable("owner conflict")
    with pytest.raises(BudgetUnavailable):
        run_live(str(uuid4()), "fixed-context-e01-v1", LIVE_CAPTURE_ID,
                 "fixed-context-20260906-diagnostic-v1", "live", live_config("fixed-context-e01-v1"))
    stub_budget.close.assert_not_called()
