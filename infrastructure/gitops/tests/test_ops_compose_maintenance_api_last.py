"""Offline checks for recovery while keeping the administrator API closed."""

import copy
import unittest
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_maintenance_api_last as subject
from infrastructure.compose.scripts import ops_compose_maintenance_capture as capture
from infrastructure.compose.scripts import ops_compose_maintenance_operation as operation
from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_maintenance_recovery as recovery
from infrastructure.compose.scripts import ops_compose_maintenance_schedule as schedule


class ApiCodeMountTests(unittest.TestCase):
    def test_windows_and_docker_desktop_bind_paths_match(self):
        names = ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD", "DJANGO_SECRET_KEY")
        env = [name + "=synthetic" for name in names]
        api = {
            "Image": "synthetic",
            "Config": {"Env": env},
            "Mounts": [{"Destination": "/app/config", "Type": "bind", "Source": "C:/Users/Test/GovBiz/config", "RW": True}],
        }
        sync = copy.deepcopy(api)
        sync["Mounts"][0]["Source"] = "/run/desktop/mnt/host/c/Users/Test/GovBiz/config"
        self.assertTrue(subject._code_matches(api, sync))
        sync["Mounts"][0]["Source"] = "/run/desktop/mnt/host/c/Users/Test/Other/config"
        self.assertFalse(subject._code_matches(api, sync))


class ApiReadinessTests(unittest.TestCase):
    def test_waits_for_transient_startup_failure(self):
        identity = "a" * 64
        item = {"Id": identity, "State": {"Running": True, "Restarting": False}}
        with (
            patch.object(subject.storage, "inspect", return_value=item),
            patch.object(subject.storage, "run", side_effect=[ValueError("not ready"), b""]) as run,
            patch.object(subject.time, "monotonic", return_value=0),
            patch.object(subject.time, "sleep") as sleep,
        ):
            subject._api_ready(identity)
        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once()

    def test_stopped_api_fails_without_retry(self):
        identity = "a" * 64
        item = {"Id": identity, "State": {"Running": False, "Restarting": False}}
        with (
            patch.object(subject.storage, "inspect", return_value=item),
            patch.object(subject.storage, "run") as run,
            self.assertRaisesRegex(ValueError, "stopped before becoming ready"),
        ):
            subject._api_ready(identity)
        run.assert_not_called()

    def test_readiness_failure_times_out(self):
        identity = "a" * 64
        item = {"Id": identity, "State": {"Running": True, "Restarting": False}}
        with (
            patch.object(subject.storage, "inspect", return_value=item),
            patch.object(subject.storage, "run", side_effect=ValueError("not ready")),
            patch.object(subject.time, "monotonic", side_effect=[0, 0, 31]),
            self.assertRaisesRegex(ValueError, "readiness timed out"),
        ):
            subject._api_ready(identity)


class ApiLastSafetyGateTests(unittest.TestCase):
    def test_default_disabled_guard_precedes_all_external_access(self):
        with (
            patch.object(operation, "SYNC_RECOVERY_VERIFIED", False),
            patch.object(quiet, "inspect_source") as inspect,
            self.assertRaisesRegex(ValueError, "recovery remains disabled"),
        ):
            subject.restore_api_last({}, lambda _: self.fail("unexpected query"))
        inspect.assert_not_called()


