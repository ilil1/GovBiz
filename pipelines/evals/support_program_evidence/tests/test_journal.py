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
    corrupted_read = False

    def __init__(self, run_id, flow_id, spec_hash):
        self.run_id = run_id
        self.flow_id = flow_id
        self.spec_hash = spec_hash

    def claim(self):
        if self.failing:
            raise ArtifactUnavailable("offline")

    def put(self, name, raw):
        self.writes.append(name)
        self.objects[name] = raw

    def get(self, run_id, name):
        return b"corrupt" if self.corrupted_read else self.objects.get(name)

    def finish_journal(self, inventory):
        import hashlib
        assert inventory == {name: hashlib.sha256(raw).hexdigest() for name, raw in self.objects.items()}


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
        FakeClient.corrupted_read = False
        mock = patch("support_program_evidence.integrations.journal.ArtifactClient", FakeClient)
        mock.start()
        self.addCleanup(mock.stop)

    def write(self, name, content):
        target = self.output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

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
        FakeClient.corrupted_read = True
        replay_journals(self.root)
        self.assertTrue(self.output.exists())
        self.assertNotIn("evaluation/manifest.json", FakeClient.objects)
        FakeClient.corrupted_read = False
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
