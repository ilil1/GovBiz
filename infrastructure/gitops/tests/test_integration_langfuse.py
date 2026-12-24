"""Render the locked chart and check the disposable bridge's ordering and isolation."""

import json
import subprocess
import unittest
from unittest.mock import patch

from infrastructure.gitops.scripts.smoke import integration_langfuse as fixture

NS = "govbiz-evaluation-test-abcdef123456"
KUBE = ["kubectl", "--context", "kind-govbiz-evaluation-smoke-0123456789"]
KEYS = {"LANGFUSE_PUBLIC_KEY": "test-public", "LANGFUSE_SECRET_KEY": "test-private"}


class IntegrationLangfuseTests(unittest.TestCase):
    def test_chart_bootstrap_and_secret_wiring(self):
        events = []
        rows = {}

        def run(command, *, data=None, **kwargs):
            self.assertNotIn(KEYS["LANGFUSE_SECRET_KEY"], str(command))
            if data:
                row = json.loads(data)
                kind, name = row["kind"], row["metadata"]["name"]
                rows[kind, name] = row
                events.append(name)
            elif "rollout" in command:
                seconds = 600 if command[-2].startswith("deployment/") else 300
                self.assertEqual(command[-1], f"--timeout={seconds}s")
                self.assertEqual(kwargs["timeout"], seconds + 30)
                events.append(command[-2])
            elif "wait" in command:
                events.append("bucket-ready")

        with patch.object(fixture, "execute", side_effect=run):
            fixture.install(KUBE, NS, KEYS, "helm")
        for name in fixture.STORES:
            self.assertLess(events.index("statefulset/" + name), events.index("create-langfuse-bucket"))
            pod = rows["StatefulSet", name]["spec"]["template"]["spec"]
            self.assertTrue(any("emptyDir" in volume for volume in pod["volumes"]))
        self.assertLess(events.index("bucket-ready"), events.index("deployment/langfuse-web"))
        self.assertLess(events.index("deployment/langfuse-web"), events.index("deployment/langfuse-worker"))
        for component in ("langfuse-web", "langfuse-worker"):
            pod = rows["Deployment", component]["spec"]["template"]["spec"]
            port = rows["Service", "redis"]["spec"]["ports"][0]["port"]
            self.assertEqual([entry["value"] for entry in pod["containers"][0]["env"]
                              if entry["name"] == "REDIS_PORT"], [str(port)])
        web = rows["Deployment", "langfuse-web"]
        self.assertTrue(web["metadata"]["labels"]["helm.sh/chart"].startswith("langfuse-"))
        self.assertEqual(rows["Service", "langfuse-web"]["spec"]["ports"][0]["port"], 3000)
        (ingress,) = rows["NetworkPolicy", "langfuse-web-ingress"]["spec"]["ingress"]
        (peer,) = ingress["from"]
        self.assertEqual(peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"], NS)
        self.assertEqual(peer["podSelector"]["matchLabels"]["app.kubernetes.io/name"], "evaluation-runner")
        for (kind, _), row in rows.items():
            if kind in ("StatefulSet", "Deployment", "Job"):
                for container in row["spec"]["template"]["spec"]["containers"]:
                    for value in container.get("env", []):
                        ref = value.get("valueFrom", {}).get("secretKeyRef")
                        if ref:
                            self.assertIn(ref["key"], rows["Secret", ref["name"]]["stringData"])
        runtime = rows["Secret", "langfuse-runtime"]["stringData"]
        self.assertEqual(runtime["LANGFUSE_SECRET_KEY"], KEYS["LANGFUSE_SECRET_KEY"])
        self.assertEqual(
            runtime["REDIS_AUTH"], rows["Secret", "langfuse-storage"]["stringData"]["REDIS_PASSWORD"]
        )

    def test_refuse_outside_bridge_before_creation(self):
        with patch.object(fixture, "execute") as run:
            for kube, namespace in (
                (["kubectl", "--context", "kind-personal"], NS),
                (KUBE, "govbiz-evaluation"),
            ):
                with self.assertRaises(ValueError):
                    fixture.install(kube, namespace, KEYS, "helm")
            run.assert_not_called()

    def test_bucket_failure_prevents_web_and_worker(self):
        def run(command, **kwargs):
            if "wait" in command:
                raise subprocess.TimeoutExpired(command, 300)
            self.assertNotEqual(json.loads(kwargs.get("data", "{}")).get("kind"), "Deployment")

        with patch.object(fixture, "execute", side_effect=run), self.assertRaises(subprocess.TimeoutExpired):
            fixture.install(KUBE, NS, KEYS, "helm")

    def test_rollout_timeout_reports_only_status_and_preserves_failure(self):
        failure = subprocess.TimeoutExpired(["kubectl", "rollout"], 300)
        queries = []

        def run(command, **kwargs):
            if "deployment/langfuse-web" in command:
                raise failure
            if "get" in command:
                queries.append(command)
                if "events" in command:
                    raise subprocess.TimeoutExpired(command, 10)
                return "CrashLoopBackOff"

        with patch.object(fixture, "execute", side_effect=run), patch("builtins.print") as output:
            with self.assertRaises(subprocess.TimeoutExpired) as caught:
                fixture.install(KUBE, NS, KEYS, "helm")
        self.assertIs(caught.exception, failure)
        self.assertEqual([c[c.index("get") + 1] for c in queries], ["pods", "events"])
        self.assertTrue(all("custom-columns=" in c[-1] for c in queries))
        output.assert_any_call("CrashLoopBackOff", flush=True)

    def test_authentication_requires_explicit_success(self):
        with patch.object(fixture, "execute", return_value="BLOCKED") as run:
            with self.assertRaises(ValueError):
                fixture.verify(KUBE + ["-n", NS])
            self.assertIn("deployment/evaluation-runner", run.call_args.args[0])
            run.return_value = "VERIFIED\n"
            self.assertEqual(fixture.verify(KUBE + ["-n", NS])["status"], "VERIFIED")
