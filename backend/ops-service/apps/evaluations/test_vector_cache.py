"""과거 벡터 파일의 조회, 원격 조회 실패와 접수 예산을 DB·모델 호출 없이 검증한다."""

import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase, override_settings
from govbiz_evaluation_contracts import vector_cache

from .artifact_server import application
from .artifact_store import ResultsUnavailable, remote_read
from .catalog import LEGACY_DATASET_ID, live_config
from .execution_spec import make_spec, read_release
from .test_artifact_store import TOKEN, ArtifactServerMixin


class VectorCacheTests(ArtifactServerMixin, SimpleTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.key = "a" * 64
        self.points = [{"id": str(uuid4()), "vector": [1.0, 0.0], "payload": {"text": "한글 근거"}}]

    def write_historical_file(self):
        raw = json.dumps(
            {"schema_version": 1, "key": self.key, "dimensions": 2, "points": self.points}
        ).encode()
        path = self.root / vector_cache.cache_name(self.key)
        path.parent.mkdir()
        path.write_bytes(raw)
        return sha256(raw).hexdigest()

    def test_concurrent_readers_preserve_the_existing_file(self):
        from concurrent.futures import ThreadPoolExecutor

        expected = self.write_historical_file()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: vector_cache.status(self.root, self.key), range(4)))
        self.assertEqual(results, [{"key": self.key, "sha256": expected}] * 4)
        raw = (self.root / vector_cache.cache_name(self.key)).read_bytes()
        self.assertEqual(sha256(raw).hexdigest(), expected)

    def test_only_missing_file_is_a_cache_miss(self):
        self.assertIsNone(vector_cache.status(self.root, self.key)["sha256"])
        fingerprint = self.write_historical_file()
        self.assertEqual(vector_cache.read(self.root, self.key, fingerprint)[1], fingerprint)
        target = self.root / vector_cache.cache_name(self.key)
        target.write_bytes(target.read_bytes() + b" ")
        with self.assertRaisesMessage(ValueError, "changed"):
            vector_cache.read(self.root, self.key, fingerprint)
        target.write_text('{"bad":true}')
        with self.assertRaises(ValueError):
            vector_cache.status(self.root, self.key)
        target.unlink()
        target.symlink_to(self.root / "absent")
        with self.assertRaises((ValueError, OSError)):
            vector_cache.status(self.root, self.key)
        with self.assertRaises(ValueError):
            vector_cache.status(self.root, "../secret")

    def test_http_storage_returns_only_authenticated_identity_and_fails_closed(self):
        fingerprint = self.write_historical_file()

        def status(key):
            return json.loads(remote_read("/v1/vector-cache/" + key, max_bytes=1024))

        url = self.serve(application(self.root, self.root, TOKEN))
        with override_settings(LLMOPS_ARTIFACT_URL=url, LLMOPS_ARTIFACT_TOKEN=TOKEN):
            self.assertEqual(status(self.key), {"key": self.key, "sha256": fingerprint})
            self.assertEqual(status("b" * 64), {"key": "b" * 64, "sha256": None})
            (self.root / vector_cache.cache_name(self.key)).write_text("broken")
            with self.assertRaises(ResultsUnavailable):
                status(self.key)
        with override_settings(LLMOPS_ARTIFACT_URL=url, LLMOPS_ARTIFACT_TOKEN="wrong"):
            with self.assertRaises(ResultsUnavailable):
                status("b" * 64)

    def test_fixed_context_plan_does_not_use_the_vector_cache(self):
        dataset = LEGACY_DATASET_ID
        cold = live_config(dataset)
        self.write_historical_file()
        with patch.object(vector_cache, "status") as lookup:
            warm = live_config(dataset)
        lookup.assert_not_called()
        self.assertEqual(cold, warm)
        spec = make_spec(read_release(), dataset, "live", warm, "new-model-response", dataset)
        self.assertEqual(
            [item["kind"] for item in spec["model_operations"]],
            ["answer"] * warm["max_model_calls"],
        )
        self.assertEqual(
            warm["max_model_calls"] * warm["max_input_tokens"],
            sum(item["max_input_tokens"] for item in spec["model_operations"]),
        )
        self.assertNotIn("max_total_input_tokens", warm)
