"""Empty EKS tests. Verify registration without rendering platform charts or contacting a cluster."""

import copy
import json
import os
import sys
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eks"))
import bootstrap as fresh


class BootstrapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inputs = fresh.template()
        cls.inputs["external"] = dict.fromkeys(fresh.EXTERNAL, "private-fixture")
        cls.inputs["external"]["ADMIN_EMAIL"] = "admin@example.org"
        settings = fresh.gitops.read_settings()
        with (
            patch.object(fresh, "kube", side_effect=AssertionError),
            patch.object(fresh.official, "package", side_effect=AssertionError("CI only")),
            patch.object(Path, "rglob", side_effect=AssertionError("Unexpected chart scan")),
            patch.object(fresh.gitops, "read_settings", return_value=settings),
            patch.object(fresh.subprocess, "Popen", side_effect=AssertionError("Unexpected registration render")),
        ):
            cls.rows = fresh.plan(cls.inputs, 123)

    def test_fresh_resources_use_new_claims_and_no_restore_sentinels(self):
        claims = {(r["metadata"]["namespace"], r["metadata"]["name"]) for r in self.rows["claims"]}
        self.assertEqual(len(claims), 11)
        self.assertIn((fresh.EVAL, "restored-results"), claims)
        self.assertNotIn((fresh.MSA, "qdrant"), claims)
        self.assertNotIn((fresh.EVAL, "prefect-sqlite"), claims)
        self.assertNotIn("storage", self.rows)
        self.assertNotIn("bucket", self.rows)
        apps = [r for group in ("platform", "gateway", "apps") for r in self.rows[group]
                if r["kind"] == "Application"]
        self.assertEqual(len(apps), 11)
        self.assertTrue(all(r["spec"]["syncPolicy"]["automated"]["enabled"] for r in apps))
        self.assertEqual(apps[-1]["spec"]["source"]["targetRevision"], ">=1.123.0 <2.0.0")
        for row in apps:
            source = row["spec"].get("source", {})
            if "helm" in source:
                self.assertNotIn("valuesObject", source["helm"])
                self.assertNotIn("parameters", source["helm"])
                profile = row["metadata"]["name"].removeprefix("govbiz-data-")
                self.assertEqual(source["helm"]["valueFiles"], [f"environments/eks/{profile}/values.yaml"])
                self.assertIn((fresh.MSA, profile), claims)

    def test_data_images_cannot_be_overridden_by_bootstrap_config(self):
        self.assertNotIn("images", fresh.template())
        config = copy.deepcopy(self.inputs)
        config["images"] = {"mc": "other/mc@sha256:" + "f" * 64}
        with self.assertRaisesRegex(ValueError, "bootstrap images"):
            fresh.plan(config)

    def test_secret_values_stay_out_of_releases_and_shared_connections_match(self):
        secrets = {r["metadata"]["name"]: r["stringData"] for r in self.rows["secrets"]}
        public = json.dumps({k: v for k, v in self.rows.items() if k != "secrets"})
        self.assertNotIn("private-fixture", public)
        self.assertNotIn(secrets["core-runtime"]["RABBITMQ_PASSWORD"], public)
        self.assertEqual(secrets["core-runtime"]["RABBITMQ_PASSWORD"], secrets["rabbitmq-runtime"]["RABBITMQ_PASSWORD"])
        for name in ("catalog", "core", "ops"):
            key = "DB_PASSWORD" if name == "ops" else "SPRING_DATASOURCE_PASSWORD"
            self.assertEqual(secrets[name + "-runtime"][key], secrets[name + "-mysql-runtime"]["MYSQL_PASSWORD"])
        for name in ("ai-runtime", "core-runtime", "ops-langfuse", "llmops-runner"):
            self.assertEqual(secrets[name]["LANGFUSE_SECRET_KEY"], secrets["langfuse-runtime"]["LANGFUSE_SECRET_KEY"])

    def test_initialization_is_create_only_and_stops_on_an_unmanaged_object(self):
        for row in (self.rows["claims"][0], self.rows["secrets"][0]):
            with patch.object(fresh, "kube", return_value="uid:other") as kube:
                with self.assertRaisesRegex(ValueError, "Unmanaged"):
                    fresh.create_once(row, "our-id")
                self.assertEqual(kube.call_count, 1)
            with patch.object(fresh, "kube", return_value="uid:our-id") as kube:
                fresh.create_once(row, "our-id")
                self.assertEqual(kube.call_count, 1)
            with patch.object(fresh, "kube", return_value="") as kube:
                fresh.create_once(copy.deepcopy(row), "our-id")
                self.assertIn("create", kube.call_args.args)
                self.assertNotIn("private-fixture", str(kube.call_args.args))

    @staticmethod
    def created(row):
        live = copy.deepcopy(row)
        live["metadata"].update(uid="uid-" + row["metadata"]["name"], resourceVersion="123",
                                managedFields=[{"manager": "govbiz-bootstrap-ours", "operation": "Update",
                                                "fieldsV1": {"f:spec": {}}}])
        return live

    def test_direct_git_registration_and_atomic_service_activation(self):
        def merge(obj, changes):
            for key, value in changes.items():
                if value is None:
                    obj.pop(key, None)
                elif isinstance(value, dict):
                    merge(obj.setdefault(key, {}), value)
                else:
                    obj[key] = value

        def kube(*args):
            self.assertEqual(args[:2], ("-n", "argocd"))
            action, target = args[2:4]
            if action == "get":
                self.assertIn("--show-managed-fields", args)
                return json.dumps(live[target]) if target in live else ""
            if action == "create":
                self.assertEqual(target, "-k")
                self.assertEqual(Path(args[4]), fresh.platform.ARGO / "applications/eks" / folder)
                self.assertEqual(args[5:], ("--field-manager=govbiz-bootstrap-ours",))
                raw = subprocess.check_output(["kubectl", "kustomize", args[4]])
                for row in yaml.safe_load_all(raw):
                    key = row["kind"].lower() + "/" + row["metadata"]["name"]
                    self.assertNotIn(key, live)
                    if row["kind"] == "Application":
                        self.assertIn("appproject/" + row["spec"]["project"], live)
                        self.assertIs(row["spec"]["syncPolicy"]["automated"]["enabled"], stage != "apps")
                    live[key] = self.created(row)
                return ""
            self.assertEqual(action, "patch")
            update = json.loads(args[-1])
            obj = live[target]
            for field in ("uid", "resourceVersion"):
                self.assertEqual(update["metadata"][field], obj["metadata"][field])
            if target == "application/govbiz-eks":
                self.assertTrue(update["spec"]["syncPolicy"]["automated"]["enabled"])
                self.assertEqual(update["spec"]["source"]["targetRevision"], ">=1.123.0 <2.0.0")
            else:
                self.assertNotIn("spec", update)
            merge(obj, update)

        for stage, folder in (("platform", "platform"), ("gateway", "gateway"), ("apps", "initial-services")):
            live = {}
            with patch.object(fresh, "kube", side_effect=kube), patch.object(
                fresh.tempfile, "TemporaryDirectory", side_effect=AssertionError("Unexpected temporary overlay")
            ):
                fresh.create_registrations(stage, self.rows[stage], "ours")
            for row in live.values():
                meta = row["metadata"]
                self.assertEqual(meta.pop("labels"), {"govbiz.io/bootstrap": "ours"})
                for key in ("uid", "resourceVersion", "managedFields"):
                    meta.pop(key)
            self.assertCountEqual(list(live.values()), self.rows[stage])

    def test_registered_objects_skipped_and_conflicts_stop_entire_stage(self):
        rows = self.rows["apps"]
        for owner, manager in (("other", "ours"), (None, "other"), (None, None)):
            live = self.created(rows[1])
            meta = live["metadata"]
            if owner:
                meta["labels"] = {"govbiz.io/bootstrap": owner}
            if manager != "ours":
                meta["managedFields"] = [] if not manager else [
                    {"manager": "govbiz-bootstrap-other", "operation": "Update", "fieldsV1": {"f:spec": {}}}]
            with patch.object(fresh, "kube", side_effect=["", json.dumps(live)]) as kube:
                with self.assertRaisesRegex(ValueError, "Unmanaged"):
                    fresh.create_registrations("apps", rows, "ours")
                self.assertTrue(all("get" in call.args for call in kube.call_args_list))
        owned = json.dumps({"metadata": {"labels": {"govbiz.io/bootstrap": "ours"}}})
        with patch.object(fresh, "kube", return_value=owned) as kube:
            fresh.create_registrations("apps", rows, "ours")
            self.assertTrue(all("get" in call.args for call in kube.call_args_list))

    def test_partial_retry_finishes_own_create_and_never_updates_a_racing_object(self):
        rows = self.rows["apps"]
        project = self.created(rows[0])
        failure = subprocess.CalledProcessError(1, "kubectl")
        with patch.object(fresh, "kube", side_effect=["", "", failure]):
            with self.assertRaises(subprocess.CalledProcessError):
                fresh.create_registrations("apps", rows, "ours")
        with patch.object(fresh, "kube", side_effect=[json.dumps(project), "", "", "", failure]) as kube:
            with self.assertRaises(subprocess.CalledProcessError):
                fresh.create_registrations("apps", rows, "ours")
            calls = kube.call_args_list
            self.assertIn("appproject/govbiz-eks", calls[2].args)
            self.assertIn("patch", calls[2].args)
            self.assertEqual(calls[-1].args[-3:], ("create", "-f", "-"))
            doc = json.loads(calls[-1].kwargs["data"])
            self.assertEqual(doc["metadata"]["labels"], {"govbiz.io/bootstrap": "ours"})
            self.assertEqual(doc["spec"], rows[1]["spec"])

    def test_resume_paused_service_preserves_hpas_and_stops_on_uid_conflict(self):
        for count in (0, 1):
            rows = copy.deepcopy(self.rows["apps"])
            spec = rows[1]["spec"]
            if count:
                spec["ignoreDifferences"] = spec["ignoreDifferences"][:count]
            else:
                del spec["ignoreDifferences"]
                spec["syncPolicy"]["syncOptions"].remove("RespectIgnoreDifferences=true")
            current = self.created(rows[1])
            current["spec"]["syncPolicy"]["automated"]["enabled"] = False
            existing = json.dumps({"metadata": {"labels": {"govbiz.io/bootstrap": "ours"}}})
            with patch.object(fresh, "kube", side_effect=[
                existing, json.dumps(current), subprocess.CalledProcessError(1, "kubectl")
            ]) as kube:
                with self.assertRaises(subprocess.CalledProcessError):
                    fresh.create_registrations("apps", rows, "ours")
                update = json.loads(kube.call_args.args[-1])
                self.assertEqual(update["metadata"]["uid"], "uid-govbiz-eks")
                self.assertEqual(update["metadata"]["resourceVersion"], "123")
                self.assertEqual(update["spec"]["ignoreDifferences"], spec.get("ignoreDifferences"))
                self.assertEqual(update["spec"]["syncPolicy"]["syncOptions"], spec["syncPolicy"]["syncOptions"])
                self.assertEqual(kube.call_count, 3)

    def test_failed_bucket_sync_stops_platform_readiness(self):
        status = {"status": {"operationState": {"phase": "Failed"},
                             "sync": {"status": "Synced"}, "health": {"status": "Healthy"}}}
        app = next(r for r in self.rows["platform"] if r["kind"] == "Application"
                   and r["metadata"]["name"] == fresh.OBS)
        with patch.object(fresh, "kube", return_value=json.dumps(status)), self.assertRaisesRegex(
            ValueError, "Argo CD sync failed"
        ):
            fresh.ready([app])

    def test_install_stages_are_ordered_and_failed_platform_blocks_workloads(self):
        for fail in (False, True):
            with (
                patch.object(fresh, "create_once"),
                patch.object(fresh, "create_registrations") as create,
                patch.object(fresh, "kube"),
                patch.object(fresh, "check_source"),
                patch.object(fresh, "dispatch") as dispatch,
                patch.object(fresh, "ready", side_effect=[True, True, False, True]),
            ):
                if fail:
                    with patch.object(fresh, "wait_for", side_effect=TimeoutError), self.assertRaises(TimeoutError):
                        fresh.install(self.rows, "id", "manifest", "sha")
                    dispatch.assert_not_called()
                else:
                    fresh.install(self.rows, "id", "manifest", "sha")
                    dispatch.assert_called_once_with("eks")
                stages = ["platform"] if fail else ["platform", "gateway", "apps"]
                self.assertEqual([call.args for call in create.call_args_list],
                                 [(stage, self.rows[stage], "id") for stage in stages])

    def test_provision_excludes_old_app_tags_and_waits_for_platform_references(self):
        sha = "a" * 40
        account = "123456789012"

        def command(*args):
            self.assertNotEqual(args[0], "helm")
            return {
                ("git", "remote"): fresh.REPO,
                ("git", "status"): "",
                ("git", "rev-parse"): sha,
                ("git", "ls-remote"): "abc refs/tags/govbiz-eks/v1.122.1",
                ("gh", "variable"): "true",
            }.get(args[:2], "ok")

        with (
            patch.dict(os.environ),
            patch.object(fresh, "command", side_effect=command),
            patch.object(fresh.gitops.release, "aws", return_value={"Account": account}),
            patch.object(fresh, "check_source") as ci,
            patch.object(fresh.subprocess, "check_output", return_value=b"manifest"),
            patch.object(fresh, "ARGO_HASH", fresh.hashlib.sha256(b"manifest").hexdigest()),
            patch.object(fresh, "plan", return_value=self.rows) as plan,
            patch.object(fresh, "dispatch") as workflow,
            patch.object(fresh, "verify_baseline") as baseline,
            patch.object(fresh, "install") as install,
        ):
            fresh.provision(self.inputs, account)
        plan.assert_called_once_with(self.inputs, 123)
        workflow.assert_called_once_with("platform")
        baseline.assert_called_once_with(fresh.ROOT, sha, "eks", self.rows["platform"] + self.rows["gateway"])
        self.assertEqual(ci.call_count, 2)
        install.assert_called_once()

    def test_no_infrastructure_changes_before_ci(self):
        with (
            patch.object(fresh.gitops.release.gate, "api", return_value={"object": {"sha": "a" * 40}}),
            patch.object(fresh.gitops.release.gate, "ci_blocked_reason", return_value="pending"),
            self.assertRaisesRegex(ValueError, "required CI"),
        ):
            fresh.check_source("a" * 40)

    def test_reject_incomplete_inputs_before_contacting_a_cluster(self):
        with self.assertRaisesRegex(ValueError, "Fill all external inputs"):
            fresh.plan(fresh.template())
