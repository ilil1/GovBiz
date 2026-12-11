"""Offline fail-closed tests for authenticated cache recovery."""

import hashlib
import tempfile
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

import ops_compose_vector_cache_recovery as subject


class CacheRecoveryCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.output = self.root / "backup"
        self.output.write_bytes(b"synthetic encrypted backup")
        self.output.chmod(0o600)
        self.external = self.root / "external"
        self.external.mkdir()
        self.copy = self.external / "external.snapshot"
        self.copy.write_bytes(self.output.read_bytes())
        self.copy.chmod(0o600)
        self.key = b"a" * 64
        self.image = "sha256:" + "a" * 64
        self.ids = {
            name: str(index) * 64 for index, name in enumerate(subject.quiet.ALL_SERVICES, 1)
        }
        self.source = {
            name: {"State": {"Running": False}, "Image": self.image} for name in self.ids
        }
        self.fingerprints = {"synthetic": "volume"}
        self.record = {
            "identities": self.ids,
            "project": "synthetic",
            "results_volume": "synthetic_ops-results",
            "prefect_volume": "synthetic_prefect-data",
            "fingerprints": self.fingerprints,
        }
        self.state = {
            "archive_sha256": hashlib.sha256(self.output.read_bytes()).hexdigest(),
            "evidence": {"vector-cache/synthetic": {"size": 1}},
            "volume": "govbiz-cache-" + "b" * 32,
            "owner": "b" * 32,
        }
        self.args = dict(
            journal_path=Path(str(self.output) + ".recovery"),
            key_file=self.root / "key",
            external_dir=self.external,
            external_key_dir=self.root / "keys",
            volume_proof=self.root / "proof",
            image=self.image,
        )

    def exercise(self, *, gate=0, helper_error=None, proof_error=None, source=None):
        verify = Mock(
            return_value={"status": "VERIFIED", "vector_cache_evidence": self.state["evidence"]}
        )
        mutate = Mock(return_value={"status": "VERIFIED"})
        patches = (
            patch.object(subject, "CACHE_RECOVERY_CLI_VERIFIED", True),
            patch.object(subject.operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(subject.vector, "VECTOR_HELPER_VERIFIED", True),
            patch.object(subject.journal, "VECTOR_JOURNAL_VERIFIED", True),
            patch.object(subject.cache_volume, "VOLUME_PREPARATION_VERIFIED", True),
            patch.object(subject.keys, "read_private_key", return_value=self.key),
            patch.object(subject.external, "_wsl_external_directories"),
            patch.object(subject.recovery, "journal_lock", return_value=nullcontext()),
            patch.object(subject.release, "guard_original_recovery"),
            patch.object(subject.recovery, "read_journal", return_value=(self.record, (1, 2))),
            patch.object(subject.journal, "_load", return_value=self.state),
            patch.object(subject.quiet, "inspect_source", return_value=source or self.source),
            patch.object(subject.recovery, "fingerprints", return_value=self.fingerprints),
            patch.object(subject.capture, "mysql_query", return_value=lambda _: "0"),
            patch.object(subject.recovery, "recovery_plan"),
            patch.object(subject.recovery, "_gate_state", return_value={"accepting": gate}),
            patch.object(subject.quiet, "check_quiet"),
            patch.object(subject.cache_volume, "verify_identity", side_effect=proof_error),
            patch.object(subject.vector, "_volume"),
            patch.object(subject.helper, "require_finished_for_recovery", side_effect=helper_error),
            patch.object(subject.capture, "host_c_free_bytes", return_value=2 * 1024**3),
            patch.object(subject.restore, "_private_archive"),
            patch.object(subject.restore, "verify_archive", verify),
            patch.object(subject.vector, "restore_in_helper", mutate),
        )
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            try:
                result = subject.restore_cache(**self.args)
            finally:
                self.mutate = mutate
                self.verify = verify
        return result

    def test_disabled_by_default_before_key_access(self):
        with patch.object(subject.keys, "read_private_key") as key:
            with self.assertRaisesRegex(ValueError, "disabled"):
                subject.restore_cache(**self.args)
        key.assert_not_called()

    def test_verified_backups_and_stopped_helpers_restore_only_cache(self):
        result = self.exercise()
        self.assertEqual(result, {"status": "CACHE_RESTORED", "services_restarted": False})
        self.assertEqual(self.verify.call_count, 2)
        self.mutate.assert_called_once()

    def test_unpaused_gate_blocks_before_restoring(self):
        with self.assertRaisesRegex(ValueError, "paused"):
            self.exercise(gate=1)
        self.mutate.assert_not_called()

    def test_live_or_unknown_helper_blocks_before_restoring(self):
        with self.assertRaisesRegex(ValueError, "synthetic helper active"):
            self.exercise(helper_error=ValueError("synthetic helper active"))
        self.mutate.assert_not_called()

    def test_untrusted_volume_proof_blocks_before_restoring(self):
        with self.assertRaisesRegex(ValueError, "synthetic proof mismatch"):
            self.exercise(proof_error=ValueError("synthetic proof mismatch"))
        self.mutate.assert_not_called()

    def test_changed_external_backup_blocks_before_restoring(self):
        self.copy.write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "backup differs"):
            self.exercise()
        self.mutate.assert_not_called()

    def test_running_writer_blocks_before_restoring(self):
        source = {name: dict(item) for name, item in self.source.items()}
        source["ops-service"] = {"State": {"Running": True}, "Image": self.image}
        with self.assertRaisesRegex(ValueError, "writers must remain stopped"):
            self.exercise(source=source)
        self.mutate.assert_not_called()
