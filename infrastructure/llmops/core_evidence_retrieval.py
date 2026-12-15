"""Check current Core → AI retrieval and citation IDs in the disposable Compose fixture."""

import json
import time
from hashlib import sha256
from pathlib import Path

import core_evidence_trace as trace
from core_search_trace import fixture_nonce, read_observations, require
from govbiz_ai_runtime.support_program_evidence.models import (
    SupportProgramEvidenceAnswerRequest,
    SupportProgramEvidenceAnswerResponse,
    SupportProgramEvidenceBatchRequest,
    SupportProgramEvidenceSearchRequest,
    SupportProgramEvidenceSearchResponse,
)

ROOT = Path(__file__).resolve().parents[2]
SOURCE = (
    ROOT
    / "backend/core-service/src/test/resources/support-program-evidence/rag-synthetic-source.json"
)
SCENARIOS = (
    "ok",
    "hit",
    "miss",
    "citation-miss",
    "insufficient",
    "fail",
    "timeout",
    "invalid-citation",
    "search-fail",
)


def replace_owned_source(sql, content, previous_hash):
    # sql is supplied only after verify-catalog-separation proves ownership of its fresh project.
    where = "source_code='BIZINFO' AND source_program_id='PBLN_COMPOSE_EXPORT'"
    require(
        sql(
            "mysql",
            "SELECT content_hash FROM support_program_source_document WHERE " + where,
        )
        == previous_hash,
        "Refuse to change an unexpected source snapshot",
    )
    source_hash = sha256(content.encode()).hexdigest()
    sql(
        "mysql",
        "UPDATE support_program_source_document SET content=CONVERT(0x"
        + content.encode().hex()
        + " USING utf8mb4),content_hash='"
        + source_hash
        + "',fetched_at=DATE_ADD(UTC_TIMESTAMP(6), INTERVAL 9 HOUR) WHERE "
        + where
        + " AND content_hash='"
        + previous_hash
        + "'",
    )
    require(
        sql(
            "mysql",
            "SELECT content_hash FROM support_program_source_document WHERE " + where,
        )
        == source_hash,
        "Synthetic source version did not change",
    )


def check_chunks(chunks, content, quotes):
    """Match the synthetic source to the current Core chunk identities."""
    SupportProgramEvidenceBatchRequest.model_validate({"chunks": chunks})
    require(len(chunks) == 6, "Expected six Core chunks")
    require("\n\n".join(row["text"] for row in chunks) == content, "Wrong source content")
    document = "BIZINFO:" + trace.PROGRAM_ID
    version = sha256(content.encode()).hexdigest()
    for order, row in enumerate(chunks):
        expected_id = sha256(f"{document}\0{version}\0{order}".encode()).hexdigest()
        require(
            row["id"] == expected_id and row["documentId"] == document and row["order"] == order,
            "Wrong source version or chunk order",
        )
    expected = []
    for quote in quotes:
        matches = [chunk["id"] for chunk in chunks if quote in chunk["text"]]
        require(len(matches) == 1, "Expected evidence missing or ambiguous")
        expected.extend(matches)
    require(len(set(expected)) == 2, "Expected evidence must span two chunks")
    return expected


