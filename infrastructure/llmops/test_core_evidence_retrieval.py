"""Offline recorder and real AI/SDK/local-Qdrant checks; the JVM/MySQL path runs in CI."""

import asyncio
import importlib.util
import json
import threading
from dataclasses import replace
from hashlib import sha256
from http.server import ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import core_evidence_retrieval as retrieval
import pytest
import rag_capture_app as recorder
from app.main import create_app
from fastapi.testclient import TestClient
from qdrant_client import AsyncQdrantClient
from test_core_evidence_trace import documents
from tests.support_program_evidence.test_tracing import (
    trace_environment as trace_environment,  # noqa: PLC0414
)
from tests.test_bootstrap import OPENAI_SETTINGS

spec = importlib.util.spec_from_file_location(
    "rag_openai_fixture", Path(__file__).resolve().parents[1] / "stubs/openai/server.py"
)
stub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stub)


def chunks_for(content):
    # Actual Core chunking runs in the Compose integration test.
    version = sha256(content.encode()).hexdigest()
    return [
        {
            "id": sha256(f"{recorder.PROGRAM}\0{version}\0{order}".encode()).hexdigest(),
            "documentId": recorder.PROGRAM,
            "order": order,
            "text": text,
            "contentHash": sha256(text.encode()).hexdigest(),
        }
        for order, text in enumerate(content.split("\n\n"))
    ]


def metadata():
    return {
        "kind": "integration-stub",
        "model": "test-model",
        "embeddingModel": "text-embedding-3-small",
        "paidModelApiCalls": 0,
    }


@pytest.mark.parametrize(
    "environment",
    [
        {},
        {"RAG_CAPTURE_FIXTURE": "true"},
        {
            "RAG_CAPTURE_FIXTURE": "true",
            "OPENAI_API_KEY": "catalog-verification-key-never-sent",
            "OPENAI_BASE_URL": "https://api.openai.com/v1",
        },
        {
            "RAG_CAPTURE_FIXTURE": "true",
            "OPENAI_API_KEY": "actual-key",
            "OPENAI_BASE_URL": "http://govbiz-catalog-check-123456789abc-openai-stub-1:8002/v1",
        },
    ],
)
def test_recorder_refuses_non_fixture_execution(monkeypatch, tmp_path, environment):
    for key in ("RAG_CAPTURE_FIXTURE", "OPENAI_API_KEY", "OPENAI_BASE_URL"):
        monkeypatch.delenv(key, raising=False)
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(recorder, "CAPTURE_PATH", tmp_path / "wire.jsonl")
    with pytest.raises(ValueError, match="disposable"):
        recorder.create_app()
    assert not recorder.CAPTURE_PATH.exists()


def test_recorder_uses_runtime_settings_and_refuses_to_overwrite_an_old_run(monkeypatch, tmp_path):
    monkeypatch.setenv("RAG_CAPTURE_FIXTURE", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "catalog-verification-key-never-sent")
    monkeypatch.setenv(
        "OPENAI_BASE_URL",
        "http://govbiz-catalog-check-123456789abc-openai-stub-1:8002/v1",
    )
    monkeypatch.setenv("OPENAI_MODEL", "explicit-fixture-model")
    monkeypatch.setattr(recorder, "CAPTURE_PATH", tmp_path / "wire.jsonl")
    monkeypatch.setattr("app.main.create_app", lambda **kwargs: object())
    assert isinstance(recorder.create_app(), recorder.RagCaptureApp)
    execution = json.loads(recorder.CAPTURE_PATH.read_text())["execution"]
    assert execution["model"] == "explicit-fixture-model" and execution["paidModelApiCalls"] == 0
    with pytest.raises(FileExistsError):
        recorder.create_app()


def test_recorder_preserves_segmented_http_bytes_without_recording_unrelated_text(
    tmp_path,
):
    async def run(payload, path):
        incoming = json.dumps(payload).encode()
        outgoing = b'{"indexedCount":6}'
        messages = iter(
            [
                {"type": "http.request", "body": incoming[:10], "more_body": True},
                {"type": "http.request", "body": incoming[10:], "more_body": False},
            ]
        )
        sent = []

        async def receive():
            return next(messages)

        async def send(message):
            sent.append(message)

        async def app(scope, receive, send):
            assert (await receive())["body"] + (await receive())["body"] == incoming
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": outgoing[:5], "more_body": True})
            await send({"type": "http.response.body", "body": outgoing[5:], "more_body": False})

        wrapper = recorder.RagCaptureApp(app, path)
        await wrapper(
            {
                "type": "http",
                "path": recorder.PREFIX + "chunks",
                "headers": [(b"traceparent", b"00-" + b"a" * 32 + b"-" + b"b" * 16 + b"-01")],
            },
            receive,
            send,
        )
        assert b"".join(item.get("body", b"") for item in sent) == outgoing

    source = json.loads(retrieval.SOURCE.read_bytes())["content"]
    path = tmp_path / "wire.jsonl"
    asyncio.run(run({"chunks": chunks_for(source)}, path))
    assert json.loads(path.read_text())["request"]["chunks"] == chunks_for(source)
    before = path.read_bytes()
    asyncio.run(
        run(
            {"chunks": [{"documentId": recorder.PROGRAM, "text": "user private data"}]},
            path,
        )
    )
    assert path.read_bytes() == before


