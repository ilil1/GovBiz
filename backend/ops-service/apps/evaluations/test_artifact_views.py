import hashlib
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIRequestFactory

from apps.evaluations import artifact_store, artifact_views
from apps.evaluations.artifact_store import ResultsUnavailable, read_db_artifact


@override_settings(LLMOPS_BUDGET_TOKEN="x" * 32)
class ArtifactBoundaryTests(SimpleTestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.run_id, self.flow, self.worker = uuid4(), uuid4(), uuid4()
        self.headers = {
            "HTTP_AUTHORIZATION": "Bearer " + "x" * 32,
            "HTTP_X_EVALUATION_FLOW_ID": str(self.flow),
            "HTTP_X_EVALUATION_WORKER_ID": str(self.worker),
            "HTTP_X_EVALUATION_SPEC_SHA256": "",
        }

    def test_identity_requires_token_and_allows_legacy_empty_spec(self):
        request = self.factory.post("/", **self.headers)
        self.assertEqual(artifact_views._identity(request), (self.flow, self.worker, ""))
        request = self.factory.post("/", HTTP_AUTHORIZATION="Bearer bad")
        with self.assertRaises(artifact_views.InvalidWriter):
            artifact_views._identity(request)

    def test_paths_and_receipts_are_bounded(self):
        self.assertGreater(artifact_views._name_limit("capture/usage-511.json"), 0)
        for name in (
            "capture/usage-512.json",
            "capture/usage-01.json",
            "../request.json",
            "evaluation/report.html",
        ):
            with self.subTest(name=name), self.assertRaises(artifact_views.InvalidWriter):
                artifact_views._name_limit(name)

    def test_capture_updates_cannot_lose_answers_or_completed_state(self):
        old = {"completed": True, "cases": [{"caseId": "1", "response": {"answer": "원문"}}]}
        new = {**old, "faithfulnessCompleted": True}
        self.assertTrue(
            artifact_views._monotonic("capture/capture.json", json.dumps(old), json.dumps(new))
        )
        new["cases"] = [{"caseId": "1", "response": {"answer": "다른 답"}}]
        self.assertFalse(
            artifact_views._monotonic("capture/capture.json", json.dumps(old), json.dumps(new))
        )
        self.assertFalse(
            artifact_views._monotonic(
                "capture/capture.json",
                json.dumps(old),
                json.dumps({"completed": False, "cases": []}),
            )
        )

    def test_db_read_checks_raw_bytes_and_sha(self):
        raw = "한글\n".encode()
        record = SimpleNamespace(
            content=raw, sha256=hashlib.sha256(raw).hexdigest(), byte_size=len(raw)
        )
        with patch("apps.evaluations.models.EvaluationArtifact.objects") as objects:
            objects.filter.return_value.first.return_value = record
            self.assertEqual(read_db_artifact(self.run_id, "request.json"), raw)
            record.sha256 = "0" * 64
            with self.assertRaises(ResultsUnavailable):
                read_db_artifact(self.run_id, "request.json")
            objects.filter.return_value.first.return_value = None
            self.assertIsNone(read_db_artifact(self.run_id, "request.json"))

    def test_db_owned_run_does_not_read_stale_files_when_artifact_is_missing(self):
        with (
            patch.object(artifact_store, "read_db_artifact", return_value=None),
            patch.object(artifact_store, "legacy_fallback_allowed", return_value=False),
            patch.object(artifact_store, "read_file") as legacy_file,
            patch.object(artifact_store, "remote_read") as remote,
        ):
            with self.assertRaises(ResultsUnavailable):
                artifact_store.read_artifact(self.run_id, "request.json")
            with self.assertRaises(ResultsUnavailable):
                artifact_store.read_usage_receipt(self.run_id, 0)
            legacy_file.assert_not_called()
            remote.assert_not_called()

    def test_idempotent_put_ignores_precondition_but_different_bytes_conflict(self):
        raw = b'{"ok":true}'
        digest = hashlib.sha256(raw).hexdigest()
        record = SimpleNamespace(content=raw, sha256=digest, byte_size=len(raw), version=1)
        run = SimpleNamespace(status="FAILED")
        headers = {**self.headers, "HTTP_X_ARTIFACT_SHA256": digest, "HTTP_IF_NONE_MATCH": "*"}
        with (
            patch.object(artifact_views.transaction, "atomic", return_value=nullcontext()),
            patch.object(artifact_views, "_locked_writer", return_value=run),
            patch.object(artifact_views.EvaluationArtifactWriter, "objects") as writers,
            patch.object(artifact_views.EvaluationArtifact, "objects") as objects,
        ):
            writers.get.return_value = SimpleNamespace(journal_synced=True)
            objects.select_for_update.return_value.filter.return_value.first.return_value = record
            request = self.factory.put("/", raw, content_type="application/octet-stream", **headers)
            response = artifact_views.put_artifact(request, self.run_id, "request.json")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data["version"], 1)
            other = b'{"ok":false}'
            headers["HTTP_X_ARTIFACT_SHA256"] = hashlib.sha256(other).hexdigest()
            request = self.factory.put(
                "/", other, content_type="application/octet-stream", **headers
            )
            self.assertEqual(
                artifact_views.put_artifact(request, self.run_id, "request.json").status_code, 409
            )

    def test_completed_run_accepts_missing_result_before_finalization_but_rejects_rewrite(self):
        raw = b'{"status":"completed"}'
        digest = hashlib.sha256(raw).hexdigest()
        headers = {**self.headers, "HTTP_X_ARTIFACT_SHA256": digest, "HTTP_IF_NONE_MATCH": "*"}
        run = SimpleNamespace(status="COMPLETED")
        record = SimpleNamespace(content=raw, sha256=digest, byte_size=len(raw), version=1)
        with (
            patch.object(artifact_views.transaction, "atomic", return_value=nullcontext()),
            patch.object(artifact_views, "_locked_writer", return_value=run),
            patch.object(artifact_views.EvaluationArtifactWriter, "objects") as writers,
            patch.object(artifact_views.EvaluationArtifact, "objects") as objects,
        ):
            writers.get.return_value = SimpleNamespace(journal_synced=False)
            objects.select_for_update.return_value.filter.return_value.first.return_value = None
            objects.create.return_value = record
            request = self.factory.put("/", raw, content_type="application/octet-stream", **headers)
            self.assertEqual(
                artifact_views.put_artifact(
                    request, self.run_id, "evaluation/manifest.json"
                ).status_code,
                200,
            )
            objects.select_for_update.return_value.filter.return_value.first.return_value = record
            changed = b'{"status":"failed"}'
            headers.update(
                HTTP_X_ARTIFACT_SHA256=hashlib.sha256(changed).hexdigest(), HTTP_IF_MATCH=digest
            )
            request = self.factory.put(
                "/", changed, content_type="application/octet-stream", **headers
            )
            self.assertEqual(
                artifact_views.put_artifact(
                    request, self.run_id, "evaluation/manifest.json"
                ).status_code,
                409,
            )

    def test_source_run_access_requires_same_dataset_and_explicit_reference(self):
        source, stranger = uuid4(), uuid4()
        run = SimpleNamespace(
            pk=self.run_id,
            source_run_id=source,
            reference_config={},
            dataset_id="dataset",
            execution_mode="recovery",
        )
        with (
            patch.object(artifact_views.transaction, "atomic", return_value=nullcontext()),
            patch.object(artifact_views, "_locked_writer", return_value=run),
            patch.object(artifact_views.EvaluationRun, "objects") as runs,
            patch.object(artifact_views, "read_db_artifact", return_value=b"{}"),
        ):
            runs.filter.return_value.exists.return_value = True
            request = self.factory.get("/", **self.headers)
            self.assertEqual(
                artifact_views.get_artifact(
                    request, self.run_id, source, "request.json"
                ).status_code,
                200,
            )
            request = self.factory.get("/", **self.headers)
            self.assertEqual(
                artifact_views.get_artifact(
                    request, self.run_id, stranger, "request.json"
                ).status_code,
                409,
            )
            runs.filter.return_value.exists.return_value = False
            request = self.factory.get("/", **self.headers)
            self.assertEqual(
                artifact_views.get_artifact(
                    request, self.run_id, source, "request.json"
                ).status_code,
                409,
            )
