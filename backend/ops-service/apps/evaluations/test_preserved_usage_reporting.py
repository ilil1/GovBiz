"""삭제된 실행의 확정 사용량이 일별·전체 예산에 유지되는지 검증한다."""

from datetime import timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import TestCase
from django.utils import timezone

from .budget_reporting import budget_summary
from .daily_budget import daily_summary
from .models import (
    EvaluationBudget,
    EvaluationBudgetCall,
    EvaluationBudgetReservation,
    EvaluationDailyBudget,
    EvaluationPreservedUsage,
    EvaluationRun,
)


class PreservedUsageReportingTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.user = get_user_model().objects.create_user("preserved-budget-test")
        self.budget = EvaluationBudget.objects.create(
            call_limit=10,
            input_token_limit=10000,
            output_token_limit=10000,
            allocated_calls=3,
            allocated_input_tokens=150,
            allocated_output_tokens=60,
        )
        EvaluationDailyBudget.objects.create(
            budget=self.budget,
            enabled=True,
            call_limit=10,
            input_token_limit=10000,
            output_token_limit=10000,
        )
        self.run = EvaluationRun.objects.create(
            requested_by=self.user,
            dataset_id="synthetic-evaluation",
            execution_mode="live",
            status="COMPLETED",
        )
        self.reservation = EvaluationBudgetReservation.objects.create(
            run=self.run,
            budget=self.budget,
            max_calls=3,
            max_input_tokens=100,
            max_output_tokens=100,
            closed_at=self.now,
            created_at=self.now,
        )
        for sequence in range(3):
            EvaluationBudgetCall.objects.create(
                reservation=self.reservation,
                sequence=sequence,
                max_input_tokens=100,
                max_output_tokens=100,
                input_tokens=50,
                output_tokens=20,
                settled_at=self.now,
            )

    def assert_usage_reporting_unchanged(self):
        with patch("django.utils.timezone.now", return_value=self.now), transaction.atomic():
            budget = EvaluationBudget.objects.select_for_update().get(pk=self.budget.pk)
            before = budget_summary(budget)
            self.assertEqual(before["state"], "consistent")
            self.assertEqual(before["daily"]["state"], "enforced")
            usage_date = self.reservation.created_at.astimezone(ZoneInfo("Asia/Seoul")).date()
            EvaluationBudgetCall.objects.filter(reservation=self.reservation).delete()
            self.reservation.delete()
            self.run.delete()
            EvaluationPreservedUsage.objects.create(
                budget=budget, usage_date=usage_date, calls=3, input_tokens=150, output_tokens=60
            )
            after = budget_summary(budget)
            for key in ("state", "input_state", "limits", "allocated", "remaining", "daily"):
                self.assertEqual(after[key], before[key], key)
            self.assertEqual(after["breakdown"], before["breakdown"])

    def test_today_usage_remains_in_overall_and_daily_budget(self):
        self.assert_usage_reporting_unchanged()

    def test_previous_day_usage_is_not_charged_again_today(self):
        self.reservation.created_at = self.now - timedelta(days=2)
        self.reservation.save(update_fields=["created_at"])
        self.assertEqual(daily_summary(self.budget, at=self.now)["current_day"]["calls"], 0)
        self.assert_usage_reporting_unchanged()
        self.assertEqual(daily_summary(self.budget, at=self.now)["current_day"]["calls"], 0)
