"""Exercise the real evaluation runner client against the Ops HTTP server and database."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import LiveServerTestCase, override_settings

from .artifact_files import RUN_COMPARISON_FORMAT
from .catalog import LEGACY_DATASET_ID
from .execution_contract import run_parameters
from .execution_spec import digest, make_spec, read_release
from .models import EvaluationArtifact, EvaluationArtifactWriter, EvaluationRun
from .test_evaluation_scope import comparison_fixture


@override_settings(
    LLMOPS_BUDGET_TOKEN="offline-artifact-test-token-32-bytes",
    MEDIA_URL="/media/",
    STATIC_URL="/static/",
)
class ArtifactClientHttpIntegrationTests(LiveServerTestCase):
    def test_real_http_client_claims_writes_updates_and_reads_database_artifacts(self):
        # Use the same source shipped in the runner image; do not substitute an HTTP mock.
        source = Path(
            os.environ.get(
                "OPS_TEST_ARTIFACT_CLIENT_PATH",
                settings.BASE_DIR.parent.parent
                / "llm-evaluation-pipelines/engine/integrations/artifact_client.py",
            )
        )
        self.assertTrue(source.is_absolute() and source.is_file())
        spec = importlib.util.spec_from_file_location("http_artifact_client", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        user = get_user_model().objects.create_user(username="artifact-http-test")
        flow = uuid4()
        dataset = LEGACY_DATASET_ID
        execution_spec = make_spec(read_release(), dataset, "replay", {}, dataset, dataset)
        run = EvaluationRun.objects.create(
            dataset_id=dataset,
            requested_by=user,
            prefect_flow_run_id=flow,
            execution_mode="replay",
            status="RUNNING",
            execution_spec=execution_spec,
            execution_spec_sha256=digest(execution_spec),
        )
        with patch.dict(
            os.environ,
            {
                "LLMOPS_BUDGET_TOKEN": "offline-artifact-test-token-32-bytes",
                "LLMOPS_OPS_API_URL": self.live_server_url,
            },
        ):
            client = module.ArtifactClient(str(run.pk), str(flow), run.execution_spec_sha256)
            client.claim()
            raw = json.dumps(
                {**run_parameters(run), "prefect_flow_run_id": str(flow), "question": "신청 자격"},
                ensure_ascii=False,
            ).encode()
            self.assertEqual(client.put("request.json", raw), hashlib.sha256(raw).hexdigest())
            self.assertEqual(client.get(run.pk, "request.json"), raw)
            first = b'{"completed":false,"cases":[]}'
            updated = b'{"completed":true,"cases":[]}'
            client.put("capture/capture.json", first)
            client.put("capture/capture.json", updated)
            self.assertEqual(client.get(run.pk, "capture/capture.json"), updated)
            self.assertEqual(
                client.put("capture/capture.json", updated), hashlib.sha256(updated).hexdigest()
            )
            # Exceed Django's usual in-memory request limit and the size of the
            # largest audited existing JSON file; do not truncate saved results.
            large = json.dumps(
                {"completed": True, "cases": [], "padding": "x" * (4 * 1024 * 1024)}
            ).encode()
            client.put("capture/capture.json", large)
            self.assertEqual(client.get(run.pk, "capture/capture.json"), large)

            comparison, manifest = comparison_fixture(execution_spec)
            manifest.update(
                report_format=RUN_COMPARISON_FORMAT, comparison_sha256=digest(comparison)
            )
            rows = [{"case_id": case} for case in comparison["case_ids"]]
            rows[0]["padding"] = "y" * (3 * 1024 * 1024)
            records = {
                "request.json": raw,
                "capture/capture.json": large,
                "evaluation/manifest.json": json.dumps(manifest).encode(),
                "evaluation/results.json": json.dumps(
                    rows,
                    ensure_ascii=False,
                ).encode(),
            }
            with patch.object(client, "_request", wraps=client._request) as post:
                client.finish_results(records, comparison)
                post.assert_called_once()
                self.assertEqual(post.call_args.args[:2], ("POST", "artifact-writer/finish"))
                self.assertNotIn(
                    "capture/capture.json", json.loads(post.call_args.args[2])["records"]
                )
            client.finish_results(records, comparison)
            with self.assertRaises(module.ArtifactUnavailable):
                client.finish_results(records, {**comparison, "cases": []})

        self.assertTrue(EvaluationArtifactWriter.objects.get(run_id=run.pk).journal_synced)
        self.assertEqual(
            bytes(
                EvaluationArtifact.objects.get(
                    run_id=run.pk, name="evaluation/results.json"
                ).content
            ),
            records["evaluation/results.json"],
        )
        run.refresh_from_db()
        self.assertEqual(run.comparison, comparison)
        self.assertFalse(
            EvaluationArtifact.objects.filter(
                run_id=run.pk, name="evaluation/comparison.json"
            ).exists()
        )
        record = EvaluationArtifact.objects.get(run_id=run.pk, name="capture/capture.json")
        self.assertEqual(bytes(record.content), large)
        self.assertEqual(record.version, 3)
