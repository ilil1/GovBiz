"""Check the exact Prometheus sources used by Argo CD without AWS access."""
from pathlib import Path
import subprocess
import unittest

import yaml

from infrastructure.gitops.scripts.helm import prometheus_chart
from infrastructure.gitops.scripts.release.platform_release import PROMETHEUS_BRANCH, PROMETHEUS_PATH

ROOT = Path(__file__).resolve().parents[1]
NAME = "govbiz-prometheus"
NS = "govbiz-msa"


class PrometheusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = prometheus_chart.render()
        cls.project, cls.app = yaml.safe_load_all(subprocess.check_output(
            ["kubectl", "kustomize", ROOT / "argocd/applications/eks/platform/prometheus"]))
        cls.objects = {row["kind"]: row for row in cls.rows}

    def test_official_chart_and_restricted_project(self):
        spec = self.app["spec"]
        chart, git = spec["sources"]
        lock = yaml.safe_load((prometheus_chart.CHART / "chart.lock.yaml").read_text())
        self.assertEqual(lock["repository"], "https://prometheus-community.github.io/helm-charts")
        self.assertEqual(chart, {"repoURL": lock["repository"], "chart": "prometheus",
                                 "targetRevision": lock["version"], "helm": {"releaseName": NAME,
                                 "valueFiles": [f"$values/{PROMETHEUS_PATH}/eks/values.yaml"]}})
        self.assertEqual(git, {"repoURL": "https://github.com/ilil1/GovBiz.git", "ref": "values",
                               "targetRevision": PROMETHEUS_BRANCH, "path": PROMETHEUS_PATH + "/eks",
                               "kustomize": {}})
        self.assertEqual(PROMETHEUS_BRANCH, "deploy/eks/prometheus/" + lock["version"])
        self.assertEqual(spec["syncPolicy"]["automated"], {"enabled": True, "prune": False, "selfHeal": False})
        self.assertEqual(spec["syncPolicy"]["retry"]["limit"], 5)
        self.assertIn("FailOnSharedResource=true", spec["syncPolicy"]["syncOptions"])
        project = self.project["spec"]
        self.assertEqual(self.project["metadata"]["name"], spec["project"])
        self.assertEqual(project["destinations"], [spec["destination"]])
        self.assertEqual(project["clusterResourceWhitelist"], [])
        self.assertCountEqual(project["namespaceResourceWhitelist"], [
            {"group": row["apiVersion"].rpartition("/")[0], "kind": row["kind"]} for row in self.rows])
        self.assertCountEqual([row["kind"] for row in self.rows],
                              ["Role", "RoleBinding", "ServiceAccount", "ConfigMap", "Deployment", "Service"])
        for row in self.rows:
            self.assertEqual(row["metadata"]["namespace"], NS)
            expected = NAME if row["kind"] in ("ConfigMap", "Deployment") else "core-prometheus"
            self.assertEqual(row["metadata"]["name"], expected)

    def test_discovery_precedes_server_and_service_switch(self):
        self.assertEqual(self.objects["Role"]["rules"], [
            {"apiGroups": [""], "resources": ["pods"], "verbs": ["list", "watch", "get"]}])
        binding = self.objects["RoleBinding"]
        self.assertEqual(binding["roleRef"], {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role",
                                             "name": "core-prometheus"})
        self.assertEqual(binding["subjects"], [{"kind": "ServiceAccount", "name": "core-prometheus", "namespace": NS}])
        for kind in ("Role", "RoleBinding", "ServiceAccount", "Service"):
            wave = self.objects[kind]["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]
            self.assertEqual(wave, "1" if kind == "Service" else "-1")
        server = self.objects["Deployment"]["spec"]
        self.assertEqual(server["replicas"], 1)
        self.assertEqual(server["strategy"]["type"], "RollingUpdate")
        pod = server["template"]["spec"]
        self.assertEqual(pod["serviceAccountName"], "core-prometheus")
        container, = pod["containers"]
        self.assertEqual(container["image"], "prom/prometheus:v3.5.0")
        self.assertIn("--storage.tsdb.retention.time=6h", container["args"])
        self.assertIn("--enable-feature=auto-reload-config", container["args"])
        self.assertNotIn("--web.enable-lifecycle", container["args"])
        self.assertEqual(container["readinessProbe"]["httpGet"]["path"], "/-/ready")
        self.assertEqual([v["emptyDir"] for v in pod["volumes"] if "emptyDir" in v], [{"sizeLimit": "1Gi"}])
        service = self.objects["Service"]["spec"]
        self.assertEqual(service["ports"], [{"port": 9090}])
        self.assertEqual(service["selector"], {"app": server["template"]["metadata"]["labels"]["app"]})
        self.assertNotEqual(service["selector"], {"app": "core-prometheus"})

    def test_only_ready_core_and_ai_with_rollout_revision(self):
        config = yaml.safe_load(self.objects["ConfigMap"]["data"]["prometheus.yml"])
        self.assertEqual(config["global"], {"scrape_interval": "10s", "scrape_timeout": "5s"})
        self.assertCountEqual([job["job_name"] for job in config["scrape_configs"]], ["core", "ai"])
        for job in config["scrape_configs"]:
            name = job["job_name"]
            self.assertEqual(job["metrics_path"], f"/internal/{name}-metrics")
            self.assertEqual(job["kubernetes_sd_configs"], [{"role": "pod", "namespaces": {"names": [NS]},
                "selectors": [{"role": "pod", "label": f"app.kubernetes.io/name={name}-service"}]}])
            keep, revision = job["relabel_configs"]
            self.assertEqual(keep["regex"], f"{name}-service;http;true")
            self.assertEqual(keep["action"], "keep")
            self.assertEqual(revision, {"source_labels": ["__meta_kubernetes_pod_label_rollouts_pod_template_hash"],
                                        "target_label": "revision"})
            self.assertEqual(job["metric_relabel_configs"], [{"source_labels": ["__name__"],
                "regex": f"govbiz_{name}_(errors|slow)_total", "target_label": "signal", "replacement": "$1"}])
            analysis = ROOT / "applications/overlays/eks" / (name + "-service") / "analysis.yaml"
            metric, = yaml.safe_load(analysis.read_text())["spec"]["metrics"]
            self.assertEqual(metric["provider"]["prometheus"]["address"], "http://core-prometheus.govbiz-msa.svc:9090")
