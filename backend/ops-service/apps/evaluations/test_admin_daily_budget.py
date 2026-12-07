"""Retired daily budget writes and preserved historical policy records."""

from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from .models import EvaluationBudget, EvaluationDailyBudget, EvaluationDailyBudgetChange

URL = "/api/v1/ops/budget/daily-limits"


class RetiredDailyBudgetTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("core:81")
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.budget = EvaluationBudget.objects.create(
            call_limit=100, input_token_limit=10000000, output_token_limit=1000000
        )
        self.policy = EvaluationDailyBudget.objects.create(
            budget=self.budget,
            enabled=True,
            call_limit=12,
            input_token_limit=400000,
            output_token_limit=24000,
        )
        self.snapshot = {
            "enabled": True,
            "limits": {
                "calls": 12,
                "input_tokens": 400000,
                "output_tokens": 24000,
            },
        }
        self.change = EvaluationDailyBudgetChange.objects.create(
            policy=self.policy,
            request_id=uuid4(),
            actor="CLI operator",
            reason="이전 운영 이력",
            previous=None,
            policy_snapshot=self.snapshot,
        )

    def test_retired_endpoint_does_not_change_existing_policy_or_history(self):
        body = {"request_id": str(uuid4()), "disable": True, "reason": "변경"}
        for _ in range(2):
            response = self.client.post(URL, body, format="json")
            self.assertEqual(response.status_code, 410)
            self.assertEqual(response.json()["code"], "DAILY_BUDGET_RETIRED")
            self.assertIn("no-store", response["Cache-Control"])
        self.policy.refresh_from_db()
        self.budget.refresh_from_db()
        self.assertTrue(self.policy.enabled)
        self.assertEqual(self.policy.call_limit, 12)
        self.assertEqual(self.budget.call_limit, 100)
        self.assertEqual(EvaluationDailyBudgetChange.objects.count(), 1)
        daily = self.client.get("/api/v1/ops/budget").json()["daily"]
        self.assertEqual(daily["state"], "disabled")
        self.assertEqual(daily["limits"]["calls"], 12)
        self.assertEqual(daily["recent_changes"][0]["reason"], "이전 운영 이력")

    def test_retired_endpoint_still_requires_admin_and_csrf(self):
        client = APIClient(enforce_csrf_checks=True)
        body = {"request_id": str(uuid4())}
        self.assertEqual(client.post(URL, body, format="json").status_code, 401)
        client.cookies["govbiz_session"] = "test-admin-session"
        with patch("apps.evaluations.authentication.read_core_admin", side_effect=PermissionDenied):
            self.assertEqual(client.post(URL, body, format="json").status_code, 403)
        with patch(
            "apps.evaluations.authentication.read_core_admin",
            return_value={"accountId": 81, "email": "admin@example.test", "role": "ADMIN"},
        ):
            self.assertEqual(client.post(URL, body, format="json").status_code, 403)
            token = client.get("/api/v1/ops/session").json()["csrf_token"]
            self.assertEqual(
                client.post(
                    URL,
                    body,
                    format="json",
                    HTTP_X_CSRFTOKEN=token,
                    HTTP_ORIGIN="https://untrusted.example",
                ).status_code,
                403,
            )
            self.assertEqual(
                client.post(URL, body, format="json", HTTP_X_CSRFTOKEN=token).status_code,
                410,
            )
        self.assertEqual(EvaluationDailyBudgetChange.objects.count(), 1)

    def test_retired_endpoint_rejects_other_methods(self):
        self.assertEqual(self.client.get(URL).status_code, 405)
        self.assertEqual(self.client.delete(URL).status_code, 405)

    def test_retired_cli_cannot_change_policy_or_history(self):
        with self.assertRaisesMessage(CommandError, "하루 평가 한도는 더 이상 사용하지 않습니다"):
            call_command(
                "set_daily_evaluation_budget",
                actor="operator",
                reason="정리",
                request_id=str(uuid4()),
                disable=True,
            )
        self.policy.refresh_from_db()
        self.assertTrue(self.policy.enabled)
        self.assertEqual(EvaluationDailyBudgetChange.objects.count(), 1)

    def test_historical_attribution_constraint_remains_enforced(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            EvaluationDailyBudgetChange.objects.filter(pk=self.change.pk).update(
                source="CORE_ADMIN", expected_revision="a" * 64
            )


class AdminDailyMigrationTests(TransactionTestCase):
    def test_existing_cli_policy_and_history_keep_their_provenance(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        old = [("evaluations", "0026_daily_evaluation_budget")]
        executor.migrate(old)
        try:
            apps = executor.loader.project_state(old).apps
            budget = apps.get_model("evaluations", "EvaluationBudget").objects.create(
                call_limit=10, input_token_limit=1000, output_token_limit=100
            )
            policy = apps.get_model("evaluations", "EvaluationDailyBudget").objects.create(
                budget=budget,
                enabled=True,
                call_limit=3,
                input_token_limit=300,
                output_token_limit=30,
            )
            snapshot = {
                "enabled": True,
                "limits": {"calls": 3, "input_tokens": 300, "output_tokens": 30},
            }
            request_id = uuid4()
            apps.get_model("evaluations", "EvaluationDailyBudgetChange").objects.create(
                policy=policy,
                request_id=request_id,
                actor="한글 CLI 담당자",
                reason="기존 운영 이력",
                previous=None,
                policy_snapshot=snapshot,
            )
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(latest)
        change = EvaluationDailyBudgetChange.objects.get(request_id=request_id)
        self.assertEqual(change.source, "CLI")
        self.assertIsNone(change.authenticated_actor_id)
        self.assertIsNone(change.expected_revision)
        self.assertEqual(change.actor, "한글 CLI 담당자")
        self.assertEqual(change.policy_snapshot, snapshot)
        self.assertTrue(EvaluationDailyBudget.objects.get().enabled)
