"""저장 캡처의 검증·지표·보고서 계산. Prefect 없이 실행할 수 있다."""

from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
from uuid import UUID

import pandas as pd
import pandera.pandas as pa

from support_program_evidence.evaluators import evaluate
from govbiz_ai_runtime.config import LangfuseSettings

from govbiz_evaluation_contracts.execution_spec import evaluation_version

# 평가 코드·입력 모델·잠금 의존성이 달라지면 점수 ID도 달라진다.
EVALUATOR_VERSION = evaluation_version()

INPUT_SCHEMA = pa.DataFrameSchema({
    "case_id": pa.Column(str, unique=True),
    "expected_status": pa.Column(str, pa.Check.isin(["ANSWERED", "INSUFFICIENT_EVIDENCE"])),
    "chunk_count": pa.Column(int, pa.Check.in_range(1, 5)),
}, strict=True)

RESULT_SCHEMA = pa.DataFrameSchema({
    "case_id": pa.Column(str, unique=True),
    "outcome": pa.Column(str, pa.Check.isin(["success", "error", "missing"])),
    "status_match": pa.Column(float, pa.Check.isin([0.0, 1.0]), nullable=True),
    "citation_recall": pa.Column(float, pa.Check.in_range(0, 1), nullable=True),
    "semantic_faithfulness": pa.Column(float, pa.Check.in_range(0, 1), nullable=True),
    "semantic_answer_relevancy": pa.Column(float, pa.Check.in_range(0, 1), nullable=True),
    "failed": pa.Column(float, pa.Check.isin([0.0, 1.0])),
    "missing": pa.Column(float, pa.Check.isin([0.0, 1.0])),
    "elapsed_ms": pa.Column(float, pa.Check.ge(0), nullable=True),
    "input_tokens": pa.Column(float, pa.Check.ge(0), nullable=True),
    "output_tokens": pa.Column(float, pa.Check.ge(0), nullable=True),
}, strict=True, checks=[
    pa.Check(lambda frame: (frame.status_match.notna() == (frame.outcome == "success")).all()),
    pa.Check(lambda frame: (frame.failed == (frame.outcome == "error").astype(float)).all()),
    pa.Check(lambda frame: (frame.missing == (frame.outcome == "missing").astype(float)).all()),
    pa.Check(lambda frame: frame.loc[frame.outcome != "success", "citation_recall"].isna().all()),
])


