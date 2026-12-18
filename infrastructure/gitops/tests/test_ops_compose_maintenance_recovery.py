import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from infrastructure.compose.scripts import ops_compose_maintenance_operation as op
from infrastructure.compose.scripts import ops_compose_maintenance_recovery as recovery


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.ids = {
            name: str(index) * 64 for index, name in enumerate(recovery.quiet.ALL_SERVICES, 1)
        }
        self.fp = {name: {"name": name} for name in ("evaluation-runner", "prefect", "ops-mysql")}
        self.source = {name: {"State": {"Running": False}} for name in recovery.SERVICES}
        for name, value in self.fp.items():
            self.source.setdefault(name, {})["_maintenance_volume_fingerprint"] = value
        self.record = {
            "version": 1,
            "project": "synthetic",
            "identities": self.ids,
            "results_volume": "synthetic_ops-results",
            "prefect_volume": "synthetic_prefect-data",
            "running": {name: True for name in recovery.SERVICES},
            "fingerprints": self.fp,
            "accepting": True,
            "admission_version": 7,
            "pause_id": str(uuid4()),
            "resume_id": str(uuid4()),
            "window_minutes": 30,
        }
        self.gate = {"version": 7, "accepting": 1}
        self.audit = {}

    def query(self, sql):
        if "evaluationadmissionchange" in sql:
            for key, row in self.audit.items():
                if key.replace("-", "") in sql:
                    return json.dumps(row)
            return ""
        return json.dumps(self.gate)

    def plan(self):
        with patch.object(recovery.schedule, "guard_window"):
            return recovery.recovery_plan(self.record, self.source, self.query)

    def test_original_and_known_paused_and_resumed_states(self):
        self.assertFalse(self.plan()["needs_resume"])
        self.gate = {"version": 8, "accepting": 0}
        self.audit[self.record["pause_id"]] = {
            "version": 8,
            "previous": 1,
            "accepting": 0,
            "actor": op.ACTOR,
            "reason": op.PAUSE_REASON,
        }
        self.assertTrue(self.plan()["needs_resume"])
        self.gate = {"version": 9, "accepting": 1}
        self.audit[self.record["resume_id"]] = {
            "version": 9,
            "previous": 0,
            "accepting": 1,
            "actor": op.ACTOR,
            "reason": op.RESUME_REASON,
        }
        self.assertFalse(self.plan()["needs_resume"])

    def test_unknown_change_or_volume_conflict_fails_before_action(self):
        self.gate = {"version": 9, "accepting": 0}
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.plan()
        self.gate = {"version": 7, "accepting": 1}
        self.source["prefect"]["_maintenance_volume_fingerprint"] = {"changed": True}
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            self.plan()

    def test_same_uuid_with_foreign_actor_or_reason_is_rejected(self):
        self.gate = {"version": 8, "accepting": 0}
        self.audit[self.record["pause_id"]] = {
            "version": 8,
            "previous": 1,
            "accepting": 0,
            "actor": "different-operator",
            "reason": op.PAUSE_REASON,
        }
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.plan()
        self.audit[self.record["pause_id"]]["actor"] = op.ACTOR
        self.audit[self.record["pause_id"]]["reason"] = "different reason"
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.plan()

    def test_originally_paused_gate_is_not_reopened(self):
        self.record["accepting"] = False
        self.gate = {"version": 7, "accepting": 0}
        self.assertFalse(self.plan()["needs_resume"])
        self.gate = {"version": 8, "accepting": 1}
        with self.assertRaises(ValueError):
            self.plan()

    def test_recover_starts_only_original_services_and_uses_saved_resume_uuid(self):
        import copy

        self.gate = {"version": 8, "accepting": 0}
        self.audit[self.record["pause_id"]] = {
            "version": 8,
            "previous": 1,
            "accepting": 0,
            "actor": op.ACTOR,
            "reason": op.PAUSE_REASON,
        }
        actions = []

        def start(args, **_):
            identity = args[-1]
            service = next(name for name, item in self.ids.items() if item == identity)
            actions.append(service)
            self.source[service]["State"]["Running"] = True

        def resume(api, query, *, accepting, expected_version, request_id):
            self.assertTrue(accepting)
            self.assertEqual(request_id, self.record["resume_id"])
            self.assertEqual(expected_version, 8)
            self.gate = {"version": 9, "accepting": 1}
            self.audit[self.record["resume_id"]] = {
                "version": 9,
                "previous": 0,
                "accepting": 1,
                "actor": op.ACTOR,
                "reason": op.RESUME_REASON,
            }

        with (
            patch.object(op, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(recovery, "journal_lock", return_value=nullcontext()),
            patch.object(recovery.keys, "read_private_key", return_value=b"x"),
            patch.object(recovery, "read_journal", return_value=(self.record, (1, 2))),
            patch.object(recovery, "remove_journal") as removed,
            patch.object(
                recovery.quiet,
                "inspect_source",
                side_effect=lambda *a: copy.deepcopy(self.source),
            ),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_capture.mysql_query", return_value=self.query),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_api_last.restore_api_last") as restore_last,
            patch.object(recovery.schedule, "guard_window"),
            patch.object(recovery.storage, "run", side_effect=start),
        ):
            result = recovery.recover("journal.recovery", "key")
        self.assertEqual(result["status"], "RESTORED")
        restore_last.assert_called_once_with(self.record, self.query)
        removed.assert_called_once_with("journal.recovery", (1, 2))

    def test_uncertain_helper_preserves_journal_and_never_restores_writers(self):
        with (
            patch.object(op, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(recovery, "journal_lock", return_value=nullcontext()),
            patch.object(recovery.keys, "read_private_key", return_value=b"x"),
            patch.object(recovery, "read_journal", return_value=(self.record, (1, 2))),
            patch.object(recovery, "remove_journal") as removed,
            patch.object(recovery.quiet, "inspect_source", return_value=self.source),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_capture.mysql_query", return_value=self.query),
            patch.object(recovery, "recovery_plan"),
            patch(
                "infrastructure.compose.scripts.ops_compose_upgrade_helper.require_settled",
                side_effect=ValueError("synthetic helper uncertain"),
            ),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_api_last.restore_api_last") as restore,
        ):
            with self.assertRaisesRegex(ValueError, "synthetic helper uncertain"):
                recovery.recover("journal.recovery", "key")
        restore.assert_not_called()
        removed.assert_not_called()

    def test_uncertain_cutover_inspection_blocks_restore(self):
        for suffix in (".precommit-inspect", ".cutover-inspect", ".runtime-inspect"):
            with self.subTest(suffix=suffix):

                def verify(output, *_args, expected_suffix=suffix):
                    if str(output).endswith(expected_suffix):
                        raise ValueError("inspection uncertain")

                with (
                    patch.object(op, "SYNC_RECOVERY_VERIFIED", True),
                    patch.object(recovery, "journal_lock", return_value=nullcontext()),
                    patch.object(recovery.keys, "read_private_key", return_value=b"x"),
                    patch.object(recovery, "read_journal", return_value=(self.record, (1, 2))),
                    patch.object(recovery, "remove_journal") as removed,
                    patch.object(recovery.quiet, "inspect_source", return_value=self.source),
                    patch("infrastructure.compose.scripts.ops_compose_maintenance_capture.mysql_query", return_value=self.query),
                    patch.object(recovery, "recovery_plan"),
                    patch("infrastructure.compose.scripts.ops_compose_upgrade_helper.require_settled", side_effect=verify),
                    patch("infrastructure.compose.scripts.ops_compose_maintenance_api_last.restore_api_last") as restore,
                ):
                    with self.assertRaisesRegex(ValueError, "inspection uncertain"):
                        recovery.recover("journal.recovery", "key")
                restore.assert_not_called()
                removed.assert_not_called()

    def test_commit_marker_blocks_original_recovery_before_inspection(self):
        with (
            patch.object(op, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(recovery, "journal_lock", return_value=nullcontext()),
            patch.object(recovery.keys, "read_private_key", return_value=b"x"),
            patch(
                "infrastructure.compose.scripts.ops_compose_release_journal.guard_original_recovery",
                side_effect=ValueError("commit marker"),
            ),
            patch.object(recovery, "read_journal") as read,
            self.assertRaisesRegex(ValueError, "commit marker"),
        ):
            recovery.recover("journal.recovery", "key")
        read.assert_not_called()

    def test_unverified_recovery_fails_before_any_io(self):
        with (
            patch.object(op, "SYNC_RECOVERY_VERIFIED", False),
            patch.object(recovery.keys, "read_private_key") as read_key,
        ):
            with self.assertRaisesRegex(ValueError, "disabled"):
                recovery.recover("unused", "unused")
        read_key.assert_not_called()

    @unittest.skipUnless(os.name == "posix", "POSIX lock")
    def test_require_journal_lock_checks_ownership_path_and_inode(self):
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(recovery.keys, "mount_type", return_value="ext4"),
        ):
            path = Path(temp) / "journal"
            with self.assertRaisesRegex(ValueError, "not held"):
                recovery.require_journal_lock(path)
            with recovery.journal_lock(path):
                recovery.require_journal_lock(path)
                with self.assertRaisesRegex(ValueError, "not held"):
                    recovery.require_journal_lock(Path(temp) / "other")
                lock = Path(str(path) + ".lock")
                lock.chmod(0o644)
                with self.assertRaisesRegex(ValueError, "changed"):
                    recovery.require_journal_lock(path)
                lock.chmod(0o600)
                lock.unlink()
                lock.touch(mode=0o600)
                with self.assertRaisesRegex(ValueError, "changed"):
                    recovery.require_journal_lock(path)
            with self.assertRaisesRegex(ValueError, "not held"):
                recovery.require_journal_lock(path)

    @unittest.skipUnless(os.name == "posix", "POSIX lock")
    def test_journal_lock_rejects_concurrent_use_and_releases_on_error(self):
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(recovery.keys, "mount_type", return_value="ext4"),
        ):
            path = Path(temp) / "journal"
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                with recovery.journal_lock(path):
                    with self.assertRaisesRegex(ValueError, "already in use"):
                        with recovery.journal_lock(path):
                            self.fail("A second operation acquired the journal")
                    raise RuntimeError("interrupted")
            with recovery.journal_lock(path):
                pass

    @unittest.skipUnless(os.name == "posix", "POSIX lock")
    def test_journal_lock_rejects_symlink_and_nonempty_lock(self):
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(recovery.keys, "mount_type", return_value="ext4"),
        ):
            path = Path(temp) / "journal"
            lock = Path(str(path) + ".lock")
            target = Path(temp) / "target"
            target.write_text("keep", encoding="utf-8")
            lock.symlink_to(target)
            with self.assertRaises(OSError):
                with recovery.journal_lock(path):
                    self.fail("Symlink lock accepted")
            lock.unlink()
            lock.write_text("keep", encoding="utf-8")
            lock.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "Invalid"):
                with recovery.journal_lock(path):
                    self.fail("Nonempty lock accepted")
            self.assertEqual(lock.read_text(encoding="utf-8"), "keep")

    @unittest.skipUnless(os.name == "posix", "POSIX lock")
    def test_journal_lock_is_released_when_owning_process_is_killed(self):
        script = (
            "import sys,time; from unittest.mock import patch; "
            "from infrastructure.compose.scripts import ops_compose_maintenance_recovery as r; "
            "p=patch.object(r.keys,'mount_type',return_value='ext4'); p.start(); "
            "lock=r.journal_lock(sys.argv[1]); lock.__enter__(); "
            "print('locked',flush=True); time.sleep(60)"
        )
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(recovery.keys, "mount_type", return_value="ext4"),
        ):
            path = Path(temp) / "journal"
            child = subprocess.Popen(
                [sys.executable, "-c", script, str(path)],
                cwd=Path(recovery.__file__).resolve().parents[3],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            try:
                self.assertEqual(child.stdout.readline().strip(), "locked")
                with self.assertRaisesRegex(ValueError, "already in use"):
                    with recovery.journal_lock(path):
                        self.fail("A second process acquired the journal")
                child.kill()
                child.wait(timeout=5)
                with recovery.journal_lock(path):
                    pass
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
                child.stdout.close()

    def test_encrypted_journal_rejects_tampering_and_replacement(self):
        key = b"a" * 64
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(recovery.keys, "mount_type", return_value="ext4"),
        ):
            path = Path(temp) / "journal"
            identity = recovery.write_journal(path, key, self.record)
            decoded, observed = recovery.read_journal(path, key)
            self.assertEqual(decoded, self.record)
            self.assertEqual(observed, identity)
            raw = bytearray(path.read_bytes())
            raw[-1] ^= 1
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                recovery.read_journal(path, key)
            with self.assertRaises(ValueError):
                recovery.remove_journal(path, (identity[0], identity[1] + 1))
            recovery.remove_journal(path, identity)
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
