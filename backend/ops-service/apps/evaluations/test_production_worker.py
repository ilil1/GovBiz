from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError
from django.test import SimpleTestCase, override_settings


@override_settings(LLMOPS_PRODUCTION_SAMPLES_ENABLED=False)
class ProductionSampleWorkerTests(SimpleTestCase):
    @override_settings(LLMOPS_EXECUTION_WEBHOOK_ENABLED=True)
    def test_watch_keeps_sample_interval_while_recovering_only_missed_notifications(self):
        prefix = "apps.evaluations.management.commands.sync_evaluations."
        with (
            patch(prefix + "Event") as event,
            patch(prefix + "prune_expired_samples") as prune,
            patch(prefix + "process_pending_samples", return_value=0) as process,
            patch(prefix + "sync_pending_runs", return_value=0) as sync,
        ):
            event.return_value.is_set.side_effect = [False, True]
            call_command("sync_evaluations", watch=True, stdout=StringIO())
        event.return_value.wait.assert_called_once_with(10)
        prune.assert_called_once_with()
        process.assert_called_once_with(batch_size=25)
        sync.assert_called_once_with(batch_size=25, recovery_only=True)

    def test_collection_pause_keeps_existing_sample_checks_and_evaluation_sync_running(self):
        prefix = "apps.evaluations.management.commands.sync_evaluations."
        with (
            patch(prefix + "prune_expired_samples", return_value=2) as prune,
            patch(prefix + "process_pending_samples", return_value=3) as process,
            patch(prefix + "sync_pending_runs", return_value=1) as sync,
        ):
            output = StringIO()
            call_command("sync_evaluations", batch_size=7, stdout=output)
        prune.assert_called_once_with()
        process.assert_called_once_with(batch_size=7)
        sync.assert_called_once_with(batch_size=7, interval_seconds=10)
        self.assertIn("운영 표본 3건 무료 구조 검사", output.getvalue())
        self.assertIn("평가 상태 1건 확인", output.getvalue())

    def test_worker_does_not_manage_prefect_schedules(self):
        prefix = "apps.evaluations.management.commands.sync_evaluations."
        with (
            patch(prefix + "prune_expired_samples", return_value=0),
            patch(prefix + "process_pending_samples", return_value=0),
            patch(prefix + "sync_pending_runs", return_value=0),
            patch("apps.evaluations.prefect_schedules.request_json") as send,
        ):
            call_command("sync_evaluations", batch_size=100, stdout=StringIO())
        send.assert_not_called()

    def test_database_error_is_reported_without_raw_driver_message(self):
        prefix = "apps.evaluations.management.commands.sync_evaluations."
        with (
            patch(prefix + "prune_expired_samples", side_effect=DatabaseError("private detail")),
            self.assertRaises(CommandError) as caught,
        ):
            call_command("sync_evaluations", stdout=StringIO())
        self.assertNotIn("private detail", str(caught.exception))