def load_results(fixture_path: Path, capture_path: Path, case_ids: list[str] | None = None) -> dict:
    fixture, prepared, fixture_hash = evaluate.load_fixture(fixture_path)
    raw = capture_path.read_bytes()
    capture = json.loads(raw)
    evaluate.require(isinstance(capture, dict), "capture must be an object")
    # 전체 원본을 먼저 검증한다. 비교 대상 선택으로 손상·실패한 원본을 정상처럼 만들지 않는다.
    source_summary = evaluate.report(fixture, prepared, fixture_hash, capture)
    source_case_ids = source_summary["selectedCaseIds"]
    if case_ids is not None and case_ids != source_case_ids:
        evaluate.select_cases(prepared, case_ids)
        evaluate.require(set(case_ids) <= set(source_case_ids), "comparison cases are absent from source")
        evaluate.require(source_summary["completed"], "cannot project an incomplete source")
        capture = {**capture, "caseIds": case_ids,
                   "cases": [record for record in capture["cases"] if record["caseId"] in case_ids]}
    selected = evaluate.select_cases(prepared, capture.get("caseIds", [case["id"] for case, _ in prepared]))
    inputs = pd.DataFrame([{
        "case_id": case["id"], "expected_status": case["expectedStatus"], "chunk_count": len(request.chunks),
    } for case, request in selected])
    INPUT_SCHEMA.validate(inputs, lazy=True)
    summary = evaluate.report(fixture, prepared, fixture_hash, capture)
    observations = {case["id"]: case for case in summary["cases"]}
    records = {case["caseId"]: case for case in capture["cases"]}
    rows = []
    for case, _ in selected:
        observed = observations.get(case["id"], {})
        record = records.get(case["id"], {})
        outcome = observed.get("outcome", "missing")
        expected = observed.get("expectedCitationOrders", [])
        # 기존 report()의 사례별 지표 정의를 사용하고 집계 일치를 아래에서 확인한다.
        recall = evaluate.reference_citation_recall(observed.get("citedOrders", []), expected)
        indexes = record.get("apiResponseIndexes", [])
        evaluate.require(isinstance(indexes, list) and len(indexes) <= 1
                         and all(type(index) is int and 0 <= index < len(capture.get("apiResponses", [])) for index in indexes),
                         "invalid response indexes")
        responses = [capture["apiResponses"][index] for index in indexes]
        usage = responses[0].get("usage") if len(responses) == 1 else None
        evaluate.require(usage is None or isinstance(usage, dict), "invalid usage record")
        elapsed = record.get("elapsedMs")
        evaluate.require(elapsed is None or type(elapsed) in (int, float) and isfinite(elapsed) and elapsed >= 0,
                         "invalid recorded duration")
        for name in ["input_tokens", "output_tokens"]:
            token = (usage or {}).get(name)
            evaluate.require(token is None or type(token) is int and token >= 0, "invalid token count")
        rows.append({
            "case_id": case["id"], "outcome": outcome,
            "status_match": float(observed["statusMatches"]) if outcome == "success" else None,
            "citation_recall": recall, "semantic_faithfulness": observed.get("semanticFaithfulness"),
            "semantic_answer_relevancy": observed.get("semanticAnswerRelevancy"),
            "failed": float(outcome == "error"), "missing": float(outcome == "missing"),
            "elapsed_ms": record.get("elapsedMs"),
            "input_tokens": (usage or {}).get("input_tokens"), "output_tokens": (usage or {}).get("output_tokens"),
        })
    frame = pd.DataFrame(rows)
    for column in frame.columns.difference(["case_id", "outcome"]):
        frame[column] = frame[column].astype(float)
    RESULT_SCHEMA.validate(frame, lazy=True)
    evaluate.require(frame.case_id.tolist() == summary["selectedCaseIds"], "result coverage differs")
    if summary["completed"]:
        evaluate.require(float(frame.status_match.mean()) == summary["statusAccuracy"], "status aggregate differs")
        recall = frame.citation_recall.mean()
        evaluate.require((pd.isna(recall) and summary["referenceCitationRecall"] is None)
                         or float(recall) == summary["referenceCitationRecall"], "citation aggregate differs")
    capture_hash = sha256(raw).hexdigest()
    run_id = sha256(f"{fixture_hash}:{capture_hash}:{EVALUATOR_VERSION}:{summary['selectedCaseIds']}".encode()).hexdigest()[:32]
    return {"run_id": run_id, "frame": frame, "summary": summary, "capture": capture,
            "capture_sha256": capture_hash, "fixture_sha256": fixture_hash, "source_case_ids": source_case_ids}


