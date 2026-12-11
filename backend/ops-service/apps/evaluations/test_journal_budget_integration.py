"""DB-backed journal and signed-usage correction integration."""

import json
import os
import sys
import types
from unittest.mock import patch
from urllib.parse import unquote

from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIRequestFactory

from . import artifact_views
from .models import EvaluationArtifact, EvaluationArtifactWriter, EvaluationUsageCorrection
from .test_budget import TOKEN, USAGE
from .test_usage_correction import FaithfulnessUsageCorrectionTests, _runner_source
from .usage_correction import CorrectionUnavailable, correct_usage, read_receipt


@override_settings(
    LLMOPS_LIVE_ENABLED=True,
    LLMOPS_BUDGET_TOKEN=TOKEN,
    LLMOPS_INCREMENTAL_BUDGET_ENABLED=False,
)
class JournalBudgetIntegrationTests(TransactionTestCase):
    max_calls = 8
    include_relevancy = False
    pending_sequence = 5
    setUp = FaithfulnessUsageCorrectionTests.setUp
    action = FaithfulnessUsageCorrectionTests.action

    def test_replayed_signed_receipt_is_correctable_from_db_and_rotation_rejects_old_signature(
        self,
    ):
        # The evaluation package is a separate production project; locate the same source
        # that the parent fixture already uses for the actual worker receipt producer.
        source = _runner_source.resolve()
        eval_root = str(source.parents[2])
        journal_output = self.path.parent.parent
        marker = {
            "request_id": str(self.run.pk),
            "prefect_flow_run_id": str(self.run.prefect_flow_run_id),
            "execution_spec_sha256": self.run.execution_spec_sha256,
        }
        (journal_output / "request.json").write_text(json.dumps(marker))
        receipt = self.path.read_bytes()
        fake_lock = types.ModuleType("filelock")
        fake_lock.FileLock = object
        fake_lock.Timeout = TimeoutError
        with (
            patch.dict(sys.modules, {"filelock": fake_lock}),
            patch.dict(
                os.environ,
                {"LLMOPS_BUDGET_TOKEN": TOKEN, "LLMOPS_OPS_API_URL": "http://example.test"},
            ),
            patch.object(sys, "path", [eval_root, *sys.path]),
        ):
            from support_program_evidence.integrations.artifact_client import ArtifactClient
            from support_program_evidence.integrations.journal import flush_journal

            client = ArtifactClient(
                str(self.run.pk), str(self.run.prefect_flow_run_id), self.run.execution_spec_sha256
            )
            factory = APIRequestFactory()

            def request(method, suffix, data=None, headers=None, *, missing_ok=False):
                identity = {
                    "HTTP_AUTHORIZATION": "Bearer " + TOKEN,
                    "HTTP_X_EVALUATION_FLOW_ID": client.flow_id,
                    "HTTP_X_EVALUATION_WORKER_ID": client.worker_id,
                    "HTTP_X_EVALUATION_SPEC_SHA256": client.spec_hash,
                }
                identity.update(
                    {
                        "HTTP_" + key.upper().replace("-", "_"): value
                        for key, value in (headers or {}).items()
                    }
                )
                if method == "POST" and suffix == "artifact-writer/finish":
                    response = artifact_views.finish_journal(
                        factory.post("/", data, content_type="application/json", **identity),
                        self.run.pk,
                    )
                elif method == "POST":
                    response = artifact_views.claim(
                        factory.post("/", b"", content_type="application/octet-stream", **identity),
                        self.run.pk,
                    )
                elif method == "PUT":
                    name = unquote(suffix.removeprefix("artifacts/"))
                    response = artifact_views.put_artifact(
                        factory.put("/", data, content_type="application/octet-stream", **identity),
                        self.run.pk,
                        name,
                    )
                else:
                    target, name = suffix.removeprefix("artifact-inputs/").split("/", 1)
                    response = artifact_views.get_artifact(
                        factory.get("/", **identity), self.run.pk, self.run.pk, unquote(name)
                    )
                    self.assertEqual(target, str(self.run.pk))
                if response.status_code == 404 and missing_ok:
                    return None
                self.assertEqual(response.status_code, 200)
                return response.content if method == "GET" else json.dumps(response.data).encode()

            with patch.object(client, "_request", side_effect=request):
                client.claim()
                flush_journal(client, journal_output)

        self.assertTrue(EvaluationArtifactWriter.objects.get(run_id=self.run.pk).journal_synced)
        sequence = self.request["sequence"]
        stored = EvaluationArtifact.objects.get(
            run_id=self.run.pk, name=f"capture/usage-{sequence}.json"
        )
        self.assertEqual(bytes(stored.content), receipt)
        self.path.unlink()
        self.assertEqual(read_receipt(self.run.pk, sequence)[0].encode(), receipt)
        with override_settings(LLMOPS_BUDGET_TOKEN="different-test-only-token-32-bytes"):
            with self.assertRaises(CorrectionUnavailable):
                read_receipt(self.run.pk, sequence)
        result = correct_usage(**self.request)
        self.assertTrue(result["applied"])
        self.assertEqual(
            EvaluationUsageCorrection.objects.get().input_tokens, USAGE["input_tokens"]
        )
