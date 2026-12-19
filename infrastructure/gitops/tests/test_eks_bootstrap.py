"""Empty EKS tests. Render the actual charts and avoid external services."""

import copy
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eks"))
import bootstrap as fresh


class BootstrapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inputs = fresh.template()
        cls.inputs["external"] = dict.fromkeys(fresh.EXTERNAL, "private-fixture")
        cls.inputs["external"]["ADMIN_EMAIL"] = "admin@example.org"
        with patch.object(fresh, "kube", side_effect=AssertionError), patch.object(
            fresh.platform.official, "render", wraps=fresh.platform.official.render
        ) as render:
            cls.rows = fresh.plan(cls.inputs, 123)
            cls.chart_calls = render.call_args_list

    def test_fresh_resources_use_new_claims_and_no_restore_sentinels(self):
        claims = {(r["metadata"]["namespace"], r["metadata"]["name"]) for r in self.rows["claims"]}
        self.assertEqual(len(claims), 11)
        self.assertIn((fresh.EVAL, "restored-results"), claims)
        self.assertNotIn((fresh.MSA, "qdrant"), claims)
        self.assertNotIn((fresh.EVAL, "prefect-sqlite"), claims)
        self.assertNotIn("storage", self.rows)
        self.assertNotIn("bucket", self.rows)
        docs = fresh.platform.official.render(*self.chart_calls[-1].args)
        for row in docs:
            if row["kind"] == "StatefulSet":
                self.assertEqual(row["spec"]["replicas"], 1)
                pod = row["spec"]["template"]["spec"]
                self.assertNotIn("initContainers", pod)
                self.assertIn("fsGroup", pod["securityContext"])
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
        docs = fresh.platform.official.render(*self.chart_calls[-1].args)
        for row in docs:
            if row["kind"] == "Deployment":
                keys = {e["name"] for e in row["spec"]["template"]["spec"]["containers"][0]["env"]}
                self.assertEqual("LANGFUSE_INIT_USER_PASSWORD" in keys, row["metadata"]["name"] == "langfuse-web")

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
                patch.object(fresh, "create_once") as create,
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
                apps = [c.args[0]["metadata"]["name"] for c in create.call_args_list
                        if c.args[0]["kind"] == "Application"]
                self.assertEqual(apps[-1], "govbiz-observability" if fail else "govbiz-eks")

    def test_provision_excludes_old_app_tags_and_waits_for_platform_references(self):
        sha = "a" * 40
        account = "123456789012"

        def command(*args):
            return {
                ("git", "remote"): fresh.REPO,
                ("git", "status"): "",
                ("git", "rev-parse"): sha,
                ("git", "ls-remote"): "abc refs/tags/govbiz-eks/v1.122.1",
                ("helm", "version"): fresh.platform.HELM_VERSION,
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
