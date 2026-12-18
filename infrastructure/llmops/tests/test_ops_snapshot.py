"""Free snapshot boundary checks; real MySQL/file round trips have a separate smoke."""

import base64
import copy
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backup"))

import check_ops_snapshot as rehearsal  # noqa: E402
import ops_snapshot as snapshot  # noqa: E402
import ops_snapshot_files as storage  # noqa: E402


class SqlTransportTests(unittest.TestCase):
    def test_sql_waits_for_tcp_and_keeps_credentials_and_queries_out_of_argv(self):
        with patch.object(snapshot, "run", return_value=b"1\n") as command:
            self.assertEqual(snapshot.sql("isolated-mysql", "snapshot_test", "SELECT 1;"), b"1\n")
        args = command.call_args.args[0]
        self.assertIn("--protocol=TCP", args)
        self.assertIn("--host=127.0.0.1", args)
        self.assertIn("--port=3306", args)
        self.assertIn("--connect-timeout=5", args)
        self.assertNotIn("SELECT 1;", args)
        self.assertEqual(command.call_args.kwargs["data"], b"SELECT 1;")


class RehearsalCleanupTests(unittest.TestCase):
    def test_built_tag_is_removed_on_success_and_failure(self):
        for error in (None, ValueError("restore failed")):
            with (
                self.subTest(error=error),
                patch("sys.argv", ["check_ops_snapshot.py"]),
                patch.object(snapshot, "run") as run,
                patch.object(rehearsal, "rehearse", side_effect=error) as check,
                patch("builtins.print") as output,
            ):
                if error:
                    with self.assertRaisesRegex(ValueError, "restore failed"):
                        rehearsal.main()
                    output.assert_not_called()
                else:
                    rehearsal.main()
                    output.assert_called_once()
                tag = run.call_args_list[0].args[0][3]
                self.assertTrue(tag.startswith("govbiz-ops-snapshot-test:"))
                check.assert_called_once_with(tag)
                self.assertEqual(run.call_args_list[-1].args[0], ["docker", "image", "rm", tag])

    def test_supplied_image_is_not_built_or_removed(self):
        with (
            patch("sys.argv", ["check_ops_snapshot.py", "--ops-image", "existing:tag"]),
            patch.object(snapshot, "run") as run,
            patch.object(rehearsal, "rehearse") as check,
            patch("builtins.print"),
        ):
            rehearsal.main()
            check.assert_called_once_with("existing:tag")
            run.assert_not_called()

    def test_cleanup_failure_cannot_print_pass(self):
        with (
            patch("sys.argv", ["check_ops_snapshot.py"]),
            patch.object(snapshot, "run", side_effect=[b"", ValueError("cleanup failed")]),
            patch.object(rehearsal, "rehearse"),
            patch("builtins.print") as output,
        ):
            with self.assertRaisesRegex(ValueError, "cleanup failed"):
                rehearsal.main()
            output.assert_not_called()


def example_files():
    raw = "E01 사람 검토 근거 🧪".encode()
    return {
        "results/run/review.json": {
            "data": base64.b64encode(raw).decode(),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "mode": 0o640,
            "uid": os.getuid(),
            "gid": os.getgid(),
        }
    }


def payload():
    sql = "검토 사유·승인자·예산·기준 원본 SQL"
    return {
        "version": 1,
        "files": example_files(),
        "sql": sql,
        "sql_sha256": hashlib.sha256(sql.encode()).hexdigest(),
    }


