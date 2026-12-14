"""외부 실행 도구를 바꾸어도 Ops가 지켜야 하는 동작."""

from datetime import UTC, datetime
from unittest.mock import Mock, patch
from uuid import uuid4

from django.test import SimpleTestCase, TestCase, override_settings

from . import orchestration, prefect_client
from .execution_contract import (
    STATUS_UNAVAILABLE,
    DailySchedule,
    ExecutionStatus,
    ExecutionUnavailable,
    run_parameters,
)
from .models import EvaluationRun
from .schedules import admit_scheduled_run
from .services import dispatch_run, sync_pending_runs, sync_run
from .test_budget import TOKEN
from .test_schedules import NOW, ScheduleFixture


class StatusConversionTests(SimpleTestCase):
    def test_remote_states_become_ops_states_and_dates(self):
        started = datetime(2026, 10, 3, tzinfo=UTC)
        for source, target in (
            ("SCHEDULED", "QUEUED"),
            ("PENDING", "QUEUED"),
            ("PAUSED", "QUEUED"),
            ("RUNNING", "RUNNING"),
            ("CANCELLING", "CANCELLING"),
            ("FAILED", "FAILED"),
            ("CANCELLED", "CANCELLED"),
            ("CRASHED", "CRASHED"),
            ("COMPLETED", "COMPLETED"),
        ):
            remote = {"state_type": source, "start_time": started.isoformat(), "end_time": None}
            with (
                self.subTest(source=source),
                patch.object(prefect_client, "read_run", return_value=remote),
            ):
                self.assertEqual(
                    prefect_client.read_status(uuid4()), ExecutionStatus(target, started)
                )

    def test_unknown_state_is_never_assumed_terminal(self):
        for state in ("QUEUED", "UNKNOWN", None, []):
            with (
                self.subTest(state=state),
                patch.object(prefect_client, "read_run", return_value={"state_type": state}),
                self.assertRaises(ExecutionUnavailable),
            ):
                prefect_client.read_status(uuid4())

    def test_cancel_requires_a_second_observation(self):
        remote = Mock(spec_set=["read_status", "cancel_run"])
        remote.read_status.side_effect = [ExecutionStatus("RUNNING"), ExecutionStatus("CANCELLED")]
        execution_id = uuid4()
        with patch.object(orchestration, "executions", remote):
            status = orchestration.observe_execution(execution_id, cancel_requested=True)
        remote.cancel_run.assert_called_once_with(execution_id)
        self.assertEqual(status.status, "CANCELLED")
        self.assertEqual(remote.read_status.call_count, 2)


@override_settings(
    LLMOPS_SCHEDULES_ENABLED=True, LLMOPS_LIVE_ENABLED=True, LLMOPS_BUDGET_TOKEN=TOKEN
)
class OpsOrchestrationTests(ScheduleFixture, TestCase):
    def test_manual_dispatch_and_worker_need_only_the_ops_contract(self):
        remote = Mock(spec_set=["create_run", "read_status"])
        external_id = uuid4()
        remote.create_run.return_value = external_id
        remote.read_status.side_effect = [ExecutionStatus("RUNNING", NOW), ExecutionUnavailable]
        run = EvaluationRun.objects.create(
            requested_by=self.user, dataset_id=self.dataset, execution_spec={"version": 1}
        )
        with patch.object(orchestration, "executions", remote):
            dispatch_run(run)
            self.assertEqual(run.execution_id, external_id)
            self.assertEqual(sync_pending_runs(), 1)
            run.refresh_from_db()
            self.assertEqual((run.status, run.started_at), ("RUNNING", NOW))
            sync_run(run)
        self.assertEqual(run.status, "RUNNING")
        self.assertEqual(run.error_code, STATUS_UNAVAILABLE)
        remote.create_run.assert_called_once_with(run)
        remote.read_status.assert_called_with(external_id)

    def test_daily_plan_and_admission_without_prefect_payloads(self):
        remote = Mock(spec_set=["apply_schedules", "scheduled_start"])
        remote.scheduled_start.return_value = NOW
        with patch.object(orchestration, "schedules", remote):
            plan, _ = self.create()
            remote.apply_schedules.assert_called_once_with(
                (DailySchedule(plan.pk, plan.starts_on, plan.ends_on, plan.daily_at),), NOW.date()
            )
            external_id = uuid4()
            path = f"/internal/llmops/schedules/{plan.pk}/admit"
            result = self.client.post(
                path,
                {"flow_id": str(external_id)},
                format="json",
                HTTP_AUTHORIZATION="Bearer " + TOKEN,
            )
            remote.scheduled_start.assert_called_once_with(plan.pk, external_id)
            self.assertEqual(result.status_code, 200)
            run = plan.occurrences.get().run
            self.assertEqual(run.execution_id, external_id)
            self.assertEqual(result.json()["parameters"], run_parameters(run))
            self.assertEqual(admit_scheduled_run(plan.pk, uuid4(), NOW), {"status": "SKIPPED"})
        self.prefect_api.assert_not_called()
