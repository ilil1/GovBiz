import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

from django.db import close_old_connections, connection
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase

from .dashboard_reviews import baseline_summary, review_summary
from .execution_spec import digest
from .models import EvaluationBaseline, EvaluationBaselineChange, FixtureReview, QualityAssessment
from .quality import (
    _PREVIOUS_ASSESSMENT_CODE_HASHES,
    _PREVIOUS_POLICY,
    assess,
    assessment_data,
    quality_pass,
    save_fixture_review,
)
from .quality_policy import judge
from .reviews import promote_baseline, review_material
from .services import RequestConflict, ResultsUnavailable
from .test_reviews import ReviewFixture
from .views import FixtureReviewSerializer


class QualityPolicyTests(SimpleTestCase):
    def test_registered_conditions_are_checked_without_a_fixture_approval(self):
        case = {
            "case_id": "TC01",
            "review": "SUITABLE",
            "status_match": False,
            "citation_recall": None,
        }
        self.assertEqual(judge({"fixture_approved": False, "cases": [case]})[0], "FAIL")
        self.assertEqual(judge({"fixture_approved": True, "cases": [case]})[0], "FAIL")
        case["status_match"] = True
        self.assertEqual(judge({"fixture_approved": True, "cases": [case]})[0], "PASS")
        self.assertEqual(judge({"fixture_approved": False, "cases": [case]})[0], "PASS")

    def test_one_critical_failure_is_not_averaged_away(self):
        cases = [
            {"case_id": str(i), "review": "SUITABLE", "status_match": True, "citation_recall": 1}
            for i in range(6)
        ]
        cases[-1]["review"] = "UNSUITABLE"
        status, reasons = judge({"fixture_approved": True, "cases": cases})
        self.assertEqual(status, "FAIL")
        self.assertEqual(reasons, [{"code": "CASE_UNSUITABLE", "case_id": "5"}])
        cases[-1]["review"] = "DEFERRED"
        self.assertEqual(judge({"fixture_approved": True, "cases": cases})[0], "NEEDS_REVIEW")
        cases[-1]["citation_recall"] = 0
        self.assertEqual(judge({"fixture_approved": True, "cases": cases})[0], "FAIL")

    def test_prior_and_current_assessment_reason_labels_keep_their_policy_meaning(self):
        from datetime import UTC, datetime

        item = SimpleNamespace(
            pk=1,
            status="FAIL",
            policy=deepcopy(_PREVIOUS_POLICY),
            policy_sha256="hash",
            input_sha256="input",
            inputs={},
            assessed_by=SimpleNamespace(email="operator"),
            created_at=datetime.now(UTC),
            reasons=[{"code": "STATUS_MISMATCH", "case_id": "Q1"}],
        )
        self.assertIn("검토된", assessment_data(item)["reasons"][0]["message"])
        item.policy = {"definition": {"version": "fixed-evidence-quality-v2"}}
        self.assertIn("등록된", assessment_data(item)["reasons"][0]["message"])


class FixtureReviewRequestTests(SimpleTestCase):
    def test_reason_is_optional_only_for_approval(self):
        payload = {
            "fixture_sha256": "a" * 64,
            "case_ids": ["TC01"],
            "rubric_version": "fixture-reference-review-v1",
            "fixture_version": 0,
        }
        for value in (None, "", "   "):
            data = {**payload, "decision": "APPROVED"}
            if value is not None:
                data["comment"] = value
            serializer = FixtureReviewSerializer(data=data)
            self.assertTrue(serializer.is_valid(), serializer.errors)
            self.assertEqual(serializer.validated_data["comment"], "")
        for decision in ("CHANGES_REQUESTED", "DEFERRED"):
            for value in (None, "", "   "):
                data = {**payload, "decision": decision}
                if value is not None:
                    data["comment"] = value
                serializer = FixtureReviewSerializer(data=data)
                self.assertFalse(serializer.is_valid())
                self.assertIn("comment", serializer.errors)
            serializer = FixtureReviewSerializer(
                data={**payload, "decision": decision, "comment": "확인 필요"}
            )
            self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_direct_service_call_rejects_blank_reason_before_accessing_results(self):
        for decision in ("CHANGES_REQUESTED", "DEFERRED"):
            with self.subTest(decision=decision), self.assertRaises(ValueError):
                save_fixture_review(None, None, decision, "  ", "a" * 64, [], "v1", 0)


