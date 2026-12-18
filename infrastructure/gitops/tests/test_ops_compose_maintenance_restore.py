import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_maintenance_restore as restore
from infrastructure.compose.scripts import ops_compose_maintenance_sections as sections
from infrastructure.compose.scripts import ops_compose_maintenance_stream as stream

KEY = b"a" * 64
IMAGE = "sha256:" + "1" * 64
HELPER = "sha256:" + "2" * 64
RealTargets = restore._Targets


class RestoreTargetEnvironmentTests(unittest.TestCase):
    def test_wsl_without_existing_list_passes_only_generated_password_to_windows(self):
        with patch.dict(os.environ, {"WSL_DISTRO_NAME": "Ubuntu"}, clear=True):
            target = RealTargets(IMAGE, HELPER)
        self.assertEqual(target.env["WSLENV"], "MYSQL_ROOT_PASSWORD/w")
        self.assertRegex(target.env["MYSQL_ROOT_PASSWORD"], r"^[a-f0-9]{64}$")

    def test_wsl_preserves_other_entries_and_replaces_conflicting_password_flags(self):
        with patch.dict(
            os.environ,
            {
                "WSL_DISTRO_NAME": "Ubuntu",
                "WSLENV": "OTHER/w:MYSQL_ROOT_PASSWORD/u:PATH/p",
            },
            clear=True,
        ):
            target = RealTargets(IMAGE, HELPER)
        self.assertEqual(target.env["WSLENV"], "OTHER/w:PATH/p:MYSQL_ROOT_PASSWORD/w")

    def test_native_linux_does_not_modify_existing_wslenv(self):
        with patch.dict(os.environ, {"WSLENV": "OTHER/w"}, clear=True):
            target = RealTargets(IMAGE, HELPER)
        self.assertEqual(target.env["WSLENV"], "OTHER/w")


