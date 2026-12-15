import hashlib
import json
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.test import TestCase, override_settings
from govbiz_evaluation_contracts.execution_webhook import PATH, notification_token

from .artifact_files import RUN_COMPARISON_FORMAT
from .artifact_views import _judge_source
from .catalog import LEGACY_DATASET_ID, LIVE_CAPTURE_ID, live_config
from .execution_contract import run_parameters
from .execution_spec import digest, make_spec, read_release
from .models import EvaluationArtifact, EvaluationArtifactWriter, EvaluationRun
from .services import sync_run
from .test_evaluation_scope import comparison_fixture
from .test_reviews import ReviewFixture
from .views import run_data


@override_settings(LLMOPS_BUDGET_TOKEN="x" * 32)
class ArtifactDatabaseTests(TestCase):
    def setUp(self):
        self.worker, self.flow = uuid4(), uuid4()
        self.user = get_user_model().objects.create_user(username="artifact-test")
        self.run = EvaluationRun.objects.create(
            dataset_id=LEGACY_DATASET_ID,
            requested_by=self.user,
            prefect_flow_run_id=self.flow,
            execution_mode="replay",
            status="RUNNING",
            execution_spec_sha256="",
        )
        self.url = f"/internal/llmops/evaluations/{self.run.id}"
        self.headers = {
            "HTTP_AUTHORIZATION": "Bearer " + "x" * 32,
            "HTTP_X_EVALUATION_FLOW_ID": str(self.flow),
            "HTTP_X_EVALUATION_WORKER_ID": str(self.worker),
            "HTTP_X_EVALUATION_SPEC_SHA256": "",
        }

    def put(self, name, content, **headers):
        return self.client.put(
            self.url + "/artifacts/" + name,
            content,
            content_type="application/octet-stream",
            HTTP_X_ARTIFACT_SHA256=hashlib.sha256(content).hexdigest(),
            **self.headers,
            **headers,
        )

    def finish(self, batch, **headers):
        raw = json.dumps(batch, ensure_ascii=False).encode()
        return self.client.post(
            self.url + "/artifact-writer/finish",
            raw,
            content_type="application/json",
            **{
                **self.headers,
                "HTTP_X_ARTIFACT_SHA256": hashlib.sha256(raw).hexdigest(),
                **headers,
            },
        )

    def claim_and_checkpoint(self):
        run = self.run
        run.execution_spec = make_spec(
            read_release(),
            run.dataset_id,
            run.execution_mode,
            run.live_config,
            run.candidate_capture_id,
            run.reference_capture_id,
        )
        run.execution_spec_sha256 = digest(run.execution_spec)
        run.save()
        self.headers["HTTP_X_EVALUATION_SPEC_SHA256"] = run.execution_spec_sha256
        self.assertEqual(
            self.client.post(self.url + "/artifact-writer/claim", **self.headers).status_code, 200
        )
        records = {
            "request.json": json.dumps(
                {**run_parameters(run), "prefect_flow_run_id": str(self.flow)}
            ).encode(),
            "capture/capture.json": b'{"completed":false,"cases":[]}',
            "capture/usage-0.json": b'{"tokens":40}',
        }
        for name, raw in records.items():
            self.assertEqual(self.put(name, raw, HTTP_IF_NONE_MATCH="*").status_code, 200)
        return {name: hashlib.sha256(raw).hexdigest() for name, raw in records.items()}

    def batch(self, stored, score=1):
        comparison, manifest = comparison_fixture(self.run.execution_spec)
        comparison["score"] = score
        manifest.update(report_format=RUN_COMPARISON_FORMAT, comparison_sha256=digest(comparison))
        return {
            "stored": stored,
            "records": {
                "capture/capture.json": '{"completed":true,"cases":[]}',
                "evaluation/results.json": json.dumps(
                    [{"case_id": case} for case in comparison["case_ids"]]
                ),
                "evaluation/manifest.json": json.dumps(manifest),
            },
            "comparison": comparison,
        }

    def test_batch_requires_owner_and_valid_payload_and_commits_once(self):
        self.assertEqual(
            self.finish({"stored": {}, "records": {}, "comparison": None}).status_code, 409
        )
        stored = self.claim_and_checkpoint()
        batch = self.batch(stored)
        for headers in (
            {"HTTP_X_ARTIFACT_SHA256": "0" * 64},
            {"HTTP_X_EVALUATION_WORKER_ID": str(uuid4())},
            {"HTTP_AUTHORIZATION": "Bearer wrong"},
        ):
            with self.subTest(headers=headers):
                self.assertEqual(self.finish(batch, **headers).status_code, 409)
        saved = self.finish(batch)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json(), {"accepted": True})
        with (
            patch(
                "apps.evaluations.artifact_views.read_result",
                side_effect=AssertionError("second validation"),
            ),
            patch.object(EvaluationRun, "save", side_effect=AssertionError("second write")),
            patch.object(
                EvaluationArtifactWriter, "save", side_effect=AssertionError("second seal")
            ),
            patch.object(EvaluationArtifact, "save", side_effect=AssertionError("second artifact")),
        ):
            self.assertEqual(self.finish(batch).json(), saved.json())
            self.assertEqual(self.finish(self.batch(stored, score=0)).status_code, 409)
            batch["records"]["evaluation/results.json"] = '[{"case_id":"지원","new":1}]'
            self.assertEqual(self.finish(batch).status_code, 409)
        self.run.refresh_from_db()
        self.assertEqual(self.run.comparison, batch["comparison"])
        self.assertEqual(self.run.status, "RUNNING")
        self.assertTrue(EvaluationArtifactWriter.objects.get(run_id=self.run.id).journal_synced)
        self.assertEqual(EvaluationArtifact.objects.filter(run_id=self.run.pk).count(), 5)
        self.assertFalse(
            EvaluationArtifact.objects.filter(name="evaluation/comparison.json").exists()
        )
        self.assertEqual(
            self.put("capture/usage-1.json", b"{}", HTTP_IF_NONE_MATCH="*").status_code, 409
        )

    def test_completion_publishes_saved_summary_without_reading_artifacts_again(self):
        batch = self.batch(self.claim_and_checkpoint())
        self.assertEqual(self.finish(batch).status_code, 200)
        writer = EvaluationArtifactWriter.objects.get(run_id=self.run.id)
        self.assertTrue(writer.result_verified)
        waiting = EvaluationRun.objects.get(pk=self.run.pk)
        self.assertIsNone(run_data(waiting)["comparison"])
        self.assertFalse(waiting.summary)
        self.assertFalse(waiting.evaluation_run_id)
        with (
            patch(
                "apps.evaluations.prefect_client.read_run", return_value={"state_type": "COMPLETED"}
            ) as state,
            patch(
                "apps.evaluations.services.read_result",
                side_effect=AssertionError("second validation"),
            ),
            patch(
                "apps.evaluations.services.read_artifact", side_effect=AssertionError("second read")
            ),
        ):
            # self.run was read before the batch committed.
            self.assertEqual(sync_run(self.run).status, "COMPLETED")
            self.assertEqual(sync_run(self.run).status, "COMPLETED")
            state.assert_called_once()
        self.assertEqual(self.run.summary, batch["comparison"]["current"])
        self.assertEqual(self.run.evaluation_run_id, batch["comparison"]["evaluation_run_id"])

    @override_settings(LLMOPS_EXECUTION_WEBHOOK_ENABLED=True)
    def test_webhook_waits_for_verified_batch_then_recovers_without_rereading_results(self):
        batch = self.batch(self.claim_and_checkpoint())

        def notify():
            response = self.client.post(
                PATH,
                {"execution_id": str(self.flow)},
                content_type="application/json",
                HTTP_AUTHORIZATION="Bearer " + notification_token("x" * 32),
            )
            self.assertEqual(response.status_code, 204)
            self.run.refresh_from_db()
            return self.run.status

        with (
            patch(
                "apps.evaluations.prefect_client.read_run", return_value={"state_type": "COMPLETED"}
            ) as state,
            patch(
                "apps.evaluations.services.read_result", side_effect=AssertionError("read at sync")
            ),
        ):
            self.assertEqual(notify(), "RESULT_ERROR")
            self.assertEqual(self.finish(batch).status_code, 200)
            self.assertEqual(notify(), "COMPLETED")
            self.assertFalse(self.run.error_code)
            self.assertEqual(notify(), "COMPLETED")
            self.assertEqual(state.call_count, 2)
            EvaluationRun.objects.filter(pk=self.run.pk).update(comparison={})
            self.run.refresh_from_db()
            self.assertEqual(sync_run(self.run).status, "RESULT_ERROR")

    def test_successful_storage_cannot_override_prefect_failure(self):
        batch = self.batch(self.claim_and_checkpoint())
        self.assertEqual(self.finish(batch).status_code, 200)
        with patch(
            "apps.evaluations.prefect_client.read_run", return_value={"state_type": "FAILED"}
        ):
            self.assertEqual(sync_run(self.run).status, "FAILED")
        self.assertIsNone(run_data(self.run)["comparison"])
        self.assertFalse(self.run.summary)

    def test_validation_precedes_commit_and_preserves_checkpoints(self):
        batch = self.batch(self.claim_and_checkpoint())
        records = batch["records"]
        manifest = json.loads(records["evaluation/manifest.json"])
        for invalid in (
            {"execution_spec_sha256": "0" * 64},
            {"evaluator_version": "other"},
            {"fixture_sha256": "0" * 64},
            {"evaluation_run_id": "b" * 32},
            {"comparison_sha256": "0" * 64},
            {"model_api_calls": 1},
        ):
            with self.subTest(invalid=invalid):
                records["evaluation/manifest.json"] = json.dumps({**manifest, **invalid})
                self.assertEqual(self.finish(batch).status_code, 409)
        self.run.refresh_from_db()
        self.assertEqual(self.run.comparison, {})
        writer = EvaluationArtifactWriter.objects.get(run_id=self.run.pk)
        self.assertFalse(writer.journal_synced)
        self.assertFalse(writer.result_verified)
        self.assertEqual(EvaluationArtifact.objects.filter(run_id=self.run.id).count(), 3)
        records["evaluation/manifest.json"] = json.dumps(manifest)
        self.assertEqual(self.finish(batch).status_code, 200)

    def test_live_judges_must_finish_before_storage_and_capture_is_not_read_at_completion(self):
        run = self.run
        run.execution_mode = "live"
        run.candidate_capture_id = LIVE_CAPTURE_ID
        run.live_config = live_config(
            run.dataset_id, faithfulness_enabled=True, answer_relevancy_enabled=True
        )
        batch = self.batch(self.claim_and_checkpoint())
        spec = run.execution_spec
        generation = spec["generation"]
        comparison = batch["comparison"]
        records = batch["records"]
        manifest = json.loads(records["evaluation/manifest.json"])
        count = len(comparison["case_ids"])
        capture = {
            "completed": True,
            "cases": [],
            "model": run.live_config["model"],
            "scope": comparison["scope"],
            "fixtureSha256": comparison["fixture_sha256"],
            "caseIds": comparison["case_ids"],
            "maxModelCalls": count,
            "modelApiCalls": count,
            "maxOutputTokens": run.live_config["max_output_tokens"],
            "promptSha256": generation["prompt_sha256"],
            "runnerSha256": generation["files"]["evaluation/support-program-evidence/evaluate.py"],
            "modelTimeoutSeconds": generation["settings"]["model_timeout_seconds"],
            "runTimeoutSeconds": generation["settings"]["run_timeout_seconds"],
            "faithfulnessJudge": {},
            "faithfulnessJudgeSha256": "c" * 64,
            "answerRelevancyJudge": {},
            "answerRelevancyJudgeSha256": "d" * 64,
        }
        for faithfulness, relevancy, expected in (
            (False, True, 409),
            (True, False, 409),
            (True, True, 200),
        ):
            capture.update(faithfulnessCompleted=faithfulness, answerRelevancyCompleted=relevancy)
            raw = json.dumps(capture)
            records["capture/capture.json"] = raw
            capture_hash = hashlib.sha256(raw.encode()).hexdigest()
            comparison["candidate_execution"].update(
                model=capture["model"], capture_sha256=capture_hash
            )
            manifest.update(capture_sha256=capture_hash, comparison_sha256=digest(comparison))
            records["evaluation/manifest.json"] = json.dumps(manifest)
            self.assertEqual(self.finish(batch).status_code, expected)
        with (
            patch(
                "apps.evaluations.prefect_client.read_run", return_value={"state_type": "COMPLETED"}
            ),
            patch(
                "apps.evaluations.services.read_live_capture",
                side_effect=AssertionError("second capture read"),
            ),
            patch(
                "apps.evaluations.services.read_result",
                side_effect=AssertionError("second validation"),
            ),
        ):
            self.assertEqual(sync_run(run).status, "COMPLETED")

    def test_judge_source_is_loaded_only_for_the_original_unsealed_writer(self):
        self.claim_and_checkpoint()
        source = EvaluationRun.objects.create(
            dataset_id=self.run.dataset_id, requested_by=self.user
        )
        EvaluationRun.objects.filter(pk=self.run.id).update(
            source_run=source, execution_mode="judge"
        )
        identity = (self.flow, self.worker, self.run.execution_spec_sha256)
        with patch(
            "apps.evaluations.artifact_views.read_artifact", return_value=b"original"
        ) as read:
            self.assertEqual(_judge_source(self.run.pk, (self.flow, uuid4(), identity[2])), {})
            self.assertEqual(
                _judge_source(self.run.pk, identity),
                {(source.pk, "capture/capture.json"): b"original"},
            )
            EvaluationArtifactWriter.objects.filter(run_id=self.run.pk).update(journal_synced=True)
            self.assertEqual(_judge_source(self.run.pk, identity), {})
            read.assert_called_once_with(source.pk, "capture/capture.json")

    def test_failure_at_last_write_rolls_back_final_results_but_keeps_checkpoints(self):
        stored = self.claim_and_checkpoint()
        batch = self.batch(stored)

        def fail_seal(*args, **kwargs):
            self.assertTrue(EvaluationRun.objects.get(pk=self.run.pk).comparison)
            self.assertEqual(EvaluationArtifact.objects.filter(run_id=self.run.id).count(), 5)
            raise DatabaseError("seal failed")

        with patch.object(EvaluationArtifactWriter, "save", side_effect=fail_seal):
            with self.assertRaisesMessage(DatabaseError, "seal failed"):
                self.finish(batch)
        self.run.refresh_from_db()
        self.assertEqual(self.run.comparison, {})
        self.assertFalse(EvaluationArtifactWriter.objects.get(run_id=self.run.id).journal_synced)
        rows = EvaluationArtifact.objects.filter(run_id=self.run.pk)
        self.assertEqual(
            {r.name: hashlib.sha256(bytes(r.content)).hexdigest() for r in rows}, stored
        )
        self.assertTrue(all(r.version == 1 for r in rows))
        self.assertEqual(self.finish(batch).status_code, 200)

    def test_incomplete_or_conflicting_batch_cannot_finalize(self):
        stored = self.claim_and_checkpoint()
        batch = self.batch(stored)
        records = batch["records"]
        for invalid in (
            stored,
            {**batch, "stored": {"request.json": stored["request.json"]}},
            {**batch, "stored": {**stored, "request.json": "0" * 64}},
            {**batch, "stored": {**stored, "capture/usage-1.json": "a" * 64}},
            {**batch, "comparison": None},
            {**batch, "comparison": []},
            {**batch, "comparison": {**batch["comparison"], "score": 0}},
            {**batch, "records": {**records, "evaluation/results.json": '[{"case_id":"other"}]'}},
            {**batch, "records": {**records, "evaluation/manifest.json": "{}"}},
            {**batch, "records": {**records, "evaluation/comparison.json": "{}"}},
            {**batch, "records": {**records, "../x": "{}"}},
            {**batch, "records": {**records, "capture/usage-1.json": " " * 8193}},
            {
                **batch,
                "records": {k: v for k, v in records.items() if k != "evaluation/results.json"},
            },
            {
                **batch,
                "records": {k: v for k, v in records.items() if k != "evaluation/manifest.json"},
            },
        ):
            with self.subTest(keys=tuple(invalid)):
                self.assertEqual(self.finish(invalid).status_code, 409)
        self.run.refresh_from_db()
        self.assertEqual(self.run.comparison, {})
        self.assertFalse(EvaluationArtifactWriter.objects.get(run_id=self.run.id).journal_synced)
        self.assertEqual(EvaluationArtifact.objects.filter(run_id=self.run.pk).count(), 3)
        self.run.execution_spec = {"dataset": {"case_ids": ["지원", "추가"]}}
        self.run.save(update_fields=["execution_spec"])
        self.assertEqual(self.finish(batch).status_code, 409)

    def test_batch_cannot_replace_legacy_or_completed_results(self):
        batch = self.batch(self.claim_and_checkpoint())
        self.run.status = "COMPLETED"
        self.run.save(update_fields=["status"])
        self.assertEqual(self.finish(batch).status_code, 409)
        self.run.status = "RUNNING"
        self.run.save(update_fields=["status"])
        raw = b'{"old":true}'
        EvaluationArtifact.objects.create(
            run_id=self.run.pk,
            name="evaluation/comparison.json",
            content=raw,
            sha256=hashlib.sha256(raw).hexdigest(),
            byte_size=len(raw),
        )
        self.assertEqual(self.finish(batch).status_code, 409)
        self.run.refresh_from_db()
        self.assertEqual(self.run.comparison, {})

    def test_failed_evaluation_preserves_diagnostics_without_publishing_results(self):
        stored = self.claim_and_checkpoint()
        batch = {
            "stored": stored,
            "records": {"evaluation/manifest.json": '{"status":"failed"}'},
            "comparison": None,
        }
        self.assertEqual(self.finish(batch).status_code, 200)
        self.assertEqual(self.finish(batch).status_code, 200)
        self.run.refresh_from_db()
        self.assertEqual(self.run.comparison, {})
        self.assertTrue(EvaluationArtifactWriter.objects.get(run_id=self.run.pk).journal_synced)
        self.assertEqual(self.finish(self.batch(stored)).status_code, 409)
        self.assertFalse(EvaluationArtifactWriter.objects.get(run_id=self.run.pk).result_verified)
        with (
            patch(
                "apps.evaluations.prefect_client.read_run", return_value={"state_type": "COMPLETED"}
            ),
            patch(
                "apps.evaluations.services.read_result",
                side_effect=AssertionError("read diagnostics"),
            ),
        ):
            self.assertEqual(sync_run(self.run).status, "RESULT_ERROR")
            self.assertEqual(self.run.error_code, "RESULTS_UNAVAILABLE")

    def test_claim_write_idempotence_conflicts_and_terminal_journal(self):
        claim = self.url + "/artifact-writer/claim"
        self.assertEqual(self.client.post(claim, **self.headers).status_code, 200)
        other = {**self.headers, "HTTP_X_EVALUATION_WORKER_ID": str(uuid4())}
        self.assertEqual(self.client.post(claim, **other).status_code, 409)
        original = b'{"ok":true}'
        first = self.put("request.json", original, HTTP_IF_NONE_MATCH="*")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(
            self.put("request.json", original, HTTP_IF_NONE_MATCH="*").status_code, 200
        )
        self.assertEqual(self.put("request.json", b"{}", HTTP_IF_NONE_MATCH="*").status_code, 409)
        response = self.client.get(
            self.url + f"/artifact-inputs/{self.run.id}/request.json", **self.headers
        )
        self.assertEqual(response.content, original)
        self.assertEqual(response["X-Artifact-Sha256"], hashlib.sha256(original).hexdigest())
        self.run.status = "COMPLETED"
        self.run.save(update_fields=["status"])
        self.assertEqual(self.client.post(claim, **self.headers).status_code, 200)
        self.assertEqual(
            self.put("capture/usage-1.json", b"{}", HTTP_IF_NONE_MATCH="*").status_code, 200
        )
        self.assertEqual(EvaluationArtifact.objects.filter(run_id=self.run.id).count(), 2)
        self.assertEqual(EvaluationArtifactWriter.objects.filter(run_id=self.run.id).count(), 1)

    def test_batch_rejects_changed_checkpoint_content_even_if_saved_digest_matches(self):
        batch = self.batch(self.claim_and_checkpoint())
        EvaluationArtifact.objects.filter(run_id=self.run.pk, name="request.json").update(
            content=b'{"request":null}'
        )
        self.assertEqual(self.finish(batch).status_code, 409)
        self.assertFalse(EvaluationArtifactWriter.objects.get(run_id=self.run.pk).journal_synced)

    def test_flow_spec_and_source_access_are_bound(self):
        self.assertEqual(
            self.client.post(self.url + "/artifact-writer/claim", **self.headers).status_code, 200
        )
        wrong_flow = {**self.headers, "HTTP_X_EVALUATION_FLOW_ID": str(uuid4())}
        self.assertEqual(
            self.client.post(self.url + "/artifact-writer/claim", **wrong_flow).status_code, 409
        )
        stranger = uuid4()
        self.assertEqual(
            self.client.get(
                self.url + f"/artifact-inputs/{stranger}/request.json", **self.headers
            ).status_code,
            409,
        )
        self.assertEqual(
            self.client.get(
                self.url + f"/artifact-inputs/{self.run.id}/request.json", **self.headers
            ).status_code,
            404,
        )
        self.run.execution_mode = "live"
        self.run.save(update_fields=["execution_mode"])
        self.assertEqual(
            self.client.post(self.url + "/artifact-writer/claim", **self.headers).status_code, 409
        )

    def test_tampered_database_bytes_are_rejected_until_original_restored(self):
        self.assertEqual(
            self.client.post(self.url + "/artifact-writer/claim", **self.headers).status_code, 200
        )
        raw = b'{"message":"original"}'
        self.assertEqual(self.put("request.json", raw, HTTP_IF_NONE_MATCH="*").status_code, 200)
        target = self.url + f"/artifact-inputs/{self.run.id}/request.json"
        invalid = {**self.headers, "HTTP_AUTHORIZATION": "Bearer wrong"}
        self.assertEqual(self.client.get(target, **invalid).status_code, 409)
        row = EvaluationArtifact.objects.get(run_id=self.run.id, name="request.json")
        EvaluationArtifact.objects.filter(pk=row.pk).update(content=b'{"message":"tampered"}')
        self.assertEqual(self.client.get(target, **self.headers).status_code, 409)
        EvaluationArtifact.objects.filter(pk=row.pk).update(content=raw)
        response = self.client.get(target, **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, raw)
        self.assertEqual(response["X-Artifact-Sha256"], hashlib.sha256(raw).hexdigest())


