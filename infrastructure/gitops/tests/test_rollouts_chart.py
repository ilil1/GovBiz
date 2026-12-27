"""Offline comparison against the v1.8.3 release manifest and Git sources used by EKS."""

import hashlib
import itertools
import json
import subprocess
import unittest

import yaml

from observability_placement import assert_observability_preferred

from infrastructure.gitops.scripts.release.platform_release import ROLLOUTS_BRANCH, ROLLOUTS_PATH, ROOT

CHART = ROOT / ROLLOUTS_PATH
NAME = "argo-rollouts"
NS = "govbiz-gitops"
APP = "govbiz-argo-rollouts"


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def permissions(rows):
    roles = {}
    for (kind, name), role in rows.items():
        if kind != "ClusterRole":
            continue
        grants = set()
        for rule in role["rules"]:
            if set(rule) != {"apiGroups", "resources", "verbs"}:
                raise ValueError("Unexpected RBAC rule shape")
            grants.update(itertools.product(rule["apiGroups"], rule["resources"], rule["verbs"]))
        labels = {k: v for k, v in role["metadata"]["labels"].items() if k.startswith("rbac.")}
        roles[name] = (labels, sorted(grants))
    return roles


def schemas(rows):
    return {name: r["spec"] for (kind, name), r in rows.items() if kind == "CustomResourceDefinition"}


class RolloutsChartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.project, cls.app = yaml.safe_load_all(subprocess.check_output([
            "kubectl", "kustomize", CHART.parents[1] / "argocd/applications/eks/platform/argo-rollouts"]))
        lock = yaml.safe_load((CHART / "chart.lock.yaml").read_text())
        archive = CHART / f"{NAME}-{lock['version']}.tgz"
        if hashlib.sha256(archive.read_bytes()).hexdigest() != lock["sha256"]:
            raise ValueError("Unexpected chart archive")
        cls.lock = lock
        cls.metadata = yaml.safe_load(subprocess.check_output(["helm", "show", "chart", archive]))
        rendered = subprocess.check_output(["helm", "template", NAME, archive, "-n", NS,
                                            "-f", CHART / "eks/values.yaml"])
        cls.rows = {}
        for r in yaml.load_all(rendered, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
            if r:
                key = (r["kind"], r["metadata"]["name"])
                if key in cls.rows:
                    raise ValueError("Duplicate resource")
                cls.rows[key] = r

    def test_sources_and_project(self):
        spec = self.app["spec"]
        self.assertEqual(self.project["metadata"]["name"], APP)
        self.assertEqual((self.app["metadata"]["name"], spec["project"]), (APP, APP))
        self.assertEqual(spec["destination"]["namespace"], NS)
        self.assertEqual(self.project["metadata"]["namespace"], NS)
        self.assertEqual(self.app["metadata"]["namespace"], NS)
        for row in self.rows.values():
            if "namespace" in row["metadata"]:
                self.assertEqual(row["metadata"]["namespace"], NS)
        for key in ("name", "version", "appVersion"):
            self.assertEqual(self.metadata[key], self.lock[key])
        self.assertEqual(self.lock["repository"], "https://argoproj.github.io/argo-helm")
        self.assertEqual(self.lock["appVersion"], "v1.8.3")
        self.assertEqual(self.lock["sha256"], "33852519247dcc8e07bd141c13bf347dd970657b18f3dd87ba820cdc8af3d3a4")
        self.assertEqual(ROLLOUTS_BRANCH, "deploy/eks/argo-rollouts/" + self.lock["version"])
        self.assertEqual(spec["sources"], [
            {"repoURL": self.lock["repository"], "chart": NAME, "targetRevision": self.lock["version"],
             "helm": {"releaseName": NAME, "valueFiles": ["$values/" + ROLLOUTS_PATH + "/eks/values.yaml"]}},
            {"repoURL": "https://github.com/ilil1/GovBiz.git", "ref": "values", "targetRevision": ROLLOUTS_BRANCH},
        ])
        policy = spec["syncPolicy"]
        self.assertEqual(policy["automated"], {"enabled": True, "prune": False, "selfHeal": False})
        self.assertEqual(policy["retry"]["limit"], 5)
        self.assertCountEqual(policy["syncOptions"], ["ServerSideApply=true", "FailOnSharedResource=true"])
        project = self.project["spec"]
        self.assertEqual(project["destinations"], [spec["destination"]])
        self.assertCountEqual(project["sourceRepos"], [source["repoURL"] for source in spec["sources"]])
        for scope in ("cluster", "namespace"):
            allowed = {(r["group"], r["kind"]) for r in project[scope + "ResourceWhitelist"]}
            actual = {(r["apiVersion"].rpartition("/")[0], kind) for (kind, _), r in self.rows.items()
                      if ("namespace" in r["metadata"]) == (scope == "namespace")}
            self.assertEqual(allowed, actual)

    def test_scoped_controller_permissions_and_upstream_crds(self):
        # Normalized from the original v1.8.3 install.yaml (SHA-256 6f4f581d…fc145).
        archive = CHART / f"{NAME}-{self.lock['version']}.tgz"
        baseline = subprocess.check_output([
            "helm", "template", NAME, archive, "-n", NS, "--set",
            "providerRBAC.providers.contour=false,providerRBAC.providers.glooPlatform=false,providerRBAC.providers.gatewayAPI=false",
        ])
        upstream = permissions({(r["kind"], r["metadata"]["name"]): r for r in
                                yaml.load_all(baseline, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) if r})
        self.assertEqual(fingerprint(upstream), "d5aa3e80dbaa2fcd9f0b6f4d51bca98bcc38d8d43815e7d2ef9e4ceec0c5a323")
        deployed = permissions(self.rows)
        self.assertEqual(set(deployed), {NAME})
        grants = set(deployed[NAME][1])
        self.assertLess(grants, set(upstream[NAME][1]))
        self.assertTrue({("argoproj.io", "rollouts/status", "patch"), ("argoproj.io", "analysistemplates", "watch"),
                         ("argoproj.io", "analysisruns", "create"), ("apps", "replicasets", "create"),
                         ("apps", "replicasets", "patch"), ("apps", "replicasets", "delete"),
                         ("batch", "jobs", "watch"), ("networking.k8s.io", "ingresses", "list")} <= grants)
        self.assertEqual(fingerprint(deployed), "b5f8ad1d59e797756049e7e5edb0992d57544b5b037748666dff136c9aa9c018")
        self.assertEqual(fingerprint(schemas(self.rows)), "ec0b45c204bd3c8a2473f109026b060c79ca2281f8b90f7556c44a79fc0c3843")
        bindings = [r for (kind, _), r in self.rows.items() if kind == "ClusterRoleBinding"]
        self.assertEqual(len(bindings), 1)
        self.assertEqual(bindings[0]["roleRef"], {"apiGroup": "rbac.authorization.k8s.io",
                                                 "kind": "ClusterRole", "name": NAME})
        self.assertEqual(bindings[0]["subjects"], [{"kind": "ServiceAccount", "name": NAME, "namespace": NS}])
        for name in schemas(self.rows):
            annotations = self.rows["CustomResourceDefinition", name]["metadata"]["annotations"]
            self.assertEqual(annotations["helm.sh/resource-policy"], "keep")
            self.assertEqual(annotations["argocd.argoproj.io/sync-options"], "Prune=false,Delete=false")

    def test_only_named_notification_secret_can_be_watched(self):
        self.assertFalse(any(resource in {"*", "secrets"} for _, grants in permissions(self.rows).values()
                             for _, resource, _ in grants))
        self.assertFalse(any(kind == "Secret" for kind, _ in self.rows))
        name = "argo-rollouts-notifications"
        role, = [r for (kind, _), r in self.rows.items() if kind == "Role"]
        binding, = [r for (kind, _), r in self.rows.items() if kind == "RoleBinding"]
        self.assertEqual((role["metadata"]["namespace"], role["metadata"]["name"]), (NS, name))
        self.assertEqual(role["rules"], [{"apiGroups": [""], "resources": ["secrets"],
                                          "resourceNames": ["argo-rollouts-notification-secret"],
                                          "verbs": ["list", "watch"]}])
        self.assertEqual(binding["metadata"]["namespace"], NS)
        self.assertEqual(binding["roleRef"], {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": name})
        self.assertEqual(binding["subjects"], [{"kind": "ServiceAccount", "name": NAME, "namespace": NS}])
        controller, = self.rows["Deployment", NAME]["spec"]["template"]["spec"]["containers"]
        self.assertFalse(any(arg.startswith("--self-service-notification-enabled") for arg in controller["args"]))

    def test_controller_and_metrics(self):
        deployment = self.rows["Deployment", NAME]["spec"]
        self.assertEqual(deployment["replicas"], 1)
        pod = deployment["template"]["spec"]
        assert_observability_preferred(self, pod)
        self.assertEqual(pod["serviceAccountName"], NAME)
        policy = yaml.safe_load((CHART.parent / "prometheus/eks/networkpolicy.yaml").read_text())
        peer, = [peer for peer in policy["spec"]["ingress"][0]["from"] if "namespaceSelector" in peer]
        self.assertEqual(peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"],
                         self.app["spec"]["destination"]["namespace"])
        self.assertTrue(peer["podSelector"]["matchLabels"].items() <= deployment["template"]["metadata"]["labels"].items())
        controller, = pod["containers"]
        self.assertEqual(controller["image"], "quay.io/argoproj/argo-rollouts:v1.8.3")
        self.assertEqual(controller["resources"]["limits"], {"ephemeral-storage": "1Gi"})
        self.assertEqual(controller["readinessProbe"]["initialDelaySeconds"], 10)
        self.assertEqual(controller["readinessProbe"]["httpGet"]["path"], "/metrics")
        self.assertEqual(controller["livenessProbe"]["httpGet"]["path"], "/healthz")
        service = self.rows["Service", "argo-rollouts-metrics"]["spec"]
        self.assertEqual(service["ports"][0]["port"], 8090)
        self.assertTrue(service["selector"].items() <= deployment["template"]["metadata"]["labels"].items())
