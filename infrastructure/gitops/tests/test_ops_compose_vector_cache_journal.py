import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper
from infrastructure.compose.scripts import ops_compose_vector_cache_journal as journal


class CacheJournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name) / "backup"
        self.key = b"synthetic-key"
        self.owner = "a" * 32
        self.mysql = "b" * 64
        self.evidence = {
            "vector-cache/" + "c" * 64 + ".json": {
                "kind": "file",
                "size": 42,
                "sha256": "d" * 64,
                "stream_verified": True,
            }
        }
        self.enterContext(patch.object(helper.recovery, "private_path", side_effect=Path))
        self.enterContext(
            patch.object(
                helper.storage, "seal", side_effect=lambda value, _: json.dumps(value).encode()
            )
        )
        self.enterContext(
            patch.object(helper.storage, "open_payload", side_effect=lambda raw, _: json.loads(raw))
        )
        self.enterContext(patch.object(journal, "VECTOR_JOURNAL_VERIFIED", True))

    def begin(self):
        journal.begin(
            self.output,
            self.key,
            volume="govbiz-cache-" + self.owner,
            owner=self.owner,
            archive_sha256="e" * 64,
            evidence=self.evidence,
        )

    def test_pending_stage_blocks_writer_even_without_migration_helper(self):
        self.begin()
        with self.assertRaisesRegex(ValueError, "outcome is unverified"):
            helper.require_settled(self.output, self.key, Mock(), self.mysql)

    def test_missing_restore_helper_proof_cannot_conclude(self):
        self.begin()
        with patch.object(helper, "_require"):
            with self.assertRaisesRegex(ValueError, "success evidence is missing"):
                journal.conclude(self.output, self.key, Mock(), self.mysql, outcome="restored")
        self.assertFalse(Path(str(self.output) + ".vector-outcome").exists())

    def test_verified_restoration_allows_recovery(self):
        self.begin()
        Path(str(self.output) + ".vector-restore.migration-success").touch()
        with patch.object(helper, "_require") as verify:
            journal.conclude(self.output, self.key, Mock(), self.mysql, outcome="restored")
            helper.require_settled(self.output, self.key, Mock(), self.mysql)
        self.assertGreaterEqual(verify.call_count, 2)

    def test_changed_state_invalidates_conclusion(self):
        self.begin()
        Path(str(self.output) + ".vector-restore.migration-success").touch()
        with patch.object(helper, "_require"):
            journal.conclude(self.output, self.key, Mock(), self.mysql, outcome="restored")
        state_path = Path(str(self.output) + ".vector-state")
        state = json.loads(state_path.read_bytes())
        state["archive_sha256"] = "f" * 64
        state_path.write_bytes(json.dumps(state).encode())
        state_path.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "outcome is unverified"):
            helper.require_settled(self.output, self.key, Mock(), self.mysql)
