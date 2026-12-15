import os
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import StringIO
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4, uuid5

from django.core.management import call_command
from django.db import IntegrityError, close_old_connections, transaction
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from rest_framework.test import APIClient

from . import prefect_client
from .budget import close_after_cancellation
from .catalog import dataset_label, live_config, public_datasets
from .execution_spec import digest, profile, read_release, verify_spec
from .langfuse_prompts import PromptUnavailable
from .models import (
    EvaluationBaseline,
    EvaluationBudget,
    EvaluationBudgetCall,
    EvaluationBudgetReservation,
    EvaluationDailyBudget,
    EvaluationRun,
    EvaluationSchedule,
    EvaluationScheduleOccurrence,
)
from .prompt_releases import ReleaseConflict, _approved
from .schedule_views import ScheduleReasonSerializer, ScheduleSerializer
from .schedules import SEOUL, admit_scheduled_run, pause_schedule
from .services import require_new_dataset
from .test_budget import TOKEN
from .test_reviews import ReviewFixture

URL = "/api/v1/ops/schedules"
NOW = datetime(2026, 10, 3, 0, 0, tzinfo=UTC)  # 서울 09:00


class ScheduleReasonTests(SimpleTestCase):
    def test_approval_reason_is_optional_but_pause_reason_remains_required(self):
        body = {
            "request_id": str(uuid4()),
            "dataset_id": "test-dataset",
            "reference_capture_id": f"run:{uuid4()}",
            "baseline_version": 1,
            "execution_profile": "a" * 64,
            "live_config": {},
            "confirm_paid_run": True,
            "daily_at": "09:00",
            "starts_on": "2026-10-03",
            "ends_on": "2026-10-05",
        }
        with patch("apps.evaluations.schedule_views.get_dataset"):
            for reason in (None, "", "   ", "승인 사유"):
                with self.subTest(reason=reason):
                    data = body if reason is None else {**body, "reason": reason}
                    serializer = ScheduleSerializer(data=data)
                    self.assertTrue(serializer.is_valid(), serializer.errors)
                    self.assertEqual(serializer.validated_data["reason"], (reason or "").strip())
            for reason in ("a\nb", "a" * 501):
                serializer = ScheduleSerializer(data={**body, "reason": reason})
                self.assertFalse(serializer.is_valid())
                self.assertIn("reason", serializer.errors)
        pause = ScheduleReasonSerializer(data={"request_id": body["request_id"]})
        self.assertFalse(pause.is_valid())
        self.assertIn("reason", pause.errors)

    def test_reference_capture_and_review_version_must_match(self):
        body = {
            "request_id": str(uuid4()),
            "dataset_id": "test-dataset",
            "reference_capture_id": "saved-comparison",
            "baseline_version": None,
            "execution_profile": "a" * 64,
            "live_config": {},
            "confirm_paid_run": True,
            "daily_at": "09:00",
            "starts_on": "2026-10-03",
            "ends_on": "2026-10-05",
        }
        with patch("apps.evaluations.schedule_views.get_dataset"):
            for reference, version, valid in (
                ("saved-comparison", None, True),
                ("saved-comparison", 1, False),
                (f"run:{uuid4()}", 1, True),
                (f"run:{uuid4()}", None, False),
                ("run:invalid", 1, False),
            ):
                with self.subTest(reference=reference, version=version):
                    data = {**body, "reference_capture_id": reference, "baseline_version": version}
                    serializer = ScheduleSerializer(data=data)
                    self.assertEqual(serializer.is_valid(), valid, serializer.errors)


class ScheduleFixture(ReviewFixture):
    def setUp(self):
        # 기본 일정은 저장된 지시문을 사용한다. 운영 버전 연동 테스트만 모의 Langfuse를 켠다.
        self.enterContext(override_settings(LLMOPS_PROMPT_RELEASES_ENABLED=False))
        # 기존 기본 자료로 작성된 일정의 변경·실행 동작을 검증한다.
        legacy = patch("apps.evaluations.schedules.require_new_dataset")
        legacy.start()
        self.addCleanup(legacy.stop)
        clock = patch("django.utils.timezone.now", return_value=NOW)
        self.now = clock.start()
        self.addCleanup(clock.stop)
        super().setUp()
        dispatch = patch(
            "apps.evaluations.prefect_client.create_run",
            side_effect=AssertionError("정기 평가에서 두 번째 Flow Run 생성"),
        )
        dispatch.start()
        self.addCleanup(dispatch.stop)
        prefect = patch(
            "apps.evaluations.prefect_schedules.request_json",
            return_value={"id": str(uuid4()), "schedules": []},
        )
        self.prefect_api = prefect.start()
        self.addCleanup(prefect.stop)
        params = patch(
            "apps.evaluations.schedules.run_parameters", wraps=prefect_client.run_parameters
        )
        self.parameters = params.start()
        self.addCleanup(params.stop)
        self.promote()
        self.budget = EvaluationBudget.objects.create(
            call_limit=100, input_token_limit=10000000, output_token_limit=1000000
        )
        # ReviewFixture는 파일로 만든 합성 기준이다. 이 테스트에는 미정산 호출이 없다.
        EvaluationBudgetReservation.objects.create(
            run=self.run,
            budget=self.budget,
            max_calls=1,
            max_input_tokens=32768,
            max_output_tokens=2000,
            reserved_input_tokens=0,
            reserved_output_tokens=0,
            closed_at=NOW,
            # 모델의 default=timezone.now는 import 때 함수를 보관하므로 patch를 따르지 않는다.
            created_at=NOW,
        )
        self.daily = EvaluationDailyBudget.objects.create(
            budget=self.budget,
            enabled=True,
            call_limit=20,
            input_token_limit=1000000,
            output_token_limit=100000,
        )

    def deliver_schedule(self, *, flow_id=None, scheduled_at=None):
        plan = EvaluationSchedule.objects.get()
        scheduled_at = scheduled_at or datetime.combine(
            self.now.return_value.astimezone(SEOUL).date(), plan.daily_at, tzinfo=SEOUL
        )
        result = admit_scheduled_run(plan.pk, flow_id or uuid4(), scheduled_at)
        return int(result["status"] != "SKIPPED")

    def payload(self, **changes):
        dataset = next(item for item in public_datasets() if item["id"] == self.dataset)
        return {
            "request_id": str(uuid4()),
            "dataset_id": self.dataset,
            "reference_capture_id": f"run:{self.run.pk}",
            "baseline_version": 1,
            "live_config": dataset["live_config"],
            "execution_profile": dataset["execution_profiles"]["live"],
            "confirm_paid_run": True,
            "daily_at": "09:00",
            "starts_on": "2026-10-03",
            "ends_on": "2026-10-05",
            "reason": "격리 테스트의 3일 평가 승인",
            **changes,
        }

    def create(self, **changes):
        body = self.payload(**changes)
        result = self.client.post(URL, body, format="json")
        self.assertEqual(result.status_code, 201, result.json())
        return EvaluationSchedule.objects.get(pk=result.json()["id"]), body


