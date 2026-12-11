from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from . import artifact_store
from .catalog import DATASETS, LEGACY_DATASET_ID


class LocalEvidenceTests(SimpleTestCase):
    def test_local_evidence_does_not_use_the_artifact_server(self):
        name = DATASETS[LEGACY_DATASET_ID]["fixture"]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"fixture")
            with override_settings(
                LLMOPS_ARTIFACT_URL="http://artifacts:8010",
                LLMOPS_LOCAL_EVIDENCE=True,
                LLMOPS_EVIDENCE_DIR=root,
            ):
                with patch.object(artifact_store, "remote_read", side_effect=AssertionError):
                    self.assertEqual(artifact_store.read_evidence(name), b"fixture")
                    target.unlink()
                    with self.assertRaises(artifact_store.ResultsUnavailable):
                        artifact_store.read_evidence(name)
