"""기존 실행·사용량을 바꾸지 않고 예약 방식 표시만 제거하는지 확인한다."""

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

from .budget_reporting import budget_summary, reservation_data
from .models import EvaluationBudget, EvaluationBudgetReservation


class UpfrontMigrationTests(TransactionTestCase):
    def test_open_per_call_reservation_blocks_removal_and_closed_usage_is_preserved(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        previous = [("evaluations", "0044_remove_daily_budget")]
        target = [("evaluations", "0045_remove_incremental_tokens")]
        executor.migrate(previous)
        old = executor.loader.project_state(previous).apps
        reservations = old.get_model("evaluations", "EvaluationBudgetReservation").objects
        try:
            user = get_user_model().objects.create_user("reservation-migration")
            budget = old.get_model("evaluations", "EvaluationBudget").objects.create(
                call_limit=20,
                input_token_limit=5000,
                output_token_limit=5000,
                allocated_calls=8,
                allocated_input_tokens=330,
                allocated_output_tokens=620,
            )
            runs = old.get_model("evaluations", "EvaluationRun").objects
            run = runs.create(
                requested_by_id=user.pk,
                dataset_id="previous",
                execution_mode="live",
                status="COMPLETED",
                summary={"status": "ok"},
                comparison={"answer": "기존 답변"},
            )
            other = runs.create(
                requested_by_id=user.pk,
                dataset_id="upfront",
                execution_mode="live",
                status="RUNNING",
            )
            reservations.create(
                run=other,
                budget=budget,
                max_calls=2,
                max_input_tokens=100,
                max_output_tokens=200,
                reserved_input_tokens=200,
                reserved_output_tokens=400,
            )
            historical = reservations.create(
                run=run,
                budget=budget,
                max_calls=6,
                max_input_tokens=100,
                max_output_tokens=200,
                reserved_input_tokens=200,
                reserved_output_tokens=400,
                incremental_tokens=True,
            )
            calls = old.get_model("evaluations", "EvaluationBudgetCall").objects
            calls.create(
                reservation=historical,
                sequence=0,
                max_input_tokens=100,
                max_output_tokens=200,
                input_tokens=30,
                output_tokens=20,
                settled_at=timezone.now(),
            )
            calls.create(
                reservation=historical, sequence=1, max_input_tokens=100, max_output_tokens=200
            )
            with self.assertRaisesRegex(RuntimeError, "미종료"):
                MigrationExecutor(connection).migrate(target)
            self.assertTrue(reservations.get(pk=run.pk).incremental_tokens)
            self.assertEqual(calls.count(), 2)
            reservations.filter(pk=run.pk).update(closed_at=timezone.now())
            # 이전 방식은 종료 시 미승인 호출 4회만 반환하고 미확인 호출의 상한을 유지한다.
            budget.allocated_calls -= 4
            budget.save(update_fields=["allocated_calls"])

            def snapshot(apps):
                result = {}
                for name in (
                    "EvaluationRun",
                    "EvaluationBudget",
                    "EvaluationBudgetReservation",
                    "EvaluationBudgetCall",
                ):
                    rows = list(apps.get_model("evaluations", name).objects.order_by("pk").values())
                    if name == "EvaluationBudgetReservation":
                        for row in rows:
                            row.pop("incremental_tokens", None)
                    result[name] = rows
                return result

            before = snapshot(old)
            executor = MigrationExecutor(connection)
            executor.migrate(target)
            self.assertEqual(snapshot(executor.loader.project_state(target).apps), before)
            with connection.cursor() as cursor:
                columns = connection.introspection.get_table_description(
                    cursor, EvaluationBudgetReservation._meta.db_table
                )
            self.assertNotIn("incremental_tokens", [col.name for col in columns])
            # Reporting uses the current ORM, after the historical snapshot checks.
            MigrationExecutor(connection).migrate(latest)
            summary = budget_summary(EvaluationBudget.objects.get())
            self.assertEqual(summary["state"], "consistent")
            self.assertEqual(
                summary["allocated"], {"calls": 4, "input_tokens": 330, "output_tokens": 620}
            )
            closed = reservation_data(EvaluationBudgetReservation.objects.get(pk=run.pk))
            self.assertEqual(closed["breakdown"]["allocated_input_tokens"], 130)
            self.assertEqual(closed["breakdown"]["unknown_calls"], 1)
            self.assertEqual(closed["breakdown"]["unapproved_calls"], 0)
        finally:
            if ("evaluations", "0045_remove_incremental_tokens") not in MigrationExecutor(
                connection
            ).loader.applied_migrations:
                reservations.filter(incremental_tokens=True, closed_at__isnull=True).update(
                    closed_at=timezone.now()
                )
            MigrationExecutor(connection).migrate(latest)
