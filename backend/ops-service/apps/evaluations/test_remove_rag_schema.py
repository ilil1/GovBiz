from importlib import import_module
from types import SimpleNamespace
from unittest.mock import MagicMock

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TransactionTestCase


class EmptyRagSchemaGuardTests(SimpleTestCase):
    def test_every_retired_table_and_reference_blocks_removal(self):
        module = import_module("apps.evaluations.migrations.0038_remove_empty_rag_schema")
        names = ("RagCaseReview", "RagReferenceReview", "ManagedRagPlan")
        for blocked in (*names, "baseline", "current_change", "previous_change"):
            with self.subTest(blocked=blocked):
                models = {
                    name: MagicMock()
                    for name in (
                        *names,
                        "EvaluationBaseline",
                        "EvaluationBaselineChange",
                    )
                }
                for name in names:
                    models[name].objects.using.return_value.exists.return_value = name == blocked
                models[
                    "EvaluationBaseline"
                ].objects.using.return_value.filter.return_value.exists.return_value = (
                    blocked == "baseline"
                )
                filters = models["EvaluationBaselineChange"].objects.using.return_value.filter
                filters.side_effect = lambda blocked=blocked, **kwargs: SimpleNamespace(
                    exists=lambda: (
                        blocked
                        == (
                            "previous_change"
                            if "previous_rag_assessment__isnull" in kwargs
                            else "current_change"
                        )
                    )
                )
                apps = SimpleNamespace(get_model=lambda _, name, models=models: models[name])
                editor = SimpleNamespace(connection=SimpleNamespace(alias="default"))
                with self.assertRaises(RuntimeError):
                    module.require_empty_rag_schema(apps, editor)


class EmptyRagSchemaMigrationTests(TransactionTestCase):
    migrate_from = (("evaluations", "0037_evaluation_preserved_usage"),)
    migrate_to = (("evaluations", "0038_remove_empty_rag_schema"),)

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        self.old_apps = executor.loader.project_state(self.migrate_from).apps

    def tearDown(self):
        self.old_apps.get_model("evaluations", "RagCaseReview").objects.all().delete()
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_guard_preserves_nonempty_rows_then_empty_migration_preserves_fixed_usage(
        self,
    ):
        user = get_user_model().objects.create_user("schema-check")
        runs = self.old_apps.get_model("evaluations", "EvaluationRun")
        run = runs.objects.create(requested_by_id=user.pk, dataset_id="fixed-test")
        budget = self.old_apps.get_model("evaluations", "EvaluationBudget").objects.create()
        usage = self.old_apps.get_model("evaluations", "EvaluationPreservedUsage").objects.create(
            budget_id=budget.pk,
            usage_date="2026-12-06",
            calls=1,
            input_tokens=2,
            output_tokens=3,
        )
        reviews = self.old_apps.get_model("evaluations", "RagCaseReview")
        reviews.objects.create(
            run_id=run.pk,
            case_id="C1",
            version=1,
            retrieval_decision="SUITABLE",
            answer_decision="SUITABLE",
            citation_decision="SUITABLE",
            comment="x",
            material_sha256="a" * 64,
            fixture_sha256="b" * 64,
            candidate_capture_sha256="c" * 64,
            reference_capture_sha256="d" * 64,
            execution_spec_sha256="e" * 64,
            rubric_version="old",
            reviewed_by_id=user.pk,
        )
        with self.assertRaisesRegex(RuntimeError, "Remove RAG evaluation data"):
            MigrationExecutor(connection).migrate(self.migrate_to)
        self.assertEqual(reviews.objects.count(), 1)
        self.assertTrue(runs.objects.filter(pk=run.pk).exists())
        reviews.objects.all().delete()
        MigrationExecutor(connection).migrate(self.migrate_to)
        state = MigrationExecutor(connection).loader.project_state(self.migrate_to).apps
        self.assertTrue(
            state.get_model("evaluations", "EvaluationRun").objects.filter(pk=run.pk).exists()
        )
        self.assertEqual(
            state.get_model("evaluations", "EvaluationPreservedUsage")
            .objects.get(pk=usage.pk)
            .calls,
            1,
        )
        MigrationExecutor(connection).migrate(self.migrate_from)
        self.assertFalse(self.old_apps.get_model("evaluations", "RagCaseReview").objects.exists())
        self.assertTrue(
            self.old_apps.get_model("evaluations", "EvaluationPreservedUsage")
            .objects.filter(pk=usage.pk)
            .exists()
        )
