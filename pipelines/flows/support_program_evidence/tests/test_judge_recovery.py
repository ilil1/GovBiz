"""저장 답변 재사용은 원본 승인·응답 증거·고정 자료를 함께 확인한다."""
import json
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from pipelines.flows.support_program_evidence import flows


class SourceArtifacts:
    def __init__(self, source_id, entries):
        self.source_id, self.entries = source_id, entries

    def get(self, run_id, name):
        assert run_id == self.source_id
        return self.entries[name]


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def build_source(tmp_path, monkeypatch):
    source_fixture = Path(__file__).resolve().parents[4] / "pipelines/evals/support_program_evidence/datasets/fixture.json"
    (tmp_path / "fixture.json").write_bytes(source_fixture.read_bytes())
    reference = b'{"reference":true}'
    (tmp_path / "reference.json").write_bytes(reference)
    fixture, prepared, fixture_hash = flows.evaluate.load_fixture(tmp_path / "fixture.json")
    case, request = prepared[0]
    dataset = {"id": "dataset", "fixture": "fixture.json", "case_ids": [case["id"]]}
    monkeypatch.setattr(flows, "selection", lambda *_: (dataset, {}, {"path": "reference.json"}))
    model, source_id, flow_id = "test-model", str(uuid4()), str(uuid4())
    selection = {"answer": "검증용 답변", "answerStatus": case["expectedStatus"],
                 "citationChunkIndexes": case["expectedCitationOrders"]}
    selected = flows.evaluate.SupportProgramEvidenceAnswerSelection.model_validate(selection)
    answer = flows.evaluate.SupportProgramEvidenceAnswerResponse(
        answer=selected.answer, answerStatus=selected.answer_status,
        citationChunkIds=[request.chunks[i].id for i in selected.citation_chunk_indexes],
    ).model_dump(by_alias=True, mode="json")
    text = json.dumps(selection, ensure_ascii=False)
    request_hash = flows.evaluate.request_digest(request)
    prompt_hash, runner_hash = "a" * 64, "b" * 64
    live = {"model": model, "max_input_tokens": 32768, "max_output_tokens": 2000}
    spec = {"generation": {"prompt_sha256": prompt_hash,
                           "files": {"evaluation/support-program-evidence/evaluate.py": runner_hash},
                           "settings": {"max_input_tokens": 32768, "max_output_tokens": 2000}},
            "dataset": {"fixture_sha256": fixture_hash, "case_ids": [case["id"]]},
            "execution_mode": "live", "evaluation_scope": "fixed-answer-context-only", "live_config": live}
    spec_hash = flows.digest(spec)
    marker = {"request_id": source_id, "dataset_id": "dataset", "candidate_capture_id": "candidate",
              "reference_capture_id": "reference", "reference_config": {}, "execution_mode": "live",
              "live_config": live, "execution_spec": spec, "execution_spec_sha256": spec_hash,
              "prefect_flow_run_id": flow_id}
    capture = {"schemaVersion": "support-program-evidence-capture-v1", "scope": "fixed-answer-context-only",
               "fixtureSha256": fixture_hash, "promptSha256": prompt_hash, "runnerSha256": runner_hash,
               "model": model, "maxInputTokens": 32768, "maxOutputTokens": 2000,
               "modelApiCalls": 1, "maxModelCalls": 1,
               "modelTimeoutSeconds": 25, "runTimeoutSeconds": 30, "completed": True,
               "caseIds": [case["id"]], "cases": [{"caseId": case["id"], "requestSha256": request_hash,
                   "outcome": "success", "response": answer, "apiResponseIndexes": [0]}],
               "apiResponses": [{"httpStatus": 200, "responseStatus": "completed", "responseId": "resp_test",
                   "hasRefusal": False, "outputTextTruncated": False, "outputTexts": [text]}]}
    receipt = {"payload": {"version": 3, "run_id": source_id, "sequence": 0, "flow_id": flow_id,
                           "spec_hash": spec_hash, "operation_id": f"answer:{case['id']}",
                           "request_sha256": request_hash, "output_sha256": sha256(text.encode()).hexdigest(),
                           "response_id": "resp_test"}}
    entries = {"request.json": encode(marker), "capture/capture.json": encode(capture),
               "capture/usage-0.json": encode(receipt)}
    config = {"kind": "saved-answer-judgement", "source_run_id": source_id, "source_spec_sha256": spec_hash,
              "source_request_sha256": sha256(entries["request.json"]).hexdigest(),
              "capture_sha256": sha256(entries["capture/capture.json"]).hexdigest(), "fixture_sha256": fixture_hash,
              "reference_capture_sha256": sha256(reference).hexdigest(),
              "receipt_sha256": [sha256(entries["capture/usage-0.json"]).hexdigest()]}
    return config, entries, live


def test_verified_answer_and_reference_are_copied_without_model_call(tmp_path, monkeypatch):
    config, entries, live = build_source(tmp_path, monkeypatch)
    output = tmp_path / "output"
    output.mkdir()
    result = flows.prepare_judge_recovery(output, "dataset", "candidate", "reference", {}, config, tmp_path,
                                          SourceArtifacts(config["source_run_id"], entries), live)
    assert result[2].read_bytes() == entries["capture/capture.json"]
    assert result[3].read_bytes() == (tmp_path / "reference.json").read_bytes()