def test_source_update_refuses_foreign_existing_snapshot():
    calls = []

    def sql(service, statement):
        calls.append(statement)
        return "unexpected-source-hash"

    with pytest.raises(AssertionError, match="unexpected source"):
        retrieval.replace_owned_source(sql, "synthetic", "a" * 64)
    assert len(calls) == 1 and calls[0].startswith("SELECT")


def test_ai_retrieval_separates_citation_misses_failures_and_new_source_ids(
    trace_environment, monkeypatch, tmp_path
):
    settings, exporter = trace_environment
    monkeypatch.setenv("CORE_TRACE_FIXTURE", "true")
    stub.TRACE_COUNTS.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), stub.Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setattr(
        "app.bootstrap.AsyncQdrantClient",
        lambda **kwargs: AsyncQdrantClient(location=":memory:"),
    )
    source = json.loads(retrieval.SOURCE.read_bytes())
    app = create_app(
        settings=replace(OPENAI_SETTINGS, langfuse=settings, openai_embedding_dimensions=3)
    )
    path = tmp_path / "wire.jsonl"
    path.write_text(json.dumps({"execution": metadata()}) + "\n")
    nonce = retrieval.fixture_nonce()
    assert len(nonce) == 32 and set(nonce) <= set("abcdef")
    replay = []
    try:
        with TestClient(recorder.RagCaptureApp(app, path)) as client:
            old_ids = set()
            for version, content, scenarios in [
                ("v1", source["content"], retrieval.SCENARIOS),
                ("v2", source["updatedContent"], ("ok",)),
            ]:
                chunks = chunks_for(content)
                for scenario in scenarios:
                    tid = uuid4().hex
                    question = (
                        f"PRIVATE-RAG-QUERY-{nonce}-{'ok' if scenario == 'hit' else scenario}"
                    )
                    headers = {"traceparent": f"00-{tid}-{'1' * 16}-01"}
                    assert (
                        client.put(
                            recorder.PREFIX + "chunks",
                            json={"chunks": chunks},
                            headers=headers,
                        ).status_code
                        == 200
                    )
                    search = client.post(
                        recorder.PREFIX + "search",
                        json={
                            "question": question,
                            "limit": 5,
                            "eligibleChunks": [
                                {key: value for key, value in chunk.items() if key != "text"}
                                for chunk in chunks
                            ],
                        },
                        headers=headers,
                    )
                    body, code = {"code": "AI_SERVICE_UNAVAILABLE"}, 503
                    if search.status_code == 200:
                        by_id = {chunk["id"]: chunk for chunk in chunks}
                        retrieved = [
                            {k: v for k, v in by_id[match["id"]].items() if k != "contentHash"}
                            for match in search.json()["matches"]
                        ]
                        answer = client.post(
                            recorder.PREFIX + "answers",
                            json={"question": question, "chunks": retrieved},
                            headers=headers,
                        )
                        if answer.status_code == 200:
                            code, result = 200, answer.json()
                            body = {
                                "answer": result["answer"],
                                "answerStatus": result["answerStatus"],
                                "citations": [
                                    {
                                        "excerpt": by_id[cid]["text"],
                                        "sourceUrl": "https://example.invalid/fixture",
                                        "sourceLabel": "기업마당 상세 본문",
                                        "chunkOrder": by_id[cid]["order"],
                                    }
                                    for cid in result["citationChunkIds"]
                                ],
                            }
                    wire = [json.loads(line) for line in path.read_text().splitlines()][1:]
                    calls = [row for row in wire if row["traceId"] == tid]
                    replay.append((version, scenario, question, tid, code, body, calls))
                assert not old_ids.intersection(chunk["id"] for chunk in chunks)
                old_ids = {chunk["id"] for chunk in chunks}
        assert exporter.get_finished_spans()
        # Source refresh changes chunk IDs but can reuse the question embedding.
        assert stub.TRACE_COUNTS[f"PRIVATE-RAG-QUERY-{nonce}-ok"] == {
            "embedding": 1,
            "answer": 3,
        }
        verify_retrieval_with_ai_responses(monkeypatch, tmp_path, nonce, replay)

        # A successful HTTP status still has to fail the check if ranking or scope regresses.
        _, scenario, question, _, code, body, calls = replay[0]
        chunks = calls[0]["request"]["chunks"]
        expected = retrieval.check_chunks(chunks, source["content"], source["expectedQuotes"])
        matches = calls[1]["response"]["matches"]
        source_url = body["citations"][0]["sourceUrl"]
        check_args = (scenario, question, chunks, expected, calls, code, body, source_url)
        with monkeypatch.context() as patch:
            patch.setitem(calls[1]["response"], "matches", matches[::-1])
            with pytest.raises(AssertionError, match="Wrong search order"):
                retrieval.check_retrieval(*check_args)
        with monkeypatch.context() as patch:
            updated_id = chunks_for(source["updatedContent"])[0]["id"]
            patch.setitem(matches[0], "id", updated_id)
            with pytest.raises(AssertionError, match="Stale or foreign search match"):
                retrieval.check_retrieval(*check_args)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def verify_retrieval_with_ai_responses(monkeypatch, tmp_path, nonce, replay):
    # Core HTTP and Langfuse are controlled here; the full JVM/MySQL/readback path is a CI check.
    monkeypatch.setattr(retrieval, "fixture_nonce", lambda: nonce)
    updates = []
    monkeypatch.setattr(
        retrieval,
        "replace_owned_source",
        lambda sql, content, previous: updates.append((content, previous)),
    )
    program = {
        "id": "PBLN_COMPOSE_EXPORT",
        "sourceCode": "BIZINFO",
        "sourceUrl": "https://example.invalid/fixture",
    }
    for partial in (False, True):
        logs, wire, spans = [], [{"execution": metadata()}], []
        sequence = iter(replay)

        def post(
            url,
            question,
            *,
            session_token,
            sequence=sequence,
            partial=partial,
            logs=logs,
            wire=wire,
            spans=spans,
        ):
            version, scenario, expected_question, tid, code, body, calls = next(sequence)
            assert question == expected_question
            assert session_token == "member-session"
            if partial and scenario == "hit":
                raise OSError("injected Core disconnect")
            logs.append("support_program_evidence trace_id=" + tid)
            wire.extend(calls)
            base = (
                scenario
                if scenario in {"ok", "hit", "fail", "timeout", "invalid-citation", "search-fail"}
                else "hit"
            )
            spans[:] = documents(
                base,
                tid,
                query_cache="hit" if version == "v2" or scenario == "hit" else "miss",
            )
            for span in spans:
                if span["name"] == "evidence.core.chunk":
                    span["metadata"]["chunk_count"] = 6
                if span["name"] == "evidence.index":
                    span["metadata"]["missing_count"] = 6 if base == "ok" else 0
                if span["name"] == "evidence.search" and scenario != "search-fail":
                    span["metadata"]["embedding_cache_state"] = (
                        "hit" if version == "v2" or scenario == "hit" else "miss"
                    )
            return code, body

        monkeypatch.setattr(retrieval.trace, "post_question", post)
        monkeypatch.setattr(retrieval, "read_observations", lambda env, tid, spans=spans: spans)
        output = tmp_path / ("partial.json" if partial else "complete.json")
        args = {
            "core_url": "http://core.invalid",
            "session_token": "member-session",
            "environment": {"LANGFUSE_SECRET_KEY": "sk-local"},
            "core_logs": lambda logs=logs: "\n".join(logs),
            "read_wire": lambda wire=wire: "\n".join(json.dumps(row) for row in wire),
            "sql": None,
            "program": program,
            "output": output,
        }
        if partial:
            with pytest.raises(OSError, match="disconnect"):
                retrieval.verify_retrieval(**args)
            saved = json.loads(output.read_bytes())
            assert saved["status"] == saved["versions"][0]["status"] == "failed"
            assert [item["id"] for item in saved["versions"][0]["cases"]] == ["ok"]
        else:
            retrieval.verify_retrieval(**args)
            report = json.loads(output.read_bytes())
            assert report["status"] == "passed"
            assert report["paid_model_api_calls"] == 0
            original, updated = report["versions"]
            rows = {case["id"]: case for case in original["cases"]}
            assert list(rows) == list(retrieval.SCENARIOS)
            assert rows["ok"]["retrievalRecallAtK"] == rows["ok"]["answerCitationRecall"] == 1
            assert rows["ok"]["retrievedChunkIds"] == rows["hit"]["retrievedChunkIds"]
            assert rows["miss"]["retrievalRecallAtK"] == rows["miss"]["answerCitationRecall"] == 0
            assert rows["citation-miss"]["retrievalRecallAtK"] == 1
            assert rows["citation-miss"]["answerCitationRecall"] == 0.5
            assert rows["insufficient"]["answerCitationRecall"] is None
            assert rows["search-fail"]["retrievalRecallAtK"] is None
            for name in ("fail", "timeout", "invalid-citation"):
                assert rows[name]["retrievalRecallAtK"] == 1
                assert rows[name]["answerCitationRecall"] is None
            assert sum(case["publicStatus"] == 503 for case in rows.values()) == 4
            assert updated["cases"][0]["retrievalRecallAtK"] == 1
            assert not set(updated["cases"][0]["retrievedChunkIds"]) & set(
                rows["ok"]["retrievedChunkIds"]
            )
    assert len(updates) == 3
