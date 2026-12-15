"""메모리에서 Ops DB로 보낸 실제 사용량 영수증의 조회 및 보정 검증."""

import json
import os
import runpy
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.test import LiveServerTestCase, override_settings

from . import test_usage_correction as receipts
from .models import EvaluationArtifact, EvaluationArtifactWriter, EvaluationUsageCorrection
from .test_budget import TOKEN, USAGE
from .usage_correction import CorrectionUnavailable, correct_usage, read_receipt


@override_settings(
    LLMOPS_LIVE_ENABLED=True,
    LLMOPS_BUDGET_TOKEN=TOKEN,
    LLMOPS_INCREMENTAL_BUDGET_ENABLED=False,
    MEDIA_URL="/media/",
    STATIC_URL="/static/",
)
class ResultBudgetIntegrationTests(LiveServerTestCase):
    max_calls = 8
    include_relevancy = False
    pending_sequence = 5
    setUp = receipts.FaithfulnessUsageCorrectionTests.setUp
    action = receipts.FaithfulnessUsageCorrectionTests.action

    def test_signed_receipt_is_correctable_from_db_and_rotation_rejects_old_signature(self):
        # Ops 가상환경에서는 실행기 패키지 전체 대신 실제 저장 경로의 두 모듈만 읽는다.
        root = settings.BASE_DIR.parent.parent / "llm-evaluation-pipelines"
        artifact_source = Path(
            os.environ.get(
                "OPS_TEST_ARTIFACT_CLIENT_PATH", root / "engine/integrations/artifact_client.py"
            )
        )
        memory_source = Path(
            os.environ.get("OPS_TEST_MEMORY_RESULTS_PATH", root / "orchestration/memory_results.py")
        )
        for source in (artifact_source, memory_source):
            self.assertTrue(source.is_absolute() and source.is_file(), str(source))
        artifacts = runpy.run_path(str(artifact_source))
        memory = runpy.run_path(str(memory_source))
        marker = {
            "request_id": str(self.run.pk),
            "prefect_flow_run_id": str(self.run.prefect_flow_run_id),
            "execution_spec_sha256": self.run.execution_spec_sha256,
        }
        output = memory["MemoryResults"]() / str(self.run.pk)
        (output / "request.json").write_text(json.dumps(marker))
        receipt = self.path.read_bytes()
        (output / "capture" / self.path.name).write_bytes(receipt)
        with patch.dict(
            os.environ,
            {"LLMOPS_BUDGET_TOKEN": TOKEN, "LLMOPS_OPS_API_URL": self.live_server_url},
        ):
            client = artifacts["ArtifactClient"](
                str(self.run.pk), str(self.run.prefect_flow_run_id), self.run.execution_spec_sha256
            )
            client.claim()
            memory["flush_results"](client, output)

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
