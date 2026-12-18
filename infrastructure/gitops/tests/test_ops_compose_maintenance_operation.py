import json
import os
import signal
import unittest
from contextlib import nullcontext
from unittest.mock import patch
from uuid import uuid4

from infrastructure.compose.scripts import ops_compose_maintenance_operation as op


class OperationTests(unittest.TestCase):
    def setUp(self):
        self.ids = {
            "ops-service": "a" * 64,
            "ops-sync": "b" * 64,
            "ops-mysql": "c" * 64,
        }
        self.state = {"accepting": True, "version": 7, "sync": True}
        self.actions = []
        self.options = dict(
            project="test",
            identities=self.ids,
            results_volume="test_ops-results",
            prefect_volume="test_prefect-data",
            output="unused",
            key_file="unused",
            host_free_bytes=999999999,
            stop_and_pause=True,
        )

    def preview(self, **_):
        return {
            "admission_accepting": self.state["accepting"],
            "admission_version": self.state["version"],
            "sync_running": self.state["sync"],
        }

    def inspect(self, identity):
        return {"Id": identity, "State": {"Running": self.state["sync"]}}

    def docker(self, args, **_):
        self.actions.append(args[1])
        self.state["sync"] = args[1] == "start"
        return b""

    def status(self, _):
        return {"accepting": self.state["accepting"], "version": self.state["version"]}

    def change(self, api, query, *, accepting, expected_version, request_id):
        self.actions.append("resume" if accepting else "pause")
        if self.state["version"] != expected_version:
            raise ValueError("conflict")
        self.state.update(accepting=accepting, version=expected_version + 1)
        return self.status(api)

    def invoke(self, action):
        def restore(record, _query):
            expected = record["admission_version"] + 1
            if self.state["accepting"] or self.state["version"] != expected:
                raise ValueError("Admission changed concurrently")
            self.docker(["docker", "start", self.ids["ops-sync"]])
            self.change(
                self.ids["ops-sync"],
                None,
                accepting=True,
                expected_version=expected,
                request_id=record["resume_id"],
            )

        with (
            patch.object(op, "SYNC_RECOVERY_VERIFIED", True),
            patch(
                "infrastructure.compose.scripts.ops_compose_maintenance_recovery.journal_lock",
                return_value=nullcontext(),
            ),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_key.read_private_key", return_value=b"x"),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_space.check_destination"),
            patch.object(op, "preview", side_effect=self.preview),
            patch.object(
                op.quiet,
                "inspect_source",
                side_effect=lambda *args: {
                    name: {
                        "Image": "sha256:old",
                        "State": {"Running": self.state["sync"] if name == "ops-sync" else True},
                    }
                    for name in op.quiet.WRITER_SERVICES
                },
            ),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_recovery.fingerprints", return_value={}),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_api_last._code_matches", return_value=True),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_recovery.write_journal", return_value=(1, 2)),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_recovery.remove_journal"),
            patch.object(op.capture, "mysql_query", return_value=lambda _: "0"),
            patch.object(op.storage, "inspect", side_effect=self.inspect),
            patch.object(op.storage, "run", side_effect=self.docker),
            patch.object(op, "admission_status", side_effect=self.status),
            patch.object(op, "change_admission", side_effect=self.change),
            patch.object(op.quiet, "check_quiet"),
            patch.object(op.schedule, "guard_window"),
            patch.object(op.capture, "create_snapshot", side_effect=action),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_api_last.restore_api_last", side_effect=restore),
        ):
            return op.apply(**self.options)

    def test_web_preflight_blocks_before_writers_stop(self):
        self.options.update(
            upgrade_image="sha256:" + "a" * 64,
            release_plan={"target": "synthetic"},
            web_plan={"project": "web", "checkout": "checkout", "override": "override"},
        )
        with (
            patch("infrastructure.compose.scripts.ops_compose_upgrade_handoff.UPGRADE_HANDOFF_VERIFIED", True),
            patch("infrastructure.compose.scripts.ops_compose_upgrade_runner.UPGRADE_EXECUTION_VERIFIED", True),
            patch("infrastructure.compose.scripts.ops_compose_cleanup_runner.CLEANUP_HELPER_VERIFIED", True),
            patch("infrastructure.compose.scripts.ops_compose_web_switch.preflight", side_effect=ValueError("web blocked")),
            self.assertRaisesRegex(ValueError, "web blocked"),
        ):
            self.invoke(lambda **_: self.fail("must not capture"))
        self.assertEqual(self.actions, [])

    def test_web_failure_reports_partial_upgrade_without_old_restart(self):
        self.options.update(
            upgrade_image="sha256:" + "a" * 64,
            release_plan={"target": "synthetic"},
            web_plan={"project": "web", "checkout": "checkout", "override": "override"},
        )
        ids = {"ops-service": "new"}
        receipt = {"project": "test", "identities": ids, "backup": "backup"}
        with (
            patch("infrastructure.compose.scripts.ops_compose_upgrade_handoff.UPGRADE_HANDOFF_VERIFIED", True),
            patch("infrastructure.compose.scripts.ops_compose_upgrade_runner.UPGRADE_EXECUTION_VERIFIED", True),
            patch("infrastructure.compose.scripts.ops_compose_cleanup_runner.CLEANUP_HELPER_VERIFIED", True),
            patch("infrastructure.compose.scripts.ops_compose_web_switch.preflight"),
            patch("infrastructure.compose.scripts.ops_compose_release_switch.preflight"),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_restore._image"),
            patch.object(op, "_check_upgrade_storage"),
            patch(
                "infrastructure.compose.scripts.ops_compose_upgrade_handoff.snapshot_and_migrate", return_value={"status": "OK"}
            ),
            patch(
                "infrastructure.compose.scripts.ops_compose_release_switch.switch_locked",
                return_value={"status": "RESTORED_NEW", "identities": ids},
            ),
            patch("infrastructure.compose.scripts.ops_compose_web_switch.switch", side_effect=ValueError("synthetic web error")),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_recovery.private_path", side_effect=lambda path: path),
            patch("infrastructure.compose.scripts.ops_compose_upgrade_helper._read", return_value=receipt),
            patch.object(op.os.path, "lexists", return_value=False),
        ):
            result = self.invoke(lambda **_: self.fail("must not capture"))
        self.assertEqual(result["status"], "OPS_UPDATED_WEB_FAILED")
        self.assertEqual(self.actions, ["stop", "pause"])

    def test_web_interruption_reports_partial_upgrade_without_old_restart(self):
        self.options.update(
            upgrade_image="sha256:" + "a" * 64,
            release_plan={"target": "synthetic"},
            web_plan={"project": "web", "checkout": "checkout", "override": "override"},
        )
        ids = {"ops-service": "new"}
        receipt = {"project": "test", "identities": ids, "backup": "backup"}
        with (
            patch("infrastructure.compose.scripts.ops_compose_upgrade_handoff.UPGRADE_HANDOFF_VERIFIED", True),
            patch("infrastructure.compose.scripts.ops_compose_upgrade_runner.UPGRADE_EXECUTION_VERIFIED", True),
            patch("infrastructure.compose.scripts.ops_compose_cleanup_runner.CLEANUP_HELPER_VERIFIED", True),
            patch("infrastructure.compose.scripts.ops_compose_web_switch.preflight"),
            patch("infrastructure.compose.scripts.ops_compose_release_switch.preflight"),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_restore._image"),
            patch.object(op, "_check_upgrade_storage"),
            patch(
                "infrastructure.compose.scripts.ops_compose_upgrade_handoff.snapshot_and_migrate", return_value={"status": "OK"}
            ),
            patch(
                "infrastructure.compose.scripts.ops_compose_release_switch.switch_locked",
                return_value={"status": "RESTORED_NEW", "identities": ids},
            ),
            patch("infrastructure.compose.scripts.ops_compose_web_switch.switch", side_effect=KeyboardInterrupt()),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_recovery.private_path", side_effect=lambda path: path),
            patch("infrastructure.compose.scripts.ops_compose_upgrade_helper._read", return_value=receipt),
            patch.object(op.os.path, "lexists", return_value=False),
        ):
            result = self.invoke(lambda **_: self.fail("must not capture"))
        self.assertEqual(result["status"], "OPS_UPDATED_WEB_FAILED")
        self.assertEqual(self.actions, ["stop", "pause"])

    def test_success_and_failure_restore(self):
        self.invoke(lambda **_: {"status": "VERIFIED"})
        self.assertEqual(self.actions, ["stop", "pause", "start", "resume"])

        def fail(**_):
            raise ValueError("failure")

        with self.assertRaisesRegex(ValueError, "failure"):
            self.invoke(fail)
        self.assertTrue(self.state["accepting"] and self.state["sync"])

    def test_uncertain_precommit_inspection_prevents_writer_restart(self):
        def verify(output, *_args):
            if str(output).endswith(".precommit-inspect"):
                raise ValueError("synthetic precommit uncertain")

        with (
            patch("infrastructure.compose.scripts.ops_compose_upgrade_helper.require_settled", side_effect=verify),
            self.assertRaisesRegex(ValueError, "precommit uncertain"),
        ):
            self.invoke(lambda **_: {"status": "VERIFIED"})
        self.assertEqual(self.actions, ["stop", "pause"])

    def test_commit_marker_forbids_original_writer_restart(self):
        with (
            patch(
                "infrastructure.compose.scripts.ops_compose_release_journal.guard_original_recovery",
                side_effect=ValueError("commit marker"),
            ),
            self.assertRaisesRegex(ValueError, "commit marker"),
        ):
            self.invoke(lambda **_: {"status": "VERIFIED"})
        self.assertEqual(self.actions, ["stop", "pause"])
        self.assertFalse(self.state["accepting"] or self.state["sync"])

    def test_uncertain_migration_helper_prevents_writer_restart(self):
        with (
            patch(
                "infrastructure.compose.scripts.ops_compose_upgrade_helper.require_settled",
                side_effect=ValueError("synthetic helper uncertain"),
            ),
            self.assertRaisesRegex(ValueError, "synthetic helper uncertain"),
        ):
            self.invoke(lambda **_: {"status": "VERIFIED"})
        self.assertEqual(self.actions, ["stop", "pause"])
        self.assertFalse(self.state["accepting"] or self.state["sync"])

    def test_conflict_leaves_sync_stopped(self):
        def conflict(**_):
            self.state["version"] += 1
            return {"status": "VERIFIED"}

        with self.assertRaisesRegex(ValueError, "concurrently"):
            self.invoke(conflict)
        self.assertFalse(self.state["accepting"] or self.state["sync"])

    def test_original_pause_and_stop_remain(self):
        self.state.update(accepting=False, sync=False)
        with self.assertRaisesRegex(ValueError, "stopped sync"):
            self.invoke(lambda **_: {"status": "VERIFIED"})
        self.assertEqual(self.actions, [])

    def test_sigterm_restores_gate_and_scheduler(self):
        previous = signal.getsignal(signal.SIGTERM)

        def interrupted(**_):
            os.kill(os.getpid(), signal.SIGTERM)

        with self.assertRaises(InterruptedError):
            self.invoke(interrupted)
        self.assertTrue(self.state["accepting"] and self.state["sync"])
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)

    def test_lost_admission_replies_use_identical_uuid_and_confirm_audit(self):
        commands = []

        def lost(args, **_):
            commands.append(args)
            raise ValueError("lost reply")

        identity = uuid4()
        status = {"accepting": False, "version": 8}
        with (
            patch.object(op.storage, "run", side_effect=lost),
            patch.object(op, "admission_status", return_value=status),
        ):
            result = op.change_admission(
                self.ids["ops-service"],
                lambda _: json.dumps(
                    {
                        "version": 8,
                        "previous": 1,
                        "accepting": 0,
                        "actor": op.ACTOR,
                        "reason": op.PAUSE_REASON,
                    }
                ),
                accepting=False,
                expected_version=7,
                request_id=identity,
            )
        self.assertEqual(result, status)
        self.assertEqual(len(commands), 2)
        self.assertEqual(commands[0], commands[1])
        self.assertIn(str(identity), commands[0])

    def test_unverified_upgrade_fails_before_key_or_docker_access(self):
        self.options["upgrade_image"] = "sha256:" + "a" * 64
        with (
            patch.object(op, "SYNC_RECOVERY_VERIFIED", True),
            patch("infrastructure.compose.scripts.ops_compose_upgrade_handoff.UPGRADE_HANDOFF_VERIFIED", False),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_key.read_private_key") as read_key,
            patch.object(op.storage, "run") as docker,
        ):
            with self.assertRaisesRegex(ValueError, "handoff remains disabled"):
                op.apply(**self.options)
        read_key.assert_not_called()
        docker.assert_not_called()

    def test_unverified_apply_fails_before_any_io(self):
        with (
            patch.object(op, "SYNC_RECOVERY_VERIFIED", False),
            patch.object(op.storage, "run") as docker,
        ):
            with self.assertRaisesRegex(ValueError, "disabled"):
                op.apply(**self.options)
        docker.assert_not_called()

    def test_mismatched_sync_configuration_fails_before_service_changes(self):
        with (
            patch.object(op, "SYNC_RECOVERY_VERIFIED", True),
            patch(
                "infrastructure.compose.scripts.ops_compose_maintenance_recovery.journal_lock",
                return_value=nullcontext(),
            ),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_key.read_private_key", return_value=b"x"),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_space.check_destination"),
            patch.object(op, "preview", side_effect=self.preview),
            patch.object(op.capture, "mysql_query", return_value=lambda _: "0"),
            patch.object(
                op.quiet,
                "inspect_source",
                return_value={"ops-service": {}, "ops-sync": {}},
            ),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_api_last._code_matches", return_value=False),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_recovery.write_journal") as journal,
            patch.object(op.storage, "run") as docker,
        ):
            with self.assertRaisesRegex(ValueError, "configuration differ"):
                op.apply(**self.options)
        journal.assert_not_called()
        docker.assert_not_called()

    def test_explicit_apply_required(self):
        self.options["stop_and_pause"] = False
        with self.assertRaises(ValueError):
            op.apply(**self.options)


