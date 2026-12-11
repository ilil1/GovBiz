from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from .dashboard import RUN_LIMIT, dashboard_data, generation_config_fingerprint
from .models import EvaluationDataset, EvaluationDatasetRevision, EvaluationRun


def fixed_run(**kwargs):
    cases = ["H01", "H02"]
    comparison = {
        "schema_version": 2,
        "scope": "fixed-answer-context-only",
        "fixture_sha256": "a" * 64,
        "case_ids": cases,
        "candidate_execution": {
            "model": "model-a",
            "capture_sha256": "b" * 64,
            "prompt_sha256": "c" * 64,
        },
        "metrics": [
            {"key": "statusAccuracy", "candidate": 1.0},
            {"key": "referenceCitationRecall", "candidate": 0.0},
            {"key": "meanLatencyMs", "candidate": None},
            {"key": "meanInputTokens", "candidate": 25},
        ],
        "cases": [
            {"case_id": case, "candidate": {"status_match": 1, "citation_recall": 0}}
            for case in cases
        ],
    }
    return EvaluationRun(
        **{
            "id": uuid4(),
            "dataset_id": "test-dataset",
            "status": "COMPLETED",
            "execution_mode": "live",
            "live_config": {"model": "model-a"},
            "created_at": timezone.now(),
            "started_at": timezone.now(),
            "execution_spec": {"evaluation": {"version": "d" * 64}},
            "comparison": comparison,
            **kwargs,
        }
    )


