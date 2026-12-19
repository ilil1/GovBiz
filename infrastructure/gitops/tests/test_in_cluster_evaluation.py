"""Offline validation of live evaluation settings."""

import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml
from infrastructure.gitops.scripts.validation.check_evaluation import (
    enable_in_cluster_evaluation,
    main,
    render_bundle,
    runner_egress,
    validate_bundle,
)

HELM = os.environ.get("HELM", "helm")
DIGEST = "@sha256:" + "a" * 64


class InClusterEvaluationTests(unittest.TestCase):
    @staticmethod
    def evaluation_values():
        values = {name: {"component": name, "image": "ghcr.io/fixture/" + name + DIGEST,
                  "replicas": 1, "storage": {"existingClaim": "restored-results", "node": "fixture-node"}}
                  for name in ("prefect", "evaluation-runner")}
        values["prefect"]["storage"]["existingClaim"] = "restored-prefect"
        return values

    @patch("infrastructure.gitops.scripts.validation.check_evaluation.socket.getaddrinfo")
    def test_live_evaluation_uses_scheduler_and_only_the_runner_gets_openai(self, lookup):
        values = self.evaluation_values()
        lookup.return_value = [(None, None, None, "", (ip, 443))
                               for ip in ("8.8.8.8", "1.1.1.1", "8.8.8.8")]
        enable_in_cluster_evaluation(values)
        self.assertEqual(lookup.call_args.args[:2], ("api.openai.com", 443))
        resources = render_bundle(values, helm=HELM)
        for name, rows in resources.items():
            deployment = next(r for r in rows if r["kind"] == "Deployment")
            self.assertEqual(deployment["spec"]["replicas"], 1)
            pod = deployment["spec"]["template"]["spec"]
            self.assertNotIn("hostPath", str(pod["volumes"]))
            container = pod["containers"][0]
            env = {e["name"]: e.get("value") for e in container["env"]}
            policy = next(r for r in rows if r["kind"] == "NetworkPolicy")
            rules = policy["spec"]["egress"]
            if name == "prefect":
                self.assertEqual(env["PREFECT_SERVER_SERVICES_SCHEDULER_ENABLED"], "true")
                self.assertNotIn("--no-services", container["command"])
            if name != "evaluation-runner":
                self.assertNotIn("OPENAI_API_KEY", env)
                self.assertFalse(any("ipBlock" in p for rule in rules for p in rule["to"]))
                continue
            for flag in ("LIVE", "SCHEDULES", "EXECUTION_WEBHOOK"):
                self.assertEqual(env["LLMOPS_" + flag + "_ENABLED"], "true")
            self.assertNotIn("LLMOPS_RAG_LIVE_ENABLED", env)
            key = next(e for e in container["env"] if e["name"] == "OPENAI_API_KEY")
            self.assertEqual(key["valueFrom"]["secretKeyRef"],
                             {"name": "llmops-openai", "key": "OPENAI_API_KEY"})
            self.assertNotIn("value", key)
            self.assertEqual(rules, runner_egress(values[name]["runner"]))
            self.assertEqual(rules[-1], {
                "to": [{"ipBlock": {"cidr": "1.1.1.1/32"}}, {"ipBlock": {"cidr": "8.8.8.8/32"}}],
                "ports": [{"protocol": "TCP", "port": 443}],
            })

    @patch("infrastructure.gitops.scripts.validation.check_evaluation.socket.getaddrinfo")
    def test_live_cli_outputs_reusable_values_without_overwriting_source(self, lookup):
        lookup.return_value = [(None, None, None, "", ("1.1.1.1", 443))]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "live"
            original = self.evaluation_values()
            for name, value in original.items():
                (root / (name + ".yaml")).write_text(yaml.safe_dump(value))
            argv = ["check_evaluation.py", "--values-dir", directory, "--in-cluster", str(output)]
            with patch("sys.argv", argv), redirect_stdout(io.StringIO()):
                self.assertEqual(main(), 0)
            live = {}
            for name, value in original.items():
                self.assertEqual(yaml.safe_load((root / (name + ".yaml")).read_text()), value)
                live[name] = yaml.safe_load((output / (name + ".yaml")).read_text())
                self.assertEqual(live[name]["storage"], value["storage"])
                self.assertEqual(live[name]["image"], value["image"])
            validate_bundle(live)
            self.assertEqual(live["evaluation-runner"]["runner"]["openaiIPv4"], ["1.1.1.1"])
            self.assertTrue(live["prefect"]["liveEvaluation"])
            self.assertNotIn("OPENAI_API_KEY", str(live))

    @patch("infrastructure.gitops.scripts.validation.check_evaluation.socket.getaddrinfo")
    def test_live_evaluation_rejects_unsafe_or_incomplete_settings(self, lookup):
        for address in ("", "127.0.0.1", "169.254.169.254", "10.1.2.3", "0.0.0.0/0", "224.0.0.1"):
            lookup.return_value = [(None, None, None, "", (address, 443))] if address else []
            with self.subTest(address=address), self.assertRaises(ValueError):
                enable_in_cluster_evaluation(self.evaluation_values())
        lookup.return_value = [(None, None, None, "", ("1.1.1.1", 443))]
        values = self.evaluation_values()
        enable_in_cluster_evaluation(values)
        values["prefect"]["liveEvaluation"] = False
        with self.assertRaises(ValueError):
            validate_bundle(values)
        values["prefect"]["liveEvaluation"] = True
        values["evaluation-runner"]["runner"]["openaiIPv4"] = []
        with self.assertRaises(ValueError):
            validate_bundle(values)


if __name__ == "__main__":
    unittest.main()
