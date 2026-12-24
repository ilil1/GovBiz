"""Offline guardrails for the disposable kind recovery job."""
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[3]
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from infrastructure.gitops.scripts.smoke.core_canary import recovery


class RecoveryTests(unittest.TestCase):
    def test_snapshot_coordinates_must_be_explicit_and_positive(self):
        line = "-- CHANGE REPLICATION SOURCE TO SOURCE_LOG_FILE='binlog.000002', SOURCE_LOG_POS=125;"
        self.assertEqual(recovery.coordinates(line), ("binlog.000002", 125))
        for invalid in ("", line.replace("125", "0"), line.replace("binlog.", "other.")):
            with self.assertRaises(RuntimeError):
                recovery.coordinates(invalid)

    def test_replica_must_stop_at_exact_position(self):
        status = {"Last_SQL_Errno": "0", "Last_IO_Errno": "0", "Source_Log_File": "binlog.000003",
                  "Read_Source_Log_Pos": "600", "Relay_Source_Log_File": "binlog.000003",
                  "Exec_Source_Log_Pos": "400", "Replica_SQL_Running": "No"}
        with patch.object(recovery, "replica", return_value=status):
            self.assertTrue(recovery.reached("binlog.000003", 600, replay=False))
            self.assertFalse(recovery.reached("binlog.000003", 601, replay=False))
            self.assertTrue(recovery.reached("binlog.000003", 400, replay=True))
            self.assertFalse(recovery.reached("binlog.000002", 400, replay=True))
            self.assertFalse(recovery.reached("binlog.000003", 399, replay=True))
            status["Replica_SQL_Running"] = "Yes"
            self.assertFalse(recovery.reached("binlog.000003", 400, replay=True))
            status["Last_SQL_Errno"] = "1062"
            with self.assertRaises(RuntimeError):
                recovery.reached("binlog.000003", 400, replay=True)

    def test_replication_password_limit_and_no_cutover_on_bad_snapshot(self):
        dump = "-- CHANGE REPLICATION SOURCE TO SOURCE_LOG_FILE='binlog.000002', SOURCE_LOG_POS=125;"
        with patch.object(recovery.lab, "kube", return_value=dump) as kube, \
                patch.object(recovery, "sql", return_value="") as sql, \
                patch.object(recovery, "probe", side_effect=["복구공고2", "http 404"]), \
                patch.object(recovery, "checkpoint", side_effect=[("binlog.000002", 230), ("binlog.000002", 300)]), \
                patch.object(recovery, "reached", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "Snapshot mismatch"):
                recovery.restore()
        commands = [call.args[1] for call in sql.call_args_list]
        change, = [cmd for cmd in commands if cmd.startswith("CHANGE REPLICATION SOURCE")]
        password = re.search(r"SOURCE_PASSWORD='([^']+)'", change)[1]
        self.assertEqual(len(password), 32)
        self.assertIn("IDENTIFIED BY '" + password + "'", commands[0])
        self.assertFalse(any(call.args[0] == "patch" for call in kube.call_args_list))

    def test_recovery_uses_the_same_tcp_connection_as_the_probe(self):
        with patch.object(recovery.lab, "kube") as kube, patch.object(recovery.lab, "pod") as pod, \
                patch.object(recovery.lab, "apply"), patch.object(recovery.lab, "runtime_secret"):
            recovery.setup()
            for index, name in enumerate((recovery.SOURCE, recovery.TARGET)):
                probe = pod.call_args_list[index].kwargs["readinessProbe"]["exec"]["command"][-1]
                self.assertIn("SELECT 1", probe)
                recovery.sql(name, "SELECT 1")
                for command in (probe, kube.call_args.args[-1]):
                    self.assertIn("--protocol=TCP -h127.0.0.1 -uroot", command)

    def test_database_scope(self):
        with patch.object(recovery.lab, "kube") as kube, self.assertRaises(RuntimeError):
            recovery.sql("external", "SELECT 1")
        kube.assert_not_called()

    def test_route_restored_even_if_detection_fails(self):
        with patch.object(recovery, "probe", return_value="복구공고2"), \
                patch.object(recovery.lab, "wait", side_effect=TimeoutError), \
                patch.object(recovery.lab, "kube") as kube, self.assertRaises(TimeoutError):
            recovery.route_recovery()
        self.assertEqual(kube.call_count, 2)
        self.assertIn('"drill-unreachable":null', kube.call_args.args[-1])

    def test_ci_isolates_each_mode_and_limits_evidence(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/core-canary.yml").read_text())
        job = workflow["jobs"]["kind-canary"]
        self.assertIn('["canary","recovery"]', job["strategy"]["matrix"]["mode"])
        files = job["steps"][-1]["with"]["path"].splitlines()
        self.assertEqual({line.split("/")[-1] for line in files},
                         {"good.json", "slow.json", "error.json", "pitr.json", "pod-recovery.json", "route-recovery.json",
                          "status.txt"})