class QualityTests(ReviewFixture, TestCase):
    def state(self):
        return self.client.get(self.url + "/review").json()

    def post_review(self, state, decision, *, case=False, index=0):
        payload = {
            "decision": decision,
            "comment": "검토 기록",
            "capture_sha256": state["material"]["capture_sha256"],
            "fixture_sha256": state["material"]["fixture_sha256"],
            "rubric_version": state["rubric"]["version"],
            "review_version": state["review_version"],
        }
        if case:
            payload["case_id"] = state["material"]["cases"][index]["case_id"]
        path = "/case-review" if case else "/review"
        return self.client.post(self.url + path, payload, format="json")

    def test_each_case_save_assesses_and_invalidates_the_previous_approval(self):
        self.promote()
        state = self.state()
        for decision, expected in [
            ("DEFERRED", "NEEDS_REVIEW"),
            ("UNSUITABLE", "FAIL"),
            ("SUITABLE", "PASS"),
        ]:
            before = state["quality"]["history"]
            response = self.post_review(state, decision, case=True)
            self.assertEqual(response.status_code, 200)
            state = response.json()
            self.assertTrue(state["quality"]["is_current"])
            self.assertEqual(state["quality"]["status"], expected)
            self.assertEqual(state["quality"]["history"][1:], before)
            self.assertEqual(state["can_approve"], expected == "PASS")
            self.assertFalse(state["approval_current"])
            self.assertFalse(state["is_baseline"])
            self.assertFalse(state["can_promote"])
        self.assertEqual(self.post_review(state, "APPROVED").status_code, 200)
        self.assertTrue(self.state()["can_promote"])

    def test_pending_questions_are_assessed_on_each_save_without_automatic_approval(self):
        material = review_material(self.run)
        material["cases"].append({**material["cases"][0], "case_id": "E02"})
        with (
            patch("apps.evaluations.reviews.review_material", return_value=material),
            patch("apps.evaluations.views.review_material", return_value=material),
            patch(
                "apps.evaluations.review_eligibility.get_dataset",
                return_value={
                    "case_ids": ["E01", "E02"],
                    "fixture_sha256": material["fixture_sha256"],
                },
            ),
        ):
            state = self.post_review(self.state(), "SUITABLE", case=True).json()
            self.assertEqual(state["quality"]["status"], "NEEDS_REVIEW")
            self.assertEqual(state["quality"]["history"][0]["reasons"][0]["case_id"], "E02")
            self.assertFalse(state["can_approve"])
            result = self.post_review(state, "SUITABLE", case=True, index=1).json()
            self.assertEqual(result["quality"]["status"], "PASS")
            self.assertEqual(len(result["quality"]["history"]), 2)
            self.assertTrue(result["can_approve"])
            self.assertFalse(result["approval_current"])

    def test_missing_required_citation_prevents_approval_even_if_all_answers_are_suitable(self):
        material = review_material(self.run)
        material["cases"][0]["cited_orders"] = []
        material["cases"][0]["expected_citation_orders"] = [0]
        with (
            patch("apps.evaluations.reviews.review_material", return_value=material),
            patch("apps.evaluations.views.review_material", return_value=material),
        ):
            state = self.post_review(self.state(), "SUITABLE", case=True).json()
            self.assertEqual(state["quality"]["status"], "FAIL")
            self.assertFalse(state["can_approve"])
            self.assertEqual(self.post_review(state, "APPROVED").status_code, 409)
            self.assertFalse(self.run.reviews.exists())
            self.assertEqual(self.post_review(state, "CHANGES_REQUESTED").status_code, 200)

    def test_failed_assessment_rolls_back_case_review_version_and_baseline(self):
        self.promote()
        before = self.state()
        with patch("apps.evaluations.reviews.assess", side_effect=ResultsUnavailable):
            response = self.post_review(before, "DEFERRED", case=True)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.state(), before)

    def test_legacy_review_previews_without_writing_and_assesses_on_approval(self):
        self.post_review(self.state(), "SUITABLE", case=True)
        self.run.assessments.all().delete()
        state = self.state()
        self.assertEqual(state["quality"]["preview"]["status"], "PASS")
        self.assertTrue(state["can_approve"])
        self.assertFalse(state["can_promote"])
        self.assertFalse(self.run.assessments.exists())
        approved = self.post_review(state, "APPROVED").json()
        self.assertIsNone(approved["quality"]["preview"])
        self.assertEqual(approved["quality"]["status"], "PASS")
        self.assertTrue(approved["can_promote"])
        self.assertEqual(self.run.assessments.count(), 1)

    def test_different_scope_blocks_review_and_quality_even_with_matching_artifact_hash(self):
        current = self.state()
        folder = self.root / str(self.run.id) / "evaluation"
        path = folder / "comparison.json"
        comparison = json.loads(path.read_bytes())
        comparison["scope"] = "full-rag"
        path.write_text(json.dumps(comparison))
        manifest_path = folder / "manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        manifest["artifact_sha256"]["comparison.json"] = sha256(path.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest))
        blocked = self.state()
        self.assertIsNone(blocked["material"])
        self.assertFalse(blocked["can_approve"])
        self.assertFalse(blocked["can_promote"])
        self.assertEqual(
            self.client.post(
                self.url + "/quality",
                {
                    "input_sha256": current["quality"]["input_sha256"],
                },
                format="json",
            ).status_code,
            503,
        )
        self.assertFalse(QualityAssessment.objects.exists())

    def fixture_payload(self, decision="APPROVED"):
        state = self.state()
        return {
            "decision": decision,
            "comment": "테스트 자료 검토: 실제 품질 승인이 아님",
            "fixture_sha256": state["material"]["fixture_sha256"],
            "case_ids": [case["case_id"] for case in state["material"]["cases"]],
            "rubric_version": state["quality"]["fixture_rubric_version"],
            "fixture_version": state["quality"]["fixture_version"],
        }

    def seed_legacy_fixture_review(self, payload):
        return save_fixture_review(self.run, self.user, **payload)

    def test_retired_fixture_endpoint_does_not_change_existing_records_or_baseline(self):
        self.promote()
        before = self.state()
        response = self.client.post(
            self.url + "/fixture-review", self.fixture_payload(), format="json"
        )
        self.assertEqual(response.status_code, 410)
        self.assertEqual(response.json()["code"], "FIXTURE_REVIEW_REMOVED")
        self.assertEqual(self.state(), before)
        self.assertFalse(FixtureReview.objects.exists())

    def test_current_v1_pass_keeps_baseline_without_fabricating_a_v2_assessment(self):
        self.seed_legacy_fixture_review(self.fixture_payload())
        self.promote()
        current = QualityAssessment.objects.get(run=self.run)
        prior_inputs = {
            **current.inputs,
            "policy": deepcopy(_PREVIOUS_POLICY),
            "assessment_code_sha256": _PREVIOUS_ASSESSMENT_CODE_HASHES[0],
        }
        prior = QualityAssessment.objects.create(
            run=self.run,
            policy=deepcopy(_PREVIOUS_POLICY),
            policy_sha256=digest(_PREVIOUS_POLICY),
            inputs=prior_inputs,
            input_sha256=digest(prior_inputs),
            status="PASS",
            reasons=[],
            assessed_by=self.user,
        )
        current.delete()
        state = self.state()
        self.assertFalse(state["quality"]["is_current"])
        self.assertEqual(
            state["quality"]["compatible_prior_pass"],
            {
                "assessment_id": prior.pk,
                "input_sha256": prior.input_sha256,
                "policy_version": "fixed-evidence-quality-v1",
            },
        )
        self.assertTrue(state["can_promote"])
        self.assertFalse(state["baseline_requires_review"])
        self.assertTrue(quality_pass(self.run))
        self.assertEqual(baseline_summary(self.run, self.user, state)["status"], "active")
        dashboard = review_summary(review_material(self.run), state)
        self.assertTrue(dashboard["compatible_prior_pass"])
        self.assertEqual(dashboard["quality"], "STALE")
        self.assertFalse(dashboard["reference_review_required"])
        self.assertEqual(QualityAssessment.objects.count(), 1)
        self.assertEqual(self.calculate()["status"], "PASS")
        self.assertEqual(QualityAssessment.objects.count(), 2)
        prior.refresh_from_db()
        self.assertEqual(prior.inputs, prior_inputs)

    def test_stale_v1_code_or_changed_inputs_are_not_revived(self):
        self.seed_legacy_fixture_review(self.fixture_payload())
        self.review()
        current = QualityAssessment.objects.get(run=self.run)
        prior_inputs = {
            **current.inputs,
            "policy": deepcopy(_PREVIOUS_POLICY),
            "assessment_code_sha256": (
                "56ddf9a5d7c05f579ac55dc40257b7a4c0f9821f9a9ca4c992b78f573ca3b202"
            ),
        }
        prior = QualityAssessment.objects.create(
            run=self.run,
            policy=deepcopy(_PREVIOUS_POLICY),
            policy_sha256=digest(_PREVIOUS_POLICY),
            inputs=prior_inputs,
            input_sha256=digest(prior_inputs),
            status="PASS",
            reasons=[],
            assessed_by=self.user,
        )
        current.delete()
        self.assertIsNone(self.state()["quality"]["compatible_prior_pass"])
        self.assertFalse(quality_pass(self.run))
        prior_inputs["assessment_code_sha256"] = _PREVIOUS_ASSESSMENT_CODE_HASHES[0]
        prior_inputs["capture_sha256"] = "stale-capture"
        prior.inputs = prior_inputs
        prior.input_sha256 = digest(prior_inputs)
        prior.save(update_fields=["inputs", "input_sha256"])
        self.assertIsNone(self.state()["quality"]["compatible_prior_pass"])
        self.assertFalse(quality_pass(self.run))

    def calculate(self):
        response = self.client.post(
            self.url + "/quality",
            {
                "input_sha256": self.state()["quality"]["input_sha256"],
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        return response.json()["quality"]

    def test_completed_legacy_run_is_unassessed_until_explicit_action(self):
        state = self.state()["quality"]
        self.assertEqual(state["status"], "NOT_EVALUATED")
        self.assertEqual(state["history"], [])
        result = self.calculate()
        self.assertEqual(result["status"], "NEEDS_REVIEW")
        self.assertEqual(
            {item["code"] for item in result["history"][0]["reasons"]},
            {"CASE_REVIEW_REQUIRED"},
        )
        self.run.refresh_from_db()
        self.assertEqual(self.run.status, "COMPLETED")
        self.assertEqual(self.run.execution_spec, {})

    def test_answer_reviews_allow_assessment_without_inventing_fixture_approval(self):
        state = self.state()
        for case in state["material"]["cases"]:
            response = self.client.post(
                self.url + "/case-review",
                {
                    "case_id": case["case_id"],
                    "decision": "SUITABLE",
                    "comment": "답변만 확인",
                    "capture_sha256": state["material"]["capture_sha256"],
                    "fixture_sha256": state["material"]["fixture_sha256"],
                    "rubric_version": state["rubric"]["version"],
                    "review_version": state["review_version"],
                },
                format="json",
            )
            state = response.json()
        self.assertEqual(self.calculate()["status"], "PASS")
        self.assertFalse(FixtureReview.objects.exists())
        self.assertFalse(self.state()["can_promote"])
        self.assertFalse(self.state()["approval_current"])

    def test_idempotent_assessment_and_fixture_retry_preserve_author_and_history(self):
        payload = self.fixture_payload()
        first = self.seed_legacy_fixture_review(payload)
        repeated = self.seed_legacy_fixture_review(payload)
        self.assertEqual(first.pk, repeated.pk)
        self.assertEqual(self.calculate(), self.calculate())
        self.assertEqual(FixtureReview.objects.count(), 1)
        self.assertEqual(QualityAssessment.objects.count(), 1)
        with self.assertRaises(RequestConflict):
            self.seed_legacy_fixture_review({**payload, "decision": "DEFERRED"})

    def test_stale_hash_and_unknown_cases_are_rejected(self):
        payload = self.fixture_payload()
        for changes in [
            {"fixture_sha256": "0" * 64},
            {"case_ids": ["unknown"]},
            {"rubric_version": "future"},
        ]:
            with self.assertRaises(RequestConflict):
                self.seed_legacy_fixture_review({**payload, **changes})
        old_hash = self.state()["quality"]["input_sha256"]
        self.seed_legacy_fixture_review(payload)
        self.assertEqual(
            self.client.post(
                self.url + "/quality", {"input_sha256": old_hash}, format="json"
            ).status_code,
            409,
        )
        self.assertFalse(QualityAssessment.objects.exists())

    def test_empty_approval_preserves_review_and_baseline_change_history(self):
        self.promote()
        payload = self.fixture_payload()
        payload["comment"] = ""
        first = self.seed_legacy_fixture_review(payload)
        self.assertEqual(first.comment, "")
        self.assertIsNone(EvaluationBaseline.objects.get(pk=self.dataset).review_id)
        self.assertEqual(
            EvaluationBaselineChange.objects.latest("version").reason, "평가 기준 자료 검토 변경"
        )
        repeated = self.seed_legacy_fixture_review(payload)
        self.assertEqual(repeated.pk, first.pk)
        self.assertEqual(FixtureReview.objects.count(), 1)

    def test_fixture_revocation_invalidates_pass_and_baseline_without_erasing_history(self):
        self.promote()
        original = deepcopy(QualityAssessment.objects.get().inputs)
        self.seed_legacy_fixture_review(self.fixture_payload("CHANGES_REQUESTED"))
        state = self.state()
        self.assertFalse(state["quality"]["is_current"])
        self.assertFalse(state["can_promote"])
        self.assertIsNone(EvaluationBaseline.objects.get(pk=self.dataset).review_id)
        self.assertEqual(QualityAssessment.objects.get().inputs, original)
        self.assertEqual(QualityAssessment.objects.get().status, "PASS")
        self.assertFalse(quality_pass(self.run))
        self.assertEqual(self.calculate()["status"], "PASS")

    def test_changed_policy_requires_new_assessment_and_keeps_prior_snapshot(self):
        self.review()
        original = QualityAssessment.objects.get()
        policy = deepcopy(original.policy)
        policy["definition"]["version"] = "next-policy"
        with patch("apps.evaluations.quality.current_policy", return_value=policy):
            self.assertFalse(quality_pass(self.run))
            self.assertFalse(self.state()["quality"]["is_current"])
            self.assertEqual(self.calculate()["status"], "PASS")
            self.assertEqual(QualityAssessment.objects.count(), 2)
        original.refresh_from_db()
        self.assertNotEqual(original.policy["definition"]["version"], "next-policy")

    def test_baseline_api_rejects_approval_without_current_quality_pass(self):
        review = self.review().json()["reviews"][0]
        QualityAssessment.objects.all().delete()
        response = self.client.post(
            self.url + "/baseline",
            {"review_id": review["id"], "baseline_version": 0},
            format="json",
        )
        self.assertEqual(response.status_code, 409)
        self.assertFalse(self.state()["can_promote"])

    def test_corrupt_results_are_not_quality_failure_or_current_pass(self):
        self.promote()
        (self.root / str(self.run.pk) / "evaluation/comparison.json").write_text("broken")
        state = self.state()
        self.assertEqual(state["quality"]["status"], "NOT_EVALUATED")
        self.assertIsNone(state["quality"]["input_sha256"])
        self.assertFalse(state["can_promote"])
        self.assertEqual(state["quality"]["history"][0]["status"], "PASS")

    def test_fixture_change_rolls_back_when_baseline_audit_write_fails(self):
        self.promote()
        payload = self.fixture_payload("DEFERRED")
        before = self.state()
        with patch(
            "apps.evaluations.baselines.EvaluationBaselineChange.objects.create",
            side_effect=RuntimeError,
        ):
            with self.assertRaises(RuntimeError):
                self.seed_legacy_fixture_review(payload)
        self.assertEqual(self.state(), before)


class ConcurrentQualityTests(ReviewFixture, TransactionTestCase):
    def test_fixture_revocation_racing_promotion_cannot_leave_an_invalid_baseline(self):
        state = self.client.get(self.url + "/review").json()
        save_fixture_review(
            self.run,
            self.user,
            "APPROVED",
            "과거 기준 확인",
            state["material"]["fixture_sha256"],
            [case["case_id"] for case in state["material"]["cases"]],
            state["quality"]["fixture_rubric_version"],
            state["quality"]["fixture_version"],
        )
        review = self.review().json()["reviews"][0]
        material = review_material(self.run)
        fixture = FixtureReview.objects.get()
        barrier = Barrier(2)

        def action(kind):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                if kind == "revoke":
                    save_fixture_review(
                        self.run,
                        self.user,
                        "DEFERRED",
                        "근거 재검토",
                        material["fixture_sha256"],
                        fixture.case_ids,
                        fixture.rubric_version,
                        fixture.version,
                    )
                else:
                    try:
                        promote_baseline(self.run, self.user, review["id"], 0)
                    except RequestConflict:
                        pass
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(action, ["revoke", "promote"]))
        self.assertIsNone(EvaluationBaseline.objects.get(pk=self.dataset).review_id)
        self.assertFalse(quality_pass(self.run))

    def test_concurrent_assessment_stores_one_record(self):
        state = self.client.get(self.url + "/review").json()["quality"]
        barrier = Barrier(2)

        def action(_):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return assess(self.run, self.user, state["input_sha256"]).pk
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(action, range(2)))
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(QualityAssessment.objects.count(), 1)


