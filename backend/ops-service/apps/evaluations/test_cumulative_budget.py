"""날짜가 바뀌어도 유지되는 누적 예산과 동시성은 실제 MySQL에서 검증한다. 유료 호출은 없다."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import close_old_connections, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from .budget import BudgetUnavailable, close_after_cancellation, reserve, worker_action
from .models import (
    EvaluationBudget,
    EvaluationBudgetReservation,
    EvaluationLegacyUsage,
)
from .test_budget import TOKEN, USAGE
from .test_input_budget import new_run

CAPS = {"calls": 6, "input_tokens": 196608, "output_tokens": 12000}
BEFORE_MIDNIGHT = datetime(2026, 10, 3, 14, 59, 59, tzinfo=UTC)


@override_settings(LLMOPS_LIVE_ENABLED=True, LLMOPS_BUDGET_TOKEN=TOKEN)
class CumulativeBudgetTests(TestCase):
    def setUp(self):
        self.clock = patch("django.utils.timezone.now", return_value=BEFORE_MIDNIGHT)
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)
        self.user = get_user_model().objects.create_user("cumulative-budget-operator")
        self.budget = EvaluationBudget.objects.create(
            call_limit=100, input_token_limit=10000000, output_token_limit=1000000
        )
        self.worker = uuid4()

    def start(self):
        run = new_run(self.user)
        reserve(run)
        self.action(run, "claim")
        return run

    def action(self, run, name, **kwargs):
        worker_action(
            run.pk, self.worker, run.prefect_flow_run_id, run.execution_spec_sha256, name, **kwargs
        )

    def authorize(self, run, sequence=0):
        self.action(
            run,
            "authorize",
            sequence=sequence,
            operation_id=run.execution_spec["model_operations"][sequence]["id"],
            model=run.live_config["model"],
            max_output_tokens=2000,
            input_token_count=100,
        )

    def settle(self, run):
        self.action(
            run,
            "settle",
            sequence=0,
            operation_id=run.execution_spec["model_operations"][0]["id"],
            usage=USAGE,
        )

    def allocated(self):
        self.budget.refresh_from_db()
        return {key: getattr(self.budget, "allocated_" + key) for key in CAPS}

    def test_repeated_admission_reserves_once_per_request(self):
        run = self.start()
        reserve(run)
        reserve(new_run(self.user))
        self.assertEqual(EvaluationBudgetReservation.objects.count(), 2)
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.allocated_calls, 12)

    def test_missing_historical_usage_blocks(self):
        new_run(self.user)  # Previously committed run without reservation or reconciled usage.
        with self.assertRaises(BudgetUnavailable), transaction.atomic():
            reserve(new_run(self.user))
        self.assertFalse(EvaluationBudgetReservation.objects.exists())
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.allocated_calls, 0)

    def test_midnight_allows_existing_claim_and_calls_under_cumulative_limit(self):
        run = self.start()
        self.authorize(run)
        self.now.return_value += timedelta(seconds=1)
        self.assertEqual(self.allocated(), CAPS)
        reserve(run)  # Same admission is still idempotent after rollover.
        self.action(run, "claim")
        self.settle(run)
        self.authorize(run, sequence=1)
        self.action(
            run,
            "settle",
            sequence=1,
            operation_id=run.execution_spec["model_operations"][1]["id"],
            usage=USAGE,
        )
        self.action(run, "close")
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.allocated_calls, 2)
        self.assertEqual(self.budget.allocated_input_tokens, 200)
        self.assertEqual(self.budget.allocated_output_tokens, 100)

    def test_closed_unknown_survives_multiple_midnights_and_cancel_releases_only_unapproved(self):
        run = self.start()
        self.authorize(run)
        run.cancel_requested_at = timezone.now()
        run.save(update_fields=["cancel_requested_at"])
        close_after_cancellation(run)
        for days in (1, 2, 10):
            self.now.return_value = BEFORE_MIDNIGHT + timedelta(days=days)
            self.assertEqual(
                self.allocated(), {"calls": 1, "input_tokens": 32768, "output_tokens": 2000}
            )
        reserve(new_run(self.user))
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.allocated_calls, 7)

    def test_confirmed_slack_is_carried_until_close_and_prior_confirmed_usage_is_not_recharged(
        self,
    ):
        run = self.start()
        self.authorize(run)
        self.settle(run)
        self.now.return_value += timedelta(days=1)
        self.assertEqual(self.allocated(), CAPS)
        self.action(run, "close")
        self.assertEqual(self.allocated(), {"calls": 1, "input_tokens": 100, "output_tokens": 50})
        self.start()
        self.assertEqual(
            self.allocated(), {"calls": 7, "input_tokens": 196708, "output_tokens": 12050}
        )
        self.budget.refresh_from_db()
        self.assertEqual(self.budget.allocated_calls, 7)

    def test_legacy_usage_remains_in_cumulative_totals_across_midnight(self):
        run = new_run(self.user)
        EvaluationLegacyUsage.objects.create(
            run=run,
            budget=self.budget,
            request_id=uuid4(),
            actor="operator",
            reason="저장 응답",
            capture_sha256="a" * 64,
            evidence_sha256="b" * 64,
            evidence={},
            calls=1,
            input_tokens=100,
            output_tokens=50,
            before={},
            after={},
        )
        self.budget.allocated_calls = 1
        self.budget.allocated_input_tokens = 100
        self.budget.allocated_output_tokens = 50
        self.budget.save()
        self.assertEqual(self.allocated(), {"calls": 1, "input_tokens": 100, "output_tokens": 50})
        self.now.return_value += timedelta(days=1)
        self.assertEqual(self.allocated(), {"calls": 1, "input_tokens": 100, "output_tokens": 50})

    @override_settings(TIME_ZONE="UTC")
    def test_scheduled_admission_uses_seoul_date_before_and_after_midnight(self):
        previous = BEFORE_MIDNIGHT.date()
        reserve(new_run(self.user), scheduled_on=previous)
        self.now.return_value += timedelta(seconds=1)
        with self.assertRaises(BudgetUnavailable), transaction.atomic():
            reserve(new_run(self.user), scheduled_on=previous)
        self.assertEqual(self.allocated(), CAPS)
        reserve(new_run(self.user), scheduled_on=previous + timedelta(days=1))
        self.assertEqual(self.allocated(), {k: v * 2 for k, v in CAPS.items()})


@override_settings(LLMOPS_BUDGET_TOKEN=TOKEN)
class CumulativeBudgetConcurrencyTests(TransactionTestCase):
    def test_two_requests_cannot_exceed_cumulative_limit(self):
        user = get_user_model().objects.create_user("cumulative-race")
        budget = EvaluationBudget.objects.create(
            call_limit=6, input_token_limit=10000000, output_token_limit=1000000
        )
        barrier = Barrier(2)

        def attempt():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                with transaction.atomic():
                    reserve(new_run(user))
                return True
            except BudgetUnavailable:
                return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: attempt(), range(2)))
        self.assertCountEqual(results, [True, False])
        budget.refresh_from_db()
        self.assertEqual(budget.allocated_calls, 6)
        self.assertEqual(EvaluationBudgetReservation.objects.count(), 1)
