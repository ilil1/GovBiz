from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import close_old_connections
from django.test import TransactionTestCase
from rest_framework.test import APIClient

from .catalog import DATASETS, LEGACY_DATASET_ID
from .models import EvaluationRun


class BuiltinRetirementTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("builtin-history-operator")
        self.run = EvaluationRun.objects.create(
            requested_by=self.user,
            dataset_id=LEGACY_DATASET_ID,
            execution_spec={"profile_sha256": "a" * 64},
            prefect_flow_run_id=uuid4(),
            status="QUEUED",
        )
        self.payload = {
            "request_id": str(self.run.pk),
            "dataset_id": LEGACY_DATASET_ID,
            "execution_profile": "a" * 64,
        }

    def post(self, payload):
        client = APIClient()
        client.force_authenticate(self.user)
        return client.post("/api/v1/ops/evaluations", payload, format="json")

    def test_new_request_is_rejected_but_matching_historical_retry_remains(self):
        for dataset_id in DATASETS:
            with self.subTest(dataset_id=dataset_id):
                response = self.post(
                    {**self.payload, "dataset_id": dataset_id, "request_id": str(uuid4())}
                )
                self.assertEqual(
                    (response.status_code, response.data["code"]),
                    (400, "BUILTIN_DATASET_RETIRED"),
                )
        self.assertEqual(self.post(self.payload).status_code, 200)
        self.assertEqual(
            self.post({**self.payload, "execution_profile": "b" * 64}).status_code, 409
        )
        self.assertEqual(EvaluationRun.objects.count(), 1)

    def test_concurrent_old_retries_and_new_requests_do_not_create_runs(self):
        barrier = Barrier(4)
        new_request = str(uuid4())

        def post(payload):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                response = self.post(payload)
                return response.status_code
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(
                    post,
                    [
                        self.payload,
                        self.payload,
                        {**self.payload, "request_id": new_request},
                        {**self.payload, "request_id": new_request},
                    ],
                )
            )
        self.assertCountEqual(results, [200, 200, 400, 400])
        self.assertEqual(EvaluationRun.objects.count(), 1)