class QualityMigrationTests(TransactionTestCase):
    def test_existing_run_review_and_baseline_survive_without_invented_quality(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        old = [("evaluations", "0009_execution_spec")]
        try:
            executor.migrate(old)
            apps = executor.loader.project_state(old).apps
            user = apps.get_model("auth", "User").objects.create(username="legacy")
            run = apps.get_model("evaluations", "EvaluationRun").objects.create(
                requested_by_id=user.pk,
                dataset_id="fixed-context-e01-v1",
                status="COMPLETED",
                execution_spec={"original": True},
                execution_spec_sha256=digest({"original": True}),
            )
            review = apps.get_model("evaluations", "EvaluationReview").objects.create(
                run_id=run.pk,
                reviewed_by_id=user.pk,
                decision="APPROVED",
                comment="과거 검토",
                capture_sha256="a" * 64,
            )
            apps.get_model("evaluations", "EvaluationBaseline").objects.create(
                dataset_id=run.dataset_id,
                review_id=review.pk,
                version=1,
                selected_by_id=user.pk,
            )
            executor = MigrationExecutor(connection)
            executor.migrate(latest)
            apps = executor.loader.project_state(latest).apps
            self.assertEqual(
                apps.get_model("evaluations", "EvaluationRun")
                .objects.get(pk=run.pk)
                .execution_spec,
                {"original": True},
            )
            self.assertEqual(
                apps.get_model("evaluations", "EvaluationBaseline").objects.get().review_id,
                review.pk,
            )
            self.assertFalse(apps.get_model("evaluations", "QualityAssessment").objects.exists())
            self.assertFalse(apps.get_model("evaluations", "FixtureReview").objects.exists())
        finally:
            MigrationExecutor(connection).migrate(latest)