class UpgradeStoragePreflightTests(unittest.TestCase):
    def setUp(self):
        self.image = "sha256:" + "a" * 64
        self.external = {"archive_dir": "/synthetic/archive", "key_dir": "/synthetic/keys"}
        self.vector = {
            "recovery_volume": "govbiz-cache-" + "b" * 32,
            "recovery_owner": "b" * 32,
            "recovery_proof": "/synthetic/cache-proof",
        }

    def check(self, external, vector):
        op._check_upgrade_storage(
            self.image,
            external,
            vector,
            "/synthetic/source/backup",
            "/synthetic/source/key",
            "synthetic_ops-results",
        )

    def test_missing_external_or_vector_fails_before_docker(self):
        with patch.object(op.storage, "run") as docker:
            with self.assertRaisesRegex(ValueError, "external backup"):
                self.check(None, self.vector)
            with self.assertRaisesRegex(ValueError, "cache recovery"):
                self.check(self.external, None)
        docker.assert_not_called()

    @patch("infrastructure.compose.scripts.ops_compose_external_backup.EXTERNAL_COPY_VERIFIED", False)
    def test_disabled_guards_fail_before_docker(self):
        with patch.object(op.storage, "run") as docker:
            with self.assertRaisesRegex(ValueError, "guards remain disabled"):
                self.check(self.external, self.vector)
        docker.assert_not_called()

    def test_enabled_preflight_checks_external_directories_and_owned_volume(self):
        with (
            patch("infrastructure.compose.scripts.ops_compose_external_backup.EXTERNAL_COPY_VERIFIED", True),
            patch("infrastructure.compose.scripts.ops_compose_external_backup_docker.DOCKER_EXTERNAL_COPY_VERIFIED", True),
            patch("infrastructure.compose.scripts.ops_compose_external_backup_handoff.EXTERNAL_HANDOFF_VERIFIED", True),
            patch("infrastructure.compose.scripts.ops_compose_vector_cache_journal.VECTOR_JOURNAL_VERIFIED", True),
            patch("infrastructure.compose.scripts.ops_compose_vector_cache_runner.VECTOR_HELPER_VERIFIED", True),
            patch("infrastructure.compose.scripts.ops_compose_vector_cache_volume.VOLUME_PREPARATION_VERIFIED", True),
            patch("infrastructure.compose.scripts.ops_compose_vector_cache_volume.verify_ready") as proof,
            patch("infrastructure.compose.scripts.ops_compose_external_backup_handoff._wsl_external_directories") as directories,
            patch("infrastructure.compose.scripts.ops_compose_vector_cache_runner._volume") as volume,
        ):
            self.check(self.external, self.vector)
        directories.assert_called_once()
        proof.assert_called_once()
        volume.assert_called_once_with(
            self.vector["recovery_volume"], self.vector["recovery_owner"], "synthetic_ops-results"
        )

    def test_storage_options_without_upgrade_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "require an upgrade image"):
            op._check_upgrade_storage(None, self.external, self.vector, "x", "y", "z")


if __name__ == "__main__":
    unittest.main()