@patch.object(operation, "SYNC_RECOVERY_VERIFIED", True)
class ApiLastRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.identities = {
            name: str(index) * 64 for index, name in enumerate(quiet.ALL_SERVICES, 1)
        }
        self.status = {
            name: {
                "Id": ident,
                "Image": "sha256:" + "a" * 64,
                "State": {"Running": False},
            }
            for name, ident in self.identities.items()
        }
        self.status["ops-mysql"]["State"]["Running"] = True
        self.gate = {"version": 1, "accepting": 0}
        self.record = {
            "project": "fixture",
            "identities": self.identities,
            "results_volume": "fixture_ops-results",
            "prefect_volume": "fixture_prefect-data",
            "running": {name: True for name in quiet.WRITER_SERVICES},
            "fingerprints": {"synthetic": "fixed"},
            "window_minutes": 30,
            "admission_version": 0,
            "accepting": True,
            "pause_id": "00000000-0000-4000-8000-000000000002",
            "resume_id": "00000000-0000-4000-8000-000000000001",
        }
        self.actions = []

    def run_recovery(
        self,
        *,
        api_error=False,
        code_matches=True,
        initial_sync=True,
        prefect_error=None,
        before_resume=None,
        after_complete=None,
    ):
        self.record["running"]["ops-sync"] = initial_sync
        name_by_id = {value: name for name, value in self.identities.items()}

        def inspect(*_):
            return copy.deepcopy(self.status)

        def stop(ident):
            name = name_by_id[ident]
            self.actions.append(("stop", name))
            self.status[name]["State"]["Running"] = False

        def start(ident, **_):
            name = name_by_id[ident]
            self.actions.append(("start", name))
            self.status[name]["State"]["Running"] = True

        def change(ident, _query, *, accepting, expected_version, request_id):
            self.assertEqual(name_by_id[ident], "ops-sync")
            self.assertEqual(self.gate["version"], expected_version)
            self.actions.append(("gate", "open" if accepting else "closed"))
            self.gate.update(version=expected_version + 1, accepting=int(accepting))

        def ready(_ident):
            self.actions.append(("check", "api"))
            if api_error:
                raise ValueError("synthetic API failure")

        def plan(*_):
            return {
                "needs_resume": not self.gate["accepting"],
                "resume_expected_version": 1,
            }

        with (
            patch.object(quiet, "inspect_source", side_effect=inspect),
            patch.object(subject, "_code_matches", return_value=code_matches),
            patch.object(recovery, "fingerprints", return_value=self.record["fingerprints"]),
            patch.object(recovery, "recovery_plan", side_effect=plan),
            patch.object(recovery, "_gate_state", side_effect=lambda _: dict(self.gate)),
            patch.object(
                recovery,
                "_audit",
                side_effect=lambda _query, identity: {
                    "version": 1 if identity == self.record["pause_id"] else 2,
                    "previous": 1 if identity == self.record["pause_id"] else 0,
                    "accepting": 0 if identity == self.record["pause_id"] else 1,
                    "actor": operation.ACTOR,
                    "reason": operation.PAUSE_REASON
                    if identity == self.record["pause_id"]
                    else operation.RESUME_REASON,
                },
            ),
            patch.object(quiet, "check_quiet"),
            patch.object(schedule, "guard_window"),
            patch.object(subject, "_stop", side_effect=stop),
            patch.object(subject, "_start", side_effect=start),
            patch.object(subject, "_api_ready", side_effect=ready),
            patch.object(capture, "prefect_snapshot", side_effect=prefect_error),
            patch.object(operation, "change_admission", side_effect=change),
        ):
            subject.restore_api_last(
                self.record,
                lambda _: "0",
                before_resume=before_resume,
                after_complete=after_complete,
            )

    def test_sync_starts_while_gate_is_closed_and_api_starts_after_resume(self):
        self.run_recovery()
        self.assertLess(
            self.actions.index(("start", "ops-sync")),
            self.actions.index(("gate", "open")),
        )
        self.assertLess(
            self.actions.index(("gate", "open")),
            self.actions.index(("start", "ops-service")),
        )
        self.assertEqual(self.actions[-1], ("check", "api"))
        self.assertEqual(self.gate["accepting"], 1)

    def test_before_resume_runs_with_gate_closed_and_failure_keeps_writers_stopped(self):
        def reject():
            self.assertEqual(self.gate["accepting"], 0)
            self.assertFalse(self.status["ops-service"]["State"]["Running"])
            self.assertTrue(self.status["ops-sync"]["State"]["Running"])
            raise ValueError("synthetic state validation failed")

        with self.assertRaisesRegex(ValueError, "state validation failed"):
            self.run_recovery(before_resume=reject)
        self.assertEqual(self.gate["accepting"], 0)
        self.assertFalse(self.status["ops-service"]["State"]["Running"])
        self.assertFalse(self.status["ops-sync"]["State"]["Running"])
        self.assertNotIn(("gate", "open"), self.actions)

    def test_completion_receipt_failure_recloses_gate(self):
        def reject():
            self.assertEqual(self.gate["accepting"], 1)
            raise ValueError("synthetic receipt failure")

        with self.assertRaisesRegex(ValueError, "receipt failure"):
            self.run_recovery(after_complete=reject)
        self.assertEqual(self.gate["accepting"], 0)
        self.assertFalse(self.status["ops-service"]["State"]["Running"])
        self.assertFalse(self.status["ops-sync"]["State"]["Running"])

    def test_api_health_failure_recloses_gate_and_propagates_error(self):
        with self.assertRaisesRegex(ValueError, "synthetic API failure"):
            self.run_recovery(api_error=True)
        self.assertEqual(self.gate["accepting"], 0)
        self.assertFalse(self.status["ops-service"]["State"]["Running"])
        self.assertFalse(self.status["ops-sync"]["State"]["Running"])
        self.assertLess(
            self.actions.index(("gate", "closed")),
            self.actions.index(("stop", "ops-sync")),
        )

    def test_prefect_active_schedule_or_check_failure_keeps_everything_stopped(self):
        for reason in ("active Prefect schedule", "prefect check unavailable"):
            with self.subTest(reason=reason):
                self.actions.clear()
                with self.assertRaisesRegex(ValueError, reason):
                    self.run_recovery(prefect_error=ValueError(reason))
                self.assertNotIn(("start", "prefect"), self.actions)
                self.assertNotIn(("start", "evaluation-runner"), self.actions)
                self.assertEqual(self.gate["accepting"], 0)
                self.assertFalse(self.status["ops-sync"]["State"]["Running"])

    def test_different_code_is_rejected_before_state_changes(self):
        with self.assertRaisesRegex(ValueError, "source, code or DB configuration"):
            self.run_recovery(code_matches=False)
        self.assertEqual(self.actions, [])

    def test_originally_stopped_sync_requires_manual_recovery(self):
        with self.assertRaisesRegex(ValueError, "manual recovery"):
            self.run_recovery(initial_sync=False)
        self.assertEqual(self.actions, [])

    def test_start_reply_lost_checks_running_state_before_continuing(self):
        ident = self.identities["ops-sync"]
        self.status["ops-sync"]["State"]["Running"] = False

        def inspect(_):
            return copy.deepcopy(self.status["ops-sync"])

        def lost_reply(*_, **__):
            self.status["ops-sync"]["State"]["Running"] = True
            raise ValueError("synthetic lost response")

        with (
            patch.object(subject.storage, "inspect", side_effect=inspect),
            patch.object(subject.storage, "run", side_effect=lost_reply),
            patch.object(subject, "_running") as ready,
        ):
            subject._start(ident)
        ready.assert_called_once_with(ident, require_health=False)


if __name__ == "__main__":
    unittest.main()
