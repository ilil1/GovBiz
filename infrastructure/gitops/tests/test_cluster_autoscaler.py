"""Render the pinned upstream chart without contacting a cluster or AWS."""

import subprocess
import unittest
from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parents[1] / "official-charts/cluster-autoscaler"
NAME = "cluster-autoscaler"


class ClusterAutoscalerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        output = subprocess.check_output(["sh", str(CHART / "render.sh")])
        cls.rows = list(yaml.safe_load_all(output))
        cls.objects = {row["kind"]: row for row in cls.rows}
        cls.pod = cls.objects["Deployment"]["spec"]["template"]["spec"]

    def test_existing_names_and_pod_identity(self):
        self.assertEqual(len(self.rows), 6)
        self.assertEqual(set(self.objects), {"Deployment", "ServiceAccount", "Role", "RoleBinding",
                                             "ClusterRole", "ClusterRoleBinding"})
        for kind, row in self.objects.items():
            self.assertEqual(row["metadata"]["name"], NAME)
            if not kind.startswith("Cluster"):
                self.assertEqual(row["metadata"]["namespace"], "kube-system")
            if kind.endswith("Binding"):
                self.assertEqual(row["subjects"], [{"kind": "ServiceAccount", "name": NAME,
                                                    "namespace": "kube-system"}])
                self.assertEqual(row["roleRef"]["name"], NAME)
                self.assertEqual(row["roleRef"]["kind"], kind.removesuffix("Binding"))
        spec = self.objects["Deployment"]["spec"]
        self.assertEqual(spec["selector"], {"matchLabels": {"app.kubernetes.io/name": NAME}})
        self.assertEqual(spec["template"]["metadata"]["labels"]["app.kubernetes.io/name"], NAME)
        self.assertEqual(spec["replicas"], 1)
        self.assertEqual(self.pod["serviceAccountName"], NAME)
        self.assertEqual(self.pod["nodeSelector"], {"govbiz.io/workload-pool": "observability"})
        self.assertEqual(self.pod["priorityClassName"], "system-cluster-critical")

    def test_original_asg_scope_image_and_drain_budget(self):
        container, = self.pod["containers"]
        self.assertEqual(container["image"], "registry.k8s.io/autoscaling/cluster-autoscaler:v1.36.0@sha256:"
                         "dc5d62770338c2902f31b01f95c9fc8c456fd88baa5364ca154d6e47069ec885")
        flags = container["command"][1:]
        self.assertEqual([s for s in flags if s.startswith("--node-group-auto-discovery=")], [
            "--node-group-auto-discovery=asg:tag=k8s.io/cluster-autoscaler/enabled=true,"
            "k8s.io/cluster-autoscaler/govbiz-eks=owned,govbiz.io/workload-pool=application"
        ])
        self.assertIn("--max-graceful-termination-sec=660", flags)
        self.assertIn("--scale-down-unneeded-time=10m", flags)
        self.assertIn("--scale-down-delay-after-add=10m", flags)
        self.assertIn("--scale-down-utilization-threshold=0.5", flags)
        self.assertIn({"name": "AWS_REGION", "value": "ap-southeast-2"}, container["env"])
        self.assertEqual(container["resources"]["requests"], {"cpu": "25m", "memory": "256Mi"})
        self.assertEqual(container["livenessProbe"], {
            "httpGet": {"path": "/health-check", "port": "health"},
            "initialDelaySeconds": 60, "periodSeconds": 20,
        })
        self.assertEqual(container["ports"], [{"name": "health", "containerPort": 8085}])
        self.assertFalse(container["securityContext"]["allowPrivilegeEscalation"])
        self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