class EncryptionTests(unittest.TestCase):
    def setUp(self):
        self.key = b"a" * 64 + b"\n"

    def test_real_openssl_round_trip_and_randomized_ciphertext(self):
        first = snapshot.seal(payload(), self.key)
        second = snapshot.seal(payload(), self.key)
        self.assertNotEqual(first, second)
        self.assertNotIn("검토".encode(), first)
        self.assertEqual(snapshot.unseal(first, self.key), payload())

    def test_tampering_wrong_key_and_truncation_fail_before_decryption(self):
        raw = snapshot.seal(payload(), self.key)
        invalid = [raw[:-1], raw + b"x", raw[:-1] + bytes([raw[-1] ^ 1]), b"garbage"]
        with patch.object(snapshot, "crypt", side_effect=AssertionError("Must authenticate first")):
            for value in invalid:
                with self.subTest(value=len(value)), self.assertRaises(ValueError):
                    snapshot.unseal(value, self.key)
            with self.assertRaises(ValueError):
                snapshot.unseal(raw, b"b" * 64 + b"\n")

    def test_database_digest_must_match(self):
        value = payload()
        value["sql"] += "modified"
        with self.assertRaisesRegex(ValueError, "Database snapshot integrity"):
            snapshot.unseal(snapshot.seal(value, self.key), self.key)

    def test_key_permissions_links_and_existing_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            key = root / "key"
            snapshot.exclusive(key, self.key)
            self.assertEqual(snapshot.key_bytes(key), self.key)
            with self.assertRaises(FileExistsError):
                snapshot.exclusive(key, b"replacement")
            key.chmod(0o644)
            with self.assertRaises(ValueError):
                snapshot.key_bytes(key)
            link = root / "link"
            link.symlink_to(key)
            with self.assertRaises(OSError):
                snapshot.key_bytes(link)


class FileTests(unittest.TestCase):
    def test_restore_never_seeds_empty_volumes_from_the_image(self):
        state = {"results": "new-results", "evidence": "new-evidence"}
        for readonly in (False, True):
            mounts = snapshot.restore_mounts(state, readonly)
            self.assertEqual(mounts[::2], ["--mount", "--mount"])
            for mount in mounts[1::2]:
                options = mount.split(",")
                self.assertIn("volume-nocopy", options)
                self.assertEqual("readonly" in options, readonly)

    def test_paths_and_digests_are_checked_before_any_write(self):
        for name in (
            "/results/x",
            "results/../x",
            "results//x",
            "results/./x",
            "elsewhere/x",
            "results/a\\b",
            "results",
        ):
            value = {name: next(iter(example_files().values()))}
            with self.subTest(name=name), self.assertRaises(ValueError):
                storage.validate(value)
        value = example_files()
        value["results/run/review.json"]["data"] = base64.b64encode(b"modified").decode()
        with self.assertRaisesRegex(ValueError, "integrity"):
            storage.validate(value)

    def test_overlapping_files_and_special_permissions_rejected(self):
        files = example_files()
        files["results/run"] = files["results/run/review.json"]
        with self.assertRaises(ValueError):
            storage.validate(files)
        files = example_files()
        files["results/run/review.json"]["mode"] = 0o4755
        with self.assertRaises(ValueError):
            storage.validate(files)

    def test_file_round_trip_and_existing_target_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            roots = {name: Path(temporary) / name for name in storage.ROOTS}
            for root in roots.values():
                root.mkdir()
            with patch.object(storage, "ROOTS", roots):
                storage.restore(example_files())
                self.assertEqual(storage.collect(), example_files())
                with self.assertRaisesRegex(ValueError, "empty"):
                    storage.restore(example_files())
                self.assertEqual(storage.collect(), example_files())

    def test_symlinks_hardlinks_and_oversized_files_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "one"
            source.write_text("file")
            with patch.object(storage, "ROOTS", {"results": root}):
                link = root / "link"
                link.symlink_to(source)
                with self.assertRaises(ValueError):
                    storage.collect()
                link.unlink()
                os.link(source, link)
                with self.assertRaises(ValueError):
                    storage.collect()
                link.unlink()
                with (
                    patch.object(storage, "MAX_BYTES", 1),
                    self.assertRaises(ValueError),
                ):
                    storage.collect()


