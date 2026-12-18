"""Check archived evidence separately from the metadata-only runner bundle."""

import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "llmops/scripts/bundle_runner_inputs.py"
spec = importlib.util.spec_from_file_location("runner_bundle", SCRIPT)
bundle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bundle)


class RunnerInputBundleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.owner = self.root / bundle.CONTRACTS
        self.owner.mkdir(parents=True)
        evidence = self.root / bundle.EVIDENCE
        evidence.mkdir(parents=True)
        self.fixture = b'{"fixture": 1}\n'
        self.capture = b'{"capture": 1}\n'
        (evidence / "fixture.json").write_bytes(self.fixture)
        (evidence / "capture.json").write_bytes(self.capture)
        (evidence / "raw-private.json").write_text("must never be bundled")
        self.catalog = [
            {
                "id": "fixed",
                "fixture": "fixture.json",
                "fixture_sha256": hashlib.sha256(self.fixture).hexdigest(),
                "captures": [{"id": "capture", "path": "capture.json"}],
            }
        ]
        self.release = {
            "datasets": {
                "fixed": {
                    "fixture_sha256": hashlib.sha256(self.fixture).hexdigest(),
                    "captures": {"capture": hashlib.sha256(self.capture).hexdigest()},
                }
            }
        }
        for name in bundle.METADATA:
            path = self.root / bundle.METADATA_SOURCES.get(name, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name)
        self.save()

    def save(self):
        (self.owner / "capture_catalog.json").write_text(json.dumps(self.catalog))
        (self.owner / "execution_release.json").write_text(json.dumps(self.release))

    def test_only_dependency_metadata_is_included(self):
        self.assertEqual(bundle.verify_history(self.root), 2)
        self.assertEqual(bundle.bundle(self.root), len(bundle.METADATA))
        installed = self.owner / "_inputs"
        self.assertEqual(
            (installed / "evaluation/pyproject.toml").read_text(),
            (self.root / "llm-evaluation-pipelines/engine/pyproject.toml").read_text(),
        )
        self.assertEqual({p.relative_to(installed).as_posix() for p in installed.rglob("*") if p.is_file()},
                         set(bundle.METADATA))

    def test_archive_drift_is_detected_without_affecting_the_runner(self):
        (self.root / bundle.EVIDENCE / "capture.json").write_text("changed")
        with self.assertRaisesRegex(ValueError, "differs from approved"):
            bundle.verify_history(self.root)
        self.assertEqual(bundle.bundle(self.root), len(bundle.METADATA))

    def test_catalog_cannot_select_outside_evidence(self):
        self.catalog[0]["fixture"] = "../../outside.json"
        self.save()
        with self.assertRaisesRegex(ValueError, "Invalid registered"):
            bundle.verify_history(self.root)

    def test_symlink_cannot_select_outside_evidence(self):
        path = self.root / bundle.EVIDENCE / "fixture.json"
        path.unlink()
        outside = self.root / "outside.json"
        outside.write_bytes(self.fixture)
        path.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "escapes evidence"):
            bundle.verify_history(self.root)

    def test_later_catalog_registration_is_verified_but_not_bundled(self):
        raw = b'{"new":true}'
        evidence = self.root / bundle.EVIDENCE
        (evidence / "new-capture.json").write_bytes(raw)
        self.catalog[0]["captures"].append({"id": "new", "path": "new-capture.json"})
        self.release["datasets"]["fixed"]["captures"]["new"] = hashlib.sha256(raw).hexdigest()
        self.save()
        self.assertEqual(bundle.verify_history(self.root), 3)
        bundle.bundle(self.root)
        self.assertFalse(list((self.owner / "_inputs").rglob("*.json")))


if __name__ == "__main__":
    unittest.main()
