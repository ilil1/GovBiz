"""열린 일괄 예약과 정산·보정된 과거 기록이 섞여 있는 장부를 검증한다."""

from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from .budget_reporting import budget_summary, ledger_totals, reservation_data
from .models import (
    EvaluationBudget,
    EvaluationBudgetCall,
    EvaluationBudgetReservation,
    EvaluationRun,
    EvaluationUsageCorrection,
)


class ReservationReportingTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("reservation-ledger")
        self.budget = EvaluationBudget.objects.create(
            call_limit=20,
            input_token_limit=1000,
            output_token_limit=2000,
            allocated_calls=6,
            allocated_input_tokens=460,
            allocated_output_tokens=840,
        )
        legacy = self.reservation(max_calls=3, input_total=300, output_total=600)
        self.call(legacy, 0, input_cap=100, output_cap=200, usage=(40, 20))
        self.call(legacy, 1, input_cap=100, output_cap=200)
        self.closed = self.reservation(
            max_calls=4, input_total=240, output_total=600, closed_at=timezone.now()
        )
        self.call(self.closed, 0, input_cap=90, output_cap=200, usage=(30, 10))
        self.call(self.closed, 1, input_cap=80, output_cap=200)
        corrected = self.call(self.closed, 2, input_cap=70, output_cap=200)
        EvaluationUsageCorrection.objects.create(
            request_id=uuid4(),
            call=corrected,
            actor="operator",
            reason="확인된 응답 정산",
            evidence_sha256="a" * 64,
            response_id="response-test",
            evidence_raw="{}",
            input_tokens=50,
            output_tokens=30,
            original_call={},
            before={},
            after={},
        )

    def reservation(self, *, max_calls, input_total, output_total, closed_at=None):
        run = EvaluationRun.objects.create(
            requested_by=self.user,
            dataset_id=f"ledger-{uuid4()}",
            execution_mode="live",
            live_config={"model": "test", "max_model_calls": max_calls, "max_output_tokens": 200},
        )
        return EvaluationBudgetReservation.objects.create(
            run=run,
            budget=self.budget,
            max_calls=max_calls,
            max_input_tokens=100,
            max_output_tokens=200,
            reserved_input_tokens=input_total,
            reserved_output_tokens=output_total,
            closed_at=closed_at,
        )

    @staticmethod
    def call(reservation, sequence, *, input_cap, output_cap, usage=None):
        return EvaluationBudgetCall.objects.create(
            reservation=reservation,
            sequence=sequence,
            operation_id=f"answer:{sequence}",
            max_input_tokens=input_cap,
            max_output_tokens=output_cap,
            counted_input_tokens=input_cap,
            input_tokens=usage[0] if usage is not None else None,
            output_tokens=usage[1] if usage is not None else None,
            settled_at=timezone.now() if usage is not None else None,
        )

    def test_open_and_closed_reservations_with_corrections_match_current_allocation(self):
        totals = ledger_totals(EvaluationBudgetReservation.objects.filter(budget=self.budget))
        self.assertEqual(
            (
                totals["allocated_calls"],
                totals["allocated_input_tokens"],
                totals["allocated_output_tokens"],
            ),
            (6, 460, 840),
        )
        self.assertEqual(
            (totals["confirmed_input_tokens"], totals["confirmed_output_tokens"]), (120, 60)
        )
        self.assertEqual(
            (totals["unknown_input_tokens"], totals["unknown_output_tokens"]), (180, 400)
        )
        self.assertEqual(
            (totals["unapproved_input_tokens"], totals["unapproved_output_tokens"]), (100, 200)
        )
        self.assertEqual(
            (totals["pending_release_input_tokens"], totals["pending_release_output_tokens"]),
            (60, 180),
        )
        self.assertEqual(
            (totals["settled_calls"], totals["unknown_calls"], totals["unapproved_calls"]),
            (3, 2, 1),
        )
        self.assertEqual(budget_summary(self.budget)["state"], "consistent")

        detail = reservation_data(self.closed)
        self.assertEqual(
            (detail["reserved_input_tokens"], detail["reserved_output_tokens"]), (240, 600)
        )
        self.assertNotIn("incremental_tokens", detail)
        self.assertEqual(
            (
                detail["breakdown"]["allocated_input_tokens"],
                detail["breakdown"]["allocated_output_tokens"],
            ),
            (160, 240),
        )
        self.assertEqual(detail["breakdown"]["unapproved_calls"], 0)
        for key in (
            "unapproved_input_tokens",
            "unapproved_output_tokens",
            "pending_release_input_tokens",
            "pending_release_output_tokens",
        ):
            self.assertEqual(detail["breakdown"][key], 0)

    def test_closed_partial_usage_does_not_reopen_unused_capacity(self):
        detail = reservation_data(self.closed)
        self.assertEqual(detail["max_calls"], 4)
        self.assertEqual(detail["breakdown"]["allocated_calls"], 3)
        self.assertEqual(
            budget_summary(self.budget)["allocated"],
            {"calls": 6, "input_tokens": 460, "output_tokens": 840},
        )
