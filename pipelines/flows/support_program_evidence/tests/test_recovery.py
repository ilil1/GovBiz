from govbiz_evaluation_contracts.resources import evidence_root as packaged_evidence_root
"""보고서·전송 실패 복구는 완료된 응답을 재사용하며 모델 호출은 금지한다."""

import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from pipelines.flows.support_program_evidence import capture as llmops
from support_program_evidence.reports import reporting
from pipelines.flows.support_program_evidence import flows as ops_flow
from govbiz_evaluation_contracts.recovery_inputs import read_recovery_inputs


@pytest.fixture
def source(monkeypatch, tmp_path):
    here = (packaged_evidence_root(ops_flow.ROOT))
    dataset, candidate, _ = ops_flow.selection(ops_flow.DATASET_ID, ops_flow.DATASET_ID, ops_flow.DATASET_ID)
    source_id = str(uuid4())
    folder = tmp_path / source_id
    (folder / "evaluation").mkdir(parents=True)
    marker = {
        "request_id": source_id, "prefect_flow_run_id": str(uuid4()),
        "dataset_id": dataset["id"], "candidate_capture_id": candidate["id"],
        "reference_capture_id": candidate["id"], "execution_mode": "replay", "live_config": {},
    }
    (folder / "request.json").write_text(json.dumps(marker))
    capture_hash = sha256((here / candidate["path"]).read_bytes()).hexdigest()
    manifest = {"evaluator_version": reporting.EVALUATOR_VERSION, "status": "failed", "model_api_calls": 0, "stage": "publish",
                "capture_sha256": capture_hash, "reference_capture_sha256": capture_hash,
                "fixture_sha256": dataset["fixture_sha256"]}
    (folder / "evaluation/manifest.json").write_text(json.dumps(manifest))
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setenv("LLMOPS_LIVE_ENABLED", "false")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(ops_flow.evaluate, "execute", lambda *a, **k: pytest.fail("Model execution is forbidden"))
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))
    monkeypatch.setattr(ops_flow, "evaluate_capture", llmops.evaluate_capture.fn)
    monkeypatch.setattr(llmops, "prepare", llmops.prepare.fn)
    monkeypatch.setattr(llmops, "render", llmops.render.fn)
    monkeypatch.setattr(llmops, "publish", lambda current: [])
    _, config, _ = read_recovery_inputs(tmp_path, here, source_id)
    return source_id, config


def recover(config, request_id=None):
    return ops_flow.evaluate_saved_capture.fn(
        request_id or str(uuid4()), ops_flow.DATASET_ID, execution_mode="recovery", recovery_config=config,
    )


@pytest.mark.parametrize("failure_stage", ["report", "publish"])
def test_recovery_after_failure_preserves_source_and_never_calls_model(source, monkeypatch, tmp_path, failure_stage, comparisons):
    source_id, config = source
    source_manifest = (tmp_path / source_id / "evaluation/manifest.json").read_bytes()
    attempt_id = str(uuid4())
    seen = set()

    def fail(*args, **kwargs):
        if failure_stage == "publish":
            seen.add(args[0]["run_id"])  # 서버 저장 뒤 응답이 유실된 상황.
        raise RuntimeError("postprocessing interrupted")

    original_render = llmops.render
    monkeypatch.setattr(llmops, "render" if failure_stage == "report" else "publish", fail)
    with pytest.raises(RuntimeError, match="interrupted"):
        recover(config, attempt_id)
    manifest_path = tmp_path / attempt_id / "evaluation/manifest.json"
    manifest = json.loads(manifest_path.read_text())
    assert manifest["status"] == "failed" and manifest["stage"] == failure_stage
    assert manifest["model_api_calls"] == 0
    # 프로세스 재시작으로 running manifest만 남아도 입력 해시는 이미 저장되어 있다.
    manifest["status"] = "running"
    manifest_path.write_text(json.dumps(manifest))
    _, next_config, _ = read_recovery_inputs(tmp_path, (packaged_evidence_root(ops_flow.ROOT)), attempt_id)
    monkeypatch.setattr(llmops, "render", original_render)
    monkeypatch.setattr(llmops, "publish", lambda current: seen.add(current["run_id"]) or [])
    retry_id = str(uuid4())
    result = recover(next_config, retry_id)
    assert result["status"] == "completed" and result["model_api_calls"] == 0
    assert len(seen) == 1
    assert (tmp_path / source_id / "evaluation/manifest.json").read_bytes() == source_manifest
    assert retry_id in comparisons
    assert not (tmp_path / retry_id / "evaluation/comparison.json").exists()
    assert not (tmp_path / retry_id / "evaluation/report.html").exists()
    assert json.loads((tmp_path / retry_id / "request.json").read_text())["recovery_config"] == next_config
    with pytest.raises(FileExistsError):
        recover(next_config, retry_id)


