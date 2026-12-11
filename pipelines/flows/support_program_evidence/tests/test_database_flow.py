"""The runner persists its journal and preserves it on storage failures."""
import json
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest

from pipelines.flows.support_program_evidence import flows
from support_program_evidence.integrations.artifact_client import ArtifactUnavailable


class MemoryArtifacts:
    def __init__(self, request_id, flow_id, spec_hash):
        self.run_id = request_id
        self.records = {}
        self.writes = []
        self.claimed = False
        self.fail_on = None

    def claim(self):
        self.claimed = True

    def put(self, name, raw):
        if name == self.fail_on:
            raise ArtifactUnavailable("unavailable")
        self.writes.append(name)
        self.records[name] = raw

    def get(self, run_id, name):
        return self.records[name]

    def finish_journal(self, inventory):
        assert inventory == {name: sha256(raw).hexdigest() for name, raw in self.records.items()}


@pytest.fixture
def runner(monkeypatch, tmp_path):
    monkeypatch.setenv("LLMOPS_ARTIFACT_MODE", "database")
    monkeypatch.setenv("LLMOPS_RESULTS_DIR", str(tmp_path))
    monkeypatch.setattr(flows, "flow_run", SimpleNamespace(id=str(uuid4())))
    clients = []
    def create(*args):
        client = MemoryArtifacts(*args)
        clients.append(client)
        return client
    monkeypatch.setattr(flows, "ArtifactClient", create)
    return clients


def _make_output(*args, artifact_client, journal_root):
    assert artifact_client.claimed
    output = journal_root / args[0]
    (output / "evaluation").mkdir(parents=True)
    (output / "request.json").write_text('{"request": true}', encoding="utf-8")
    artifact_client.put("request.json", (output / "request.json").read_bytes())
    (output / "evaluation/comparison.json").write_text('{"ok": true}', encoding="utf-8")
    (output / "evaluation/manifest.json").write_text('{"status": "completed"}', encoding="utf-8")
    return {"status": "completed"}


def test_database_flow_verifies_all_artifacts_before_removing_journal(runner, monkeypatch, tmp_path):
    monkeypatch.setattr(flows, "_evaluate_saved_capture", _make_output)
    run_id = str(uuid4())
    assert flows.evaluate_saved_capture.fn(run_id, "dataset") == {"status": "completed"}
    client = runner[0]
    assert client.writes[0] == "request.json"
    assert client.writes[-1] == "evaluation/manifest.json"
    assert json.loads(client.records["evaluation/comparison.json"]) == {"ok": True}
    assert not (tmp_path / ".journal" / run_id).exists()


def test_database_failure_retains_journal(runner, monkeypatch, tmp_path):
    def fail(*args, artifact_client, journal_root):
        value = _make_output(*args, artifact_client=artifact_client, journal_root=journal_root)
        artifact_client.fail_on = "evaluation/comparison.json"
        return value
    monkeypatch.setattr(flows, "_evaluate_saved_capture", fail)
    run_id = str(uuid4())
    with pytest.raises(ArtifactUnavailable):
        flows.evaluate_saved_capture.fn(run_id, "dataset")
    assert (tmp_path / ".journal" / run_id / "evaluation/comparison.json").is_file()


def test_flow_failure_flushes_available_records_but_preserves_journal(runner, monkeypatch, tmp_path):
    def fail(*args, artifact_client, journal_root):
        _make_output(*args, artifact_client=artifact_client, journal_root=journal_root)
        raise RuntimeError("evaluation failed")
    monkeypatch.setattr(flows, "_evaluate_saved_capture", fail)
    run_id = str(uuid4())
    with pytest.raises(RuntimeError, match="evaluation failed"):
        flows.evaluate_saved_capture.fn(run_id, "dataset")
    assert "evaluation/manifest.json" in runner[0].records
    assert (tmp_path / ".journal" / run_id).is_dir()


def test_reviewed_reference_reads_remote_artifacts_without_local_source(tmp_path):
    source_id = str(uuid4())
    raw = b'{"cases": []}'
    config = {"run_id": source_id, "capture_sha256": sha256(raw).hexdigest(), "fixture_sha256": "a" * 64}
    client = MemoryArtifacts(source_id, str(uuid4()), "")
    client.records = {
        "request.json": json.dumps({"request_id": source_id, "dataset_id": "dataset", "execution_mode": "live"}).encode(),
        "evaluation/manifest.json": json.dumps({"status": "completed", **config}).encode(),
        "capture/capture.json": raw,
    }
    assert flows.reviewed_reference("dataset", config, tmp_path, tmp_path, client) == raw


def test_recovery_reads_remote_source_with_verified_reader(monkeypatch, tmp_path):
    source_id = str(uuid4())
    client = MemoryArtifacts(source_id, str(uuid4()), "")
    client.records["request.json"] = b"source marker"
    config = {"source_run_id": source_id}
    def read_inputs(root, here, source, *, artifact_reader, reassessment):
        assert source == source_id and artifact_reader("request.json") == b"source marker"
        return ({"dataset_id": "dataset", "candidate_capture_id": "candidate",
                 "reference_capture_id": "reference"}, config,
                {"fixture": b"{}", "capture": b"{}", "reference_capture": b"{}"})
    monkeypatch.setattr(flows, "read_recovery_inputs", read_inputs)
    output = tmp_path / "output"
    output.mkdir()
    paths = flows.prepare_recovery(output, "dataset", "candidate", "reference", {}, config,
                                   evidence_root=tmp_path, artifact_client=client)
    assert all(path.read_bytes() == b"{}" for path in paths)