def check_retrieval(scenario, question, chunks, expected, calls, code, body, source_url):
    """Check the actual top five, the context passed to the answer model and public citations."""
    require(
        [row["operation"] for row in calls]
        == (["chunks", "search"] if scenario == "search-fail" else ["chunks", "search", "answers"]),
        f"Unexpected AI call sequence for {scenario}: {[row['operation'] for row in calls]} (HTTP {code})",
    )
    index, search = calls[:2]
    require(
        index["request"] == {"chunks": chunks}
        and index["status"] == 200
        and index["response"] == {"indexedCount": len(chunks)},
        "Wrong index acknowledgement",
    )
    eligible = [{k: v for k, v in c.items() if k != "text"} for c in chunks]
    SupportProgramEvidenceSearchRequest.model_validate(search["request"])
    require(
        search["request"] == {"question": question, "eligibleChunks": eligible, "limit": 5},
        "Search request differs from current Core chunks",
    )
    if scenario == "search-fail":
        require(search["status"] == code == 503, "Search failure was hidden")
        return {"retrievalRecallAtK": None, "answerCitationRecall": None}

    require(search["status"] == 200, "Search failed")
    response = search["response"]
    SupportProgramEvidenceSearchResponse.model_validate(response)
    matches = response["matches"]
    ids = [match["id"] for match in matches]
    require(
        response["question"] == question and len(ids) == len(set(ids)) == 5,
        "Incomplete or duplicate top five",
    )
    require(
        all({k: v for k, v in match.items() if k != "score"} in eligible for match in matches),
        "Stale or foreign search match",
    )
    require(
        matches == sorted(matches, key=lambda m: (-m["score"], m["id"])),
        "Wrong search order",
    )
    by_id = {row["id"]: row for row in chunks}
    answer = calls[2]
    SupportProgramEvidenceAnswerRequest.model_validate(answer["request"])
    require(
        answer["request"]
        == {
            "question": question,
            "chunks": [{k: v for k, v in by_id[cid].items() if k != "contentHash"} for cid in ids],
        },
        "Answer context differs from ranked original chunks",
    )

    required = set(expected[:1] if scenario == "miss" else expected)
    recall = None if scenario == "insufficient" else len(required.intersection(ids)) / len(required)
    if recall is not None:
        require(recall == (0 if scenario == "miss" else 1), "Unexpected retrieval recall")
    result = {
        "retrievedChunkIds": ids,
        "retrievalRecallAtK": recall,
        "answerCitationRecall": None,
    }
    if scenario in {"fail", "timeout", "invalid-citation"}:
        require(answer["status"] == code == 503, "Answer failure was hidden")
        return result

    value = answer["response"]
    require(answer["status"] == code == 200, "Answer failed")
    SupportProgramEvidenceAnswerResponse.model_validate(value)
    require(
        all(body.get(key) == value[key] for key in ("answer", "answerStatus")),
        "Core public answer differs from AI response",
    )
    cited = value["citationChunkIds"]
    require(set(cited) <= set(ids), "Citation outside retrieved evidence")
    require(
        body["citations"]
        == [
            {
                "excerpt": by_id[cid]["text"],
                "sourceUrl": source_url,
                "sourceLabel": trace.SOURCE_LABEL,
                "chunkOrder": by_id[cid]["order"],
            }
            for cid in cited
        ],
        "Core citations differ from ranked originals",
    )
    if scenario == "insufficient":
        require(
            value["answerStatus"] == "INSUFFICIENT_EVIDENCE" and not cited,
            "Unexpected evidence",
        )
    else:
        citation_recall = len(required.intersection(cited)) / len(required)
        require(
            value["answerStatus"] == "ANSWERED"
            and citation_recall == {"miss": 0, "citation-miss": 0.5}.get(scenario, 1),
            "Unexpected citation recall",
        )
        result["answerCitationRecall"] = citation_recall
    return result