@override_settings(
    LLMOPS_SCHEDULES_ENABLED=True, LLMOPS_LIVE_ENABLED=True, LLMOPS_BUDGET_TOKEN=TOKEN
)
class ScheduleTests(ScheduleFixture, TestCase):
    def test_saved_comparison_stays_pinned_when_reviewed_baseline_changes(self):
        baseline = EvaluationBaseline.objects.get(dataset_id=self.dataset)
        review = baseline.review
        EvaluationBaseline.objects.filter(pk=baseline.pk).update(review=None)
        schedule, body = self.create(reference_capture_id=self.capture_id, baseline_version=None)
        self.assertEqual(schedule.request["reference_capture_id"], self.capture_id)
        self.assertIsNone(schedule.request["baseline_version"])
        self.assertEqual(self.client.post(URL, body, format="json").status_code, 200)
        # 승인 후 새 고정 기준이 지정되어도 기존 계획의 비교 답변을 바꾸지 않는다.
        EvaluationBaseline.objects.filter(pk=baseline.pk).update(review=review, version=2)
        self.assertEqual(self.deliver_schedule(), 1)
        occurrence = schedule.occurrences.get()
        self.assertEqual(occurrence.status, "SUBMITTED")
        self.assertEqual(occurrence.run.reference_capture_id, self.capture_id)
        self.assertIsNone(occurrence.run.baseline_version)
        self.parameters.assert_called_once()

    def test_approval_reason_is_optional_and_empty_retries_are_idempotent(self):
        body = self.payload()
        del body["reason"]
        response = self.client.post(URL, body, format="json")
        self.assertEqual(response.status_code, 201, response.json())
        self.assertEqual(response.json()["reason"], "")
        self.assertEqual(EvaluationSchedule.objects.get(pk=body["request_id"]).reason, "")
        for reason in ("", "   "):
            with self.subTest(reason=reason):
                retry = self.client.post(URL, {**body, "reason": reason}, format="json")
                self.assertEqual(retry.status_code, 200)
                self.assertEqual(retry.json()["reason"], "")
        self.assertEqual(
            self.client.post(URL, {**body, "reason": "다른 승인"}, format="json").status_code,
            409,
        )

    def test_retired_builtin_rejects_new_schedule_but_preserves_existing_retry(self):
        schedule, body = self.create()
        with patch("apps.evaluations.schedules.require_new_dataset", wraps=require_new_dataset):
            response = self.client.post(URL, self.payload(), format="json")
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["code"], "BUILTIN_DATASET_RETIRED")
            self.assertEqual(self.client.post(URL, body, format="json").status_code, 200)
            self.assertEqual(
                self.client.post(URL, {**body, "reason": "다른 요청"}, format="json").status_code,
                409,
            )
            self.assertEqual(self.deliver_schedule(), 1)
        self.assertEqual(EvaluationSchedule.objects.count(), 1)
        self.assertEqual(schedule.occurrences.get().status, "SUBMITTED")
        self.parameters.assert_called_once()

    def test_create_is_bounded_audited_idempotent_and_does_not_submit(self):
        schedule, body = self.create()
        response = self.client.post(URL, body, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["requested_by"], self.user.get_username())
        self.assertEqual(schedule.requested_by, self.user)
        self.assertEqual(schedule.request["execution_profile"], body["execution_profile"])
        self.assertIs(schedule.request["live_config"]["faithfulness_enabled"], True)
        self.assertIs(schedule.request["live_config"]["answer_relevancy_enabled"], True)
        self.assertEqual(
            schedule.max_usage, {"calls": 6, "input_tokens": 196608, "output_tokens": 12000}
        )
        self.assertEqual(EvaluationRun.objects.count(), 1)
        self.assertFalse(EvaluationScheduleOccurrence.objects.exists())
        self.parameters.assert_not_called()
        self.assertEqual(
            self.client.post(URL, {**body, "reason": "다른 승인"}, format="json").status_code, 409
        )
        self.assertEqual(
            self.client.post(URL, self.payload(), format="json").json()["code"],
            "ACTIVE_SCHEDULE_EXISTS",
        )
        self.assertIn("no-store", self.client.get(URL)["Cache-Control"])

    def test_schedule_rejects_disabled_or_missing_faithfulness(self):
        for value in (False, None):
            config = deepcopy(self.payload()["live_config"])
            if value is None:
                config.pop("faithfulness_enabled")
            else:
                config["faithfulness_enabled"] = value
            with self.subTest(faithfulness_enabled=value):
                response = self.client.post(URL, self.payload(live_config=config), format="json")
                self.assertEqual(response.status_code, 409, response.json())
                self.assertEqual(response.json()["code"], "EXECUTION_PROFILE_CHANGED")
        self.assertFalse(EvaluationSchedule.objects.exists())
        self.parameters.assert_not_called()

    def test_legacy_schedule_stays_readable_but_cannot_dispatch_without_faithfulness(self):
        schedule, body = self.create()
        legacy_request = deepcopy(schedule.request)
        legacy_request["live_config"] = live_config(self.dataset, faithfulness_enabled=False)
        legacy_request["execution_profile"] = digest(
            profile(read_release(self.dataset), self.dataset, "live", legacy_request["live_config"])
        )
        EvaluationSchedule.objects.filter(pk=schedule.pk).update(
            request=legacy_request,
            max_usage={"calls": 1, "input_tokens": 32768, "output_tokens": 2000},
        )
        legacy_body = {
            **body,
            "live_config": legacy_request["live_config"],
            "execution_profile": legacy_request["execution_profile"],
        }

        self.assertEqual(self.client.post(URL, legacy_body, format="json").status_code, 200)
        self.assertEqual(self.deliver_schedule(), 1)
        occurrence = schedule.occurrences.get()
        self.assertEqual(occurrence.status, "BLOCKED")
        self.assertEqual(EvaluationRun.objects.count(), 1)
        self.assertEqual(EvaluationBudgetReservation.objects.count(), 1)
        self.parameters.assert_not_called()

    def test_invalid_dates_time_consent_and_unknown_model_are_rejected(self):
        for changes in (
            {"starts_on": "2026-10-02"},
            {"ends_on": "2026-10-02"},
            {"ends_on": "2026-11-03"},
            {"starts_on": "2026-12-01", "ends_on": "2026-12-02"},
            {"daily_at": "09:00:01"},
            {"confirm_paid_run": False},
            {"live_config": {**self.payload()["live_config"], "model": "unapproved"}},
        ):
            with self.subTest(changes=changes):
                response = self.client.post(URL, self.payload(**changes), format="json")
                self.assertEqual(response.status_code, 400, response.json())
        response = self.client.post(URL, self.payload(live_config=[]), format="json")
        self.assertEqual(response.status_code, 409, response.json())
        self.assertEqual(response.json()["code"], "EXECUTION_PROFILE_CHANGED")
        self.assertFalse(EvaluationSchedule.objects.exists())

    def test_future_reservation_does_not_apply_a_daily_budget(self):
        EvaluationBudgetReservation.objects.filter(run=self.run).update(
            created_at=NOW + timedelta(days=1)
        )
        response = self.client.post(URL, self.payload(), format="json")
        self.assertEqual(response.status_code, 201, response.json())
        self.assertTrue(EvaluationSchedule.objects.exists())
        self.assertFalse(EvaluationScheduleOccurrence.objects.exists())
        self.parameters.assert_not_called()

    def test_disabled_or_missing_baseline_prevents_creation(self):
        with override_settings(LLMOPS_SCHEDULES_ENABLED=False):
            self.assertEqual(
                self.client.post(URL, self.payload(), format="json").json()["code"],
                "SCHEDULE_DISABLED",
            )
        with patch("apps.evaluations.schedules.baseline_choices", return_value={}):
            self.assertEqual(
                self.client.post(URL, self.payload(), format="json").json()["code"],
                "REVIEWED_BASELINE_REQUIRED",
            )
        self.assertFalse(EvaluationSchedule.objects.exists())

    def test_schedule_does_not_require_or_apply_daily_limits(self):
        self.daily.delete()
        self.create()
        self.assertEqual(self.deliver_schedule(), 1)
        self.assertEqual(EvaluationScheduleOccurrence.objects.get().status, "SUBMITTED")

    def test_old_enabled_zero_daily_limits_do_not_block_schedule(self):
        EvaluationDailyBudget.objects.filter(pk=self.daily.pk).update(
            call_limit=0, input_token_limit=0, output_token_limit=0
        )
        self.create()
        self.assertEqual(self.deliver_schedule(), 1)
        self.assertEqual(EvaluationScheduleOccurrence.objects.get().status, "SUBMITTED")

    def test_due_once_uses_pinned_request_reserves_budget_and_links_ui_run(self):
        schedule, _ = self.create()
        self.assertEqual(self.deliver_schedule(), 1)
        self.assertEqual(self.deliver_schedule(), 0)
        occurrence = schedule.occurrences.get()
        self.assertEqual(occurrence.pk, uuid5(schedule.pk, "2026-10-03"))
        self.assertEqual(occurrence.status, "SUBMITTED")
        self.assertEqual(occurrence.run_id, occurrence.pk)
        self.assertEqual(occurrence.run.status, "RUNNING")
        self.assertEqual(occurrence.run.reference_capture_id, f"run:{self.run.pk}")
        self.assertEqual(occurrence.run.baseline_version, 1)
        self.assertEqual(occurrence.run.budget_reservation.max_calls, 6)
        self.assertIs(occurrence.run.live_config["faithfulness_enabled"], True)
        self.parameters.assert_called_once()
        data = self.client.get(URL).json()["results"][0]
        self.assertEqual(data["occurrences"][0]["run_id"], str(occurrence.pk))

    @override_settings(LLMOPS_PROMPT_RELEASES_ENABLED=True, LANGFUSE_ENVIRONMENT="production")
    @patch("apps.evaluations.prompt_releases._load")
    def test_daily_admission_pins_serving_version_and_reuses_it_after_rollback(self, load):
        schedule, body = self.create()
        load.assert_not_called()
        for day, text in enumerate(
            ("공고의 근거를 인용하세요.", "지원 대상을 먼저 답하세요.", "공고의 근거를 인용하세요.")
        ):
            version = day + 7
            load.return_value = {
                "name": "상세 공고",
                "version": version,
                "text": text,
                "sha256": sha256(text.encode()).hexdigest(),
            }
            slot = self.now.return_value
            flow = uuid4()
            first = admit_scheduled_run(schedule.pk, flow, slot)
            self.assertEqual(first["status"], "SUBMITTED", first)
            load.assert_called_with("govbiz-evidence-serving-production")
            params = first["parameters"]
            prompt = params["live_config"]["prompt"]
            self.assertEqual(prompt["text"], text)
            self.assertEqual(prompt["version"], version)
            spec = params["execution_spec"]
            self.assertEqual(spec["generation"]["prompt"], prompt)
            self.assertEqual(spec["generation"]["prompt_sha256"], prompt["sha256"])
            self.assertNotEqual(spec["profile_sha256"], body["execution_profile"])
            verify_spec(
                spec,
                params["execution_spec_sha256"],
                read_release(),
                dataset_id=self.dataset,
                mode="live",
                config=params["live_config"],
                candidate_id=params["candidate_capture_id"],
                reference_id=params["reference_capture_id"],
                reference_config=params["reference_config"],
            )
            run = EvaluationRun.objects.get(pk=params["request_id"])
            self.assertEqual(run.budget_reservation.max_calls, schedule.max_usage["calls"])
            # 응답 유실 후 재접수는 운영 저장소가 중단돼도 원래 명세를 그대로 반환한다.
            load.side_effect = PromptUnavailable
            self.assertEqual(admit_scheduled_run(schedule.pk, flow, slot), first)
            self.assertEqual(admit_scheduled_run(schedule.pk, uuid4(), slot), {"status": "SKIPPED"})
            self.assertEqual(load.call_count, day + 1)
            load.side_effect = None
            run.status = "CANCELLED"
            run.cancel_requested_at = slot
            run.save()
            close_after_cancellation(run)
            self.now.return_value += timedelta(days=1)

        schedule.refresh_from_db()
        self.assertNotIn("prompt", schedule.request["live_config"])
        self.assertEqual(schedule.request["execution_profile"], body["execution_profile"])
        history = self.client.get(URL).json()["results"][0]["occurrences"]
        self.assertEqual([row["production_prompt_version"] for row in history], [9, 8, 7])
        detail = self.client.get(f"/api/v1/ops/evaluations/{run.id}").json()
        self.assertTrue(detail["is_scheduled"])
        self.assertEqual(detail["live_config"]["prompt"]["version"], 9)
        run.status = "COMPLETED"
        run.save()
        with patch("apps.evaluations.prompt_releases.review_material") as material:
            with self.assertRaises(ReleaseConflict):
                _approved(run.pk, 1)
            material.assert_not_called()

    @override_settings(LLMOPS_PROMPT_RELEASES_ENABLED=True)
    def test_missing_or_invalid_production_prompt_blocks_before_reservation(self):
        schedule, _ = self.create()
        with patch(
            "apps.evaluations.prompt_releases._load",
            side_effect=[
                PromptUnavailable(),
                {"name": "오류", "version": 2, "text": "지시문", "sha256": "0" * 64},
            ],
        ) as load:
            for _ in range(2):
                result = admit_scheduled_run(schedule.pk, uuid4(), self.now.return_value)
                self.assertEqual(
                    result, {"status": "BLOCKED", "code": "PRODUCTION_PROMPT_UNAVAILABLE"}
                )
                self.assertEqual(self.deliver_schedule(), 0)
                self.now.return_value += timedelta(days=1)
            self.assertEqual(load.call_count, 2)
        self.assertEqual(EvaluationRun.objects.count(), 1)
        self.assertEqual(EvaluationBudgetReservation.objects.count(), 1)
        self.parameters.assert_not_called()

    @override_settings(LLMOPS_PROMPT_RELEASES_ENABLED=True)
    def test_serving_prompt_cannot_override_an_unapproved_execution_profile(self):
        schedule, _ = self.create()
        changed = deepcopy(read_release(self.dataset))
        changed["pipeline"]["sha256"] = "1" * 64
        with (
            patch("apps.evaluations.services.read_release", return_value=changed),
            patch(
                "apps.evaluations.prompt_releases._load",
                return_value={
                    "name": "운영",
                    "version": 1,
                    "text": "인용",
                    "sha256": sha256("인용".encode()).hexdigest(),
                },
            ),
        ):
            self.assertEqual(self.deliver_schedule(), 1)
        self.assertEqual(schedule.occurrences.get().reason_code, "BASELINE_OR_PROFILE_CHANGED")
        self.assertEqual(EvaluationBudgetReservation.objects.count(), 1)

    def test_plan_cannot_supply_an_arbitrary_prompt(self):
        config = {**self.payload()["live_config"], "prompt": {"text": "외부 입력"}}
        response = self.client.post(URL, self.payload(live_config=config), format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "CUSTOM_PROMPT_SCHEDULE_UNSUPPORTED")
        self.assertFalse(EvaluationSchedule.objects.exists())

    def test_hidden_builtin_keeps_existing_schedule_and_matching_retry(self):
        schedule, body = self.create()
        catalog = self.client.get("/api/v1/ops/evaluation-catalog").json()["datasets"]
        self.assertNotIn(self.dataset, [item["id"] for item in catalog])
        row = self.client.get(URL).json()["results"][0]
        self.assertEqual(row["dataset_label"], dataset_label(self.dataset))
        self.assertEqual(self.client.post(URL, body, format="json").status_code, 200)
        self.assertEqual(EvaluationSchedule.objects.count(), 1)
        self.assertEqual(self.deliver_schedule(), 1)
        self.assertEqual(self.deliver_schedule(), 0)
        occurrence = schedule.occurrences.get()
        self.assertEqual(occurrence.status, "SUBMITTED")
        self.assertEqual(occurrence.run_id, uuid5(schedule.pk, "2026-10-03"))
        self.parameters.assert_called_once()

    def test_release_change_blocks_existing_schedule_before_any_paid_dispatch(self):
        schedule, body = self.create()
        changed_release = deepcopy(read_release(self.dataset))
        changed_release["pipeline"]["sha256"] = "0" * 64
        with patch("apps.evaluations.services.read_release", return_value=changed_release):
            self.assertEqual(self.deliver_schedule(), 1)
        occurrence = schedule.occurrences.get()
        self.assertEqual(occurrence.status, "BLOCKED")
        self.assertEqual(occurrence.reason_code, "BASELINE_OR_PROFILE_CHANGED")
        self.assertEqual(EvaluationRun.objects.count(), 1)
        self.assertEqual(EvaluationBudgetReservation.objects.count(), 1)
        self.parameters.assert_not_called()
        self.assertEqual(self.client.post(URL, body, format="json").status_code, 200)

    def test_restart_recovers_pending_slot_and_response_loss_keeps_same_flow(self):
        schedule, _ = self.create()
        occurrence = EvaluationScheduleOccurrence.objects.create(
            id=uuid5(schedule.pk, "2026-10-03"),
            schedule=schedule,
            scheduled_on=NOW.date(),
        )
        flow_id = uuid4()
        self.deliver_schedule(flow_id=flow_id)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, "SUBMITTED")
        self.assertEqual(occurrence.run.prefect_flow_run_id, flow_id)
        self.assertEqual(self.deliver_schedule(flow_id=flow_id), 1)
        self.assertEqual(self.deliver_schedule(), 0)
        self.assertEqual(self.parameters.call_count, 2)
        self.assertEqual(EvaluationBudgetReservation.objects.count(), 2)
        self.now.return_value += timedelta(days=1)
        self.deliver_schedule()
        self.assertEqual(
            schedule.occurrences.order_by("-scheduled_on").first().reason_code,
            "PREVIOUS_RUN_UNFINISHED",
        )
        self.assertEqual(EvaluationRun.objects.count(), 2)

    def test_seoul_boundary_end_date_and_no_backfill(self):
        schedule, _ = self.create()
        self.now.return_value = NOW - timedelta(seconds=1)
        self.assertEqual(self.deliver_schedule(), 0)
        self.now.return_value = NOW + timedelta(days=2)
        self.assertEqual(self.deliver_schedule(), 1)
        self.assertEqual(str(schedule.occurrences.get().scheduled_on), "2026-10-05")
        self.now.return_value += timedelta(days=1)
        self.assertEqual(self.deliver_schedule(), 0)
        self.assertEqual(self.client.get(URL).json()["results"][0]["state"], "expired")

    def test_restart_marks_old_pending_day_blocked_without_backfill(self):
        schedule, _ = self.create()
        old = EvaluationScheduleOccurrence.objects.create(
            id=uuid5(schedule.pk, "2026-10-03"),
            schedule=schedule,
            scheduled_on=NOW.date(),
        )
        self.now.return_value += timedelta(days=1)
        self.deliver_schedule()
        old.refresh_from_db()
        self.assertEqual((old.status, old.reason_code), ("BLOCKED", "MISSED_SCHEDULE_DAY"))
        self.assertEqual(schedule.occurrences.filter(status="SUBMITTED").count(), 1)
        self.parameters.assert_called_once()

    def test_cancelled_settled_run_allows_next_day_without_reusing_budget(self):
        schedule, _ = self.create()
        self.deliver_schedule()
        run = schedule.occurrences.get().run
        run.status = "CANCELLED"
        run.cancel_requested_at = NOW
        run.save()
        close_after_cancellation(run)
        self.now.return_value += timedelta(days=1)
        self.deliver_schedule()
        self.assertEqual(schedule.occurrences.filter(status="SUBMITTED").count(), 2)
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.allocated_calls, 6)

    def test_closed_run_with_unknown_usage_blocks_next_day(self):
        schedule, _ = self.create()
        self.deliver_schedule()
        run = schedule.occurrences.get().run
        EvaluationBudgetCall.objects.create(
            reservation=run.budget_reservation,
            sequence=0,
            operation_id="answer:E01",
            max_input_tokens=32768,
            max_output_tokens=2000,
        )
        run.status = "CANCELLED"
        run.cancel_requested_at = NOW
        run.save()
        close_after_cancellation(run)
        self.now.return_value += timedelta(days=1)
        self.deliver_schedule()
        self.assertEqual(
            schedule.occurrences.order_by("-scheduled_on").first().reason_code,
            "PREVIOUS_BUDGET_UNSETTLED",
        )
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.allocated_calls, 1)
        self.parameters.assert_called_once()

    def test_midnight_between_validation_and_reservation_rolls_back_admission(self):
        schedule, _ = self.create(daily_at="23:59")
        self.now.return_value = NOW.replace(hour=14, minute=59, second=59)
        from .budget import reserve

        def after_midnight(run, **kwargs):
            self.now.return_value += timedelta(seconds=1)
            return reserve(run, **kwargs)

        with patch("apps.evaluations.services.reserve", side_effect=after_midnight):
            self.deliver_schedule()
        self.assertEqual(schedule.occurrences.get().status, "BLOCKED")
        self.assertEqual(EvaluationRun.objects.count(), 1)
        self.assertEqual(EvaluationBudgetReservation.objects.count(), 1)
        self.parameters.assert_not_called()

    def test_baseline_revoked_before_due_blocks_without_reservation(self):
        schedule, _ = self.create()
        response = self.client.delete(
            self.url + "/baseline", {"baseline_version": 1, "reason": "검토 철회"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.deliver_schedule()
        self.assertEqual(schedule.occurrences.get().reason_code, "BASELINE_OR_PROFILE_CHANGED")
        self.assertEqual(EvaluationBudgetReservation.objects.count(), 1)
        self.parameters.assert_not_called()

    def test_removed_model_blocks_and_never_follows_new_model(self):
        schedule, _ = self.create()
        with patch.dict(
            os.environ,
            {"LLMOPS_LIVE_MODEL": "different-model", "LLMOPS_ALLOWED_MODELS": "different-model"},
        ):
            self.deliver_schedule()
        self.assertEqual(schedule.occurrences.get().status, "BLOCKED")
        self.parameters.assert_not_called()

    def test_schedule_keeps_selected_model_when_server_default_changes(self):
        dataset = next(item for item in public_datasets() if item["id"] == self.dataset)
        option = next(
            item for item in dataset["live_options"] if item["live_config"]["model"] == "gpt-6-sol"
        )
        schedule, _ = self.create(**option)
        with patch.dict(os.environ, {"LLMOPS_LIVE_MODEL": "gpt-5.6-luna"}):
            self.deliver_schedule()
        occurrence = schedule.occurrences.get()
        self.assertEqual(occurrence.status, "SUBMITTED")
        self.assertEqual(occurrence.run.live_config["model"], "gpt-6-sol")
        self.parameters.assert_called_once()

    def test_budget_reduction_or_disable_blocks_and_does_not_retry_that_day(self):
        schedule, _ = self.create()
        self.budget.call_limit = 0
        self.budget.save()
        self.deliver_schedule()
        self.assertEqual(schedule.occurrences.get().reason_code, "LIVE_BUDGET_UNAVAILABLE")
        self.budget.call_limit = 100
        self.budget.save()
        self.deliver_schedule()
        self.parameters.assert_not_called()

    def test_pause_is_audited_replay_safe_and_replacement_requires_new_approval(self):
        schedule, body = self.create()
        payload = {"request_id": str(uuid4()), "reason": "운영 점검으로 중지"}
        url = f"{URL}/{schedule.pk}/pause"
        self.assertEqual(self.client.post(url, payload, format="json").status_code, 200)
        self.assertEqual(self.client.post(url, payload, format="json").status_code, 200)
        self.assertEqual(
            self.client.post(url, {**payload, "reason": "다른 사유"}, format="json").status_code,
            409,
        )
        self.assertEqual(self.client.post(URL, body, format="json").json()["state"], "paused")
        self.assertEqual(self.deliver_schedule(), 0)
        schedule.refresh_from_db()
        self.assertEqual(schedule.paused_by, self.user)
        self.assertIsNone(schedule.active_dataset)
        self.create()

    def test_pause_during_preparation_prevents_admission(self):
        schedule, _ = self.create()
        from .services import read_candidate

        def pause_then_read(run):
            self.client.post(
                f"{URL}/{schedule.pk}/pause",
                {"request_id": str(uuid4()), "reason": "접수 전 중지"},
                format="json",
            )
            return read_candidate(run)

        with patch("apps.evaluations.services.read_candidate", side_effect=pause_then_read):
            self.deliver_schedule()
        self.assertEqual(schedule.occurrences.get().reason_code, "SCHEDULE_CLOSED")
        self.parameters.assert_not_called()

    def test_pause_closes_pending_days_and_preserves_submitted_and_blocked_history(self):
        schedule, _ = self.create()
        self.deliver_schedule()
        submitted = schedule.occurrences.get()
        run_before = EvaluationRun.objects.values().get(pk=submitted.run_id)
        reservation_before = list(EvaluationBudgetReservation.objects.values())
        blocked = EvaluationScheduleOccurrence.objects.create(
            id=uuid4(),
            schedule=schedule,
            scheduled_on=NOW.date() + timedelta(days=1),
            status="BLOCKED",
            reason_code="LIVE_BUDGET_UNAVAILABLE",
        )
        blocked_before = blocked.updated_at
        pending = EvaluationScheduleOccurrence.objects.create(
            id=uuid4(),
            schedule=schedule,
            scheduled_on=NOW.date() + timedelta(days=2),
        )
        self.now.return_value += timedelta(minutes=1)
        payload = {"request_id": str(uuid4()), "reason": "배포 전 계획 중지"}
        url = f"{URL}/{schedule.pk}/pause"
        response = self.client.post(url, payload, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["state"], "paused")
        closed = next(row for row in response.json()["occurrences"] if row["id"] == str(pending.pk))
        self.assertEqual(
            (closed["status"], closed["reason_code"], closed["run_id"]),
            ("BLOCKED", "SCHEDULE_CLOSED", None),
        )
        pending.refresh_from_db()
        self.assertEqual(pending.updated_at, self.now.return_value)
        submitted.refresh_from_db()
        self.assertEqual((submitted.status, submitted.run_id), ("SUBMITTED", submitted.pk))
        blocked.refresh_from_db()
        self.assertEqual(
            (blocked.reason_code, blocked.updated_at), ("LIVE_BUDGET_UNAVAILABLE", blocked_before)
        )
        self.assertEqual(EvaluationRun.objects.values().get(pk=submitted.run_id), run_before)
        self.assertEqual(list(EvaluationBudgetReservation.objects.values()), reservation_before)
        self.now.return_value += timedelta(minutes=1)
        self.assertEqual(self.client.post(url, payload, format="json").status_code, 200)
        pending.refresh_from_db()
        self.assertEqual(pending.updated_at, NOW + timedelta(minutes=1))
        self.parameters.assert_called_once()

    def test_matching_pause_retry_closes_legacy_pending_without_changing_audit(self):
        schedule, _ = self.create()
        payload = {"request_id": str(uuid4()), "reason": "기존 중지 요청"}
        url = f"{URL}/{schedule.pk}/pause"
        self.assertEqual(self.client.post(url, payload, format="json").status_code, 200)
        schedule.refresh_from_db()
        audit = (
            schedule.paused_at,
            schedule.paused_by_id,
            schedule.pause_request_id,
            schedule.pause_reason,
        )
        # Reproduce an old app's persisted pause with an unsubmitted slot.
        pending = EvaluationScheduleOccurrence.objects.create(
            id=uuid4(),
            schedule=schedule,
            scheduled_on=NOW.date(),
        )
        for changes in ({"reason": "다른 사유"}, {"request_id": str(uuid4())}):
            self.assertEqual(
                self.client.post(url, {**payload, **changes}, format="json").status_code, 409
            )
            pending.refresh_from_db()
            self.assertEqual(pending.status, "PENDING")
        self.now.return_value += timedelta(minutes=1)
        self.assertEqual(self.client.post(url, payload, format="json").status_code, 200)
        pending.refresh_from_db()
        self.assertEqual((pending.status, pending.reason_code), ("BLOCKED", "SCHEDULE_CLOSED"))
        schedule.refresh_from_db()
        self.assertEqual(
            (
                schedule.paused_at,
                schedule.paused_by_id,
                schedule.pause_request_id,
                schedule.pause_reason,
            ),
            audit,
        )
        self.assertEqual(EvaluationRun.objects.count(), 1)
        self.parameters.assert_not_called()

    def test_pause_and_pending_close_roll_back_together(self):
        schedule, _ = self.create()
        pending = EvaluationScheduleOccurrence.objects.create(
            id=uuid4(),
            schedule=schedule,
            scheduled_on=NOW.date(),
        )
        from django.db.models.query import QuerySet

        original = QuerySet.update

        def fail_occurrence_close(query, **values):
            if query.model is EvaluationScheduleOccurrence:
                raise IntegrityError("synthetic occurrence update failure")
            return original(query, **values)

        with (
            patch.object(QuerySet, "update", fail_occurrence_close),
            self.assertRaises(IntegrityError),
        ):
            pause_schedule(schedule.pk, self.user, request_id=uuid4(), reason="중지 원자성 검사")
        schedule.refresh_from_db()
        pending.refresh_from_db()
        self.assertIsNone(schedule.paused_at)
        self.assertEqual(schedule.active_dataset, schedule.dataset_id)
        self.assertEqual(pending.status, "PENDING")
        self.parameters.assert_not_called()

    def test_session_and_csrf_are_required_for_writes(self):
        client = APIClient(enforce_csrf_checks=True)
        self.assertEqual(client.get(URL).status_code, 401)
        client.cookies["govbiz_session"] = "test-session"
        with patch(
            "apps.evaluations.authentication.read_core_admin",
            return_value={"accountId": 81, "email": "admin@example.com", "role": "ADMIN"},
        ):
            self.assertEqual(client.post(URL, self.payload(), format="json").status_code, 403)
        self.assertFalse(EvaluationSchedule.objects.exists())

    def test_database_enforces_pause_and_daily_uniqueness(self):
        schedule, _ = self.create()
        with self.assertRaises(IntegrityError), transaction.atomic():
            EvaluationSchedule.objects.filter(pk=schedule.pk).update(active_dataset=None)
        self.deliver_schedule()
        with self.assertRaises(IntegrityError), transaction.atomic():
            EvaluationScheduleOccurrence.objects.create(
                id=uuid4(),
                schedule=schedule,
                scheduled_on=NOW.date(),
            )


@override_settings(LLMOPS_SCHEDULES_ENABLED=False)
class ScheduleWorkerTests(SimpleTestCase):
    def test_worker_only_checks_running_evaluations_and_samples(self):
        # Worker는 연결을 정리하므로 TestCase의 열린 transaction 안에서 실행하지 않는다.
        # 동기화 프로세스가 직접 평가를 접수하지 않는지 확인한다.
        prefix = "apps.evaluations.management.commands.sync_evaluations."
        with (
            patch("apps.evaluations.prefect_schedules.apply_schedules") as register,
            patch("apps.evaluations.schedules.submit_run") as submit,
            patch(prefix + "prune_expired_samples", return_value=0) as prune,
            patch(prefix + "process_pending_samples", return_value=0) as process,
            patch(prefix + "sync_pending_runs", return_value=0) as sync,
        ):
            call_command("sync_evaluations", stdout=StringIO())
        prune.assert_called_once_with()
        process.assert_called_once_with(batch_size=25)
        sync.assert_called_once_with(batch_size=25, interval_seconds=10)
        register.assert_not_called()
        submit.assert_not_called()


@override_settings(
    LLMOPS_SCHEDULES_ENABLED=True, LLMOPS_LIVE_ENABLED=True, LLMOPS_BUDGET_TOKEN=TOKEN
)
class ConcurrentScheduleTests(ScheduleFixture, TransactionTestCase):
    def test_retired_builtin_concurrent_new_requests_and_existing_retries(self):
        self.create()
        schedule = EvaluationSchedule.objects.get()
        old = self.payload(request_id=str(schedule.pk))
        new = {**old, "request_id": str(uuid4())}
        barrier = Barrier(4)

        def post(payload):
            close_old_connections()
            try:
                client = APIClient()
                client.force_authenticate(self.user)
                barrier.wait(timeout=10)
                return client.post(URL, payload, format="json").status_code
            finally:
                close_old_connections()

        with patch("apps.evaluations.schedules.require_new_dataset", wraps=require_new_dataset):
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(post, [old, old, new, new]))
        self.assertCountEqual(results, [200, 200, 400, 400])
        self.assertEqual(EvaluationSchedule.objects.count(), 1)
        self.assertFalse(EvaluationScheduleOccurrence.objects.exists())
        self.parameters.assert_not_called()

    def test_pause_racing_dispatch_leaves_no_pending_or_cancelled_submitted_run(self):
        schedule, _ = self.create()
        barrier = Barrier(2)

        def perform(pause):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                if pause:
                    pause_schedule(
                        schedule.pk, self.user, request_id=uuid4(), reason="접수 경합 중지"
                    )
                else:
                    self.deliver_schedule()
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(perform, (False, True)))
        schedule.refresh_from_db()
        self.assertIsNotNone(schedule.paused_at)
        self.assertFalse(schedule.occurrences.filter(status="PENDING").exists())
        submitted = schedule.occurrences.filter(status="SUBMITTED").count()
        self.assertIn(submitted, (0, 1))
        self.assertEqual(EvaluationRun.objects.count(), 1 + submitted)
        self.assertEqual(EvaluationBudgetReservation.objects.count(), 1 + submitted)
        self.assertEqual(self.parameters.call_count, submitted)
        for occurrence in schedule.occurrences.all():
            if occurrence.status == "SUBMITTED":
                self.assertEqual(occurrence.run.status, "RUNNING")
                self.assertIsNone(occurrence.run.cancel_requested_at)
            else:
                self.assertEqual(
                    (occurrence.status, occurrence.reason_code), ("BLOCKED", "SCHEDULE_CLOSED")
                )

    def test_two_dispatchers_reserve_and_dispatch_only_once(self):
        schedule, _ = self.create()
        barrier = Barrier(2)

        def dispatch():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return self.deliver_schedule()
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: dispatch(), range(2)))
        self.assertEqual(schedule.occurrences.count(), 1)
        self.assertEqual(EvaluationRun.objects.count(), 2)
        self.assertEqual(EvaluationBudgetReservation.objects.count(), 2)
        self.assertEqual(schedule.occurrences.get().status, "SUBMITTED")
        # 동일 회차에 서로 다른 Flow Run이 도착해도 한 실행에만 명세를 반환한다.
        self.parameters.assert_called_once()
        self.assertTrue(
            all(
                call.args[0].pk == schedule.occurrences.get().pk
                for call in self.parameters.call_args_list
            )
        )

    def test_baseline_change_while_registering_is_rejected(self):
        from .schedules import baseline_choices

        def revoke_after_read():
            result = baseline_choices()
            EvaluationBaseline.objects.filter(pk=self.dataset).update(version=2, review=None)
            return result

        with patch("apps.evaluations.schedules.baseline_choices", side_effect=revoke_after_read):
            self.assertEqual(self.client.post(URL, self.payload(), format="json").status_code, 409)
        self.assertFalse(EvaluationSchedule.objects.exists())
