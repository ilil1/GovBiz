"""Ops 평가 요청. 명시적으로 승인한 live 실행만 새 응답을 생성한다."""

import asyncio
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from urllib.parse import urlsplit
from uuid import UUID

import httpx

ROOT = None  # 명시적인 소스 검증에서만 checkout 경로를 지정한다.

from govbiz_evaluation_contracts.resources import evidence_root as archive_root

from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from prefect.runtime import flow_run
from support_program_evidence.evaluators import evaluate
from support_program_evidence.integrations.budget_client import BudgetClient, BudgetUnavailable
from support_program_evidence.integrations.artifact_client import ArtifactClient
from pipelines.orchestration.memory_results import MemoryResults, flush_results
from support_program_evidence.reports.reporting import EVALUATOR_VERSION, load_results, write_json
from pipelines.orchestration.capture import evaluate_capture

from govbiz_evaluation_contracts.catalog import LEGACY_DATASET_ID, selection, validate_execution, validate_reference_config
from govbiz_evaluation_contracts.recovery_inputs import read_recovery_inputs
from govbiz_evaluation_contracts.execution_spec import (
    ExecutionSpecMismatch, build_release, digest, file_digest, verify_spec,
)
from govbiz_evaluation_contracts.catalog import RAG_SCOPE, evaluation_scope
from govbiz_evaluation_contracts.catalog import managed_snapshot_context
from govbiz_evaluation_contracts.managed_materials import encoded, validate_snapshot

DATASET_ID = LEGACY_DATASET_ID


def reviewed_reference(dataset_id, config, here, artifact_client):
    """요청 접수 때 고정한 기준 응답을 Ops에서 읽는다."""
    def read(name):
        return artifact_client.get(config["run_id"], name)
    marker = json.loads(read("request.json"))
    manifest = json.loads(read("evaluation/manifest.json"))
    evaluate.require(marker["request_id"] == config["run_id"] and marker["dataset_id"] == dataset_id,
                     "Reference dataset differs")
    evaluate.require(manifest["status"] == "completed" and
                     manifest["capture_sha256"] == config["capture_sha256"] and
                     manifest["fixture_sha256"] == config["fixture_sha256"], "Reference result differs")
    if marker.get("execution_mode", "replay") in {"live", "recovery"}:
        raw = read("capture/capture.json")
    else:
        _, candidate, _ = selection(dataset_id, marker.get("candidate_capture_id", DATASET_ID),
                                     marker.get("reference_capture_id", DATASET_ID))
        path = (here / candidate["path"]).resolve()
        if not isinstance(here, MemoryResults):
            evaluate.require(path.is_relative_to(here), "Reference path escapes catalog")
        raw = path.read_bytes()
    evaluate.require(sha256(raw).hexdigest() == config["capture_sha256"], "Reference capture changed")
    return raw


def prepare_recovery(output, dataset_id, candidate_id, reference_id, reference_config, config, *, evidence_root=None, artifact_client):
    """완료 응답의 고정 바이트만 복사한다. 모델 실행 경로를 호출하지 않는다."""
    here = evidence_root or archive_root(ROOT)
    marker, expected, inputs = read_recovery_inputs(
        output.parent, here, config["source_run_id"],
        artifact_reader=lambda name: artifact_client.get(config["source_run_id"], name),
        evidence_reader=(lambda name: (here / name).read_bytes()) if hasattr(here, "files") else None,
        reassessment=config.get("reassessment_kind") == "stored-response-reassessment",
    )
    evaluate.require(config == expected, "Recovery inputs changed after dispatch")
    evaluate.require(
        marker["dataset_id"] == dataset_id and marker["candidate_capture_id"] == candidate_id
        and marker["reference_capture_id"] == reference_id
        and marker.get("reference_config", {}) == reference_config,
        "Recovery selection differs from source",
    )
    (output / "capture").mkdir()
    paths = (output / "recovery-fixture.json", output / "capture/capture.json",
             output / "reference-capture.json")
    for path, name in zip(paths, ("fixture", "capture", "reference_capture")):
        path.write_bytes(inputs[name])
    return paths