class DashboardAggregationTests(SimpleTestCase):
    def test_allowed_models_are_available_without_fabricating_measurements(self):
        with patch.dict(
            "os.environ",
            {
                "LLMOPS_LIVE_MODEL": "gpt-6-luna",
                "LLMOPS_ALLOWED_MODELS": "gpt-6-luna,gpt-5.6-luna,gpt-5.6-luna",
            },
        ):
            empty = dashboard_data([], 0)
            historical = dashboard_data([fixed_run()], 1)
        self.assertEqual(empty["configured_model"], "gpt-6-luna")
        self.assertEqual(empty["allowed_models"], ["gpt-6-luna", "gpt-5.6-luna"])
        self.assertEqual(empty["series"], [])
        self.assertEqual(historical["allowed_models"], empty["allowed_models"])
        self.assertEqual([series["model"] for series in historical["series"]], ["model-a"])

    def test_only_live_and_live_origin_recovery_count_without_duplicate_answers(self):
        live = fixed_run()
        recovery = fixed_run(execution_mode="recovery", source_run=live, live_config={})
        replay = fixed_run(execution_mode="replay")
        replay_recovery = fixed_run(execution_mode="recovery", source_run=replay)
        failed = fixed_run(status="FAILED")
        data = dashboard_data([recovery, live, replay, replay_recovery, failed], 5)
        self.assertEqual(
            data["excluded"], {"replay": 2, "incomplete": 1, "unverifiable": 0, "duplicate": 1}
        )
        point = data["series"][0]["points"][0]
        self.assertEqual(point["run_id"], str(recovery.id))
        self.assertEqual(point["measured_at"], live.started_at.isoformat())
        self.assertEqual(point["source_run_id"], str(live.id))
        self.assertEqual(data["states"]["failed"], 1)

    def test_judge_and_free_recovery_share_original_measurement_once(self):
        origin = fixed_run(status="FAILED")
        config = {
            "kind": "saved-answer-judgement",
            "source_run_id": str(origin.id),
            "source_spec_sha256": "e" * 64,
            "capture_sha256": "f" * 64,
            "approval_sha256": "1" * 64,
        }
        provenance = {
            "source_run_id": str(origin.id),
            "source_spec_sha256": "e" * 64,
            "source_capture_sha256": "f" * 64,
            "approval_sha256": "1" * 64,
        }
        judge = fixed_run(execution_mode="judge", source_run=origin, recovery_config=config)
        judge.comparison["judge_resume"] = provenance
        recovery = fixed_run(
            execution_mode="recovery",
            source_run=judge,
            recovery_config={"judge_resume": provenance},
        )
        recovery.comparison["judge_resume"] = provenance
        retry = fixed_run(
            execution_mode="recovery",
            source_run=recovery,
            recovery_config={"judge_resume": provenance},
        )
        retry.comparison["judge_resume"] = provenance
        data = dashboard_data([retry, recovery, judge, origin], 4)
        self.assertEqual(data["excluded"]["duplicate"], 2)
        point = data["series"][0]["points"][0]
        self.assertEqual(point["run_id"], str(retry.id))
        self.assertEqual(point["source_run_id"], str(origin.id))
        self.assertEqual(point["measured_at"], origin.started_at.isoformat())
        recovery.comparison["judge_resume"] = {**provenance, "source_run_id": str(uuid4())}
        tampered = dashboard_data([recovery], 1)
        self.assertEqual(tampered["excluded"]["unverifiable"], 1)
        self.assertEqual(tampered["series"], [])

    def test_identical_capture_in_separate_live_runs_counts_both_executions(self):
        first, second = fixed_run(), fixed_run()
        # 독립 실행의 결과 파일이 완전히 같아도 두 번의 측정으로 집계한다.
        self.assertEqual(
            first.comparison["candidate_execution"]["capture_sha256"],
            second.comparison["candidate_execution"]["capture_sha256"],
        )
        data = dashboard_data([second, first], 2)
        self.assertEqual(data["states"]["completed"], 2)
        self.assertEqual(data["excluded"]["duplicate"], 0)
        self.assertEqual(
            {point["run_id"] for point in data["series"][0]["points"]},
            {str(first.id), str(second.id)},
        )

    def test_recovery_of_same_origin_is_counted_once_even_if_capture_hash_differs(self):
        origin = fixed_run()
        recovery = fixed_run(execution_mode="recovery", source_run=origin, live_config={})
        recovery.comparison["candidate_execution"]["capture_sha256"] = "e" * 64
        data = dashboard_data([recovery, origin], 2)
        self.assertEqual(data["states"]["completed"], 2)
        self.assertEqual(data["excluded"]["duplicate"], 1)
        self.assertEqual(
            [point["run_id"] for point in data["series"][0]["points"]], [str(recovery.id)]
        )

    def test_distinct_conditions_for_same_origin_remain_separate(self):
        origin = fixed_run()
        recovery = fixed_run(execution_mode="recovery", source_run=origin, live_config={})
        recovery.comparison["fixture_sha256"] = "e" * 64
        data = dashboard_data([recovery, origin], 2)
        self.assertEqual(len(data["series"]), 2)
        self.assertEqual(data["excluded"]["duplicate"], 0)

    def test_missing_origin_identifier_is_unverifiable(self):
        origin = fixed_run(id=None)
        recovery = fixed_run(execution_mode="recovery", source_run=origin, live_config={})
        data = dashboard_data([origin, recovery], 2)
        self.assertEqual(data["excluded"]["unverifiable"], 2)
        self.assertEqual(data["series"], [])

    def test_stored_response_reassessment_is_excluded_even_if_completed_or_failed(self):
        origin = fixed_run()
        for status in ("COMPLETED", "FAILED", "RUNNING"):
            with self.subTest(status=status):
                reassessment = fixed_run(
                    status=status,
                    execution_mode="recovery",
                    source_run=origin,
                    recovery_config={"reassessment_kind": "stored-response-reassessment"},
                )
                reassessment.execution_spec["evaluation"]["version"] = "e" * 64
                data = dashboard_data([reassessment, origin], 2)
                self.assertEqual(data["excluded"]["replay"], 1)
                self.assertEqual(data["excluded"]["incomplete"], 0)
                self.assertEqual(data["excluded"]["duplicate"], 0)
                self.assertEqual(len(data["series"]), 1)
                self.assertEqual(data["series"][0]["points"][0]["run_id"], str(origin.id))

    def test_recovery_with_invalid_recovery_config_is_unverifiable(self):
        origin = fixed_run()
        for config in (None, [], "invalid"):
            with self.subTest(config=config):
                recovery = fixed_run(
                    execution_mode="recovery", source_run=origin, recovery_config=config
                )
                data = dashboard_data([recovery], 1)
                self.assertEqual(data["excluded"]["unverifiable"], 1)
                self.assertEqual(data["series"], [])

    def test_recovery_chain_uses_original_live_run_and_deduplicates(self):
        origin = fixed_run()
        recovery = fixed_run(execution_mode="recovery", source_run=origin, live_config={})
        later = fixed_run(execution_mode="recovery", source_run=recovery, live_config={})
        data = dashboard_data([later, recovery, origin], 3)
        self.assertEqual(data["excluded"]["duplicate"], 2)
        point = data["series"][0]["points"][0]
        self.assertEqual(point["run_id"], str(later.id))
        self.assertEqual(point["source_run_id"], str(origin.id))
        self.assertEqual(point["measured_at"], origin.started_at.isoformat())

    def test_recovery_of_a_stored_response_reassessment_stays_excluded(self):
        origin = fixed_run()
        reassessment = fixed_run(
            execution_mode="recovery",
            source_run=origin,
            recovery_config={"reassessment_kind": "stored-response-reassessment"},
        )
        later = fixed_run(execution_mode="recovery", source_run=reassessment)
        data = dashboard_data([later, origin], 2)
        self.assertEqual(data["excluded"]["replay"], 1)
        self.assertEqual(
            [point["run_id"] for point in data["series"][0]["points"]], [str(origin.id)]
        )

    def test_missing_or_cyclic_recovery_ancestry_is_unverifiable(self):
        missing = fixed_run(execution_mode="recovery", source_run=None)
        first = fixed_run(execution_mode="recovery")
        second = fixed_run(execution_mode="recovery", source_run=first)
        first.source_run = second
        data = dashboard_data([missing, first, second], 3)
        self.assertEqual(data["excluded"]["unverifiable"], 3)
        self.assertEqual(data["series"], [])

    def test_separate_changed_fixture_model_case_set_scope_and_evaluator(self):
        base = fixed_run()
        changed = []
        for field in ("fixture", "model", "cases", "evaluator"):
            run = deepcopy(base)
            run.id = uuid4()
            if field == "fixture":
                run.comparison["fixture_sha256"] = "e" * 64
            elif field == "model":
                run.live_config["model"] = "other"
                run.comparison["candidate_execution"]["model"] = "other"
            elif field == "cases":
                run.comparison["case_ids"] = ["H01"]
            else:
                run.execution_spec["evaluation"]["version"] = "f" * 64
            changed.append(run)
        data = dashboard_data([base, *changed], 5)
        self.assertEqual(len(data["series"]), 5)

    def test_prompt_changes_can_trend_but_missing_values_never_become_zero(self):
        old = fixed_run(started_at=timezone.now() - timedelta(days=1))
        new = fixed_run()
        new.comparison["candidate_execution"].update(
            capture_sha256="e" * 64, prompt_sha256="f" * 64
        )
        new.comparison["metrics"][0]["candidate"] = 0.5
        data = dashboard_data([new, old], 2)
        points = data["series"][0]["points"]
        self.assertEqual([point["values"]["status"] for point in points], [1.0, 0.5])
        self.assertIsNone(points[-1]["values"]["latency"])
        self.assertIsNone(points[-1]["values"]["retrieval"])
        self.assertEqual(points[-1]["values"]["citation"], 0)
        self.assertEqual(points[-1]["samples"]["citation"], 2)

    def test_different_measured_cases_have_different_coverage_even_with_same_count(self):
        first, second = fixed_run(), fixed_run()
        first.comparison["cases"][0]["candidate"]["citation_recall"] = None
        second.comparison["cases"][1]["candidate"]["citation_recall"] = None
        second.comparison["candidate_execution"]["capture_sha256"] = "e" * 64
        points = dashboard_data([first, second], 2)["series"][0]["points"]
        self.assertEqual(points[0]["samples"]["citation"], points[1]["samples"]["citation"])
        self.assertNotEqual(points[0]["coverage"]["citation"], points[1]["coverage"]["citation"])

    def test_faithfulness_uses_verified_case_scores_and_judge_identity(self):
        first, second = fixed_run(), fixed_run()
        for run in (first, second):
            run.comparison["candidate_execution"]["faithfulness_judge_sha256"] = "e" * 64
            run.comparison["metrics"].append({"key": "semanticFaithfulness", "candidate": 0.75})
            run.comparison["cases"][0]["candidate"]["semantic_faithfulness"] = 0.5
            run.comparison["cases"][1]["candidate"]["semantic_faithfulness"] = 1.0
        second.comparison["candidate_execution"]["faithfulness_judge_sha256"] = "f" * 64
        points = dashboard_data([first, second], 2)["series"][0]["points"]
        self.assertEqual([point["values"]["faithfulness"] for point in points], [0.75, 0.75])
        self.assertEqual([point["samples"]["faithfulness"] for point in points], [2, 2])
        self.assertNotEqual(
            points[0]["coverage"]["faithfulness"], points[1]["coverage"]["faithfulness"]
        )

    def test_relevancy_needs_valid_scores_and_compatible_judge(self):
        first, second = fixed_run(), fixed_run()
        for run in (first, second):
            run.comparison["candidate_execution"]["answer_relevancy_judge_sha256"] = "e" * 64
            run.comparison["metrics"].append({"key": "semanticAnswerRelevancy", "candidate": 0.75})
            run.comparison["cases"][0]["candidate"]["semantic_answer_relevancy"] = 0.5
            run.comparison["cases"][1]["candidate"]["semantic_answer_relevancy"] = 1.0
        second.comparison["candidate_execution"]["answer_relevancy_judge_sha256"] = "f" * 64
        points = dashboard_data([first, second], 2)["series"][0]["points"]
        self.assertEqual([p["values"]["relevancy"] for p in points], [0.75, 0.75])
        self.assertEqual([p["samples"]["relevancy"] for p in points], [2, 2])
        self.assertNotEqual(points[0]["coverage"]["relevancy"], points[1]["coverage"]["relevancy"])
        second.comparison["cases"][0]["candidate"]["semantic_answer_relevancy"] = 1.0
        point = dashboard_data([second], 1)["series"][0]["points"][0]
        self.assertIsNone(point["values"]["relevancy"])
        self.assertIsNone(point["samples"]["relevancy"])
        self.assertIsNone(point["coverage"]["relevancy"])
        old_point = dashboard_data([fixed_run()], 1)["series"][0]["points"][0]
        self.assertIsNone(old_point["values"]["relevancy"])

    def test_unverifiable_faithfulness_is_unmeasured(self):
        for fault in ("missing_judge", "wrong_mean", "invalid_score", "duplicate_case"):
            with self.subTest(fault=fault):
                run = fixed_run()
                run.comparison["candidate_execution"]["faithfulness_judge_sha256"] = "e" * 64
                run.comparison["metrics"].append({"key": "semanticFaithfulness", "candidate": 0.75})
                run.comparison["cases"][0]["candidate"]["semantic_faithfulness"] = 0.5
                run.comparison["cases"][1]["candidate"]["semantic_faithfulness"] = 1.0
                if fault == "missing_judge":
                    del run.comparison["candidate_execution"]["faithfulness_judge_sha256"]
                elif fault == "wrong_mean":
                    run.comparison["metrics"][-1]["candidate"] = 0.9
                elif fault == "invalid_score":
                    run.comparison["cases"][0]["candidate"]["semantic_faithfulness"] = 2
                else:
                    run.comparison["cases"][1]["case_id"] = "H01"
                point = dashboard_data([run], 1)["series"][0]["points"][0]
                self.assertIsNone(point["values"]["faithfulness"])
                self.assertIsNone(point["samples"]["faithfulness"])
                self.assertIsNone(point["coverage"]["faithfulness"])

    def test_faithfulness_comparison_requires_the_same_measured_cases(self):
        first, second = fixed_run(), fixed_run()
        for run in (first, second):
            run.comparison["candidate_execution"]["faithfulness_judge_sha256"] = "e" * 64
            run.comparison["metrics"].append({"key": "semanticFaithfulness", "candidate": 0.5})
        first.comparison["cases"][0]["candidate"]["semantic_faithfulness"] = 0.5
        second.comparison["cases"][1]["candidate"]["semantic_faithfulness"] = 0.5
        points = dashboard_data([first, second], 2)["series"][0]["points"]
        self.assertEqual([point["samples"]["faithfulness"] for point in points], [1, 1])
        self.assertNotEqual(
            points[0]["coverage"]["faithfulness"], points[1]["coverage"]["faithfulness"]
        )

    def test_missing_provenance_or_model_mismatch_is_excluded(self):
        for mutate in (
            lambda run: run.execution_spec.clear(),
            lambda run: run.live_config.update(model="changed"),
            lambda run: run.comparison.update(scope="unknown"),
            lambda run: setattr(run, "live_config", None),
            lambda run: setattr(run, "live_config", []),
            lambda run: setattr(run, "execution_spec", None),
        ):
            run = fixed_run()
            mutate(run)
            self.assertEqual(dashboard_data([run], 1)["excluded"]["unverifiable"], 1)

    def test_generation_fingerprint_preserves_conditions_but_excludes_model_and_cache(self):
        run = fixed_run()
        run.execution_spec["generation"] = {
            "sha256": "a" * 64,
            "settings": {"reasoning": {"effort": "none"}},
        }
        run.live_config.update(
            max_input_tokens=32768,
            max_output_tokens=2000,
            embedding_model="text-embedding-3-small",
            embedding_dimensions=1536,
            source_mode="fixed-source-and-chunks",
        )
        initial = generation_config_fingerprint(run)
        self.assertIsNotNone(initial)
        unchanged = deepcopy(run)
        unchanged.live_config.update(
            model="model-b",
            document_vectors={"case": {"sha256": "b" * 64}},
            max_model_calls=1,
            max_total_input_tokens=1234,
            max_total_output_tokens=2000,
        )
        unchanged.execution_spec["reference_sha256"] = "c" * 64
        self.assertEqual(generation_config_fingerprint(unchanged), initial)
        for field, value in (
            ("max_input_tokens", 16384),
            ("max_output_tokens", 1000),
            ("embedding_model", "text-embedding-3-large"),
            ("embedding_dimensions", 3072),
        ):
            with self.subTest(field=field):
                changed = deepcopy(run)
                changed.live_config[field] = value
                self.assertNotEqual(generation_config_fingerprint(changed), initial)
        for generation in (
            {"sha256": "b" * 64, "settings": {"reasoning": {"effort": "none"}}},
            {"sha256": "a" * 64, "settings": {"reasoning": {"effort": "low"}}},
        ):
            changed = deepcopy(run)
            changed.execution_spec["generation"] = generation
            self.assertNotEqual(generation_config_fingerprint(changed), initial)

    def test_recovery_uses_original_generation_and_missing_conditions_stay_unknown(self):
        origin = fixed_run()
        self.assertIsNone(
            dashboard_data([origin], 1)["series"][0]["points"][0]["generation_config_sha256"]
        )
        origin.execution_spec["generation"] = {"sha256": "a" * 64, "settings": {"max_retries": 0}}
        origin.live_config.update(max_input_tokens=32768, max_output_tokens=2000)
        recovery = fixed_run(execution_mode="recovery", source_run=origin, live_config={})
        expected = dashboard_data([origin], 1)["series"][0]["points"][0]["generation_config_sha256"]
        self.assertIsNotNone(expected)
        self.assertEqual(
            dashboard_data([recovery], 1)["series"][0]["points"][0]["generation_config_sha256"],
            expected,
        )
        for field in ("max_input_tokens", "max_output_tokens"):
            changed = deepcopy(origin)
            changed.live_config.pop(field)
            self.assertIsNone(generation_config_fingerprint(changed))
        for field in ("live_config", "execution_spec"):
            for value in (None, [], "legacy-unavailable"):
                with self.subTest(field=field, value=value):
                    changed = deepcopy(origin)
                    setattr(changed, field, value)
                    self.assertIsNone(generation_config_fingerprint(changed))
        self.assertEqual(generation_config_fingerprint(origin), expected)

    def test_invalid_numbers_are_unmeasured_and_window_is_explicit(self):
        for value in (True, float("nan"), float("inf"), -1, 2):
            run = fixed_run()
            run.comparison["metrics"][0]["candidate"] = value
            data = dashboard_data([run], 500)
            self.assertIsNone(data["series"][0]["points"][0]["values"]["status"])
            self.assertTrue(data["window"]["truncated"])
            self.assertEqual(data["window"]["limit"], RUN_LIMIT)

    def test_removed_rag_scope_is_not_counted(self):
        run = fixed_run()
        run.comparison["scope"] = "source-chunks-retrieval-answer"
        data = dashboard_data([run], 1)
        self.assertEqual(data["series"], [])
        self.assertEqual(data["excluded"]["unverifiable"], 1)

    def test_anonymous_and_non_admin_requests_are_rejected_before_querying(self):
        self.assertEqual(APIClient().get("/api/v1/ops/dashboard").status_code, 401)
        client = APIClient()
        client.cookies["govbiz_session"] = "test-session"
        with patch("apps.evaluations.authentication.read_core_admin", side_effect=PermissionDenied):
            self.assertEqual(client.get("/api/v1/ops/dashboard").status_code, 403)


