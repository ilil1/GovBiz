"""Offline checks of the independent, empty-storage evaluation CLI."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from infrastructure.gitops.scripts.smoke import smoke_evaluation as direct

CLUSTER = "govbiz-evaluation-smoke-0123456789"
IMAGES = {key: f"govbiz/{key}:{CLUSTER}" for key in ("core-service", "ops-service", "evaluation-runner")}


class DirectEvaluationTests(unittest.TestCase):
    def test_render_empty_cluster_and_run_without_backup(self):
        objects = []

        def execute(args, *, data=None, **kwargs):
            self.assertEqual(args[0], "kubectl")
            if data:
                objects.extend(yaml.safe_load_all(data))
            return ""

        runtime = direct.runtime
        with (
            tempfile.TemporaryDirectory() as state,
            patch.object(direct, "execute", side_effect=execute),
            patch.object(runtime, "execute", side_effect=execute),
            patch.object(runtime.pvc, "restored_pvcs", side_effect=AssertionError("unexpected restore")),
            patch.object(runtime, "check_network"),
            patch.object(direct, "run_migration") as migrate,
            patch.object(direct.integration_langfuse, "install") as install,
            patch.object(direct.integration_langfuse, "verify", return_value={"status": "VERIFIED"}),
            patch.object(runtime, "pod_identity"),
            patch.object(runtime, "web_session"),
            patch.object(runtime, "evaluate") as evaluate,
        ):
            direct.run(Path(state), CLUSTER, IMAGES, "helm", {})
        migrate.assert_called_once()
        evaluate.assert_called_once()
        ns = install.call_args.args[1]
        self.assertRegex(ns, r"^govbiz-evaluation-test-[a-f0-9]{12}$")
        self.assertEqual(evaluate.call_args.args[2][-1], ns)
        claims = {r["metadata"]["name"] for r in objects if r["kind"] == "PersistentVolumeClaim"}
        self.assertTrue({"prefect", "results"} <= claims)
        pods = {
            r["metadata"]["name"]: r["spec"]["template"]["spec"] for r in objects if r["kind"] == "Deployment"
        }
        self.assertEqual(set(pods), {"ops-service", "core-service", "prefect", "evaluation-runner"})
        self.assertFalse(pods["prefect"].get("initContainers"))
        (server,) = pods["prefect"]["containers"]
        self.assertEqual(server["imagePullPolicy"], "IfNotPresent")
        env = {v["name"]: v.get("value") for v in server["env"]}
        self.assertEqual(env["PREFECT_API_DATABASE_MIGRATE_ON_START"], "true")
        self.assertEqual(env["PREFECT_API_BLOCKS_REGISTER_ON_START"], "true")
        self.assertEqual(env["PREFECT_SERVER_SERVICES_SCHEDULER_ENABLED"], "false")
        self.assertEqual({c["name"] for c in pods["ops-service"]["containers"]}, {"ops-service", "ops-sync"})
        for c in pods["ops-service"]["containers"]:
            env = {v["name"]: v.get("value") for v in c["env"]}
            self.assertEqual(env["PREFECT_API_URL"], f"http://prefect.{ns}.svc.cluster.local:4200/api")
            self.assertEqual(env["LLMOPS_EXECUTION_WEBHOOK_ENABLED"], "true")
            self.assertEqual(env["LLMOPS_LIVE_ENABLED"], "false")
        self.assertNotIn("ops-compose", str(pods))

    def test_failure_deletes_only_generated_cluster_and_tags(self):
        commands = []

        def execute(args, **kwargs):
            commands.append(args)
            return "v0.33.0" if "version" in args else ""

        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "evaluation.json"
            with (
                patch("sys.argv", ["test", "--report", str(report)]),
                patch.object(direct, "execute", side_effect=execute),
                patch.object(direct, "run", side_effect=subprocess.TimeoutExpired("probe", 10)),
                self.assertRaises(subprocess.TimeoutExpired),
            ):
                direct.main()
            evidence = json.loads(report.read_text())
        self.assertEqual(evidence["status"], "FAIL")
        self.assertTrue(evidence["cleanup_complete"])
        self.assertNotIn("compose", str(commands))
        self.assertEqual(commands[-2][:5], ["kind", "delete", "cluster", "--name", evidence["cluster"]])
        self.assertEqual(commands[-1][:3], ["docker", "image", "rm"])
        self.assertEqual(
            set(commands[-1][3:]), {cmd[3] for cmd in commands if cmd[:2] == ["docker", "build"]}
        )
