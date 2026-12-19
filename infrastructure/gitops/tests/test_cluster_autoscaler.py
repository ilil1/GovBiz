"""Render the pinned upstream chart without contacting a cluster or AWS."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parents[1] / "official-charts/cluster-autoscaler"
NAME = "cluster-autoscaler"


class ClusterAutoscalerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        lock = yaml.safe_load((CHART / "chart.lock.yaml").read_text())
        archive = CHART / f"{NAME}-{lock['version']}.tgz"
        if hashlib.sha256(archive.read_bytes()).hexdigest() != lock["sha256"]:
            raise ValueError("Unexpected Autoscaler chart checksum")
        deployment, = yaml.safe_load_all(subprocess.check_output([
            "helm", "template", NAME, str(archive), "-n", "kube-system", "--kube-version", "1.36.0",
            "-f", str(CHART / "eks/values.yaml")]))
        rbac = subprocess.check_output(["kubectl", "kustomize", str(CHART / "eks")])
        cls.rows = [*yaml.safe_load_all(rbac), deployment]
        cls.objects = {row["kind"]: row for row in cls.rows}
        cls.pod = cls.objects["Deployment"]["spec"]["template"]["spec"]

    def test_rbac_waves_and_reviewed_permissions(self):
        reviewed = {}
        for kind, resource in self.objects.items():
            obj = json.loads(json.dumps(resource))
            wave = obj["metadata"].pop("annotations", {}).get("argocd.argoproj.io/sync-wave", "0")
            if kind == "Deployment":
                self.assertEqual(wave, "0")
                continue
            self.assertEqual(wave, "-1" if kind.endswith("Binding") else "-2")
            reviewed[kind] = obj
        # Pin the five reviewed objects before Argo sync annotations were introduced.
        self.assertEqual(hashlib.sha256(json.dumps(reviewed, sort_keys=True).encode()).hexdigest(),
                         "9d1a5874c1580327f39dcaa689dd6a3262d0c0b9b233b707359db806582032a0")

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
        self.assertEqual(container["livenessProbe"], {"httpGet": {"path": "/health-check", "port": 8085}})
        self.assertEqual(container["ports"], [{"containerPort": 8085}])
        self.assertFalse(container["securityContext"]["allowPrivilegeEscalation"])
        self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])

    def existing_deployment(self):
        obj = json.loads(json.dumps(self.objects["Deployment"]))
        container = obj["spec"]["template"]["spec"]["containers"][0]
        container["ports"][0]["name"] = "health"
        container["livenessProbe"] = {"httpGet": {"port": "health", "path": "/health-check"},
                                      "initialDelaySeconds": 60, "periodSeconds": 20}
        return obj

    def register(self, deployment, existing=""):
        with tempfile.TemporaryDirectory() as folder:
            stub = Path(folder) / "kubectl"
            stub.write_text("""#!/bin/sh
set -eu
case "$*" in
  "-n kube-system get deployment cluster-autoscaler -o json") cat ;;
  "-n argocd get "*)
    if [ "$4" = "$EXISTING" ]; then echo "$4/$5"; fi ;;
  *" --ignore-not-found -o json") exit 0 ;;
  "create -k "*/argocd/applications/eks/platform/cluster-autoscaler) echo "$3" ;;
  *) exit 2 ;;
