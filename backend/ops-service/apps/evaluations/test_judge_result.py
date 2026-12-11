import hashlib
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase

from .execution_spec import digest
from .services import ResultsUnavailable, read_result


class JudgeResultTests(SimpleTestCase):
    def result_fixture(self, *, change_answer=False, wrong_provenance=False, incomplete=False):
        fixture_hash, reference_hash = "a" * 64, "b" * 64
        source_spec = {"generation": {"sha256": "d" * 64}}
        source = SimpleNamespace(
            id=uuid4(), execution_spec=source_spec, execution_spec_sha256=digest(source_spec)
        )
        original = {
            "model": "test-model",
            "cases": [{"caseId": "one", "response": {"answer": "원본"}}],
        }
        original_raw = json.dumps(original, ensure_ascii=False).encode()
        capture = deepcopy(original)
        if change_answer:
            capture["cases"][0]["response"]["answer"] = "변경"
        capture.update(
            completed=True,
            modelApiCalls=1,
            faithfulnessCompleted=not incomplete,
            faithfulnessJudge={},
            faithfulnessJudgeSha256="e" * 64,
            answerRelevancyCompleted=True,
            answerRelevancyJudge={},
            answerRelevancyJudgeSha256="f" * 64,
        )
        capture_raw = json.dumps(capture, ensure_ascii=False).encode()
        capture_hash = hashlib.sha256(capture_raw).hexdigest()
        config = {
            "kind": "saved-answer-judgement",
            "source_run_id": str(source.id),
            "source_spec_sha256": source.execution_spec_sha256,
            "capture_sha256": hashlib.sha256(original_raw).hexdigest(),
            "fixture_sha256": fixture_hash,
            "reference_capture_sha256": reference_hash,
            "approval_sha256": "c" * 64,
        }
        provenance = {
            "source_run_id": str(source.id),
            "source_spec_sha256": source.execution_spec_sha256,
            "source_capture_sha256": config["capture_sha256"],
            "approval_sha256": "c" * 64,
        }
        if wrong_provenance:
            provenance["source_run_id"] = str(uuid4())
        run_id = uuid4()
        spec = {
            "schema_version": 2,
            "evaluation_scope": "fixed-answer-context-only",
            "evaluation": {"version": "1" * 64},
            "dataset": {"fixture_sha256": fixture_hash, "case_ids": ["one"]},
            "reference_sha256": reference_hash,
        }
        run = SimpleNamespace(
            id=run_id,
            dataset_id="fixture",
            candidate_capture_id="cap",
            reference_capture_id="ref",
            execution_mode="judge",
            source_run_id=source.id,
            source_run=source,
            reference_config={},
            recovery_config=config,
            execution_spec=spec,
            execution_spec_sha256="2" * 64,
            live_config={
                "model": "test-model",
                "fixture_sha256": fixture_hash,
                "faithfulness_enabled": True,
                "answer_relevancy_enabled": True,
            },
        )
        evaluation_id, baseline_id = "3" * 32, "4" * 32
        comparison = {
            "schema_version": 2,
            "scope": "fixed-answer-context-only",
            "retrieval_evaluated": False,
            "fixture_sha256": fixture_hash,
            "case_ids": ["one"],
            "evaluation_run_id": evaluation_id,
            "reference_run_id": baseline_id,
            "current": {"completed": True},
            "reference": {"completed": True},
            "candidate_execution": {
                "run_id": evaluation_id,
                "capture_sha256": capture_hash,
                "model": "test-model",
            },
            "reference_execution": {"run_id": baseline_id, "capture_sha256": reference_hash},
            "judge_resume": provenance,
        }
        comparison_raw = json.dumps(comparison).encode()
        manifest = {
            "status": "completed",
            "scope": "fixed-answer-context-only",
            "model_api_calls": 0,
            "execution_spec_sha256": run.execution_spec_sha256,
            "evaluator_version": "1" * 64,
            "fixture_sha256": fixture_hash,
            "capture_sha256": capture_hash,
            "reference_capture_sha256": reference_hash,
            "evaluation_run_id": evaluation_id,
            "reference_run_id": baseline_id,
            "report_format": "comparison-json-v1",
            "report": "comparison.json",
            "artifact_sha256": {"comparison.json": hashlib.sha256(comparison_raw).hexdigest()},
            "judge_resume": provenance,
        }
        artifacts = {
            (run_id, "evaluation/manifest.json"): json.dumps(manifest).encode(),
            (run_id, "evaluation/comparison.json"): comparison_raw,
            (run_id, "reference-capture.json"): b"reference",
            (source.id, "capture/capture.json"): original_raw,
        }
        # The actual reference is fixed by its own stored bytes.
        reference_hash = hashlib.sha256(b"reference").hexdigest()
        config["reference_capture_sha256"] = reference_hash
        spec["reference_sha256"] = reference_hash
        comparison["reference_execution"]["capture_sha256"] = reference_hash
        comparison_raw = json.dumps(comparison).encode()
        manifest["reference_capture_sha256"] = reference_hash
        manifest["artifact_sha256"]["comparison.json"] = hashlib.sha256(comparison_raw).hexdigest()
        artifacts[(run_id, "evaluation/manifest.json")] = json.dumps(manifest).encode()
        artifacts[(run_id, "evaluation/comparison.json")] = comparison_raw
        return run, capture, capture_hash, artifacts

    def inspect(self, **kwargs):
        run, capture, capture_hash, artifacts = self.result_fixture(**kwargs)
        with (
            patch("apps.evaluations.services.read_request", return_value={}),
            patch(
                "apps.evaluations.services.selection",
                return_value=({"case_ids": ["one"]}, None, None),
            ),
            patch(
                "apps.evaluations.services.read_artifact",
                side_effect=lambda run_id, name: artifacts[(run_id, name)],
            ),
            patch(
                "apps.evaluations.services.read_live_capture", return_value=(capture, capture_hash)
            ),
        ):
            return read_result(run)

    def test_verified_judgement_with_original_answer_is_readable(self):
        result = self.inspect()
        self.assertEqual(result[0], "3" * 32)
        self.assertEqual(result[3]["judge_resume"]["source_capture_sha256"].__len__(), 64)

    def test_modified_answer_bad_provenance_or_missing_judgement_is_rejected(self):
        for kwargs in ({"change_answer": True}, {"wrong_provenance": True}, {"incomplete": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ResultsUnavailable):
                self.inspect(**kwargs)

    def test_free_postprocessing_recovery_keeps_judge_provenance(self):
        run, capture, capture_hash, artifacts = self.result_fixture()
        comparison = json.loads(artifacts[(run.id, "evaluation/comparison.json")])
        manifest = json.loads(artifacts[(run.id, "evaluation/manifest.json")])
        fixture_raw = b"fixture"
        fixture_hash = hashlib.sha256(fixture_raw).hexdigest()
        comparison["fixture_sha256"] = fixture_hash
        manifest["fixture_sha256"] = fixture_hash
        run.execution_spec["dataset"]["fixture_sha256"] = fixture_hash
        run.execution_spec["candidate_sha256"] = capture_hash
        previous_judge = uuid4()
        run.execution_mode = "recovery"
        run.source_run_id = previous_judge
        run.recovery_config = {
            "source_run_id": str(previous_judge),
            "capture_sha256": capture_hash,
            "fixture_sha256": fixture_hash,
            "reference_capture_sha256": manifest["reference_capture_sha256"],
            "judge_resume": comparison["judge_resume"],
        }
        raw = json.dumps(comparison).encode()
        manifest["artifact_sha256"]["comparison.json"] = hashlib.sha256(raw).hexdigest()
        artifacts[(run.id, "evaluation/comparison.json")] = raw
        artifacts[(run.id, "evaluation/manifest.json")] = json.dumps(manifest).encode()
        artifacts[(run.id, "capture/capture.json")] = json.dumps(
            capture, ensure_ascii=False
        ).encode()
        artifacts[(run.id, "recovery-fixture.json")] = fixture_raw
        with (
            patch("apps.evaluations.services.read_request", return_value={}),
            patch(
                "apps.evaluations.services.selection",
                return_value=({"case_ids": ["one"]}, None, None),
            ),
            patch(
                "apps.evaluations.services.read_artifact",
                side_effect=lambda run_id, name: artifacts[(run_id, name)],
            ),
        ):
            self.assertEqual(
                read_result(run)[3]["judge_resume"], run.recovery_config["judge_resume"]
            )
            run.recovery_config["judge_resume"] = {
                **run.recovery_config["judge_resume"],
                "approval_sha256": "0" * 64,
            }
            with self.assertRaises(ResultsUnavailable):
                read_result(run)