def prepare_judge_recovery(output, dataset_id, candidate_id, reference_id, reference_config, config, here, artifact_client, judge_config):
    """원본 답변과 승인된 증거를 재검증해 판정 전용 실행의 입력을 고정한다."""
    evaluate.require(config.get("kind") == "saved-answer-judgement",
                     "Saved answer evidence is unavailable")
    source_id = str(UUID(config["source_run_id"]))

    def read(name, expected):
        raw = artifact_client.get(source_id, name)
        evaluate.require(sha256(raw).hexdigest() == expected, "Saved answer evidence changed")
        return raw

    marker = json.loads(read("request.json", config["source_request_sha256"]))
    source_spec = marker.get("execution_spec")
    evaluate.require(marker.get("request_id") == source_id and marker.get("dataset_id") == dataset_id
                     and marker.get("execution_mode") == "live"
                     and marker.get("candidate_capture_id") == candidate_id
                     and marker.get("reference_capture_id") == reference_id
                     and marker.get("reference_config", {}) == reference_config
                     and isinstance(source_spec, dict)
                     and digest(source_spec) == config["source_spec_sha256"] == marker.get("execution_spec_sha256"),
                     "Source approval changed")
    raw_capture = read("capture/capture.json", config["capture_sha256"])
    capture = json.loads(raw_capture)
    generation = source_spec.get("generation")
    source_live = marker.get("live_config")
    evaluate.require(isinstance(generation, dict) and isinstance(source_live, dict)
                     and source_spec.get("live_config") == source_live
                     and source_spec.get("execution_mode") == "live"
                     and source_spec.get("evaluation_scope") == "fixed-answer-context-only"
                     and capture.get("model") == source_live.get("model") == judge_config.get("model")
                     and capture.get("promptSha256") == generation.get("prompt_sha256")
                     and capture.get("runnerSha256") == generation.get("files", {}).get(
                         "evaluation/support-program-evidence/evaluate.py")
                     and capture.get("maxInputTokens") == source_live.get("max_input_tokens") == judge_config.get("max_input_tokens")
                     and capture.get("maxOutputTokens") == source_live.get("max_output_tokens") == judge_config.get("max_output_tokens"),
                     "Saved answer generation differs from its approval")
    dataset, _, reference = selection(dataset_id, candidate_id, reference_id)
    fixture_path = here / dataset["fixture"]
    fixture, prepared, fixture_hash = evaluate.load_fixture(fixture_path)
    prepared = evaluate.select_cases(prepared, dataset["case_ids"])
    evaluate.require(fixture_hash == config["fixture_sha256"]
                     and source_spec.get("dataset", {}).get("fixture_sha256") == fixture_hash
                     and source_spec.get("dataset", {}).get("case_ids") == dataset["case_ids"]
                     and generation.get("settings", {}).get("max_input_tokens") == source_live.get("max_input_tokens")
                     and generation.get("settings", {}).get("max_output_tokens") == source_live.get("max_output_tokens"),
                     "Saved answer fixture or approved limits changed")
    evaluate.require(capture.get("completed") is True and capture.get("caseIds") == dataset["case_ids"]
                     and type(capture.get("modelApiCalls")) is int and capture["modelApiCalls"] == len(prepared)
                     and type(capture.get("maxModelCalls")) is int and capture["maxModelCalls"] == len(prepared)
                     and len(capture.get("cases", [])) == len(prepared)
                     and len(capture.get("apiResponses", [])) == len(prepared)
                     and len(config["receipt_sha256"]) == len(prepared), "Saved answers are incomplete")
    evaluate.require(evaluate.report(fixture, prepared, fixture_hash, capture)["completed"] is True,
                     "Saved answer capture is invalid")
    for index, ((case, request), record, observation, receipt_hash) in enumerate(
        zip(prepared, capture["cases"], capture["apiResponses"], config["receipt_sha256"], strict=True)
    ):
        receipt = json.loads(read(f"capture/usage-{index}.json", receipt_hash))
        payload = receipt["payload"]
        texts = observation.get("outputTexts")
        evaluate.require(record.get("caseId") == case["id"] and record.get("outcome") == "success"
                         and record.get("requestSha256") == evaluate.request_digest(request)
                         and record.get("apiResponseIndexes") == [index]
                         and type(record["apiResponseIndexes"][0]) is int
                         and type(observation.get("httpStatus")) is int and observation["httpStatus"] == 200 and observation.get("responseStatus") == "completed"
                         and observation.get("hasRefusal") is False and observation.get("outputTextTruncated") is False
                         and isinstance(texts, list) and len(texts) == 1 and isinstance(texts[0], str)
                         and payload.get("version") == 3 and payload.get("run_id") == source_id
                         and type(payload.get("sequence")) is int and payload["sequence"] == index
                         and payload.get("flow_id") == marker.get("prefect_flow_run_id")
                         and payload.get("spec_hash") == config["source_spec_sha256"]
                         and payload.get("operation_id") == f"answer:{case['id']}"
                         and payload.get("request_sha256") == record["requestSha256"]
                         and payload.get("output_sha256") == sha256(texts[0].encode("utf-8")).hexdigest()
                         and payload.get("response_id") == observation.get("responseId"),
                         "Saved answer evidence does not match")
        selection_value = evaluate.SupportProgramEvidenceAnswerSelection.model_validate(json.loads(texts[0]))
        evaluate.require(all(item < len(request.chunks) for item in selection_value.citation_chunk_indexes),
                         "Saved answer cites unknown evidence")
        answer = evaluate.SupportProgramEvidenceAnswerResponse(
            answer=selection_value.answer, answerStatus=selection_value.answer_status,
            citationChunkIds=[request.chunks[item].id for item in selection_value.citation_chunk_indexes],
        )
        evaluate.require(answer.model_dump(by_alias=True, mode="json") == record.get("response"),
                         "Saved answer does not match signed output")
    if reference_config:
        reference_raw = read("reference-capture.json", config["reference_capture_sha256"])
    else:
        reference_raw = (here / reference["path"]).read_bytes()
        evaluate.require(sha256(reference_raw).hexdigest() == config["reference_capture_sha256"],
                         "Saved answer reference changed")
    (output / "capture").mkdir()
    capture_path = output / "capture/capture.json"
    reference_path = output / "reference-capture.json"
    capture_path.write_bytes(raw_capture)
    reference_path.write_bytes(reference_raw)
    return dataset, fixture_path, capture_path, reference_path, prepared, fixture_hash


