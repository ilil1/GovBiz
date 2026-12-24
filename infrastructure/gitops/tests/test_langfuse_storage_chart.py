"""Check the upstream Langfuse extraManifests without contacting Kubernetes."""

import copy
import unittest
from pathlib import Path

import yaml

from rendered_argo import rendered_units
from infrastructure.gitops.scripts.helm import official_charts as official

ROOT = Path(__file__).resolve().parents[3]


class LangfuseStorageChartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ns = "govbiz-observability"
        _, app = rendered_units("eks")[ns]
        cls.docs = official.render(ROOT, app["spec"]["sources"], ns)
        cls.objects = [r for r in cls.docs if r["metadata"]["name"] in official.LANGFUSE_STORAGE.get(r["kind"], [])]
        cls.inventory = {(ns, "PersistentVolumeClaim", name): {"metadata": {"name": name, "namespace": ns}}
                         for name in official.LANGFUSE_STORES}

    def check_plan(self, docs, inventory):
        official.check_rendered("langfuse", "govbiz-observability", docs, "eks")
        official.check_inventory("langfuse", "govbiz-observability", inventory,
                             {"langfuse-storage", "langfuse-runtime"}, "eks")

    def test_store_security_and_web_only_init_credentials(self):
        for row in self.docs:
            if row["kind"] == "StatefulSet":
                self.assertEqual(row["spec"]["replicas"], 1)
                pod = row["spec"]["template"]["spec"]
                self.assertNotIn("initContainers", pod)
                self.assertIn("fsGroup", pod["securityContext"])
        for row in self.docs:
            if row["kind"] == "Deployment":
                env = row["spec"]["template"]["spec"]["containers"][0]["env"]
                self.assertEqual([e["value"] for e in env if e["name"] == "REDIS_PORT"], ["6379"])
                keys = {e["name"] for e in env}
                self.assertEqual("LANGFUSE_INIT_USER_PASSWORD" in keys, row["metadata"]["name"] == "langfuse-web")

    def test_storage_then_bucket_then_apps(self):
        self.check_plan(self.docs, self.inventory)
        for row in self.docs:
            annotations = row["metadata"].get("annotations", {})
            wave = int(annotations.get("argocd.argoproj.io/sync-wave", "0"))
            if row in self.objects:
                self.assertEqual(wave, -2 if row["kind"] == "StatefulSet" else -3)
            elif row["kind"] == "Job":
                self.assertEqual(wave, -1)
                self.assertEqual(annotations["argocd.argoproj.io/hook"], "Sync")
                self.assertEqual(annotations["argocd.argoproj.io/hook-delete-policy"], "BeforeHookCreation,HookSucceeded")
                pod = row["spec"]["template"]
                self.assertEqual(pod["metadata"]["labels"]["app.kubernetes.io/name"], "langfuse-worker")
                mc, = pod["spec"]["containers"]
                self.assertEqual(mc["args"], ["mb", "--ignore-existing", "local/langfuse"])
                self.assertEqual(mc["env"][0]["valueFrom"]["secretKeyRef"],
                                 {"name": "langfuse-storage", "key": "MINIO_PASSWORD"})
                self.assertEqual(mc["env"][1]["value"], "http://langfuse:$(PASSWORD)@minio:9000")
            else:
                self.assertEqual(wave, 0)

    def test_repeated_bucket_sync_must_preserve_existing_data_and_deadline(self):
        for key, value in (("command", ["sh"]), ("args", ["mb", "local/langfuse"]),
                           ("env", []), ("activeDeadlineSeconds", 600), ("backoffLimit", 10)):
            with self.subTest(key=key), self.assertRaises(official.ChartMismatch):
                docs = copy.deepcopy(self.docs)
                spec = next(r["spec"] for r in docs if r["kind"] == "Job")
                target = spec if key in spec else spec["template"]["spec"]["containers"][0]
                target[key] = value
                self.check_plan(docs, self.inventory)

    def test_missing_pvc_and_wrong_execution_order_are_rejected(self):
        with self.assertRaisesRegex(official.ChartMismatch, "PVC"):
            self.check_plan(self.docs, {})
        for kind in ("Job", "StatefulSet", "Deployment", "NetworkPolicy"):
            with self.subTest(kind=kind), self.assertRaises(official.ChartMismatch):
                docs = copy.deepcopy(self.docs)
                row = next(r for r in docs if r["kind"] == kind)
                row["metadata"].setdefault("annotations", {})["argocd.argoproj.io/sync-wave"] = "2"
                self.check_plan(docs, self.inventory)


    def test_storage_keeps_images_claims_secret_keys_and_placement(self):
        compose = yaml.safe_load((ROOT / "infrastructure/llmops/compose.yaml").read_text())["services"]
        stores = {"postgres", "redis", "clickhouse", "minio"}
        self.assertEqual(len(self.objects), 16)
        self.assertEqual({row["kind"] for row in self.objects},
                         {"Service", "StatefulSet", "NetworkPolicy", "ConfigMap"})
        for kind in ("Service", "StatefulSet"):
            self.assertEqual({r["metadata"]["name"] for r in self.objects if r["kind"] == kind}, stores)
        for row in self.objects:
            if row["kind"] == "Service":
                self.assertEqual(row["spec"]["type"], "ClusterIP")
            if row["kind"] != "StatefulSet":
                continue
            name = row["metadata"]["name"]
            pod = row["spec"]["template"]["spec"]
            container, = pod["containers"]
            self.assertEqual(container["image"], compose[name]["image"])
            self.assertFalse(pod["automountServiceAccountToken"])
            self.assertTrue(pod["securityContext"]["runAsNonRoot"])
            self.assertEqual(pod["nodeSelector"], {"govbiz.io/workload-pool": "observability"})
            self.assertEqual(row["spec"]["replicas"], 1)
            self.assertNotIn("volumeClaimTemplates", row["spec"])
            self.assertEqual(pod["volumes"][0]["persistentVolumeClaim"]["claimName"], name)
            refs = [v["valueFrom"]["secretKeyRef"] for v in container["env"] if "valueFrom" in v]
            self.assertEqual(refs, [{"name": "langfuse-storage", "key": name.upper() + "_PASSWORD"}])
            if name == "minio":
                self.assertEqual(container["resources"]["requests"]["memory"], "128Mi")
                self.assertEqual(container["resources"]["limits"]["memory"], "512Mi")
            if name == "redis":
                self.assertNotIn("--appendonly yes", container["command"][-1])

    def test_reject_unexpected_writers_images_secrets_claims_or_policy_loss(self):
        for change in ("writer", "image", "secret", "claim", "policy", "node"):
            with self.subTest(change=change):
                rows = copy.deepcopy(self.objects)
                spec = next(r["spec"] for r in rows if r["kind"] == "StatefulSet"
                            and r["metadata"]["name"] == "redis")
                pod = spec["template"]["spec"]
                container = pod["containers"][0]
                if change == "writer":
                    spec["replicas"] = 2
                elif change == "image":
                    container["image"] = "redis:latest"
                elif change == "secret":
                    ref = next(v["valueFrom"]["secretKeyRef"] for v in container["env"] if "valueFrom" in v)
                    ref["name"] = "other"
                elif change == "claim":
                    pod["volumes"][0]["persistentVolumeClaim"]["claimName"] = "postgres"
                elif change == "node":
                    pod["nodeSelector"] = {}
                else:
                    rows = [r for r in rows if r["metadata"]["name"] != "deny-all"]
                with self.assertRaises(ValueError):
                    official.validate_langfuse_storage(rows)

    def test_evaluation_ingress_requires_namespace_and_runner_and_storage_has_no_public_route(self):
        policies = {
            r["metadata"]["name"]: r["spec"] for r in self.objects if r["kind"] == "NetworkPolicy"
        }
        self.assertEqual(policies["deny-all"]["podSelector"], {})
        peers = policies["langfuse-web-ingress"]["ingress"][0]["from"]
        self.assertIn(
            {
                "namespaceSelector": {
                    "matchLabels": {"kubernetes.io/metadata.name": "govbiz-evaluation"}
                },
                "podSelector": {"matchLabels": {"app.kubernetes.io/name": "evaluation-runner"}},
            },
            peers,
        )
        self.assertIn(
            {
                "namespaceSelector": {
                    "matchLabels": {"kubernetes.io/metadata.name": "govbiz-msa"}
                },
                "podSelector": {"matchLabels": {"app.kubernetes.io/name": "api-gateway"}},
            },
            peers,
        )
        self.assertEqual(policies["langfuse-web-ingress"]["ingress"][0]["ports"],
                         [{"protocol": "TCP", "port": 3000}])
        self.assertIn(
            {
                "namespaceSelector": {
                    "matchLabels": {"kubernetes.io/metadata.name": "govbiz-msa"}
                },
                "podSelector": {"matchExpressions": [{
                    "key": "app.kubernetes.io/name", "operator": "In",
                    "values": ["core-service", "ai-service", "ops-service"],
                }]},
            },
            peers,
        )
        self.assertTrue(all("namespaceSelector" in peer and "podSelector" in peer for peer in peers))
        for name in ("postgres", "clickhouse", "redis", "minio"):
            peer = policies[name + "-ingress"]["ingress"][0]["from"][0]
            self.assertEqual(
                peer["podSelector"]["matchExpressions"][0]["values"],
                ["langfuse-web", "langfuse-worker"],
            )
        egress = policies["langfuse-app-egress"]["egress"]
        self.assertFalse(any("ipBlock" in peer for row in egress for peer in row["to"]))


if __name__ == "__main__":
    unittest.main()
