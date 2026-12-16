"""Prefect 실행 순서에서 실패·중복 실행을 정상 완료로 숨기지 않는지 검증한다."""

import json
from pathlib import Path

import pytest
from filelock import FileLock, Timeout

from pipelines.orchestration import capture

HERE = Path(__file__).resolve().parents[3] / "evaluation/answer-history"
FIXTURE = HERE / "target-coverage-fixture.json"
CAPTURE = HERE / "runs/target-coverage-20260907-v1/capture.json"


@pytest.fixture(autouse=True)
def isolate_lock_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(capture, "ROOT", tmp_path)


def test_capture_cli_prints_json_for_saved_answers(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("PREFECT_API_URL", "http://localhost")
    monkeypatch.setattr("sys.argv", [
        "capture", "--fixture", str(FIXTURE), "--capture", str(CAPTURE),
        "--reference", str(CAPTURE), "--output-dir", str(tmp_path),
    ])
    result = {"status": "completed", "label": "저장 답변"}
    monkeypatch.setattr(capture, "evaluate_capture", lambda *args: result)
    capture.main()
    assert json.loads(capsys.readouterr().out) == result


@pytest.mark.parametrize("stage", ["prepare", "compare", "publish"])
def test_required_step_failure_is_not_marked_completed(monkeypatch, tmp_path, stage):
    for name in ["prepare", "compare", "publish"]:
        monkeypatch.setattr(capture, name, getattr(capture, name).fn)
    def fail(*args):
        raise RuntimeError("test failure")
    monkeypatch.setattr(capture, stage, fail)
    output = tmp_path / "run"
    with pytest.raises(RuntimeError, match="test failure"):
        capture.evaluate_capture.fn(str(FIXTURE), str(CAPTURE), str(CAPTURE), str(output))
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["status"] == "failed"
    assert manifest["report_format"] == "evaluation-run-comparison-v1"


def test_non_json_comparison_is_rejected_before_publishing_scores(monkeypatch, tmp_path):
    monkeypatch.setattr(capture, "prepare", capture.prepare.fn)
    monkeypatch.setattr(capture, "compare", lambda *args: {"metric": float("nan")})
    monkeypatch.setattr(capture, "publish", lambda *args: pytest.fail("invalid scores were published"))
    with pytest.raises(ValueError):
        capture.evaluate_capture.fn(str(FIXTURE), str(CAPTURE), str(CAPTURE), str(tmp_path / "run"))
    manifest = json.loads((tmp_path / "run/manifest.json").read_bytes())
    assert manifest["status"] == "failed" and manifest["stage"] == "report"


def test_overlapping_manual_run_is_rejected_before_writes(tmp_path):
    directory = capture.ROOT / "work/llmops"
    directory.mkdir(parents=True, exist_ok=True)
    with FileLock(str(directory / "evaluation.lock")):
        with pytest.raises(Timeout):
            capture.evaluate_capture.fn(str(FIXTURE), str(CAPTURE), str(CAPTURE), str(tmp_path / "run"))
    assert not (tmp_path / "run").exists()