def _evaluate_saved_capture(
    request_id: str, dataset_id: str,
    candidate_capture_id: str = DATASET_ID, reference_capture_id: str = DATASET_ID,
    execution_mode: str = "replay", live_config: dict | None = None,
    reference_config: dict | None = None,
    recovery_config: dict | None = None,
    execution_spec: dict | None = None, execution_spec_sha256: str | None = None,
    *, artifact_client, journal_root,
) -> dict:
    request_id = str(UUID(request_id))
    config = live_config or {}
    reference_config = reference_config or {}
    output = journal_root / request_id
    output.mkdir(parents=True, exist_ok=False)
    marker = {
        "request_id": request_id, "dataset_id": dataset_id,
        "prefect_flow_run_id": str(flow_run.id),
        "candidate_capture_id": candidate_capture_id, "reference_capture_id": reference_capture_id,
        "execution_mode": execution_mode, "live_config": config,
        "reference_config": reference_config,
    }
    if recovery_config:
        marker["recovery_config"] = recovery_config
    if execution_spec:
        marker.update(execution_spec=execution_spec, execution_spec_sha256=execution_spec_sha256)
    write_json(output / "request.json", marker)
    artifact_client.put("request.json", (output / "request.json").read_bytes())
    with ExitStack() as stack:
        try:
            snapshot = execution_spec.get("dataset", {}).get("managed_snapshot") if execution_spec else None
            if dataset_id.startswith("managed-") and snapshot is None:
                raise ExecutionSpecMismatch("Managed evaluations require a pinned material snapshot")
            if snapshot is not None:
                if snapshot.get("fixture", {}).get("scope") == RAG_SCOPE:
                    raise ExecutionSpecMismatch("Retired evaluation scope")
                stack.enter_context(managed_snapshot_context(snapshot))
            # Ops pins managed materials in the request. Only historical replays
            # need the external archive, which is absent from the runner image.
            here = output / "inputs" if snapshot is not None else archive_root(ROOT)

            @task(name="validate-evaluation-inputs", retries=0, cache_policy=NO_CACHE, persist_result=False)
            def validate_evaluation_inputs():
                prepared, fixture_hash, instructions = None, None, None
                if execution_spec:
                    # 전달받은 식별자를 신뢰하지 않고 실행 중인 이미지의 실제 소스·입력을 다시 읽는다.
                    verify_spec(execution_spec, execution_spec_sha256, build_release(ROOT),
                                dataset_id=dataset_id, mode=execution_mode, config=config,
                                candidate_id=candidate_capture_id, reference_id=reference_capture_id,
                                reference_config=reference_config, recovery_config=recovery_config)
                elif execution_mode == "live" or execution_spec_sha256 or evaluation_scope(dataset_id) == RAG_SCOPE:
                    raise ExecutionSpecMismatch("Live execution requires a pinned specification")
                if snapshot is not None:
                    validate_snapshot(snapshot)
                    for field in ("fixture", "capture"):
                        (here / "managed" / snapshot["catalog"]["id"] / f"{field}.json").write_bytes(encoded(snapshot[field]))
                if execution_mode == "judge":
                    evaluate.require(bool(config) and bool(recovery_config) and execution_spec is not None,
                                     "Judgment recovery requires an approved specification")
                    dataset, fixture_path, capture_path, reference_path, prepared, fixture_hash = prepare_judge_recovery(
                        output, dataset_id, candidate_capture_id, reference_capture_id,
                        reference_config, recovery_config, here, artifact_client, config,
                    )
                    evaluate.require(bool(os.environ.get("OPENAI_API_KEY", "").strip()), "OpenAI key is required")
                    evaluate.require(EVALUATOR_VERSION == execution_spec["evaluation"]["version"],
                                     "Loaded evaluator differs from approved specification")
                    evaluate.require(config.get("fixture_sha256") == fixture_hash
                                     and config.get("faithfulness_enabled") is True
                                     and config.get("answer_relevancy_enabled") is True,
                                     "Approved judgment settings differ")
                    evaluate.require(load_results(fixture_path, reference_path, dataset["case_ids"])["summary"]["completed"],
                                     "Reference must be complete")
                elif execution_mode == "recovery":
                    evaluate.require(not config and bool(recovery_config), "Recovery must not generate responses")
                    if recovery_config.get("reassessment_kind") == "stored-response-reassessment":
                        evaluate.require(execution_spec is not None and EVALUATOR_VERSION == execution_spec["evaluation"]["version"],
                                         "Loaded evaluator differs from reassessment specification")
                    dataset, _, _ = selection(dataset_id, candidate_capture_id, reference_capture_id)
                    fixture_path, capture_path, reference_path = prepare_recovery(
                        output, dataset_id, candidate_capture_id, reference_capture_id,
                        reference_config, recovery_config,
                        evidence_root=here,
                        artifact_client=artifact_client,
                    )
                else:
                    evaluate.require(not recovery_config, "Unexpected recovery configuration")
                    dataset, candidate, reference = validate_execution(
                        dataset_id, candidate_capture_id, reference_capture_id, execution_mode, config,
                        pinned_vectors=True,
                    )
                    validate_reference_config(dataset_id, reference_capture_id, reference_config)
                    fixture_path = here / dataset["fixture"]
                    capture_path = output / "capture/capture.json" if execution_mode == "live" else here / candidate["path"]
                    if reference_config:
                        reference_path = output / "reference-capture.json"
                        reference_path.write_bytes(reviewed_reference(dataset_id, reference_config, here, artifact_client))
                    else:
                        reference_path = here / reference["path"]
                if execution_spec:
                    for path, expected in (
                        (fixture_path, execution_spec["dataset"]["fixture_sha256"]),
                        (reference_path, execution_spec["reference_sha256"]),
                        *(([(capture_path, execution_spec["candidate_sha256"])]) if execution_mode != "live" else []),
                    ):
                        evaluate.require(file_digest(path) == expected, "Pinned input has changed")
                if execution_mode == "live":
                    evaluate.require(bool(os.environ.get("OPENAI_API_KEY", "").strip()), "OpenAI key is required")
                    # A long-lived serve process can retain an older imported evaluator
                    # even when the mounted files and release manifest now match.
                    evaluate.require(EVALUATOR_VERSION == execution_spec["evaluation"]["version"],
                                     "Loaded evaluator differs from approved specification")
                    _, prepared, fixture_hash = evaluate.load_fixture(fixture_path)
                    evaluate.require(fixture_hash == config["fixture_sha256"], "Approved fixture has changed")
                    prepared = evaluate.select_cases(prepared, dataset["case_ids"])
                    baseline = load_results(fixture_path, reference_path, dataset["case_ids"])
                    evaluate.require(baseline["summary"]["completed"], "Reference must be complete")
                    settings = execution_spec["generation"]["settings"]
                    evaluate.require(settings["max_input_tokens"] == config["max_input_tokens"] == evaluate.MAX_INPUT_TOKENS
                                     and settings["max_output_tokens"] == config["max_output_tokens"]
                                     and settings["model_timeout_seconds"] == evaluate.DEFAULT_LLM_MODEL_TIMEOUT_SECONDS
                                     and settings["run_timeout_seconds"] == evaluate.DEFAULT_LLM_RUN_TIMEOUT_SECONDS
                                     and settings["max_retries"] == 0, "Generation settings differ")
                    prompt = execution_spec["generation"].get("prompt")
                    if prompt is None:
                        instructions = evaluate.SUPPORT_PROGRAM_EVIDENCE_ANSWER_INSTRUCTIONS
                    else:
                        evaluate.require(isinstance(prompt, dict) and isinstance(prompt.get("text"), str)
                                         and bool(prompt["text"].strip())
                                         and prompt.get("sha256") == execution_spec["generation"]["prompt_sha256"],
                                         "Invalid selected prompt")
                        instructions = prompt["text"]
                    evaluate.require(evaluate.digest(instructions.encode())
                                     == execution_spec["generation"]["prompt_sha256"], "Loaded prompt differs")
                return dataset, fixture_path, capture_path, reference_path, prepared, fixture_hash, instructions

            dataset, fixture_path, capture_path, reference_path, prepared, fixture_hash, instructions = validate_evaluation_inputs.fn()
        except (ValueError, OSError, KeyError, TypeError, BudgetUnavailable) as error:
            code = "EXECUTION_SPEC_REQUIRED" if execution_mode == "live" and not execution_spec else "EXECUTION_SPEC_MISMATCH"
            # 이 기록은 execute() 이전에만 쓴다. 전송 후 실패나 응답 유실을 0회로 추정하지 않는다.
            write_json(output / "preflight.json", {
                "error_code": code, "phase": "before_model_call", "model_api_calls": 0,
                "execution_spec_sha256": execution_spec_sha256 or "",
            })
            raise ExecutionSpecMismatch(code) from error
        if execution_mode in {"live", "judge"}:
            @task(name="claim-evaluation-budget", retries=0, cache_policy=NO_CACHE, persist_result=False)
            def claim_evaluation_budget():
                budget = BudgetClient(request_id, str(flow_run.id), execution_spec_sha256)
                budget.artifacts = artifact_client
                budget.claim()
                return budget

            budget = claim_evaluation_budget.fn()

            @task(name="generate-evaluation-responses", retries=0, cache_policy=NO_CACHE, persist_result=False)
            def generate_evaluation_responses():
                try:
                    if execution_mode == "judge":
                        capture = json.loads(capture_path.read_bytes())
                    else:
                        capture = asyncio.run(evaluate.execute(
                            prepared, fixture_hash, output / "capture", model=config["model"],
                            max_model_calls=len(prepared), budget=budget, instructions=instructions,
                        ))
                    evaluate.require(capture["completed"], "Live capture incomplete; partial capture preserved")
                    if config.get("faithfulness_enabled") is True:
                        from support_program_evidence.integrations.faithfulness import VERSION, evaluate_faithfulness
                        evaluate.require(config.get("faithfulness_version") == VERSION, "Approved judge version differs")
                        evaluate_faithfulness(
                            prepared, capture, output / "capture", budget, config["model"],
                            **({"sequence_base": 0} if execution_mode == "judge" else {}),
                        )
                    if config.get("answer_relevancy_enabled") is True:
                        from support_program_evidence.integrations.answer_relevancy import VERSION, evaluate_answer_relevancy
                        evaluate.require(config.get("faithfulness_enabled") is True, "Faithfulness must precede relevancy")
                        evaluate.require(config.get("answer_relevancy_version") == VERSION, "Approved relevancy judge version differs")
                        evaluate_answer_relevancy(
                            prepared, capture, output / "capture", budget, config["model"],
                            **({"sequence_base": 3 * len(prepared)} if execution_mode == "judge" else {}),
                        )
                finally:
                    # 모델 전송이 끝난 뒤에만 미전송 몫을 반환한다. 미확인 전송은 예약을 유지한다.
                    budget.close()

            generate_evaluation_responses.fn()
        reassessment = None
        if recovery_config and recovery_config.get("reassessment_kind") == "stored-response-reassessment":
            reassessment = {
                "source_run_id": recovery_config["source_run_id"],
                "source_evaluator_version": recovery_config["source_evaluator_version"],
                "source_approved_evaluator_version": recovery_config["source_approved_evaluator_version"],
                "target_evaluator_version": recovery_config["evaluator_version"],
            }
        judge_resume = None
        if execution_mode == "judge":
            judge_resume = {
                "source_run_id": recovery_config["source_run_id"],
                "source_spec_sha256": recovery_config["source_spec_sha256"],
                "source_capture_sha256": recovery_config["capture_sha256"],
                "approval_sha256": recovery_config["approval_sha256"],
            }
        elif execution_mode == "recovery" and recovery_config.get("judge_resume"):
            judge_resume = recovery_config["judge_resume"]
        inputs = (fixture_path, capture_path, reference_path, output / "evaluation")
        run_capture = getattr(evaluate_capture, "fn", evaluate_capture)
        result = run_capture(*inputs, case_ids=dataset["case_ids"],
                                  **({"execution_spec_sha256": execution_spec_sha256} if execution_spec else {}),
                                  **({"reassessment": reassessment} if reassessment else {}),
                                  **({"judge_resume": judge_resume} if judge_resume else {}))
        if recovery_config and recovery_config.get("reassessment_kind") == "stored-response-reassessment":
            manifest_path = output / "evaluation/manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            provenance = {key: recovery_config[key] for key in (
                "source_run_id", "source_evaluator_version", "source_approved_evaluator_version",
                "evaluator_version", "capture_sha256", "source_manifest_sha256",
            )}
            manifest["reassessment"] = provenance
            write_json(manifest_path, manifest)
            result["reassessment"] = provenance
        comparison = result.pop("comparison")
        try:
            artifact_client.put_comparison(comparison)
        except Exception:
            # A failed delivery must not leave a completed manifest in the journal.
            result.update(status="failed", stage="comparison")
            write_json(output / "evaluation/manifest.json", result)
            raise
        return result


