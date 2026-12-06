from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from .models import EvaluationDataset, EvaluationDatasetRevision
from .views import api_evaluation_catalog


class BudgetCatalogScopeUnitTests(SimpleTestCase):
    @patch("apps.evaluations.views.get_dataset", return_value={})
    @patch("apps.evaluations.views.EvaluationDatasetRevision.objects.filter")
    @patch("apps.evaluations.views.baseline_choices", return_value={})
    @patch("apps.evaluations.views.public_datasets")
    def test_requested_filter_keeps_only_verified_managed_revisions(
        self, datasets, baselines, revisions, get_dataset
    ):
        datasets.return_value = [
            {"id": "builtin"},
            {"id": "managed-real"},
            {"id": "managed-not-in-db"},
        ]
        revisions.return_value.values_list.return_value = ["managed-real"]
        request = APIRequestFactory().get("/api/v1/ops/evaluation-catalog?managed_only=1")
        force_authenticate(request, user=get_user_model()(username="budget-catalog-scope"))
        response = api_evaluation_catalog(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["id"] for row in response.data["datasets"]], ["managed-real"])
        revisions.assert_called_once_with(dataset__archived=False)


class BudgetCatalogScopeTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="budget-catalog-scope")
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        for name, archived in (("active", False), ("archived", True)):
            dataset = EvaluationDataset.objects.create(
                draft={}, archived=archived, created_by=self.user, updated_by=self.user
            )
            EvaluationDatasetRevision.objects.create(
                id=f"managed-{name}-r1",
                dataset=dataset,
                number=1,
                snapshot={},
                published_by=self.user,
            )

    @patch("apps.evaluations.views.get_dataset", return_value={})
    @patch("apps.evaluations.views.baseline_choices", return_value={})
    @patch("apps.evaluations.views.public_datasets")
    def test_budget_filters_by_database_revision_and_preserves_regular_catalog(
        self, datasets, baselines, get_dataset
    ):
        datasets.return_value = [
            {"id": "builtin", "label": "기본 자료"},
            {"id": "managed-active-r1", "label": "직접 만든 자료"},
            {"id": "managed-archived-r1", "label": "보관 자료"},
            {"id": "managed-not-in-db", "label": "식별자만 관리 자료"},
        ]
        response = self.client.get("/api/v1/ops/evaluation-catalog?managed_only=1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row["id"] for row in response.data["datasets"]], ["managed-active-r1"])
        regular = self.client.get("/api/v1/ops/evaluation-catalog")
        self.assertEqual(regular.status_code, 200)
        self.assertEqual(len(regular.data["datasets"]), 4)