class PreflightTests(unittest.TestCase):
    def setUp(self):
        labels = {
            "com.docker.compose.project": "source",
            "com.docker.compose.service": "ops-service",
        }
        self.ops = {
            "Id": "ops",
            "State": {"Running": False},
            "Config": {
                "Labels": labels,
                "Env": [
                    "DB_NAME=ops",
                    "DB_HOST=ops-mysql",
                    "LLMOPS_RESULTS_DIR=/results",
                    "LLMOPS_EVIDENCE_DIR=/evaluation-data",
                    "LLMOPS_LIVE_FORCE_DISABLED=true",
                ],
            },
        }
        self.mysql = copy.deepcopy(self.ops)
        self.mysql["Id"] = "mysql"
        self.mysql["State"]["Running"] = True
        self.mysql["Config"]["Labels"]["com.docker.compose.service"] = "ops-mysql"
        self.mysql["Config"]["Env"] = ["MYSQL_DATABASE=ops"]

    def test_stopped_quiet_source_is_accepted(self):
        with (
            patch.object(snapshot, "run", return_value=b""),
            patch.object(snapshot, "sql", side_effect=[b"8.4.9", b"0", b"0", b"0"]),
        ):
            self.assertEqual(snapshot.preflight(self.ops, self.mysql)["DB_NAME"], "ops")

    def test_forced_live_guard_required_even_with_legacy_flags_disabled(self):
        self.ops["Config"]["Env"].remove("LLMOPS_LIVE_FORCE_DISABLED=true")
        with self.assertRaisesRegex(ValueError, "disabled-live"):
            snapshot.preflight(self.ops, self.mysql)

    def test_all_ops_writers_require_force_disabled(self):
        writer = copy.deepcopy(self.ops)
        writer["Config"]["Labels"]["com.docker.compose.service"] = "ops-sync"
        writer["Config"]["Env"].remove("LLMOPS_LIVE_FORCE_DISABLED=true")
        with (
            patch.object(snapshot, "run", return_value=b"writer"),
            patch.object(snapshot, "inspect", return_value=writer),
            self.assertRaisesRegex(ValueError, "Force-disable"),
        ):
            snapshot.project_writers("source")

    def test_running_source_writer_is_rejected(self):
        for service in snapshot.WRITERS:
            writer = copy.deepcopy(self.ops)
            writer["State"]["Running"] = True
            writer["Config"]["Labels"]["com.docker.compose.service"] = service
            with (
                patch.object(snapshot, "run", return_value=b"writer"),
                patch.object(snapshot, "inspect", return_value=writer),
                self.subTest(service=service),
                self.assertRaisesRegex(ValueError, "Stop"),
            ):
                snapshot.preflight(self.ops, self.mysql)

    def test_live_active_runs_reservations_schedules_rejected(self):
        for name in snapshot.FLAGS:
            setting = name + "=true"
            ops = copy.deepcopy(self.ops)
            ops["Config"]["Env"].append(setting)
            with self.subTest(setting=setting), self.assertRaises(ValueError):
                snapshot.preflight(ops, self.mysql)
        for count in range(3):
            responses = [b"8.4.9"] + [b"0"] * count + [b"1"]
            with (
                patch.object(snapshot, "run", return_value=b""),
                patch.object(snapshot, "sql", side_effect=responses),
                self.assertRaisesRegex(ValueError, "Finish"),
            ):
                snapshot.preflight(self.ops, self.mysql)


