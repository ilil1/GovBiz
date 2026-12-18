import os
import unittest
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_vector_cache_staging as staging
from test_ops_compose_vector_cache_cleanup import VectorCachePreviewTests


@unittest.skipUnless(os.name == "posix", "Secure dirfd operations require POSIX")
class VectorCacheStagingTests(VectorCachePreviewTests):
    def setUp(self):
        super().setUp()
        self.recovery = self.root.parent / (self.root.name + "-private")
        self.recovery.mkdir(mode=0o700)
        self.addCleanup(self._remove_recovery)

    def _remove_recovery(self):
        import shutil

        shutil.rmtree(self.recovery)

    def test_disabled_without_verified_boundary(self):
        with self.assertRaises(ValueError):
            staging.stage(self.root, self.recovery, evidence=self.evidence, verified_window=True)
        self.assertEqual(self.path.read_bytes(), self.raw)

    def test_verified_stage_and_recovery(self):
        with patch.object(staging, "CACHE_STAGING_VERIFIED", True):
            result = staging.stage(
                self.root, self.recovery, evidence=self.evidence, verified_window=True
            )
            self.assertEqual(result["files"], 1)
            self.assertFalse(self.cache.exists())
            self.assertEqual(
                (self.recovery / "vector-cache" / self.path.name).read_bytes(), self.raw
            )
            staging.restore(self.root, self.recovery, evidence=self.evidence, verified_window=True)
        self.assertEqual(self.path.read_bytes(), self.raw)

    def test_failure_after_removal_restores_original(self):
        unlink = staging.os.unlink

        def lose_reply(name, *args, **kwargs):
            if name == self.path.name:
                unlink(name, *args, **kwargs)
                raise OSError("synthetic lost reply")
            return unlink(name, *args, **kwargs)

        with (
            patch.object(staging, "CACHE_STAGING_VERIFIED", True),
            patch.object(staging.os, "unlink", side_effect=lose_reply),
        ):
            with self.assertRaises(OSError):
                staging.stage(
                    self.root, self.recovery, evidence=self.evidence, verified_window=True
                )
        self.assertEqual(self.path.read_bytes(), self.raw)
        self.assertEqual((self.recovery / "vector-cache" / self.path.name).read_bytes(), self.raw)

    def test_conflicting_existing_file_is_never_overwritten(self):
        with patch.object(staging, "CACHE_STAGING_VERIFIED", True):
            staging.stage(self.root, self.recovery, evidence=self.evidence, verified_window=True)
            self.cache.mkdir()
            self.path.write_bytes(b"do not overwrite")
            with self.assertRaises(ValueError):
                staging.restore(
                    self.root, self.recovery, evidence=self.evidence, verified_window=True
                )
        self.assertEqual(self.path.read_bytes(), b"do not overwrite")
        self.assertEqual((self.recovery / "vector-cache" / self.path.name).read_bytes(), self.raw)
