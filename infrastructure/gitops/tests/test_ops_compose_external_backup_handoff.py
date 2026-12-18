"""Free tests of the native WSL external backup handoff."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_external_backup as external
from infrastructure.compose.scripts import ops_compose_external_backup_docker as reader
from infrastructure.compose.scripts import ops_compose_external_backup_handoff as handoff
from infrastructure.compose.scripts import ops_compose_maintenance_stream as stream


@unittest.skipUnless(os.name == "posix", "Private ext4 test requires POSIX")
class LocalExternalHandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get("GOVBIZ_EXTERNAL_TEST_ROOT"))
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.original = self.root / "original"
        self.archives = self.root / "archives"
        self.keys = self.root / "keys"
        for path in (self.original, self.archives, self.keys):
            path.mkdir(mode=0o700)
        self.archive = self.original / "backup"
        self.keyfile = self.original / "key"
        self.key = b"a" * 64
        self.keyfile.write_bytes(self.key)
        self.keyfile.chmod(0o600)
        self.plain = b"synthetic authenticated backup" * 100
        stream.seal_stream([self.plain], self.key, self.archive, 100_000)
        self.args = dict(
            archive=self.archive,
            key_file=self.keyfile,
            mysql_image="sha256:" + "a" * 64,
            reader_image="sha256:" + "b" * 64,
            restore_image="sha256:" + "c" * 64,
            host_free_bytes=2 * 1024**3,
            config={"archive_dir": self.archives, "key_dir": self.keys},
        )
        self.enterContext(patch.dict(os.environ, {"WSL_DISTRO_NAME": "synthetic", "HOME": str(self.root)}))
        self.enterContext(patch.object(handoff, "EXTERNAL_HANDOFF_VERIFIED", True))
        self.enterContext(patch.object(external, "EXTERNAL_COPY_VERIFIED", True))
        self.enterContext(patch.object(reader, "DOCKER_EXTERNAL_COPY_VERIFIED", True))
        self.enterContext(patch.object(reader, "engine_free_bytes", return_value=2 * 1024**3))
        self.enterContext(
            patch("infrastructure.compose.scripts.ops_compose_maintenance_capture.host_c_free_bytes", return_value=2 * 1024**3)
        )

    def verify(self, archive, key, *_args):
        self.assertEqual(b"".join(stream.open_stream(archive, key, 100_000)), self.plain)
        return {"status": "VERIFIED"}

    def test_authenticated_copy_is_independent_of_original_files(self):
        with patch.object(handoff.restore, "verify_archive", side_effect=self.verify):
            result = handoff.copy_and_verify(**self.args)
        self.assertEqual(result["status"], "VERIFIED")
        self.archive.unlink()
        self.keyfile.unlink()
        copied_key = (self.keys / "external.key").read_bytes()
        self.assertEqual(
            b"".join(stream.open_stream(self.archives / "external.snapshot", copied_key, 100_000)),
            self.plain,
        )

    def test_failed_restore_preserves_both_original_and_copy(self):
        with patch.object(
            handoff.restore, "verify_archive", side_effect=ValueError("synthetic restore failure")
        ):
            with self.assertRaises(ValueError):
                handoff.copy_and_verify(**self.args)
        self.assertTrue(self.archive.is_file())
        self.assertTrue((self.archives / "external.snapshot").is_file())
        self.assertTrue((self.keys / "external.key").is_file())

    def test_overlapping_recovery_directory_is_rejected(self):
        self.args["config"]["archive_dir"] = self.original
        with self.assertRaisesRegex(ValueError, "overlap"):
            handoff.copy_and_verify(**self.args)
        self.assertEqual(set(p.name for p in self.original.iterdir()), {"backup", "key"})
