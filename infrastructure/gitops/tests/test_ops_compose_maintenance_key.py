import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_maintenance_key as keys


class PrivateKeyTests(unittest.TestCase):
    def test_longest_mount_prevents_drvfs_inside_ext4(self):
        mounts = (
            "10 1 8:1 / / rw - ext4 /dev/root rw\n"
            "11 10 0:99 / /mnt/c rw - 9p drvfs rw\n"
            "12 10 0:98 / /tmp rw - tmpfs tmpfs rw\n"
        )
        with patch.object(Path, "resolve", lambda self, strict=True: self):
            self.assertEqual(keys.mount_type("/mnt/c/private/key", mounts), "9p")
            self.assertEqual(keys.mount_type("/home/user/key", mounts), "ext4")
            self.assertEqual(keys.mount_type("/tmp/key", mounts), "tmpfs")

    def test_private_regular_key_and_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / "key"
            key.write_bytes(b"a" * 64 + b"\n")
            os.chmod(key, 0o600)
            with patch.object(keys, "mount_type", return_value="ext4"):
                self.assertEqual(keys.read_private_key(key), b"a" * 64 + b"\n")
                os.chmod(key, 0o644)
                with self.assertRaisesRegex(ValueError, "0600"):
                    keys.read_private_key(key)

    def test_rejects_non_ext4_and_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / "key"
            key.write_bytes(b"b" * 64)
            os.chmod(key, 0o600)
            with patch.object(keys, "mount_type", return_value="9p"):
                with self.assertRaisesRegex(ValueError, "ext4"):
                    keys.read_private_key(key)
            link = Path(directory) / "link"
            link.symlink_to(key)
            with patch.object(keys, "mount_type", return_value="ext4"):
                with self.assertRaises(OSError):
                    keys.read_private_key(link)


if __name__ == "__main__":
    unittest.main()
