import json
import unittest
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_upgrade_runner as runner


class MigrationRunnerTests(unittest.TestCase):
    def setUp(self):
        self.image = "sha256:" + "a" * 64
        self.mysql = "b" * 64
        self.identity = "c" * 64
        self.source = {
            "Config": {
                "Env": [
                    "DJANGO_SECRET_KEY=synthetic-secret",
                    "DB_NAME=govbiz_ops_llmops",
                    "DB_USER=synthetic-user",
                    "DB_PASSWORD=synthetic-password",
                ]
            },
            "Mounts": [
                {
                    "Destination": "/evaluation-data",
                    "Type": "bind",
                    "Source": "/synthetic/datasets",
                    "RW": False,
                }
            ],
        }
        self.args = (
            "backup",
            b"key",
            self.image,
            self.mysql,
            "test_ops-results",
            self.source,
            lambda _: "0",
        )

    @patch.object(runner, "UPGRADE_EXECUTION_VERIFIED", False)
    def test_default_guard_fails_before_any_io(self):
        with patch.object(runner.storage, "run") as run:
            self.assertIs(runner.storage.run, run)
            with self.assertRaisesRegex(ValueError, "disabled"):
                runner.run_migration(*self.args)
        run.assert_not_called()

    def test_image_and_volumes_are_fixed_and_secrets_stay_out_of_argv(self):
        commands = []
        events = []

        def run(args, **kwargs):
            commands.append((args, kwargs))
            if args[1] == "create":
                return self.identity.encode()
            return json.dumps(
                {
                    "status": "VERIFIED",
                    "completed": 2,
                    "copied_files": 4,
                    "state_sha256": "e" * 64,
                    "runs": 3,
                }
            ).encode()

        with (
            patch.object(runner, "UPGRADE_EXECUTION_VERIFIED", True),
            patch.object(runner.operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(runner, "_file_hashes", return_value={"synthetic": "d" * 64}),
            patch.object(
                runner.helper,
                "write_intent",
                side_effect=lambda *_: events.append("intent"),
            ),
            patch.object(
                runner.helper,
                "write_identity",
                side_effect=lambda *_: events.append("identity"),
            ),
            patch.object(
                runner.helper,
                "require_stopped",
                side_effect=lambda *_: events.append("stopped"),
            ),
            patch.object(
                runner.helper,
                "write_success",
                side_effect=lambda *_: events.append("success"),
            ),
            patch.object(
                runner.helper,
                "require_settled",
                side_effect=lambda *_: events.append("settled"),
            ),
            patch.object(runner.storage, "run", side_effect=run) as run_mock,
        ):
            self.assertIs(runner.storage.run, run_mock)
            report = runner.run_migration(*self.args, defer_success=False)
        self.assertEqual(report["status"], "VERIFIED")
        self.assertEqual(events, ["intent", "identity", "stopped", "success", "settled"])
        args = commands[0][0]
        self.assertIn("container:" + self.mysql, args)
        self.assertIn("type=volume,src=test_ops-results,dst=/results,readonly", args)
        self.assertIn("type=bind,src=/synthetic/datasets,dst=/evaluation-data,readonly", args)
        self.assertNotIn("synthetic-secret", " ".join(args))
        self.assertNotIn("synthetic-password", " ".join(args))
        self.assertEqual(commands[1][0], ["docker", "start", "--attach", self.identity])

    def test_lost_start_reply_requires_proven_stopped_helper(self):
        with (
            patch.object(runner, "UPGRADE_EXECUTION_VERIFIED", True),
            patch.object(runner.operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(runner, "_file_hashes", return_value={"synthetic": "d" * 64}),
            patch.object(runner.helper, "write_intent"),
            patch.object(runner.helper, "write_identity"),
            patch.object(
                runner.helper,
                "require_stopped",
                side_effect=ValueError("helper uncertain"),
            ) as settled,
            patch.object(
                runner.storage,
                "run",
                side_effect=[self.identity.encode(), ValueError("lost start")],
            ) as run,
        ):
            self.assertIs(runner.storage.run, run)
            with self.assertRaisesRegex(ValueError, "helper uncertain"):
                runner.run_migration(*self.args)
        settled.assert_called_once()


class CompletedImportResumeTests(unittest.TestCase):
    def setUp(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from uuid import UUID

        namespace = {}
        exec(runner.RESUME_CODE, namespace)
        self.verify = namespace["verify_completed_import"]
        self.file = SimpleNamespace(
            run_id=UUID("1" * 32), name="capture/capture.json", sha256="a" * 64, byte_size=8
        )
        self.proof = object()
        self.record = {
            "run_id": self.file.run_id.hex,
            "name": self.file.name,
            "sha256": self.file.sha256,
            "byte_size": self.file.byte_size,
        }
        self.report = {
            "unmanaged_root_entries": 0,
            "completed_runs_missing_required_files": 0,
            "html_unverified": {"missing": 0, "invalid": 0},
        }
        self.importer = Mock()
        self.importer._previous_inventory.return_value = [self.record]
        self.importer.inventory.return_value = ("/results", [self.file], ["html"], self.report)
        self.importer._check_collisions.return_value = 1
        self.importer._check_proofs.return_value = 1

    def test_matching_original_and_db_reuses_completed_proof_without_writes(self):
        result = self.verify(self.importer, self.proof)
        self.assertEqual(result, {"migration_proof_complete": True, "copied_files": 0})
        self.assertEqual(self.importer.inventory.call_count, 2)
        self.assertEqual(self.importer._check_collisions.call_count, 2)
        self.assertEqual(self.importer._check_proofs.call_count, 2)
        self.importer._previous_inventory.assert_called_once_with(self.proof)

    def test_changed_source_or_db_prevents_resume(self):
        for problem in ("inventory", "db", "html", "incomplete"):
            with self.subTest(problem=problem):
                self.setUp()
                if problem == "inventory":
                    self.importer._previous_inventory.return_value = []
                elif problem == "db":
                    self.importer._check_collisions.return_value = 0
                elif problem == "html":
                    self.importer._check_proofs.return_value = 0
                else:
                    self.report["completed_runs_missing_required_files"] = 1
                with self.assertRaises(SystemExit):
                    self.verify(self.importer, self.proof)

    def test_source_changed_during_verification_prevents_resume(self):
        self.importer.inventory.side_effect = [
            ("/results", [self.file], ["html"], self.report),
            ("/results", [], ["html"], self.report),
        ]
        with self.assertRaises(SystemExit):
            self.verify(self.importer, self.proof)
