import hashlib
import json
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from .models import EvaluationArtifact, EvaluationArtifactWriter, EvaluationRun
from .test_reviews import ReviewFixture


@override_settings(LLMOPS_BUDGET_TOKEN="x" * 32)
class ArtifactDatabaseTests(TestCase):
    def setUp(self):
        self.worker, self.flow = uuid4(), uuid4()
        self.user = get_user_model().objects.create_user(username="artifact-test")
        self.run = EvaluationRun.objects.create(
            dataset_id="test",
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
        self.assertEqual(self.put("preflight.json", b"{}", HTTP_IF_NONE_MATCH="*").status_code, 200)
        self.assertEqual(EvaluationArtifact.objects.filter(run_id=self.run.id).count(), 2)
        self.assertEqual(EvaluationArtifactWriter.objects.filter(run_id=self.run.id).count(), 1)

    def test_finish_requires_complete_exact_inventory_and_prevents_later_changes(self):
        self.assertEqual(
            self.client.post(self.url + "/artifact-writer/claim", **self.headers).status_code, 200
        )
        raw = b'{"ok":true}'
        self.assertEqual(self.put("request.json", raw, HTTP_IF_NONE_MATCH="*").status_code, 200)
        finish = self.url + "/artifact-writer/finish"

        def post(items):
            return self.client.post(
                finish, json.dumps(items), content_type="application/json", **self.headers
            )

        self.assertEqual(post({"request.json": "0" * 64}).status_code, 409)
        self.assertFalse(EvaluationArtifactWriter.objects.get(run_id=self.run.id).journal_synced)
        inventory = {"request.json": hashlib.sha256(raw).hexdigest()}
        self.assertEqual(post(inventory).status_code, 200)
        self.assertTrue(EvaluationArtifactWriter.objects.get(run_id=self.run.id).journal_synced)
        self.assertEqual(post(inventory).status_code, 200)
        self.assertEqual(self.put("request.json", raw, HTTP_IF_NONE_MATCH="*").status_code, 200)
        self.assertEqual(self.put("preflight.json", b"{}", HTTP_IF_NONE_MATCH="*").status_code, 409)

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
            "apps.evaluations.services.prefect_client.read_run",
            return_value={"state_type": "COMPLETED"},
        ):
            restored = self.client.get(self.url)
        self.assertEqual(restored.status_code, 200)
        self.assertEqual(restored.json()["status"], "COMPLETED")
        self.assertEqual(bytes(EvaluationArtifact.objects.get(pk=row.pk).content), original)
