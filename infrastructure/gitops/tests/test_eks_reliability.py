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
            bootstrap.check_reliability_prerequisites(ACCOUNT)

    def test_old_core_deployment_cannot_be_adopted(self):
        with patch.object(bootstrap, "kube", return_value="deployment/core-service"), self.assertRaises(ValueError):
            bootstrap.check_reliability_prerequisites(ACCOUNT)

    def test_old_ai_deployment_blocks_dual_ownership(self):
        with patch.object(bootstrap, "kube", side_effect=["", "deployment/ai-service"]), self.assertRaisesRegex(
            ValueError, "ai-service"
        ):
            bootstrap.check_reliability_prerequisites(ACCOUNT)

    def test_rollouts_registration_waits_for_both_sources_crds_and_controller(self):
        rows = bootstrap.registration_names(["govbiz-argo-rollouts"])
        for states in ([None, None], ["registered", None], ["registered", "registered"]):
            with (self.subTest(states=states), patch.object(bootstrap, "registration_state", side_effect=states),
                  patch.object(bootstrap, "kube", return_value="") as kube,
                  patch.object(bootstrap, "check_source"), patch.object(bootstrap, "create_once") as create,
                  patch.object(bootstrap, "create_registrations") as register,
                  patch.object(bootstrap, "publish_eks_source", return_value="approved") as publish,
                  patch.object(bootstrap, "ready", return_value=True) as ready):
                bootstrap.install_rollouts("ours", "sha")
                create.assert_not_called()  # Argo CD already owns the shared namespace.
                self.assertEqual(publish.call_args.args[-2:], (bootstrap.ROLLOUTS_BRANCH, bootstrap.ROLLOUTS_PATH))
                ready.assert_called_once_with(rows, ["2.40.5", "approved"])
                if states[1] is None:
                    register.assert_called_once_with("rollouts", rows, "ours")
                else:
                    register.assert_not_called()
                wait, controller = kube.call_args_list[-2:]
                self.assertEqual(wait.args[:2], ("wait", "--for=condition=Established"))
                self.assertEqual(len(bootstrap.ROLLOUTS_CRDS), 5)
                self.assertEqual(wait.args[2:-1], bootstrap.ROLLOUTS_CRDS)
                self.assertEqual(controller.args[:5], ("-n", "govbiz-gitops", "rollout", "status", "deployment/argo-rollouts"))

    def test_unmanaged_rollouts_resources_block_publication(self):
        for conflict in ("deployment/argo-rollouts", "clusterrole/argo-rollouts", "crd/rollouts.argoproj.io"):
            with (self.subTest(conflict=conflict), patch.object(bootstrap, "registration_state", return_value=None),
                  patch.object(bootstrap, "kube", side_effect=lambda *args: conflict if conflict in args else ""),
                  patch.object(bootstrap, "publish_eks_source") as publish,
                  patch.object(bootstrap, "create_registrations") as register,
                  self.assertRaisesRegex(ValueError, "Unmanaged Argo Rollouts")):
                bootstrap.install_rollouts("ours", "sha")
            publish.assert_not_called()
            register.assert_not_called()

    def test_rollouts_sync_failure_blocks_release(self):
        with (patch.object(bootstrap, "install_argocd"), patch.object(bootstrap, "create_once"),
              patch.object(bootstrap, "sync_foundation"), patch.object(bootstrap, "sync_release_rbac"),
              patch.object(bootstrap, "check_source"), patch.object(bootstrap, "start_bootstrap") as start,
              patch.object(bootstrap, "install_rollouts", side_effect=TimeoutError),
              patch.object(bootstrap, "register_services") as register, self.assertRaises(TimeoutError)):
            bootstrap.install({"apps": [], "secrets": []}, "ours", "sha", "account")
        start.assert_not_called()
        register.assert_not_called()

    def test_prometheus_registration_waits_for_both_sources_and_resumes(self):
        rows = bootstrap.registration_names(["govbiz-prometheus"])
        for state in (None, "registered"):
            with (patch.object(bootstrap, "registration_state", return_value=state),
                  patch.object(bootstrap, "kube", side_effect=lambda *args: json.dumps({
                      "metadata": {"labels": {"govbiz.io/bootstrap": "ours"}}
                  }) if args[-1] == "json" else "") as kube,
                  patch.object(bootstrap, "check_source"),
                  patch.object(bootstrap, "publish_eks_source", return_value="approved") as publish,
                  patch.object(bootstrap, "create_registrations") as register,
                  patch.object(bootstrap, "wait_for", side_effect=lambda check, _: self.assertTrue(check())),
                  patch.object(bootstrap, "ready", return_value=True) as ready):
                bootstrap.install_prometheus("ours", "sha")
                self.assertEqual(publish.call_args.args[-2:], (bootstrap.PROMETHEUS_BRANCH, bootstrap.PROMETHEUS_PATH))
                ready.assert_called_once_with(rows, [bootstrap.PROMETHEUS_BRANCH.rsplit("/", 1)[1], "approved"])
                if state:
                    register.assert_not_called()
                    kube.assert_not_called()
                else:
                    register.assert_called_once_with("prometheus", rows, "ours")
                    self.assertTrue(all(c.args[2] == "get" for c in kube.call_args_list))
                    self.assertEqual({c.args[3].split("/")[0]: c.args[1] for c in kube.call_args_list}, {
                        "role": bootstrap.MSA, "rolebinding": bootstrap.MSA,
                        **dict.fromkeys(("service", "serviceaccount", "deployment", "configmap", "networkpolicy"),
                                        bootstrap.OBS)})

    def test_prometheus_registration_rejects_conflicts_before_publication(self):
        for resource in ("service", "serviceaccount", "role", "rolebinding", "deployment", "configmap", "networkpolicy"):
            with (patch.object(bootstrap, "registration_state", return_value=None),
                  patch.object(bootstrap, "kube", side_effect=lambda *args: json.dumps({"metadata": {}})
                               if args[3].startswith(resource + "/") else ""),
                  patch.object(bootstrap, "check_source"),
                  patch.object(bootstrap, "publish_eks_source") as publish,
                  self.assertRaisesRegex(ValueError, "Unmanaged Prometheus")):
                bootstrap.install_prometheus("ours", "sha")
            publish.assert_not_called()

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
