"""The retired HTML route never exposes report bytes."""

from types import SimpleNamespace
from uuid import uuid4

from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from .views import evaluation_report


class RetiredReportApiTests(SimpleTestCase):
    def test_requires_authentication(self):
        request = APIRequestFactory().get("/report")
        self.assertEqual(evaluation_report(request, uuid4()).status_code, 401)

    def test_original_and_compact_are_gone(self):
        for query in ("", "?view=compact"):
            request = APIRequestFactory().get("/report" + query)
            force_authenticate(request, user=SimpleNamespace(is_authenticated=True))
            response = evaluation_report(request, uuid4())
            self.assertEqual(response.status_code, 410)
            self.assertEqual(response.content, b"")
            self.assertIn("no-store", response["Cache-Control"])