class RetryTests(unittest.TestCase):
    def test_opt_in_stop_restores_only_original_writers_even_when_backup_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            ops = {
                "Id": "ops",
                "Config": {"Labels": {"com.docker.compose.project": "original"}},
            }
            with (
                patch.object(snapshot, "key_bytes"),
                patch.object(snapshot, "inspect", side_effect=[ops, {"Id": "mysql"}]),
                patch.object(snapshot, "preflight") as preflight,
                patch.object(snapshot, "project_writers", return_value=["api", "sync"]),
                patch.object(snapshot, "backup_stopped", side_effect=ValueError("copy failed")),
                patch.object(snapshot, "run") as command,
                self.assertRaisesRegex(ValueError, "copy failed"),
            ):
                snapshot.backup("api", "mysql", Path(temporary) / "out", Path("key"), True)
            preflight.assert_called_once_with(ops, {"Id": "mysql"}, allow_running=True)
            self.assertEqual(
                [call.args[0] for call in command.call_args_list],
                [
                    ["docker", "stop", "--time", "30", "api"],
                    ["docker", "stop", "--time", "30", "sync"],
                    ["docker", "start", "sync"],
                    ["docker", "start", "api"],
                ],
            )

    def test_restored_api_forces_paid_execution_disabled(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "snapshot.enc"
            archive.write_bytes(b"encrypted")
            target = root / "restore"
            restored = {
                "ops_image": "sha256:" + "a" * 64,
                "mysql_image": "sha256:" + "b" * 64,
                "database": "ops",
                "budget_token": "offline-token",
            }
            with (
                patch.object(snapshot, "key_bytes"),
                patch.object(snapshot, "unseal", return_value=restored),
                patch.object(snapshot, "run"),
                patch.object(snapshot, "compose", side_effect=ValueError("stop before launch")),
                self.assertRaisesRegex(ValueError, "stop before launch"),
            ):
                snapshot.restore(archive, Path("key"), target)
            config = json.loads((target / "compose.json").read_text())
            env = config["services"]["ops-service"]["environment"]
            self.assertEqual(env["LLMOPS_LIVE_FORCE_DISABLED"], "true")
            self.assertEqual(env["LLMOPS_LIVE_ENABLED"], "false")

    def test_default_backup_never_stops_any_container(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(snapshot, "key_bytes"),
            patch.object(snapshot, "backup_stopped", return_value={"status": "BACKED_UP"}),
            patch.object(snapshot, "run") as command,
        ):
            self.assertEqual(
                snapshot.backup("ops", "db", Path(temporary) / "out", Path("key")),
                {"status": "BACKED_UP"},
            )
            command.assert_not_called()

    def test_existing_arbitrary_or_incomplete_destination_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary)
            archive = target / "snapshot.enc"
            archive.write_bytes(b"encrypted")
            sentinel = target / "precious.txt"
            sentinel.write_text("existing")
            with (
                patch.object(snapshot, "key_bytes"),
                patch.object(snapshot, "unseal", return_value=payload()),
                patch.object(snapshot, "run") as command,
            ):
                with self.assertRaisesRegex(ValueError, "already exists"):
                    snapshot.restore(archive, Path("key"), target)
                (target / "snapshot-state.json").write_text(json.dumps({"complete": False}))
                with self.assertRaisesRegex(ValueError, "incomplete"):
                    snapshot.restore(archive, Path("key"), target)
                command.assert_not_called()
                self.assertEqual(sentinel.read_text(), "existing")

    def test_same_archive_rechecks_stores_without_import_or_recreating_resources(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary)
            archive = target / "snapshot.enc"
            archive.write_bytes(b"encrypted")
            state = {
                "sha256": hashlib.sha256(b"encrypted").hexdigest(),
                "complete": True,
            }
            (target / "snapshot-state.json").write_text(json.dumps(state))
            with (
                patch.object(snapshot, "key_bytes"),
                patch.object(snapshot, "unseal", return_value=payload()),
                patch.object(snapshot, "run") as command,
                patch.object(
                    snapshot, "verify_restore", return_value={"status": "VERIFIED"}
                ) as verify,
            ):
                self.assertEqual(
                    snapshot.restore(archive, Path("key"), target)["status"],
                    "ALREADY_RESTORED",
                )
                verify.assert_called_once_with(target, state, payload())
                command.assert_not_called()


if __name__ == "__main__":
    unittest.main()
