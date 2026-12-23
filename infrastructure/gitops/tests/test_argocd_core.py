"""Render the EKS Helm release without cluster access and check its dashboard boundary."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eks/scripts"))
import bootstrap


def objects(data):
    rows = {}
    for row in yaml.load_all(data, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
        if not row:
            continue
        key = row["kind"], row["metadata"]["name"]
        if key in rows:
            raise ValueError(f"Duplicate {key}")
        rows[key] = row
    return rows


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def permissions(rows):
    result = {}
    for (kind, name), row in rows.items():
        if kind in ("ClusterRole", "Role"):
            result[kind + "/" + name] = sorted(
                (group, resource, verb, sorted(rule.get("resourceNames", [])))
                for rule in row["rules"] for group in rule.get("apiGroups", ["nonResource"])
                for resource in rule.get("resources", rule.get("nonResourceURLs", [])) for verb in rule["verbs"])
        if kind.endswith("RoleBinding"):
            result[kind + "/" + name] = [row["roleRef"], [
                {**subject, "namespace": subject.get("namespace", "argocd")} for subject in row["subjects"]]]
    return result


def specs(rows, kind):
    return {name: r["spec"] for (k, name), r in rows.items() if k == kind}


class CoreChartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw = subprocess.check_output(["helm", "install", *bootstrap.core_chart_args(),
                                       "--server-side=true", "--dry-run=client", "--output", "json"],
                                      env=bootstrap.core_helm_env())
        release = json.loads(raw)
        cls.metadata = release["chart"]["metadata"]
        cls.rows = objects(release["manifest"])
        cls.dashboard = objects(subprocess.check_output(["kubectl", "kustomize", bootstrap.ARGO / "dashboard"]))

    def test_pinned_core_policies(self):
        lock = yaml.safe_load((bootstrap.ARGO_CHART / "chart.lock.yaml").read_text())
        self.assertEqual(lock["sha256"], "6eda90bdd18de538511c9b9aca1ca7ba7a1ca5b919f598714d0e91cd7155d119")
        for field in ("name", "appVersion", "version"):
            self.assertEqual(self.metadata[field], lock[field])
        # Baselines from upstream v3.5.3 core-install.yaml, SHA-256 1a87025d…e45c448.
        self.assertEqual(fingerprint(specs(self.rows, "CustomResourceDefinition")), "732e5f2207e226c2c5dbd1b769ad86395e8063badbbb155f3edd4718a4225042")
        self.assertEqual(fingerprint(specs(self.rows, "NetworkPolicy")), "b148e3175f54e7b14d26bd34f4b0238b140bc5b78ee303da0d9667df3df41ff9")
        self.assertEqual(fingerprint(permissions(self.rows)), "a9bec3789aca23b8bed134fbcb0e3bcf3daef2e6dec5e0f123fb0034d872b21a")
        for (kind, _), row in self.rows.items():
            if kind in ("Secret", "CustomResourceDefinition"):
                self.assertEqual(row["metadata"]["annotations"]["helm.sh/resource-policy"], "keep")

    def test_four_workloads_and_existing_service_endpoints(self):
        workloads = {**specs(self.rows, "StatefulSet"), **specs(self.rows, "Deployment")}
        self.assertEqual(set(workloads), {"argocd-application-controller", "argocd-repo-server",
                                          "argocd-applicationset-controller", "argocd-redis"})
        self.assertNotIn("Job", {k for k, _ in self.rows})
        pods = {}
        for name, spec in workloads.items():
            self.assertEqual(spec["replicas"], 1)
            pod = spec["template"]["spec"]
            pods[name] = pod
            self.assertEqual(spec["template"]["metadata"]["labels"]["app.kubernetes.io/name"], name)
            self.assertEqual(pod["serviceAccountName"], name)
            self.assertEqual(pod["automountServiceAccountToken"], name != "argocd-repo-server")
            container, = pod["containers"]
            image = "public.ecr.aws/docker/library/redis:8.2.3-alpine" if name == "argocd-redis" else "quay.io/argoproj/argocd:v3.5.3"
            self.assertEqual(container["image"], image)
            if name != "argocd-applicationset-controller":
                password, = [e for e in container["env"] if e["name"] == "REDIS_PASSWORD"]
                self.assertEqual(password["valueFrom"]["secretKeyRef"], {"name": "argocd-redis", "key": "auth", "optional": False})
        init, = pods["argocd-redis"]["initContainers"]
        self.assertEqual(init["command"], ["argocd", "admin", "redis-initial-password"])
        self.assertEqual(init["image"], "quay.io/argoproj/argocd:v3.5.3")
        self.assertEqual({n: sorted(p["port"] for p in s["ports"]) for n, s in specs(self.rows, "Service").items()},
                         {"argocd-metrics": [8082], "argocd-applicationset-controller": [7000, 8080],
                          "argocd-repo-server": [8081, 8084], "argocd-redis": [6379]})

    def test_separate_authenticated_gateway_only_dashboard(self):
        self.assertFalse(self.rows.keys() & self.dashboard.keys())
        self.assertEqual(self.rows["ConfigMap", "argocd-cm"]["data"],
                         yaml.safe_load((bootstrap.ARGO / "argocd-config.yaml").read_text())["data"])
        for name in ("argocd-rbac-cm", "argocd-cmd-params-cm"):
            self.assertFalse(self.rows["ConfigMap", name].get("data"))
        secret = self.rows["Secret", "argocd-secret"]
        self.assertFalse(secret.get("data") or secret.get("stringData"))
        pod = self.dashboard["Deployment", "argocd-server"]["spec"]["template"]["spec"]
        server, = pod["containers"]
        self.assertEqual(server["image"], "quay.io/argoproj/argocd:v3.5.3")
        self.assertEqual(server["args"][1:], ["--insecure=false", "--disable-auth=false", "--rootpath=/argocd"])
        service = self.dashboard["Service", "argocd-server"]["spec"]
        self.assertEqual(service["type"], "ClusterIP")
        self.assertEqual([(p["port"], p["targetPort"]) for p in service["ports"]], [(8080, 8080)])
        policy = self.dashboard["NetworkPolicy", "argocd-server-ingress"]["spec"]
        self.assertEqual(policy["podSelector"]["matchLabels"], service["selector"])
        self.assertEqual(policy["ingress"], [{"from": [{
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "govbiz-msa"}},
            "podSelector": {"matchLabels": {"app.kubernetes.io/name": "api-gateway"}},
        }], "ports": [{"protocol": "TCP", "port": 8080}]}])


class CoreInstallationTests(unittest.TestCase):
    def test_failed_helm_install_stops_before_registration(self):
        failure = subprocess.CalledProcessError(1, ["helm", "upgrade"])
        with (patch.object(bootstrap, "create_once"),
              patch.object(bootstrap, "command", side_effect=[bootstrap.HELM_VERSION, "", failure]),
              patch.object(bootstrap, "kube") as kube,
              patch.object(bootstrap, "sync_foundation") as register,
              self.assertRaises(subprocess.CalledProcessError)):
            bootstrap.install({}, "ours", "sha", "account")
        kube.assert_not_called()
        register.assert_not_called()

    def test_new_release_and_owned_retry(self):
        for lookup in ([""], ["argocd", "argocd"]):
            with (self.subTest(lookup=lookup), patch.object(bootstrap, "create_once") as create,
                  patch.object(bootstrap, "command", side_effect=[bootstrap.HELM_VERSION, *lookup, ""]) as command,
                  patch.object(bootstrap, "kube") as kube,
                  patch.dict(os.environ, {"HELM_KUBECONTEXT": "local", "KUBECONFIG": "eks-only"})):
                bootstrap.install_core("ours")
                create.assert_called_once()
                args = command.call_args.args
                self.assertEqual(args[:4], ("helm", "upgrade", "--install", "argocd"))
                self.assertIn("govbiz.io/bootstrap=ours", args)
                self.assertIn("--wait", args)
                self.assertNotIn("--take-ownership", args)
                env = command.call_args.kwargs["env"]
                self.assertNotIn("HELM_KUBECONTEXT", env)
                self.assertEqual(env["KUBECONFIG"], "eks-only")
                self.assertIn("crd/applicationsets.argoproj.io", kube.call_args_list[0].args)
                self.assertEqual(kube.call_count, 3)

    def test_other_release_or_invalid_helm_blocks_registration(self):
        for values in (["v3.18.0"], [bootstrap.HELM_VERSION, "argocd", ""]):
            with (self.subTest(values=values), patch.object(bootstrap, "create_once"),
                  patch.object(bootstrap, "command", side_effect=values) as command,
                  patch.object(bootstrap, "sync_foundation") as register, self.assertRaises(ValueError)):
                bootstrap.install({}, "ours", "sha", "account")
            register.assert_not_called()
            self.assertNotIn("upgrade", str(command.call_args_list))
