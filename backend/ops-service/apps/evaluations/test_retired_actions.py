from uuid import uuid4

from django.test import SimpleTestCase
from django.urls import Resolver404, resolve


class RetiredEvaluationActionsTests(SimpleTestCase):
    def test_detail_remains_but_followup_routes_are_removed(self):
        path = f"/api/v1/ops/evaluations/{uuid4()}"
        urls = "apps.evaluations.urls"
        self.assertEqual(resolve(path, urlconf=urls).url_name, "api-evaluation-detail")
        for action in ("recover", "reassess", "judge-resume"):
            with self.subTest(action=action), self.assertRaises(Resolver404):
                resolve(f"{path}/{action}", urlconf=urls)
