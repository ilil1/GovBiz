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
from govbiz_evaluation_contracts.execution_spec import make_spec, verify_spec

from .budget import reserve, worker_action
from .budget_cleanup import cleanup_reservation
from .execution_spec import digest
from .judge_resume import judge_resume_preview, submit_judge_resume
from .models import (
    EvaluationArtifact,
    EvaluationArtifactWriter,
    EvaluationBudget,
    EvaluationBudgetCall,
    EvaluationJudgeResume,
    EvaluationRun,
)
from .test_budget import TOKEN, USAGE
from .test_usage_correction import _runner
from .usage_correction import correct_usage


@override_settings(
    LLMOPS_LIVE_ENABLED=True, LLMOPS_BUDGET_TOKEN=TOKEN, LLMOPS_INCREMENTAL_BUDGET_ENABLED=False
)
class JudgeResumeTests(TransactionTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        override = override_settings(LLMOPS_RESULTS_DIR=self.root, LLMOPS_ARTIFACT_URL="")
        override.enable()
        self.addCleanup(override.disable)
        self.user = get_user_model().objects.create_user("judge-resume-operator")
        self.budget = EvaluationBudget.objects.create(
            call_limit=12, input_token_limit=12 * 32768, output_token_limit=12 * 2000
        )
        self.config = {
            "model": "test-only",
            "max_model_calls": 6,
            "max_input_tokens": 32768,
            "max_output_tokens": 2000,
            "fixture_sha256": "a" * 64,
            "faithfulness_enabled": True,
            "faithfulness_version": "4.3.7",
            "answer_relevancy_enabled": True,
            "answer_relevancy_version": "4.3.7",
        }
        self.release = {
            "datasets": {
                "fixture": {
                    "case_ids": ["one"],
                    "fixture_sha256": "a" * 64,
                    "captures": {"cap": "d" * 64, "ref": "d" * 64},
                }
            },
            "evaluation": {
                "scope": "fixed-answer-context-only",
                "version": "e" * 64,
                "sha256": "e" * 64,
            },
            "generation": {
                "prompt_sha256": "b" * 64,
                "files": {"evaluation/support-program-evidence/evaluate.py": "c" * 64},
            },
            "quality_policy": {},
            "pipeline": {},
        }
        spec = make_spec(self.release, "fixture", "live", self.config, "cap", "ref")
        self.source = EvaluationRun.objects.create(
            requested_by=self.user,
            dataset_id="fixture",
            candidate_capture_id="cap",
            reference_capture_id="ref",
            execution_mode="live",
            status="RUNNING",
            prefect_flow_run_id=uuid4(),
            execution_spec=spec,
            execution_spec_sha256=digest(spec),
            live_config=self.config,
        )
        with transaction.atomic():
            reserve(self.source)
        self.worker = uuid4()
        self.action("claim")
        self.action(
            "authorize",
            sequence=0,
            model="test-only",
            operation_id="answer:one",
            input_token_count=100,
            max_output_tokens=2000,
        )
        directory = self.root / str(self.source.pk) / "capture"
        directory.mkdir(parents=True)
        with patch.dict(os.environ, {"LLMOPS_BUDGET_TOKEN": TOKEN}):
            runner = _runner.BudgetClient(
                str(self.source.pk),
                str(self.source.prefect_flow_run_id),
                self.source.execution_spec_sha256,
            )
        runner.identity["worker_id"] = str(self.worker)
        text = '{"answer":"테스트","answerStatus":"ANSWERED","citationChunkIndexes":[0]}'
        runner.record_usage_receipt(
            directory,
            0,
            "test-only",
            2000,
            200,
            {
                "id": "resp_judge_test",
                "status": "completed",
                "usage": USAGE,
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": text}],
                    }
                ],
            },
            operation_id="answer:one",
            request_sha256="f" * 64,
        )
        self.receipt = (directory / "usage-0.json").read_bytes()
        self.action("settle", sequence=0, operation_id="answer:one", usage=USAGE)
        self.action("close")
        self.source.status = "FAILED"
        self.source.save(update_fields=["status"])
        marker = {
            "request_id": str(self.source.pk),
            "dataset_id": self.source.dataset_id,
            "prefect_flow_run_id": str(self.source.prefect_flow_run_id),
            "candidate_capture_id": "cap",
            "reference_capture_id": "ref",
            "execution_mode": "live",
            "live_config": self.config,
            "reference_config": {},
            "execution_spec": spec,
            "execution_spec_sha256": self.source.execution_spec_sha256,
        }
        capture = {
            "completed": True,
            "caseIds": ["one"],
            "modelApiCalls": 1,
            "maxModelCalls": 1,
            "fixtureSha256": "a" * 64,
            "model": "test-only",
            "promptSha256": "b" * 64,
            "runnerSha256": "c" * 64,
            "maxOutputTokens": 2000,
            "maxInputTokens": 32768,
            "cases": [
                {
                    "caseId": "one",
                    "outcome": "success",
                    "apiResponseIndexes": [0],
                    "requestSha256": "f" * 64,
                    "response": {"answer": "테스트"},
                }
            ],
            "apiResponses": [
                {
                    "httpStatus": 200,
                    "responseStatus": "completed",
                    "hasRefusal": False,
                    "outputTextTruncated": False,
                    "outputTexts": [text],
                    "responseId": "resp_judge_test",
                    "usage": USAGE,
                }
            ],
        }
        for name, raw in (
            ("request.json", json.dumps(marker).encode()),
            ("capture/capture.json", json.dumps(capture).encode()),
            ("capture/usage-0.json", self.receipt),
        ):
            EvaluationArtifact.objects.create(
                run_id=self.source.pk,
                name=name,
                content=raw,
                byte_size=len(raw),
                sha256=hashlib.sha256(raw).hexdigest(),
            )
        EvaluationArtifactWriter.objects.create(
            run_id=self.source.pk,
            worker_id=uuid4(),
            flow_id=self.source.prefect_flow_run_id,
            spec_hash=self.source.execution_spec_sha256,
            journal_synced=True,
        )

    def action(self, action, **kwargs):
        return worker_action(
            self.source.pk,
            self.worker,
            self.source.prefect_flow_run_id,
            self.source.execution_spec_sha256,
            action,
            **kwargs,
        )

    def submit(self, request_id=None, **changes):
        preview = judge_resume_preview(self.source)
        self.assertTrue(preview["can_resume"])
        params = {
            "user": self.user,
            "source": self.source,
            "request_id": request_id or uuid4(),
            "approval_sha256": preview["approval_sha256"],
            "confirm_paid_run": True,
            **changes,
        }
        with (
            patch("apps.evaluations.judge_resume.sync_run"),
            patch("apps.evaluations.judge_resume.read_release", return_value=self.release),
            patch("apps.evaluations.judge_resume.dispatch_run", side_effect=lambda run: run),
        ):
            return submit_judge_resume(**params)

    def test_reserves_only_five_judge_operations_and_is_idempotent(self):
        preview = judge_resume_preview(self.source)
        self.assertTrue(preview["can_resume"])
        self.assertEqual(
            (preview["max_calls"], preview["max_input_tokens"], preview["max_output_tokens"]),
            (5, 5 * 32768, 5 * 2000),
        )
        request_id = uuid4()
        run, created = self.submit(request_id)
        self.assertTrue(created)
        self.assertEqual(run.execution_mode, "judge")
        self.assertEqual(run.source_run_id, self.source.pk)
        self.assertEqual(run.budget_reservation.max_calls, 5)
        verify_spec(
            run.execution_spec,
            run.execution_spec_sha256,
            self.release,
            dataset_id=run.dataset_id,
            mode="judge",
            config=run.live_config,
            candidate_id=run.candidate_capture_id,
            reference_id=run.reference_capture_id,
            reference_config=run.reference_config,
            recovery_config=run.recovery_config,
        )
        self.assertEqual(
            [item["id"] for item in operation_plan_for(run)],
            [
                "faithfulness:one:truths",
                "faithfulness:one:claims",
                "faithfulness:one:verdicts",
                "answer_relevancy:one:statements",
                "answer_relevancy:one:verdicts",
            ],
        )
        with patch("apps.evaluations.judge_resume.dispatch_run", side_effect=lambda item: item):
            same, created = submit_judge_resume(
                self.user, self.source, request_id, preview["approval_sha256"], True
            )
        self.assertFalse(created)
        self.assertEqual(same.pk, run.pk)
        self.assertFalse(judge_resume_preview(self.source)["can_resume"])
        self.assertEqual(EvaluationJudgeResume.objects.count(), 1)
        from .recovery import recovery_state

        with patch("apps.evaluations.recovery.sync_run"):
            state = recovery_state(self.source)
        self.assertEqual(state["attempts"][0]["recovery_kind"], "judge")

    def test_v1_evidence_and_prior_judge_call_are_not_resumable(self):
        receipt = EvaluationArtifact.objects.get(run_id=self.source.pk, name="capture/usage-0.json")
        payload = json.loads(self.receipt)["payload"]
        payload["version"] = 1
        for key in ("operation_id", "request_sha256", "output_sha256"):
            payload.pop(key)
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        signature = hmac.new(
            TOKEN.encode(), b"govbiz-budget-usage-v1\n" + canonical, hashlib.sha256
        ).hexdigest()
        old_receipt = json.dumps({"payload": payload, "signature": signature}).encode()
        receipt.content = old_receipt
        receipt.byte_size = len(old_receipt)
        receipt.sha256 = hashlib.sha256(old_receipt).hexdigest()
        receipt.save(update_fields=["content", "byte_size", "sha256"])
        self.assertFalse(judge_resume_preview(self.source)["can_resume"])
        receipt.content = self.receipt
        receipt.byte_size = len(self.receipt)
        receipt.sha256 = hashlib.sha256(self.receipt).hexdigest()
        receipt.save(update_fields=["content", "byte_size", "sha256"])
        EvaluationBudgetCall.objects.create(
            reservation=self.source.budget_reservation,
            sequence=1,
            operation_id="faithfulness:one:truths",
        )
        self.assertFalse(judge_resume_preview(self.source)["can_resume"])

    def test_source_changed_between_review_and_lock_is_rejected(self):
        from .services import RequestConflict

        preview = judge_resume_preview(self.source)
        self.assertTrue(preview["can_resume"])
        changed = {**self.source.live_config, "model": "changed"}

        def changed_release(_dataset_id):
            EvaluationRun.objects.filter(pk=self.source.pk).update(live_config=changed)
            return self.release

        with (
            patch("apps.evaluations.judge_resume.sync_run"),
            patch("apps.evaluations.judge_resume.read_release", side_effect=changed_release),
            patch("apps.evaluations.judge_resume.dispatch_run") as dispatch,
        ):
            with self.assertRaises(RequestConflict):
                submit_judge_resume(
                    self.user, self.source, uuid4(), preview["approval_sha256"], True
                )
        dispatch.assert_not_called()
        self.assertFalse(EvaluationJudgeResume.objects.exists())

    def test_boolean_call_counts_and_indexes_are_not_valid_evidence(self):
        artifact = EvaluationArtifact.objects.get(
            run_id=self.source.pk, name="capture/capture.json"
        )
        original = bytes(artifact.content)
        for field in ("modelApiCalls", "maxModelCalls", "apiResponseIndexes"):
            capture = json.loads(original)
            if field == "apiResponseIndexes":
                capture["cases"][0][field] = [False]
            else:
                capture[field] = True
            raw = json.dumps(capture).encode()
            artifact.content = raw
            artifact.byte_size = len(raw)
            artifact.sha256 = hashlib.sha256(raw).hexdigest()
            artifact.save(update_fields=["content", "byte_size", "sha256"])
            with self.subTest(field=field):
                self.assertFalse(judge_resume_preview(self.source)["can_resume"])
        artifact.content = original
        artifact.byte_size = len(original)
        artifact.sha256 = hashlib.sha256(original).hexdigest()
        artifact.save(update_fields=["content", "byte_size", "sha256"])
        self.assertTrue(judge_resume_preview(self.source)["can_resume"])

    def test_open_budget_then_corrected_usage_allows_resume(self):
        reservation = self.source.budget_reservation
        call = reservation.calls.get(sequence=0)
        call.settled_at = call.input_tokens = call.output_tokens = None
        call.save(update_fields=["settled_at", "input_tokens", "output_tokens"])
        reservation.closed_at = None
        reservation.save(update_fields=["closed_at"])
        self.budget.allocated_calls = 6
        self.budget.allocated_input_tokens = 6 * 32768
        self.budget.allocated_output_tokens = 6 * 2000
        self.budget.save(
            update_fields=["allocated_calls", "allocated_input_tokens", "allocated_output_tokens"]
        )
        self.source.refresh_from_db()
        self.assertIn("예약을 정리", judge_resume_preview(self.source)["blocked_reason"])
        with (
            patch("apps.evaluations.budget_cleanup.prefect_client.read_run", return_value={}),
            patch(
                "apps.evaluations.budget_cleanup.terminal_evidence",
                return_value={"state_type": "FAILED"},
            ),
        ):
            cleanup_reservation(
                run_id=self.source.pk,
                actor="operator",
                reason="terminal confirmed",
                request_id=uuid4(),
                apply=True,
            )
        self.source.refresh_from_db()
        self.assertIn("사용량 보정", judge_resume_preview(self.source)["blocked_reason"])
        correct_usage(
            run_id=self.source.pk,
            sequence=0,
            actor="operator",
            reason="usage reviewed",
            request_id=uuid4(),
            evidence_sha256=hashlib.sha256(self.receipt).hexdigest(),
            apply=True,
        )
        self.source.refresh_from_db()
        self.assertTrue(judge_resume_preview(self.source)["can_resume"])
        run, created = self.submit()
        self.assertTrue(created)
        self.assertEqual(run.budget_reservation.max_calls, 5)


def operation_plan_for(run):
    from .budget import operation_plan

    return operation_plan(run)
