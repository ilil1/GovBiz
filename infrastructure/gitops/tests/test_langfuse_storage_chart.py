"""Check the upstream Langfuse extraManifests without contacting Kubernetes."""

import copy
import unittest
from pathlib import Path

import yaml

from infrastructure.gitops.scripts.argocd import official_charts as official

ROOT = Path(__file__).resolve().parents[3]


class LangfuseStorageChartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.objects = official.render_langfuse_storage(ROOT)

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
