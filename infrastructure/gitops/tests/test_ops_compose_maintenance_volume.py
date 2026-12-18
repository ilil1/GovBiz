import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_maintenance_volume as volume


class VolumeStreamTests(unittest.TestCase):
    def test_round_trip_preserves_bytes_and_inventory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, restored = root / "source", root / "restored"
            source.mkdir()
            restored.mkdir()
            (source / "한글").mkdir()
            (source / "한글" / "data").write_bytes(b"abc" * (volume.CHUNK + 17))
            (source / "empty").write_bytes(b"")
            archive = io.BytesIO()
            volume.capture(source, archive)
            archive.seek(0)
            result = volume.restore(restored, archive)
            self.assertEqual(result["entries"], 4)
            self.assertEqual(
                (restored / "한글" / "data").read_bytes(), b"abc" * (volume.CHUNK + 17)
            )
            self.assertEqual(volume.inventory(source), volume.inventory(restored))

    def test_rejects_oversized_file_before_reading(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "payload").write_bytes(b"12345")
            with (
                patch.object(volume, "MAX_BYTES", 4),
                self.assertRaisesRegex(ValueError, "size limit"),
            ):
                volume.capture(root, io.BytesIO())

    def test_rejects_link_in_source(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "unsafe").symlink_to("/etc/passwd")
            with self.assertRaisesRegex(ValueError, "Links"):
                volume.capture(root, io.BytesIO())

    def test_rejects_traversal_and_tampered_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            row = {
                "entry": "../escape",
                "kind": "file",
                "mode": 384,
                "uid": 0,
                "gid": 0,
                "mtime_ns": 0,
                "size": 0,
            }
            with self.assertRaises(ValueError):
                volume.restore(root, io.BytesIO((json.dumps(row) + "\n").encode()))
            source = root / "source"
            source.mkdir()
            (source / "file").write_bytes(b"safe")
            archive = io.BytesIO()
            volume.capture(source, archive)
            target = root / "target"
            target.mkdir()
            bad = archive.getvalue().replace(b"c2FmZQ==", b"ZXZpbA==")
            with self.assertRaisesRegex(ValueError, "digest"):
                volume.restore(target, io.BytesIO(bad))

    def test_restore_destination_must_be_tmpfs(self):
        with tempfile.TemporaryDirectory(dir="/dev/shm") as temp:
            volume.assert_tmpfs(temp)
        with self.assertRaisesRegex(ValueError, "tmpfs"):
            volume.assert_tmpfs("/src")


if __name__ == "__main__":
    unittest.main()
