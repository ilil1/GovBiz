"""The runner persists its journal and preserves it on storage failures."""
import json
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest

from pipelines.flows.support_program_evidence import capture, flows
from support_program_evidence.integrations.artifact_client import ArtifactUnavailable


class MemoryArtifacts:
    def __init__(self, request_id, flow_id, spec_hash):
        self.run_id = request_id
        self.records = {}
        self.writes = []
        self.reads = []
        self.finished = False
        self.claimed = False
        self.fail_on = None
        self.comparison = None

    def claim(self):
        self.claimed = True

    def put(self, name, raw):
        if name == self.fail_on:
            raise ArtifactUnavailable("unavailable")
        self.writes.append(name)
        self.records[name] = raw
        return sha256(raw).hexdigest()

    def put_comparison(self, report):
        self.comparison = report

    def get(self, run_id, name):
        self.reads.append((run_id, name))
        return self.records[name]

    def finish_journal(self, inventory):
        assert inventory == {name: sha256(raw).hexdigest() for name, raw in self.records.items()}
        assert not self.finished
        self.finished = True


@pytest.fixture
def runner(monkeypatch, tmp_path):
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
    (output / "request.json").write_text('{"request": true}')
    artifact_client.put("request.json", (output / "request.json").read_bytes())
    (output / "evaluation/manifest.json").write_text('{"status": "completed"}')
    return {"status": "completed"}


def test_database_flow_stores_memory_results_without_files(runner, monkeypatch, tmp_path):
    monkeypatch.setattr(capture, "publish", lambda current: [])
    result = flows.evaluate_saved_capture.fn(str(uuid4()), flows.DATASET_ID)
    client = runner[0]
    assert client.writes[0] == "request.json"
    assert client.writes[-1] == "evaluation/manifest.json"
    assert client.reads == []
    assert client.finished
    assert client.comparison["evaluation_run_id"] == result["evaluation_run_id"]
    assert result["status"] == "completed" and "comparison" not in result
    assert result == json.loads(client.records["evaluation/manifest.json"])
    assert "evaluation/comparison.json" not in client.records
    assert list(tmp_path.iterdir()) == []


def test_ops_inventory_rejection_fails_the_flow_without_downloading_files(runner, monkeypatch):
    def reject(self, inventory):
        assert inventory["request.json"] == sha256(self.records["request.json"]).hexdigest()
        raise ArtifactUnavailable("inventory mismatch")

    monkeypatch.setattr(flows, "_evaluate_saved_capture", _make_output)
    monkeypatch.setattr(MemoryArtifacts, "finish_journal", reject)
    with pytest.raises(ArtifactUnavailable, match="inventory mismatch"):
        flows.evaluate_saved_capture.fn(str(uuid4()), "dataset")
    assert not runner[0].finished and runner[0].reads == []


def test_comparison_delivery_error_is_recorded_as_failed(runner, monkeypatch):
    def unavailable(self, report):
        raise ArtifactUnavailable("comparison upload failed")

    monkeypatch.setattr(MemoryArtifacts, "put_comparison", unavailable)
    monkeypatch.setattr(capture, "publish", lambda current: [])
    with pytest.raises(ArtifactUnavailable, match="comparison upload failed"):
        flows.evaluate_saved_capture.fn(str(uuid4()), flows.DATASET_ID)
    manifest = json.loads(runner[0].records["evaluation/manifest.json"])
    assert (manifest["status"], manifest["stage"]) == ("failed", "comparison")
    assert "comparison" not in manifest


def test_database_failure_does_not_create_journal(runner, monkeypatch, tmp_path):
    def fail(*args, artifact_client, journal_root):
        value = _make_output(*args, artifact_client=artifact_client, journal_root=journal_root)
        artifact_client.fail_on = "evaluation/manifest.json"
        return value
    monkeypatch.setattr(flows, "_evaluate_saved_capture", fail)
    with pytest.raises(ArtifactUnavailable):
        flows.evaluate_saved_capture.fn(str(uuid4()), "dataset")
    assert list(tmp_path.iterdir()) == []


def test_flow_failure_persists_available_memory_records(runner, monkeypatch, tmp_path):
    def fail(*args, artifact_client, journal_root):
        _make_output(*args, artifact_client=artifact_client, journal_root=journal_root)
        raise RuntimeError("evaluation failed")
    monkeypatch.setattr(flows, "_evaluate_saved_capture", fail)
    with pytest.raises(RuntimeError, match="evaluation failed"):
        flows.evaluate_saved_capture.fn(str(uuid4()), "dataset")
    assert "evaluation/manifest.json" in runner[0].records
    assert list(tmp_path.iterdir()) == []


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
    assert flows.reviewed_reference("dataset", config, tmp_path, client) == raw


def test_recovery_reads_remote_source_with_verified_reader(monkeypatch, tmp_path):
    source_id = str(uuid4())
    client = MemoryArtifacts(source_id, str(uuid4()), "")
    client.records["request.json"] = b"source marker"
    config = {"source_run_id": source_id}
    def read_inputs(root, here, source, *, artifact_reader, evidence_reader=None, reassessment):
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


def test_unrecognized_memory_data_cannot_finalize(runner, monkeypatch, tmp_path):
    def incomplete(*args, artifact_client, journal_root):
        result = _make_output(*args, artifact_client=artifact_client, journal_root=journal_root)
        (journal_root / args[0] / "evaluation/manifest.json.partial").write_text("partial")
        return result
    monkeypatch.setattr(flows, "_evaluate_saved_capture", incomplete)
    with pytest.raises(RuntimeError, match="Unrecognized evaluation data"):
        flows.evaluate_saved_capture.fn(str(uuid4()), "dataset")
    assert list(tmp_path.iterdir()) == []