def verify_retrieval(
    *, core_url, session_token, environment, core_logs, read_wire, sql, program, output
):
    require(not output.exists(), "Use a new retrieval result file")
    require(
        program["id"] == trace.PROGRAM_ID and program["sourceCode"] == "BIZINFO",
        "Unexpected RAG fixture program",
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "status": "running",
        "paid_model_api_calls": 0,
        "source_transport": "synthetic-database-snapshot",
        "source_fixture_sha256": sha256(SOURCE.read_bytes()).hexdigest(),
        "versions": [],
    }
    source = json.loads(SOURCE.read_bytes())
    require(
        source["schemaVersion"] == "core-rag-synthetic-source-v1"
        and source["dataType"] == "synthetic",
        "Invalid synthetic source",
    )
    previous = sha256(trace.SOURCE_TEXT.encode()).hexdigest()
    nonce = fixture_nonce()
    seen_traces = set()
    previous_ids = set()
    try:
        for version, content, scenarios in (
            ("v1", source["content"], SCENARIOS),
            ("v2", source["updatedContent"], ("ok",)),
        ):
            replace_owned_source(sql, content, previous)
            previous = sha256(content.encode()).hexdigest()
            record = {"version": version, "status": "running", "cases": []}
            report["versions"].append(record)
            chunks = None
            for scenario in scenarios:
                question = f"PRIVATE-RAG-QUERY-{nonce}-{'ok' if scenario == 'hit' else scenario}"
                before = set(trace.TRACE_PATTERN.findall(core_logs()))
                code, body = trace.post_question(core_url, question, session_token=session_token)
                deadline = time.monotonic() + 10
                while True:
                    current = set(trace.TRACE_PATTERN.findall(core_logs())) - before
                    if current or time.monotonic() >= deadline:
                        break
                    time.sleep(0.2)
                require(len(current) == 1, "Missing or ambiguous actual Core trace")
                trace_id = current.pop()
                require(
                    trace_id not in seen_traces and trace_id != "a" * 32,
                    "Reused or client-controlled Core trace",
                )
                seen_traces.add(trace_id)
                wire = [json.loads(line) for line in read_wire().splitlines() if line]
                execution = wire[0]["execution"]
                require(
                    execution["kind"] == "integration-stub" and execution["paidModelApiCalls"] == 0,
                    "Expected the disposable model stub",
                )
                calls = [item for item in wire[1:] if item["traceId"] == trace_id]
                if chunks is None:
                    require(
                        calls and calls[0]["operation"] == "chunks",
                        "No Core chunk output",
                    )
                    chunks = calls[0]["request"]["chunks"]
                    expected = check_chunks(chunks, content, source["expectedQuotes"])
                    require(
                        not ({chunk["id"] for chunk in chunks} & previous_ids),
                        "Source version reused old chunk IDs",
                    )
                result = check_retrieval(
                    scenario,
                    question,
                    chunks,
                    expected,
                    calls,
                    code,
                    body,
                    program["sourceUrl"],
                )
                if scenario == "ok":
                    first = calls[1]["response"]
                elif scenario == "hit":
                    require(
                        calls[1]["response"] == first,
                        "Cache hit changed search results",
                    )
                record["cases"].append(
                    {
                        "id": scenario,
                        "traceId": trace_id,
                        "publicStatus": code,
                        **result,
                    }
                )
                base_scenario = scenario if scenario in trace.SCENARIOS else "hit"
                query_cache = "hit" if version == "v2" or scenario == "hit" else "miss"
                deadline = time.monotonic() + 90
                while True:
                    spans = read_observations(environment, trace_id)
                    if len(spans) >= trace.observation_count(base_scenario, query_cache) and all(
                        item.get("endTime") for item in spans
                    ):
                        break
                    require(
                        time.monotonic() < deadline,
                        "Actual RAG Langfuse readback timed out",
                    )
                    time.sleep(1)
                record["cases"][-1]["observations"] = trace.verify_observations(
                    spans,
                    trace_id,
                    base_scenario,
                    [
                        question,
                        *source["expectedQuotes"],
                        environment["LANGFUSE_SECRET_KEY"],
                    ],
                    chunk_count=6,
                    query_cache=query_cache,
                )
            previous_ids = {chunk["id"] for chunk in chunks}
            record["status"] = "passed"
            print("PASS: Core multi-chunk retrieval " + version, flush=True)
        report["status"] = "passed"
    except BaseException:
        report["status"] = "failed"
        for record in report["versions"]:
            if record["status"] == "running":
                record["status"] = "failed"
        raise
    finally:
        with output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
