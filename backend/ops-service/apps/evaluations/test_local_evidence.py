from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import SimpleTestCase, override_settings

from . import artifact_store
from .catalog import DATASETS, LEGACY_DATASET_ID


class LocalEvidenceTests(SimpleTestCase):
    def test_local_evidence_requires_the_requested_file(self):
        name = DATASETS[LEGACY_DATASET_ID]["fixture"]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"fixture")
            with override_settings(LLMOPS_EVIDENCE_DIR=root):
                self.assertEqual(artifact_store.read_evidence(name), b"fixture")
                target.unlink()
                with self.assertRaises(artifact_store.ResultsUnavailable):
                    artifact_store.read_evidence(name)
