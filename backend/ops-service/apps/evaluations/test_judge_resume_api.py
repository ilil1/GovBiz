from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from . import views
from .services import RequestConflict


class JudgeResumeApiTests(SimpleTestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = SimpleNamespace(is_authenticated=True, pk=1)
        self.source = SimpleNamespace(pk=uuid4())
        self.request_id = uuid4()
        self.body = {
            "request_id": str(self.request_id),
            "approval_sha256": "a" * 64,
            "confirm_paid_run": True,
        }

    def request(self, body):
        request = self.factory.post("/", body, format="json")
        force_authenticate(request, user=self.user)
        return request

    def test_paid_approval_is_passed_with_exact_preview_digest(self):
        run = SimpleNamespace(prefect_flow_run_id=uuid4(), cancel_requested_at=None)
        with (
            patch.object(views, "get_object_or_404", return_value=self.source),
            patch.object(views, "submit_judge_resume", return_value=(run, True)) as submit,
            patch.object(views, "run_data", return_value={"id": str(self.request_id)}),
        ):
            response = views.api_judge_resume(self.request(self.body), self.source.pk)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(submit.call_args.kwargs["approval_sha256"], "a" * 64)
        self.assertIs(submit.call_args.kwargs["confirm_paid_run"], True)
        self.assertEqual(submit.call_args.kwargs["request_id"], self.request_id)

    def test_missing_or_invalid_approval_is_rejected_before_admission(self):
        for body in (
            {"request_id": str(self.request_id), "confirm_paid_run": True},
            {**self.body, "approval_sha256": "not-a-hash"},
        ):
            with (
                self.subTest(body=body),
                patch.object(views, "get_object_or_404", return_value=self.source),
                patch.object(views, "submit_judge_resume") as submit,
            ):
                response = views.api_judge_resume(self.request(body), self.source.pk)
                self.assertEqual(response.status_code, 400)
                submit.assert_not_called()

    def test_changed_approval_returns_conflict(self):
        with (
            patch.object(views, "get_object_or_404", return_value=self.source),
            patch.object(views, "submit_judge_resume", side_effect=RequestConflict),
        ):
            response = views.api_judge_resume(self.request(self.body), self.source.pk)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["code"], "JUDGE_RESUME_CONFLICT")
