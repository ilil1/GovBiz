from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import Resolver404, resolve
from rest_framework.test import APIClient

from .catalog import RAG_SCOPE
from .dataset_management import change_dataset
from .models import EvaluationDataset, EvaluationDatasetRevision, EvaluationRun
from .recovery import submit_recovery
from .schedules import ScheduleBlocked, dispatch_due_schedules, require_enabled
from .services import RagEvaluationRetired, submit_run


class RagRetirementTests(SimpleTestCase):
    def test_new_rag_draft_is_rejected_without_a_write(self):
        with (
            patch("apps.evaluations.dataset_management._previous", return_value=None),
            patch(
                "apps.evaluations.dataset_management.validate_content",
                return_value={"evaluation_scope": RAG_SCOPE},
            ),
            patch("apps.evaluations.dataset_management.EvaluationDataset.objects.create") as create,
        ):
            with self.assertRaises(ValueError):
                change_dataset(
                    user=SimpleNamespace(),
                    request_id=uuid4(),
                    expected_version=0,
                    action="CREATE",
                    content={},
                )
        create.assert_not_called()

    def test_existing_rag_draft_cannot_be_republished(self):
        dataset = SimpleNamespace(version=1, archived=False, draft={"evaluation_scope": RAG_SCOPE})
        with (
            patch("apps.evaluations.dataset_management._previous", return_value=None),
            patch(
                "apps.evaluations.dataset_management.transaction.atomic", return_value=nullcontext()
            ),
            patch(
                "apps.evaluations.dataset_management.EvaluationDataset.objects.select_for_update"
            ) as datasets,
            patch(
                "apps.evaluations.dataset_management.EvaluationDatasetRevision.objects.create"
            ) as create,
        ):
            datasets.return_value.get.return_value = dataset
            with self.assertRaises(ValueError):
                change_dataset(
                    user=SimpleNamespace(),
                    request_id=uuid4(),
                    expected_version=1,
                    action="PUBLISH",
                    dataset_id=uuid4(),
                )
        create.assert_not_called()

    def test_existing_rag_draft_cannot_be_overwritten_with_fixed_data(self):
        dataset = SimpleNamespace(version=1, archived=False, draft={"evaluation_scope": RAG_SCOPE})
        with (
            patch("apps.evaluations.dataset_management._previous", return_value=None),
            patch("apps.evaluations.dataset_management.validate_content", return_value={}),
            patch(
                "apps.evaluations.dataset_management.transaction.atomic", return_value=nullcontext()
            ),
            patch(
                "apps.evaluations.dataset_management.EvaluationDataset.objects.select_for_update"
            ) as datasets,
        ):
            datasets.return_value.get.return_value = dataset
            with self.assertRaises(ValueError):
                change_dataset(
                    user=SimpleNamespace(),
                    request_id=uuid4(),
                    expected_version=1,
                    action="UPDATE",
                    dataset_id=uuid4(),
                    content={},
                )
        self.assertEqual(dataset.draft["evaluation_scope"], RAG_SCOPE)

    def test_rag_review_and_plan_endpoints_are_removed(self):
        identifier = uuid4()
        for suffix in (
            "rag-material",
            "rag-reviews",
            "rag-reference-review",
            "rag-quality",
            "rag-baseline",
        ):
            with self.subTest(suffix=suffix), self.assertRaises(Resolver404):
                resolve(f"/api/v1/ops/evaluations/{identifier}/{suffix}")
        with self.assertRaises(Resolver404):
            resolve(f"/api/v1/ops/datasets/{identifier}/rag-plan")

    def test_new_run_and_existing_schedule_occurrence_are_rejected(self):
        for occurrence in (None, uuid4()):
            with self.subTest(occurrence=occurrence):
                with (
                    patch("apps.evaluations.services.EvaluationRun.objects.filter") as runs,
                    patch("apps.evaluations.services.require_new_dataset"),
                    patch("apps.evaluations.services.evaluation_scope", return_value=RAG_SCOPE),
                    patch("apps.evaluations.services.dispatch_run") as dispatch,
                ):
                    runs.return_value.first.return_value = None
                    with self.assertRaises(RagEvaluationRetired):
                        submit_run(
                            SimpleNamespace(pk=1),
                            uuid4(),
                            "managed-example-v1",
                            schedule_occurrence_id=occurrence,
                        )
                    dispatch.assert_not_called()

    def test_existing_request_is_still_idempotently_confirmed(self):
        user = SimpleNamespace(pk=1)
        request_id = uuid4()
        run = SimpleNamespace(
            requested_by_id=1,
            dataset_id="old-rag",
            candidate_capture_id="candidate",
            reference_capture_id="reference",
            execution_mode="replay",
            live_config={},
            baseline_version=None,
            execution_spec={"profile_sha256": "profile"},
        )
        with (
            patch("apps.evaluations.services.EvaluationRun.objects.filter") as runs,
            patch("apps.evaluations.services.dispatch_run", return_value=run) as dispatch,
            patch("apps.evaluations.services.evaluation_scope") as scope,
        ):
            runs.return_value.first.return_value = run
            result, created = submit_run(
                user, request_id, "old-rag", "candidate", "reference", execution_profile="profile"
            )
        self.assertIs(result, run)
        self.assertFalse(created)
        dispatch.assert_called_once_with(run)
        scope.assert_not_called()

    def test_retired_schedule_is_blocked_before_admission(self):
        with patch("apps.evaluations.schedules.evaluation_scope", return_value=RAG_SCOPE):
            with self.assertRaises(ScheduleBlocked) as caught:
                require_enabled("old-rag")
        self.assertEqual(caught.exception.code, "RAG_EVALUATION_RETIRED")

    def test_due_retired_schedule_records_a_blocked_occurrence(self):
        schedule_id = uuid4()
        occurrence_id = uuid4()
        occurrence = SimpleNamespace(pk=occurrence_id, status="PENDING")
        schedule = SimpleNamespace(paused_at=None, requested_by=SimpleNamespace(pk=1), request={})
        stale = MagicMock()
        stale.values_list.return_value.distinct.return_value = []
        blocked = MagicMock()
        with (
            patch("apps.evaluations.schedules.enabled", return_value=True),
            patch("apps.evaluations.schedules.transaction.atomic", return_value=nullcontext()),
            patch("apps.evaluations.schedules.EvaluationSchedule.objects.filter") as schedules,
            patch(
                "apps.evaluations.schedules.EvaluationSchedule.objects.select_for_update"
            ) as lock,
            patch(
                "apps.evaluations.schedules.EvaluationScheduleOccurrence.objects.filter"
            ) as occurrences,
            patch(
                "apps.evaluations.schedules.EvaluationScheduleOccurrence.objects.get_or_create"
            ) as create,
            patch("apps.evaluations.schedules.submit_run", side_effect=RagEvaluationRetired()),
        ):
            schedules.return_value.values_list.return_value = [schedule_id]
            lock.return_value.get.return_value = schedule
            occurrences.side_effect = [stale, blocked]
            create.return_value = (occurrence, True)
            self.assertEqual(dispatch_due_schedules(), 1)
        blocked.update.assert_called_once()
        self.assertEqual(blocked.update.call_args.kwargs["status"], "BLOCKED")
        self.assertEqual(blocked.update.call_args.kwargs["reason_code"], "RAG_EVALUATION_RETIRED")

    def test_new_recovery_is_rejected_without_syncing(self):
        source = SimpleNamespace(execution_spec={"evaluation_scope": RAG_SCOPE}, comparison={})
        with (
            patch("apps.evaluations.recovery.EvaluationRun.objects.filter") as runs,
            patch("apps.evaluations.recovery.sync_run") as sync,
        ):
            runs.return_value.first.return_value = None
            with self.assertRaises(RagEvaluationRetired):
                submit_recovery(SimpleNamespace(pk=1), source, uuid4())
            sync.assert_not_called()

    def test_existing_recovery_request_can_still_be_confirmed(self):
        source = SimpleNamespace(pk=uuid4(), execution_spec={"evaluation_scope": RAG_SCOPE})
        run = SimpleNamespace(source_run_id=source.pk, requested_by_id=1, recovery_config={})
        with (
            patch("apps.evaluations.recovery.EvaluationRun.objects.filter") as runs,
            patch("apps.evaluations.recovery.dispatch_run", return_value=run) as dispatch,
        ):
            runs.return_value.first.return_value = run
            result, created = submit_recovery(SimpleNamespace(pk=1), source, uuid4())
        self.assertIs(result, run)
        self.assertFalse(created)
        dispatch.assert_called_once_with(run)


