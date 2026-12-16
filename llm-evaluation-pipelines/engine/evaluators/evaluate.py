#!/usr/bin/env python3
"""고정 근거의 답변 평가. 기본 실행은 모델 호출 없는 입력 검증이다."""

import argparse
import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import re
import sys
from time import perf_counter

from govbiz_evaluation_contracts.execution_spec import read_release
from govbiz_evaluation_contracts.resources import evidence_root

from govbiz_ai_runtime.config import (
    DEFAULT_LLM_MODEL_TIMEOUT_SECONDS,
    DEFAULT_LLM_RUN_TIMEOUT_SECONDS,
    DEFAULT_OPENAI_MODEL,
)
from govbiz_ai_runtime.support_program_evidence.models import (
    SupportProgramEvidenceAnswerRequest,
    SupportProgramEvidenceAnswerResponse,
    SupportProgramEvidenceAnswerSelection,
    SupportProgramEvidenceAnswerChunk,
)
from govbiz_ai_runtime.support_program_evidence.prompt import (
    SUPPORT_PROGRAM_EVIDENCE_ANSWER_INSTRUCTIONS,
)

MAX_INPUT_TOKENS = 32768


def digest(value: bytes) -> str:
    return sha256(value).hexdigest()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _archived_capture_hashes(fixture_hash: str) -> set[str]:
    """과거 공고는 등록된 자료와 해당 자료의 저장 답변만 재생한다."""
    return {
        capture_hash
        for dataset in read_release()["datasets"].values()
        if dataset["fixture_sha256"] == fixture_hash
        for capture_hash in dataset["captures"].values()
    }


def load_fixture(path: Path) -> tuple[dict, list[tuple[dict, SupportProgramEvidenceAnswerRequest]], str]:
    raw = path.read_bytes()
    fixture_hash = digest(raw)
    fixture = json.loads(raw)
    require(isinstance(fixture, dict), "fixture must be an object")
    official = fixture.get("schemaVersion") == "support-program-evidence-eval-v2"
    managed = fixture.get("schemaVersion") == "support-program-evidence-eval-v3"
    require(official or managed or fixture.get("schemaVersion") == "support-program-evidence-eval-v1", "unsupported fixture schema")
    require(fixture.get("scope", "fixed-answer-context-only") == "fixed-answer-context-only", "unsupported fixture scope")
    generated = managed and fixture.get("dataType") == "official-body"
    extracted = managed and fixture.get("dataType") == "official-excerpts"
    expected_type = "official-html-snapshot" if official else "admin-provided" if managed else "synthetic"
    require(generated or extracted or fixture.get("dataType") == expected_type, "fixture source type differs")
    if official:
        require(bool(_archived_capture_hashes(fixture_hash)), "unregistered historical fixture")
    require(fixture.get("referenceSource") == ("ai-generated" if generated else "rule-extracted" if extracted else "admin-authored" if managed else "ai-authored"), "reference source must be disclosed")
    documents = fixture.get("documents")
    cases = fixture.get("cases")
    require(isinstance(documents, list) and 1 <= len(documents) <= 3, "expected 1 to 3 documents")
    require(isinstance(cases, list) and 1 <= len(cases) <= 12, "expected 1 to 12 cases")
    by_id = {}
    for document in documents:
        require(isinstance(document, dict), "invalid document")
        document_id = document.get("id")
        require(isinstance(document_id, str) and document_id not in by_id, "duplicate or invalid document id")
        require(isinstance(document.get("title"), str) and bool(document["title"].strip()), "document title required")
        chunks = document.get("chunks")
        require(isinstance(chunks, list) and 1 <= len(chunks) <= 5, "expected 1 to 5 fixed chunks")
        prepared = []
        for order, chunk in enumerate(chunks):
            require(isinstance(chunk, dict) and type(chunk.get("order")) is int and chunk["order"] == order,
                    "chunk orders must be unique and contiguous")
            text = chunk.get("text")
            require(isinstance(text, str), "chunk text required")
            # These are manually fixed evaluation contexts, not a reimplementation of Core's chunker.
            chunk_id = chunk["id"] if official else digest(f"evidence-eval-v1\0{document_id}\0{order}\0{text}".encode())
            prepared.append(SupportProgramEvidenceAnswerChunk.model_validate({
                "id": chunk_id, "documentId": document_id, "order": order, "text": text,
            }).model_dump(by_alias=True))
        by_id[document_id] = prepared
    prepared_cases = []
    seen = set()
    for case in cases:
        require(isinstance(case, dict), "invalid case")
        case_id = case.get("id")
        require(isinstance(case_id, str) and bool(case_id.strip()) and case_id not in seen, "duplicate or invalid case id")
        seen.add(case_id)
        require(isinstance(case.get("category"), str) and bool(case["category"].strip()), "case category required")
        require(isinstance(case.get("documentId"), str) and case["documentId"] in by_id, "unknown case document")
        request = SupportProgramEvidenceAnswerRequest.model_validate({
            "question": case.get("question"), "chunks": by_id[case["documentId"]],
        })
        require(request.question == case["question"], "question must already be trimmed")
        status = case.get("expectedStatus")
        require(isinstance(status, str) and status in {"ANSWERED", "INSUFFICIENT_EVIDENCE"}, "invalid expected status")
        orders = case.get("expectedCitationOrders")
        require(isinstance(orders, list) and all(type(value) is int and value in range(len(request.chunks)) for value in orders),
                "invalid reference citation orders")
        require(len(orders) == len(set(orders)), "duplicate reference citation order")
        require(bool(orders) == (status == "ANSWERED"), "reference status and citations disagree")
        for field in ("referenceFacts", "forbiddenClaims"):
            values = case.get(field)
            # Admin-authored materials may omit human review notes. Empty lists
            # record unspecified criteria and do not establish semantic quality.
            optional = managed and field in ("referenceFacts", "forbiddenClaims")
            require(isinstance(values, list) and (bool(values) or optional) and
                    all(isinstance(value, str) and bool(value.strip()) for value in values), f"{field} required")
        prepared_cases.append((case, request))
    return fixture, prepared_cases, fixture_hash


