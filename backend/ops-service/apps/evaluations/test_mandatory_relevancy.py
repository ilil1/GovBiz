"""새 질문 관련성 판정의 비용과 기존 승인 보존을 확인한다."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase
from govbiz_evaluation_contracts.catalog import LEGACY_DATASET_ID, live_config
from govbiz_evaluation_contracts.execution_spec import profile

from .budget import BudgetUnavailable, operation_plan
from .schedules import ScheduleBlocked, required_capacity
from .services import submit_run


class MandatoryRelevancyTests(SimpleTestCase):
    def test_catalog_preserves_older_approval_and_pins_new_extra_calls(self):
        legacy = live_config(LEGACY_DATASET_ID, faithfulness_enabled=True)
        current = live_config(
            LEGACY_DATASET_ID, faithfulness_enabled=True, answer_relevancy_enabled=True
        )
        self.assertNotIn("answer_relevancy_enabled", legacy)
        self.assertEqual(legacy["max_model_calls"] // 4, current["max_model_calls"] // 6)
        self.assertIs(current["answer_relevancy_enabled"], True)
        self.assertEqual(current["answer_relevancy_version"], "4.3.7")
        with self.assertRaises(ValueError):
            live_config(LEGACY_DATASET_ID, answer_relevancy_enabled="true")

    def test_operation_plan_includes_both_judges_and_rejects_tampering(self):
        release = {
            "datasets": {"data": {"case_ids": ["one"]}},
            "evaluation": {"scope": "fixed-answer-context-only"},
            "generation": {},
            "quality_policy": {},
            "pipeline": {},
        }
        config = {
            "model": "gpt-6-luna",
            "max_model_calls": 6,
            "max_input_tokens": 32768,
            "max_output_tokens": 2000,
            "faithfulness_enabled": True,
            "faithfulness_version": "4.3.7",
            "answer_relevancy_enabled": True,
            "answer_relevancy_version": "4.3.7",
        }
        spec = profile(release, "data", "live", config)
        run = SimpleNamespace(execution_mode="live", execution_spec=spec, live_config=config)
        plan = operation_plan(run)
        self.assertEqual(
            [entry["id"] for entry in plan],
            [
                "answer:one",
                "faithfulness:one:truths",
                "faithfulness:one:claims",
                "faithfulness:one:verdicts",
                "answer_relevancy:one:statements",
                "answer_relevancy:one:verdicts",
            ],
        )
        self.assertEqual(sum(item["max_input_tokens"] for item in plan), 196608)
        self.assertEqual(sum(item["max_output_tokens"] for item in plan), 12000)
        tampered = deepcopy(spec)
        tampered["model_operations"].pop()
        with self.assertRaises(BudgetUnavailable):
            operation_plan(
                SimpleNamespace(execution_mode="live", execution_spec=tampered, live_config=config)
            )
        bad_config = {**config, "answer_relevancy_version": "wrong"}
        bad_spec = profile(release, "data", "live", bad_config)
        with self.assertRaises(BudgetUnavailable):
            operation_plan(
                SimpleNamespace(
                    execution_mode="live", execution_spec=bad_spec, live_config=bad_config
                )
            )

    @patch("apps.evaluations.services.EvaluationRun.objects.filter")
    def test_new_run_cannot_omit_relevancy(self, query):
        query.return_value.first.return_value = None
        with self.assertRaisesMessage(ValueError, "질문 관련성"):
            submit_run(
                SimpleNamespace(pk=1),
                uuid4(),
                "dataset",
                execution_mode="live",
                live_config={"model": "gpt-6-luna", "faithfulness_enabled": True},
                confirm_paid_run=True,
            )

    @patch("apps.evaluations.services.dispatch_run")
    @patch("apps.evaluations.services.EvaluationRun.objects.filter")
    def test_existing_legacy_request_can_be_retried_without_new_costs(self, query, dispatch):
        request_id = uuid4()
        config = {"model": "gpt-6-luna", "faithfulness_enabled": True}
        existing = SimpleNamespace(
            experiment_id=None,
            requested_by_id=1,
            dataset_id="dataset",
            candidate_capture_id="candidate",
            reference_capture_id="reference",
            execution_mode="live",
            live_config=config,
            baseline_version=None,
            execution_spec={"profile_sha256": "saved-profile"},
        )
        query.return_value.first.return_value = existing
        dispatch.return_value = existing
        result, created = submit_run(
            SimpleNamespace(pk=1),
            request_id,
            "dataset",
            "candidate",
            "reference",
            execution_mode="live",
            live_config=config,
            execution_profile="saved-profile",
        )
        self.assertIs(result, existing)
        self.assertFalse(created)

    def test_existing_schedule_cannot_silently_increase_cost(self):
        with self.assertRaises(ScheduleBlocked) as error:
            required_capacity({"live_config": {"faithfulness_enabled": True}})
        self.assertEqual(error.exception.code, "EXECUTION_PROFILE_CHANGED")
