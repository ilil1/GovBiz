"""Offline checks for new kind clusters and retained Qdrant volumes."""

import json
import unittest
from unittest.mock import patch

from infrastructure.gitops.scripts.argocd import official_charts
from infrastructure.gitops.scripts.local import fork_cluster


class KindQdrantTests(unittest.TestCase):
    def setUp(self):
        self.rows = official_charts.kind_qdrant("local")
        self.spec = next(r["spec"] for r in self.rows if r["kind"] == "StatefulSet")
        self.pod = self.spec["template"]["spec"]

    def bind(self, name):
        self.rows.append({
            "kind": "PersistentVolumeClaim", "metadata": {"name": name, "uid": "uid-1"},
            "spec": {"volumeName": "pv-1"}, "status": {"phase": "Bound"},
        })

    def inspect(self):
        with patch.object(fork_cluster, "run", return_value=json.dumps({"items": self.rows})) as run:
            result = fork_cluster.qdrant_binding(["kubectl"])
            self.assertEqual(run.call_args.args[0][1], "get")
            return result

    def test_new_kind_uses_official_local_chart(self):
        template, = self.spec["volumeClaimTemplates"]
        self.assertEqual(template["metadata"]["name"], "qdrant-storage")
        self.assertEqual(template["spec"]["resources"]["requests"]["storage"], "10Gi")
        self.assertEqual(self.spec["persistentVolumeClaimRetentionPolicy"],
                         {"whenDeleted": "Retain", "whenScaled": "Retain"})
        self.bind("qdrant-storage-qdrant-0")
        self.assertEqual(self.inspect(), ("qdrant-storage-qdrant-0", "uid-1", "pv-1"))
        self.rows = []
        self.assertIsNone(self.inspect())

    def test_personal_kind_keeps_original_claim_and_checks_pod_mount(self):
        self.spec["volumeClaimTemplates"][0]["metadata"]["name"] = "data"
        self.pod["containers"][0]["volumeMounts"] = [{"name": "data", "mountPath": "/qdrant/storage"}]
        self.bind("data-qdrant-0")
        identity = self.inspect()
        self.assertEqual(identity, ("data-qdrant-0", "uid-1", "pv-1"))
        pod = {**self.pod, "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": identity[0]}}]}
        with patch.object(fork_cluster, "run", side_effect=[
            json.dumps({"items": self.rows}), json.dumps({"spec": pod})
        ]):
            fork_cluster.verify_qdrant_binding(["kubectl"], identity)
        pod["volumes"][0]["persistentVolumeClaim"]["claimName"] = "other-data"
        with patch.object(fork_cluster, "run", side_effect=[
            json.dumps({"items": self.rows}), json.dumps({"spec": pod})
        ]):
            with self.assertRaisesRegex(ValueError, "Pod is not using"):
                fork_cluster.verify_qdrant_binding(["kubectl"], identity)
        self.rows[-1]["metadata"]["uid"] = "replaced"
        with patch.object(fork_cluster, "run", return_value=json.dumps({"items": self.rows})):
            with self.assertRaisesRegex(ValueError, "Unexpected Qdrant PVC"):
                fork_cluster.verify_qdrant_binding(["kubectl"], identity)

    def test_explicit_volume_and_orphaned_or_unbound_storage(self):
        self.spec.pop("volumeClaimTemplates")
        self.pod["volumes"] = [{"name": "qdrant-storage", "persistentVolumeClaim": {"claimName": "qdrant-cutover"}}]
        self.bind("qdrant-cutover")
        self.assertEqual(self.inspect()[0], "qdrant-cutover")
        self.rows[-1]["status"]["phase"] = "Pending"
        with self.assertRaisesRegex(ValueError, "not bound"):
            self.inspect()
        self.rows = self.rows[-1:]
        with self.assertRaisesRegex(ValueError, "without a StatefulSet"):
            self.inspect()
