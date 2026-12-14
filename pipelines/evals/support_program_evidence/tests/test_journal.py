from hashlib import sha256
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from support_program_evidence.integrations.artifact_client import ArtifactUnavailable
from support_program_evidence.integrations.journal import journal_lock, replay_journals, replay_one


class FakeClient:
    objects = {}
    writes = []
    failing = False
    corrupt_storage = False
    comparisons = []

    def __init__(self, run_id, flow_id, spec_hash, *, replay_journal):
        assert replay_journal
        self.run_id = run_id
        self.flow_id = flow_id
        self.spec_hash = spec_hash

    def claim(self):
        if self.failing:
            raise ArtifactUnavailable("offline")

    def put(self, name, raw):
        self.writes.append(name)
        self.objects[name] = b"corrupt" if self.corrupt_storage and name == "request.json" else raw
        return sha256(raw).hexdigest()

    def put_comparison(self, comparison):
        self.comparisons.append(comparison)

    def get(self, run_id, name, *, missing_ok=False):
        assert name == "evaluation/comparison.json"
        return self.objects.get(name)

    def finish_journal(self, inventory):
        if inventory != {name: sha256(raw).hexdigest() for name, raw in self.objects.items()}:
            raise ArtifactUnavailable("inventory mismatch")


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.journal = self.root / ".journal"
        self.run_id = str(uuid4())
        self.output = self.journal / self.run_id
        (self.output / "evaluation").mkdir(parents=True)
        self.write("request.json", json.dumps({
            "request_id": self.run_id,
            "prefect_flow_run_id": str(uuid4()),
            "execution_spec_sha256": "a" * 64,
        }).encode())
        self.write("capture/usage-0.json", b'{"signed":"receipt"}')
        self.write("capture/capture.json", b'{"completed":true}')
        self.write("evaluation/manifest.json", b'{"status":"completed"}')
        FakeClient.objects = {}
        FakeClient.writes = []
        FakeClient.failing = False
        FakeClient.corrupt_storage = False
        FakeClient.comparisons = []
        mock = patch("support_program_evidence.integrations.journal.ArtifactClient", FakeClient)
        mock.start()
        self.addCleanup(mock.stop)

    def write(self, name, content):
        target = self.output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    def legacy_comparison(self):
        comparison = {"schema_version": 2, "evaluation_run_id": "a" * 32, "cases": [{"case_id": "지원"}]}
        raw = json.dumps(comparison, ensure_ascii=False, indent=2).encode()
        manifest = {"report_format": "comparison-json-v1", "report": "comparison.json",
                    "status": "completed", "evaluation_run_id": comparison["evaluation_run_id"],
                    "artifact_sha256": {"comparison.json": sha256(raw).hexdigest()}}
        self.write("evaluation/comparison.json", raw)
        self.write("evaluation/manifest.json", json.dumps(manifest).encode())
        return raw, manifest

    def test_pending_comparison_is_sent_to_ops_and_retry_keeps_the_same_manifest(self):
        raw, original = self.legacy_comparison()
        with patch.object(FakeClient, "finish_journal", side_effect=ArtifactUnavailable("lost reply")):
            with self.assertRaises(ArtifactUnavailable):
                replay_one(self.journal, self.run_id)
        saved_manifest = FakeClient.objects["evaluation/manifest.json"]
        self.assertEqual(json.loads((self.output / "evaluation/manifest.json").read_bytes()), original)
        replay_one(self.journal, self.run_id)
        self.assertFalse(self.output.exists())
        self.assertEqual(FakeClient.comparisons, [json.loads(raw)] * 2)
        self.assertNotIn("evaluation/comparison.json", FakeClient.writes)
        self.assertEqual(FakeClient.objects["evaluation/manifest.json"], saved_manifest)
        manifest = json.loads(saved_manifest)
        self.assertEqual(manifest["report_format"], "evaluation-run-comparison-v1")
        canonical = json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(manifest["comparison_sha256"], sha256(canonical).hexdigest())
        self.assertNotIn("comparison.json", manifest["artifact_sha256"])

    def test_already_uploaded_comparison_preserves_legacy_manifest_without_another_write(self):
        raw, manifest = self.legacy_comparison()
        FakeClient.objects["evaluation/comparison.json"] = raw
        replay_one(self.journal, self.run_id)
        self.assertEqual(FakeClient.comparisons, [])
        self.assertNotIn("evaluation/comparison.json", FakeClient.writes)
        self.assertEqual(FakeClient.objects["evaluation/manifest.json"], json.dumps(manifest).encode())

    def test_conflicting_or_unverified_comparison_retains_original_journal(self):
        raw, manifest = self.legacy_comparison()
        for existing in [None, raw, b"{}"]:
            with self.subTest(existing=existing):
                FakeClient.objects.clear()
                if existing is not None:
                    FakeClient.objects["evaluation/comparison.json"] = existing
                manifest["artifact_sha256"]["comparison.json"] = "a" * 64
                self.write("evaluation/manifest.json", json.dumps(manifest).encode())
                with self.assertRaises(ArtifactUnavailable):
                    replay_one(self.journal, self.run_id)
                self.assertEqual((self.output / "evaluation/comparison.json").read_bytes(), raw)
                self.assertEqual(FakeClient.comparisons, [])
                self.assertNotIn("evaluation/manifest.json", FakeClient.objects)

    def test_complete_journal_is_verified_and_removed_with_manifest_last(self):
        replay_one(self.journal, self.run_id)
        self.assertFalse(self.output.exists())
        self.assertEqual(FakeClient.writes[-1], "evaluation/manifest.json")
        self.assertEqual(FakeClient.objects["capture/usage-0.json"], b'{"signed":"receipt"}')

    def test_active_run_is_not_touched(self):
        with journal_lock(self.journal, self.run_id):
            replay_journals(self.root)
        self.assertTrue(self.output.is_dir())
        self.assertFalse(FakeClient.writes)

    def test_storage_outage_retains_every_file(self):
        FakeClient.failing = True
        replay_journals(self.root)
        self.assertTrue((self.output / "capture/usage-0.json").is_file())
        self.assertFalse(FakeClient.writes)

    def test_unknown_partial_data_is_preserved_and_manifest_not_published(self):
        self.write("capture/capture.partial.json", b"unfinished response")
        replay_journals(self.root)
        self.assertTrue((self.output / "capture/capture.partial.json").exists())
        self.assertIn("capture/usage-0.json", FakeClient.objects)
        self.assertNotIn("evaluation/manifest.json", FakeClient.objects)

    def test_interrupted_judge_partial_retains_both_candidates_and_blocks_manifest(self):
        partial = b'{"completed":true,"answer":"partial synthetic answer"}'
        previous = (self.output / "capture/capture.json").read_bytes()
        self.write("capture/capture.json.partial", partial)

        replay_journals(self.root)

        self.assertEqual((self.output / "capture/capture.json.partial").read_bytes(), partial)
        self.assertEqual((self.output / "capture/capture.json").read_bytes(), previous)
        self.assertNotIn("evaluation/manifest.json", FakeClient.objects)
        self.assertTrue(self.output.exists())

    def test_interrupted_report_partial_blocks_manifest_and_is_preserved(self):
        partial = b'{"status":"completed"'
        self.write("evaluation/manifest.json.partial", partial)

        replay_journals(self.root)

        self.assertEqual((self.output / "evaluation/manifest.json.partial").read_bytes(), partial)
        self.assertNotIn("evaluation/manifest.json", FakeClient.objects)
        self.assertTrue(self.output.exists())

    def test_unverified_write_keeps_the_journal_for_retry(self):
        FakeClient.corrupt_storage = True
        replay_journals(self.root)
        self.assertTrue(self.output.exists())
        self.assertNotEqual((self.output / "request.json").read_bytes(), FakeClient.objects["request.json"])
        self.assertEqual(FakeClient.writes[-1], "evaluation/manifest.json")
        FakeClient.corrupt_storage = False
        replay_journals(self.root)
        self.assertFalse(self.output.exists())

    def test_wrong_request_identity_cannot_replay_or_delete(self):
        self.write("request.json", json.dumps({
            "request_id": str(uuid4()), "prefect_flow_run_id": str(uuid4()),
        }).encode())
        replay_journals(self.root)
        self.assertTrue(self.output.exists())
        self.assertFalse(FakeClient.writes)


if __name__ == "__main__":
    unittest.main()
