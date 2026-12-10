from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from .budget import reserve
from .models import EvaluationBudget, EvaluationRun

TOKEN = "offline-budget-token-not-used-for-real-requests"
USAGE = {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150}


class FaithfulnessBudgetRequestTests(SimpleTestCase):
    def test_budget_request_accepts_only_valid_approved_operation_identifiers(self):
        from .budget_views import BudgetRequest

        identity = {"worker_id": uuid4(), "flow_id": uuid4(), "spec_hash": "a" * 64}
        allowed = [
            "answer:Q01",
            "document_embedding:doc1",
            "query_embedding:Q01",
            "faithfulness:Q01:truths",
            "faithfulness:Q01:claims",
            "faithfulness:Q01:verdicts",
            f"faithfulness:{'A' * 100}:truths",
            "faithfulness:case:with:colon:verdicts",
            "answer_relevancy:Q01:statements",
            "answer_relevancy:Q01:verdicts",
            "answer_relevancy:case:with:colon:verdicts",
            f"answer_relevancy:{'A' * 100}:statements",
        ]
        rejected = [
            "faithfulness:Q01",
            "faithfulness:Q01:reason",
            "faithfulness::truths",
            "faithfulness:Q01:truths\n",
            "faithfulness: Q01:truths",
            f"faithfulness:{'A' * 101}:claims",
            "unapproved:Q01",
            "answer_relevancy:Q01:claims",
            "answer_relevancy:Q01:reason",
            "answer_relevancy::statements",
            "answer_relevancy:Q01:statements\n",
            f"answer_relevancy:{'A' * 101}:statements",
        ]
        for value in allowed:
            with self.subTest(operation_id=value):
                self.assertTrue(BudgetRequest(data={**identity, "operation_id": value}).is_valid())
        for value in rejected:
            with self.subTest(operation_id=value):
                self.assertFalse(BudgetRequest(data={**identity, "operation_id": value}).is_valid())


@override_settings(LLMOPS_LIVE_ENABLED=True, LLMOPS_BUDGET_TOKEN=TOKEN)
class FaithfulnessBudgetWorkerHTTPTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("faithfulness-budget-operator")
        self.budget = EvaluationBudget.objects.create(call_limit=4, output_token_limit=8000)
        self.run = EvaluationRun.objects.create(
            requested_by=self.user,
            dataset_id="faithfulness-test",
            execution_mode="live",
            live_config={},
            prefect_flow_run_id=uuid4(),
            execution_spec={"approved": True},
            execution_spec_sha256="a" * 64,
        )
        self.worker = uuid4()

    def test_faithfulness_budget_authorize_and_settle_through_worker_http_api(self):
        from govbiz_evaluation_contracts.execution_spec import profile

        config = {
            "model": "gpt-6-luna",
            "max_model_calls": 4,
            "max_input_tokens": 32768,
            "max_output_tokens": 2000,
            "faithfulness_enabled": True,
            "faithfulness_version": "4.3.7",
        }
        release = {
            "datasets": {"data": {"case_ids": ["Q01"]}},
            "evaluation": {"scope": "fixed-answer-context-only"},
            "generation": {},
            "quality_policy": {},
            "pipeline": {},
        }
        self.run.live_config = config
        self.run.execution_spec = profile(release, "data", "live", config)
        self.run.save(update_fields=["live_config", "execution_spec"])
        self.budget.call_limit = 4
        self.budget.input_token_limit = 4 * 32768
        self.budget.output_token_limit = 4 * 2000
        self.budget.save()
        reserve(self.run)
        client = APIClient()
        identity = {
            "worker_id": str(self.worker),
            "flow_id": str(self.run.prefect_flow_run_id),
            "spec_hash": self.run.execution_spec_sha256,
        }
        path = f"/internal/llmops/evaluations/{self.run.pk}/budget/"

        def post(action, fields):
            return client.post(
                path + action,
                {**identity, **fields},
                format="json",
                HTTP_AUTHORIZATION="Bearer " + TOKEN,
            )

        self.assertEqual(post("claim", {}).status_code, 200)
        operations = self.run.execution_spec["model_operations"]
        for index, operation in enumerate(operations):
            authorized = post(
                "authorize",
                {
                    "sequence": index,
                    "operation_id": operation["id"],
                    "model": config["model"],
                    "max_output_tokens": 2000,
                    "input_token_count": 100,
                },
            )
            self.assertEqual(authorized.status_code, 200, authorized.data)
            settled = post(
                "settle", {"sequence": index, "operation_id": operation["id"], "usage": USAGE}
            )
            self.assertEqual(settled.status_code, 200, settled.data)
        self.assertEqual(
            list(
                self.run.budget_reservation.calls.order_by("sequence").values_list(
                    "operation_id", flat=True
                )
            ),
            [item["id"] for item in operations],
        )

    def test_relevancy_calls_authorize_and_settle_through_worker_http_api(self):
        from govbiz_evaluation_contracts.execution_spec import profile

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
        release = {
            "datasets": {"data": {"case_ids": ["Q01"]}},
            "evaluation": {"scope": "fixed-answer-context-only"},
            "generation": {},
            "quality_policy": {},
            "pipeline": {},
        }
        self.run.live_config = config
        self.run.execution_spec = profile(release, "data", "live", config)
        self.run.save(update_fields=["live_config", "execution_spec"])
        self.budget.call_limit = 6
        self.budget.input_token_limit = 6 * 32768
        self.budget.output_token_limit = 6 * 2000
        self.budget.save()
        reserve(self.run)
        client = APIClient()
        identity = {
            "worker_id": str(self.worker),
            "flow_id": str(self.run.prefect_flow_run_id),
            "spec_hash": self.run.execution_spec_sha256,
        }
        path = f"/internal/llmops/evaluations/{self.run.pk}/budget/"

        def post(action, fields, token=TOKEN):
            return client.post(
                path + action,
                {**identity, **fields},
                format="json",
                HTTP_AUTHORIZATION="Bearer " + token,
            )

        self.assertEqual(post("claim", {}, token="invalid").status_code, 403)
        self.assertEqual(post("claim", {}).status_code, 200)
        invalid = post("authorize", {"sequence": 0, "operation_id": "answer_relevancy:Q01:claims"})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(self.run.budget_reservation.calls.count(), 0)

        operations = self.run.execution_spec["model_operations"]
        self.assertEqual(
            [item["id"] for item in operations[-2:]],
            ["answer_relevancy:Q01:statements", "answer_relevancy:Q01:verdicts"],
        )
        for index, operation in enumerate(operations):
            fields = {
                "sequence": index,
                "operation_id": operation["id"],
                "model": config["model"],
                "max_output_tokens": 2000,
                "input_token_count": 100,
            }
            if index == 4:
                unapproved = post("authorize", {**fields, "operation_id": operations[5]["id"]})
                self.assertEqual(unapproved.status_code, 409)
                self.assertEqual(self.run.budget_reservation.calls.count(), 4)
            authorized = post("authorize", fields)
            self.assertEqual(authorized.status_code, 200, authorized.data)
            settled = post(
                "settle", {"sequence": index, "operation_id": operation["id"], "usage": USAGE}
            )
            self.assertEqual(settled.status_code, 200, settled.data)
        self.assertEqual(
            list(
                self.run.budget_reservation.calls.order_by("sequence").values_list(
                    "operation_id", flat=True
                )
            ),
            [item["id"] for item in operations],
        )
