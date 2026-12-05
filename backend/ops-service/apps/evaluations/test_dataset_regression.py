from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from . import dataset_regression
from .dataset_management import DatasetConflict
from .dataset_regression import candidate_content, import_candidate
from .managed_materials import build_snapshot
from .models import (
    EvaluationDataset,
    EvaluationDatasetRevision,
    ProductionQualitySample,
    ProductionRegressionCandidate,
)
from .production_quality import (
    ingest_sample,
    process_pending_samples,
    prune_expired_samples,
    save_regression_candidate,
    save_review,
)
from .test_production_quality import SETTINGS, candidate_payload, review_payload, sample_payload


def candidate_snapshot():
    material = sample_payload()["material"]
    material["chunks"][0]["order"] = 17
    material["chunks"].append(
        {"id": "d" * 64, "document_id": "BIZINFO:PBLN_123", "order": 25, "text": "추가 공고 내용"}
    )
    return {
        "material": material,
        "expected_status": "ANSWERED",
        "expected_citation_ids": ["d" * 64],
        "reference_answer": "사람이 확인한 비교 답변",
    }


class CandidateContentTests(SimpleTestCase):
    def test_reference_and_citations_are_translated_from_candidate_snapshot(self):
        content = candidate_content(candidate_snapshot())
        case = content["cases"][0]
        self.assertEqual(case["expected_citation_orders"], [1])
        self.assertEqual(
            case["answer"],
            {"text": "사람이 확인한 비교 답변", "status": "ANSWERED", "citation_orders": [1]},
        )
        self.assertIn("운영 표본", content["description"])
        self.assertEqual(
            build_snapshot(content, f"managed-{uuid4().hex}-v1")["fixture"]["cases"][0][
                "expectedCitationOrders"
            ],
            [1],
        )

    def test_unanswerable_and_edited_reference(self):
        snapshot = candidate_snapshot()
        snapshot.update(expected_status="INSUFFICIENT_EVIDENCE", expected_citation_ids=[])
        case = candidate_content(snapshot, "수정한 답변")["cases"][0]
        self.assertEqual(case["answer"]["text"], "수정한 답변")
        self.assertEqual(case["answer"]["citation_orders"], [])

    def test_invalid_citations_and_long_reference_do_not_silently_change(self):
        base = candidate_snapshot()
        for changes in (
            {"expected_citation_ids": ["z" * 64]},
            {"expected_citation_ids": ["d" * 64, "d" * 64]},
            {"expected_status": "INSUFFICIENT_EVIDENCE"},
            {"reference_answer": "가" * 1201},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                candidate_content({**base, **changes})
        self.assertEqual(
            candidate_content({**base, "reference_answer": "가" * 1201}, "검토해 줄인 답변")[
                "cases"
            ][0]["answer"]["text"],
            "검토해 줄인 답변",
        )


@override_settings(**SETTINGS)
class RegressionImportTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("core:regression-import")
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.sample, _ = ingest_sample(sample_payload())
        process_pending_samples()
        self.sample.refresh_from_db()
        self.sample = save_review(self.sample.pk, self.user, review_payload(self.sample))
        save_regression_candidate(self.sample.pk, self.user, candidate_payload(self.sample))
        self.candidate = ProductionRegressionCandidate.objects.get(sample=self.sample)
        self.list_url = "/api/v1/ops/datasets/regression-candidates"
        self.import_url = f"{self.list_url}/{self.candidate.pk}/import"

    def test_list_import_idempotency_publish_and_survive_sample_expiry(self):
        listed = self.client.get(self.list_url)
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(
            listed.json()["results"][0]["reference_answer"],
            self.candidate.snapshot["reference_answer"],
        )
        self.assertIsNone(listed.json()["results"][0]["imported_dataset_id"])
        payload = {"request_id": str(uuid4())}
        created = self.client.post(self.import_url, payload, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        dataset_id = created.json()["id"]
        self.assertEqual(created.json()["revisions"], [])
        self.assertEqual(
            created.json()["content"]["cases"][0]["answer"]["text"],
            self.candidate.snapshot["reference_answer"],
        )
        self.assertEqual(
            self.client.get(self.list_url).json()["results"][0]["imported_dataset_id"], dataset_id
        )
        self.assertEqual(
            self.client.post(self.import_url, payload, format="json").json(), created.json()
        )
        self.assertEqual(
            self.client.post(self.import_url, {"request_id": str(uuid4())}, format="json").json()[
                "id"
            ],
            dataset_id,
        )
        self.assertEqual(EvaluationDataset.objects.count(), 1)
        conflict = self.client.post(
            self.import_url, {**payload, "reference_answer": "다른 내용"}, format="json"
        )
        self.assertEqual(conflict.status_code, 409)
        published = self.client.post(
            f"/api/v1/ops/datasets/{dataset_id}/publish",
            {"request_id": str(uuid4()), "expected_version": 1},
            format="json",
        )
        self.assertEqual(published.status_code, 200, published.data)
        self.assertEqual(EvaluationDatasetRevision.objects.count(), 1)
        ProductionQualitySample.objects.filter(pk=self.sample.pk).update(
            received_at=timezone.now() - timedelta(days=15)
        )
        prune_expired_samples()
        self.assertFalse(ProductionRegressionCandidate.objects.exists())
        self.assertTrue(EvaluationDataset.objects.filter(pk=dataset_id).exists())
        self.assertEqual(
            self.client.post(self.import_url, payload, format="json").json(), created.json()
        )

    def test_long_reference_requires_explicit_edit(self):
        snapshot = deepcopy(self.candidate.snapshot)
        snapshot["reference_answer"] = "가" * 1201
        self.candidate.snapshot = snapshot
        self.candidate.save(update_fields=["snapshot"])
        response = self.client.post(self.import_url, {"request_id": str(uuid4())}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(EvaluationDataset.objects.exists())
        response = self.client.post(
            self.import_url,
            {"request_id": str(uuid4()), "reference_answer": "사람이 수정한 답변"},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            response.json()["content"]["cases"][0]["answer"]["text"], "사람이 수정한 답변"
        )

    def test_expired_candidate_cannot_be_imported_and_authentication_is_required(self):
        ProductionQualitySample.objects.filter(pk=self.sample.pk).update(
            received_at=timezone.now() - timedelta(days=15)
        )
        self.assertEqual(self.client.get(self.list_url).json()["results"], [])
        self.assertEqual(
            self.client.post(
                self.import_url, {"request_id": str(uuid4())}, format="json"
            ).status_code,
            404,
        )
        self.client.force_authenticate(user=None)
        self.assertIn(self.client.get(self.list_url).status_code, (401, 403))
        self.assertIn(
            self.client.post(
                self.import_url, {"request_id": str(uuid4())}, format="json"
            ).status_code,
            (401, 403),
        )


@override_settings(**SETTINGS)
@skipUnless(connection.vendor == "mysql", "MySQL 동시성 검증")
class RegressionImportConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("core:concurrent-import")

    def candidate(self):
        sample, _ = ingest_sample(sample_payload())
        process_pending_samples()
        sample.refresh_from_db()
        sample = save_review(sample.pk, self.user, review_payload(sample))
        save_regression_candidate(sample.pk, self.user, candidate_payload(sample))
        return ProductionRegressionCandidate.objects.get(sample=sample)

    def submit(self, item):
        candidate_id, request_id = item
        close_old_connections()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            try:
                result, _ = import_candidate(candidate_id, self.user, request_id)
                return result["id"]
            except DatasetConflict:
                return "conflict"
        finally:
            close_old_connections()

    def test_same_candidate_concurrent_imports_make_one_draft(self):
        candidate = self.candidate()
        barrier = Barrier(2)
        retained = dataset_regression.retained_samples

        def wait_for_both():
            barrier.wait(timeout=15)
            return retained()

        with patch.object(dataset_regression, "retained_samples", side_effect=wait_for_both):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(
                    pool.map(self.submit, [(candidate.pk, uuid4()), (candidate.pk, uuid4())])
                )
        self.assertEqual(results[0], results[1])
        self.assertEqual(EvaluationDataset.objects.count(), 1)

    def test_same_request_id_for_different_candidates_conflicts(self):
        first, second = self.candidate(), self.candidate()
        request_id = uuid4()
        barrier = Barrier(2)
        change = dataset_regression.change_dataset

        def wait_before_create(**kwargs):
            barrier.wait(timeout=15)
            return change(**kwargs)

        with patch.object(dataset_regression, "change_dataset", side_effect=wait_before_create):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(
                    pool.map(self.submit, [(first.pk, request_id), (second.pk, request_id)])
                )
        self.assertEqual(results.count("conflict"), 1)
        self.assertEqual(EvaluationDataset.objects.count(), 1)
