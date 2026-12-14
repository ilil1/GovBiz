"""실제 Ops 연결 없이 실행기의 요청, 결과 전송, 복구 입력을 검증한다."""

import os
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipelines.orchestration import flows


@pytest.fixture(autouse=True)
def comparisons(monkeypatch, tmp_path):
    saved = {}
    monkeypatch.setenv("LLMOPS_EVIDENCE_DIR", str(Path(__file__).resolve().parents[3] / "evaluation/answer-history"))

    class TestArtifacts:
        def __init__(self, run_id, flow_id, spec_hash):
            self.run_id = run_id
            self.root = Path(os.environ.get("LLMOPS_RESULTS_DIR", tmp_path))

        def claim(self):
            (self.root / self.run_id).mkdir(parents=True, exist_ok=False)

        def put(self, name, raw):
            target = self.root / self.run_id / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            return sha256(raw).hexdigest()

        def get(self, run_id, name):
            return (self.root / run_id / name).read_bytes()

        def put_comparison(self, report):
            assert self.run_id not in saved
            saved[self.run_id] = report

        def finish_journal(self, inventory):
            for name, digest in inventory.items():
                assert sha256(self.get(self.run_id, name)).hexdigest() == digest

    monkeypatch.setattr(flows, "ArtifactClient", TestArtifacts)
    return saved


@pytest.fixture
def isolated_prefect_tasks(monkeypatch):
    stages = []

    def task(*, name, retries, **options):
        def decorate(fn):
            def record(*args, **kwargs):
                stages.append((name, retries))
                return fn(*args, **kwargs)
            return SimpleNamespace(fn=record)
        return decorate

    monkeypatch.setattr(flows, "task", task)
    return stages
