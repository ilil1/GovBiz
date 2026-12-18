import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from infrastructure.compose.scripts import ops_compose_maintenance_restore as restore
from infrastructure.compose.scripts import ops_compose_vector_cache_cleanup as cleanup


@unittest.skipUnless(os.name == "posix", "Secure dirfd operations require POSIX")
class VectorCachePreviewTests(unittest.TestCase):
    def setUp(self):
        contracts = Path(__file__).resolve().parents[3] / "packages/govbiz-evaluation-contracts/src"
        self.enterContext(patch.object(sys, "path", [str(contracts), *sys.path]))
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache = self.root / "vector-cache"
        self.cache.mkdir()
        key = "a" * 64
        self.path = self.cache / (key + ".json")
        self.raw = json.dumps(
            {
                "schema_version": 1,
                "key": key,
                "dimensions": 2,
                "points": [{"id": str(uuid4()), "vector": [0.1, 0.2], "payload": {}}],
            }
        ).encode()
        self.path.write_bytes(self.raw)
        self.evidence = {
            "vector-cache/" + self.path.name: {
                "kind": "file",
                "size": len(self.raw),
                "sha256": hashlib.sha256(self.raw).hexdigest(),
                "stream_verified": True,
            }
        }

    def test_valid_matching_cache_is_read_only(self):
        result = cleanup.preview(self.root, verified_archive_entries=self.evidence)
        self.assertEqual(len(result["files"]), 1)
        self.assertFalse(result["deletion_supported"])
        self.assertEqual(self.path.read_bytes(), self.raw)

    def test_mismatch_or_unexpected_file_preserves_everything(self):
        self.path.write_bytes(self.raw + b" ")
        with self.assertRaises(ValueError):
            cleanup.preview(self.root, verified_archive_entries=self.evidence)
        self.path.write_bytes(self.raw)
        unknown = self.cache / "unknown"
        unknown.write_bytes(b"retain")
        with self.assertRaises(ValueError):
            cleanup.preview(self.root, verified_archive_entries=self.evidence)
        self.assertEqual(unknown.read_bytes(), b"retain")
        self.assertEqual(self.path.read_bytes(), self.raw)

    def test_symlink_or_hardlink_is_rejected(self):
        self.path.unlink()
        target = self.root / "target"
        target.write_bytes(self.raw)
        self.path.symlink_to(target)
        with self.assertRaises(OSError):
            cleanup.preview(self.root, verified_archive_entries=self.evidence)
        self.path.unlink()
        os.link(target, self.path)
        with self.assertRaises(ValueError):
            cleanup.preview(self.root, verified_archive_entries=self.evidence)
        self.assertEqual(target.read_bytes(), self.raw)

    def test_matching_invalid_schema_is_not_a_vector_cache(self):
        raw = b'{"not":"a cache"}'
        self.path.write_bytes(raw)
        self.evidence["vector-cache/" + self.path.name].update(
            size=len(raw), sha256=hashlib.sha256(raw).hexdigest()
        )
        with self.assertRaises(ValueError):
            cleanup.preview(self.root, verified_archive_entries=self.evidence)

    def test_only_verified_strict_cache_evidence_is_exposed(self):
        self.assertEqual(restore._vector_cache_evidence(self.evidence), self.evidence)
        self.evidence["vector-cache/" + self.path.name]["stream_verified"] = False
        with self.assertRaises(restore.RestoreError):
            restore._vector_cache_evidence(self.evidence)
