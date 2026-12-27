"""Contracts for the AI drill, independent from Docker, AWS and OpenAI."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.parse import unquote

import yaml

from observability_placement import assert_observability_preferred

ROOT = Path(__file__).resolve().parents[3]
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from infrastructure.gitops.scripts.smoke.core_canary import ai_lab, lab


class AiCanaryTests(unittest.TestCase):
    def test_ai_drill_uses_the_eks_prometheus_chart_with_a_short_scrape_interval(self):
        resources = []
        kube = Mock(return_value=json.dumps({"items": [{
            "ports": [{"name": "https", "port": 6443}], "endpoints": [{"addresses": ["172.18.0.2"]}]
        }]}))

        def capture(obj, ns="govbiz-msa"):
            self.assertEqual(ns, obj["metadata"].get("namespace", "govbiz-msa"))
            resources.append(obj)

        ai_lab.setup(capture, kube)
        server, = [r["spec"]["template"]["spec"] for r in resources if r["kind"] == "Deployment"]
        assert_observability_preferred(self, server)
        policy, = [r["spec"] for r in resources if r["kind"] == "NetworkPolicy"]
        api, = [rule for rule in policy["egress"] if "ipBlock" in rule["to"][0]]
        self.assertEqual(api, {"to": [{"ipBlock": {"cidr": "172.18.0.2/32"}}],
                               "ports": [{"protocol": "TCP", "port": 6443}]})
        config, = [r for r in resources if r["kind"] == "ConfigMap" and "prometheus.yml" in r["data"]]
        metrics = yaml.safe_load(config["data"]["prometheus.yml"])
        self.assertEqual(metrics["global"], {"scrape_interval": "2s", "scrape_timeout": "1s"})
        self.assertCountEqual([j["job_name"] for j in metrics["scrape_configs"]], ["ai", "core"])
        kube.assert_called_with("rollout", "status", "deployment/govbiz-prometheus", "--timeout=300s",
                                ns="govbiz-observability")

    def test_candidate_runs_service_and_production_analysis(self):
        eks = ROOT / "infrastructure/gitops/applications/overlays/eks/ai-service"
        for case in ("baseline", "error", "slow", "good"):
            service, preview, analysis, rollout = ai_lab.manifests(case, "local:trial")
            self.assertEqual(analysis, yaml.safe_load((eks / "analysis.yaml").read_text()))
            self.assertEqual(service["metadata"]["name"], "ai-service")
            self.assertEqual(preview["spec"]["selector"], rollout["spec"]["selector"]["matchLabels"])
            strategy = rollout["spec"]["strategy"]["canary"]
            self.assertEqual(strategy["canaryService"], preview["metadata"]["name"])
            self.assertEqual(strategy["steps"][2]["analysis"], {
                "templates": [{"templateName": "ai-service"}],
                "args": [{"name": "hash", "valueFrom": {"podTemplateHashValue": "Latest"}}]})
            pod = rollout["spec"]["template"]["spec"]
            ai, = pod["containers"]
            self.assertEqual(ai["imagePullPolicy"], "Never")
            self.assertIn("ai_server:app", ai["command"])
            self.assertNotIn("secret", json.dumps(pod).lower())
            env = {e["name"]: e["value"] for e in ai["env"]}
            self.assertEqual(env["LAB_CASE"], case)
            self.assertEqual(env["GOVBIZ_CANARY_METRICS"], "true")
            self.assertEqual(env["OPENAI_BASE_URL"], "http://127.0.0.1:1/v1")
            self.assertEqual(env["LANGFUSE_ENABLED"], "false")

    def test_collect_only_the_matching_pod_hash(self):
        values = {"govbiz_ai_requests_total": 30, "govbiz_ai_errors_total": 0, "govbiz_ai_slow_total": 30,
                  "govbiz_ai_duration_seconds_total": 781.125}
        rows = [{"metric": {"__name__": k}, "value": [1, str(v)]} for k, v in values.items()]
        kube = Mock(return_value=json.dumps({"data": {"result": rows}}))
        self.assertEqual(ai_lab.counters(kube, "hash42"), values)
        self.assertIn("/namespaces/govbiz-observability/services/core-prometheus:", kube.call_args.args[-1])
        self.assertIn('job="ai",revision="hash42"', unquote(kube.call_args.args[-1]))
        for missing in ([], rows[:3], rows + rows, rows[:3] + rows[:1]):
            kube.return_value = json.dumps({"data": {"result": missing}})
            self.assertEqual(ai_lab.counters(kube, "hash42"), {})

    def test_ai_abort_must_match_failed_revision(self):
        status = {"health": {"status": "Degraded"}, "sync": {"revision": "new"},
                  "operationState": {"phase": "Succeeded", "syncResult": {"revision": "new"}}}
        row = {"phase": "Degraded", "abort": False}
        with (patch.multiple(lab, AI_MODE=True, SERVICE="ai-service"),
              patch.object(lab, "app", return_value={"status": status, "spec": {"source": {"repoURL": lab.URL}}}),
              patch.object(lab, "rollout", return_value=row)):
            self.assertFalse(lab.check_failed("ai-service", "new", timed_out=False))
            row["abort"] = True
            self.assertTrue(lab.check_failed("ai-service", "new", timed_out=False))
            self.assertFalse(lab.check_failed("ai-service", "old", timed_out=False))
            self.assertFalse(lab.check_failed("core-service", "new", timed_out=False))

    def test_ai_cannot_use_an_existing_cluster_context(self):
        with (patch.multiple(lab, AI_MODE=True, IMAGE="govbiz-proof-test:ai"),
              patch.dict(os.environ, LAB_NAME="govbiz-proof-test", KUBECONFIG=str(lab.WORK / "kubeconfig")),
              patch.object(lab, "run", return_value="kind-personal"),
              patch.object(lab, "kube") as kube, self.assertRaises(RuntimeError)):
            lab.isolated()
        kube.assert_not_called()

    def test_workflow_uses_dedicated_matrix_and_read_only_token(self):
        directory = ROOT / ".github/workflows"
        workflow = yaml.load((directory / "ai-canary.yml").read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        job = workflow["jobs"]["ai-canary"]
        self.assertEqual(job["with"]["ai"], "true")
        self.assertNotIn("secrets", job)
        shared = yaml.safe_load((ROOT / job["uses"]).read_text())
        self.assertIn('["ai-canary"]', shared["jobs"]["kind-canary"]["strategy"]["matrix"]["mode"])
        for path in ("backend/ai-service/app/**", "backend/ai-service/tests/test_canary_metrics.py",
                     "packages/govbiz-ai-runtime/**",
                     "infrastructure/gitops/applications/overlays/eks/ai-service/**",
                     "infrastructure/gitops/tests/observability_placement.py",
                     "infrastructure/gitops/official-charts/prometheus/**"):
            self.assertIn(path, workflow["on"]["pull_request"]["paths"])