class FakeTargets:
    instances = []

    def __init__(self, *_):
        self.active = None
        self.payloads = {}
        self.started = False
        self.cleaned = False
        self.instances.append(self)

    def start_mysql(self, version):
        if version != "8.4.1":
            raise ValueError("wrong version")
        self.started = True

    def open_section(self, name):
        self.active = name
        self.payloads[name] = bytearray()

    def write(self, data):
        self.payloads[self.active].extend(data)

    def finish_section(self, name):
        self.active = None
        return (
            {"results": {}}
            if name == "results"
            else {"prefect": {}}
            if name == "prefect"
            else {}
        )

    def query(self, sql):
        return "sample" if "information_schema" in sql else "1"

    def dump_digest(self):
        return hashlib.sha256(b"synthetic dump").hexdigest()

    def cleanup(self):
        self.cleaned = True


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.archive = Path(self.temp.name) / "backup.enc"
        self.items = {
            "mysql": b"synthetic dump",
            "results": b"result",
            "evidence": b"evidence",
            "prefect": b"prefect",
        }
        self.expected_links = {"synthetic": True}
        self.metadata = {
            "schema_version": 1,
            "database": {
                "name": restore.DATABASE,
                "image": IMAGE,
                "version": "8.4.1",
                "dump_sha256": hashlib.sha256(self.items["mysql"]).hexdigest(),
                "table_counts": {"sample": 1},
            },
            "stores": {
                name: {
                    "stream_sha256": hashlib.sha256(self.items[name]).hexdigest(),
                    "stream_bytes": len(self.items[name]),
                }
                for name in ("results", "evidence", "prefect")
            },
            "links": self.expected_links,
        }
        self.image_patch = patch.object(
            restore, "_image", side_effect=lambda value: value
        )
        self.target_patch = patch.object(restore, "_Targets", FakeTargets)
        self.links_patch = patch.object(
            restore.links, "capture_links", return_value=self.expected_links
        )
        self.compare_patch = patch.object(
            restore.links, "compare_links", return_value={"original_defects": {}}
        )
        for item in (
            self.image_patch,
            self.target_patch,
            self.links_patch,
            self.compare_patch,
        ):
            item.start()
            self.addCleanup(item.stop)
        FakeTargets.instances = []

    def archive_sections(self, corrupt=False):
        metadata = json.dumps(self.metadata).encode()
        packed = b"".join(
            sections.pack_sections(
                [
                    ("metadata", [metadata]),
                    ("mysql", [self.items["mysql"]]),
                    ("results", [self.items["results"]]),
                    ("evidence", [self.items["evidence"]]),
                    ("prefect", [self.items["prefect"]]),
                ]
            )
        )
        if corrupt:
            packed = packed[:-1] + bytes([packed[-1] ^ 1])
        stream.seal_stream([packed], KEY, self.archive, len(packed))

    def test_authenticated_complete_archive_verifies_and_cleans(self):
        self.archive_sections()
        result = restore.verify_archive(self.archive, KEY, IMAGE, HELPER)
        self.assertEqual(result["status"], "VERIFIED")
        target = FakeTargets.instances[-1]
        self.assertTrue(target.started and target.cleaned)
        self.assertEqual(target.payloads["mysql"], self.items["mysql"])

    def test_wrong_key_does_not_create_database(self):
        self.archive_sections()
        with self.assertRaises(restore.RestoreError):
            restore.verify_archive(self.archive, b"b" * 64, IMAGE, HELPER)
        target = FakeTargets.instances[-1]
        self.assertFalse(target.started)
        self.assertTrue(target.cleaned)

    def test_html_evidence_only_follows_complete_verified_restore(self):
        self.archive_sections()
        name = "00000000-0000-0000-0000-000000000001/evaluation/report.html"
        entry = {"kind": "file", "size": 4, "sha256": "a" * 64, "stream_verified": True}
        original = FakeTargets.finish_section

        def restored_section(target, section):
            result = original(target, section)
            if section == "results":
                result["results"][name] = entry
            return result

        with patch.object(FakeTargets, "finish_section", restored_section):
            regular = restore.verify_archive(self.archive, KEY, IMAGE, HELPER)
            self.assertNotIn("html_evidence", regular)
            result = restore.verify_archive(
                self.archive, KEY, IMAGE, HELPER, include_html_evidence=True
            )
            self.assertEqual(result["html_evidence"], {name: entry})
            with patch.object(FakeTargets, "dump_digest", return_value="f" * 64):
                with self.assertRaises(restore.RestoreError):
                    restore.verify_archive(
                        self.archive, KEY, IMAGE, HELPER, include_html_evidence=True
                    )

    def test_invalid_html_evidence_is_rejected(self):
        name = "00000000-0000-0000-0000-000000000001/evaluation/report.html"
        with self.assertRaises(restore.RestoreError):
            restore._html_evidence(
                {
                    name: {
                        "kind": "file",
                        "size": 4,
                        "sha256": "a" * 64,
                        "stream_verified": False,
                    }
                }
            )

    def test_corrupt_section_fails_and_cleans_disposable_target(self):
        self.archive_sections(corrupt=True)
        with self.assertRaises(restore.RestoreError):
            restore.verify_archive(self.archive, KEY, IMAGE, HELPER)
        self.assertTrue(FakeTargets.instances[-1].cleaned)

    def test_different_database_count_fails_and_cleans(self):
        self.archive_sections()
        with patch.object(
            FakeTargets,
            "query",
            side_effect=lambda sql: "sample" if "information_schema" in sql else "2",
        ):
            with self.assertRaises(restore.RestoreError) as error:
                restore.verify_archive(self.archive, KEY, IMAGE, HELPER)
        self.assertIn("DATABASE_COUNTS", str(error.exception))
        self.assertTrue(FakeTargets.instances[-1].cleaned)

    def test_different_database_content_fails_and_cleans(self):
        self.archive_sections()
        with patch.object(FakeTargets, "dump_digest", return_value="f" * 64):
            with self.assertRaises(restore.RestoreError) as error:
                restore.verify_archive(self.archive, KEY, IMAGE, HELPER)
        self.assertIn("DATABASE_CONTENT", str(error.exception))
        self.assertTrue(FakeTargets.instances[-1].cleaned)

    def test_different_store_digest_fails_and_cleans(self):
        self.metadata["stores"]["results"]["stream_sha256"] = "f" * 64
        self.archive_sections()
        with self.assertRaises(restore.RestoreError) as error:
            restore.verify_archive(self.archive, KEY, IMAGE, HELPER)
        self.assertIn("SECTION_DIGEST", str(error.exception))
        self.assertTrue(FakeTargets.instances[-1].cleaned)

    def test_metadata_rejects_wrong_image_version_and_boolean_counts(self):
        for key, value in (
            ("image", HELPER),
            ("version", "5.7.0"),
            ("table_counts", {"sample": True}),
        ):
            with self.subTest(field=key):
                original = self.metadata["database"][key]
                self.metadata["database"][key] = value
                with self.assertRaises(restore.RestoreError):
                    restore._metadata(self.metadata, IMAGE)
                self.metadata["database"][key] = original

    def test_temp_container_logging_disabled_and_only_owned_id_is_removed(self):
        identity = "f" * 64
        commands = []

        def run(args, **kwargs):
            commands.append(args)
            return (identity + "\n").encode() if args[1] == "create" else b""

        with patch.object(restore, "_run", side_effect=run):
            target = RealTargets(IMAGE, HELPER)
            self.assertEqual(target.create(["--network=none", HELPER]), identity)
            target.cleanup()
        self.assertIn("--log-driver=none", commands[0])
        self.assertEqual(
            commands[-1], ["docker", "rm", "--force", "--volumes", identity]
        )

    def test_interrupted_creation_cleans_only_matching_owned_label(self):
        identity = "e" * 64
        removed = []

        def run(args, **kwargs):
            if args[1] == "create":
                run.name = args[args.index("--name") + 1]
                raise KeyboardInterrupt()
            if args[1] == "inspect":
                return (identity + " " + run.name).encode()
            removed.append(args)
            return b""

        with patch.object(restore, "_run", side_effect=run):
            target = RealTargets(IMAGE, HELPER)
            with self.assertRaises(KeyboardInterrupt):
                target.create(["--network=none", HELPER])
        self.assertEqual(removed, [["docker", "rm", "--force", "--volumes", identity]])

    def test_failure_diagnostic_omits_private_output(self):
        self.archive_sections()
        with patch.object(
            restore.sections,
            "unpack_sections",
            side_effect=ValueError("private-secret"),
        ):
            with self.assertRaises(restore.RestoreError) as error:
                restore.verify_archive(self.archive, KEY, IMAGE, HELPER)
        self.assertNotIn("private-secret", str(error.exception))
        self.assertTrue(FakeTargets.instances[-1].cleaned)

    @unittest.skipIf(os.name != "posix", "POSIX archive ownership")
    def test_archive_key_separation_permissions_and_space(self):
        self.archive.write_bytes(b"synthetic encrypted archive")
        self.archive.chmod(0o600)
        key = self.archive.parent / "key"
        key.write_bytes(KEY)
        key.chmod(0o600)
        with (
            patch.object(restore.keys, "mount_type", return_value="ext4"),
            patch.object(
                restore.os,
                "statvfs",
                return_value=SimpleNamespace(f_bavail=2**30, f_frsize=1),
            ),
        ):
            path = restore._private_archive(self.archive, key, 2**40)
            self.assertEqual(path, self.archive)
            with self.assertRaises(restore.RestoreError):
                restore._private_archive(self.archive, self.archive, 2**40)
            with self.assertRaises(restore.RestoreError):
                restore._private_archive(self.archive, key, 0)
            self.archive.chmod(0o644)
            with self.assertRaises(restore.RestoreError):
                restore._private_archive(self.archive, key, 2**40)

    def test_helper_script_is_valid_python(self):
        compile(restore._helper_script(), "<isolated-helper>", "exec")


if __name__ == "__main__":
    unittest.main()
