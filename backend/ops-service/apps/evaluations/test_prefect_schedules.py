"""Prefect 일정 등록과 실행기→Ops 승인 계약."""

from datetime import timedelta
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from . import prefect_schedules as prefect
from .models import EvaluationBudgetReservation, EvaluationRun
from .prefect_client import PrefectUnavailable, request_json
from .test_budget import TOKEN
from .test_schedules import NOW, ScheduleFixture


class PrefectScheduleHttpTests(SimpleTestCase):
    def test_schedule_materialization_and_delete_have_different_empty_responses(self):
        deleted = BytesIO()
        deleted.status = 204
        scheduled = BytesIO(b"null")
        scheduled.status = 200
        with patch(
            "apps.evaluations.prefect_client.urlopen", side_effect=[scheduled, deleted]
        ) as send:
            self.assertIsNone(request_json("/schedule", {}, expected_type=type(None)))
            self.assertIsNone(
                request_json("/schedules/id", method="DELETE", expected_type=type(None))
            )
        self.assertEqual([call.args[0].method for call in send.call_args_list], ["POST", "DELETE"])


@override_settings(
    LLMOPS_SCHEDULES_ENABLED=True, LLMOPS_LIVE_ENABLED=True, LLMOPS_BUDGET_TOKEN=TOKEN
)
class PrefectScheduleTests(ScheduleFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.plan, _ = self.create()
        self.deployment = uuid4()
        self.flow = uuid4()
        self.url = f"/internal/llmops/schedules/{self.plan.pk}/admit"
        self.worker = APIClient()
        self.worker.credentials(HTTP_AUTHORIZATION="Bearer " + TOKEN)
        self.remote = {
            "state_type": "RUNNING",
            "created_by": {"type": "SCHEDULE", "display_value": prefect.PREFIX + str(self.plan.pk)},
            "deployment_id": str(self.deployment),
            "parameters": {"schedule_id": str(self.plan.pk)},
            "auto_scheduled": True,
            "expected_start_time": NOW.isoformat(),
        }

    def test_limited_daily_rule_reconciles_idempotently_and_pause_removes_only_owned_schedule(self):
        base = f"/deployments/{self.deployment}"
        existing = {"id": str(uuid4()), "slug": "other"}
        data = {"id": str(self.deployment), "schedules": [existing]}
        with patch.object(prefect, "request_json", return_value=data) as send:
            revision = prefect.sync_schedules()
            create = send.call_args_list[1]
            self.assertEqual(create.args[0], base + "/schedules")
            (spec,) = create.args[1]
            self.assertEqual(spec["parameters"], {"schedule_id": str(self.plan.pk)})
            self.assertEqual(
                spec["schedule"],
                {
                    "rrule": "DTSTART:20261003T090000\nRRULE:FREQ=DAILY;COUNT=3",
                    "timezone": "Asia/Seoul",
                },
            )
            self.assertEqual(send.call_args.args[0], base + "/schedule")
            self.assertEqual(send.call_args.args[1]["start_time"], "2026-10-03T00:00:00+09:00")
            remote_id = uuid4()
            data["schedules"].append({**spec, "id": str(remote_id)})
            send.reset_mock()
            prefect.sync_schedules(revision)
            send.assert_called_once_with("/deployments/name/" + prefect.DEPLOYMENT)
            from .schedules import pause_schedule

            pause_schedule(self.plan.id, self.user, request_id=uuid4(), reason="중지")
            prefect.sync_schedules(revision)
            self.assertEqual(send.call_args.args[0], base + f"/schedules/{remote_id}")
            self.assertEqual(send.call_args.kwargs["method"], "DELETE")
        self.assertFalse(self.plan.occurrences.exists())

    def test_retry_after_lost_registration_response_restores_reservations_in_prefect_only(self):
        record = {**prefect.schedule_definition(self.plan), "id": str(uuid4())}
        with (
            patch.object(
                prefect, "deployment", return_value=(self.deployment, {"schedules": [record]})
            ),
            patch.object(prefect, "request_json", side_effect=[PrefectUnavailable, None]) as send,
        ):
            with self.assertRaises(PrefectUnavailable):
                prefect.sync_schedules()
            prefect.sync_schedules()
            self.assertEqual(send.call_count, 2)
            self.assertEqual(send.call_args.args[0], f"/deployments/{self.deployment}/schedule")
        self.assertEqual(EvaluationBudgetReservation.objects.count(), 1)

    def test_admission_binds_existing_run_and_reuses_only_same_flow(self):
        with (
            patch.object(prefect, "deployment", return_value=(self.deployment, {})),
            patch.object(prefect, "read_run", return_value=self.remote),
        ):
            body = {"flow_id": str(self.flow)}
            self.assertEqual(APIClient().post(self.url, body, format="json").status_code, 403)
            response = self.worker.post(self.url, body, format="json")
            self.assertEqual(response.status_code, 200)
            run = self.plan.occurrences.get().run
            self.assertEqual(run.prefect_flow_run_id, self.flow)
            self.assertEqual(response.json()["parameters"]["execution_spec"], run.execution_spec)
            self.assertEqual(response.json()["parameters"]["request_id"], str(run.pk))
            self.assertEqual(
                self.worker.post(self.url, body, format="json").json(), response.json()
            )
            other = self.worker.post(self.url, {"flow_id": str(uuid4())}, format="json")
            self.assertEqual(other.json(), {"status": "SKIPPED"})
        self.assertEqual(EvaluationBudgetReservation.objects.count(), 2)
        self.assertEqual(EvaluationRun.objects.count(), 2)

    def test_rejects_non_scheduled_and_different_plan_before_reserving(self):
        with (
            patch.object(prefect, "deployment", return_value=(self.deployment, {})),
            patch.object(prefect, "read_run") as read,
        ):
            for change in (
                {"state_type": "COMPLETED"},
                {"auto_scheduled": False},
                {"created_by": None},
                {"deployment_id": str(uuid4())},
                {"parameters": {"schedule_id": str(uuid4())}},
                {"expected_start_time": "bad"},
            ):
                with self.subTest(change=change):
                    read.return_value = {**self.remote, **change}
                    result = self.worker.post(self.url, {"flow_id": str(self.flow)}, format="json")
                    self.assertEqual(result.status_code, 409)
            read.side_effect = PrefectUnavailable
            self.assertEqual(
                self.worker.post(self.url, {"flow_id": str(self.flow)}, format="json").status_code,
                503,
            )
        self.assertFalse(self.plan.occurrences.exists())

    def test_late_yesterday_and_wrong_time_never_trigger_todays_slot(self):
        self.now.return_value += timedelta(days=1, hours=1)
        self.assertEqual(self.deliver_schedule(scheduled_at=NOW), 0)
        self.assertEqual(self.deliver_schedule(scheduled_at=NOW + timedelta(days=1, minutes=1)), 0)
        self.assertFalse(self.plan.occurrences.exists())
        self.assertEqual(self.deliver_schedule(), 1)
