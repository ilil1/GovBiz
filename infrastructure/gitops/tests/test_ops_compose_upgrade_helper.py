"""A migration helper must be confirmed stopped before writers can restart."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper


class HelperEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name) / "backup"
        self.owner = "a" * 32
        self.identity = "b" * 64
        self.mysql = "c" * 64
        self.image = "sha256:" + "d" * 64
        self.key = b"synthetic-key"
        self.container = {
            "Id": self.identity,
            "Name": "/govbiz-upgrade-" + self.owner,
            "Image": self.image,
            "Config": {"Labels": {"ai.govbiz.migration-owner": self.owner}},
            "State": {
                "Running": False,
                "Restarting": False,
                "Status": "exited",
                "ExitCode": 0,
                "FinishedAt": "2026-12-11T00:00:00Z",
            },
            "HostConfig": {
                "RestartPolicy": {"Name": "no"},
                "NetworkMode": "container:" + self.mysql,
            },
        }
        self.enterContext(patch.object(helper.recovery, "private_path", side_effect=Path))
        self.enterContext(
            patch.object(
                helper.storage,
                "seal",
                side_effect=lambda value, _: json.dumps(value).encode(),
            )
        )
        self.enterContext(
            patch.object(
                helper.storage,
                "open_payload",
                side_effect=lambda raw, _: json.loads(raw),
            )
        )

    def create_records(self):
        helper.write_intent(self.output, self.key, self.owner, self.image)
        helper.write_identity(self.output, self.key, self.owner, self.identity)
        helper.write_success(
            self.output,
            self.key,
            {"status": "VERIFIED", "completed": 1, "copied_files": 1},
        )

    def test_no_intent_does_not_access_docker_or_database(self):
        query = Mock()
        with patch.object(helper.storage, "inspect") as inspect:
            helper.require_settled(self.output, self.key, query, self.mysql)
        query.assert_not_called()
        inspect.assert_not_called()

    def test_migration_state_digest_is_authenticated_and_settled(self):
        helper.write_intent(self.output, self.key, self.owner, self.image)
        helper.write_identity(self.output, self.key, self.owner, self.identity)
        helper.write_success(
            self.output,
            self.key,
            {
                "status": "VERIFIED",
                "completed": 1,
                "copied_files": 2,
                "state_sha256": "e" * 64,
                "runs": 3,
            },
        )
        record = helper._read(Path(str(self.output) + ".migration-success"), self.key)
        self.assertEqual(record["state_sha256"], "e" * 64)
        self.assertEqual(record["runs"], 3)
        with patch.object(helper.storage, "inspect", return_value=self.container):
            helper.require_settled(self.output, self.key, lambda _: "0", self.mysql)

    def test_lost_create_reply_without_identity_keeps_writers_stopped(self):
        helper.write_intent(self.output, self.key, self.owner, self.image)
        with self.assertRaisesRegex(ValueError, "identity is uncertain"):
            helper.require_settled(self.output, self.key, Mock(), self.mysql)
        self.assertTrue(Path(str(self.output) + ".migration-intent").is_file())

    def test_missing_success_evidence_keeps_writers_stopped(self):
        self.create_records()
        Path(str(self.output) + ".migration-success").unlink()
        with self.assertRaisesRegex(ValueError, "success is unverified"):
            helper.require_settled(self.output, self.key, lambda _: "0", self.mysql)

    def test_failed_helper_allows_only_separate_recovery_after_confirmed_stop(self):
        self.create_records()
        self.container["State"]["ExitCode"] = 137
        with patch.object(helper.storage, "inspect", return_value=self.container):
            with self.assertRaisesRegex(ValueError, "not safely stopped"):
                helper.require_settled(self.output, self.key, lambda _: "0", self.mysql)
            helper.require_finished_for_recovery(self.output, self.key, lambda _: "0", self.mysql)
            with self.assertRaisesRegex(ValueError, "Database sessions remain"):
                helper.require_finished_for_recovery(
                    self.output, self.key, lambda _: "1", self.mysql
                )

    def test_running_helper_keeps_writers_stopped(self):
        self.create_records()
        self.container["State"]["Running"] = True
        query = Mock()
        with patch.object(helper.storage, "inspect", return_value=self.container) as inspect:
            self.assertIs(helper.storage.inspect, inspect)
            with self.assertRaisesRegex(ValueError, "has not safely stopped"):
                helper.require_settled(self.output, self.key, query, self.mysql)
        query.assert_not_called()

    def test_failed_exit_code_never_authorizes_restart(self):
        self.create_records()
        self.container["State"]["ExitCode"] = 7
        with patch.object(helper.storage, "inspect", return_value=self.container) as inspect:
            self.assertIs(helper.storage.inspect, inspect)
            with self.assertRaisesRegex(ValueError, "has not safely stopped"):
                helper.require_settled(self.output, self.key, lambda _: "0", self.mysql)

    def test_created_but_not_started_helper_is_uncertain(self):
        self.create_records()
        self.container["State"]["Status"] = "created"
        with patch.object(helper.storage, "inspect", return_value=self.container) as inspect:
            self.assertIs(helper.storage.inspect, inspect)
            with self.assertRaisesRegex(ValueError, "has not safely stopped"):
                helper.require_settled(self.output, self.key, lambda _: "0", self.mysql)

    def test_remaining_db_session_keeps_writers_stopped(self):
        self.create_records()
        with patch.object(helper.storage, "inspect", return_value=self.container) as inspect:
            self.assertIs(helper.storage.inspect, inspect)
            with self.assertRaisesRegex(ValueError, "Database sessions remain"):
                helper.require_settled(self.output, self.key, lambda _: "1", self.mysql)

    def test_stopped_helper_and_no_sessions_checked_twice(self):
        self.create_records()
        with patch.object(helper.storage, "inspect", return_value=self.container) as inspect:
            helper.require_settled(self.output, self.key, lambda _: "0", self.mysql)
        self.assertEqual(inspect.call_count, 2)
        self.assertTrue(Path(str(self.output) + ".migration-helper").is_file())

    def test_helper_restarts_after_session_check_is_rejected(self):
        self.create_records()
        restarted = dict(self.container, State={"Running": True, "Restarting": False})
        with patch.object(
            helper.storage, "inspect", side_effect=[self.container, restarted]
        ) as inspect:
            self.assertIs(helper.storage.inspect, inspect)
            with self.assertRaisesRegex(ValueError, "has not safely stopped"):
                helper.require_settled(self.output, self.key, lambda _: "0", self.mysql)

    def test_docker_unavailable_never_permits_restart(self):
        self.create_records()
        with patch.object(
            helper.storage, "inspect", side_effect=ValueError("synthetic failure")
        ) as inspect:
            self.assertIs(helper.storage.inspect, inspect)
            with self.assertRaisesRegex(ValueError, "synthetic failure"):
                helper.require_settled(self.output, self.key, lambda _: "0", self.mysql)

    def test_mismatched_owner_or_restart_policy_is_rejected(self):
        self.create_records()
        self.container["HostConfig"]["RestartPolicy"]["Name"] = "always"
        with patch.object(helper.storage, "inspect", return_value=self.container) as inspect:
            self.assertIs(helper.storage.inspect, inspect)
            with self.assertRaisesRegex(ValueError, "has not safely stopped"):
                helper.require_settled(self.output, self.key, lambda _: "0", self.mysql)


if __name__ == "__main__":
    unittest.main()