@flow(name="govbiz-ops-evidence-evaluation", retries=0, persist_result=False)
def evaluate_saved_capture(
    request_id: str, dataset_id: str,
    candidate_capture_id: str = DATASET_ID, reference_capture_id: str = DATASET_ID,
    execution_mode: str = "replay", live_config: dict | None = None,
    reference_config: dict | None = None,
    recovery_config: dict | None = None,
    execution_spec: dict | None = None, execution_spec_sha256: str | None = None,
) -> dict:
    request_id = str(UUID(request_id))
    args = (request_id, dataset_id, candidate_capture_id, reference_capture_id, execution_mode,
            live_config, reference_config, recovery_config, execution_spec, execution_spec_sha256)
    memory = MemoryResults()
    output = memory / request_id
    client = ArtifactClient(request_id, str(flow_run.id), execution_spec_sha256)
    client.claim()
    try:
        result = _evaluate_saved_capture(*args, artifact_client=client, journal_root=memory)
    except BaseException as error:
        try:
            flush_results(client, output)
        except Exception as storage_error:
            error.add_note(f"Evaluation results could not be persisted: {type(storage_error).__name__}")
        raise
    flush_results(client, output)
    return result


@task(name="admit-scheduled-evaluation", retries=2, retry_delay_seconds=2,
      cache_policy=NO_CACHE, persist_result=False)
