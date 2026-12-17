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
    if marker.get("execution_mode", "replay") in {"live", "recovery", "judge"}:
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


def _evaluate_saved_capture(
    request_id: str, dataset_id: str,
    candidate_capture_id: str = DATASET_ID, reference_capture_id: str = DATASET_ID,
    execution_mode: str = "replay", live_config: dict | None = None,
    reference_config: dict | None = None,
    execution_spec: dict | None = None, execution_spec_sha256: str | None = None,
    *, artifact_client, results_root,
) -> dict:
    request_id = str(UUID(request_id))
    config = live_config or {}
    reference_config = reference_config or {}
    output = results_root / request_id
    output.mkdir(parents=True, exist_ok=False)
    marker = {
        "request_id": request_id, "dataset_id": dataset_id,
        "prefect_flow_run_id": str(flow_run.id),
        "candidate_capture_id": candidate_capture_id, "reference_capture_id": reference_capture_id,
        "execution_mode": execution_mode, "live_config": config,
        "reference_config": reference_config,
    }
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
                                reference_config=reference_config)
                elif execution_mode == "live" or execution_spec_sha256 or evaluation_scope(dataset_id) == RAG_SCOPE:
                    raise ExecutionSpecMismatch("Live execution requires a pinned specification")
                if snapshot is not None:
                    validate_snapshot(snapshot)
                    for field in ("fixture", "capture"):
                        (here / "managed" / snapshot["catalog"]["id"] / f"{field}.json").write_bytes(encoded(snapshot[field]))
                dataset, candidate, reference = validate_execution(
                    dataset_id, candidate_capture_id, reference_capture_id, execution_mode, config,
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
        if execution_mode == "live":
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
                    capture = asyncio.run(evaluate.execute(
                        prepared, fixture_hash, output / "capture", model=config["model"],
                        max_model_calls=len(prepared), budget=budget, instructions=instructions,
                    ))
                    evaluate.require(capture["completed"], "Live capture incomplete; partial capture preserved")
                    experiment = config.get("experiment")
                    judge_model = experiment["judge_model"] if experiment else config["model"]
                    if experiment:
                        capture["judgeModel"] = judge_model
                    if config.get("faithfulness_enabled") is True:
                        from support_program_evidence.evaluators.faithfulness import VERSION, evaluate_faithfulness
                        evaluate.require(config.get("faithfulness_version") == VERSION, "Approved judge version differs")
                        evaluate_faithfulness(
                            prepared, capture, output / "capture", budget, judge_model,
                        )
                    if config.get("answer_relevancy_enabled") is True:
                        from support_program_evidence.evaluators.answer_relevancy import VERSION, evaluate_answer_relevancy
                        evaluate.require(config.get("faithfulness_enabled") is True, "Faithfulness must precede relevancy")
                        evaluate.require(config.get("answer_relevancy_version") == VERSION, "Approved relevancy judge version differs")
                        evaluate_answer_relevancy(
                            prepared, capture, output / "capture", budget, judge_model,
                        )
                    if experiment and experiment["before_id"]:
                        from support_program_evidence.prompt_comparison.pair_judge import compare_answers
                        original = artifact_client.get(experiment["before_id"], "capture/capture.json")
                        compare_answers(prepared, original, capture, output / "capture", budget, config)
                finally:
                    # 모델 전송이 끝난 뒤에만 미전송 몫을 반환한다. 미확인 전송은 예약을 유지한다.
                    budget.close()

            generate_evaluation_responses.fn()
        inputs = (fixture_path, capture_path, reference_path, output / "evaluation")
        run_capture = getattr(evaluate_capture, "fn", evaluate_capture)
        return run_capture(
            *inputs, case_ids=dataset["case_ids"],
            **({"execution_spec_sha256": execution_spec_sha256} if execution_spec else {}),
        )


def _prepare_materials(client, request_id, config, spec, fingerprint, output):
    from govbiz_evaluation_contracts.question_materials import check_preparation
    from support_program_evidence.prompt_comparison.question_generation import generate_materials

    operations = check_preparation(spec, fingerprint, config)
    sources = json.loads(client.get(request_id, "request.json"))
    if (not isinstance(sources, list) or len(sources) != config["documents"]
            or digest(sources) != spec["sources_sha256"]
            or digest(build_release(ROOT)["pipeline"]) != spec["pipeline"]):
        raise ExecutionSpecMismatch("공고 원문 또는 문항 생성 버전이 변경되었습니다.")
    budget = BudgetClient(request_id, str(flow_run.id), fingerprint)
    budget.artifacts = client
    budget.claim()
    result = generate_materials(sources, operations, budget, output / "capture")
    client.put("capture/capture.json", encoded(result))
    # 전체 비교 예산은 Ops가 종료 상태를 확인한 뒤 확정 문항에 배분한다.
    return {"request_id": request_id, "documents": len(sources)}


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
    # 이전 Prefect 등록에서 전달하는 빈 매개변수만 허용한다.
    if execution_mode not in {"live", "replay", "prepare"} or recovery_config:
        raise ValueError("Unsupported evaluation mode or recovery configuration")
    args = (request_id, dataset_id, candidate_capture_id, reference_capture_id, execution_mode,
            live_config, reference_config, execution_spec, execution_spec_sha256)
    memory = MemoryResults()
    output = memory / request_id
    client = ArtifactClient(request_id, str(flow_run.id), execution_spec_sha256)
    client.claim()
    if execution_mode == "prepare":
        return _prepare_materials(client, request_id, live_config, execution_spec, execution_spec_sha256, output)
    try:
        result = _evaluate_saved_capture(*args, artifact_client=client, results_root=memory)
    except BaseException as error:
        try:
            flush_results(client, output)
        except Exception as storage_error:
            error.add_note(f"Evaluation results could not be persisted: {type(storage_error).__name__}")
        raise
    flush_results(client, output, comparison=result.pop("comparison"))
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
