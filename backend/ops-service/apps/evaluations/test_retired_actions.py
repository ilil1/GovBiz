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

    def test_retired_modes_are_rejected_before_dispatch_or_budget_reservation(self):
        from .services import submit_run

        for mode in ("judge", "recovery"):
            with self.subTest(mode=mode), self.assertRaisesMessage(ValueError, "평가 실행 방식"):
                submit_run(None, uuid4(), "retired", execution_mode=mode)
