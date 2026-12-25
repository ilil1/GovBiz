"""Check the offline Grafana chart against the two Argo CD sources and Prometheus."""
import hashlib
import json
from pathlib import Path
import subprocess
import unittest

import yaml

from infrastructure.gitops.scripts.helm import prometheus_chart
from infrastructure.gitops.scripts.release.platform_release import GRAFANA_BRANCH, GRAFANA_PATH

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT.parents[1] / GRAFANA_PATH


def render(*args):
    return list(yaml.safe_load_all(subprocess.check_output(args)))


class GrafanaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.project, cls.app = render("kubectl", "kustomize", ROOT / "argocd/applications/eks/platform/grafana")
        cls.lock = yaml.safe_load((CHART / "chart.lock.yaml").read_text())
        cls.archive = CHART / ("grafana-" + cls.lock["version"] + ".tgz")
        if hashlib.sha256(cls.archive.read_bytes()).hexdigest() != cls.lock["sha256"]:
            raise ValueError("Unexpected Grafana chart digest")
        cls.config, cls.service, cls.deployment = render(
            "helm", "template", "govbiz-grafana", cls.archive, "-n", "govbiz-observability", "-f", CHART / "eks/values.yaml")
        cls.dashboard, cls.policy = render("kubectl", "kustomize", CHART / "eks")

    def test_pinned_sources_and_resource_boundaries(self):
        chart, git = self.app["spec"]["sources"]
        self.assertEqual(chart, {"chart": "grafana", "repoURL": "https://grafana-community.github.io/helm-charts",
                                 "targetRevision": self.lock["version"], "helm": {"releaseName": "govbiz-grafana",
                                 "valueFiles": [f"$values/{GRAFANA_PATH}/eks/values.yaml"]}})
        self.assertEqual(git, {"ref": "values", "repoURL": "https://github.com/ilil1/GovBiz.git",
                               "path": GRAFANA_PATH + "/eks", "targetRevision": GRAFANA_BRANCH, "kustomize": {}})
        self.assertTrue(GRAFANA_BRANCH.endswith("/" + self.lock["version"]))
        self.assertEqual(self.app["spec"]["syncPolicy"]["automated"],
                         {"enabled": True, "prune": False, "selfHeal": False})
        self.assertEqual(self.project["spec"]["clusterResourceWhitelist"], [])
        self.assertEqual(self.project["spec"]["destinations"], [self.app["spec"]["destination"]])
        self.assertEqual(self.app["spec"]["destination"]["namespace"], "govbiz-observability")
        for obj in (self.config, self.service, self.deployment, self.dashboard, self.policy):
            self.assertEqual(obj["metadata"]["namespace"], "govbiz-observability")
            self.assertIn({"group": obj["apiVersion"].rpartition("/")[0], "kind": obj["kind"]},
                          self.project["spec"]["namespaceResourceWhitelist"])

    def test_internal_dashboard_and_prometheus(self):
        pod = self.deployment["spec"]["template"]
        container, = pod["spec"]["containers"]
        self.assertFalse(pod["spec"]["automountServiceAccountToken"])
        self.assertIn(":" + self.lock["appVersion"] + "@sha256:", container["image"])
        self.assertEqual(self.service["spec"]["type"], "ClusterIP")
        self.assertEqual(self.policy["spec"]["ingress"], [])
        self.assertEqual(self.policy["spec"]["podSelector"]["matchLabels"], self.service["spec"]["selector"])
        for key, val in self.service["spec"]["selector"].items():
            self.assertEqual(pod["metadata"]["labels"][key], val)
        refs = [v["valueFrom"]["secretKeyRef"] for v in container["env"]
                if "secretKeyRef" in v.get("valueFrom", {})]
        self.assertEqual({(r["name"], r["key"]) for r in refs},
                         {("govbiz-grafana-admin", "admin-user"), ("govbiz-grafana-admin", "admin-password")})
        self.assertIn(self.dashboard["metadata"]["name"], [v.get("configMap", {}).get("name")
                                                           for v in pod["spec"]["volumes"]])
        monitoring = {o["kind"]: o for o in prometheus_chart.render()}
        server = monitoring["Deployment"]["spec"]["template"]["spec"]
        self.assertEqual(pod["spec"]["nodeSelector"], server["nodeSelector"])
        prom = monitoring["Service"]
        dest, = self.policy["spec"]["egress"][0]["to"]
        self.assertEqual(dest, {"podSelector": {"matchLabels": prom["spec"]["selector"]}})
        source, = yaml.safe_load(self.config["data"]["datasources.yaml"])["datasources"]
        self.assertEqual(source["url"], "http://%s.%s.svc:%s" % (
            prom["metadata"]["name"], prom["metadata"]["namespace"], prom["spec"]["ports"][0]["port"]))
        dashboard = json.loads(self.dashboard["data"]["canary.json"])
        for panel in dashboard["panels"]:
            if panel["type"] == "timeseries":
                self.assertEqual(panel["datasource"]["uid"], source["uid"])
                self.assertIn("by (revision)", panel["targets"][0]["expr"])
