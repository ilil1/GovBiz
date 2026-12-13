"""Git으로 공유하는 실제 검토 이력의 무결성·기존 환경 보존을 검증한다."""

import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import ANY, patch
from uuid import uuid4

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.utils.dateparse import parse_datetime
from rest_framework.test import APIClient

from . import quality
from .authentication import CoreSessionAuthentication
from .catalog import public_datasets
from .execution_spec import digest
from .management.commands import bootstrap_local_reviews as seed
from .models import (
    EvaluationArtifact,
    EvaluationArtifactImportProof,
    EvaluationBaseline,
    EvaluationBaselineChange,
    EvaluationBudget,
    EvaluationCaseReview,
    EvaluationLegacyReportVerification,
    EvaluationRun,
    FixtureReview,
    QualityAssessment,
)
from .quality import quality_pass
from .review_eligibility import current_approval
from .reviews import baseline_choices, review_material
from .services import ResultsUnavailable, read_result

CURRENT_RUN = "628ae52a-f417-4b53-b400-d90405e6a7d8"
PREVIOUS_RUN = "ec068da7-8d59-46fb-a8e4-2ab42dc39efe"


class SeedFileTests(SimpleTestCase):
    def test_git_seed_has_only_review_history_and_no_personal_account(self):
        document, files = seed.load_seed()
        self.assertEqual(len(document["records"]), 24)
        self.assertEqual(len(files), 12)
        self.assertEqual(document["source_run_id"], CURRENT_RUN)
        self.assertIn(f"{CURRENT_RUN}/capture/capture.json", files)
        self.assertIn(f"{CURRENT_RUN}/reference-capture.json", files)
        for record in document["records"]:
            self.assertIn(record["model"], seed.MODELS)
            self.assertFalse({"password", "email", "session_key"} & record["fields"].keys())
            model = apps.get_model(record["model"])
            fields = {*model._meta.fields, *model._meta.many_to_many}
            self.assertFalse(record["fields"].keys() - {field.name for field in fields})
        raw = json.dumps(document).encode() + b"".join(files.values())
        for forbidden in (
            b"admin@govbiz.local",
            b"OPENAI_API_KEY",
            b"LLMOPS_BUDGET_TOKEN",
            b"govbiz_session",
        ):
            self.assertNotIn(forbidden, raw)

    def test_tampered_artifact_cannot_be_imported(self):
        document, _ = seed.load_seed()
        document["artifacts"][0]["sha256"] = "0" * 64
        with patch.object(seed.json, "loads", return_value=document):
            with self.assertRaisesMessage(CommandError, "integrity check failed"):
                seed.load_seed()

    def test_legacy_report_verification_must_match_seed_manifest(self):
        document, _ = seed.load_seed()
        document["legacy_reports"][0]["report_sha256"] = "0" * 64
        with patch.object(
            seed.json,
            "loads",
            side_effect=lambda raw: (
                document
                if isinstance(raw, str) and '"records"' in raw
                else json._default_decoder.decode(
                    raw.decode("utf-8") if isinstance(raw, bytes) else raw
                )
            ),
        ):
            with self.assertRaisesMessage(CommandError, "legacy report verification"):
                seed.load_seed()

    def test_accounts_and_unsafe_artifact_paths_are_rejected(self):
        document, _ = seed.load_seed()
        invalid = deepcopy(document)
        invalid["records"][0]["model"] = "auth.user"
        with patch.object(seed.json, "loads", return_value=invalid):
            with self.assertRaisesMessage(CommandError, "review records only"):
                seed.load_seed()
        invalid = deepcopy(document)
        invalid["artifacts"][0]["file"] = "../../secret"
        with patch.object(seed.json, "loads", return_value=invalid):
            with self.assertRaisesMessage(CommandError, "artifact path"):
                seed.load_seed()

    def test_incomplete_live_history_and_missing_reference_are_rejected(self):
        document, _ = seed.load_seed()
        for field, value in (
            ("status", "RUNNING"),
            ("model_api_calls", 0),
            ("reference_config", {"run_id": "unknown"}),
        ):
            with self.subTest(field=field):
                invalid = deepcopy(document)
                run = next(item for item in invalid["records"] if item["pk"] == CURRENT_RUN)
                run["fields"][field] = value
                with patch.object(seed.json, "loads", return_value=invalid):
                    with self.assertRaises(CommandError):
                        seed.load_seed()
        for change in ("missing", "duplicate"):
            with self.subTest(change=change):
                invalid = deepcopy(document)
                if change == "missing":
                    invalid["artifacts"].pop(0)
                else:
                    invalid["artifacts"].append(invalid["artifacts"][0])
                with patch.object(seed.json, "loads", return_value=invalid):
                    with self.assertRaisesMessage(CommandError, "review artifacts"):
                        seed.load_seed()

    @override_settings(LLMOPS_LOCAL_SEED_ENABLED=False)
    def test_local_startup_initializes_empty_schema_without_importing_historical_calls(self):
        with (
            patch.object(seed, "connection") as db,
            patch.object(seed, "call_command") as migrate,
            patch.object(seed, "import_seed") as load,
        ):
            db.vendor = "mysql"
            db.cursor.return_value.__enter__.return_value.fetchone.return_value = (1,)
            db.introspection.table_names.return_value = []
            call_command("bootstrap_local_reviews", "--allow-schema-only")
            migrate.assert_called_once_with("migrate_deployment", stdout=ANY, verbosity=1)
            load.assert_not_called()

    @override_settings(LLMOPS_LOCAL_SEED_ENABLED=False)
    def test_not_enabled_in_other_environments(self):
        with self.assertRaisesMessage(CommandError, "explicitly enabled"):
            call_command("bootstrap_local_reviews")


