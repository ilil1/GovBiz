from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIClient

from .schedules import required_capacity


def live_plan():
    config = {
        "model": "test-model",
        "max_model_calls": 6,
        "max_input_tokens": 32768,
        "max_output_tokens": 2000,
        "faithfulness_enabled": True,
        "faithfulness_version": "4.3.7",
        "answer_relevancy_enabled": True,
        "answer_relevancy_version": "4.3.7",
    }
    operations = []
    for kind, phases in (
        ("answer", [None]),
        ("faithfulness", ["truths", "claims", "verdicts"]),
        ("answer_relevancy", ["statements", "verdicts"]),
    ):
        for phase in phases:
            operation_id = f"{kind}:case-1" + (f":{phase}" if phase else "")
            operations.append(
                {
                    "id": operation_id,
                    "kind": kind,
                    "case_id": "case-1",
                    "model": "test-model",
                    "max_input_tokens": 32768,
                    "max_output_tokens": 2000,
                }
            )
    return config, {
        "evaluation_scope": "fixed-answer-context-only",
        "execution_mode": "live",
        "live_config": config,
        "dataset": {"case_ids": ["case-1"]},
        "model_operations": operations,
    }


@override_settings(ALLOWED_HOSTS=["testserver"])
class CapacityPreviewTests(SimpleTestCase):
    def test_live_readiness_validates_real_operation_plan_before_profile_comparison(self):
        config, spec = live_plan()
        client = APIClient()
        client.force_authenticate(get_user_model()(username="capacity-operator"))
        with (
            patch("apps.evaluations.runtime_views.get_dataset", return_value={}),
            patch(
                "apps.evaluations.runtime_views.evaluation_scope",
                return_value="fixed-answer-context-only",
            ),
            patch("apps.evaluations.runtime_views.live_config", return_value=config),
            patch("apps.evaluations.runtime_views.read_release", return_value={}),
            patch("apps.evaluations.runtime_views.profile", return_value=spec),
            patch("apps.evaluations.runtime_views.digest", return_value="b" * 64),
        ):
            response = client.get(
                "/api/v1/ops/evaluations/live-readiness",
                {"dataset_id": "dataset", "execution_profile": "a" * 64},
            )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["code"], "LIVE_PROFILE_CHANGED")

    def test_schedule_capacity_includes_generation_and_both_judges(self):
        config, spec = live_plan()
        request = {
            "dataset_id": "dataset",
            "reference_capture_id": "manual",
            "live_config": config,
            "execution_profile": "a" * 64,
        }
        with (
            patch("apps.evaluations.schedules.validate_execution"),
            patch("apps.evaluations.schedules.read_release", return_value={}),
            patch("apps.evaluations.schedules.profile", return_value=spec),
            patch("apps.evaluations.schedules.digest", return_value="a" * 64),
        ):
            capacity = required_capacity(request)
        self.assertEqual(capacity, {"calls": 6, "input_tokens": 196608, "output_tokens": 12000})
