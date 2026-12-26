"""Exercise operator selection without an AWS account, cluster or live MySQL."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "infrastructure/eks/scripts"))
import restore_mysql as restore
import recover_programs
from infrastructure.gitops.reliability.overlays.eks import deletions

DAY = "2026-12-26"
ARGS = ["restore_mysql.py", "123456789012", "core", DAY]
SERVER = "abababab-3333-4444-5555-aaaaaaaaaaaa"
FIRST = dict(previous=SERVER + ":8", gtid=SERVER + ":9", committed_us=1798299444325976, rows=2)
SECOND = dict(previous=SERVER + ":10", gtid=SERVER + ":11", committed_us=1798299444359228, rows=1)


class OperatorSelection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = restore.b.gitops.build(restore.b.ARCHIVE)

    def run_command(self, *args, rows=(FIRST, SECOND), answer="", phase="Succeeded", total=None):
        self.created = []
        self.output = io.StringIO()

        def kube(*cmd, data=None, **kwargs):
            if cmd[0] == "create":
                self.created.append(json.loads(data))
            elif "logs" in cmd:
                count = len(rows) if total is None else total
                return "".join("DELETION " + json.dumps(row) + "\n" for row in rows) + f"DELETIONS {count} govbiz_core {DAY}"
            elif "get" in cmd:
                if any(s.startswith("job/") for s in cmd):
                    return '{"status":{"succeeded":1}}'
                return phase
            elif "delete" not in cmd and "wait" not in cmd:
                self.fail(cmd)

        with (patch.object(sys, "argv", [*ARGS, *args]), patch.object(restore, "configure_cluster"),
              patch.object(restore.b, "check_managed_resources"), patch.object(restore.b, "kube", kube),
              patch.object(restore.b.gitops, "build", return_value=self.archive), patch("builtins.input", return_value=answer),
              redirect_stdout(self.output), redirect_stderr(io.StringIO())):
            try:
                restore.main()
            except SystemExit as exc:
                self.fail(f"CLI rejected a valid mode ({exc.code})")

    def test_listing_only_downloads_metadata_and_logs_no_db_credentials_or_restore_storage(self):
        self.run_command("--list-deletions")
        self.assertIn("core/2026-12-26", self.output.getvalue())
        self.assertIn("2026-12-27 00:37:24.325976", self.output.getvalue())
        self.assertIn("2건", self.output.getvalue())
        self.assertEqual([r["kind"] for r in self.created], ["Pod"])
        pod = self.created[0]["spec"]
        self.assertEqual(pod["serviceAccountName"], "mysql-restore")
        self.assertNotIn("secretKeyRef", str(pod))
        self.assertNotIn("persistentVolumeClaim", str(pod))
        download, = pod["initContainers"]
        self.assertIn("logs/*", download["args"][0])
        self.assertIn("--exclude", download["args"][0])
        self.assertIn("mysql/core", str(download))
        self.assertNotIn("full/*", download["args"][0])

    def test_number_selects_exact_transaction_even_within_same_second(self):
        self.run_command("--select-deletion", answer="2")
        self.assertEqual([r["kind"] for r in self.created], ["Pod", "Secret", "PersistentVolumeClaim", "Service", "Pod", "Job"])
        restore_container, = self.created[-1]["spec"]["template"]["spec"]["containers"]
        env = {item["name"]: item.get("value") for item in restore_container["env"]}
        self.assertEqual(env["STOP_AFTER"], SERVER + ":10")
        self.assertEqual(json.loads(env["SELECTED_DELETION"]), SECOND)
        self.assertNotIn("core-mysql-runtime", str(self.created))
        job = dict(self.created[-1], status={"succeeded": 1})
        self.assertIn(f"core {job['metadata']['name']} --list-candidates", self.output.getvalue())
        candidate_pod = recover_programs.recovery_pod("core", job["metadata"]["name"], job, None, None, 0)
        worker, = candidate_pod["spec"]["containers"]
        self.assertIn({"name": "STOP_AFTER", "value": SERVER + ":10"}, worker["env"])

    def test_bulk_preview_requires_an_exact_identity_fingerprint_from_the_scan(self):
        record = dict(FIRST, keys_sha256="c" * 64)
        self.run_command("--select-deletion", rows=[record], answer="1")
        name = self.created[-1]["metadata"]["name"]
        self.assertIn(f"core {name} --transaction", self.output.getvalue())
        self.assertNotIn("--apply", self.output.getvalue())
        self.run_command("--select-deletion", rows=[FIRST], answer="1")
        self.assertNotIn("--transaction", self.output.getvalue())
        for invalid in (dict(FIRST, keys_sha256="invalid"), dict(record, ids=[1, 2]), dict(FIRST, keys_sha256=None)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.run_command("--select-deletion", rows=[invalid], answer="1")
            self.assertEqual([r["kind"] for r in self.created], ["Pod"])

    def test_empty_result_or_cancellation_does_not_restore(self):
        for params in (dict(rows=()), dict(answer="")):
            self.run_command("--select-deletion", **params)
            self.assertEqual([r["kind"] for r in self.created], ["Pod"])

    def test_incomplete_or_invalid_selection_never_allocates_restore_resources(self):
        for params in (dict(total=3), dict(phase="Failed"), dict(answer="0"), dict(answer="3"),
                       dict(rows=[dict(FIRST, previous=SERVER + ":7")]), dict(rows=[dict(FIRST, rows=0)])):
            with self.subTest(params=params), self.assertRaises((ValueError, RuntimeError)):
                self.run_command("--select-deletion", **{"answer": "1", **params})
            self.assertEqual([r["kind"] for r in self.created], ["Pod"])

    def test_reject_ambiguous_modes_and_invalid_archive_before_creating_pod(self):
        for args in ([*ARGS, "--select-deletion", "--list-deletions"], [*ARGS, FIRST["gtid"], "--list-deletions"],
                     [*ARGS[:2], "ops", DAY, "--select-deletion"], [*ARGS[:3], "../bad", "--list-deletions"], ARGS):
            with self.subTest(args=args), patch.object(sys, "argv", args), redirect_stderr(io.StringIO()), \
                    patch.object(restore, "configure_cluster") as configure, self.assertRaises(SystemExit):
                restore.main()
            configure.assert_not_called()


class BinlogRecords(unittest.TestCase):
    def transaction(self, number, *tables, identities=None):
        lines = [
            "#261226 15:37:24 server id 1  end_log_pos 1030 CRC32 0x12345678 \tGTID\trbr_only=yes",
            "# original_commit_timestamp=1798299444325976 (2026-12-26 15:37:24.325976 UTC)",
            f"SET @@SESSION.GTID_NEXT= '{SERVER}:{number}'/*!*/;",
            "BEGIN",
        ]
        for index, table in enumerate(tables):
            lines += ["#261226 15:37:24 server id 1  end_log_pos 1225 CRC32 0x12345678 \tDelete_rows: table id 129",
                      "### DELETE FROM " + table, "### WHERE"]
            if identities:
                internal_id, code, identifier = identities[index]
                lines += [f"###   @1={internal_id}", f"###   @2='{code}'", f"###   @3='{identifier}'", "###   @4='제목'"]
            else:
                lines.append("###   @1=1")
        lines += ["#261226 15:37:24 server id 1  end_log_pos 1256 CRC32 0x12345678 \tXid = 110", "COMMIT/*!*/;"]
        return lines

    def test_count_rows_only_in_selected_table_across_events_and_transactions(self):
        target = "`govbiz_core`.`support_program`"
        lines = self.transaction(9, target, "`govbiz_catalog`.`support_program`", target, "`govbiz_core`.`items`")
        lines += self.transaction(10, "`govbiz_core`.`other`")
        lines += self.transaction(11, target)
        results = list(deletions.transactions(lines, "govbiz_core"))
        self.assertEqual([event[:3] for event in results], [
            (SERVER + ":9", 1798299444325976, 2), (SERVER + ":10", 1798299444325976, 0),
            (SERVER + ":11", 1798299444325976, 1)])
        self.assertIsNone(results[0][3])  # Missing source keys still permit manual PITR.

    def test_full_delete_images_are_scoped_to_the_table_and_committed_gtid(self):
        target = "`govbiz_core`.`support_program`"
        full = self.transaction(9, target, "`govbiz_catalog`.`support_program`", target,
                                identities=[(4, "MSIT", "P-1"), (9, "MSIT", "P-1"), (2, "BIZINFO", "P-1")])
        full += self.transaction(10, target, identities=[(1, "KSTARTUP", "P-1")])
        first, second = deletions.transactions(full, "govbiz_core")
        self.assertEqual(first[3], [(2, "BIZINFO", "P-1"), (4, "MSIT", "P-1")])
        self.assertEqual(second[3], [(1, "KSTARTUP", "P-1")])
        for change in ("###   @1=2", "###   @1=NULL", "###   @1=0"):
            broken = [change if line == "###   @1=4" else line for line in full]
            self.assertIsNone(next(deletions.transactions(broken, "govbiz_core"))[3])
        duplicate = [line.replace("'MSIT'", "'BIZINFO'") for line in full]
        self.assertIsNone(next(deletions.transactions(duplicate, "govbiz_core"))[3])

    def test_truncated_delete_and_missing_gtid_or_commit_time_fail_closed(self):
        lines = self.transaction(9, "`govbiz_core`.`support_program`")
        for invalid in (lines[:3], lines[:3] + self.transaction(10), lines[:-1], lines[:-2] + ["ROLLBACK/*!*/;"], lines[2:], lines[3:],
                        lines[:2] + lines[3:], lines[:-1] + self.transaction(10)):
            with self.subTest(lines=invalid), self.assertRaises(ValueError):
                list(deletions.transactions(invalid, "govbiz_core"))

    def test_standalone_ddl_advances_the_gtid_without_counting_a_deletion(self):
        lines = self.transaction(9)[:3] + [
            "#261226 15:37:28 server id 1  end_log_pos 715 CRC32 0x12345678 \tQuery\tthread_id=18",
            "CREATE TABLE other(id INT PRIMARY KEY)", "/*!*/;",
        ]
        self.assertEqual(list(deletions.transactions(lines, "govbiz_core")), [(SERVER + ":9", 1798299444325976, 0, None)])

    def test_broken_chain_wrong_server_or_non_row_log_disallows_selection(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "full").mkdir()
            batch = folder / "logs/2026-12-26-15-37-27"
            batch.mkdir(parents=True)
            start = {"file": "binlog.000002", "position": 951, "gtidExecuted": SERVER + ":1-8"}
            end = {"file": "binlog.000002", "position": 1256, "gtidExecuted": SERVER + ":1-9"}
            variables = {"server_uuid": SERVER, "binlog_format": "ROW"}
            full = {"schemas": ["govbiz_core"], "consistent": True, "gtidExecutedInconsistent": False,
                    "source": {"binlog": start, "sysvars": variables}, "gtidExecuted": SERVER + ":1-8"}
            (folder / "full/@.json").write_text(json.dumps(full))
            (folder / "full/@.done.json").write_text('{"end":"2026-12-26 15:37:20"}')
            (folder / "logs/@.binlog.info.json").write_text(json.dumps({"source": {"serverUuid": SERVER}}))
            meta = {"startFrom": start, "endAt": end, "source": {"sysvars": variables},
                    "binlogs": ["binlog.000002"], "basenames": {"binlog.000002": "binlog.000002"}}
            (batch / "@.binlog.done.json").write_text('{"timestamp":"2026-12-26 15:37:27"}')
            (batch / "binlog.000002.json").write_text(json.dumps({"binlog": "binlog.000002", "extension": ".zst",
                                                                  "compression": "zstd", "fileBytes": 3}))
            data = batch / "binlog.000002.zst"
            data.write_bytes(b"abc")

            def write_batch(**overrides):
                (batch / "@.binlog.json").write_text(json.dumps({**meta, **overrides}))

            write_batch()
            identities = [(1, "MSIT", "P-1"), (2, "MSIT", "P-2")]
            lines = self.transaction(9, *["`govbiz_core`.`support_program`"] * 2, identities=identities)
            digest = hashlib.sha256(json.dumps(identities).encode()).hexdigest()
            record = dict(FIRST, keys_sha256=digest)
            with patch.object(deletions, "decode", return_value=lines):
                self.assertEqual(deletions.scan(folder, "govbiz_core"), [record])
                self.assertEqual(deletions.selected_ids(folder, "govbiz_core", record, FIRST["previous"]), [1, 2])
                with self.assertRaisesRegex(ValueError, "changed"):
                    deletions.selected_ids(folder, "govbiz_core", dict(record, keys_sha256="f" * 64), FIRST["previous"])
            with patch.object(deletions, "decode", return_value=self.transaction(9, *["`govbiz_core`.`support_program`"] * 2)):
                self.assertEqual(deletions.scan(folder, "govbiz_core"), [FIRST])
                for changes in ({"startFrom": end}, {"endAt": start}, {"source": {"sysvars": dict(variables, server_uuid="other")}},
                                {"source": {"sysvars": dict(variables, binlog_format="STATEMENT")}}):
                    write_batch(**changes)
                    with self.subTest(changes=changes), self.assertRaises(ValueError):
                        deletions.scan(folder, "govbiz_core")
                write_batch()
                data.write_bytes(b"a")
                with self.assertRaises(ValueError):
                    deletions.scan(folder, "govbiz_core")
            data.write_bytes(b"abc")
            for number in (8, 10):
                with patch.object(deletions, "decode", return_value=self.transaction(number)), self.assertRaises(ValueError):
                    deletions.scan(folder, "govbiz_core")


class RestoreBoundary(unittest.TestCase):
    """Simulate the MySQL Shell boundary decisions, including a deletion right after the full dump."""

    def run_restore(self, selection=None, already_in_dump=False, after=False):
        import runpy
        from types import SimpleNamespace

        self.loads = []
        stop = FIRST["previous"]

        def run_sql(query):
            if "GTID_SUBSET" in query:
                if stop in query:
                    value = bool(self.loads) or already_in_dump
                else:
                    value = after
            else:
                value = "table_schema='govbiz_core'" in query
            return SimpleNamespace(fetch_one=lambda: [value])

        env = {"ARCHIVE_DATE": DAY, "SCHEMA": "govbiz_core", "STOP_AFTER": stop}
        if selection is not None:
            env["SELECTED_DELETION"] = json.dumps(selection)
        util = SimpleNamespace(load_dump=lambda path, options: None,
                               load_binlogs=lambda path, options: self.loads.append(options))
        shell = SimpleNamespace(globals=SimpleNamespace(session=SimpleNamespace(run_sql=run_sql), util=util))
        with (patch.dict("os.environ", env, clear=True), patch.dict(sys.modules, mysqlsh=shell),
              redirect_stdout(io.StringIO())):
            runpy.run_path(str(restore.b.ARCHIVE / "mysql.py"))

    def test_auto_stops_before_first_delete_but_manual_target_must_follow_full(self):
        self.run_restore(FIRST, already_in_dump=True)
        self.assertEqual(self.loads, [{"stopBefore": FIRST["gtid"]}])
        self.run_restore()
        self.assertEqual(self.loads, [{"stopAfter": FIRST["previous"]}])
        with self.assertRaises(RuntimeError):
            self.run_restore(already_in_dump=True)

    def test_wrong_target_or_applied_delete_is_rejected(self):
        with self.assertRaises(RuntimeError):
            self.run_restore(SECOND)
        self.assertEqual(self.loads, [])
        with self.assertRaises(RuntimeError):
            self.run_restore(FIRST, after=True)