@pytest.mark.parametrize("changed", ["output", "answer", "operation", "request", "sequence_bool", "response_index_bool", "call_count_bool"])
def test_changed_answer_or_approval_evidence_is_rejected(tmp_path, monkeypatch, changed):
    config, entries, live = build_source(tmp_path, monkeypatch)
    capture = json.loads(entries["capture/capture.json"])
    receipt = json.loads(entries["capture/usage-0.json"])
    if changed == "output":
        capture["apiResponses"][0]["outputTexts"][0] += " "
    elif changed == "answer":
        capture["cases"][0]["response"]["answer"] = "변조된 답변"
    elif changed == "operation":
        receipt["payload"]["operation_id"] = "answer:other"
    elif changed == "sequence_bool":
        receipt["payload"]["sequence"] = False
    elif changed == "response_index_bool":
        capture["cases"][0]["apiResponseIndexes"] = [False]
    elif changed == "call_count_bool":
        capture["modelApiCalls"] = True
    else:
        receipt["payload"]["request_sha256"] = "0" * 64
    entries["capture/capture.json"] = encode(capture)
    entries["capture/usage-0.json"] = encode(receipt)
    config["capture_sha256"] = sha256(entries["capture/capture.json"]).hexdigest()
    config["receipt_sha256"] = [sha256(entries["capture/usage-0.json"]).hexdigest()]
    output = tmp_path / "output"
    output.mkdir()
    with pytest.raises(ValueError):
        flows.prepare_judge_recovery(output, "dataset", "candidate", "reference", {}, config, tmp_path,
                                     SourceArtifacts(config["source_run_id"], entries), live)


def test_judge_flow_runs_only_approved_judges_without_new_answer(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from support_program_evidence.integrations import faithfulness, answer_relevancy

    events = []
    fixture = tmp_path / "fixture.json"
    reference = tmp_path / "reference.json"
    fixture.write_bytes(b"fixture")
    reference.write_bytes(b"reference")
    capture_raw = b'{"completed":true,"cases":[]}'
    config = {"model": "test-model", "fixture_sha256": sha256(b"fixture").hexdigest(),
              "faithfulness_enabled": True, "faithfulness_version": faithfulness.VERSION,
              "answer_relevancy_enabled": True, "answer_relevancy_version": answer_relevancy.VERSION}
    recovery = {"source_run_id": str(uuid4()), "source_spec_sha256": "a" * 64,
                "capture_sha256": sha256(capture_raw).hexdigest(), "approval_sha256": "c" * 64}
    spec = {"dataset": {"fixture_sha256": config["fixture_sha256"], "case_ids": ["case-1"]},
            "candidate_sha256": recovery["capture_sha256"], "reference_sha256": sha256(b"reference").hexdigest(),
            "evaluation": {"version": flows.EVALUATOR_VERSION}}
    def prepare(output, *_args):
        (output / "capture").mkdir()
        target = output / "capture/capture.json"
        target.write_bytes(capture_raw)
        return {"case_ids": ["case-1"]}, fixture, target, reference, [("case", "request")], config["fixture_sha256"]
    class Budget:
        def __init__(self, *_args): pass
        def claim(self): events.append("claim")
        def close(self): events.append("close")
    def judge_faithfulness(*_args, sequence_base):
        events.append(("faithfulness", sequence_base))
    def judge_relevancy(*_args, sequence_base):
        events.append(("relevancy", sequence_base))
    def report(*_args, **kwargs):
        events.append(("report", kwargs["judge_resume"]))
        return {"status": "completed"}
    monkeypatch.setenv("OPENAI_API_KEY", "offline-only")
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path / "results"))
    monkeypatch.setattr(flows, "flow_run", SimpleNamespace(id=str(uuid4())))
    monkeypatch.setattr(flows, "task", lambda **_kwargs: lambda fn: fn)
    monkeypatch.setattr(flows, "packaged_evidence_root", lambda _root: tmp_path)
    monkeypatch.setattr(flows, "verify_spec", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(flows, "build_release", lambda *_args: {})
    monkeypatch.setattr(flows, "prepare_judge_recovery", prepare)
    monkeypatch.setattr(flows, "load_results", lambda *_args: {"summary": {"completed": True}})
    monkeypatch.setattr(flows, "BudgetClient", Budget)
    monkeypatch.setattr(flows.evaluate, "execute", lambda *_args, **_kwargs: pytest.fail("answer generation was called"))
    monkeypatch.setattr(faithfulness, "evaluate_faithfulness", judge_faithfulness)
    monkeypatch.setattr(answer_relevancy, "evaluate_answer_relevancy", judge_relevancy)
    monkeypatch.setattr(flows, "evaluate_capture", report)
    result = flows._evaluate_saved_capture(str(uuid4()), "dataset", "candidate", "reference", "judge",
                                            config, {}, recovery, spec, "d" * 64)
    assert result["status"] == "completed"
    assert events[:4] == ["claim", ("faithfulness", 0), ("relevancy", 3), "close"]
    assert events[4][1] == {"source_run_id": recovery["source_run_id"],
                            "source_spec_sha256": "a" * 64,
                            "source_capture_sha256": recovery["capture_sha256"], "approval_sha256": "c" * 64}
