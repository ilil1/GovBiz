"""EKS-only boundaries for Core quality gates and MySQL recovery."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "infrastructure/eks/scripts"))
import bootstrap
import restore_mysql

ACCOUNT = "123456789012"
STOP = "abababab-3333-4444-5555-aaaaaaaaaaaa:94"


class EksReliability(unittest.TestCase):
    def test_archive_isolation_and_rotation(self):
        objects = list(bootstrap.archive_objects(ACCOUNT))
        crons = {o["metadata"]["name"]: o["spec"] for o in objects if o["kind"] == "CronJob"}
        self.assertEqual(len(crons), 3)
        for service in ("core", "catalog", "ops"):
            name = service + "-mysql-archive"
            spec = crons[name]
            self.assertEqual(spec["concurrencyPolicy"], "Forbid")
            pod = spec["jobTemplate"]["spec"]["template"]["spec"]
            dump, = pod["initContainers"]
            upload, = pod["containers"]
            self.assertNotIn("MYSQL_ROOT_PASSWORD", str(upload))
            self.assertNotIn("--delete", str(upload))
            self.assertIn("/mysql/" + service, str(upload))
            env = {item["name"]: item for item in dump["env"]}
            self.assertEqual(env["MYSQL_ROOT_PASSWORD"]["valueFrom"]["secretKeyRef"]["name"], service + "-mysql-runtime")
            self.assertEqual(env["MYSQL_HOST"]["value"], service + "-mysql")
            self.assertEqual(pod["volumes"][0]["persistentVolumeClaim"]["claimName"], name)
            for environment in ("local", "eks"):
                path = ROOT / "infrastructure/gitops/charts/govbiz-mysql/environments" / environment
                args = yaml.safe_load((path / (service + "-mysql/values.yaml")).read_text())["container"]["args"]
                self.assertEqual("--gtid-mode=ON" in args, environment == "eks")

    def test_restore_never_writes_a_live_claim_or_service(self):
        name = "restore-abcdef000123"
        rows = list(restore_mysql.resources(ACCOUNT, "core", "2026-01-23", STOP, name))
        self.assertEqual([r["kind"] for r in rows], ["Secret", "PersistentVolumeClaim", "Service", "Pod", "Job"])
        self.assertTrue(all(r["metadata"]["name"] == name for r in rows))
        service, db, job = rows[2:]
        self.assertEqual(service["spec"]["selector"], db["metadata"]["labels"])
        self.assertEqual(db["spec"]["volumes"][0]["persistentVolumeClaim"]["claimName"], name)
        pod = job["spec"]["template"]["spec"]
        self.assertEqual(pod["serviceAccountName"], "mysql-restore")
        self.assertNotIn("core-mysql-runtime", str(job))
        env = {e["name"]: e.get("value") for e in pod["containers"][0]["env"]}
        self.assertEqual((env["MYSQL_HOST"], env["STOP_AFTER"]), (name, STOP))
        for invalid, target in [(STOP, "core-mysql"), ("", name), ("latest", name)]:
            with self.assertRaises(ValueError):
                list(restore_mysql.resources(ACCOUNT, "core", "2026-01-23", invalid, target))

    def test_missing_reader_blocks_install_before_cluster_changes(self):
        with (patch.object(bootstrap, "kube", return_value=""),
              patch.object(bootstrap, "command", side_effect=[
                  "", '{"addon":{"status":"ACTIVE"}}', '{"associations":[{}]}', '{"associations":[]}'
              ]), self.assertRaisesRegex(ValueError, "mysql-restore")):
            bootstrap.install_rollouts("test", ACCOUNT)

    def test_old_core_deployment_cannot_be_adopted(self):
        with patch.object(bootstrap, "kube", return_value="deployment/core-service"), self.assertRaises(ValueError):
            bootstrap.install_rollouts("test", ACCOUNT)

    def test_old_ai_deployment_blocks_dual_ownership(self):
        with patch.object(bootstrap, "kube", side_effect=["", "deployment/ai-service"]), self.assertRaisesRegex(
            ValueError, "ai-service"
        ):
            bootstrap.install_rollouts("test", ACCOUNT)

    def test_prometheus_update_is_owned_and_idempotent(self):
        old = {"name": "config", "configMap": {"name": "core-prometheus"}}
        live = {"metadata": {"uid": "uid", "resourceVersion": "7", "labels": {"govbiz.io/bootstrap": "ours"}},
                "spec": {"template": {"spec": {"volumes": [old]}}}}
        with (patch.object(bootstrap, "create_once") as create,
              patch.object(bootstrap, "needs_creation", return_value=False),
              patch.object(bootstrap, "kube", return_value=json.dumps(live)) as kube):
            bootstrap.install_quality("ours")
            config, = [c.args[0] for c in create.call_args_list if c.args[0]["kind"] == "ConfigMap"]
            jobs = yaml.safe_load(config["data"]["prometheus.yml"])["scrape_configs"]
            self.assertEqual({j["job_name"] for j in jobs}, {"core", "ai"})
            for job in jobs:
                name = job["job_name"]
                self.assertEqual(job["metrics_path"], f"/internal/{name}-metrics")
                self.assertEqual(job["relabel_configs"][0]["regex"], f"{name}-service;http;true")
                self.assertEqual(job["metric_relabel_configs"][0]["regex"], f"govbiz_{name}_(errors|slow)_total")
            update, = [json.loads(c.args[-1]) for c in kube.call_args_list if "patch" in c.args]
            self.assertEqual(update["metadata"], {"uid": "uid", "resourceVersion": "7"})
            live["spec"] = update["spec"]
            self.assertEqual(live["spec"]["template"]["spec"]["volumes"][0]["configMap"]["name"],
                             config["metadata"]["name"])
            kube.reset_mock()
            kube.return_value = json.dumps(live)
            bootstrap.install_quality("ours")
            self.assertFalse(any("patch" in c.args for c in kube.call_args_list))
            with self.assertRaisesRegex(ValueError, "ownership"):
                bootstrap.install_quality("other")

    def test_analysis_uses_only_candidate_and_fails_closed(self):
        for service in ("core-service", "ai-service"):
            with self.subTest(service=service):
                self.check_analysis(service)

    def check_analysis(self, service):
        rows = bootstrap.gitops.build(ROOT / bootstrap.gitops.EKS_OVERLAYS / service)
        objects = {r["kind"]: r for r in rows}
        self.assertNotIn("Deployment", objects)
        self.assertEqual(objects["HorizontalPodAutoscaler"]["spec"]["scaleTargetRef"]["kind"], "Rollout")
        self.assertIn({"name": "GOVBIZ_CANARY_METRICS", "value": "true"},
                      objects["Rollout"]["spec"]["template"]["spec"]["containers"][0]["env"])
        metric, = objects["AnalysisTemplate"]["spec"]["metrics"]
        self.assertIn("result[0] <= 0.05", metric["successCondition"])
        self.assertIn("result[0] < 0", metric["failureCondition"])
        query = metric["provider"]["prometheus"]["query"]
        self.assertIn('job="' + service.removesuffix("-service") + '"', query)
        self.assertIn("or vector(-1)", query)
        self.assertIn(">= 20", query)
        self.assertGreaterEqual(query.count('revision="{{args.hash}}"'), 3)

    def test_degraded_canary_must_be_the_current_completed_operation(self):
        g = bootstrap.gitops
        app = {"status": {"operationState": {"phase": "Succeeded", "syncResult": {"revision": "new"}},
                          "health": {"status": "Degraded"}, "sync": {"revision": "new"}}}
        row = {"status": {"phase": "Degraded", "abort": False}}
        with (patch.object(g, "read_application", return_value=app), patch.object(g, "check_application"),
              patch.object(g, "kube", return_value=row)):
            self.assertFalse(g.failed_revision("core-service", "new", timed_out=False))
            row["status"]["abort"] = True
            self.assertTrue(g.failed_revision("core-service", "new", timed_out=False))
            self.assertFalse(g.failed_revision("core-service", "old", timed_out=False))
            self.assertTrue(g.failed_revision("ai-service", "new", timed_out=False))
            self.assertFalse(g.failed_revision("ai-service", "old", timed_out=False))
            self.assertFalse(g.failed_revision("catalog-service", "new", timed_out=False))
            app["operation"] = {"sync": {}}
            self.assertFalse(g.failed_revision("core-service", "new", timed_out=False))
