"""Offline rendering of Compose-free connections and externally restored storage."""

import copy
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml
from infrastructure.gitops.scripts.local import bootstrap_data
from infrastructure.gitops.scripts.validation.check_evaluation import (
    enable_in_cluster_evaluation,
    main,
    render_bundle,
    runner_egress,
    validate_bundle,
)
from infrastructure.gitops.scripts.validation.check_msa import ROOT, SERVICES, policy_errors
from infrastructure.gitops.scripts.local.bootstrap_apps import render_service

HELM = os.environ.get("HELM", "helm")
PROFILE = ROOT / "bootstrap/environments/in-cluster"
STORES = ("core-mysql", "catalog-mysql", "ops-mysql", "redis", "qdrant", "elasticsearch")
DIGEST = "@sha256:" + "a" * 64


def retained_values():
    values = bootstrap_data.disposable()
    values["allowDisposableData"] = False
    values["existingClaims"] = {name: name + "-restored" for name in STORES}
    values["mysqlImage"] += DIGEST
    for store in values["stores"].values():
        store["image"] += DIGEST
        store["pullPolicy"] = "IfNotPresent"
    values["rabbitmq"]["image"] += DIGEST
    return values


def render_data(values):
    return bootstrap_data.render_data(values, HELM)


@unittest.skipUnless(shutil.which(HELM), "Install the pinned Helm CLI for render tests")
class RetainedDataTests(unittest.TestCase):
    def test_restored_stores_reference_distinct_pvcs_without_owning_them(self):
        values = retained_values()
        resources = render_data(values)
        self.assertEqual({row["kind"] for row in resources}, {"Service", "StatefulSet"})
        stores = [row for row in resources if row["kind"] == "StatefulSet"]
        self.assertEqual({row["metadata"]["name"] for row in stores}, set(STORES))
        for store in stores:
            spec = store["spec"]
            self.assertEqual(spec["replicas"], 1)
            self.assertNotIn("volumeClaimTemplates", spec)
            pod = spec["template"]["spec"]
            self.assertEqual(pod["volumes"], [{"name": "data", "persistentVolumeClaim": {
                "claimName": values["existingClaims"][store["metadata"]["name"]],
            }}])
            self.assertFalse(pod["automountServiceAccountToken"])
            self.assertNotIn("hostNetwork", pod)
            self.assertTrue(pod["securityContext"]["runAsNonRoot"])

    def test_optional_rabbitmq_requires_its_own_restored_claim(self):
        values = retained_values()
        values["rabbitmq"]["enabled"] = True
        with self.assertRaises(ValueError):
            render_data(values)
        values["existingClaims"]["rabbitmq"] = "rabbitmq-restored"
        resources = render_data(values)
        store = next(row for row in resources if row["kind"] == "StatefulSet"
                     and row["metadata"]["name"] == "rabbitmq")
        self.assertNotIn("volumeClaimTemplates", store["spec"])
        self.assertEqual(store["spec"]["template"]["spec"]["volumes"][0]
                         ["persistentVolumeClaim"]["claimName"], "rabbitmq-restored")

    def test_invalid_or_ambiguous_restoration_cannot_start_empty_stores(self):
        base = retained_values()
        mutations = {
            "missing": lambda v: v["existingClaims"].pop("ops-mysql"),
            "unknown": lambda v: v["existingClaims"].update(other="other-restored"),
            "wrong key": lambda v: v["existingClaims"].update(
                wrong=v["existingClaims"].pop("ops-mysql")),
            "shared": lambda v: v["existingClaims"].update(redis="qdrant-restored"),
            "path": lambda v: v["existingClaims"].update(redis="../redis"),
            "invalid DNS": lambda v: v["existingClaims"].update(redis="redis..data"),
            "blank": lambda v: v["existingClaims"].update(redis=""),
            "not a map": lambda v: v.update(existingClaims=[]),
            "mixed modes": lambda v: v.update(allowDisposableData=True),
            "boolean string": lambda v: v.update(allowDisposableData="false"),
            "mutable image": lambda v: v.update(mysqlImage="mysql:8.4"),
            "local image": lambda v: v["stores"]["elasticsearch"].update(pullPolicy="Never"),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                values = copy.deepcopy(base)
                mutate(values)
                with self.assertRaises(ValueError):
                    render_data(values)

    def test_unfilled_profile_is_not_a_deployable_empty_database(self):
        values = retained_values()
        values.update(yaml.safe_load((PROFILE / "data.yaml").read_text()))
        with self.assertRaises(ValueError):
            render_data(values)


@unittest.skipUnless(shutil.which(HELM), "Install the pinned Helm CLI for render tests")
class InClusterConnectionsTests(unittest.TestCase):
    def test_restore_requires_an_explicit_remote_image(self):
        for overrides in (
            {"image": {"digest": DIGEST[1:]}},
            {"image": {"repository": "example.org/core", "digest": DIGEST[1:], "pullPolicy": "Never"}},
            {"localMode": True, "image": {"repository": "example.org/core", "tag": "local"}},
        ):
            with self.subTest(overrides=overrides), self.assertRaisesRegex(ValueError, "pinned image"):
                render_service("core-service", profile="in-cluster", overrides=overrides)

    def test_service_profiles_require_verified_images_and_preserve_boundaries(self):
        for service in (*SERVICES, "web"):
            with self.subTest(service=service):
                with self.assertRaisesRegex(ValueError, "pinned image"):
                    render_service(service, profile="in-cluster")
                resources = render_service(service, profile="in-cluster", overrides={
                    "image": {"repository": "ghcr.io/fixture/" + service, "digest": "sha256:" + "a" * 64}
                })
                if service != "web":
                    self.assertEqual(policy_errors(service, resources,
                        ops_sync_enabled=service == "ops-service"), [])
                deployment = next(row for row in resources if row["kind"] == "Deployment")
                pod = deployment["spec"]["template"]["spec"]
                if service == "ops-service":
                    job = next(row for row in resources if row["kind"] == "Job")
                    template = job["spec"]["template"]
                    bootstrap = template["spec"]["containers"][0]
                    self.assertEqual(bootstrap["command"], ["python", "manage.py", "bootstrap_ops", "--migrate"])
                    self.assertEqual(bootstrap["env"], pod["containers"][0]["env"])
                    self.assertEqual(template["metadata"]["labels"], {"app.kubernetes.io/name": "ops-service"})
                    self.assertIn("app.kubernetes.io/instance", deployment["spec"]["selector"]["matchLabels"])
                for container in pod["containers"]:
                    self.assertEqual(container["imagePullPolicy"], "IfNotPresent")
                    env = {e["name"]: e.get("value") for e in container.get("env", [])}
                    self.assertFalse(any("host.docker.internal" in str(v) for v in env.values()))
                    if service in {"ai-service", "ops-service"}:
                        self.assertEqual(env["LLMOPS_PROMPT_RELEASES_ENABLED"], "true")
                        self.assertEqual(env["LANGFUSE_ENVIRONMENT"], "development")
                    if service == "ai-service":
                        self.assertEqual(env["LANGFUSE_ENABLED"], "true")
                    if service == "ops-service":
                        self.assertEqual(env["LLMOPS_EXECUTION_WEBHOOK_ENABLED"], "true")
                        self.assertIn("ops-service.govbiz-msa.svc.cluster.local",
                                      env["DJANGO_ALLOWED_HOSTS"].split(","))
                        self.assertNotIn("*", env["DJANGO_ALLOWED_HOSTS"])
                        self.assertEqual(env["CORE_API_URL"],
                            "http://core-service.govbiz-msa.svc.cluster.local:8080")
                        self.assertEqual(env["PREFECT_API_URL"],
                            "http://prefect.govbiz-evaluation.svc.cluster.local:4200/api")
                        self.assertEqual(env["LLMOPS_LIVE_ENABLED"], "true")
                        self.assertEqual(env["LLMOPS_LIVE_FORCE_DISABLED"], "false")
                        self.assertEqual(env["LLMOPS_SCHEDULES_ENABLED"], "true")
                        self.assertNotIn("LLMOPS_RAG_LIVE_ENABLED", env)
                        self.assertNotIn("OPENAI_API_KEY", env)
                    if service in {"core-service", "ai-service", "ops-service"}:
                        self.assertEqual(env["LANGFUSE_BASE_URL"],
                            "http://langfuse-web.govbiz-observability.svc.cluster.local:3000")
                        for key in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
                            entry = next(e for e in container["env"] if e["name"] == key)
                            self.assertEqual(entry["valueFrom"]["secretKeyRef"]["key"], key)
                            if service == "ops-service":
                                self.assertEqual(entry["valueFrom"]["secretKeyRef"]["name"], "ops-langfuse")
                            self.assertNotIn("value", entry)
                    if service == "core-service":
                        self.assertEqual(env["APP_CORS_ALLOWED_ORIGIN"], "http://localhost:18173")
                        self.assertEqual(env["CATALOG_SERVICE_URL"],
                            "http://catalog-service.govbiz-msa.svc.cluster.local:8081")
                        self.assertEqual(env["AI_SERVICE_BASE_URL"],
                            "http://ai-service.govbiz-msa.svc.cluster.local:8000")
                        self.assertEqual(env["RABBITMQ_HOST"],
                            "rabbitmq.govbiz-msa.svc.cluster.local")
                        self.assertEqual(env["RABBITMQ_PORT"], "5672")
                        for flag in ("DAILY_REPORT_QUEUE_ENABLED", "DAILY_REPORT_DELIVERY_QUEUE_ENABLED",
                                     "COMBINATION_REVIEW_QUEUE_ENABLED", "APPLICATION_FORM_DISCOVERY_QUEUE_ENABLED",
                                     "ACCOUNT_OAUTH_UNLINK_QUEUE_ENABLED", "ASSISTANT_PREFETCH_QUEUE_ENABLED"):
                            self.assertEqual(env[flag], "false")
                    if service == "web":
                        self.assertEqual(env, {})
                        self.assertEqual(container["ports"][0]["containerPort"], 8080)
                self.assertFalse(any("hostPath" in v for v in pod["volumes"]))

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
