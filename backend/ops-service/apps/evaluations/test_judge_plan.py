from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase
from govbiz_evaluation_contracts.execution_spec import profile

from .budget import BudgetUnavailable, operation_plan


class JudgeOperationPlanTests(SimpleTestCase):
    def setUp(self):
        self.release = {
            "datasets": {"fixture": {"case_ids": ["one", "two"]}},
            "evaluation": {"scope": "fixed-answer-context-only"},
            "generation": {},
            "quality_policy": {},
            "pipeline": {},
        }
        self.config = {
            "model": "test-model",
            "max_model_calls": 10,
            "max_input_tokens": 32768,
            "max_output_tokens": 2000,
            "faithfulness_enabled": True,
            "faithfulness_version": "4.3.7",
            "answer_relevancy_enabled": True,
            "answer_relevancy_version": "4.3.7",
        }

    def test_judge_plan_is_paid_only_and_preserves_order(self):
        spec = profile(self.release, "fixture", "judge", self.config)
        run = SimpleNamespace(execution_spec=spec, execution_mode="judge", live_config=self.config)
        plan = operation_plan(run)
        self.assertEqual(len(plan), 10)
        self.assertEqual(
            [row["id"] for row in plan],
            [
                "faithfulness:one:truths",
                "faithfulness:one:claims",
                "faithfulness:one:verdicts",
                "faithfulness:two:truths",
                "faithfulness:two:claims",
                "faithfulness:two:verdicts",
                "answer_relevancy:one:statements",
                "answer_relevancy:one:verdicts",
                "answer_relevancy:two:statements",
                "answer_relevancy:two:verdicts",
            ],
        )
        self.assertIsNone(spec["generation"])
        self.assertTrue(all(row["kind"] != "answer" for row in plan))

    def test_missing_or_changed_judgement_is_rejected(self):
        spec = profile(self.release, "fixture", "judge", self.config)
        spec["model_operations"][0]["model"] = "other"
        with self.assertRaises(BudgetUnavailable):
            operation_plan(
                SimpleNamespace(
                    execution_spec=spec, execution_mode="judge", live_config=self.config
                )
            )
        incomplete = {**self.config, "answer_relevancy_enabled": False}
        spec = profile(self.release, "fixture", "judge", incomplete)
        with self.assertRaises(BudgetUnavailable):
            operation_plan(
                SimpleNamespace(execution_spec=spec, execution_mode="judge", live_config=incomplete)
            )


class JudgeRecoveryLabelTests(SimpleTestCase):
    def test_paid_judgement_is_not_labeled_as_free_recovery(self):
        from .recovery import recovery_state
        from .services import ResultsUnavailable

        child = SimpleNamespace(
            id=uuid4(),
            status="COMPLETED",
            execution_mode="judge",
            recovery_config={"kind": "saved-answer-judgement"},
            get_status_display=lambda: "완료",
        )
        source = SimpleNamespace(
            id=uuid4(),
            execution_mode="live",
            status="FAILED",
            error_code="",
            execution_spec={"evaluation_scope": "fixed-answer-context-only"},
            comparison={},
            recoveries=SimpleNamespace(all=lambda: [child]),
        )
        with (
            patch("apps.evaluations.recovery.recovery_config", side_effect=ResultsUnavailable),
            patch(
                "apps.evaluations.recovery.read_release",
                return_value={"evaluation": {"version": "a" * 64}},
            ),
            patch("apps.evaluations.recovery.read_artifact", side_effect=ResultsUnavailable),
        ):
            result = recovery_state(source)
        self.assertEqual(result["attempts"][0]["recovery_kind"], "judge")