@pytest.mark.parametrize("key", ["capture_sha256", "reference_capture_sha256", "fixture_sha256", "source_request_sha256"])
def test_changed_dispatch_hashes_preserve_rejection_without_evaluation(source, tmp_path, key):
    _, config = source
    request_id = str(uuid4())
    with pytest.raises(ValueError, match="EXECUTION_SPEC_MISMATCH"):
        recover({**config, key: "0" * 64}, request_id)
    assert (tmp_path / request_id / "preflight.json").is_file()
    assert not (tmp_path / request_id / "evaluation").exists()


def test_missing_baseline_does_not_fall_back_or_generate(source, tmp_path):
    source_id, config = source
    marker_path = tmp_path / source_id / "request.json"
    marker = json.loads(marker_path.read_text())
    reference_id = str(uuid4())
    marker.update(reference_capture_id=f"run:{reference_id}", reference_config={
        "run_id": reference_id, "capture_sha256": config["reference_capture_sha256"],
        "fixture_sha256": config["fixture_sha256"],
    })
    marker_path.write_text(json.dumps(marker))
    with pytest.raises(ValueError, match="EXECUTION_SPEC_MISMATCH"):
        recover(config)


def test_legacy_source_request_symlink_outside_directory_is_rejected(source, tmp_path):
    source_id, _ = source
    path = tmp_path / source_id / "request.json"
    outside = tmp_path / "request-copy.json"
    path.rename(outside)
    path.symlink_to(outside)
    with pytest.raises(ValueError, match="Recovery input path is invalid"):
        read_recovery_inputs(tmp_path, packaged_evidence_root(ops_flow.ROOT), source_id)


def test_recovery_cannot_accept_live_parameters(source):
    _, config = source
    with pytest.raises(ValueError, match="EXECUTION_SPEC_MISMATCH"):
        ops_flow.evaluate_saved_capture.fn(str(uuid4()), ops_flow.DATASET_ID, execution_mode="recovery",
                                           live_config={"model": "anything"}, recovery_config=config)


def test_completed_live_capture_recovers_with_live_disabled_and_changed_default_model(source, monkeypatch, tmp_path):
    from govbiz_evaluation_contracts.catalog import live_config
    source_id, _ = source
    folder = tmp_path / source_id
    here = (packaged_evidence_root(ops_flow.ROOT))
    _, _, inputs = read_recovery_inputs(tmp_path, here, source_id)
    approved = live_config(ops_flow.DATASET_ID)
    capture = json.loads(inputs["capture"])
    capture.update(model=approved["model"], modelApiCalls=6, maxModelCalls=6, maxOutputTokens=2000,
                   caseIds=[f"TC0{i}" for i in range(1, 7)])
    raw = json.dumps(capture).encode()
    (folder / "capture").mkdir()
    (folder / "capture/capture.json").write_bytes(raw)
    marker = json.loads((folder / "request.json").read_text())
    marker.update(execution_mode="live", candidate_capture_id="new-model-response", live_config=approved)
    (folder / "request.json").write_text(json.dumps(marker))
    manifest = json.loads((folder / "evaluation/manifest.json").read_text())
    manifest["capture_sha256"] = sha256(raw).hexdigest()
    (folder / "evaluation/manifest.json").write_text(json.dumps(manifest))
    _, config, _ = read_recovery_inputs(tmp_path, here, source_id)
    monkeypatch.setenv("LLMOPS_LIVE_MODEL", "different-default")
    recovery_id = str(uuid4())
    result = ops_flow.evaluate_saved_capture.fn(
        recovery_id, ops_flow.DATASET_ID, "new-model-response", ops_flow.DATASET_ID,
        execution_mode="recovery", recovery_config=config,
    )
    assert result["status"] == "completed" and result["model_api_calls"] == 0
    assert (tmp_path / recovery_id / "capture/capture.json").read_bytes() == raw
    assert json.loads(raw)["modelApiCalls"] == 6  # 원본의 과거 호출 횟수는 변경하지 않는다.