def write_json(path: Path, value) -> None:
    temporary = path.with_suffix(path.suffix + ".partial")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def create_report(current: dict, reference: dict, _output: Path) -> dict:
    evaluate.require(current["summary"].get("scope") == reference["summary"].get("scope") == "fixed-answer-context-only",
                     "comparison scopes differ or are unsupported")
    evaluate.require(current["fixture_sha256"] == reference["fixture_sha256"], "comparison fixtures differ")
    evaluate.require(current["frame"].case_id.tolist() == reference["frame"].case_id.tolist(), "comparison cases differ")
    # 부분 캡처의 성공 행만으로 품질 평균을 내지 않는다. 실패·누락은 선택 사례 전체가 분모다.
    columns = ["failed", "missing"]
    if current["summary"]["completed"] and reference["summary"]["completed"]:
        columns += [name for name in ["status_match", "citation_recall"]
                    if current["frame"][name].notna().any() and reference["frame"][name].notna().any()]
    columns += [name for name in ["elapsed_ms", "input_tokens", "output_tokens"]
                if current["frame"][name].notna().all() and reference["frame"][name].notna().all()]
    metadata = {"schema_version": 2, "fixture_sha256": current["fixture_sha256"],
                "case_ids": current["frame"].case_id.tolist(), "evaluation_run_id": current["run_id"], "reference_run_id": reference["run_id"],
                "evaluator_version": EVALUATOR_VERSION, "scope": current["summary"]["scope"],
                "retrieval_evaluated": False,
                "reference_source": current["summary"]["referenceSource"],
                "semantic_faithfulness": "measured" if current["summary"]["semanticFaithfulness"] is not None else "unmeasured",
                "semantic_answer_relevancy": "measured" if current["summary"].get("semanticAnswerRelevancy") is not None else "unmeasured",
                "data_type": current["summary"]["dataType"],
                "comparison": "self-replay" if current["run_id"] == reference["run_id"] else "candidate-reference"}
    # 비교 결과는 호출자가 직렬화한 뒤 정확한 바이트의 SHA-256을 manifest에 기록한다.
    # 더 이상 사용자 화면에서 제공하지 않는 차트나 HTML을 만들지 않는다.
    artifacts = {}
    def execution(result):
        return {"run_id": result["run_id"], "model": result["capture"]["model"],
                "prompt_sha256": result["capture"]["promptSha256"],
                "runner_sha256": result["capture"]["runnerSha256"],
                "capture_sha256": result["capture_sha256"],
                "started_at": result["capture"].get("startedAt"),
                "source_case_ids": result["source_case_ids"],
                "measurement_kind": result["summary"].get("measurementKind", "recorded-answer"),
                "faithfulness_judge_sha256": result["summary"].get("faithfulnessJudgeSha256"),
                "answer_relevancy_judge_sha256": result["summary"].get("answerRelevancyJudgeSha256"),
                "provenance": result["summary"].get("provenance")}

    metrics = []
    for key, column, summary_key in [
        ("statusAccuracy", None, "statusAccuracy"),
        ("referenceCitationRecall", None, "referenceCitationRecall"),
        ("failureRate", "failed", None), ("missingRate", "missing", None),
        ("meanLatencyMs", "elapsed_ms", None), ("meanInputTokens", "input_tokens", None),
        ("meanOutputTokens", "output_tokens", None),
        ("semanticFaithfulness", None, "semanticFaithfulness"),
        ("semanticAnswerRelevancy", None, "semanticAnswerRelevancy"),
    ]:
        def value(result):
            if summary_key:
                return result["summary"].get(summary_key)
            # 일부 사례의 관측값만으로 전체 평균처럼 표시하지 않는다.
            series = result["frame"][column]
            return float(series.mean()) if series.notna().all() else None
        before, after = value(reference), value(current)
        judge_metric = {
            "semanticFaithfulness": ("faithfulnessJudgeSha256", "semantic_faithfulness"),
            "semanticAnswerRelevancy": ("answerRelevancyJudgeSha256", "semantic_answer_relevancy"),
        }.get(key)
        compatible_judge = True
        if judge_metric:
            judge_key, score_column = judge_metric
            compatible_judge = bool(current["summary"].get(judge_key)) and (
                current["summary"].get(judge_key) == reference["summary"].get(judge_key)
                and set(current["frame"].loc[current["frame"][score_column].notna(), "case_id"])
                == set(reference["frame"].loc[reference["frame"][score_column].notna(), "case_id"])
            )
        metrics.append({"key": key, "reference": before, "candidate": after,
                        "delta": None if before is None or after is None or not compatible_judge else after - before})
    cases = []
    for before, after in zip(reference["frame"].to_dict(orient="records"), current["frame"].to_dict(orient="records"), strict=True):
        def observation(row):
            return {name: None if pd.isna(row[name]) else row[name]
                    for name in ["outcome", "status_match", "citation_recall", "semantic_faithfulness", "semantic_answer_relevancy"]}
        candidate_observation = observation(after)
        record = next(item for item in current["capture"]["cases"] if item["caseId"] == after["case_id"]) if after["outcome"] != "missing" else {}
        candidate_observation["trace_id"] = record.get("traceId")
        candidate_observation["semantic_faithfulness_reasons"] = (
            record.get("semanticFaithfulnessReasons", []) if current["summary"].get("faithfulnessJudgeSha256") else []
        )
        candidate_observation["semantic_answer_relevancy_reasons"] = (
            record.get("semanticAnswerRelevancyReasons", []) if current["summary"].get("answerRelevancyJudgeSha256") else []
        )
        cases.append({"case_id": after["case_id"], "reference": observation(before), "candidate": candidate_observation})
    return {**metadata, "candidate_execution": execution(current), "reference_execution": execution(reference),
            "metrics": metrics, "cases": cases, "artifact_sha256": artifacts, "reported_columns": columns,
            "current": {key: current["summary"][key] for key in [
                "caseCount", "observedCaseCount", "completed", "statusAccuracy", "referenceCitationRecall", "semanticFaithfulness",
            ]} | {"semanticAnswerRelevancy": current["summary"].get("semanticAnswerRelevancy")},
            "reference": {key: reference["summary"][key] for key in [
                "caseCount", "observedCaseCount", "completed", "statusAccuracy", "referenceCitationRecall", "semanticFaithfulness",
            ]} | {"semanticAnswerRelevancy": reference["summary"].get("semanticAnswerRelevancy")}}


