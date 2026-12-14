"""관리자 자료의 무료 실행·출처·고정 입력 검증. 외부 모델과 등록 API는 호출하지 않는다."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from support_program_evidence.evaluators import evaluate
from pipelines.flows.support_program_evidence import capture as llmops
from support_program_evidence.reports import reporting
from pipelines.flows.support_program_evidence import flows as ops_flow
from govbiz_ai_runtime.config import LangfuseSettings
from govbiz_evaluation_contracts.catalog import DATASETS, get_dataset, managed_snapshot_context
from govbiz_evaluation_contracts.execution_spec import build_release, digest, make_spec, read_release, verify_spec
from govbiz_evaluation_contracts.managed_materials import build_snapshot, encoded, materialize, release_dataset


@pytest.fixture
def snapshot():
    return build_snapshot({
        "title": "관리자 작성 사업 평가", "description": "제공 근거의 지원 조건 확인",
        "documents": [{"id": "sample", "title": "예시 사업", "source_url": "https://example.com/notice",
                       "chunks": ["서울의 중소 제조기업을 지원합니다."]}],
        "cases": [{"id": "Q01", "document_id": "sample", "question": "지원 대상은 누구인가요?",
                   "expected_status": "ANSWERED", "expected_citation_orders": [0],
                   "reference_facts": ["서울 중소 제조기업"], "forbidden_claims": ["전국 모든 기업"],
                   "answer": {"text": "서울에 있는 중소 제조기업입니다.", "status": "ANSWERED", "citation_orders": [0]}}],
    }, f"managed-{uuid4().hex}-v1")


def specification(snapshot, mode="replay"):
    release = build_release(ops_flow.ROOT)
    dataset_id = snapshot["catalog"]["id"]
    release["datasets"][dataset_id] = release_dataset(snapshot)
    config = {}
    candidate = "manual"
    if mode == "live":
        from govbiz_evaluation_contracts.catalog import live_config
        with managed_snapshot_context(snapshot):
            config = live_config(dataset_id)
        candidate = "new-model-response"
    return make_spec(release, dataset_id, mode, config, candidate, "manual")


def loaded(snapshot, tmp_path):
    root = materialize(snapshot, tmp_path)
    fixture = root / snapshot["catalog"]["fixture"]
    capture = root / snapshot["catalog"]["captures"][0]["path"]
    return fixture, capture


def test_managed_material_without_forbidden_claims_runs_without_adding_a_semantic_pass(tmp_path):
    content = {
        "title": "선택 항목 평가", "description": "",
        "documents": [{"id": "doc-1", "title": "공고", "source_url": "",
                       "chunks": ["중소기업을 지원합니다."]}],
        "cases": [{"id": "Q01", "document_id": "doc-1", "question": "누가 신청하나요?",
                   "expected_status": "ANSWERED", "expected_citation_orders": [0],
                   "reference_facts": ["중소기업"], "forbidden_claims": [],
                   "answer": {"text": "중소기업입니다.", "status": "ANSWERED", "citation_orders": [0]}}],
    }
    snapshot = build_snapshot(content, f"managed-{uuid4().hex}-v1")
    fixture, capture = loaded(snapshot, tmp_path)
    result = evaluate.report(*evaluate.load_fixture(fixture), json.loads(capture.read_bytes()))
    assert result["cases"][0]["forbiddenClaims"] == []
    assert result["semanticFaithfulness"] is None
    assert result["semanticReviewRequired"] is True
    assert result["modelMeasured"] is False



def test_managed_optional_review_facts_are_preserved_without_a_semantic_pass(snapshot, tmp_path):
    fixture = deepcopy(snapshot["fixture"])
    fixture["cases"][0]["referenceFacts"] = []
    path = tmp_path / "fixture.json"
    raw = encoded(fixture)
    path.write_bytes(raw)
    capture = deepcopy(snapshot["capture"])
    capture["fixtureSha256"] = sha256(raw).hexdigest()

    result = evaluate.report(*evaluate.load_fixture(path), capture)
    assert result["cases"][0]["referenceFacts"] == []
    assert result["semanticFaithfulness"] is None
    assert result["semanticReviewRequired"] is True
    assert result["modelMeasured"] is False


@pytest.mark.parametrize("invalid", [[""], ["  "], [None], None])
def test_managed_review_facts_reject_invalid_values(snapshot, tmp_path, invalid):
    fixture = deepcopy(snapshot["fixture"])
    fixture["cases"][0]["referenceFacts"] = invalid
    path = tmp_path / "fixture.json"
    path.write_bytes(encoded(fixture))
    with pytest.raises(ValueError, match="referenceFacts required"):
        evaluate.load_fixture(path)


def test_non_managed_fixture_still_requires_review_facts(snapshot, tmp_path):
    fixture = deepcopy(snapshot["fixture"])
    fixture.update(schemaVersion="support-program-evidence-eval-v1", dataType="synthetic", referenceSource="ai-authored")
    fixture["cases"][0]["referenceFacts"] = []
    path = tmp_path / "fixture.json"
    path.write_bytes(encoded(fixture))
    with pytest.raises(ValueError, match="referenceFacts required"):
        evaluate.load_fixture(path)


def test_manual_answers_keep_honest_provenance_and_unknown_model_metrics(snapshot, tmp_path):
    fixture, capture = loaded(snapshot, tmp_path)
    result = reporting.load_results(fixture, capture)
    assert result["summary"]["referenceSource"] == "admin-authored"
    assert result["summary"]["dataType"] == "admin-provided"
    assert result["summary"]["measurementKind"] == "admin-entered-answer"
    assert result["summary"]["modelMeasured"] is False
    assert result["summary"]["statusAccuracy"] == 1
    assert result["frame"][["elapsed_ms", "input_tokens", "output_tokens"]].isna().all().all()
    payloads = reporting.score_payloads(result, LangfuseSettings())
    assert payloads
    assert all(item["metadata"]["record_kind"] == "admin-entered-answer" for item in payloads)
    assert all(item["metadata"]["reference_source"] == "admin-authored" for item in payloads)
    assert all("trace_id" not in item for item in payloads)


@pytest.mark.parametrize("mutation", [
    lambda c: c.update(model="gpt-6-luna"),
    lambda c: c.update(modelApiCalls=1),
    lambda c: c.update(promptSha256="a" * 64),
    lambda c: c.update(startedAt="2026-10-15T00:00:00Z"),
    lambda c: c.update(modelTimeoutSeconds=25),
    lambda c: c["cases"][0].update(elapsedMs=1),
    lambda c: c["cases"][0].update(traceId="a" * 32),
])
def test_manual_answers_cannot_claim_model_measurements(snapshot, tmp_path, mutation):
    fixture, _ = loaded(snapshot, tmp_path)
    capture = deepcopy(snapshot["capture"])
    mutation(capture)
    with pytest.raises(ValueError):
        evaluate.report(*evaluate.load_fixture(fixture), capture)


@pytest.mark.parametrize("change", ["fixture", "path", "candidate", "identity", "code"])
def test_managed_spec_rejects_changed_inputs_or_runner_code(snapshot, change):
    spec = specification(snapshot)
    actual = build_release(ops_flow.ROOT)
    if change == "fixture":
        spec["dataset"]["managed_snapshot"]["fixture"]["cases"][0]["question"] = "바뀐 질문"
    elif change == "path":
        spec["dataset"]["managed_snapshot"]["catalog"]["fixture"] = "../../private"
    elif change == "candidate":
        spec["candidate_sha256"] = "a" * 64
    elif change == "identity":
        spec["dataset_id"] = f"managed-{uuid4().hex}-v1"
    else:
        actual["pipeline"]["sha256"] = "b" * 64
    with pytest.raises(ValueError):
        verify_spec(spec, digest(spec), actual, dataset_id=spec["dataset_id"], mode="replay",
                    config={}, candidate_id="manual", reference_id="manual")


def test_managed_replay_generates_report_without_database_or_model(snapshot, tmp_path, monkeypatch, comparisons):
    spec = specification(snapshot)
    request_id = str(uuid4())
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setenv("LLMOPS_LIVE_ENABLED", "false")
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))
    monkeypatch.setattr(ops_flow.evaluate, "execute", lambda *a, **k: pytest.fail("No model calls"))
    monkeypatch.setattr(ops_flow, "BudgetClient", lambda *a, **k: pytest.fail("No paid reservation"))
    monkeypatch.setattr(ops_flow, "evaluate_capture", llmops.evaluate_capture.fn)
    monkeypatch.setattr(llmops, "prepare", llmops.prepare.fn)
    monkeypatch.setattr(llmops, "render", llmops.render.fn)
    monkeypatch.setattr(llmops, "publish", lambda current: [])
    result = ops_flow.evaluate_saved_capture.fn(
        request_id, snapshot["catalog"]["id"], "manual", "manual",
        execution_spec=spec, execution_spec_sha256=digest(spec),
    )
    folder = tmp_path / request_id
    assert result["status"] == "completed" and result["model_api_calls"] == 0
    assert not (folder / "evaluation/comparison.json").exists()
    assert not (folder / "evaluation/report.html").exists()
    comparison = comparisons[request_id]
    assert comparison["candidate_execution"]["measurement_kind"] == "admin-entered-answer"
    assert comparison["candidate_execution"]["prompt_sha256"] is None
    assert comparison["fixture_sha256"] == sha256(encoded(snapshot["fixture"])).hexdigest()
    assert comparison["candidate_execution"]["capture_sha256"] == sha256(encoded(snapshot["capture"])).hexdigest()
    with pytest.raises(FileExistsError):
        ops_flow.evaluate_saved_capture.fn(request_id, snapshot["catalog"]["id"], "manual", "manual",
                                          execution_spec=spec, execution_spec_sha256=digest(spec))


def test_managed_live_without_model_key_preserves_no_call_receipt(snapshot, tmp_path, monkeypatch):
    spec = specification(snapshot, "live")
    request_id = str(uuid4())
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    # 유료 실행 허용 여부는 Ops가 결정한다. 실행기 필수 설정은 로컬 환경과 분리한다.
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))
    monkeypatch.setattr(ops_flow.evaluate, "execute", lambda *a, **k: pytest.fail("No model calls"))
    monkeypatch.setattr(ops_flow, "BudgetClient", lambda *a, **k: pytest.fail("No paid reservation"))
    with pytest.raises(ValueError):
        ops_flow.evaluate_saved_capture.fn(
            request_id, snapshot["catalog"]["id"], "new-model-response", "manual", "live", spec["live_config"],
            execution_spec=spec, execution_spec_sha256=digest(spec),
        )
    assert json.loads((tmp_path / request_id / "preflight.json").read_bytes())["model_api_calls"] == 0


@pytest.mark.parametrize("missing", ["specification", "snapshot"])
def test_managed_replay_requires_snapshot_before_catalog_or_database_access(snapshot, tmp_path, monkeypatch, missing):
    spec = specification(snapshot)
    if missing == "snapshot":
        spec["dataset"].pop("managed_snapshot")
    else:
        spec = None
    request_id = str(uuid4())
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))
    monkeypatch.setattr(ops_flow, "evaluation_scope", lambda *a: pytest.fail("No catalog or database access"))
    monkeypatch.setattr(ops_flow, "build_release", lambda *a: pytest.fail("Missing inputs must fail before release lookup"))
    monkeypatch.setattr(ops_flow.evaluate, "execute", lambda *a, **k: pytest.fail("No model calls"))
    monkeypatch.setattr(ops_flow, "BudgetClient", lambda *a, **k: pytest.fail("No paid reservation"))
    with pytest.raises(ValueError, match="EXECUTION_SPEC_MISMATCH"):
        ops_flow.evaluate_saved_capture.fn(request_id, snapshot["catalog"]["id"], "manual", "manual",
            execution_spec=spec, execution_spec_sha256=digest(spec) if spec else None)
    receipt = json.loads((tmp_path / request_id / "preflight.json").read_bytes())
    assert receipt["phase"] == "before_model_call" and receipt["model_api_calls"] == 0


def test_managed_release_overlay_does_not_modify_static_catalog(snapshot):
    identifier = snapshot["catalog"]["id"]
    before = read_release()
    with managed_snapshot_context(snapshot):
        assert get_dataset(identifier) == snapshot["catalog"]
        release = read_release(identifier)
        assert release["datasets"][identifier] == release_dataset(snapshot)
        assert identifier not in DATASETS
        assert read_release() == before
        with pytest.raises(KeyError):
            get_dataset(f"managed-{uuid4().hex}-v1")
    assert read_release() == before


def test_database_json_key_order_preserves_hashes_and_request_contract(snapshot, tmp_path):
    # MySQL JSON 저장·조회는 객체 키 순서를 보존하지 않아도 입력 파일 해시는 같아야 한다.
    reordered = json.loads(json.dumps(snapshot, ensure_ascii=False, sort_keys=True))
    assert list(reordered["fixture"]) != list(snapshot["fixture"])
    assert release_dataset(reordered) == release_dataset(snapshot)
    fixture, capture = loaded(reordered, tmp_path)
    result = reporting.load_results(fixture, capture)
    assert result["summary"]["completed"] is True
    assert result["capture_sha256"] == sha256(encoded(snapshot["capture"])).hexdigest()


def test_managed_replay_can_reuse_reviewed_source_and_recover_report(snapshot, tmp_path, monkeypatch):
    from govbiz_evaluation_contracts import recovery_inputs

    release = build_release(ops_flow.ROOT)
    dataset_id = snapshot["catalog"]["id"]
    release["datasets"][dataset_id] = release_dataset(snapshot)
    monkeypatch.setattr(recovery_inputs, "read_release", lambda *args: release)
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setenv("LLMOPS_LIVE_ENABLED", "false")
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))
    monkeypatch.setattr(ops_flow.evaluate, "execute", lambda *a, **k: pytest.fail("No model calls"))
    monkeypatch.setattr(ops_flow, "BudgetClient", lambda *a, **k: pytest.fail("No paid reservation"))
    monkeypatch.setattr(ops_flow, "evaluate_capture", llmops.evaluate_capture.fn)
    monkeypatch.setattr(llmops, "prepare", llmops.prepare.fn)
    monkeypatch.setattr(llmops, "render", llmops.render.fn)
    monkeypatch.setattr(llmops, "publish", lambda current: [])
    source_id = str(uuid4())
    source_spec = make_spec(release, dataset_id, "replay", {}, "manual", "manual")
    ops_flow.evaluate_saved_capture.fn(source_id, dataset_id, "manual", "manual",
        execution_spec=source_spec, execution_spec_sha256=digest(source_spec))

    # 검토된 동일 버전의 기존 수동 답변을 기준으로 고정할 때 원본 바이트를 보존한다.
    reference_config = {"run_id": source_id,
        "fixture_sha256": release["datasets"][dataset_id]["fixture_sha256"],
        "capture_sha256": release["datasets"][dataset_id]["captures"]["manual"]}
    reference_id = f"run:{source_id}"
    spec = make_spec(release, dataset_id, "replay", {}, "manual", reference_id, reference_config)
    request_id = str(uuid4())
    ops_flow.evaluate_saved_capture.fn(request_id, dataset_id, "manual", reference_id,
        reference_config=reference_config, execution_spec=spec, execution_spec_sha256=digest(spec))
    assert (tmp_path / request_id / "reference-capture.json").read_bytes() == encoded(snapshot["capture"])

    # 후처리 재계산은 이미 완료된 응답 바이트를 복사하고 모델 경로를 거치지 않는다.
    with managed_snapshot_context(snapshot):
        _, recovery_config, _ = recovery_inputs.read_recovery_inputs(
            tmp_path, tmp_path, source_id,
            evidence_reader=lambda name: encoded(snapshot["fixture" if name.endswith("fixture.json") else "capture"]),
        )
    recovery_spec = make_spec(release, dataset_id, "recovery", {}, "manual", "manual",
                             recovery_config=recovery_config)
    recovery_id = str(uuid4())
    result = ops_flow.evaluate_saved_capture.fn(recovery_id, dataset_id, "manual", "manual", "recovery",
        recovery_config=recovery_config, execution_spec=recovery_spec, execution_spec_sha256=digest(recovery_spec))
    assert result["status"] == "completed" and result["model_api_calls"] == 0
    assert (tmp_path / recovery_id / "capture/capture.json").read_bytes() == encoded(snapshot["capture"])
    assert (tmp_path / recovery_id / "recovery-fixture.json").read_bytes() == encoded(snapshot["fixture"])


def test_stored_response_reassessment_preserves_source_and_never_calls_model(snapshot, tmp_path, monkeypatch, comparisons):
    from govbiz_evaluation_contracts import recovery_inputs

    dataset_id = snapshot["catalog"]["id"]
    source_id = str(uuid4())
    source = tmp_path / source_id
    (source / "capture").mkdir(parents=True)
    (source / "evaluation").mkdir()
    materialize(snapshot, source / "inputs")
    release = build_release(ops_flow.ROOT)
    release["datasets"][dataset_id] = release_dataset(snapshot)
    source_spec = specification(snapshot, "live")
    config = source_spec["live_config"]
    capture = deepcopy(snapshot["capture"])
    capture.update(schemaVersion="support-program-evidence-capture-v1",
        model=config["model"], modelApiCalls=1, maxModelCalls=1,
        maxInputTokens=config["max_input_tokens"], maxOutputTokens=config["max_output_tokens"],
        modelTimeoutSeconds=30, runTimeoutSeconds=60,
        promptSha256=source_spec["generation"]["prompt_sha256"],
        runnerSha256=source_spec["generation"]["files"]["evaluation/support-program-evidence/evaluate.py"],
        apiResponses=[{"httpStatus": 200, "responseStatus": "completed", "usage": {
            "input_tokens": 10, "output_tokens": 5, "total_tokens": 15}}])
    capture["cases"][0]["apiResponseIndexes"] = [0]
    capture_raw = encoded(capture)
    (source / "capture/capture.json").write_bytes(capture_raw)
    marker = {"request_id": source_id, "prefect_flow_run_id": str(uuid4()), "dataset_id": dataset_id,
        "candidate_capture_id": "new-model-response", "reference_capture_id": "manual",
        "execution_mode": "live", "live_config": config, "reference_config": {},
        "execution_spec": source_spec, "execution_spec_sha256": digest(source_spec)}
    (source / "request.json").write_text(json.dumps(marker), encoding="utf-8")
    manifest = {"status": "failed", "stage": "publish", "scope": "fixed-answer-context-only",
        "evaluator_version": "a" * 64, "execution_spec_sha256": digest(source_spec),
        "model_api_calls": 0, "fixture_sha256": snapshot["catalog"]["fixture_sha256"],
        "capture_sha256": sha256(capture_raw).hexdigest(),
        "reference_capture_sha256": sha256(encoded(snapshot["capture"])).hexdigest()}
    source_manifest = json.dumps(manifest).encode()
    (source / "evaluation/manifest.json").write_bytes(source_manifest)
    monkeypatch.setattr(recovery_inputs, "read_release", lambda *args: release)
    with managed_snapshot_context(snapshot):
        with pytest.raises(ValueError, match="incompatible"):
            recovery_inputs.read_recovery_inputs(tmp_path, source / "inputs", source_id)
        _, recovery_config, _ = recovery_inputs.read_recovery_inputs(tmp_path, source / "inputs", source_id, reassessment=True)
    assert recovery_config["source_evaluator_version"] == "a" * 64
    assert recovery_config["evaluator_version"] == release["evaluation"]["version"]
    # Changed response bytes cannot be substituted after the original manifest was written.
    (source / "capture/capture.json").write_bytes(capture_raw + b" ")
    with managed_snapshot_context(snapshot), pytest.raises(ValueError, match="Recovery input changed"):
        recovery_inputs.read_recovery_inputs(tmp_path, source / "inputs", source_id, reassessment=True)
    (source / "capture/capture.json").write_bytes(capture_raw)
    # Even if an altered capture hash is copied into a forged manifest, incomplete usage is rejected.
    altered = deepcopy(capture)
    altered["apiResponses"][0]["usage"]["total_tokens"] = 0
    altered_raw = encoded(altered)
    (source / "capture/capture.json").write_bytes(altered_raw)
    altered_manifest = {**manifest, "capture_sha256": sha256(altered_raw).hexdigest()}
    (source / "evaluation/manifest.json").write_text(json.dumps(altered_manifest), encoding="utf-8")
    with managed_snapshot_context(snapshot), pytest.raises(ValueError, match="usage is incomplete"):
        recovery_inputs.read_recovery_inputs(tmp_path, source / "inputs", source_id, reassessment=True)
    (source / "capture/capture.json").write_bytes(capture_raw)
    (source / "evaluation/manifest.json").write_bytes(source_manifest)
    recovery_spec = make_spec(release, dataset_id, "recovery", {}, "new-model-response", "manual", recovery_config=recovery_config)
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))
    monkeypatch.setattr(ops_flow, "EVALUATOR_VERSION", recovery_spec["evaluation"]["version"])
    monkeypatch.setattr(ops_flow.evaluate, "execute", lambda *a, **k: pytest.fail("No model calls"))
    monkeypatch.setattr(ops_flow, "BudgetClient", lambda *a, **k: pytest.fail("No paid reservation"))
    def fake_evaluate(fixture, capture, reference, out, **kwargs):
        assert kwargs["reassessment"] == {
            "source_run_id": source_id, "source_evaluator_version": "a" * 64,
            "source_approved_evaluator_version": source_spec["evaluation"]["version"],
            "target_evaluator_version": release["evaluation"]["version"],
        }
        folder = out
        folder.mkdir(parents=True)
        result = {"status": "completed", "model_api_calls": 0, "evaluator_version": release["evaluation"]["version"]}
        ops_flow.write_json(folder / "manifest.json", result)
        return {**result, "comparison": {"completed": True}}
    monkeypatch.setattr(ops_flow, "evaluate_capture", fake_evaluate)
    # A long-lived worker must not evaluate with an unapproved in-memory version.
    monkeypatch.setattr(ops_flow, "EVALUATOR_VERSION", "b" * 64)
    with pytest.raises(ValueError, match="EXECUTION_SPEC_MISMATCH"):
        ops_flow.evaluate_saved_capture.fn(str(uuid4()), dataset_id, "new-model-response", "manual", "recovery",
            recovery_config=recovery_config, execution_spec=recovery_spec, execution_spec_sha256=digest(recovery_spec))
    monkeypatch.setattr(ops_flow, "EVALUATOR_VERSION", recovery_spec["evaluation"]["version"])
    attempt = str(uuid4())
    result = ops_flow.evaluate_saved_capture.fn(attempt, dataset_id, "new-model-response", "manual", "recovery",
        recovery_config=recovery_config, execution_spec=recovery_spec, execution_spec_sha256=digest(recovery_spec))
    assert result["model_api_calls"] == 0
    provenance = json.loads((tmp_path / attempt / "evaluation/manifest.json").read_bytes())["reassessment"]
    assert provenance["source_run_id"] == source_id
    assert provenance["source_evaluator_version"] == "a" * 64
    assert provenance["evaluator_version"] == release["evaluation"]["version"]
    assert (source / "evaluation/manifest.json").read_bytes() == source_manifest
    assert (tmp_path / attempt / "capture/capture.json").read_bytes() == capture_raw

    # Exercise the real scorer on the verified old answer, without invoking a judge
    # or fabricating its missing historical scores.
    from pipelines.flows.support_program_evidence import capture as capture_flow
    from support_program_evidence.reports import reporting
    monkeypatch.setattr(ops_flow, "evaluate_capture", capture_flow.evaluate_capture.fn)
    monkeypatch.setattr(capture_flow, "prepare", capture_flow.prepare.fn)
    monkeypatch.setattr(capture_flow, "render", capture_flow.render.fn)
    monkeypatch.setattr(capture_flow, "publish", lambda current: [])
    monkeypatch.setattr(capture_flow, "EVALUATOR_VERSION", release["evaluation"]["version"])
    monkeypatch.setattr(reporting, "EVALUATOR_VERSION", release["evaluation"]["version"])
    monkeypatch.setenv("LLMOPS_WORK_DIR", str(tmp_path / "locks"))
    scored = str(uuid4())
    result = ops_flow.evaluate_saved_capture.fn(scored, dataset_id, "new-model-response", "manual", "recovery",
        recovery_config=recovery_config, execution_spec=recovery_spec, execution_spec_sha256=digest(recovery_spec))
    assert result["status"] == "completed" and result["model_api_calls"] == 0
    comparison = comparisons[scored]
    assert comparison["semantic_faithfulness"] == "unmeasured"
    assert comparison["semantic_answer_relevancy"] == "unmeasured"
    assert (tmp_path / scored / "capture/capture.json").read_bytes() == capture_raw
    assert (source / "evaluation/manifest.json").read_bytes() == source_manifest


def test_database_managed_replay_and_recovery_without_run_files(snapshot, tmp_path, monkeypatch):
    from govbiz_evaluation_contracts import recovery_inputs
    from hashlib import sha256

    records = {}
    reports = {}
    class Artifacts:
        def __init__(self, run_id, flow_id, spec_hash):
            self.run_id = run_id
            records.setdefault(run_id, {})
        def claim(self):
            pass
        def put(self, name, raw):
            records[self.run_id][name] = raw
            return sha256(raw).hexdigest()
        def get(self, run_id, name):
            return records[run_id][name]
        def put_comparison(self, report):
            reports[self.run_id] = report
        def finish_journal(self, inventory):
            assert inventory == {name: sha256(raw).hexdigest() for name, raw in records[self.run_id].items()}

    release = build_release(ops_flow.ROOT)
    dataset_id = snapshot["catalog"]["id"]
    release["datasets"][dataset_id] = release_dataset(snapshot)
    monkeypatch.setattr(recovery_inputs, "read_release", lambda *args: release)
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setattr(ops_flow, "flow_run", SimpleNamespace(id=str(uuid4())))
    monkeypatch.setattr(ops_flow, "ArtifactClient", Artifacts)
    monkeypatch.setattr(ops_flow, "evaluate_capture", llmops.evaluate_capture.fn)
    monkeypatch.setattr(llmops, "prepare", llmops.prepare.fn)
    monkeypatch.setattr(llmops, "render", llmops.render.fn)
    monkeypatch.setattr(llmops, "publish", lambda current: [])
    source = str(uuid4())
    spec = make_spec(release, dataset_id, "replay", {}, "manual", "manual")
    result = ops_flow.evaluate_saved_capture.fn(source, dataset_id, "manual", "manual",
        execution_spec=spec, execution_spec_sha256=digest(spec))
    assert result["status"] == "completed"
    assert reports[source]["evaluation_run_id"] == result["evaluation_run_id"]
    assert "evaluation/comparison.json" not in records[source]
    with managed_snapshot_context(snapshot):
        _, config, _ = recovery_inputs.read_recovery_inputs(
            tmp_path, tmp_path, source,
            artifact_reader=lambda name: records[source][name],
            evidence_reader=lambda name: encoded(snapshot["fixture" if name.endswith("fixture.json") else "capture"]))
    recovery = str(uuid4())
    spec = make_spec(release, dataset_id, "recovery", {}, "manual", "manual", recovery_config=config)
    result = ops_flow.evaluate_saved_capture.fn(recovery, dataset_id, "manual", "manual", "recovery",
        recovery_config=config, execution_spec=spec, execution_spec_sha256=digest(spec))
    assert result["status"] == "completed"
    assert records[recovery]["capture/capture.json"] == encoded(snapshot["capture"])
    assert records[recovery]["recovery-fixture.json"] == encoded(snapshot["fixture"])
    assert list(tmp_path.iterdir()) == []
