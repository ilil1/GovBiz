"""GovBiz 공고 답변 라우터 → 마스킹 → SQLite → SDK HTTP 계약."""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import ai_security, saas_delivery
from app.main import create_app
from app.saas_traces import request_event
from app.support_program_evidence.models import SupportProgramEvidenceAnswerOutput
from tests.support_program_evidence.test_router import TEST_SETTINGS, FixedAnswerAgent, valid_chunk


def sample():
    chunks = [
        valid_chunk(document_id="BIZINFO:PBLN:9981", order=i, text=text)
        for i, text in enumerate((
            "가상 공고입니다. 서류 문의는 demo-support@example.org로 보내세요.",
            "참가 신청은 2026년 12월 31일까지입니다. 문의 전화는 010-0000-1234입니다.",
        ))
    ]
    for row in chunks:
        row.pop("contentHash")
    agent = FixedAnswerAgent(SupportProgramEvidenceAnswerOutput(
        answer="참가 신청은 2026년 12월 31일까지입니다.",
        answerStatus="ANSWERED", citationChunkIds=[chunks[1]["id"]],
    ))
    return agent, {"question": "[연동 검증] 신청 마감일은 언제인가요? 연락처 demo-user@example.org", "chunks": chunks}


def test_masked_evidence_http(monkeypatch, tmp_path):
    packets = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            packets.append(body)
            self.send_response(201)
            self.end_headers()
            self.wfile.write(json.dumps({"event_id": body["event_id"]}).encode())

    with HTTPServer(("127.0.0.1", 0), Receiver) as server:
        for k, v in {
            "ENABLED": "true", "REQUESTS": "true", "CAPTURE_CONTENT": "true",
            "DAILY": "false", "API_KEY": "llm_test", "STATE_DIR": str(tmp_path),
            "URL": f"http://127.0.0.1:{server.server_port}",
        }.items():
            monkeypatch.setenv("GOVBIZ_SAAS_" + k, v)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            agent, body = sample()
            app = create_app(settings=TEST_SETTINGS, support_program_evidence_answer_agent=agent)
            with TestClient(app) as client:
                response = client.post("/internal/v1/support-program-evidence/answers", json=body)
                assert response.status_code == 200
                assert response.json()["citationChunkIds"] == [body["chunks"][1]["id"]]
                assert response.json()["answer"] == agent.output.answer
        finally:
            server.shutdown()
            thread.join()
    packet, = packets
    assert packet["content"]["cited"] == [2]
    assert packet["content"]["answer"] == agent.output.answer
    assert "[이메일]" in packet["content"]["question"]
    evidence = packet["details"]["evidence"]
    assert "[1]" in evidence and "[2]" in evidence and "[전화번호]" in evidence and "[이메일]" in evidence
    assert packet["details"]["answer_status"] == "answered"
    for raw in ("example.org", "010-0000-1234", "BIZINFO:PBLN", body["chunks"][1]["id"]):
        assert raw not in json.dumps(packet)
    with saas_delivery.database() as db:
        assert db.execute("SELECT count(*) FROM pending").fetchone()[0] == 0


def test_capture_fails_closed(monkeypatch):
    event = {"details": {}}
    token = request_event.set(event)
    try:
        agent, body = sample()
        payload = SimpleNamespace(question=body["question"], chunks=[SimpleNamespace(
            id="1", document_id="fake", text="고객 전화 010-0000-1234")])
        monkeypatch.setenv("GOVBIZ_SAAS_CAPTURE_CONTENT", "false")
        asyncio.run(ai_security.capture_evidence(payload, agent.output))
        assert event == {"details": {}}
        monkeypatch.setenv("GOVBIZ_SAAS_CAPTURE_CONTENT", "true")
        monkeypatch.setattr(ai_security.ai_guardrails, "mask_tool_text", lambda text: text)
        asyncio.run(ai_security.capture_evidence(payload, agent.output))
        assert event == {"details": {}}
    finally:
        request_event.reset(token)


def test_answer_and_document_masking():
    text = "문의 메일은 demo\u2060-support@example.org 또는 010-0000-1234입니다."
    assert ai_security._saas_excerpt(text, 4000) == "문의 메일은 [이메일] 또는 [전화번호]입니다."


@pytest.mark.parametrize("allow", [False, True])
def test_blocked_document_requires_separate_consent(monkeypatch, allow):
    async def blocked(*args, **kwargs):
        return False

    monkeypatch.setenv("GOVBIZ_SAAS_CAPTURE_CONTENT", "true")
    monkeypatch.setenv("GOVBIZ_SAAS_CAPTURE_SECURITY_EXCERPTS", str(allow))
    monkeypatch.setattr(ai_security.ai_guardrails, "allows_text", blocked)
    event = {}
    token = request_event.set(event)
    try:
        with pytest.raises(ai_security.SecurityBlocked):
            asyncio.run(ai_security.inspect_text("문의 demo@example.org", "document"))
        check, = event["security"]
        assert check["action"] == "block"
        assert ("excerpt" in check) == allow
        assert "example.org" not in json.dumps(event)
    finally:
        request_event.reset(token)
