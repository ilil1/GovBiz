"""하루 평가 한도 제거 전후의 평가 결과와 누적 사용량을 비교한다."""

from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import get_commands
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TransactionTestCase
from django.urls import Resolver404, resolve
from django.utils import timezone
from rest_framework.test import APIClient


class RemovedDailyBudgetTests(SimpleTestCase):
    def test_daily_limit_route_and_command_are_removed(self):
        with self.assertRaises(Resolver404):
            resolve("/api/v1/ops/budget/daily-limits", urlconf="apps.evaluations.urls")
        self.assertNotIn("set_daily_evaluation_budget", get_commands())


class RemoveDailyBudgetMigrationTests(TransactionTestCase):
    def test_only_daily_tables_are_removed(self):
        previous = [("evaluations", "0043_artifact_result_verified")]
        target = [("evaluations", "0044_remove_daily_budget")]
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        executor.migrate(previous)
        try:
            old = executor.loader.project_state(previous).apps
            user = get_user_model().objects.create_user("budget-migration")
            limits = dict(call_limit=10, input_token_limit=3000, output_token_limit=500)
            budget = old.get_model("evaluations", "EvaluationBudget").objects.create(
                **limits, allocated_calls=1, allocated_input_tokens=100, allocated_output_tokens=50
            )
            old.get_model("evaluations", "EvaluationBudgetChange").objects.create(
                budget=budget, request_id=uuid4(), actor="operator", reason="누적 한도", **limits
            )
            policy = old.get_model("evaluations", "EvaluationDailyBudget").objects.create(
                budget=budget, enabled=True, **limits
            )
            old.get_model("evaluations", "EvaluationDailyBudgetChange").objects.create(
                policy=policy,
                request_id=uuid4(),
                actor="operator",
                reason="이전 하루 한도",
                policy_snapshot={"enabled": True, "limits": limits},
            )
            run = old.get_model("evaluations", "EvaluationRun").objects.create(
                requested_by_id=user.pk,
                dataset_id="existing",
                execution_mode="live",
                status="COMPLETED",
                summary={"total": 1},
                comparison={"answer": "기존 답변"},
            )
            reservation = old.get_model(
                "evaluations", "EvaluationBudgetReservation"
            ).objects.create(
                run=run,
                budget=budget,
                max_calls=1,
                max_input_tokens=300,
                max_output_tokens=100,
                closed_at=timezone.now(),
            )
            old.get_model("evaluations", "EvaluationBudgetCall").objects.create(
                reservation=reservation,
                sequence=0,
                input_tokens=100,
                output_tokens=50,
                settled_at=timezone.now(),
            )

            def records(apps):
                return {
                    name: list(apps.get_model("evaluations", name).objects.order_by("pk").values())
                    for name in (
                        "EvaluationRun",
                        "EvaluationBudget",
                        "EvaluationBudgetChange",
                        "EvaluationBudgetReservation",
                        "EvaluationBudgetCall",
                    )
                }

            before = records(old)
            tables = set(connection.introspection.table_names())
            executor = MigrationExecutor(connection)
            executor.migrate(target)
            self.assertEqual(
                set(connection.introspection.table_names()),
                tables
                - {"evaluations_evaluationdailybudgetchange", "evaluations_evaluationdailybudget"},
            )
            self.assertEqual(records(executor.loader.project_state(target).apps), before)
        finally:
            MigrationExecutor(connection).migrate(latest)

        client = APIClient()
        client.force_authenticate(user)
        summary = client.get("/api/v1/ops/budget").json()
        self.assertNotIn("daily", summary)
        self.assertEqual(summary["state"], "consistent")
        self.assertEqual(summary["recent_changes"][0]["reason"], "누적 한도")
        self.assertEqual(
            summary["allocated"], {"calls": 1, "input_tokens": 100, "output_tokens": 50}
        )
        self.assertEqual(
            summary["remaining"], {"calls": 9, "input_tokens": 2900, "output_tokens": 450}
        )