def test_reviewed_baseline_uses_source_snapshot_even_after_baseline_changes(source, tmp_path):
    source_id, config = source
    folder = tmp_path / source_id
    here = (packaged_evidence_root(ops_flow.ROOT))
    _, _, inputs = read_recovery_inputs(tmp_path, here, source_id)
    baseline_id = str(uuid4())
    reference_id = f"run:{baseline_id}"
    reference_config = {"run_id": baseline_id, "fixture_sha256": config["fixture_sha256"],
                        "capture_sha256": config["reference_capture_sha256"]}
    marker = json.loads((folder / "request.json").read_text())
    marker.update(reference_capture_id=reference_id, reference_config=reference_config)
    (folder / "request.json").write_text(json.dumps(marker))
    (folder / "reference-capture.json").write_bytes(inputs["reference_capture"])
    _, config, _ = read_recovery_inputs(tmp_path, here, source_id)
    result = ops_flow.evaluate_saved_capture.fn(str(uuid4()), ops_flow.DATASET_ID,
        reference_capture_id=reference_id, reference_config=reference_config,
        execution_mode="recovery", recovery_config=config)
    assert result["status"] == "completed"
    assert result["reference_capture_sha256"] == reference_config["capture_sha256"]
    assert not (tmp_path / baseline_id).exists()


@pytest.mark.parametrize('version', [None, '0' * 64])
def test_unknown_or_different_evaluator_blocks_recovery(source, tmp_path, version):
    source_id, config = source
    path = tmp_path / source_id / 'evaluation/manifest.json'
    manifest = json.loads(path.read_text())
    manifest['evaluator_version'] = version
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match='EXECUTION_SPEC_MISMATCH'):
        recover(config)


def test_judgement_postprocessing_recovery_keeps_provenance_through_retry(source, monkeypatch, tmp_path):
    from govbiz_evaluation_contracts.execution_spec import digest, make_spec, read_release
    from support_program_evidence.integrations import answer_relevancy, faithfulness

    source_id, _ = source
    folder = tmp_path / source_id
    here = packaged_evidence_root(ops_flow.ROOT)
    _, _, old_inputs = read_recovery_inputs(tmp_path, here, source_id)
    capture = json.loads(old_inputs["capture"])
    original_hash = sha256(old_inputs["capture"]).hexdigest()
    cases = capture["cases"]
    capture.update(maxInputTokens=32768, maxOutputTokens=2000,
                   modelApiCalls=len(cases), maxModelCalls=len(cases))
    for prefix, module, score, reasons in (
        ("faithfulness", faithfulness, "semanticFaithfulness", "semanticFaithfulnessReasons"),
        ("answerRelevancy", answer_relevancy, "semanticAnswerRelevancy", "semanticAnswerRelevancyReasons"),
    ):
        settings = module.judge_settings(capture["model"])
        capture[prefix + "Judge"] = settings
        capture[prefix + "JudgeSha256"] = module.judge_fingerprint(settings)
        capture[prefix + "Completed"] = True
        for case in cases:
            case[score], case[reasons] = 0.8, []
    raw = json.dumps(capture, ensure_ascii=False).encode()
    (folder / "capture").mkdir()
    (folder / "capture/capture.json").write_bytes(raw)
    (folder / "reference-capture.json").write_bytes(old_inputs["reference_capture"])
    reference_hash = sha256(old_inputs["reference_capture"]).hexdigest()
    judge_config = {"kind": "saved-answer-judgement", "source_run_id": str(uuid4()),
                    "source_spec_sha256": "a" * 64, "capture_sha256": original_hash,
                    "fixture_sha256": capture["fixtureSha256"], "reference_capture_sha256": reference_hash,
                    "approval_sha256": "b" * 64}
    provenance = {"source_run_id": judge_config["source_run_id"],
                  "source_spec_sha256": judge_config["source_spec_sha256"],
                  "source_capture_sha256": original_hash, "approval_sha256": judge_config["approval_sha256"]}
    live = {"model": capture["model"], "max_input_tokens": 32768, "max_output_tokens": 2000,
            "max_model_calls": 5 * len(cases), "faithfulness_enabled": True,
            "answer_relevancy_enabled": True}
    marker_path = folder / "request.json"
    marker = json.loads(marker_path.read_text())
    spec = make_spec(read_release(), marker["dataset_id"], "judge", live,
                     marker["candidate_capture_id"], marker["reference_capture_id"],
                     recovery_config=judge_config)
    marker.update(execution_mode="judge", live_config=live, recovery_config=judge_config,
                  execution_spec=spec, execution_spec_sha256=digest(spec))
    marker_path.write_text(json.dumps(marker))
    manifest_path = folder / "evaluation/manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest.update(scope="fixed-answer-context-only", capture_sha256=sha256(raw).hexdigest(),
                    reference_capture_sha256=reference_hash, execution_spec_sha256=digest(spec),
                    judge_resume=provenance)
    manifest_path.write_text(json.dumps(manifest))
    _, config, _ = read_recovery_inputs(tmp_path, here, source_id)
    assert config["judge_resume"] == provenance
    original_publish = llmops.publish
    monkeypatch.setattr(llmops, "publish", lambda *_: (_ for _ in ()).throw(RuntimeError("stopped")))
    attempt_id = str(uuid4())
    with pytest.raises(RuntimeError, match="stopped"):
        recover(config, attempt_id)
    _, next_config, _ = read_recovery_inputs(tmp_path, here, attempt_id)
    assert next_config["judge_resume"] == provenance
    monkeypatch.setattr(llmops, "publish", original_publish)
    result = recover(next_config)
    assert result["status"] == "completed" and result["model_api_calls"] == 0
    assert result["judge_resume"] == provenance