esac
""")
            stub.chmod(0o755)
            return subprocess.run(
                [sys.executable, str(CHART.parents[2] / "eks/scripts/bootstrap.py"), "--register-autoscaler"],
                env={**os.environ, "PATH": folder + os.pathsep + os.environ["PATH"], "EXISTING": existing},
                input=json.dumps(deployment), text=True, capture_output=True,
            )

    def test_registration_rejects_partial_or_existing_registration(self):
        for kind in ("appprojects.argoproj.io", "applications.argoproj.io"):
            result = self.register(self.existing_deployment(), kind)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Already registered", result.stderr)
            self.assertEqual(result.stdout, "")

    def test_multiple_sources_preserve_existing_deployment(self):
        live = self.existing_deployment()
        result = self.register(live)
        self.assertEqual(result.returncode, 0, result.stderr)
        argo = CHART.parents[1] / "argocd"
        directory = argo / "applications/eks/platform/cluster-autoscaler"
        self.assertEqual(Path(result.stdout.strip()).resolve(), directory)
        project, app = yaml.safe_load_all(subprocess.check_output(["kubectl", "kustomize", str(directory)]))
        for row, kind, folder in ((project, "AppProject", argo / "projects/eks/cluster-autoscaler"),
                                  (app, "Application", directory)):
            self.assertEqual(row["kind"], kind)
            self.assertEqual(row, yaml.safe_load((folder / "govbiz-cluster-autoscaler.yaml").read_text()))
        spec = app["spec"]
        self.assertEqual(spec["project"], project["metadata"]["name"])
        scope = project["spec"]
        group = "rbac.authorization.k8s.io"
        self.assertCountEqual(scope["clusterResourceWhitelist"], [
            {"group": group, "kind": k} for k in ("ClusterRole", "ClusterRoleBinding")])
        self.assertCountEqual(scope["namespaceResourceWhitelist"], [
            {"group": "apps", "kind": "Deployment"}, {"group": "", "kind": "ServiceAccount"},
            {"group": group, "kind": "Role"}, {"group": group, "kind": "RoleBinding"}])
        self.assertEqual(scope["destinations"], [spec["destination"]])
        self.assertEqual(spec["destination"]["namespace"], "kube-system")
        chart, git = spec["sources"]
        lock = yaml.safe_load((CHART / "chart.lock.yaml").read_text())
        self.assertEqual(scope["sourceRepos"], [chart["repoURL"], git["repoURL"]])
        self.assertEqual(git, {"repoURL": "https://github.com/ilil1/GovBiz.git",
                               "targetRevision": "deploy/values/eks/cluster-autoscaler/" + lock["version"], "ref": "values",
                               "path": "infrastructure/gitops/official-charts/cluster-autoscaler/eks", "kustomize": {}})
        self.assertEqual(chart, {"repoURL": lock["repository"], "chart": NAME,
                                 "targetRevision": lock["version"],
                                 "helm": {"releaseName": NAME, "valueFiles": [
                                     "$values/infrastructure/gitops/official-charts/cluster-autoscaler/eks/values.yaml"]}})
        self.assertEqual(spec["syncPolicy"]["automated"], {"enabled": True, "prune": False, "selfHeal": False})
        self.assertIn("RespectIgnoreDifferences=true", spec["syncPolicy"]["syncOptions"])
        self.assertIn("FailOnSharedResource=true", spec["syncPolicy"]["syncOptions"])
        rule, = spec["ignoreDifferences"]
        self.assertEqual((rule["group"], rule["kind"], rule["namespace"], rule["name"]),
                         ("apps", "Deployment", "kube-system", NAME))
        rendered, = yaml.safe_load_all(subprocess.check_output([
            "helm", "template", NAME, str(CHART / f"{NAME}-{lock['version']}.tgz"),
            "-n", "kube-system", "--kube-version", "1.36.0", "-f", str(CHART / "eks/values.yaml")]))
        # Copy only the four live fields that the upstream chart cannot configure.
        self.assertEqual(len(rule["jsonPointers"]), 4)
        for pointer in rule["jsonPointers"]:
            target, source = rendered, live
            *parts, field = pointer.strip("/").split("/")
            for key in parts:
                index = int(key) if key.isdigit() else key
                target, source = target[index], source[index]
            target[field] = source[field]
        self.assertEqual(rendered, live)

    def test_initial_registration_rejects_any_argo_owner(self):
        for owner in ("govbiz-cluster-autoscaler", "another-app"):
            with self.subTest(owner=owner):
                live = self.existing_deployment()
                live["metadata"]["annotations"] = {
                    "argocd.argoproj.io/tracking-id": f"{owner}:apps/Deployment:kube-system/cluster-autoscaler"
                }
                result = self.register(live)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")

    def test_registration_requires_existing_probe(self):
        live = self.existing_deployment()
        self.assertNotEqual(self.register({}).returncode, 0)
        changed = json.loads(json.dumps(live))
        changed["spec"]["template"]["spec"]["containers"][0]["livenessProbe"]["periodSeconds"] = 10
        self.assertNotEqual(self.register(changed).returncode, 0)
