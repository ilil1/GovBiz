import json
import os
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings

from . import artifact_store
from .artifact_files import MAX_FILE_BYTES, read_file
from .catalog import DATASETS, LEGACY_DATASET_ID
from .execution_spec import read_release
from .models import EvaluationRun
from .reviews import review_material
from .runtime_checks import inspect_runtime
from .services import read_result
from .test_reviews import ReviewFixture


class ArtifactStoreTests(SimpleTestCase):
    def setUp(self):
        database_artifacts = patch(
            "apps.evaluations.artifact_store.read_db_artifact", return_value=None
        )
        database_artifacts.start()
        self.addCleanup(database_artifacts.stop)
        legacy_fallback = patch(
            "apps.evaluations.artifact_store.legacy_fallback_allowed", return_value=True
        )
        legacy_fallback.start()
        self.addCleanup(legacy_fallback.stop)
        database_health = patch(
            "apps.evaluations.models.EvaluationArtifact.objects.exists", return_value=True
        )
        database_health.start()
        self.addCleanup(database_health.stop)
        legacy_certificate = patch(
            "apps.evaluations.services.EvaluationLegacyReportVerification.objects.filter"
        )
        legacy_certificate.start().return_value.exists.return_value = False
        self.addCleanup(legacy_certificate.stop)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.results = self.root / "results"
        self.results.mkdir()
        self.evidence = self.root / "evidence"
        for dataset in DATASETS.values():
            for name in [dataset["fixture"], *[item["path"] for item in dataset["captures"]]]:
                path = self.evidence / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes((settings.LLMOPS_EVIDENCE_DIR / name).read_bytes())
        self.run = EvaluationRun(
            id=uuid4(),
            status="COMPLETED",
            prefect_flow_run_id=uuid4(),
            dataset_id=LEGACY_DATASET_ID,
        )
        self.folder = self.results / str(self.run.id)
        (self.folder / "evaluation").mkdir(parents=True)
        override = override_settings(
            LLMOPS_RESULTS_DIR=self.results,
            LLMOPS_EVIDENCE_DIR=self.evidence,
            PREFECT_API_URL="http://prefect:4200/api",
        )
        override.enable()
        self.addCleanup(override.disable)

    def write_complete(self):
        dataset = DATASETS[self.run.dataset_id]
        capture = read_file(self.evidence, dataset["captures"][0]["path"])
        capture_hash = sha256(capture).hexdigest()
        request = {
            "request_id": str(self.run.id),
            "prefect_flow_run_id": str(self.run.prefect_flow_run_id),
            "dataset_id": self.run.dataset_id,
            "candidate_capture_id": self.run.candidate_capture_id,
            "reference_capture_id": self.run.reference_capture_id,
        }
        summary = {"completed": True, "caseCount": len(dataset["case_ids"])}
        comparison = {
            "schema_version": 2,
            "scope": "fixed-answer-context-only",
            "retrieval_evaluated": False,
            "evaluation_run_id": "a" * 32,
            "reference_run_id": "b" * 32,
            "current": summary,
            "reference": summary,
            "fixture_sha256": dataset["fixture_sha256"],
            "case_ids": dataset["case_ids"],
            "candidate_execution": {"run_id": "a" * 32, "capture_sha256": capture_hash},
            "reference_execution": {"run_id": "b" * 32, "capture_sha256": capture_hash},
        }
        raw = json.dumps(comparison).encode()
        report = "<html>검증된 보고서</html>".encode()
        manifest = {
            "status": "completed",
            "evaluation_run_id": "a" * 32,
            "reference_run_id": "b" * 32,
            "evaluator_version": read_release()["evaluation"]["version"],
            "model_api_calls": 0,
            "fixture_sha256": dataset["fixture_sha256"],
            "capture_sha256": capture_hash,
            "reference_capture_sha256": capture_hash,
            "artifact_sha256": {
                "comparison.json": sha256(raw).hexdigest(),
                "report.html": sha256(report).hexdigest(),
            },
        }
        (self.folder / "request.json").write_text(json.dumps(request))
        (self.folder / "evaluation/manifest.json").write_text(json.dumps(manifest))
        (self.folder / "evaluation/comparison.json").write_bytes(raw)
        (self.folder / "evaluation/report.html").write_bytes(report)
        return report

    def test_legacy_file_report_and_review(self):
        report = self.write_complete()
        self.assertEqual(read_result(self.run)[2], report)
        self.assertTrue(review_material(self.run)["cases"])
        # The verified report is returned from the same bytes, never re-opened after its hash check.
        (self.folder / "evaluation/report.html").write_bytes(b"changed")
        self.assertIn("검증된".encode(), report)
        with self.assertRaises(artifact_store.ResultsUnavailable):
            read_result(self.run)

    def test_comparison_tampering_is_rejected(self):
        self.write_complete()
        path = self.folder / "evaluation/comparison.json"
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaises(artifact_store.ResultsUnavailable):
            read_result(self.run)

    def test_new_json_report_requires_exact_comparison_digest(self):
        self.write_complete()
        manifest_path = self.folder / "evaluation/manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        manifest.update(report_format="comparison-json-v1", report="comparison.json")
        manifest["artifact_sha256"].pop("report.html")
        manifest_path.write_text(json.dumps(manifest))
        (self.folder / "evaluation/report.html").unlink()
        self.assertIsNone(read_result(self.run)[2])
        comparison_path = self.folder / "evaluation/comparison.json"
        comparison_path.write_bytes(comparison_path.read_bytes() + b" ")
        with self.assertRaises(artifact_store.ResultsUnavailable):
            read_result(self.run)

    def test_legacy_certificate_binds_manifest_and_verified_report_hash(self):
        report = self.write_complete()
        manifest_path = self.folder / "evaluation/manifest.json"
        original = manifest_path.read_bytes()
        expected_manifest, expected_report = (
            sha256(original).hexdigest(),
            sha256(report).hexdigest(),
        )
        (self.folder / "evaluation/report.html").unlink()

        def certificate(**kwargs):
            matched = kwargs == {
                "run_id": self.run.id,
                "manifest_sha256": expected_manifest,
                "report_sha256": expected_report,
            }
            return Mock(exists=Mock(return_value=matched))

        with patch(
            "apps.evaluations.services.EvaluationLegacyReportVerification.objects.filter",
            side_effect=certificate,
        ):
            self.assertIsNone(read_result(self.run)[2])
            manifest_path.write_bytes(original + b" ")
            with self.assertRaises(artifact_store.ResultsUnavailable):
                read_result(self.run)
            manifest = json.loads(original)
            manifest["artifact_sha256"]["report.html"] = "0" * 64
            manifest_path.write_text(json.dumps(manifest))
            with self.assertRaises(artifact_store.ResultsUnavailable):
                read_result(self.run)

    def test_legacy_unmigrated_html_still_verified(self):
        report = self.write_complete()
        self.assertEqual(read_result(self.run)[2], report)
        (self.folder / "evaluation/report.html").write_bytes(b"altered")
        with self.assertRaises(artifact_store.ResultsUnavailable):
            read_result(self.run)

    def test_runtime_checks_database_without_claiming_execution(self):
        with patch(
            "apps.evaluations.prefect_client.request_json",
            return_value={
                "id": str(uuid4()),
                "flow_id": str(uuid4()),
                "name": "answer-evaluation",
                "paused": False,
            },
        ):
            value = inspect_runtime()
        self.assertEqual(value["status"], "PASS")
        self.assertEqual(value["storage_transport"], "database")
        self.assertFalse(value["shared_volume_identity_verified"])
        self.assertFalse(value["evaluation_executed"])
        self.assertEqual(value["checks"]["result_artifact"], "NOT_CHECKED")

    def assert_legacy_file_rejected(self, run_id):
        with self.assertRaises(artifact_store.ResultsUnavailable):
            artifact_store.read_artifact(run_id, "request.json")

    def test_symlinked_file_and_run_directory_are_rejected(self):
        private = self.root / "private"
        private.write_bytes(b"private bytes")
        (self.folder / "request.json").symlink_to(private)
        self.assert_legacy_file_rejected(self.run.id)
        alias_id = uuid4()
        (self.results / str(alias_id)).symlink_to(self.folder, target_is_directory=True)
        self.assert_legacy_file_rejected(alias_id)

    def test_missing_and_oversized_files_fail_without_writes(self):
        self.assert_legacy_file_rejected(self.run.id)
        path = self.folder / "request.json"
        with path.open("wb") as output:
            output.truncate(MAX_FILE_BYTES + 1)
        self.assertEqual(path.stat().st_size, MAX_FILE_BYTES + 1)

    def test_fifo_is_rejected_without_blocking(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("FIFO guard is exercised by Linux CI")
        os.mkfifo(self.folder / "request.json")
        self.assert_legacy_file_rejected(self.run.id)


class LegacyReviewTests(ReviewFixture, TestCase):
    def test_report_review_quality_and_baseline_use_legacy_files(self):
        response = self.client.get(self.url + "/report")
        self.assertEqual(response.status_code, 410)
        self.review()
        self.promote()

    def test_report_corruption_is_not_served(self):
        (self.root / str(self.run.id) / "evaluation/report.html").write_bytes(b"unverified")
        response = self.client.get(self.url + "/report")
        self.assertEqual(response.status_code, 410)
        self.assertNotIn(b"unverified", response.content)
