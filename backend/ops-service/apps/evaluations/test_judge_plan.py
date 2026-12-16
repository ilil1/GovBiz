from types import SimpleNamespace

from django.test import SimpleTestCase

from .budget import BudgetUnavailable, operation_plan, verify_recorded_calls


class JudgeOperationPlanTests(SimpleTestCase):
    def setUp(self):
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

    def historical_spec(self, config):
        return {
            "dataset": {"case_ids": ["one", "two"]},
            "evaluation_scope": "fixed-answer-context-only",
            "execution_mode": "judge",
            "live_config": config,
            "generation": None,
            "model_operations": [
                {
                    "kind": kind,
                    "case_id": case,
                    "id": f"{kind}:{case}:{stage}",
                    "model": "test-model",
                    "max_input_tokens": 32768,
                    "max_output_tokens": 2000,
                }
                for kind, stages in [
                    ("faithfulness", ("truths", "claims", "verdicts")),
                    ("answer_relevancy", ("statements", "verdicts")),
                ]
                for case in ("one", "two")
                for stage in stages
            ],
        }

    def test_judge_history_preserves_order_but_cannot_authorize_new_calls(self):
        spec = self.historical_spec(self.config)
        run = SimpleNamespace(execution_spec=spec, execution_mode="judge", live_config=self.config)
        with self.assertRaises(BudgetUnavailable):
            operation_plan(run)
        plan = verify_recorded_calls(run, SimpleNamespace(max_calls=10), [])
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
        spec = self.historical_spec(self.config)
        spec["model_operations"][0]["model"] = "other"
        with self.assertRaises(BudgetUnavailable):
            verify_recorded_calls(
                SimpleNamespace(
                    execution_spec=spec, execution_mode="judge", live_config=self.config
                ),
                SimpleNamespace(max_calls=10),
                [],
            )
        incomplete = {**self.config, "answer_relevancy_enabled": False}
        spec = self.historical_spec(incomplete)
        with self.assertRaises(BudgetUnavailable):
            verify_recorded_calls(
                SimpleNamespace(
                    execution_spec=spec, execution_mode="judge", live_config=incomplete
                ),
                SimpleNamespace(max_calls=10),
                [],
            )