class ArtifactDetailIntegrityTests(ReviewFixture, TestCase):
    def test_corrupt_comparison_marks_detail_unavailable_until_original_restored(self):
        folder = self.root / str(self.run.id)
        manifest_path = folder / "evaluation/manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        manifest["report_format"] = "comparison-json-v1"
        manifest["report"] = "comparison.json"
        manifest["artifact_sha256"].pop("report.html")
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        names = (
            "request.json",
            "capture/capture.json",
            "evaluation/manifest.json",
            "evaluation/comparison.json",
        )
        for name in names:
            raw = (folder / name).read_bytes()
            EvaluationArtifact.objects.create(
                run_id=self.run.id,
                name=name,
                content=raw,
                sha256=hashlib.sha256(raw).hexdigest(),
                byte_size=len(raw),
            )
        EvaluationArtifactWriter.objects.create(
            run_id=self.run.id,
            worker_id=uuid4(),
            flow_id=self.run.prefect_flow_run_id,
            spec_hash="",
        )
        initial = self.client.get(self.url)
        self.assertEqual(initial.status_code, 200)
        self.assertEqual(initial.json()["status"], "COMPLETED")
        row = EvaluationArtifact.objects.get(run_id=self.run.id, name="evaluation/comparison.json")
        original = bytes(row.content)
        EvaluationArtifact.objects.filter(pk=row.pk).update(content=b'{"tampered":true}')
        rejected = self.client.get(self.url)
        self.assertEqual(rejected.status_code, 200)
        self.assertEqual(rejected.json()["status"], "RESULT_ERROR")
        self.assertNotIn("tampered", json.dumps(rejected.json()))
        EvaluationArtifact.objects.filter(pk=row.pk).update(content=original)
        with patch(
            "apps.evaluations.prefect_client.read_run",
            return_value={"state_type": "COMPLETED"},
        ):
            restored = self.client.get(self.url)
        self.assertEqual(restored.status_code, 200)
        self.assertEqual(restored.json()["status"], "COMPLETED")
        self.assertEqual(bytes(EvaluationArtifact.objects.get(pk=row.pk).content), original)

    def test_new_comparison_is_available_only_after_verification_without_a_report_file(self):
        from .artifact_store import read_artifact
        from .quality import assessment_inputs
        from .reviews import review_material

        folder = self.root / str(self.run.pk)
        report_path = folder / "evaluation/comparison.json"
        comparison = json.loads(report_path.read_bytes())
        report_path.unlink()
        (folder / "evaluation/report.html").unlink()
        canonical = json.dumps(comparison, sort_keys=True, separators=(",", ":")).encode()
        expected_hash = hashlib.sha256(canonical).hexdigest()
        self.run.status = "RUNNING"
        self.run.save(update_fields=["status"])
        # The synchronizer already holds this run when the worker delivers its comparison.
        EvaluationRun.objects.filter(pk=self.run.pk).update(comparison=comparison)
        self.assertIsNone(run_data(EvaluationRun.objects.get(pk=self.run.pk))["comparison"])
        for name in ("request.json", "capture/capture.json", "evaluation/manifest.json"):
            raw = (folder / name).read_bytes()
            if name == "evaluation/manifest.json":
                manifest = json.loads(raw)
                manifest.update(
                    report_format="evaluation-run-comparison-v1",
                    comparison_sha256=expected_hash,
                    artifact_sha256={},
                )
                raw = json.dumps(manifest).encode()
            EvaluationArtifact.objects.create(
                run_id=self.run.pk,
                name=name,
                content=raw,
                byte_size=len(raw),
                sha256=hashlib.sha256(raw).hexdigest(),
            )
        EvaluationArtifactWriter.objects.create(
            run_id=self.run.pk, worker_id=uuid4(), flow_id=self.run.prefect_flow_run_id
        )
        with patch(
            "apps.evaluations.prefect_client.read_run",
            return_value={"state_type": "COMPLETED"},
        ):
            sync_run(self.run)
        self.assertEqual(self.run.status, "COMPLETED")
        self.assertEqual(self.client.get(self.url).json()["comparison"], comparison)
        self.assertEqual(read_artifact(self.run.pk, "evaluation/comparison.json"), canonical)
        self.assertEqual(
            assessment_inputs(self.run, review_material(self.run))["comparison_sha256"],
            expected_hash,
        )
        EvaluationRun.objects.filter(pk=self.run.pk).update(
            comparison={**comparison, "extra": "changed"}
        )
        invalid = self.client.get(self.url).json()
        self.assertEqual(invalid["status"], "RESULT_ERROR")
        self.assertIsNone(invalid["comparison"])