def test_judgement_recovery_rejects_missing_required_judge(source, monkeypatch, tmp_path):
    # A forged provenance cannot turn an unjudged historical capture into completed AI judgments.
    from govbiz_evaluation_contracts.execution_spec import digest, make_spec, read_release

    source_id, _ = source
    here = packaged_evidence_root(ops_flow.ROOT)
    _, _, inputs = read_recovery_inputs(tmp_path, here, source_id)
    folder = tmp_path / source_id
    capture = json.loads(inputs["capture"])
    capture.update(maxInputTokens=32768, maxOutputTokens=2000,
                   modelApiCalls=len(capture["cases"]), maxModelCalls=len(capture["cases"]))
    raw = json.dumps(capture).encode()
    (folder / "capture").mkdir()
    (folder / "capture/capture.json").write_bytes(raw)
    (folder / "reference-capture.json").write_bytes(inputs["reference_capture"])
    config = {"kind": "saved-answer-judgement", "source_run_id": str(uuid4()),
              "source_spec_sha256": "a" * 64, "capture_sha256": "b" * 64,
              "fixture_sha256": capture["fixtureSha256"],
              "reference_capture_sha256": sha256(inputs["reference_capture"]).hexdigest(), "approval_sha256": "c" * 64}
    provenance = {"source_run_id": config["source_run_id"], "source_spec_sha256": config["source_spec_sha256"],
                  "source_capture_sha256": config["capture_sha256"], "approval_sha256": config["approval_sha256"]}
    live = {"model": capture["model"], "max_input_tokens": 32768, "max_output_tokens": 2000,
            "max_model_calls": 5 * len(capture["cases"]), "faithfulness_enabled": True,
            "answer_relevancy_enabled": True}
    marker_path = folder / "request.json"
    marker = json.loads(marker_path.read_text())
    spec = make_spec(read_release(), marker["dataset_id"], "judge", live,
                     marker["candidate_capture_id"], marker["reference_capture_id"], recovery_config=config)
    marker.update(execution_mode="judge", live_config=live, recovery_config=config,
                  execution_spec=spec, execution_spec_sha256=digest(spec))
    marker_path.write_text(json.dumps(marker))
    manifest_path = folder / "evaluation/manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest.update(scope="fixed-answer-context-only", capture_sha256=sha256(raw).hexdigest(),
                    execution_spec_sha256=digest(spec), judge_resume=provenance)
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="Required judgment is incomplete"):
        read_recovery_inputs(tmp_path, here, source_id)