class EvaluationListRetirementTests(TestCase):
    def test_list_excludes_retired_scope_and_preserves_fixed_and_legacy_rows(self):
        user = get_user_model().objects.create_user("list-operator")
        dataset = EvaluationDataset.objects.create(draft={}, created_by=user, updated_by=user)
        revision = EvaluationDatasetRevision.objects.create(
            id="retired-managed-v1",
            dataset=dataset,
            number=1,
            snapshot={"fixture": {"scope": RAG_SCOPE}},
            published_by=user,
        )
        fixed = [
            EvaluationRun.objects.create(requested_by=user, dataset_id="fixed-legacy"),
            EvaluationRun.objects.create(
                requested_by=user,
                dataset_id="fixed-current",
                execution_spec={"evaluation_scope": "fixed-answer-context-only"},
            ),
        ]
        for fields in (
            {"dataset_id": "old-scope", "execution_spec": {"evaluation_scope": RAG_SCOPE}},
            {"dataset_id": "old-comparison", "comparison": {"scope": RAG_SCOPE}},
            {"dataset_id": "rag-synthetic-multichunk-v1"},
            {"dataset_id": "core-rag-20261002-v1"},
            {"dataset_id": "core-rag-20261002-v2"},
            {"dataset_id": "official-rag-20261006-v1"},
            {"dataset_id": "official-rag-20261006-v2"},
            {"dataset_id": "core-official-640f14b8cf87bd9e5d3f2319"},
            {"dataset_id": revision.pk},
        ):
            EvaluationRun.objects.create(requested_by=user, **fields)
        client = APIClient()
        client.force_authenticate(user)
        with patch(
            "apps.evaluations.views.run_data", side_effect=lambda run, _: {"id": str(run.pk)}
        ):
            response = client.get("/api/v1/ops/evaluations")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 2)
        self.assertEqual(
            {row["id"] for row in response.data["results"]}, {str(run.pk) for run in fixed}
        )