def validate_reassessment(value: dict | None) -> dict | None:
    """Validate the source and evaluator identity before recording reassessment provenance."""
    if value is None:
        return None
    fields = {"source_run_id", "source_evaluator_version", "source_approved_evaluator_version", "target_evaluator_version"}
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("invalid reassessment provenance")
    try:
        source = value["source_run_id"]
        if not isinstance(source, str) or str(UUID(source)) != source:
            raise ValueError
        for key in fields - {"source_run_id"}:
            if not isinstance(value[key], str) or not re.fullmatch(r"[a-f0-9]{64}", value[key]):
                raise ValueError
        if value["target_evaluator_version"] != EVALUATOR_VERSION:
            raise ValueError
    except (ValueError, AttributeError, TypeError):
        raise ValueError("invalid reassessment provenance") from None
    return dict(value)


def validate_judge_resume(value: dict | None) -> dict | None:
    """원본 답변에 대한 판정 재개 출처를 외부 점수와 보고서에 고정한다."""
    if value is None:
        return None
    fields = {"source_run_id", "source_spec_sha256", "source_capture_sha256", "approval_sha256"}
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError("invalid judgment recovery provenance")
    try:
        source = value["source_run_id"]
        if not isinstance(source, str) or str(UUID(source)) != source:
            raise ValueError
        for key in fields - {"source_run_id"}:
            if not isinstance(value[key], str) or not re.fullmatch(r"[a-f0-9]{64}", value[key]):
                raise ValueError
    except (ValueError, AttributeError, TypeError):
        raise ValueError("invalid judgment recovery provenance") from None
    return dict(value)


def score_payloads(result: dict, settings: LangfuseSettings) -> list[dict]:
    evaluate.require(result["summary"].get("scope") == "fixed-answer-context-only", "unsupported score scope")
    metadata = {"case_ids": result["frame"].case_id.tolist(),
                "evaluation_run_id": result["run_id"], "capture_sha256": result["capture_sha256"],
                "fixture_sha256": result["fixture_sha256"], "evaluator_version": EVALUATOR_VERSION,
                "prompt_sha256": result["capture"]["promptSha256"], "model": result["capture"]["model"],
                "source_started_at": result["capture"].get("startedAt"),
                "record_kind": "admin-entered-answer" if result["summary"].get("measurementKind") == "admin-entered-answer"
                else "captured-model-evaluation" if "modelApiCalls" in result["capture"] else "saved-capture-recalculation",
                "source_completed": result["summary"]["completed"],
                "reference_source": result["summary"]["referenceSource"], "scope": result["summary"]["scope"], "retrieval_evaluated": False}
    reassessment = validate_reassessment(result.get("reassessment"))
    judge_resume = validate_judge_resume(result.get("judge_resume"))
    if reassessment is not None and judge_resume is not None:
        raise ValueError("conflicting evaluation provenance")
    if reassessment is not None:
        metadata.update(reassessment, record_kind="stored-response-reassessment")
    if judge_resume is not None:
        metadata.update(judge_resume, record_kind="saved-answer-judgement")
    payloads = []
    records = {case["caseId"]: case for case in result["capture"]["cases"]}
    for row in result["frame"].to_dict(orient="records"):
        for column, name in [("status_match", "statusMatch"), ("citation_recall", "referenceCitationRecall"),
                             ("semantic_faithfulness", "semanticFaithfulness"),
                             ("semantic_answer_relevancy", "semanticAnswerRelevancy"),
                             ("failed", "executionFailed"), ("missing", "caseMissing")]:
            if pd.isna(row[column]):
                continue
            item = {"id": sha256(f'{result["run_id"]}:{row["case_id"]}:{name}'.encode()).hexdigest(),
                    "name": name, "value": row[column], "data_type": "NUMERIC", "environment": settings.environment,
                    "metadata": {**metadata, "case_id": row["case_id"]}}
            trace_id = records.get(row["case_id"], {}).get("traceId")
            if trace_id:
                evaluate.require(isinstance(trace_id, str) and len(trace_id) == 32
                                 and all(char in "0123456789abcdef" for char in trace_id), "invalid trace identifier")
                item["trace_id"] = trace_id
            else:
                # 과거 실행에는 새 model trace를 만들지 않는다. 평가 실행 ID를 score session으로 사용한다.
                item["session_id"] = result["run_id"]
            payloads.append(item)
    return payloads
