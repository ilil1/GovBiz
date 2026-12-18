"""Focused partial rollback checks; all Docker calls are test doubles."""

import unittest
from contextlib import nullcontext
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_release_recovery as release


class PartialRollbackTests(unittest.TestCase):
    def setUp(self):
        self.service = "ops-service"
        self.old = "a" * 64
        self.new = "b" * 64
        self.restored = "c" * 64
        self.old_image = "sha256:" + "d" * 64
        self.target_image = "sha256:" + "e" * 64
        self.expected = {
            "id": self.old,
            "image": self.old_image,
            "inspection_sha256": "f" * 64,
            "compose_name": "ops-service-1",
            "replace_label": None,
            "networks": {"synthetic": "9" * 64},
            "oom_kill_disable": None,
        }
        self.rendered = {"images": {self.service: "old-image"}}
        self.saved = {
            "project": "synthetic",
            "project_directory": "/tmp",
            "compose_files": ["/tmp/a"],
            "env_files": [],
            "original_render": self.rendered,
            "backup_sha256": "1" * 64,
            "target_images": {self.service: self.target_image},
            "target_render": {"service_hashes": {self.service: "2" * 64}},
        }
        self.record = {
            "version": 1,
            "backup": self.saved["backup_sha256"],
            "project": "synthetic",
            "service": self.service,
            "original": self.old,
            "target": self.new,
            "name": "ops-service-1",
        }

    def test_nested_recovery_lock_is_rejected_without_waiting(self):
        import os
        import tempfile
        from pathlib import Path

        if os.name != "posix":
            self.skipTest("POSIX lock")
        with tempfile.TemporaryDirectory() as temporary:
            output = str(Path(temporary) / "archive")
            with (
                patch.object(release, "PARTIAL_ROLLBACK_VERIFIED", True),
                patch.object(release.recovery.keys, "mount_type", return_value="ext4"),
                release.recovery.journal_lock(output + ".recovery"),
            ):
                with self.assertRaisesRegex(ValueError, "already in use"):
                    release.rollback_service(
                        output, b"key", self.service, query=lambda _: "0", mysql_identity="0" * 64
                    )

    @patch.object(release, "PARTIAL_ROLLBACK_VERIFIED", False)
    def test_default_guard_refuses_recovery(self):
        with self.assertRaisesRegex(ValueError, "not independently verified"):
            release.rollback_service(
                "/archive", b"key", self.service, query=lambda _: "", mysql_identity="0" * 64
            )

    def test_only_stopped_and_matching_target_is_accepted(self):
        item = {
            "Id": self.new,
            "Image": self.target_image,
            "Config": {
                "Labels": {
                    "com.docker.compose.config-hash": "2" * 64,
                    "com.docker.compose.replace": "ops-service-1",
                }
            },
            "State": {"Running": False, "Restarting": False},
        }
        with (
            patch.object(release.helper.storage, "inspect", return_value=item),
            patch.object(
                release.journal,
                "_service_config",
                return_value={"id": self.new, "image": self.target_image},
            ),
            patch.object(release.journal, "_compose_name", return_value="ops-service-1"),
        ):
            release._target(self.saved, self.expected, self.service, self.new)
            labels = item["Config"]["Labels"]
            for wrong in (self.new, self.old[:12], "ops-sync-1", None):
                labels["com.docker.compose.replace"] = wrong
                with self.subTest(label=wrong), self.assertRaises(ValueError):
                    release._target(self.saved, self.expected, self.service, self.new)
            labels["com.docker.compose.replace"] = self.old
            release._target(self.saved, self.expected, self.service, self.new)
            item["State"]["Running"] = True
            with self.assertRaises(ValueError):
                release._target(self.saved, self.expected, self.service, self.new)

    def execute(self, *, lost_reply=False):
        actual = {"id": self.restored, "image": self.old_image, "inspection_sha256": "f" * 64}
        item = {"State": {"Running": False, "Restarting": False}}
        commands = []

        def run(command, **kwargs):
            commands.append(command)
            if command[:3] == ["docker", "image", "inspect"]:
                return self.old_image.encode()
            if command[:3] == ["docker", "network", "inspect"]:
                return ("9" * 64).encode()
            if command[:2] == ["docker", "compose"]:
                if lost_reply:
                    raise ValueError("synthetic lost reply")
                return b""
            return self.restored.encode()

        with (
            patch.object(release, "PARTIAL_ROLLBACK_VERIFIED", True),
            patch.object(release.recovery, "journal_lock", return_value=nullcontext()),
            patch.object(release.recovery, "require_journal_lock"),
            patch.object(release, "_saved", return_value=(self.saved, self.expected)),
            patch.object(release, "_target"),
            patch.object(release, "_writers_stopped"),
            patch.object(release.recovery, "private_path", side_effect=lambda x: x),
            patch.object(release.helper, "_read", return_value=self.record),
            patch.object(release.helper, "_write") as write,
            patch.object(release.helper, "require_settled"),
            patch.object(release.quiet, "check_quiet"),
            patch.object(release.journal, "_render", return_value=self.rendered),
            patch.object(release.journal, "_service_config", return_value=actual),
            patch.object(release.journal, "_compose_name", return_value="ops-service-1"),
            patch.object(release.helper.storage, "inspect", return_value=item),
            patch.object(release.helper.storage, "run", side_effect=run),
            patch.object(
                release, "_archive_fingerprint", return_value=((1,), self.saved["backup_sha256"])
            ),
        ):
            if lost_reply:
                with self.assertRaises(ValueError):
                    release.rollback_service(
                        "/archive",
                        b"key",
                        self.service,
                        query=lambda _: "",
                        mysql_identity="0" * 64,
                    )
                write.assert_not_called()
            else:
                result = release.rollback_service(
                    "/archive", b"key", self.service, query=lambda _: "", mysql_identity="0" * 64
                )
                self.assertEqual(result, self.restored)
                write.assert_called_once()
        command = next(c for c in commands if c[:2] == ["docker", "compose"])
        for required in ("--no-start", "--no-deps", "--no-build", "--pull", "never"):
            self.assertIn(required, command)

    def test_recreates_without_starting_writers(self):
        self.execute()

    def test_started_service_rechecks_exact_runtime_and_network(self):
        receipt = {
            "version": 1,
            "backup": self.saved["backup_sha256"],
            "project": "synthetic",
            "service": self.service,
            "target": self.new,
            "restored": self.restored,
        }
        actual = {"id": self.restored, "image": self.old_image, "inspection_sha256": "f" * 64}
        item = {"State": {"Running": True, "Restarting": False}}
        with (
            patch.object(release, "_saved", return_value=(self.saved, self.expected)),
            patch.object(release.recovery, "private_path", side_effect=lambda x: x),
            patch.object(
                release.helper,
                "_read",
                side_effect=lambda path, key: receipt if "rollback-" in str(path) else self.record,
            ),
            patch.object(release.quiet, "check_quiet"),
            patch.object(release.journal, "_service_config", return_value=actual),
            patch.object(release.journal, "_compose_name", return_value="ops-service-1"),
            patch.object(release.helper.storage, "inspect", return_value=item),
            patch.object(
                release, "_archive_fingerprint", return_value=((1,), self.saved["backup_sha256"])
            ),
        ):
            release.verify_started_service("/archive", b"key", self.service, query=lambda _: "0")
            actual["inspection_sha256"] = "0" * 64
            with self.assertRaises(ValueError):
                release.verify_started_service(
                    "/archive", b"key", self.service, query=lambda _: "0"
                )

    def test_lost_reply_never_records_success(self):
        self.execute(lost_reply=True)


if __name__ == "__main__":
    unittest.main()
