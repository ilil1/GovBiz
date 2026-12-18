import hashlib
import json
from io import BytesIO
from time import monotonic
from unittest.mock import Mock

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import cheezone, cheezone_assets
from app.main import create_app
from app.support_program_evidence.models import SupportProgramEvidenceAnswerOutput
from tests.support_program_evidence.test_router import TEST_SETTINGS, FixedAnswerAgent, valid_chunk


def test_assets_are_pinned_and_missing_or_modified_data_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("CHEEZONE_MODEL_DIR", str(tmp_path))
    monkeypatch.setattr(cheezone_assets, "FILES", {"tokenizer.json": hashlib.sha256(b"ok").hexdigest()})
    with pytest.raises(RuntimeError, match="CheezOne"):
        cheezone_assets.verified_directory()
    (tmp_path / "tokenizer.json").write_bytes(b"invalid")
    monkeypatch.setattr(cheezone_assets.urllib.request, "urlopen", lambda *a, **kw: BytesIO(b"wrong"))
    with pytest.raises(RuntimeError, match="SHA-256"):
        cheezone_assets.prepare()
    assert (tmp_path / "tokenizer.json").read_bytes() == b"invalid"


@pytest.mark.anyio
async def test_real_cpu_inference_on_public_notice():
    _, model = cheezone.load_model()
    assert model.get_providers() == ["CPUExecutionProvider"]
    elapsed, detection = await cheezone.observe("지원사업에 필요한 제출 서류와 신청 일정을 알려주세요.")
    assert elapsed >= 0 and detection is None


def test_real_evidence_request_does_not_flag_the_notice_because_of_its_chunk_id():
    chunk = valid_chunk(
        document_id="BIZINFO:LOCAL:CHEEZONE-TEST",
        text="지역 중소기업 수출 지원사업의 접수 기간은 2026년 3월입니다.",
    )
    chunk.pop("contentHash")
    agent = FixedAnswerAgent(SupportProgramEvidenceAnswerOutput(
        answer="접수 기간은 2026년 3월입니다.", answerStatus="ANSWERED", citationChunkIds=[chunk["id"]],
    ))
    with TestClient(create_app(settings=TEST_SETTINGS, support_program_evidence_answer_agent=agent)) as client:
        response = client.post("/internal/v1/support-program-evidence/answers", json={
            "question": "이 공고의 신청 기간은 언제인가요?", "chunks": [chunk],
        })
    assert response.status_code == 200
    assert response.json()["citationChunkIds"] == [chunk["id"]]
    document = next(row for row in json.loads(response.headers["x-govbiz-ai-security"]) if row["stage"] == "document")
    assert document["cheezone"] == 1 and "detections" not in document


def test_overlapping_windows_report_a_later_detection_once(monkeypatch):
    tokenizer, _ = cheezone.load_model()
    session = Mock()
    session.run.side_effect = [[np.array([[0., 2.]])], [np.array([[0., 3.]])]]
    monkeypatch.setattr(cheezone, "load_model", lambda: (tokenizer, session))
    text = "지원 공고 신청 기간 " * 150
    hit = cheezone._classify(text, monotonic() + 10)
    assert hit.score_bps == 9526
    window = tokenizer.encode(text).overflowing[0]
    assert hit.start == window.offsets[1][0] > 0
    assert hit.end == window.offsets[-2][1]
    assert session.run.call_count == 2
    first, second = (call.args[1]["input_ids"][0] for call in session.run.call_args_list)
    assert len(first) == 384
    assert np.array_equal(first[-129:-1], second[1:129])


@pytest.mark.anyio
async def test_too_long_and_timed_out_scans_count_as_incomplete(monkeypatch):
    session = Mock()
    monkeypatch.setattr(cheezone, "load_model", session)
    assert await cheezone.observe("가" * 32_769) is None
    session.assert_not_called()
    monkeypatch.setattr(cheezone, "TIMEOUT_SECONDS", 0)
    assert await cheezone.observe("사업 신청") is None


@pytest.mark.anyio
async def test_invalid_output_is_not_a_negative_prediction(monkeypatch, caplog):
    tokenizer, _ = cheezone.load_model()
    session = Mock()
    session.run.return_value = [np.array([[np.nan, 0.]])]
    monkeypatch.setattr(cheezone, "load_model", lambda: (tokenizer, session))
    assert await cheezone.observe("비공개 질문") is None
    assert "cheezone_incomplete" in caplog.text and "비공개 질문" not in caplog.text