@override_settings(LLMOPS_ARTIFACT_URL="", CORE_ACCOUNT_NAMESPACE="")
class LocalReviewSeedTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        override = override_settings(LLMOPS_RESULTS_DIR=self.root)
        override.enable()
        self.addCleanup(override.disable)
        self.document, self.files = seed.load_seed()

    def test_import_preserves_human_decisions_hashes_and_timestamps(self):
        self.assertEqual(seed.import_seed(), "SHARED_REVIEWS_IMPORTED_REVIEW_REQUIRED")
        self.assertEqual(EvaluationArtifact.objects.count(), 12)
        proof = EvaluationArtifactImportProof.objects.get(pk=1)
        self.assertTrue(proof.complete)
        self.assertEqual(proof.inventory, [])
        self.assertEqual(proof.inventory_sha256, sha256(b"[]").hexdigest())
        self.assertEqual(EvaluationLegacyReportVerification.objects.count(), 2)
        self.assertFalse(EvaluationArtifact.objects.filter(name="evaluation/report.html").exists())
        self.assertEqual(list(self.root.iterdir()), [])
        run = EvaluationRun.objects.get(pk=CURRENT_RUN)
        self.assertEqual(str(run.pk), self.document["source_run_id"])
        self.assertEqual(EvaluationRun.objects.count(), 2)
        self.assertEqual(EvaluationCaseReview.objects.count(), 12)
        self.assertEqual(FixtureReview.objects.count(), 2)
        self.assertEqual(QualityAssessment.objects.count(), 3)
        for record in self.document["records"]:
            if record["model"] != "evaluations.evaluationcasereview":
                continue
            saved = EvaluationCaseReview.objects.get(pk=record["pk"])
            self.assertEqual(saved.comment, record["fields"]["comment"])
            self.assertEqual(saved.created_at, parse_datetime(record["fields"]["created_at"]))
        baseline = EvaluationBaseline.objects.get()
        self.assertEqual(baseline.version, 2)
        self.assertEqual(baseline.review.run_id, run.pk)
        self.assertEqual(run.execution_mode, "live")
        self.assertEqual(run.model_api_calls, 6)
        self.assertEqual(str(run.baseline_review.run_id), PREVIOUS_RUN)
        self.assertEqual(run.baseline_version, 1)
        self.assertEqual(EvaluationBaselineChange.objects.count(), 2)
        change = EvaluationBaselineChange.objects.get(version=2)
        self.assertEqual(str(change.previous_review.run_id), PREVIOUS_RUN)
        self.assertEqual(change.review_id, baseline.review_id)
        self.assertTrue(current_approval(baseline.review, run))
        self.assertFalse(quality_pass(run))
        self.assertEqual(
            [case["case_id"] for case in review_material(run)["cases"]],
            ["H01", "H02", "H03", "H04", "H05", "H06"],
        )
        read_result(run)
        material = review_material(run)
        self.assertEqual(material["recorded_model"], "gpt-6-luna")
        self.assertEqual(
            material["capture_sha256"],
            "beeabad9669554ab643a7cbd0e0682d977823c9fa06623a0a6c8c9b3e7b2d2e1",
        )
        previous = EvaluationRun.objects.get(pk=PREVIOUS_RUN)
        read_result(previous)
        self.assertTrue(current_approval(previous.reviews.first(), previous))
        self.assertFalse(quality_pass(previous))
        for record in self.document["records"]:
            if record["model"] != "evaluations.qualityassessment":
                continue
            saved = QualityAssessment.objects.get(pk=record["pk"])
            for field in ("status", "inputs", "input_sha256", "policy", "policy_sha256"):
                self.assertEqual(getattr(saved, field), record["fields"][field])
            self.assertEqual(saved.created_at, parse_datetime(record["fields"]["created_at"]))
        reviewer = get_user_model().objects.get(username=self.document["reviewer"])
        self.assertFalse(reviewer.is_active or reviewer.is_staff or reviewer.has_usable_password())
        self.assertEqual(reviewer.email, "")
        self.assertFalse(EvaluationBudget.objects.exists())
        client = APIClient()
        client.force_authenticate(get_user_model().objects.create_user("core:2", is_staff=True))
        response = client.get(f"/api/v1/ops/evaluations/{run.id}/review")
        self.assertEqual(response.status_code, 200)
        state = response.json()
        self.assertEqual(state["quality"]["status"], "NEEDS_REVIEW")
        self.assertFalse(state["quality"]["is_current"])
        self.assertTrue(state["approval_current"])
        self.assertTrue(state["baseline_requires_review"])
        self.assertFalse(state["can_promote"])

    def current_assessment_document(self):
        # Test-only current verdict fixture; never rewrite the shared historical seed.
        document = deepcopy(self.document)
        for record in document["records"]:
            if record["model"] == "evaluations.qualityassessment":
                fields = record["fields"]
                fields["policy"] = quality.current_policy()
                fields["policy_sha256"] = digest(fields["policy"])
                fields["inputs"]["policy"] = fields["policy"]
                fields["inputs"]["assessment_code_sha256"] = sha256(
                    Path(quality.__file__).read_bytes()
                ).hexdigest()
                fields["input_sha256"] = digest(fields["inputs"])
        return document

    def test_current_assessment_remains_usable_without_creating_new_history(self):
        document = self.current_assessment_document()
        with patch.object(seed, "load_seed", return_value=(document, self.files)):
            self.assertEqual(seed.import_seed(), "SHARED_REVIEWS_IMPORTED")
        run = EvaluationRun.objects.get(pk=CURRENT_RUN)
        self.assertTrue(quality_pass(run))
        self.assertIn(run.dataset_id, baseline_choices())
        self.assertEqual(QualityAssessment.objects.count(), 3)
        self.assertEqual(EvaluationBaselineChange.objects.count(), 2)

    @patch("apps.evaluations.services.require_new_dataset", new=lambda dataset_id: None)
    @patch("apps.evaluations.prefect_client.create_run")
    def test_code_outdated_history_cannot_be_selected_promoted_or_submitted(self, create):
        seed.import_seed()
        run = EvaluationRun.objects.get(pk=CURRENT_RUN)
        baseline = EvaluationBaseline.objects.get()
        self.assertNotIn(run.dataset_id, baseline_choices())
        client = APIClient()
        client.force_authenticate(get_user_model().objects.create_user("core:2", is_staff=True))
        self.assertEqual(
            client.post(
                f"/api/v1/ops/evaluations/{run.id}/baseline",
                {"review_id": baseline.review_id, "baseline_version": baseline.version},
                format="json",
            ).status_code,
            409,
        )
        datasets = client.get("/api/v1/ops/evaluation-catalog").json()["datasets"]
        self.assertNotIn(run.dataset_id, [item["id"] for item in datasets])
        dataset = next(item for item in public_datasets() if item["id"] == run.dataset_id)
        response = client.post(
            "/api/v1/ops/evaluations",
            {
                "request_id": str(uuid4()),
                "dataset_id": run.dataset_id,
                "candidate_capture_id": EvaluationRun.objects.get(
                    pk=PREVIOUS_RUN
                ).candidate_capture_id,
                "reference_capture_id": f"run:{run.id}",
                "baseline_version": baseline.version,
                "execution_profile": dataset["execution_profiles"]["replay"],
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"code": "INVALID_REFERENCE"})
        self.assertEqual(EvaluationRun.objects.count(), 2)
        create.assert_not_called()

    def test_restart_keeps_revoked_baseline_and_local_changes(self):
        seed.import_seed()
        baseline = EvaluationBaseline.objects.get()
        baseline.review = None
        baseline.version += 1
        baseline.save()
        path = self.root / self.document["source_run_id"] / "request.json"
        path.parent.mkdir()
        path.write_bytes(b"local-change")
        with patch.object(seed, "load_seed", side_effect=AssertionError("must not reread seed")):
            self.assertEqual(seed.import_seed(), "EXISTING_DATA_PRESERVED")
        baseline.refresh_from_db()
        self.assertIsNone(baseline.review)
        self.assertEqual(path.read_bytes(), b"local-change")
        self.assertEqual(EvaluationRun.objects.count(), 2)

    def test_existing_budget_only_is_also_preserved(self):
        EvaluationBudget.objects.create(id=1, call_limit=8)
        self.assertEqual(seed.import_seed(), "EXISTING_DATA_PRESERVED")
        self.assertFalse(EvaluationRun.objects.exists())
        self.assertEqual(list(self.root.iterdir()), [])

    def test_same_numeric_core_account_does_not_reattribute_original_review(self):
        seed.import_seed()
        request = RequestFactory().get("/api/v1/ops/session")
        request.COOKIES["govbiz_session"] = "synthetic-session"
        with patch(
            "apps.evaluations.authentication.read_core_admin",
            return_value={
                "accountId": 2,
                "email": "teammate@example.invalid",
                "role": "ADMIN",
            },
        ):
            user, _ = CoreSessionAuthentication().authenticate(request)
        self.assertEqual(user.username, "core:2")
        self.assertFalse(EvaluationCaseReview.objects.filter(reviewed_by=user).exists())
        self.assertEqual(
            EvaluationCaseReview.objects.filter(
                reviewed_by__username=self.document["reviewer"],
            ).count(),
            12,
        )

    def test_incompatible_policy_rolls_back_all_rows_and_identical_files_can_retry(self):
        policy = deepcopy(quality.current_policy())
        policy["definition"]["version"] = "next-policy"
        with patch.object(quality, "current_policy", return_value=policy):
            with self.assertRaisesMessage(CommandError, "incompatible"):
                seed.import_seed()
        self.assertFalse(EvaluationRun.objects.exists())
        self.assertFalse(get_user_model().objects.exists())
        self.assertEqual(seed.import_seed(), "SHARED_REVIEWS_IMPORTED_REVIEW_REQUIRED")

    def test_changed_evidence_or_tampered_assessment_cannot_use_code_only_compatibility(self):
        for field, value in (
            ("capture_sha256", "0" * 64),
            ("fixture_review_id", 999),
            ("comparison_sha256", "0" * 64),
            ("assessment_code_sha256", "not-a-code-hash"),
        ):
            with self.subTest(field=field):
                document = deepcopy(self.document)
                assessment = next(
                    item["fields"]
                    for item in document["records"]
                    if item["model"] == "evaluations.qualityassessment"
                    and item["fields"]["run"] == CURRENT_RUN
                )
                assessment["inputs"][field] = value
                assessment["input_sha256"] = digest(assessment["inputs"])
                with patch.object(seed, "load_seed", return_value=(document, self.files)):
                    with self.assertRaisesMessage(CommandError, "incompatible"):
                        seed.import_seed()
                self.assertFalse(EvaluationRun.objects.exists())
        for field, value in (
            ("input_sha256", "0" * 64),
            ("policy_sha256", "0" * 64),
            ("reasons", [{"code": "CASE_UNSUITABLE", "case_id": "H01"}]),
        ):
            with self.subTest(field=field):
                document = deepcopy(self.document)
                assessment = next(
                    item["fields"]
                    for item in document["records"]
                    if item["model"] == "evaluations.qualityassessment"
                    and item["fields"]["run"] == CURRENT_RUN
                )
                assessment[field] = value
                with patch.object(seed, "load_seed", return_value=(document, self.files)):
                    with self.assertRaisesMessage(CommandError, "incompatible"):
                        seed.import_seed()
                self.assertFalse(EvaluationRun.objects.exists())

    def test_current_failure_is_not_replaced_with_a_historical_pass(self):
        document = deepcopy(self.document)
        current = next(
            item
            for item in self.current_assessment_document()["records"]
            if item["model"] == "evaluations.qualityassessment"
            and item["fields"]["run"] == CURRENT_RUN
        )
        current["pk"] = 100
        current["fields"]["status"] = "FAIL"
        current["fields"]["reasons"] = [{"code": "CASE_UNSUITABLE", "case_id": "H01"}]
        document["records"].append(current)
        with patch.object(seed, "load_seed", return_value=(document, self.files)):
            with self.assertRaisesMessage(CommandError, "incompatible"):
                seed.import_seed()
        self.assertFalse(EvaluationRun.objects.exists())

    def test_existing_different_file_is_not_overwritten(self):
        path = self.root / self.document["source_run_id"] / "request.json"
        path.parent.mkdir()
        path.write_bytes(b"existing")
        with self.assertRaisesMessage(CommandError, "nothing was overwritten"):
            seed.import_seed()
        self.assertEqual(path.read_bytes(), b"existing")
        self.assertFalse(EvaluationRun.objects.exists())
        self.assertFalse(get_user_model().objects.exists())

    def test_invalid_live_evidence_rolls_back_without_recreating_approval(self):
        files = dict(self.files)
        files[f"{CURRENT_RUN}/capture/capture.json"] = b"{}"
        with patch.object(seed, "load_seed", return_value=(self.document, files)):
            with self.assertRaises(ResultsUnavailable):
                seed.import_seed()
        self.assertFalse(EvaluationRun.objects.exists())
        self.assertFalse(get_user_model().objects.exists())

    def test_seed_must_select_the_declared_current_run(self):
        document = deepcopy(self.document)
        document["source_run_id"] = PREVIOUS_RUN
        with patch.object(seed, "load_seed", return_value=(document, self.files)):
            with self.assertRaisesMessage(CommandError, "incompatible"):
                seed.import_seed()
        self.assertFalse(EvaluationBaseline.objects.exists())
