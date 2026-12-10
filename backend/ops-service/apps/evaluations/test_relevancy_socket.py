"""실제 BudgetClient·로컬 HTTP·격리 DB 사이의 승인과 정산 계약을 확인한다."""

import asyncio
import importlib.util
import os
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import LiveServerTestCase, override_settings
from govbiz_evaluation_contracts.execution_spec import profile

from .budget import reserve
from .models import EvaluationBudget, EvaluationRun

# Ops image tests mount the real runner client as a test-only input. A checkout
# can read the same file directly without installing the evaluation package.
_runner_source = Path(
    os.environ.get(
        "OPS_TEST_BUDGET_CLIENT_PATH",
        settings.BASE_DIR.parent.parent
        / "pipelines/evals/support_program_evidence/integrations/budget_client.py",
    )
)
if not _runner_source.is_absolute() or not _runner_source.is_file():
    raise RuntimeError("Actual runner BudgetClient source is required for socket tests")
_runner_spec = importlib.util.spec_from_file_location("socket_budget_client", _runner_source)
_runner = importlib.util.module_from_spec(_runner_spec)
_runner_spec.loader.exec_module(_runner)
BudgetClient = _runner.BudgetClient
BudgetUnavailable = _runner.BudgetUnavailable

TOKEN = "offline-live-budget-token-not-used-for-real-requests"
USAGE = {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150}


@override_settings(
    LLMOPS_LIVE_ENABLED=True,
    LLMOPS_BUDGET_TOKEN=TOKEN,
    STATIC_URL="/static/",
    MEDIA_URL="/media/",
)
class RelevancyBudgetClientSocketTests(LiveServerTestCase):
    def test_runner_client_authorizes_and_settles_each_approved_operation(self):
        user = get_user_model().objects.create_user("offline-socket-operator")
        budget = EvaluationBudget.objects.create(
            call_limit=6, input_token_limit=6 * 32768, output_token_limit=6 * 2000
        )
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
        spec = profile(release, "data", "live", config)
        run = EvaluationRun.objects.create(
            requested_by=user,
            dataset_id="offline-socket-data",
            execution_mode="live",
            live_config=config,
            prefect_flow_run_id=uuid4(),
            execution_spec=spec,
            execution_spec_sha256="a" * 64,
        )
        with transaction.atomic():
            reserve(run)
        with patch.dict(
            os.environ,
            {"LLMOPS_OPS_API_URL": self.live_server_url, "LLMOPS_BUDGET_TOKEN": TOKEN},
        ):
            client = BudgetClient(
                str(run.pk), str(run.prefect_flow_run_id), run.execution_spec_sha256
            )
            client.claim()
            operations = spec["model_operations"]
            self.assertEqual(
                [item["id"] for item in operations[-2:]],
                ["answer_relevancy:Q01:statements", "answer_relevancy:Q01:verdicts"],
            )
            for sequence, operation in enumerate(operations):
                if sequence == 4:
                    with self.assertRaises(BudgetUnavailable):
                        asyncio.run(
                            client.authorize(
                                sequence,
                                config["model"],
                                2000,
                                operation_id="answer_relevancy:Q01:claims",
                                input_token_count=100,
                            )
                        )
                asyncio.run(
                    client.authorize(
                        sequence,
                        config["model"],
                        2000,
                        operation_id=operation["id"],
                        input_token_count=100,
                    )
                )
                asyncio.run(client.settle(sequence, USAGE, operation_id=operation["id"]))
            client.close()
        reservation = run.budget_reservation
        reservation.refresh_from_db()
        calls = list(reservation.calls.order_by("sequence"))
        self.assertIsNotNone(reservation.closed_at)
        self.assertEqual([call.operation_id for call in calls], [item["id"] for item in operations])
        self.assertTrue(all(call.settled_at is not None for call in calls))
        self.assertEqual([call.input_tokens for call in calls], [100] * 6)
        self.assertEqual([call.output_tokens for call in calls], [50] * 6)
        budget.refresh_from_db()
        self.assertEqual(budget.allocated_calls, 6)
        self.assertEqual(budget.allocated_input_tokens, 600)
        self.assertEqual(budget.allocated_output_tokens, 300)
