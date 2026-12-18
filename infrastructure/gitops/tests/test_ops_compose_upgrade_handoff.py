"""Offline checks for backup publication before migration in one frozen boundary."""

import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_external_backup_handoff as external
from infrastructure.compose.scripts import ops_compose_maintenance_key as keys
from infrastructure.compose.scripts import ops_compose_upgrade_handoff as subject
from infrastructure.compose.scripts import ops_compose_vector_cache_journal as vector_journal
from infrastructure.compose.scripts import ops_compose_vector_cache_runner as vector


class UpgradeHandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name) / "backup"
        self.ids = {
            name: str(index) * 64 for index, name in enumerate(subject.quiet.ALL_SERVICES, 1)
        }
        self.source = {
            name: {"Id": value, "State": {"Running": False}} for name, value in self.ids.items()
        }
        self.args = {
            "project": "synthetic",
            "identities": self.ids,
            "results_volume": "synthetic_ops-results",
            "prefect_volume": "synthetic_prefect-data",
            "output": self.output,
            "key_file": Path(self.temp.name) / "key",
            "host_free_bytes": 999999999,
            "image": "sha256:" + "a" * 64,
            "source": self.source,
            "external_copy": {"synthetic": True},
        }
        self.source["ops-mysql"]["Image"] = "sha256:" + "b" * 64
        self.source["prefect"]["Image"] = "sha256:" + "c" * 64
        self.events = []
        self.frozen = False

    def exercise(self, phase):
        @contextmanager
        def frozen(*_args, **_kwargs):
            self.frozen = True
            self.events.append("freeze")
            try:
                yield self.source
            finally:
                self.frozen = False
                self.events.append("unfreeze")

        def backup(**_kwargs):
            self.assertTrue(self.frozen)
            self.output.write_bytes(b"synthetic encrypted archive")
            self.output.chmod(0o600)
            self.events.append("backup")
            if phase == "backup-failed":
                raise ValueError("synthetic backup failure")
            return {"status": "VERIFIED"}

        def migrate(*_args, **_kwargs):
            self.assertTrue(self.frozen)
            self.assertTrue(self.output.is_file())
            self.events.append("migrate")
            if phase == "migration-failed":
                raise ValueError("synthetic migration failure")
            if phase == "backup-changed":
                self.output.write_bytes(b"synthetic changed archive")
            return {"status": "VERIFIED", "completed": 1, "copied_files": 5}

        def external_copy(**_kwargs):
            self.assertTrue(self.frozen)
            self.events.append("external")
            if phase == "external-failed":
                raise ValueError("synthetic external copy failure")
            return {"status": "VERIFIED", "archive_bytes": 27}

        def stage(**_kwargs):
            self.assertTrue(self.frozen)
            self.events.append("vector-stage")
            Path(str(self.output) + ".vector-state").write_text("synthetic")
            if phase == "vector-stage-failed":
                raise ValueError("synthetic vector staging failure")
            return {"status": "VERIFIED", "completed": 1, "copied_files": 1}

        def restore(**_kwargs):
            self.assertTrue(self.frozen)
            self.events.append("vector-restore")
            Path(str(self.output) + ".vector-outcome").write_text("synthetic")

        def conclude(*_args, **_kwargs):
            self.assertTrue(self.frozen)
            self.events.append("vector-conclude")
            Path(str(self.output) + ".vector-outcome").write_text("synthetic")

        def preview(**_kwargs):
            self.assertTrue(self.frozen)
            self.events.append("preview")
            if phase == "preview-failed":
                raise ValueError("synthetic preview failure")
            return {"eligible": [{"synthetic": True}], "excluded": 0, "deletion_supported": False}

        # Keep the patches in one scope without nesting a Python block per patch.
        patches = (
            patch.object(vector, "stage_in_helper", side_effect=stage),
            patch.object(vector, "restore_in_helper", side_effect=restore),
            patch.object(vector_journal, "conclude", side_effect=conclude),
            patch.object(external, "copy_and_verify", side_effect=external_copy),
            patch.object(subject, "UPGRADE_HANDOFF_VERIFIED", True),
            patch.object(subject.runner, "UPGRADE_EXECUTION_VERIFIED", True),
            patch.object(subject.operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(subject.cleanup, "CLEANUP_HELPER_VERIFIED", True),
            patch.object(subject.cleanup, "preview_in_helper", side_effect=preview),
            patch.object(subject.capture, "mysql_query", return_value=lambda _: "0"),
            patch.object(subject.quiet, "suspend_writers", side_effect=frozen),
            patch.object(subject.quiet, "_check_volume_fingerprints"),
            patch.object(subject.quiet, "check_quiet"),
            patch.object(subject.quiet, "inspect_source", return_value=self.source),
            patch.object(subject.capture, "create_snapshot", side_effect=backup),
            patch.object(keys, "read_private_key", return_value=b"synthetic-key"),
            patch.object(subject.runner, "run_migration", side_effect=migrate),
            patch.object(
                subject.helper,
                "write_success",
                side_effect=lambda *_: self.events.append("success"),
            ),
            patch.object(
                subject.helper,
                "require_settled",
                side_effect=lambda *_: self.events.append("settled"),
            ),
        )
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            self.assertFalse(hasattr(subject.cleanup, "cleanup_in_helper"))
            return subject.snapshot_and_migrate(**self.args)

    @patch.object(subject, "UPGRADE_HANDOFF_VERIFIED", False)
    def test_disabled_handoff_never_accesses_external_systems(self):
        with patch.object(subject.capture, "mysql_query") as query:
            self.assertIs(subject.capture.mysql_query, query)
            with self.assertRaisesRegex(ValueError, "disabled"):
                subject.snapshot_and_migrate(**self.args)
        query.assert_not_called()

    def test_missing_external_copy_blocks_before_access(self):
        self.args.pop("external_copy")
        with (
            patch.object(subject, "UPGRADE_HANDOFF_VERIFIED", True),
            patch.object(subject.runner, "UPGRADE_EXECUTION_VERIFIED", True),
            patch.object(subject.operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(subject.cleanup, "CLEANUP_HELPER_VERIFIED", True),
            patch.object(subject.capture, "mysql_query") as query,
        ):
            with self.assertRaisesRegex(ValueError, "external backup configuration"):
                subject.snapshot_and_migrate(**self.args)
        query.assert_not_called()

    def test_disabled_preview_blocks_migration_before_access(self):
        with (
            patch.object(subject, "UPGRADE_HANDOFF_VERIFIED", True),
            patch.object(subject.runner, "UPGRADE_EXECUTION_VERIFIED", True),
            patch.object(subject.operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(subject.cleanup, "CLEANUP_HELPER_VERIFIED", False),
            patch.object(subject.capture, "mysql_query") as query,
        ):
            with self.assertRaisesRegex(ValueError, "disabled"):
                subject.snapshot_and_migrate(**self.args)
        query.assert_not_called()

    def test_success_is_recorded_only_inside_the_same_frozen_boundary(self):
        report = self.exercise("success")
        self.assertEqual(report["status"], "VERIFIED")
        self.assertEqual(
            self.events,
            [
                "freeze",
                "backup",
                "external",
                "migrate",
                "success",
                "settled",
                "preview",
                "unfreeze",
            ],
        )
        self.assertEqual(report["html_cleanup_preview"]["eligible"], 1)
        self.assertFalse(report["html_cleanup_preview"]["deletion_supported"])

    def test_external_copy_is_verified_before_migration(self):
        self.args["external_copy"] = {"synthetic": True}
        report = self.exercise("external-success")
        self.assertEqual(report["external_backup"]["status"], "VERIFIED")
        self.assertLess(self.events.index("backup"), self.events.index("external"))
        self.assertLess(self.events.index("external"), self.events.index("migrate"))

    def test_external_copy_failure_blocks_migration(self):
        self.args["external_copy"] = {"synthetic": True}
        with self.assertRaisesRegex(ValueError, "external copy failure"):
            self.exercise("external-failed")
        self.assertNotIn("migrate", self.events)
        self.assertTrue(self.output.exists())

    def test_vector_stage_precedes_migration_and_commit(self):
        self.args["vector_cache"] = {"recovery_volume": "synthetic", "recovery_owner": "synthetic"}
        report = self.exercise("success")
        self.assertEqual(report["vector_cache"]["status"], "VERIFIED")
        self.assertLess(self.events.index("external"), self.events.index("vector-stage"))
        self.assertLess(self.events.index("vector-stage"), self.events.index("migrate"))
        self.assertLess(self.events.index("migrate"), self.events.index("vector-conclude"))
        self.assertNotIn("vector-restore", self.events)

    def test_failed_migration_restores_staged_cache_before_unfreeze(self):
        self.args["vector_cache"] = {"recovery_volume": "synthetic", "recovery_owner": "synthetic"}
        with self.assertRaisesRegex(ValueError, "migration failure"):
            self.exercise("migration-failed")
        self.assertLess(self.events.index("vector-restore"), self.events.index("unfreeze"))

    def test_partial_stage_failure_runs_restore_before_unfreeze(self):
        self.args["vector_cache"] = {"recovery_volume": "synthetic", "recovery_owner": "synthetic"}
        with self.assertRaisesRegex(ValueError, "vector staging failure"):
            self.exercise("vector-stage-failed")
        self.assertNotIn("migrate", self.events)
        self.assertLess(self.events.index("vector-restore"), self.events.index("unfreeze"))

    def test_failed_preview_never_deletes_legacy_html(self):
        with self.assertRaisesRegex(ValueError, "preview failure"):
            self.exercise("preview-failed")
        self.assertTrue(self.output.exists())

    def test_failed_migration_preserves_backup_and_never_records_success(self):
        with self.assertRaisesRegex(ValueError, "migration failure"):
            self.exercise("migration-failed")
        self.assertTrue(self.output.exists())
        self.assertNotIn("success", self.events)

    def test_changed_backup_blocks_success_and_preserves_file(self):
        with self.assertRaisesRegex(ValueError, "backup changed"):
            self.exercise("backup-changed")
        self.assertTrue(self.output.exists())
        self.assertNotIn("success", self.events)

    def test_failed_backup_never_runs_migration(self):
        with self.assertRaisesRegex(ValueError, "backup failure"):
            self.exercise("backup-failed")
        self.assertNotIn("migrate", self.events)


if __name__ == "__main__":
    unittest.main()
