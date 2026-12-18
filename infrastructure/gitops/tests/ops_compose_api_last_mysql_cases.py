"""Django test cases for actual DB audits; Docker starts are simulated."""

import copy
import io
import sys
import types
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import DatabaseError, close_old_connections, connection, transaction
from django.test import TransactionTestCase

from apps.evaluations.admission import change_admission, status
from apps.evaluations.models import EvaluationScheduleSettings
from apps.evaluations.schedule_settings import change_settings

# The imported maintenance module loads a manifest utility, but these cases do
# not parse manifests. Ops runtime images intentionally omit this CI-only tool.
try:
    import yaml  # noqa: F401
except ModuleNotFoundError:
    yaml_stub = types.ModuleType("yaml")

    class _UnusedLoader:
        @classmethod
        def add_constructor(cls, *_args):
            pass

    yaml_stub.SafeLoader = _UnusedLoader
    yaml_stub.resolver = types.SimpleNamespace(
        BaseResolver=types.SimpleNamespace(DEFAULT_MAPPING_TAG="unused")
    )
    sys.modules["yaml"] = yaml_stub

from infrastructure.compose.scripts import ops_compose_maintenance_api_last as restore
from infrastructure.compose.scripts import ops_compose_maintenance_operation as operation
from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts.ops_compose_maintenance_recovery import SERVICES


class ApiLastMySQLTests(TransactionTestCase):
    def setUp(self):
        self.ids = {name: str(index) * 64 for index, name in enumerate((*SERVICES, "ops-mysql"), 1)}
        self.fingerprints = {
            name: {"name": name} for name in ("evaluation-runner", "prefect", "ops-mysql")
        }
        environment = [
            f"{key}=fixture"
            for key in (
                "DB_HOST",
                "DB_PORT",
                "DB_NAME",
                "DB_USER",
                "DB_PASSWORD",
                "DJANGO_SECRET_KEY",
            )
        ]
        self.source = {
            name: {
                "Id": identity,
                "Image": "same",
                "Config": {"Env": environment},
                "Mounts": [],
                "State": {"Running": name != "ops-sync"},
            }
            for name, identity in self.ids.items()
        }
        for name, value in self.fingerprints.items():
            self.source[name]["_maintenance_volume_fingerprint"] = value
        self.pause_id, self.resume_id = uuid4(), uuid4()
        change_admission(
            accepting=False,
            expected_version=0,
            request_id=self.pause_id,
            actor=operation.ACTOR,
            reason=operation.PAUSE_REASON,
        )
        self.record = {
            "version": 1,
            "project": "synthetic",
            "identities": self.ids,
            "results_volume": "synthetic_ops-results",
            "prefect_volume": "synthetic_prefect-data",
            "running": {name: True for name in SERVICES},
            "fingerprints": self.fingerprints,
            "accepting": True,
            "admission_version": 0,
            "pause_id": str(self.pause_id),
            "resume_id": str(self.resume_id),
            "window_minutes": 30,
        }
        self.actions = []
        self.resume_attempts = 0

    @staticmethod
    def query(sql):
        with connection.cursor() as cursor:
            cursor.execute(sql)
            rows = cursor.fetchall()
        return "\n".join(str(row[0]) for row in rows)

    def start(self, identity, **_):
        name = next(key for key, value in self.ids.items() if value == identity)
        self.actions.append("start:" + name)
        self.source[name]["State"]["Running"] = True

    def stop(self, identity):
        name = next(key for key, value in self.ids.items() if value == identity)
        self.actions.append("stop:" + name)
        self.source[name]["State"]["Running"] = False

    def docker_exec(self, command, **_):
        action = command[6]
        output = io.StringIO()
        call_command("evaluation_admission", *command[6:], stdout=output)
        if action == "resume":
            self.resume_attempts += 1
            if self.resume_attempts == 1:
                raise ValueError("synthetic lost response after commit")
            self.actions.append("gate:resume")
        elif action == "pause":
            self.actions.append("gate:pause")
        return output.getvalue().encode()

    def run_restore(self, *, fail_ready=False):
        def ready(_identity):
            if fail_ready:
                raise ValueError("synthetic readiness failure")

        with (
            patch.object(operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(
                restore.quiet,
                "inspect_source",
                side_effect=lambda *a: copy.deepcopy(self.source),
            ),
            patch.object(restore, "_start", side_effect=self.start),
            patch.object(restore, "_stop", side_effect=self.stop),
            patch.object(restore, "_api_ready", side_effect=ready),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_capture.prefect_snapshot", return_value={}),
            patch.object(operation.storage, "run", side_effect=self.docker_exec),
        ):
            return restore.restore_api_last(self.record, self.query)

    def test_lost_resume_response_replays_exact_audit_and_api_starts_last(self):
        self.run_restore()
        self.assertEqual(self.resume_attempts, 2)
        self.assertEqual(status()["version"], 2)
        self.assertTrue(status()["accepting"])
        self.assertLess(self.actions.index("start:ops-sync"), self.actions.index("gate:resume"))
        self.assertLess(self.actions.index("gate:resume"), self.actions.index("start:ops-service"))

    def test_api_failure_recloses_only_the_confirmed_resume(self):
        with self.assertRaisesRegex(ValueError, "readiness"):
            self.run_restore(fail_ready=True)
        self.assertFalse(status()["accepting"])
        self.assertEqual(status()["version"], 3)
        self.assertFalse(self.source["ops-service"]["State"]["Running"])
        self.assertIn("gate:pause", self.actions)


class MaintenanceSettingsRaceMySQLTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("maintenance-settings-race")

    @staticmethod
    def query(sql):
        with connection.cursor() as cursor:
            cursor.execute(sql)
            return str(cursor.fetchone()[0])

    def race(self, *, disconnect):
        ready, release = Event(), Event()
        sessions = []

        def update():
            close_old_connections()
            try:
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT CONNECTION_ID()")
                        sessions.append(cursor.fetchone()[0])
                    change_settings(
                        user=self.user,
                        request_id=uuid4(),
                        expected_revision=0,
                        enabled=True,
                        reason="합성 백업 중 관리자 변경",
                    )
                    ready.set()
                    if not release.wait(timeout=15):
                        raise AssertionError("Synthetic settings change was not released")
                return "committed"
            except DatabaseError:
                return "disconnected"
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(update)
            try:
                self.assertTrue(ready.wait(timeout=10))
                change_admission(
                    accepting=False,
                    expected_version=0,
                    request_id=uuid4(),
                    actor=operation.ACTOR,
                    reason=operation.PAUSE_REASON,
                )
                with self.assertRaisesRegex(ValueError, "Database sessions remain"):
                    quiet.check_no_user_sessions(self.query)
                if disconnect:
                    with connection.cursor() as cursor:
                        cursor.execute("KILL %s", [sessions[0]])
            finally:
                release.set()
            result = future.result(timeout=15)
        quiet.check_no_user_sessions(self.query)
        self.assertFalse(status()["accepting"])
        return result

    def test_inflight_settings_commit_is_seen_before_capture(self):
        self.assertEqual(self.race(disconnect=False), "committed")
        self.assertEqual(EvaluationScheduleSettings.objects.get(pk=1).revision, 1)

    def test_interrupted_settings_transaction_rolls_back_before_capture(self):
        self.assertEqual(self.race(disconnect=True), "disconnected")
        self.assertFalse(EvaluationScheduleSettings.objects.exists())