def request_digest(request: SupportProgramEvidenceAnswerRequest) -> str:
    return digest(request.model_dump_json(by_alias=True).encode())


def select_cases(prepared: list, case_ids: list) -> list:
    require(isinstance(case_ids, list) and bool(case_ids) and all(isinstance(value, str) for value in case_ids),
            "case ids must be a nonempty list")
    require(len(case_ids) == len(set(case_ids)), "duplicate selected case")
    selected = [(case, request) for case, request in prepared if case["id"] in case_ids]
    require([case["id"] for case, _ in selected] == case_ids, "unknown or unordered selected case")
    return selected


def reference_citation_recall(cited_orders: list, expected_orders: list) -> float | None:
    return len(set(cited_orders) & set(expected_orders)) / len(expected_orders) if expected_orders else None


def report(fixture: dict, prepared: list, fixture_hash: str, capture: dict | None = None) -> dict:
    if capture is not None:
        require(isinstance(capture, dict), "capture must be an object")
        prepared = select_cases(prepared, capture.get("caseIds", [case["id"] for case, _ in prepared]))
    result = {
        "dataType": fixture["dataType"], "referenceSource": fixture["referenceSource"],
        "scope": "fixed-answer-context-only", "fixtureSha256": fixture_hash,
        "documentCount": len(fixture["documents"]), "caseCount": len(prepared),
        "fixtureCaseCount": len(fixture["cases"]), "selectedCaseIds": [case["id"] for case, _ in prepared],
        "measured": False, "completed": False, "observedCaseCount": 0,
        "statusAccuracy": None, "referenceCitationRecall": None, "semanticFaithfulness": None,
        "semanticReviewRequired": True, "cases": [],
    }
    if capture is None:
        result["maxApiCallsOnExecute"] = len(prepared)
        return result
    require(isinstance(capture, dict), "capture must be an object")
    historical = capture.get("schemaVersion") == "support-program-evidence-capture-v2"
    manual = capture.get("schemaVersion") == "support-program-evidence-capture-v3"
    require(historical or manual or capture.get("schemaVersion") == "support-program-evidence-capture-v1", "unsupported capture schema")
    if manual:
        kind = "generated-example" if fixture.get("referenceSource") == "ai-generated" else "extracted-example" if fixture.get("referenceSource") == "rule-extracted" else "admin-entered-answer"
        require(fixture.get("schemaVersion") == "support-program-evidence-eval-v3"
                and capture.get("measurementKind") == kind
                and capture.get("model") == "not-recorded"
                and type(capture.get("modelApiCalls")) is int and capture["modelApiCalls"] == 0
                and capture.get("completed") is True
                and not capture.get("apiResponses") and capture.get("startedAt") is None,
                "manual answers must not claim recorded model execution")
        result["measurementKind"] = kind
        result["modelMeasured"] = False
    if historical:
        # The archive stores UTF-8 JSON with two-space indentation and a final newline.
        raw = (json.dumps(capture, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
        require(fixture.get("schemaVersion") == "support-program-evidence-eval-v2"
                and digest(raw) in _archived_capture_hashes(fixture_hash),
                "unregistered historical capture")
        result["measurementKind"] = "historical-answer-projection"
        result["provenance"] = capture["provenance"]
    # v1 historical captures predate the explicit field; other scopes are never relabeled.
    require(capture.get("scope", "fixed-answer-context-only") == "fixed-answer-context-only", "unsupported capture scope")
    require(capture.get("fixtureSha256") == fixture_hash, "capture fixture hash differs")
    for field in ("promptSha256", "runnerSha256"):
        value = capture.get(field)
        require(field in capture and value is None if manual else isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value),
                "capture execution hashes required")
    require(isinstance(capture.get("model"), str) and bool(capture["model"].strip()), "capture model required")
    for field in ("modelTimeoutSeconds", "runTimeoutSeconds"):
        require(field in capture and capture[field] is None if historical or manual else
                type(capture.get(field)) in (int, float) and 0 < capture[field] < float("inf"), "invalid timeout")
    result["execution"] = {field: capture[field] for field in (
        "model", "promptSha256", "runnerSha256", "modelTimeoutSeconds", "runTimeoutSeconds",
    )}
    records = capture.get("cases")
    require(isinstance(records, list) and 0 < len(records) <= len(prepared), "invalid capture coverage")
    complete = capture.get("completed")
    require(type(complete) is bool, "capture completed flag required")
    matches = 0
    citation_recalls = []
    failed = False
    for index, record in enumerate(records):
        require(isinstance(record, dict), "invalid capture record")
        if manual:
            require(record.get("outcome") == "success" and record.get("elapsedMs") is None and not record.get("apiResponseIndexes")
                    and record.get("traceId") is None,
                    "manual answers cannot include model timing, usage, or trace records")
        case, request = prepared[index]
        require(record.get("caseId") == case["id"] and record.get("requestSha256") == request_digest(request),
                "capture request order or hash differs")
        require(isinstance(record.get("outcome"), str) and record["outcome"] in {"success", "error"}, "invalid outcome")
        if record["outcome"] == "error":
            require(index == len(records) - 1 and not complete, "failed run must stop immediately")
            failed = True
            result["cases"].append({"id": case["id"], "outcome": "error"})
            continue
        answer = SupportProgramEvidenceAnswerResponse.model_validate(record.get("response"))
        by_id = {chunk.id: chunk.order for chunk in request.chunks}
        require(set(answer.citation_chunk_ids) <= by_id.keys(), "capture cites an unprovided chunk")
        cited_orders = [by_id[chunk_id] for chunk_id in answer.citation_chunk_ids]
        status_matches = answer.answer_status.value == case["expectedStatus"]
        matches += int(status_matches)
        if case["expectedCitationOrders"]:
            citation_recalls.append(reference_citation_recall(cited_orders, case["expectedCitationOrders"]))
        result["cases"].append({
            "id": case["id"], "question": case["question"], "outcome": "success",
            "expectedStatus": case["expectedStatus"], "actualStatus": answer.answer_status.value,
            "statusMatches": status_matches, "answer": answer.answer,
            "citedOrders": cited_orders, "expectedCitationOrders": case["expectedCitationOrders"],
            "referenceFacts": case["referenceFacts"], "forbiddenClaims": case["forbiddenClaims"],
        })
    require(complete == (len(records) == len(prepared) and not failed), "capture completion is inconsistent")
    result.update(measured=True, completed=complete, observedCaseCount=len(records))
    if complete:
        result["statusAccuracy"] = matches / len(prepared)
        result["referenceCitationRecall"] = sum(citation_recalls) / len(citation_recalls) if citation_recalls else None
    if "faithfulnessJudge" in capture:
        from support_program_evidence.evaluators.faithfulness import judge_fingerprint, judge_settings
        settings = capture["faithfulnessJudge"]
        require(not manual and not historical and complete and type(capture.get("faithfulnessCompleted")) is bool
                and settings == judge_settings(capture.get("judgeModel", capture["model"]))
                and capture.get("faithfulnessJudgeSha256") == judge_fingerprint(settings),
                "invalid faithfulness judge provenance")
        if capture["faithfulnessCompleted"]:
            scores = []
            for record, observed in zip(records, result["cases"], strict=True):
                score = record.get("semanticFaithfulness")
                reasons = record.get("semanticFaithfulnessReasons")
                require("semanticFaithfulness" in record and isinstance(reasons, list)
                        and all(isinstance(reason, str) and len(reason) <= 2000 for reason in reasons)
                        and (score is None or type(score) in (int, float) and isfinite(score) and 0 <= score <= 1),
                        "invalid faithfulness judgment")
                observed.update(semanticFaithfulness=score, semanticFaithfulnessReasons=reasons)
                if score is not None:
                    scores.append(score)
            result["semanticFaithfulness"] = sum(scores) / len(scores) if scores else None
            result["faithfulnessJudgeSha256"] = capture["faithfulnessJudgeSha256"]
            result["faithfulnessMeasuredCount"] = len(scores)
    if "answerRelevancyJudge" in capture:
        from support_program_evidence.evaluators.answer_relevancy import judge_fingerprint, judge_settings
        settings = capture["answerRelevancyJudge"]
        require(not manual and not historical and complete and type(capture.get("answerRelevancyCompleted")) is bool
                and settings == judge_settings(capture.get("judgeModel", capture["model"]))
                and capture.get("answerRelevancyJudgeSha256") == judge_fingerprint(settings),
                "invalid answer relevancy judge provenance")
        if capture["answerRelevancyCompleted"]:
            scores = []
            for record, observed in zip(records, result["cases"], strict=True):
                score = record.get("semanticAnswerRelevancy")
                reasons = record.get("semanticAnswerRelevancyReasons")
                require("semanticAnswerRelevancy" in record and isinstance(reasons, list)
                        and all(isinstance(reason, str) and len(reason) <= 2000 for reason in reasons)
                        and (score is None or type(score) in (int, float) and isfinite(score) and 0 <= score <= 1),
                        "invalid answer relevancy judgment")
                observed.update(semanticAnswerRelevancy=score, semanticAnswerRelevancyReasons=reasons)
                if score is not None:
                    scores.append(score)
            result["semanticAnswerRelevancy"] = sum(scores) / len(scores) if scores else None
            result["answerRelevancyJudgeSha256"] = capture["answerRelevancyJudgeSha256"]
            result["answerRelevancyMeasuredCount"] = len(scores)
    # Valid citation IDs and expected statuses do not prove factual faithfulness.
    return result


def diagnose_response(response: dict, request: SupportProgramEvidenceAnswerRequest) -> str:
    """Classify recorded evidence only; this cannot recover an unrecorded historical cause."""
    if response.get("responseStatus") == "incomplete":
        return "incomplete_response"
    if response.get("responseStatus") == "failed":
        return "upstream_failed"
    if response.get("hasRefusal") is True:
        return "model_refusal"
    if response.get("outputTextTruncated") is True:
        return "unknown"
    texts = response.get("outputTexts")
    if not isinstance(texts, list) or len(texts) != 1 or not isinstance(texts[0], str):
        return "unknown"
    try:
        payload = json.loads(texts[0])
    except ValueError:
        return "invalid_json"
    try:
        if isinstance(payload, dict) and "citationChunkIndexes" in payload:
            selection = SupportProgramEvidenceAnswerSelection.model_validate(payload)
            return "unknown_citation" if any(index >= len(request.chunks) for index in selection.citation_chunk_indexes) else "unknown"
        answer = SupportProgramEvidenceAnswerResponse.model_validate(payload)
    except ValueError:
        return "invalid_answer_contract"
    if not set(answer.citation_chunk_ids).issubset({chunk.id for chunk in request.chunks}):
        return "unknown_citation"
    return "unknown"


def response_record(status_code: int, body: object) -> dict:
    """Allowlisted response diagnostics shared by the answer and full-flow evaluation tools."""
    body = body if isinstance(body, dict) else {}
    usage = body.get("usage")
    parts = [part for item in body.get("output", [])
             if isinstance(item, dict) and isinstance(item.get("content"), list)
             for part in item["content"] if isinstance(part, dict)] \
        if status_code == 200 and isinstance(body.get("output"), list) else []
    status = body.get("status")
    incomplete = body.get("incomplete_details")
    reason = incomplete.get("reason") if isinstance(incomplete, dict) else None
    return {
        "httpStatus": status_code,
        "usage": {name: usage.get(name) for name in ("input_tokens", "output_tokens", "total_tokens")}
        if isinstance(usage, dict) else None,
        "responseStatus": status if status in (
            "completed", "failed", "in_progress", "cancelled", "queued", "incomplete",
        ) else None,
        "incompleteReason": reason if reason in ("max_output_tokens", "content_filter") else None,
        "hasRefusal": any(part.get("type") == "refusal" for part in parts),
        "outputTextTruncated": any(part.get("type") == "output_text" and
                                   isinstance(part.get("text"), str) and len(part["text"]) > 20_000 for part in parts),
        "outputTexts": [part["text"][:20_000] for part in parts
                        if part.get("type") == "output_text" and isinstance(part.get("text"), str)],
    }


async def execute(prepared: list, fixture_hash: str, output_dir: Path, *,
                  model: str = DEFAULT_OPENAI_MODEL, max_model_calls: int | None = None,
                  budget=None, instructions: str = SUPPORT_PROGRAM_EVIDENCE_ANSWER_INSTRUCTIONS) -> dict:
    from langchain_openai import ChatOpenAI
    import httpx2
    from openai import AsyncOpenAI
    from govbiz_ai_runtime.support_program_evidence.agent import SupportProgramEvidenceAnswerAgent
    from govbiz_ai_runtime.support_program_evidence.answer_service import SupportProgramEvidenceAnswerService
    from govbiz_ai_runtime.config import LangfuseSettings
    from govbiz_ai_runtime.tracing import LLMTracing
    from uuid import uuid4

    key = os.environ.get("OPENAI_API_KEY", "").strip()
    require(bool(key), "OPENAI_API_KEY must be explicitly supplied; .env is not read")
    limit = len(prepared) if max_model_calls is None else max_model_calls
    require(type(limit) is int and 0 < len(prepared) <= limit <= 12, "invalid model call budget")
    tracing_settings = LangfuseSettings.from_environment()
    output_dir.mkdir(parents=True, exist_ok=False)
    capture = {
        "schemaVersion": "support-program-evidence-capture-v1", "fixtureSha256": fixture_hash,
        "scope": "fixed-answer-context-only",
        "promptSha256": digest(instructions.encode()),
        "runnerSha256": digest(Path(__file__).read_bytes()), "model": model,
        "modelApiCalls": 0, "maxModelCalls": limit, "maxOutputTokens": 2000,
        "maxInputTokens": MAX_INPUT_TOKENS, "inputTokenCountRequests": 0, "inputTokenCounts": [],
        "modelTimeoutSeconds": DEFAULT_LLM_MODEL_TIMEOUT_SECONDS,
        "runTimeoutSeconds": DEFAULT_LLM_RUN_TIMEOUT_SECONDS,
        "startedAt": datetime.now(timezone.utc).isoformat(), "completed": False,
        "caseIds": [case["id"] for case, _ in prepared],
        "cases": [], "apiResponses": [],
    }

    active_operation_id = None
    active_request = None
    active_request_sha256 = None
    authorized_operations = set()
    counting_input = False
    pending_storage_error = None

    def save_capture(*, publish=True) -> None:
        if hasattr(output_dir, "files"):
            raw = (json.dumps(capture, ensure_ascii=False, indent=2) + "\n").encode()
            (output_dir / "capture.json").write_bytes(raw)
            artifacts = getattr(budget, "artifacts", None)
            if publish and artifacts is not None:
                artifacts.put("capture/capture.json", raw)
            return
        temporary = output_dir / "capture.partial.json"
        temporary.write_text(json.dumps(capture, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        temporary.replace(output_dir / "capture.json")
        if os.name == "posix":
            descriptor = os.open(output_dir, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        artifacts = getattr(budget, "artifacts", None)
        if publish and artifacts is not None:
            artifacts.put("capture/capture.json", (output_dir / "capture.json").read_bytes())

    async def record_attempt(request: httpx2.Request) -> None:
        nonlocal counting_input
        if str(request.url) == "https://api.openai.com/v1/responses/input_tokens":
            require(counting_input, "unexpected input counting request")
            return
        # 전송 직전에 예산을 확인하고 기록한다. 응답 유실·timeout도 시도 횟수에 포함한다.
        body = json.loads(request.content)
        messages = body.get("input")
        require(
            body.get("instructions") is None and isinstance(messages, list)
            and len(messages) == 2 and all(isinstance(message, dict) for message in messages)
            and messages[0].get("role") == "system" and messages[0].get("content") == instructions
            and messages[1].get("role") == "user",
            "model instructions differ from approved prompt",
        )
        require(active_request is not None and isinstance(messages[1].get("content"), str),
                "model request is not bound to a case")
        try:
            sent_payload = json.loads(messages[1]["content"])
        except (TypeError, ValueError) as error:
            raise ValueError("model request payload is invalid") from error
        expected_payload = {
            "question": active_request.question,
            "chunks": [{"index": index, **chunk.model_dump(by_alias=True, exclude={"id"})}
                       for index, chunk in enumerate(active_request.chunks)],
        }
        require(sent_payload == expected_payload, "model request differs from approved case")
        require(str(request.url) == "https://api.openai.com/v1/responses"
                and body.get("model") == model and body.get("max_output_tokens") == 2000
                and body.get("store") is False and not body.get("tools")
                and body.get("reasoning") == {"effort": "none"}
                and body.get("text", {}).get("format", {}).get("type") == "json_schema"
                and body.get("text", {}).get("format", {}).get("strict") is True,
                "unexpected model request")
        require(capture["modelApiCalls"] < limit, "model call budget exhausted")
        require(active_operation_id is not None and active_operation_id not in authorized_operations,
                "model operation was already attempted")
        require(set(body) <= {"model", "input", "instructions", "text", "reasoning",
                                   "max_output_tokens", "store", "stream"}, "unsupported input counting contract")
        capture["inputTokenCountRequests"] += 1
        save_capture()
        counting_input = True
        try:
            raw = await client.responses.input_tokens.with_raw_response.count(
                **{key: body[key] for key in ("model", "input", "instructions", "text", "reasoning") if key in body},
                timeout=DEFAULT_LLM_MODEL_TIMEOUT_SECONDS,
            )
            measured = raw.http_response.json()
        finally:
            counting_input = False
        tokens = measured.get("input_tokens") if isinstance(measured, dict) else None
        require(isinstance(measured, dict) and measured.get("object") == "response.input_tokens"
                and type(tokens) is int and 0 <= tokens <= MAX_INPUT_TOKENS, "input token count is missing or over limit")
        capture["inputTokenCounts"].append({"operationId": active_operation_id, "inputTokens": tokens})
        if budget is not None:
            await budget.authorize(capture["modelApiCalls"], model, 2000,
                                   operation_id=active_operation_id, input_token_count=tokens)
        authorized_operations.add(active_operation_id)
        request.extensions["llmops_budget"] = (capture["modelApiCalls"], active_operation_id)
        capture["modelApiCalls"] += 1
        save_capture()

    async def record_usage(response: httpx2.Response) -> None:
        nonlocal pending_storage_error
        if str(response.request.url) == "https://api.openai.com/v1/responses/input_tokens":
            return
        await response.aread()
        try:
            body = response.json()
        except ValueError:
            body = {}
        observation = response_record(response.status_code, body)
        response_id = body.get("id") if isinstance(body, dict) else None
        if isinstance(response_id, str) and re.fullmatch(r"resp_[A-Za-z0-9_-]{1,180}", response_id):
            observation["responseId"] = response_id
        capture["apiResponses"].append(observation)
        if budget is not None:
            sequence, operation_id = response.request.extensions["llmops_budget"]
            save_capture(publish=False)
            from support_program_evidence.integrations.artifact_client import ArtifactUnavailable
            from support_program_evidence.integrations.budget_client import BudgetUnavailable
            try:
                budget.record_usage_receipt(output_dir, sequence,
                                            model, 2000, response.status_code, body,
                                            operation_id=operation_id, request_sha256=active_request_sha256)
                save_capture()
                await budget.settle(sequence, observation["usage"], operation_id=operation_id)
            except (ArtifactUnavailable, BudgetUnavailable) as error:
                # Parse and durably preserve the already received answer first.
                # Stop before any further paid model call; never mask the failure.
                pending_storage_error = error

    client = AsyncOpenAI(
        api_key=key, base_url="https://api.openai.com/v1", max_retries=0,
        http_client=httpx2.AsyncClient(event_hooks={"request": [record_attempt], "response": [record_usage]}),
    )
    tracing = LLMTracing(tracing_settings)
    service = SupportProgramEvidenceAnswerService(SupportProgramEvidenceAnswerAgent(
        tracing=tracing,
        model=ChatOpenAI(
            model=model, api_key=key, use_responses_api=True, max_retries=0,
            root_async_client=client, async_client=client.chat.completions,
        ),
        model_timeout_seconds=DEFAULT_LLM_MODEL_TIMEOUT_SECONDS,
        run_timeout_seconds=DEFAULT_LLM_RUN_TIMEOUT_SECONDS,
        instructions=instructions,
    ), tracing)
    try:
        for case, request in prepared:
            active_operation_id = f"answer:{case['id']}"
            active_request = request
            record = {"caseId": case["id"], "requestSha256": request_digest(request)}
            active_request_sha256 = record["requestSha256"]
            response_offset = len(capture["apiResponses"])
            started = perf_counter()
            try:
                if tracing.client is not None:
                    record["traceId"] = uuid4().hex
                    answer = await service.answer(request, trace_id=record["traceId"])
                else:
                    answer = await service.answer(request)
                record.update(outcome="success", response=answer.model_dump(by_alias=True, mode="json"))
            except Exception as error:
                # Never persist SDK exception text, authentication headers or raw error bodies.
                record.update(outcome="error", errorType=type(error).__name__)
                if error.__cause__ is not None:
                    record["causeType"] = type(error.__cause__).__name__
                observed = capture["apiResponses"][response_offset:]
                record["diagnosticCategory"] = diagnose_response(observed[0], request) \
                    if len(observed) == 1 else "unknown"
            record["elapsedMs"] = round((perf_counter() - started) * 1000, 3)
            record["apiResponseIndexes"] = list(range(response_offset, len(capture["apiResponses"])))
            capture["cases"].append(record)
            capture["completed"] = len(capture["cases"]) == len(prepared) and all(
                item["outcome"] == "success" for item in capture["cases"]
            )
            if pending_storage_error is not None:
                save_capture(publish=False)
                raise pending_storage_error
            save_capture()
            if record["outcome"] == "error":
                break
        capture["completed"] = len(capture["cases"]) == len(prepared) and all(
            record["outcome"] == "success" for record in capture["cases"]
        )
    finally:
        try:
            capture["finishedAt"] = datetime.now(timezone.utc).isoformat()
            save_capture()
        finally:
            try:
                await client.close()
            finally:
                await tracing.close()
    return capture


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, default=evidence_root() / "fixture.json")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--capture", type=Path, help="recalculate a saved model run without API calls")
    mode.add_argument("--execute", action="store_true", help="make up to 12 paid answer calls; no embeddings or retries")
    parser.add_argument("--output-dir", type=Path, help="new directory required only with --execute")
    parser.add_argument("--case-id", action="append", help="select fixture questions in fixture order; repeat to select several")
    args = parser.parse_args()
    if bool(args.output_dir) != args.execute:
        parser.error("--execute and a new --output-dir must be used together")
    if args.capture and args.case_id:
        parser.error("saved captures already identify their selected cases")
    try:
        fixture, prepared, fixture_hash = load_fixture(args.fixture)
        if args.case_id:
            prepared = select_cases(prepared, args.case_id)
        capture = json.loads(args.capture.read_text(encoding="utf-8")) if args.capture else None
        if args.execute:
            capture = asyncio.run(execute(prepared, fixture_hash, args.output_dir))
        result = report(fixture, prepared, fixture_hash, capture)
        if args.execute:
            (args.output_dir / "report.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n",
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if capture is not None and not result["completed"] else 0
    except (ValueError, OSError) as error:
        print(f"Evaluation failed: {type(error).__name__}. Check fixture, capture and output paths.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
