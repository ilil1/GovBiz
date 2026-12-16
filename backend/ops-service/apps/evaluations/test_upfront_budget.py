"""평가 접수 시 일괄 예약과 종료 시 정산을 격리 DB에서 검증한다."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import close_old_connections, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from .budget import BudgetUnavailable, reserve, worker_action
from .budget_reporting import budget_summary
from .execution_contract import SEOUL
from .execution_spec import digest
from .models import (
    EvaluationBudget,
    EvaluationBudgetCall,
    EvaluationBudgetReservation,
    EvaluationRun,
)
from .services import submit_run
from .test_budget import TOKEN
from .test_budget_operations import approved_spec
from .test_dataset_management import content


def new_run(user):
    spec = approved_spec()
    return EvaluationRun.objects.create(
        requested_by=user,
        dataset_id=spec["dataset_id"],
        execution_mode="live",
        live_config=spec["live_config"],
        prefect_flow_run_id=uuid4(),
        execution_spec=spec,
        execution_spec_sha256=digest(spec),
    )


def action(run, worker, name, **kwargs):
    return worker_action(
        run.pk, worker, run.prefect_flow_run_id, run.execution_spec_sha256, name, **kwargs
    )


def authorize(run, worker, sequence, count):
    return action(
        run,
        worker,
        "authorize",
        sequence=sequence,
        operation_id=run.execution_spec["model_operations"][sequence]["id"],
        model=run.live_config["model"],
        max_output_tokens=run.live_config["max_output_tokens"],
        input_token_count=count,
    )


@override_settings(LLMOPS_LIVE_ENABLED=True, LLMOPS_BUDGET_TOKEN=TOKEN)
class UpfrontBudgetTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("upfront-operator")
        self.budget = EvaluationBudget.objects.create(
            call_limit=12, input_token_limit=196608, output_token_limit=12000
        )
        self.run = new_run(self.user)
        self.worker = uuid4()
        reserve(self.run)
        action(self.run, self.worker, "claim")

    def totals(self):
        self.budget.refresh_from_db()
        return (
            self.budget.allocated_calls,
            self.budget.allocated_input_tokens,
            self.budget.allocated_output_tokens,
        )

    def test_reserve_authorize_settle_and_unknown_close_are_idempotent(self):
        reservation = self.run.budget_reservation
        self.assertEqual(
            (reservation.reserved_input_tokens, reservation.reserved_output_tokens), (196608, 12000)
        )
        self.assertEqual(self.totals(), (6, 196608, 12000))
        self.assertEqual(budget_summary(self.budget)["state"], "consistent")

        authorize(self.run, self.worker, 0, 200)
        call = EvaluationBudgetCall.objects.get(reservation=reservation, sequence=0)
        self.assertEqual((call.max_input_tokens, call.max_output_tokens), (32768, 2000))
        self.assertEqual(call.counted_input_tokens, 200)
        self.assertEqual(self.totals(), (6, 196608, 12000))
        usage = {"input_tokens": 150, "output_tokens": 100, "total_tokens": 250}
        for _ in range(2):
            action(
                self.run,
                self.worker,
                "settle",
                sequence=0,
                operation_id=call.operation_id,
                usage=usage,
            )
        self.assertEqual(self.totals(), (6, 196608, 12000))
        self.assertEqual(budget_summary(self.budget)["state"], "consistent")

        authorize(self.run, self.worker, 1, 450)
        self.assertEqual(self.totals(), (6, 196608, 12000))
        for _ in range(2):
            action(self.run, self.worker, "close")
        self.assertEqual(self.totals(), (2, 32918, 2100))
        summary = budget_summary(self.budget)
        self.assertEqual(summary["state"], "consistent")
        self.assertEqual(summary["breakdown"]["unknown_input_tokens"], 32768)
        self.assertEqual(summary["breakdown"]["unknown_output_tokens"], 2000)

    def test_invalid_count_or_usage_does_not_consume_an_extra_reservation(self):
        for count in (None, True, -1, 32769):
            with self.subTest(count=count), self.assertRaises(BudgetUnavailable):
                authorize(self.run, self.worker, 0, count)
        self.assertEqual(self.totals(), (6, 196608, 12000))
        self.assertFalse(EvaluationBudgetCall.objects.exists())
        authorize(self.run, self.worker, 0, 0)
        call = EvaluationBudgetCall.objects.get()
        self.assertEqual((call.max_input_tokens, call.counted_input_tokens), (32768, 0))
        with self.assertRaises(BudgetUnavailable):
            action(
                self.run,
                self.worker,
                "settle",
                sequence=0,
                operation_id=call.operation_id,
                usage={"input_tokens": 32769, "output_tokens": 0, "total_tokens": 32769},
            )
        self.assertEqual(self.totals(), (6, 196608, 12000))
        self.assertIsNone(EvaluationBudgetCall.objects.get().settled_at)

    def test_settled_slack_is_not_available_to_another_run_before_close(self):
        authorize(self.run, self.worker, 0, 200)
        call = EvaluationBudgetCall.objects.get()
        action(
            self.run,
            self.worker,
            "settle",
            sequence=0,
            operation_id=call.operation_id,
            usage={"input_tokens": 150, "output_tokens": 50, "total_tokens": 200},
        )
        self.budget.input_token_limit = 196608 + 150
        self.budget.output_token_limit = 12000 + 50
        self.budget.save(update_fields=["input_token_limit", "output_token_limit"])
        with self.assertRaises(BudgetUnavailable), transaction.atomic():
            reserve(new_run(self.user))
        self.assertEqual(self.totals(), (6, 196608, 12000))
        action(self.run, self.worker, "close")
        self.assertEqual(self.totals(), (1, 150, 50))
        reserve(new_run(self.user))
        self.assertEqual(self.totals(), (7, 196758, 12050))

    def test_corrupted_reserved_totals_block_claim_and_authorization(self):
        reservation = self.run.budget_reservation
        for field in ("reserved_input_tokens", "reserved_output_tokens"):
            original = getattr(reservation, field)
            setattr(reservation, field, 1)
            reservation.save(update_fields=[field])
            with self.subTest(field=field), self.assertRaises(BudgetUnavailable):
                action(self.run, self.worker, "claim")
            with self.subTest(field=field), self.assertRaises(BudgetUnavailable):
                authorize(self.run, self.worker, 0, 1)
            setattr(reservation, field, original)
            reservation.save(update_fields=[field])
        self.assertFalse(EvaluationBudgetCall.objects.exists())
        authorize(self.run, self.worker, 0, 100)
        reservation.refresh_from_db()
        reservation.reserved_input_tokens -= 1
        reservation.save(update_fields=["reserved_input_tokens"])
        with self.assertRaises(BudgetUnavailable):
            action(self.run, self.worker, "claim")

    def test_inconsistent_global_ledger_blocks_new_reservation(self):
        self.budget.refresh_from_db()
        for field, corrupted in (
            ("allocated_calls", 5),
            ("allocated_input_tokens", 1),
            ("allocated_output_tokens", 1),
        ):
            original = getattr(self.budget, field)
            setattr(self.budget, field, corrupted)
            self.budget.save(update_fields=[field])
            with (
                self.subTest(field=field),
                self.assertRaises(BudgetUnavailable),
                transaction.atomic(),
            ):
                reserve(new_run(self.user))
            self.assertFalse(EvaluationBudgetCall.objects.exists())
            setattr(self.budget, field, original)
            self.budget.save(update_fields=[field])
        authorize(self.run, self.worker, 0, 100)
        self.assertEqual(self.totals(), (6, 196608, 12000))


@override_settings(LLMOPS_LIVE_ENABLED=True, LLMOPS_BUDGET_TOKEN=TOKEN)
class ExistingBudgetReservationTests(TestCase):
    def test_manual_reservation_at_exact_limits(self):
        user = get_user_model().objects.create_user("manual-full-reservation")
        budget = EvaluationBudget.objects.create(
            call_limit=6, input_token_limit=196608, output_token_limit=12000
        )
        run = new_run(user)
        reserve(run)
        reservation = run.budget_reservation
        self.assertEqual(
            (reservation.reserved_input_tokens, reservation.reserved_output_tokens), (196608, 12000)
        )
        budget.refresh_from_db()
        self.assertEqual(
            (budget.allocated_input_tokens, budget.allocated_output_tokens), (196608, 12000)
        )

    def test_scheduled_reservation_requires_full_capacity(self):
        user = get_user_model().objects.create_user("scheduled-full-reservation")
        budget = EvaluationBudget.objects.create(
            call_limit=6, input_token_limit=196607, output_token_limit=12000
        )
        run = new_run(user)
        scheduled_on = timezone.now().astimezone(SEOUL).date()
        with self.assertRaises(BudgetUnavailable):
            reserve(run, scheduled_on=scheduled_on)
        self.assertFalse(EvaluationBudgetReservation.objects.exists())
        budget.input_token_limit = 196608
        budget.save(update_fields=["input_token_limit"])
        reserve(run, scheduled_on=scheduled_on)
        reservation = run.budget_reservation
        self.assertEqual(
            (reservation.reserved_input_tokens, reservation.reserved_output_tokens), (196608, 12000)
        )

    def test_pre_migration_open_reservation_keeps_full_reservation_semantics(self):
        user = get_user_model().objects.create_user("legacy-reservation")
        budget = EvaluationBudget.objects.create(
            call_limit=6,
            input_token_limit=196608,
            output_token_limit=12000,
            allocated_calls=6,
            allocated_input_tokens=196608,
            allocated_output_tokens=12000,
        )
        run = new_run(user)
        reservation = EvaluationBudgetReservation.objects.create(
            run=run,
            budget=budget,
            max_calls=6,
            max_input_tokens=32768,
            max_output_tokens=2000,
            reserved_input_tokens=196608,
            reserved_output_tokens=12000,
        )
        worker = uuid4()
        action(run, worker, "claim")
        authorize(run, worker, 0, 100)
        call = EvaluationBudgetCall.objects.get(reservation=reservation)
        action(
            run,
            worker,
            "settle",
            sequence=0,
            operation_id=call.operation_id,
            usage={"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
        )
        budget.refresh_from_db()
        self.assertEqual(
            (budget.allocated_input_tokens, budget.allocated_output_tokens), (196608, 12000)
        )
        action(run, worker, "close")
        budget.refresh_from_db()
        self.assertEqual(
            (budget.allocated_calls, budget.allocated_input_tokens, budget.allocated_output_tokens),
            (1, 100, 50),
        )
        self.assertEqual(budget_summary(budget)["state"], "consistent")


@override_settings(
    LLMOPS_LIVE_ENABLED=True,
    LLMOPS_BUDGET_TOKEN=TOKEN,
)
class ConcurrentTokenBudgetTests(TransactionTestCase):
    def test_concurrent_submissions_cannot_exceed_remaining_input_budget(self):
        user = get_user_model().objects.create_user("concurrent-input")
        budget = EvaluationBudget.objects.create(
            call_limit=12, input_token_limit=393215, output_token_limit=24000
        )
        barrier = Barrier(2)

        def attempt(_):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                try:
                    with transaction.atomic():
                        reserve(new_run(user))
                    return "accepted"
                except BudgetUnavailable:
                    return "blocked"
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, (0, 1)))
        self.assertCountEqual(results, ["accepted", "blocked"])
        budget.refresh_from_db()
        self.assertEqual(
            (budget.allocated_input_tokens, budget.allocated_output_tokens), (196608, 12000)
        )
        self.assertEqual(EvaluationBudgetReservation.objects.count(), 1)
        self.assertEqual(budget_summary(budget)["state"], "consistent")


@override_settings(LLMOPS_LIVE_ENABLED=True, LLMOPS_BUDGET_TOKEN=TOKEN)
class UpfrontAdmissionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("admission-operator")
        EvaluationBudget.objects.create(
            call_limit=12, input_token_limit=196608, output_token_limit=12000
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        created = self.client.post(
            "/api/v1/ops/datasets",
            {"request_id": str(uuid4()), "expected_version": 0, "content": content()},
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)
        published = self.client.post(
            f"/api/v1/ops/datasets/{created.data['id']}/publish",
            {"request_id": str(uuid4()), "expected_version": 1},
            format="json",
        )
        self.assertEqual(published.status_code, 200, published.data)
        dataset_id = published.data["revisions"][0]["id"]
        catalog = self.client.get("/api/v1/ops/evaluation-catalog")
        self.assertEqual(catalog.status_code, 200, catalog.data)
        selected = next(row for row in catalog.data["datasets"] if row["id"] == dataset_id)
        self.payload = {
            "user": self.user,
            "request_id": uuid4(),
            "dataset_id": dataset_id,
            "candidate_capture_id": "new-model-response",
            "reference_capture_id": "manual",
            "execution_mode": "live",
            "live_config": selected["live_config"],
            "execution_profile": selected["execution_profiles"]["live"],
            "confirm_paid_run": True,
        }

    @patch("apps.evaluations.prefect_client.create_run", return_value=uuid4())
    def test_request_retry_reuses_the_full_reservation(self, dispatch):
        run, created = submit_run(**self.payload)
        self.assertTrue(created)
        retry, created = submit_run(**self.payload)
        self.assertFalse(created)
        self.assertEqual(retry.pk, run.pk)
        dispatch.assert_called_once()
        self.assertEqual(EvaluationBudgetReservation.objects.count(), 1)
        self.assertEqual(
            budget_summary(EvaluationBudget.objects.get())["allocated"],
            {"calls": 6, "input_tokens": 196608, "output_tokens": 12000},
        )

    @patch("apps.evaluations.prefect_client.create_run")
    def test_insufficient_capacity_rejects_before_dispatch(self, dispatch):
        self.assertNotIn("incremental_tokens", self.client.get("/api/v1/ops/session").json())
        payload = {key: value for key, value in self.payload.items() if key != "user"}
        payload["request_id"] = str(payload["request_id"])
        for field, limit in (
            ("call_limit", 5),
            ("input_token_limit", 196607),
            ("output_token_limit", 11999),
        ):
            with self.subTest(field=field):
                limits = dict(call_limit=6, input_token_limit=196608, output_token_limit=12000)
                limits[field] = limit
                EvaluationBudget.objects.update(**limits)
                response = self.client.post("/api/v1/ops/evaluations", payload, format="json")
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["code"], "LIVE_BUDGET_UNAVAILABLE")
                self.assertFalse(
                    EvaluationRun.objects.filter(pk=self.payload["request_id"]).exists()
                )
                self.assertFalse(EvaluationBudgetReservation.objects.exists())
                self.assertEqual(
                    budget_summary(EvaluationBudget.objects.get())["allocated"],
                    {"calls": 0, "input_tokens": 0, "output_tokens": 0},
                )
        dispatch.assert_not_called()