class DashboardApiTests(TestCase):
    def test_recovery_chain_loads_missing_ancestors_in_bulk(self):
        user = get_user_model().objects.create_user(username="dashboard-recovery-chain")
        dataset = EvaluationDataset.objects.create(draft={}, created_by=user, updated_by=user)
        EvaluationDatasetRevision.objects.create(
            id="test-dataset", dataset=dataset, number=1, snapshot={}, published_by=user
        )
        origin = fixed_run(requested_by=user)
        origin.save()
        recovery = fixed_run(requested_by=user, execution_mode="recovery", source_run=origin)
        recovery.save()
        later = fixed_run(requested_by=user, execution_mode="recovery", source_run=recovery)
        later.save()
        client = APIClient()
        client.force_authenticate(user)
        with (
            patch("apps.evaluations.dashboard.RUN_LIMIT", 1),
            patch("apps.evaluations.dashboard.dataset_label", return_value="사용자 자료"),
            self.assertNumQueries(3),
        ):
            data = client.get("/api/v1/ops/dashboard").json()
        point = data["series"][0]["points"][0]
        self.assertEqual(point["run_id"], str(later.id))
        self.assertEqual(point["source_run_id"], str(origin.id))

    def test_authenticated_read_is_bounded_and_does_not_write_or_sync(self):
        user = get_user_model().objects.create_user(username="dashboard-reader")
        dataset = EvaluationDataset.objects.create(draft={}, created_by=user, updated_by=user)
        EvaluationDatasetRevision.objects.create(
            id="test-dataset", dataset=dataset, number=1, snapshot={}, published_by=user
        )
        run = fixed_run(requested_by=user)
        run.save()
        other = fixed_run(requested_by=user, execution_mode="replay")
        other.save()
        # 최신 기록이 기본 자료이더라도 사용자 자료의 최근 이력 한도에 영향을 주지 않는다.
        builtin = fixed_run(requested_by=user, dataset_id="builtin-dataset", status="FAILED")
        builtin.save()
        client = APIClient()
        client.force_authenticate(user)
        with patch("apps.evaluations.dashboard.RUN_LIMIT", 1), self.assertNumQueries(2):
            response = client.get("/api/v1/ops/dashboard")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(
            response.json()["window"], {"loaded": 1, "limit": 1, "total": 2, "truncated": True}
        )
        self.assertEqual(response.json()["excluded"]["replay"], 1)
        self.assertEqual(response.json()["states"]["failed"], 0)
        self.assertEqual(EvaluationRun.objects.count(), 3)
        run.refresh_from_db()
        self.assertIsNone(run.synced_at)
        self.assertEqual(client.post("/api/v1/ops/dashboard", {}).status_code, 405)

    def test_managed_revisions_including_archived_and_old_versions_are_included(self):
        user = get_user_model().objects.create_user(username="dashboard-revisions")
        dataset = EvaluationDataset.objects.create(
            draft={}, created_by=user, updated_by=user, archived=True
        )
        for number in (1, 2):
            revision_id = f"managed-revision-{number}"
            EvaluationDatasetRevision.objects.create(
                id=revision_id, dataset=dataset, number=number, snapshot={}, published_by=user
            )
            fixed_run(requested_by=user, dataset_id=revision_id).save()
        fixed_run(requested_by=user, dataset_id="removed-builtin", status="FAILED").save()
        client = APIClient()
        client.force_authenticate(user)
        with patch("apps.evaluations.dashboard.dataset_label", return_value="사용자 자료"):
            data = client.get("/api/v1/ops/dashboard").json()
        self.assertEqual(data["window"]["total"], 2)
        self.assertEqual(data["states"], {"completed": 2, "failed": 0, "active": 0, "cancelled": 0})
        self.assertEqual(
            {group["dataset_id"] for group in data["series"]},
            {"managed-revision-1", "managed-revision-2"},
        )
        self.assertEqual(EvaluationRun.objects.count(), 3)