def admit_schedule(schedule_id: str, flow_id: str) -> dict:
    """정기 실행의 승인 응답만 재요청한다. 모델 호출과 결과 저장은 재시도하지 않는다."""
    url = os.environ.get("LLMOPS_OPS_API_URL", "http://127.0.0.1:18001").rstrip("/")
    token = os.environ.get("LLMOPS_BUDGET_TOKEN", "")
    parsed = urlsplit(url)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
            or parsed.password or parsed.path or parsed.query or parsed.fragment
            or not 32 <= len(token) <= 256):
        raise RuntimeError("Ops schedule connection is not configured")
    response = httpx.post(
        f"{url}/internal/llmops/schedules/{UUID(schedule_id)}/admit",
        headers={"Authorization": "Bearer " + token}, json={"flow_id": str(UUID(flow_id))},
        timeout=12, trust_env=False, follow_redirects=False,
    )
    response.raise_for_status()
    result = response.json()
    if result.get("status") in {"BLOCKED", "SKIPPED"}:
        return result
    params = result.get("parameters")
    if (result.get("status") != "SUBMITTED" or not isinstance(params, dict)
            or params.get("execution_mode") != "live" or not params.get("execution_spec")):
        raise ValueError("Invalid Ops schedule admission")
    return result


@flow(name="govbiz-scheduled-answer-evaluation", retries=0, persist_result=False)
def evaluate_scheduled_answer(schedule_id: str) -> dict:
    """Prefect 일정의 실행 ID를 유지한 채 승인된 명세로 공통 평가를 진행한다."""
    admission = admit_schedule(schedule_id, str(flow_run.id))
    if admission["status"] != "SUBMITTED":
        return admission
    return evaluate_saved_capture.fn(**admission["parameters"])
