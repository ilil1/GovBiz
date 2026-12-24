"""신규 유료 평가만 필수 판정으로 제한하고 기존 요청의 재조회를 보존한다."""

from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase

from .schedules import ScheduleBlocked, required_capacity
from .services import submit_run


class MandatoryFaithfulnessTests(SimpleTestCase):
    @patch("apps.evaluations.services.EvaluationRun.objects.filter")
    def test_new_live_run_without_faithfulness_is_rejected(self, query):
        query.return_value.first.return_value = None
        with self.assertRaisesMessage(ValueError, "근거 충실도"):
            submit_run(
                SimpleNamespace(pk=1),
                uuid4(),
                "dataset",
                execution_mode="live",
                live_config={"model": "gpt-6-luna"},
                confirm_paid_run=True,
            )

    @patch("apps.evaluations.services.dispatch_run")
    @patch("apps.evaluations.services.EvaluationRun.objects.filter")
    def test_existing_legacy_request_remains_idempotently_retrievable(self, query, dispatch):
        request_id = uuid4()
        config = {"model": "gpt-6-luna"}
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

    def test_unapproved_legacy_schedule_is_blocked_not_expanded(self):
        with self.assertRaises(ScheduleBlocked) as error:
            required_capacity({"live_config": {"model": "gpt-6-luna"}})
        self.assertEqual(error.exception.code, "EXECUTION_PROFILE_CHANGED")
