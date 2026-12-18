import hashlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_external_backup as external
from infrastructure.compose.scripts import ops_compose_external_backup_docker as reader
from infrastructure.compose.scripts import ops_compose_maintenance_key as keys
from infrastructure.compose.scripts import ops_compose_maintenance_stream as stream


@unittest.skipUnless(os.name == "posix", "Private external backup requires POSIX")
class ExternalBackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get("GOVBIZ_EXTERNAL_TEST_ROOT"))
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.archive_dir = self.root / "archive"
        self.key_dir = self.root / "keys"
        self.archive_dir.mkdir(mode=0o700)
        self.key_dir.mkdir(mode=0o700)
        self.raw = b"synthetic encrypted archive\x00\xff" * 3000
        self.key = b"a" * 64

    def args(self):
        return dict(
            archive_name="backup.enc",
            key_name="key",
            archive_stream=io.BytesIO(self.raw),
            key_stream=io.BytesIO(self.key),
            archive_size=len(self.raw),
            archive_sha256=hashlib.sha256(self.raw).hexdigest(),
            key_sha256=hashlib.sha256(self.key).hexdigest(),
            host_free_bytes=2 * 1024**3,
            docker_free_bytes=2 * 1024**3,
            authenticated_source=True,
        )

    @patch.object(external, "EXTERNAL_COPY_VERIFIED", False)
    def test_requires_explicit_guard(self):
        with self.assertRaises(ValueError):
            external.publish(self.archive_dir, self.key_dir, **self.args())
        self.assertEqual(list(self.archive_dir.iterdir()), [])

    def test_copies_and_rechecks_independent_private_files(self):
        with patch.object(external, "EXTERNAL_COPY_VERIFIED", True):
            report = external.publish(self.archive_dir, self.key_dir, **self.args())
        self.assertEqual(report["status"], "COPIED")
        self.assertEqual((self.archive_dir / "backup.enc").read_bytes(), self.raw)
        self.assertEqual((self.key_dir / "key").read_bytes(), self.key)
        self.assertEqual((self.archive_dir / "backup.enc").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.key_dir / "key").stat().st_mode & 0o777, 0o600)

    def test_changed_stream_removes_temporary_copy(self):
        args = self.args()
        args["archive_stream"] = io.BytesIO(self.raw[:-1] + b"x")
        with patch.object(external, "EXTERNAL_COPY_VERIFIED", True), self.assertRaises(ValueError):
            external.publish(self.archive_dir, self.key_dir, **args)
        self.assertEqual(list(self.archive_dir.iterdir()), [])
        self.assertEqual(list(self.key_dir.iterdir()), [])

    def test_interrupted_stream_removes_temporary_copy(self):
        class Interrupted(io.BytesIO):
            def read(self, size):
                raise OSError("synthetic interruption")

        args = self.args()
        args["archive_stream"] = Interrupted(self.raw)
        with patch.object(external, "EXTERNAL_COPY_VERIFIED", True), self.assertRaises(OSError):
            external.publish(self.archive_dir, self.key_dir, **args)
        self.assertEqual(list(self.archive_dir.iterdir()), [])

    def test_existing_archive_never_overwritten(self):
        target = self.archive_dir / "backup.enc"
        target.write_bytes(b"preserve")
        with (
            patch.object(external, "EXTERNAL_COPY_VERIFIED", True),
            self.assertRaises(FileExistsError),
        ):
            external.publish(self.archive_dir, self.key_dir, **self.args())
        self.assertEqual(target.read_bytes(), b"preserve")
        self.assertEqual(list(self.archive_dir.iterdir()), [target])

    def test_same_key_directory_rejected(self):
        with patch.object(external, "EXTERNAL_COPY_VERIFIED", True), self.assertRaises(ValueError):
            external.publish(self.archive_dir, self.archive_dir, **self.args())
        self.assertEqual(list(self.archive_dir.iterdir()), [])

    def test_three_copies_and_reserve_required_before_writing(self):
        args = self.args()
        args["host_free_bytes"] = 2 * len(self.raw) + 128 * 1024 * 1024 - 1
        with patch.object(external, "EXTERNAL_COPY_VERIFIED", True), self.assertRaises(ValueError):
            external.publish(self.archive_dir, self.key_dir, **args)
        self.assertEqual(list(self.archive_dir.iterdir()), [])
        self.assertEqual(list(self.key_dir.iterdir()), [])

    def test_authenticated_copy_survives_removal_of_source(self):
        plain = b"synthetic evaluation history" * 200
        source = self.root / "temporary-original"
        stream.seal_stream([plain], self.key, source, 100_000)
        encrypted = source.read_bytes()
        args = self.args()
        args.update(
            archive_stream=io.BytesIO(encrypted),
            archive_size=len(encrypted),
            archive_sha256=hashlib.sha256(encrypted).hexdigest(),
        )
        with patch.object(external, "EXTERNAL_COPY_VERIFIED", True):
            external.publish(self.archive_dir, self.key_dir, **args)
        source.unlink()
        restored_key = keys.read_private_key(self.key_dir / "key")
        recovered = b"".join(
            stream.open_stream(self.archive_dir / "backup.enc", restored_key, 100_000)
        )
        self.assertEqual(recovered, plain)

    def test_existing_original_not_charged_twice_at_copy_time(self):
        args = self.args()
        args["host_free_bytes"] = 2 * len(self.raw) + 128 * 1024 * 1024
        args["docker_free_bytes"] = 128 * 1024 * 1024
        with patch.object(external, "EXTERNAL_COPY_VERIFIED", True):
            external.publish(self.archive_dir, self.key_dir, **args)
        self.assertEqual((self.archive_dir / "backup.enc").read_bytes(), self.raw)

    def test_docker_headroom_required(self):
        args = self.args()
        args["docker_free_bytes"] = 128 * 1024 * 1024 - 1
        with patch.object(external, "EXTERNAL_COPY_VERIFIED", True), self.assertRaises(ValueError):
            external.publish(self.archive_dir, self.key_dir, **args)
        self.assertEqual(list(self.archive_dir.iterdir()), [])


class EngineSpaceProbeTests(unittest.TestCase):
    def test_probe_uses_pinned_image_and_no_data_mount(self):
        image = "sha256:" + "a" * 64
        with (
            patch.object(reader, "DOCKER_EXTERNAL_COPY_VERIFIED", True),
            patch.object(reader, "_run", side_effect=[image.encode(), b"123456789\n"]) as run,
        ):
            self.assertEqual(reader.engine_free_bytes(image), 123456789)
        args = run.call_args_list[1].args[0]
        self.assertIn("--network", args)
        self.assertIn("--read-only", args)
        self.assertNotIn("--mount", args)

    def test_invalid_or_unverified_space_fails_closed(self):
        image = "sha256:" + "a" * 64
        with (
            patch.object(reader, "DOCKER_EXTERNAL_COPY_VERIFIED", False),
            patch.object(reader, "_run") as run,
        ):
            with self.assertRaises(ValueError):
                reader.engine_free_bytes(image)
        run.assert_not_called()
        with (
            patch.object(reader, "DOCKER_EXTERNAL_COPY_VERIFIED", True),
            patch.object(reader, "_run", side_effect=[image.encode(), b"invalid"]),
        ):
            with self.assertRaises(ValueError):
                reader.engine_free_bytes(image)
