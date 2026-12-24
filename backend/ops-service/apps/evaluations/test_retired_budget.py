"""종료된 평가의 사용량은 유지하고 새 예산 승인과 이중 반영은 막는다."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

from .budget import BudgetUnavailable, reserve, verify_recorded_calls
from .budget_reporting import budget_summary
from .execution_spec import digest
from .models import EvaluationBudget, EvaluationBudgetReservation, EvaluationRun
from .usage_correction import correct_usage

RAG_SPEC = {
    "evaluation_scope": "source-chunks-retrieval-answer",
    "live_config": {"max_model_calls": 3},
}


class RetiredBudgetTests(TransactionTestCase):
    def test_retired_plans_never_allocate_even_under_concurrent_admission(self):
        user = get_user_model().objects.create_user("embedding-race")
        budget = EvaluationBudget.objects.create(call_limit=6, output_token_limit=4000)
        spec = RAG_SPEC

        def new_run():
            return EvaluationRun.objects.create(
                requested_by=user,
                execution_mode="live",
                execution_spec=spec,
                execution_spec_sha256=digest(spec),
                live_config=spec["live_config"],
                prefect_flow_run_id=uuid4(),
            )

        with self.assertRaises(BudgetUnavailable), transaction.atomic():
            reserve(new_run())
        budget.input_token_limit = 33318
        budget.save(update_fields=["input_token_limit"])
        barrier = Barrier(2)

        def attempt(_):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                with transaction.atomic():
                    run = new_run()
                    reserve(run)
                return True
            except BudgetUnavailable:
                return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(attempt, range(2))), [False, False])
        budget.refresh_from_db()
        self.assertEqual((budget.allocated_input_tokens, budget.allocated_output_tokens), (0, 0))

    def test_remove_only_empty_receipt_table_and_keep_history(self):
        old_step = [("evaluations", "0045_remove_incremental_tokens")]
        new_step = [("evaluations", "0046_remove_judge_resume")]
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        executor.migrate(old_step)
        old = executor.loader.project_state(old_step).apps
        links = old.get_model("evaluations", "EvaluationJudgeResume").objects
        reservations = old.get_model("evaluations", "EvaluationBudgetReservation").objects
        try:
            user = get_user_model().objects.create_user("기존-판정")
            runs = old.get_model("evaluations", "EvaluationRun").objects
            budget = old.get_model("evaluations", "EvaluationBudget").objects.create(
                call_limit=3,
                input_token_limit=5000,
                output_token_limit=2000,
                allocated_calls=2,
                allocated_input_tokens=140,
                allocated_output_tokens=20,
            )
            source = runs.create(
                requested_by_id=user.pk,
                dataset_id="old",
                status="COMPLETED",
                execution_mode="live",
                execution_spec=RAG_SPEC,
                comparison={"answer": "첫 답변"},
            )
            judged = runs.create(
                requested_by_id=user.pk,
                dataset_id="old",
                status="COMPLETED",
                execution_mode="judge",
                source_run=source,
                recovery_config={"source_run_id": str(source.pk)},
            )
            runs.create(
                requested_by_id=user.pk,
                dataset_id="old",
                status="COMPLETED",
                execution_mode="recovery",
                source_run=judged,
                summary={"restored": True},
            )
            link = links.create(source=source, run=judged)
            with self.assertRaisesRegex(RuntimeError, "판정 재개"):
                MigrationExecutor(connection).migrate(new_step)
            self.assertEqual(links.get().run_id, judged.pk)
            link.delete()
            # 별도 판정은 유료 실행이었다. 호출이 없더라도 종료된 예약이 있어야 한다.
            reservations.create(
                run=judged,
                budget=budget,
                max_calls=5,
                max_input_tokens=1000,
                max_output_tokens=500,
                reserved_input_tokens=5000,
                reserved_output_tokens=2500,
                closed_at=timezone.now(),
            )

            reservation = reservations.create(
                run=source,
                budget=budget,
                max_calls=2,
                max_input_tokens=1000,
                max_output_tokens=500,
                reserved_input_tokens=1100,
                reserved_output_tokens=500,
            )
            calls = old.get_model("evaluations", "EvaluationBudgetCall").objects
            embed = calls.create(
                reservation=reservation,
                sequence=0,
                operation_id="query_embedding:1",
                max_input_tokens=100,
                max_output_tokens=0,
            )
            calls.create(
                reservation=reservation,
                sequence=1,
                operation_id="answer:1",
                max_input_tokens=1000,
                max_output_tokens=500,
                input_tokens=100,
                output_tokens=20,
                settled_at=timezone.now(),
            )
            with self.assertRaisesRegex(RuntimeError, "열린 예약"):
                MigrationExecutor(connection).migrate(new_step)
            reservation.closed_at = timezone.now()
            reservation.save(update_fields=["closed_at"])
            request_id = uuid4()
            correction = dict(
                request_id=request_id,
                actor="operator",
                reason="기존 사용량",
                evidence_sha256="e" * 64,
            )
            old.get_model("evaluations", "EvaluationUsageCorrection").objects.create(
                call=embed,
                provider_request_id="req_old",
                evidence_raw="historical",
                input_tokens=40,
                output_tokens=0,
                original_call={},
                before={},
                after={},
                **correction,
            )

            def snapshot(apps):
                return {
                    name: list(apps.get_model("evaluations", name).objects.order_by("pk").values())
                    for name in (
                        "EvaluationRun",
                        "EvaluationBudget",
                        "EvaluationBudgetReservation",
                        "EvaluationBudgetCall",
                        "EvaluationUsageCorrection",
                    )
                }

            before = snapshot(old)
            executor = MigrationExecutor(connection)
            executor.migrate(new_step)
            self.assertNotIn(
                "evaluations_evaluationjudgeresume", connection.introspection.table_names()
            )
            self.assertEqual(snapshot(executor.loader.project_state(new_step).apps), before)
            # Reporting uses the current ORM, after the historical snapshot checks.
            MigrationExecutor(connection).migrate(latest)
            self.assertTrue(
                correct_usage(run_id=source.pk, sequence=0, apply=True, **correction)["replayed"]
            )
            current = EvaluationBudgetReservation.objects.get(pk=source.pk)
            with self.assertRaises(BudgetUnavailable):
                verify_recorded_calls(current.run, current, list(current.calls.all()))
            report = budget_summary(EvaluationBudget.objects.get())
            self.assertEqual(report["state"], "consistent")
            self.assertEqual(report["allocated"], dict(calls=2, input_tokens=140, output_tokens=20))
        finally:
            if links.model._meta.db_table in connection.introspection.table_names():
                links.all().delete()
                reservations.filter(closed_at=None).update(closed_at=timezone.now())
            MigrationExecutor(connection).migrate(latest)
