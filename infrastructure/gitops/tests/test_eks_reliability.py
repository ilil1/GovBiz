"""EKS-only boundaries for Core quality gates and MySQL recovery."""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "infrastructure/eks/scripts"))
import bootstrap
import restore_mysql
from infrastructure.gitops.scripts.release.app_manifests import build

ACCOUNT = "123456789012"
STOP = "abababab-3333-4444-5555-aaaaaaaaaaaa:94"
ARCHIVE = ROOT / "infrastructure/gitops/reliability/overlays/eks"


class ArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rendered = build(ARCHIVE)

    def test_archive_isolation_and_rotation(self):
        objects = self.rendered
        self.assertEqual(len(objects), 9)
        self.assertEqual({o["metadata"]["namespace"] for o in objects}, {"govbiz-msa"})
        self.assertEqual({o["metadata"]["name"] for o in objects if o["kind"] == "ServiceAccount"},
                         {"mysql-archive", "mysql-restore"})
        script, = (o for o in objects if o["kind"] == "ConfigMap")
        self.assertTrue(script["immutable"])
        self.assertIn("deletions.py", script["data"])
        self.assertEqual(script["data"], {file: (ARCHIVE / file).read_text() for file in ("mysql.py", "deletions.py")})
        self.assertEqual(script["metadata"]["annotations"]["argocd.argoproj.io/compare-options"], "IgnoreExtraneous")
        claims = {o["metadata"]["name"]: o for o in objects if o["kind"] == "PersistentVolumeClaim"}
        crons = {o["metadata"]["name"]: o["spec"] for o in objects if o["kind"] == "CronJob"}
        self.assertEqual(len(crons), 3)
        for service, minute in (("core", 0), ("catalog", 3), ("ops", 6)):
            name = service + "-mysql-archive"
            self.assertEqual(claims[name]["spec"], {"storageClassName": "govbiz-ebs-gp3",
                             "accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "50Gi"}}})
            self.assertEqual(claims[name]["metadata"]["annotations"]["argocd.argoproj.io/sync-options"],
                             "Prune=false,Delete=false")
            spec = crons[name]
            self.assertEqual(spec["schedule"], f"{minute}-59/10 * * * *")
            self.assertEqual(spec["timeZone"], "Etc/UTC")
            self.assertEqual(spec["concurrencyPolicy"], "Forbid")
            pod = spec["jobTemplate"]["spec"]["template"]["spec"]
            self.assertEqual(pod["serviceAccountName"], "mysql-archive")
            self.assertFalse(pod["automountServiceAccountToken"])
            dump, = pod["initContainers"]
            upload, = pod["containers"]
            self.assertNotIn("MYSQL_ROOT_PASSWORD", str(upload))
            self.assertNotIn("--delete", str(upload))
            self.check_upload(upload, service)
            env = {item["name"]: item for item in dump["env"]}
            self.assertEqual(env["MYSQL_ROOT_PASSWORD"]["valueFrom"]["secretKeyRef"],
                             {"name": service + "-mysql-runtime", "key": "MYSQL_ROOT_PASSWORD"})
            self.assertEqual(env["MYSQL_HOST"]["value"], service + "-mysql")
            self.assertEqual(env["SCHEMA"]["value"], "govbiz_" + service)
            volumes = {v["name"]: v for v in pod["volumes"]}
            self.assertEqual(volumes["archive"]["persistentVolumeClaim"]["claimName"], name)
            self.assertEqual(volumes["scripts"]["configMap"]["name"], script["metadata"]["name"])
            for environment in ("local", "eks"):
                path = ROOT / "infrastructure/gitops/charts/govbiz-mysql/environments" / environment
                args = yaml.safe_load((path / (service + "-mysql/values.yaml")).read_text())["container"]["args"]
                self.assertEqual("--gtid-mode=ON" in args, environment == "eks")

    def check_upload(self, upload, service):
        # Run the rendered shell against a disposable archive and a local AWS CLI stub.
        with tempfile.TemporaryDirectory() as tmp:
            day = Path(tmp) / "2026-01-23"
            (day / "full").mkdir(parents=True)
            (day / "full/@.done.json").touch()
            cli = Path(tmp) / "aws"
            cli.write_text("""#!/bin/sh
if [ "$1 $2" = "sts get-caller-identity" ]; then
  test -n "$ACCOUNT" || exit 1
  echo "$ACCOUNT"
else
  echo "$@"
fi
""")
            cli.chmod(0o755)
            env = {x["name"]: x["value"] for x in upload["env"]}
            env["PATH"] = tmp + os.pathsep + "/usr/bin:/bin"
            args = [*upload["command"], upload["args"][0].replace("/archive/", tmp + "/")]
            for value in ("", "invalid"):
                run = subprocess.run(args, env=dict(env, ACCOUNT=value), capture_output=True, text=True)
                self.assertNotEqual(run.returncode, 0)
                self.assertEqual(run.stdout, "")
                self.assertFalse((day / "uploaded").exists())
            sync, marker = subprocess.check_output(args, env=dict(env, ACCOUNT=ACCOUNT), text=True).splitlines()
            dest = f"s3://govbiz-eks-mysql-{ACCOUNT}-ap-southeast-2/mysql/{service}/2026-01-23"
            self.assertIn(f"s3 sync {day} {dest} --exclude uploaded --sse AES256", sync)
            self.assertIn(f"s3 cp {day}/uploaded {dest}/uploaded --sse AES256", marker)

    def test_script_change_repoints_all_crons_without_renaming_pvcs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "reliability"
            shutil.copytree(ARCHIVE.parents[1], root)
            overlay = root / "overlays/eks"
            before = self.rendered
            with (overlay / "mysql.py").open("a") as stream:
                stream.write("\n# new archive version\n")
            after = build(overlay)

            def script_name(rows):
                return next(o["metadata"]["name"] for o in rows if o["kind"] == "ConfigMap")

            self.assertNotEqual(script_name(before), script_name(after))
            self.assertEqual([r for r in before if r["kind"] == "PersistentVolumeClaim"],
                             [r for r in after if r["kind"] == "PersistentVolumeClaim"])
            for cron in (r for r in after if r["kind"] == "CronJob"):
                volumes = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]["volumes"]
                self.assertIn({"name": "scripts", "configMap": {"name": script_name(after)}}, volumes)

    def test_registration_rejects_conflicting_ownership_and_storage_before_publication(self):
        for kind in ("CronJob", "ServiceAccount", "ConfigMap", "PersistentVolumeClaim"):
            row = next(r for r in self.rendered if r["kind"] == kind)
            for owner in (None, "someone-else", "other-app", "deleting", "ours"):
                if owner == "ours" and kind != "PersistentVolumeClaim":
                    continue
                live = deepcopy(row)
                if owner == "other-app":
                    live["metadata"]["annotations"] = {"argocd.argoproj.io/tracking-id": "other:whatever"}
                elif owner is not None:
                    live["metadata"]["labels"] = {"govbiz.io/bootstrap": owner}
                if owner == "deleting":
                    live["metadata"].update(deletionTimestamp="today", labels={"govbiz.io/bootstrap": "ours"})
                if owner == "ours":
                    live["spec"]["storageClassName"] = "other"

                def get(*args):
                    return json.dumps(live) if kind.lower() + "/" + row["metadata"]["name"] in args else ""

                with (self.subTest(kind=kind, owner=owner), patch.object(bootstrap, "kube", side_effect=get),
                      patch.object(bootstrap.gitops, "build", return_value=self.rendered),
                      patch.object(bootstrap, "registration_state", return_value=None),
                      patch.object(bootstrap, "check_source"), patch.object(bootstrap, "publish_eks_source") as publish,
                      patch.object(bootstrap, "create_registrations") as register, self.assertRaises(ValueError)):
                    bootstrap.sync_archive("ours", "sha")
                publish.assert_not_called()
                register.assert_not_called()

    def test_archive_registration_handles_initial_install_same_owner_and_retry(self):
        resources = self.rendered
        for states in ([None, None], ["registered", None], ["registered", "registered"]):
            synced = False

            def get(*args):
                self.assertEqual(args[2], "get")
                item = deepcopy(next(r for r in resources if r["kind"].lower() + "/" + r["metadata"]["name"] == args[3]))
                meta = item["metadata"]
                if synced or states[1]:
                    group = "batch" if item["kind"] == "CronJob" else ""
                    meta["annotations"] = {"argocd.argoproj.io/tracking-id":
                        f'govbiz-mysql-backup:{group}/{item["kind"]}:govbiz-msa/{meta["name"]}'}
                elif states[0] and item["kind"] != "ConfigMap":
                    meta["labels"] = {"govbiz.io/bootstrap": "ours"}
                else:
                    return ""
                return json.dumps(item)

            def ready(rows, revision):
                nonlocal synced
                self.assertEqual(revision, "approved")
                self.assertEqual(rows, bootstrap.registration_names(["govbiz-mysql-backup"]))
                synced = True
                return True

            with (self.subTest(states=states), patch.object(bootstrap, "registration_state", side_effect=states),
                  patch.object(bootstrap, "kube", side_effect=get), patch.object(bootstrap, "check_source"),
                  patch.object(bootstrap, "publish_eks_source", return_value="approved") as publish,
                  patch.object(bootstrap, "create_registrations") as register, patch.object(bootstrap, "ready", ready)):
                bootstrap.sync_archive("ours", "sha")
                self.assertTrue(synced)
                self.assertEqual(publish.call_args.args[-2:], ("deploy/eks/mysql-backup", "infrastructure/gitops/reliability"))
                if states[1]:
                    register.assert_not_called()
                else:
                    register.assert_called_once_with("mysql-backup", bootstrap.registration_names(["govbiz-mysql-backup"]), "ours")

    def test_restore_stops_before_allocating_storage_if_script_is_missing_or_changed(self):
        script = deepcopy(next(row for row in self.rendered if row["kind"] == "ConfigMap"))
        name = script["metadata"]["name"]
        script["metadata"]["annotations"]["argocd.argoproj.io/tracking-id"] = (
            f"govbiz-mysql-backup:/ConfigMap:govbiz-msa/{name}")
        unowned = json.dumps(next(row for row in self.rendered if row["kind"] == "ConfigMap"))
        script["data"]["mysql.py"] = "changed"
        args = ["restore_mysql.py", ACCOUNT, "core", "2026-01-23", STOP]
        for response in ("", unowned, json.dumps(script)):
            with (self.subTest(missing=not response, unowned=response == unowned), patch.object(sys, "argv", args),
                  patch.object(bootstrap.gitops, "build", return_value=self.rendered),
                  patch.object(restore_mysql, "configure_cluster"),
                  patch.object(bootstrap, "kube", side_effect=[response]) as kube,
                  self.assertRaisesRegex(ValueError, "script|ConfigMap|configmap")):
                restore_mysql.main()
            self.assertEqual(kube.call_count, 1)
            self.assertEqual(kube.call_args.args[:4], ("-n", "govbiz-msa", "get", "configmap/" + name))


class EksReliability(unittest.TestCase):
    def test_archive_requires_the_same_account_and_separate_upload_and_restore_roles(self):
        def identity(service):
            return json.dumps({"association": {"namespace": "govbiz-msa", "serviceAccount": service,
                               "roleArn": f"arn:aws:iam::{ACCOUNT}:role/govbiz-eks-{service}"}})
        for role in (identity("mysql-archive"), identity("mysql-restore"),
                     identity("mysql-archive").replace(ACCOUNT, "999999999999")):
            with (self.subTest(role=role), patch.object(bootstrap, "kube", return_value=""),
                  patch.object(bootstrap, "command", side_effect=[
                      "", '{"addon":{"status":"ACTIVE"}}', '{"associations":[{"associationId":"upload"}]}',
                      role, '{"associations":[{"associationId":"download"}]}', identity("mysql-restore")
                  ])):
                if role == identity("mysql-archive"):
                    bootstrap.check_reliability_prerequisites(ACCOUNT)
                else:
                    with self.assertRaises(ValueError):
                        bootstrap.check_reliability_prerequisites(ACCOUNT)

    def test_restore_never_writes_a_live_claim_or_service(self):
        name = "restore-abcdef000123"
        archive = build(ARCHIVE)
        rows = list(restore_mysql.resources(ACCOUNT, "core", "2026-01-23", STOP, name, archive))
        self.assertEqual([r["kind"] for r in rows], ["Secret", "PersistentVolumeClaim", "Service", "Pod", "Job"])
        self.assertTrue(all(r["metadata"]["name"] == name for r in rows))
        service, db, job = rows[2:]
        self.assertEqual(service["spec"]["selector"], db["metadata"]["labels"])
        self.assertEqual(db["spec"]["volumes"][0]["persistentVolumeClaim"]["claimName"], name)
        pod = job["spec"]["template"]["spec"]
        self.assertEqual(pod["serviceAccountName"], "mysql-restore")
        self.assertNotIn("core-mysql-archive", str(job))
        self.assertIn(f"s3://govbiz-eks-mysql-{ACCOUNT}-ap-southeast-2/mysql/core", str(pod["initContainers"]))
        self.assertNotIn("sts get-caller-identity", str(job))
        self.assertEqual(pod["volumes"][0], {"name": "archive", "emptyDir": {"sizeLimit": "50Gi"}})
        self.assertNotIn("core-mysql-runtime", str(job))
        env = {e["name"]: e.get("value") for e in pod["containers"][0]["env"]}
        self.assertEqual((env["MYSQL_HOST"], env["STOP_AFTER"]), (name, STOP))
        for invalid, target in [(STOP, "core-mysql"), ("", name), ("latest", name)]:
            with self.assertRaises(ValueError):
                list(restore_mysql.resources(ACCOUNT, "core", "2026-01-23", invalid, target, archive))

    def test_missing_reader_blocks_install_before_cluster_changes(self):
        with (patch.object(bootstrap, "kube", return_value=""),
              patch.object(bootstrap, "command", side_effect=[
                  "", '{"addon":{"status":"ACTIVE"}}', '{"associations":[{"associationId":"upload"}]}',
                  json.dumps({"association": {"namespace": "govbiz-msa", "serviceAccount": "mysql-archive",
                              "roleArn": f"arn:aws:iam::{ACCOUNT}:role/govbiz-eks-mysql-archive"}}),
                  '{"associations":[]}'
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
        for conflict in ("deployment/argo-rollouts", "clusterrole/argo-rollouts", "crd/rollouts.argoproj.io",
                         "role/argo-rollouts-notifications", "rolebinding/argo-rollouts-notifications"):
            with (self.subTest(conflict=conflict), patch.object(bootstrap, "registration_state", return_value=None),
                  patch.object(bootstrap, "kube", side_effect=lambda *args, **kwargs: conflict if conflict in args else ""),
                  patch.object(bootstrap, "check_source"), patch.object(bootstrap, "wait_for"),
                  patch.object(bootstrap, "publish_eks_source") as publish,
                  patch.object(bootstrap, "create_registrations") as register,
                  self.assertRaisesRegex(ValueError, "Unmanaged Argo Rollouts")):
                bootstrap.install_rollouts("ours", "sha")
            publish.assert_not_called()
            register.assert_not_called()

    def test_rollouts_sync_failure_blocks_release(self):
        with (patch.object(bootstrap, "create_once"),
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
