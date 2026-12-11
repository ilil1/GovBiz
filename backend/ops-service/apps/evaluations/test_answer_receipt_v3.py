import hashlib
import hmac
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import TransactionTestCase, override_settings
from govbiz_evaluation_contracts.execution_spec import profile

from .budget import reserve, worker_action
from .execution_spec import digest
from .models import EvaluationBudget, EvaluationRun, EvaluationUsageCorrection
from .test_budget import TOKEN, USAGE
from .test_usage_correction import _runner
from .usage_correction import CorrectionUnavailable, correct_usage


@override_settings(
    LLMOPS_LIVE_ENABLED=True, LLMOPS_BUDGET_TOKEN=TOKEN, LLMOPS_INCREMENTAL_BUDGET_ENABLED=False
)
class AnswerReceiptV3CorrectionTests(TransactionTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        override = override_settings(LLMOPS_RESULTS_DIR=root, LLMOPS_ARTIFACT_URL="")
        override.enable()
        self.addCleanup(override.disable)
        user = get_user_model().objects.create_user("v3-correction-operator")
        EvaluationBudget.objects.create(
            call_limit=6, input_token_limit=6 * 32768, output_token_limit=6 * 2000
        )
        config = {
            "model": "test-only",
            "max_model_calls": 6,
            "max_input_tokens": 32768,
            "max_output_tokens": 2000,
            "faithfulness_enabled": True,
            "faithfulness_version": "4.3.7",
            "answer_relevancy_enabled": True,
            "answer_relevancy_version": "4.3.7",
        }
        release = {
            "datasets": {"data": {"case_ids": ["one"]}},
            "evaluation": {"scope": "fixed-answer-context-only"},
            "generation": {},
            "quality_policy": {},
            "pipeline": {},
        }
        spec = profile(release, "data", "live", config)
        self.run = EvaluationRun.objects.create(
            requested_by=user,
            dataset_id="fixture",
            execution_mode="live",
            status="RUNNING",
            prefect_flow_run_id=uuid4(),
            execution_spec=spec,
            execution_spec_sha256=digest(spec),
            live_config=config,
        )
        self.worker = uuid4()
        with transaction.atomic():
            reserve(self.run)
        self.action("claim")
        self.action(
            "authorize",
            sequence=0,
            model="test-only",
            operation_id="answer:one",
            input_token_count=100,
            max_output_tokens=2000,
        )
        directory = root / str(self.run.pk) / "capture"
        directory.mkdir(parents=True)
        with patch.dict(os.environ, {"LLMOPS_BUDGET_TOKEN": TOKEN}):
            runner = _runner.BudgetClient(
                str(self.run.pk), str(self.run.prefect_flow_run_id), self.run.execution_spec_sha256
            )
        runner.identity["worker_id"] = str(self.worker)
        runner.record_usage_receipt(
            directory,
            0,
            "test-only",
            2000,
            200,
            {
                "id": "resp_v3_test",
                "status": "completed",
                "usage": USAGE,
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": '{"answer":"테스트"}'}],
                    }
                ],
            },
            operation_id="answer:one",
            request_sha256="b" * 64,
        )
        self.path = directory / "usage-0.json"
        self.action("close")
        self.request = {
            "run_id": self.run.pk,
            "sequence": 0,
            "actor": "operator",
            "reason": "usage review",
            "request_id": uuid4(),
            "apply": True,
        }

    def action(self, action, **kwargs):
        return worker_action(
            self.run.pk,
            self.worker,
            self.run.prefect_flow_run_id,
            self.run.execution_spec_sha256,
            action,
            **kwargs,
        )

    def test_signed_answer_v3_can_reconcile_and_preserves_evidence(self):
        raw = self.path.read_bytes()
        result = correct_usage(**self.request, evidence_sha256=hashlib.sha256(raw).hexdigest())
        self.assertTrue(result["applied"])
        self.assertEqual(EvaluationUsageCorrection.objects.get().evidence_raw.encode(), raw)
        self.assertIsNone(self.run.budget_reservation.calls.get().settled_at)

    def test_valid_signature_on_wrong_operation_does_not_reconcile(self):
        payload = json.loads(self.path.read_bytes())["payload"]
        payload["operation_id"] = "answer:other"
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        signature = hmac.new(
            TOKEN.encode(), b"govbiz-budget-usage-v3\n" + canonical, hashlib.sha256
        ).hexdigest()
        raw = json.dumps({"payload": payload, "signature": signature}).encode()
        self.path.write_bytes(raw)
        with self.assertRaises(CorrectionUnavailable):
            correct_usage(**self.request, evidence_sha256=hashlib.sha256(raw).hexdigest())
        self.assertFalse(EvaluationUsageCorrection.objects.exists())
