"""Exercise EKS Git publication, real Kustomize rendering and exact sync gates."""

import copy
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch

from rendered_argo import rendered_units
from infrastructure.gitops.scripts.release import local_release
from infrastructure.gitops.scripts.release.app_manifests import check_eks_runner
from infrastructure.gitops.scripts.validation.check_evaluation import LANGFUSE_ORIGIN
from infrastructure.gitops.scripts.validation.check_kubernetes import check_eks_bindings, check_eks_settings, check_overlay
from test_legacy_overlay import runtime_overlay
import yaml
from infrastructure.gitops.scripts.release.deployment import commit_tree
from infrastructure.gitops.scripts.release.publication_inputs import git_bytes

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("eks_gitops", ROOT / "infrastructure/eks/scripts/gitops.py")
gitops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gitops)
ENV = {
    "AWS_ACCOUNT_ID": "123456789012",
    "AWS_REGION": "ap-southeast-2",
    "EKS_CLUSTER_NAME": "govbiz-eks",
}
TAG = "govbiz-eks/v1.123.1"


def receipt(sha):
    return {
        "schema": 1,
        "repository": gitops.release.SOURCE,
        "sourceSha": sha,
        "selection": {"build": list(gitops.ORDER), "deploy": list(gitops.ORDER), "reuse": {}},
        "account": ENV["AWS_ACCOUNT_ID"],
        "region": ENV["AWS_REGION"],
        "cluster": ENV["EKS_CLUSTER_NAME"],
        "images": {
            name: f"123456789012.dkr.ecr.ap-southeast-2.amazonaws.com/govbiz-demo/{name}@sha256:"
            + "a" * 64
            for name in gitops.release.COMPONENTS
        },
    }


def runtime_config(app):
    gitops.check_application(app)
    return copy.deepcopy(gitops.git_references(gitops.release_settings()["runtime"]))


def replace_config(app, values):
    app["spec"]["source"]["kustomize"] = runtime_overlay(values)


def patch_for(app, name):
    if "kustomize" not in app["spec"]["source"]:
        replace_config(app, runtime_config(app))
    return next(p for p in app["spec"]["source"]["kustomize"]["patches"]
                if p["target"]["name"] == name)


def remove_env(app, name):
    patch = patch_for(app, name)
    patch["patch"] = json.dumps([op for op in json.loads(patch["patch"]) if not op["path"].endswith("/env")])


def render_release(files, app=None):
    if app:
        gitops.check_application(app)
    units = rendered_units("eks")
    with tempfile.TemporaryDirectory() as tmp:
        checkout = Path(tmp).resolve()
        gitops.write_files(checkout, files)
        rows = []
        for service in json.loads(files["release-record.json"])["selection"]["deploy"]:
            source = units[gitops.APPS[service]][1]["spec"]["source"]
            rows.extend(gitops.build(checkout / source["path"]))
        return rows


class PlatformPromotionTests(unittest.TestCase):
    def setUp(self):
        self.sha = "a" * 40
        self.enterContext(patch.object(gitops, "check_checkout"))
        self.connect = self.enterContext(patch.object(gitops, "connect"))
        self.autoscaler = self.enterContext(patch.object(gitops.release, "run", return_value=Mock(stdout="")))
        self.check = self.enterContext(patch.object(gitops.release, "check"))
        self.sleep = self.enterContext(patch.object(gitops.time, "sleep"))
        self.log = self.enterContext(redirect_stdout(io.StringIO()))
        profiles = ["api-gateway", "core-mysql", "catalog-mysql", "ops-mysql", "redis",
                    "elasticsearch", "rabbitmq", "qdrant", "prefect", "langfuse"]
        self.revisions = {profile: f"{i:040x}" for i, profile in enumerate(profiles, 1)}
        self.enterContext(patch.dict(os.environ, GITHUB_RUN_ID="42", EKS_RELEASE_TARGET="all"))
        self.tags = {p: ((41, 1), sha) for p, sha in self.revisions.items()}
        self.enterContext(patch.object(gitops.platform_release, "latest_tags", return_value=self.tags))
        self.push = self.enterContext(patch.object(gitops, "git_bytes"))
        self.verify = self.enterContext(patch.object(gitops.platform_release, "verify_profiles",
                                                     return_value=self.revisions))
        units = rendered_units("eks")
        self.apps = {}
        for profile, revision in self.revisions.items():
            name = {"api-gateway": "govbiz-api-gateway", "prefect": "govbiz-evaluation-prefect",
                    "langfuse": "govbiz-observability"}.get(profile, "govbiz-data-" + profile)
            app = units[name][1]
            sources = app["spec"].get("sources")
            result = ({"revisions": [sources[0]["targetRevision"], revision]} if sources
                      else {"revision": revision})
            app["status"] = {
                "sync": {"status": "Synced", **copy.deepcopy(result)},
                "health": {"status": "Healthy"},
                "operationState": {"phase": "Succeeded", "syncResult": result},
            }
            self.apps[name] = app
        self.get = self.enterContext(patch.object(gitops, "kube", side_effect=lambda ns, kind, name: self.apps[name]))

        self.platform_names = set(self.apps)
        self.services = {"govbiz-core", "govbiz-catalog", "govbiz-ai", "govbiz-ops", "govbiz-evaluation-runner"}
        self.workloads = {name: units[name][1] for name in self.services}
        for app in self.workloads.values():
            app["status"] = {"health": {"status": "Healthy"}}

        self.apps.update(self.workloads)

    def test_immediate_web_readiness_uses_fresh_ci_once(self):
        gitops.pre_build_check(self.sha)
        self.check.assert_called_once_with(self.sha)
        self.sleep.assert_not_called()

    def test_absent_autoscaler_is_skipped_in_both_checks(self):
        gitops.pre_build_check(self.sha)
        gitops.final_health_check(self.sha)
        self.assertEqual(self.autoscaler.call_count, 2)
        for call in self.autoscaler.call_args_list:
            self.assertEqual(call.args[2:7], ("-n", "argocd", "get", "application", "govbiz-cluster-autoscaler"))
            self.assertIn("--ignore-not-found", call.args)
            self.assertEqual(call.kwargs["timeout"], 10)
        self.assertNotIn("::warning", self.log.getvalue())
        self.assertEqual(self.get.call_count, 30)

    def test_installed_autoscaler_is_advisory_at_both_stages(self):
        for health, sync, phase, warn in (
            ("Healthy", "Synced", "Succeeded", False),
            ("Degraded", "Synced", "Succeeded", True),
            ("Progressing", "Synced", "Running", True),
            ("Missing", "Synced", "Succeeded", True),
            ("Healthy", "OutOfSync", "Succeeded", True),
            ("Healthy", "Synced", "Failed", True),
            (None, None, None, True),
        ):
            with self.subTest(health=health, sync=sync, phase=phase):
                self.autoscaler.return_value.stdout = json.dumps({
                    "metadata": {"name": "govbiz-cluster-autoscaler"},
                    "status": {"health": {"status": health}, "sync": {"status": sync},
                               "operationState": {"phase": phase}},
                })
                with redirect_stdout(io.StringIO()) as log:
                    gitops.pre_build_check(self.sha)
                    gitops.final_health_check(self.sha)
                self.assertEqual(log.getvalue().count("::warning title=Cluster Autoscaler::"), 2 if warn else 0)
        self.sleep.assert_not_called()

    def test_autoscaler_errors_are_redacted_and_do_not_mask_required_failure(self):
        self.autoscaler.side_effect = [
            subprocess.CalledProcessError(1, "kubectl", stderr="private detail"),
            subprocess.TimeoutExpired("kubectl", 10),
            Mock(stdout="private detail"),
        ]
        gitops.pre_build_check(self.sha)
        gitops.final_health_check(self.sha)
        self.apps["govbiz-core"]["status"]["health"]["status"] = "Degraded"
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "govbiz-core"):
            gitops.final_health_check(self.sha)
        self.assertEqual(self.log.getvalue().count("Application status unavailable"), 3)
        self.assertNotIn("private detail", self.log.getvalue())

    def test_final_check_reads_exactly_fifteen_required_apps_once_in_parallel(self):
        required = set(self.apps)
        self.assertEqual(len(required), 15)
        barrier = Barrier(15, timeout=5)

        def read(ns, kind, name):
            self.assertEqual((ns, kind), ("argocd", "application"))
            self.assertIn(name, required)
            barrier.wait()
            return self.apps[name]

        self.get.side_effect = read
        gitops.final_health_check(self.sha)
        self.assertCountEqual([c.args[2] for c in self.get.call_args_list], required)
        self.assertEqual(json.loads(self.log.getvalue())["health"], dict.fromkeys(required, "Healthy"))
        self.sleep.assert_not_called()
        self.push.assert_not_called()
        self.verify.assert_not_called()

    def test_final_check_catches_failure_after_successful_pre_build_check_without_waiting(self):
        gitops.pre_build_check(self.sha)
        status = self.apps["govbiz-data-redis"]["status"]
        for state in ("Progressing", "Missing", "Degraded", "Suspended", "Unknown", "NewState", None):
            self.get.reset_mock()
            with self.subTest(state=state), patch.dict(status, health={"status": state} if state else {}):
                with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "govbiz-data-redis"):
                    gitops.final_health_check(self.sha)
                self.assertEqual(self.get.call_count, 15)
        self.sleep.assert_not_called()

    def test_final_check_blocks_prefect_or_langfuse_after_successful_pre_build_check(self):
        gitops.pre_build_check(self.sha)
        for name in ("govbiz-evaluation-prefect", "govbiz-observability"):
            for state in ("Degraded", "Progressing", "Missing", "Suspended", "Unknown", None):
                with self.subTest(name=name, state=state), patch.dict(
                    self.apps[name]["status"], health={"status": state} if state else {}
                ):
                    with self.assertRaisesRegex(
                        gitops.GitOpsDiagnosticError, name
                    ):
                        gitops.final_health_check(self.sha)
        self.sleep.assert_not_called()

    def test_final_check_blocks_each_unhealthy_workload_even_when_infrastructure_is_healthy(self):
        for name, app in self.workloads.items():
            for state in ("Degraded", "Progressing", "Missing", "Suspended", "Unknown", None):
                with self.subTest(name=name, state=state), patch.dict(
                    app["status"], health={"status": state} if state else {}
                ), self.assertRaisesRegex(gitops.GitOpsDiagnosticError, name):
                    gitops.final_health_check(self.sha)
        self.sleep.assert_not_called()

    def test_final_check_fails_closed_on_lookup_error(self):

        def read(ns, kind, name):
            if name == "govbiz-ops":
                raise PermissionError()
            return self.apps[name]

        self.get.side_effect = read
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "govbiz-ops") as error:
            gitops.final_health_check(self.sha)
        self.assertIn("final-health-check", str(error.exception))
        self.sleep.assert_not_called()

    def test_final_check_fails_closed_on_platform_lookup_error(self):
        self.get.side_effect = PermissionError()
        with self.assertRaises(gitops.GitOpsDiagnosticError):
            gitops.final_health_check(self.sha)
        self.sleep.assert_not_called()

    def test_web_health_reads_no_git_tags_and_rollout_avoids_concurrent_applications(self):
        with patch.object(gitops.platform_release, "latest_tags", side_effect=AssertionError("duplicate revision read")):
            gitops.pre_build_check(self.sha)
        self.get.reset_mock()
        gitops.verify_platform(self.sha, excluded={"govbiz-api-gateway", "govbiz-data-redis"})
        self.assertCountEqual([c.args[2] for c in self.get.call_args_list],
                              self.platform_names - {"govbiz-api-gateway", "govbiz-data-redis"})

    def test_successful_unchanged_apps_are_read_once_without_waiting_or_writing(self):
        gitops.pre_build_check(self.sha)
        self.connect.assert_called_once()
        self.assertCountEqual([call.args[2] for call in self.get.call_args_list], self.apps)
        self.verify.assert_not_called()
        self.sleep.assert_not_called()
        self.push.assert_not_called()
        self.assertEqual(json.loads(self.log.getvalue())["revisions"], {})

    def test_unchanged_required_platform_degradation_blocks_without_extra_reads(self):
        for name in self.apps:
            self.get.reset_mock()
            with self.subTest(name=name), patch.dict(self.apps[name]["status"]["health"], status="Degraded"):
                with self.assertRaises(gitops.GitOpsDiagnosticError) as error:
                    gitops.pre_build_check(self.sha)
                self.assertEqual(error.exception.details["code"], "PLATFORM_DEGRADED")
                self.assertEqual(error.exception.details["resource"], name)
                self.assertEqual(self.get.call_count, 15)
        self.verify.assert_not_called()
        self.sleep.assert_not_called()
        self.push.assert_not_called()

    def test_only_healthy_or_progressing_is_accepted_for_unchanged_required_apps(self):
        status = self.apps["govbiz-data-redis"]["status"]
        for health, code in (
            ({"status": "Missing"}, "PLATFORM_MISSING"),
            ({"status": "Suspended"}, "PLATFORM_SUSPENDED"),
            ({"status": "Unknown"}, "PLATFORM_UNKNOWN"),
            ({"status": "Unexpected"}, "PLATFORM_UNKNOWN"),
            ({}, "PLATFORM_UNKNOWN"),
            (None, "PLATFORM_UNKNOWN"),
        ):
            with self.subTest(health=health), patch.dict(status, health=health):
                with self.assertRaises(gitops.GitOpsDiagnosticError) as error:
                    gitops.pre_build_check(self.sha)
                self.assertEqual(error.exception.details["code"], code)
        self.sleep.assert_not_called()
        self.verify.assert_not_called()

    def test_unchanged_progressing_apps_wait_in_parallel_for_healthy(self):
        names = ("govbiz-data-redis", "govbiz-data-qdrant", "govbiz-evaluation-prefect", "govbiz-observability")
        for name in names:
            self.apps[name]["status"]["health"]["status"] = "Progressing"

        def recover(seconds):
            self.assertEqual(seconds, 15)
            self.apps[names[self.sleep.call_count - 1]]["status"]["health"]["status"] = "Healthy"

        self.sleep.side_effect = recover
        gitops.pre_build_check(self.sha)
        self.autoscaler.assert_called_once()
        self.verify.assert_not_called()
        self.assertCountEqual([c.args[2] for c in self.get.call_args_list[15:]], list(self.apps) * len(names))
        self.assertEqual(self.check.call_count, 2)

    def test_service_can_fail_while_platform_is_recovering(self):
        redis = self.apps["govbiz-data-redis"]["status"]["health"]
        redis["status"] = "Progressing"

        def advance(seconds):
            redis["status"] = "Healthy"
            self.apps["govbiz-core"]["status"]["health"]["status"] = "Degraded"

        self.sleep.side_effect = advance
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "govbiz-core"):
            gitops.pre_build_check(self.sha)
        self.assertCountEqual([c.args[2] for c in self.get.call_args_list], list(self.apps) * 2)
        self.sleep.assert_called_once_with(15)

    def test_runner_progressing_waits_without_adding_platform_revision_checks(self):
        health = self.apps["govbiz-evaluation-runner"]["status"]["health"]
        health["status"] = "Progressing"
        self.sleep.side_effect = lambda seconds: health.update(status="Healthy")
        gitops.pre_build_check(self.sha)
        self.sleep.assert_called_once_with(15)
        self.verify.assert_not_called()
        self.assertCountEqual([c.args[2] for c in self.get.call_args_list], list(self.apps) * 2)

    def test_pre_build_blocks_on_workload_lookup_error(self):
        del self.apps["govbiz-ai"]
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "govbiz-ai"):
            gitops.pre_build_check(self.sha)
        self.sleep.assert_not_called()

    def test_progressing_stops_immediately_if_health_becomes_missing(self):
        health = self.apps["govbiz-api-gateway"]["status"]["health"]
        health["status"] = "Progressing"
        self.sleep.side_effect = lambda seconds: health.update(status="Missing")
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "PLATFORM_MISSING"):
            gitops.pre_build_check(self.sha)
        self.sleep.assert_called_once_with(15)
        self.assertEqual(self.get.call_count, 30)

    def test_progressing_has_one_30_minute_deadline_and_cannot_pass_late(self):
        health = self.apps["govbiz-data-core-mysql"]["status"]["health"]
        health["status"] = "Progressing"
        with patch.object(gitops.time, "monotonic", side_effect=[0, 1797, 1800]):
            with self.assertRaisesRegex(ValueError, "timed out"):
                gitops.pre_build_check(self.sha)
        self.sleep.assert_called_once_with(3)
        self.sleep.side_effect = lambda seconds: health.update(status="Healthy")
        with patch.object(gitops.time, "monotonic", side_effect=[0, 1780, 1795, 1801]):
            with self.assertRaisesRegex(ValueError, "timed out"):
                gitops.pre_build_check(self.sha)
        self.assertNotIn("platform_verified", self.log.getvalue())

    def test_unchanged_prefect_and_langfuse_block_build_even_when_redis_changed(self):
        self.tags["redis"] = ((42, 1), self.revisions["redis"])
        for name in ("govbiz-evaluation-prefect", "govbiz-observability"):
            for state in ("Missing", "Unknown", "Suspended", None, "Unrecognized"):
                with self.subTest(name=name, state=state), patch.dict(
                    self.apps[name]["status"], health={"status": state} if state else {}
                ), self.assertRaisesRegex(gitops.GitOpsDiagnosticError, name):
                    gitops.pre_build_check(self.sha)
        self.assertNotIn("platform_verified", self.log.getvalue())
        self.sleep.assert_not_called()
        self.verify.assert_not_called()

    def test_active_langfuse_retry_can_finish_after_thirty_minutes(self):
        app = self.apps["govbiz-observability"]
        app["operation"] = {"sync": {"revision": "new"}}
        state = app["status"]["operationState"]
        state["phase"] = "Failed"

        def finish(seconds):
            app.pop("operation")
            state["phase"] = "Succeeded"

        self.sleep.side_effect = finish
        with patch.object(gitops.time, "monotonic", side_effect=[0, 2550, 2565, 2566]):
            gitops.verify_platform(self.sha)
        self.sleep.assert_called_once_with(15)
        self.assertIn("platform_verified", self.log.getvalue())

    def test_progressing_prefect_and_langfuse_share_the_platform_deadline(self):
        for name in ("govbiz-evaluation-prefect", "govbiz-observability"):
            self.apps[name]["status"]["health"]["status"] = "Progressing"
        with patch.object(gitops.time, "monotonic", side_effect=[0, 1799, 1800]):
            with self.assertRaisesRegex(ValueError, "timed out"):
                gitops.pre_build_check(self.sha)
        self.sleep.assert_called_once_with(1)

    def test_multiple_failures_report_gateway_and_langfuse_together(self):
        names = ("govbiz-api-gateway", "govbiz-observability")
        for name in names:
            self.apps[name]["status"]["health"]["status"] = "Degraded"
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "govbiz-api-gateway"):
            gitops.pre_build_check(self.sha)
        self.assertEqual(json.loads(self.log.getvalue())["health"], dict.fromkeys(names, "Degraded"))

    def test_prefect_and_langfuse_require_healthy_for_new_or_failed_releases(self):
        for profile, name in (("prefect", "govbiz-evaluation-prefect"), ("langfuse", "govbiz-observability")):
            status = self.apps[name]["status"]
            with self.subTest(profile=profile), patch.dict(status["health"], status="Degraded"):
                with patch.dict(self.tags, {profile: ((42, 1), self.revisions[profile])}):
                    with self.assertRaisesRegex(ValueError, "timed out"):
                        gitops.verify_platform(self.sha, timeout=0)
                with patch.dict(status["operationState"], phase="Failed"):
                    with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
                        gitops.verify_platform(self.sha)
        self.assertNotIn("::warning ", self.log.getvalue())

    @patch.dict(os.environ, EKS_RELEASE_TARGET="bootstrap", GITHUB_EVENT_NAME="workflow_dispatch")
    def test_bootstrap_requires_healthy_langfuse(self):
        self.apps["govbiz-observability"]["status"]["health"]["status"] = "Degraded"
        with self.assertRaisesRegex(ValueError, "timed out"):
            gitops.verify_platform(self.sha, timeout=0)
        self.assertNotIn("::warning ", self.log.getvalue())

    def test_failed_release_blocks_web_until_argo_reports_recovery(self):
        redis = self.apps["govbiz-data-redis"]["status"]["operationState"]
        redis["phase"] = "Failed"
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "govbiz-data-redis"):
            gitops.verify_platform(self.sha)
        self.assertEqual(self.verify.call_args.args[3], {"redis"})
        redis["phase"] = "Succeeded"
        self.verify.reset_mock()
        gitops.verify_platform(self.sha)
        self.verify.assert_not_called()
        self.sleep.assert_not_called()
        self.push.assert_not_called()

    def test_new_release_already_synced_is_verified_from_first_snapshot(self):
        self.tags["prefect"] = ((42, 1), self.revisions["prefect"])
        gitops.verify_platform(self.sha)
        self.assertEqual(self.get.call_count, 10)
        self.assertEqual(self.verify.call_args.args[3], {"prefect"})
        self.assertEqual(set(self.verify.call_args.args[4]), {"prefect"})
        self.push.assert_not_called()

    def test_interrupted_release_and_missing_history_are_rechecked(self):
        redis = self.apps["govbiz-data-redis"]["status"]
        redis["sync"]["revision"] = self.sha
        qdrant = self.apps["govbiz-data-qdrant"]["status"]
        previous = qdrant.pop("operationState")
        def finish(seconds):
            redis["sync"]["revision"] = self.revisions["redis"]
            qdrant["operationState"] = previous
        self.sleep.side_effect = finish
        gitops.verify_platform(self.sha)
        self.assertEqual(self.verify.call_args.args[3], {"redis", "qdrant"})
        self.assertCountEqual([c.args[2] for c in self.get.call_args_list[10:]], self.platform_names)

    @patch.dict(os.environ, EKS_RELEASE_TARGET="bootstrap", GITHUB_EVENT_NAME="workflow_dispatch")
    def test_initial_parallel_check_excludes_autoscaler_from_required_revisions(self):
        barrier = Barrier(15, timeout=5)

        def read(ns, kind, name):
            self.assertEqual((ns, kind), ("argocd", "application"))
            barrier.wait()
            return self.apps[name]

        self.get.side_effect = read
        self.apps["govbiz-api-gateway"]["spec"]["source"].pop("kustomize", None)
        gitops.verify_platform(self.sha)
        self.push.assert_not_called()
        self.assertEqual(self.get.call_count, 15)
        self.assertEqual(set(json.loads(self.log.getvalue())["revisions"]), self.platform_names)
        self.assertEqual(self.verify.call_args.args[3], set(self.revisions))
        self.assertEqual(set(self.verify.call_args.args[4]), {"qdrant", "prefect", "langfuse"})
        self.assertEqual(self.check.call_count, 2)
        self.check.assert_called_with(self.sha)

    def test_all_must_be_ready_in_same_round(self):
        self.tags["redis"] = ((42, 1), self.revisions["redis"])
        gateway = self.apps["govbiz-api-gateway"]["status"]["operationState"]
        gateway.update(phase="Failed", syncResult={"revision": self.sha})
        redis = self.apps["govbiz-data-redis"]["status"]["health"]

        def advance(seconds):
            self.assertEqual(seconds, 15)
            gateway.update(phase="Succeeded", syncResult={"revision": self.revisions["api-gateway"]})
            redis["status"] = "Degraded" if self.sleep.call_count == 1 else "Healthy"

        self.sleep.side_effect = advance
        gitops.verify_platform(self.sha)
        self.assertEqual(self.verify.call_args.args[3], {"redis", "api-gateway"})
        self.assertEqual(self.get.call_count, 30)
        self.assertCountEqual([c.args[2] for c in self.get.call_args_list[10:]], list(self.platform_names) * 2)

    @patch.dict(os.environ, GITHUB_RUN_ID="41")
    def test_stale_incomplete_or_unhealthy_results_block_web(self):
        for name, mutate in (
            ("govbiz-api-gateway", lambda s: s["sync"].update(status="OutOfSync")),
            ("govbiz-api-gateway", lambda s: s["operationState"]["syncResult"].update(revision=self.sha)),
            ("govbiz-data-core-mysql", lambda s: s["sync"].update(revision=self.sha)),
            ("govbiz-data-redis", lambda s: s["health"].update(status="Degraded")),
            ("govbiz-data-rabbitmq", lambda s: s["operationState"].update(phase="Running")),
            ("govbiz-data-qdrant", lambda s: s["sync"]["revisions"].reverse()),
            ("govbiz-evaluation-prefect", lambda s: s["operationState"]["syncResult"]["revisions"].pop()),
            ("govbiz-observability", lambda s: s["sync"]["revisions"].__setitem__(1, self.sha)),
        ):
            app = self.apps[name]
            with self.subTest(name=name), patch.dict(app, status=copy.deepcopy(app["status"])):
                mutate(app["status"])
                deadline = 3000 if name == "govbiz-observability" else 1800
                with patch.object(gitops.time, "monotonic", side_effect=[0, 1, deadline]):
                    with self.assertRaisesRegex(ValueError, "timed out"):
                        gitops.verify_platform(self.sha)

    @patch.dict(os.environ, GITHUB_RUN_ID="41")
    def test_terminal_failure_wrong_source_or_denied_access_blocks_web(self):
        for name in ("govbiz-api-gateway", "govbiz-data-ops-mysql", "govbiz-data-qdrant"):
            app = self.apps[name]
            for phase in ("Failed", "Error"):
                with patch.dict(app["status"]["operationState"], phase=phase):
                    with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, name):
                        gitops.verify_platform(self.sha)
            with patch.dict(app, operation={"sync": {}}):
                status = app["status"]["sync"]
                revision = status.get("revisions", status.get("revision"))
                self.assertFalse(gitops.platform_synced(name, app["spec"], revision, app))
            spec = app["spec"]
            source = spec["sources"][1] if "sources" in spec else spec["source"]
            with patch.dict(source, path="other"):
                with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, name):
                    gitops.verify_platform(self.sha)
        self.get.side_effect = PermissionError()
        with self.assertRaises(gitops.GitOpsDiagnosticError):
            gitops.verify_platform(self.sha)
        self.sleep.assert_not_called()


class EksGitOpsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.root = Path(cls.directory.name)
        git_bytes(cls.root, "init", "--quiet")
        files = {}
        for source in gitops.SOURCE_PATHS:
            path = ROOT / source
            for item in [path] if path.is_file() else path.rglob("*"):
                if item.is_file():
                    files[item.relative_to(ROOT).as_posix()] = item.read_bytes()
        cls.registration = rendered_units("eks")["govbiz-core"]
        cls.scaled_files = files.copy()
        # Recreate the single-replica installation before Core and AI moved to HPA.
        for name in ("core-service", "ai-service"):
            path = f"{gitops.EKS_OVERLAYS}/{name}/kustomization.yaml"
            config = yaml.safe_load(files[path])
            config["resources"].remove("hpa.yaml")
            files[path] = yaml.safe_dump(config).encode()
            file = f"{gitops.APP_PATH}/overlays/eks/{name}/deployment-patch.yaml"
            patch = yaml.safe_load(files[file])
            spec = patch["spec"]
            del spec["replicas"], spec["strategy"]
            pod = spec["template"]["spec"]
            del pod["affinity"], pod["terminationGracePeriodSeconds"]
            del pod["containers"][0]["lifecycle"]
            files[file] = yaml.safe_dump(patch).encode()
        cls.source_files = files
        cls.sha = commit_tree(cls.root, files)
        git_bytes(cls.root, "update-ref", "HEAD", cls.sha)
        cls.settings = copy.deepcopy(gitops.source_inputs(cls.root, cls.sha, gitops.ORDER, "kubectl")[2])
        cls.record = receipt(cls.sha)
        cls.files = gitops.bundle(cls.root, cls.record, TAG)
        cls.rows = render_release(cls.files)

    def setUp(self):
        read_settings = gitops.release_settings
        mock = patch.object(
            gitops,
            "release_settings",
            side_effect=lambda root=None, sha=None: (
                copy.deepcopy(self.settings) if root is None else read_settings(root, sha)
            ),
        )
        mock.start()
        self.addCleanup(mock.stop)

    def scaling_settings(self):
        settings = copy.deepcopy(self.settings)
        for name in ("core-service", "ai-service"):
            settings["services"][name]["autoscaling"] = {
                "enabled": True,
                "minReplicas": 2,
                "maxReplicas": 3,
                "targetCPUUtilizationPercentage": 70,
            }
        return settings

    def runtime(self, settings=None):
        rows = copy.deepcopy([r for r in self.rows if r["kind"] in ("Deployment", "Rollout")])
        services = settings["services"] if settings is not None else {}
        for row in rows:
            # Adoption preserves the existing cluster's free evaluation profile.
            if row["metadata"]["name"] == "ops-service":
                for container in row["spec"]["template"]["spec"]["containers"]:
                    for item in container["env"]:
                        if item["name"] in ("LLMOPS_LIVE_ENABLED", "LLMOPS_SCHEDULES_ENABLED"):
                            item["value"] = "false"
                        if item["name"] == "LLMOPS_LIVE_FORCE_DISABLED":
                            item["value"] = "true"
            if settings is not None:
                row["spec"]["template"]["spec"]["nodeSelector"] = gitops.node_selector(
                    settings, row["metadata"]["name"]
                )
            scaling = services.get(row["metadata"]["name"], {}).get("autoscaling", {})
            row["spec"]["replicas"] = scaling.get("minReplicas", 1)
        return {"cluster": "govbiz-eks.ap-southeast-2.eksctl.io", "items": rows}

    def declared(self):
        return copy.deepcopy(self.registration)

    def live_app(self, source, name):
        if name == source["metadata"]["name"]:
            return source
        app = rendered_units("eks")[name][1]
        if "status" in source:
            app["status"] = source["status"]
        return app

    def success(self, settings=None):
        runtime = self.runtime(settings)
        app = self.declared()[1]
        record = {**self.record, "tag": TAG, "gitopsRevision": "b" * 40}
        app["status"] = {
            "sync": {"status": "Synced", "revision": record["gitopsRevision"]},
            "health": {"status": "Healthy"},
            "operationState": {
                "phase": "Succeeded",
                "syncResult": {
                    "revision": record["gitopsRevision"],
                    "resources": [
                        {
                            "kind": "Job",
                            "name": ("ops-service" if phase == "prepare" else "evaluation-runner") + "-release-" + phase,
                            "hookType": "PreSync" if phase == "prepare" else "PostSync",
                        }
                        for phase in ("prepare", "resume")
                    ],
                },
            },
        }
        return app, record, {r["metadata"]["name"]: r for r in runtime["items"]}

    def test_rendered_release_contains_only_five_apps_and_safe_hooks(self):
        kinds = {r["kind"] for r in self.rows}
        self.assertEqual(kinds, {"Deployment", "Rollout", "AnalysisTemplate", "Service", "Job", "NetworkPolicy", "PodDisruptionBudget"})
        self.assertEqual(
            {r["metadata"]["name"] for r in self.rows if r["kind"] in ("Deployment", "Rollout")},
            {"core-service", "catalog-service", "ai-service", "ops-service", "evaluation-runner"},
        )
        for row in self.rows:
            if row["kind"] in {"Deployment", "Rollout", "Job"}:
                pod = row["spec"]["template"]["spec"]
                self.assertNotIn("kubernetes.io/hostname", pod["nodeSelector"])
                self.assertFalse(pod["automountServiceAccountToken"])
                for c in pod["containers"]:
                    self.assertIn(c["image"], self.record["images"].values())
                if row["metadata"]["name"] == "evaluation-runner":
                    self.assertEqual(
                        pod["nodeSelector"], {"govbiz.io/workload-pool": "observability"}
                    )
                    self.assertEqual(
                        pod["containers"][0]["resources"]["requests"]["memory"], "256Mi"
                    )
                    self.assertNotIn("podAffinity", pod.get("affinity", {}))
            if row["kind"] == "Job":
                pod = row["spec"]["template"]["spec"]
                self.assertIn("argo_release", pod["containers"][0]["command"])
                self.assertIn(TAG, pod["containers"][0]["command"])
                self.assertFalse(any("persistentVolumeClaim" in v for v in pod["volumes"]))
                self.assertNotIn(
                    "app.kubernetes.io/instance",
                    row["spec"]["template"]["metadata"].get("labels", {}),
                )
        self.assertEqual(
            {
                r["metadata"]["annotations"]["argocd.argoproj.io/hook"]
                for r in self.rows
                if r["kind"] == "Job"
            },
            {"PreSync", "PostSync"},
        )

    def test_render_uses_tested_git_source_not_dirty_values(self):
        path = self.root / gitops.APP_PATH / "overlays/eks/core-service/deployment-patch.yaml"
        path.parent.mkdir(parents=True)
        path.write_text("invalid dirty configuration")
        self.assertEqual(gitops.bundle(self.root, self.record, TAG), self.files)

    def test_eks_trace_environment_is_production_without_changing_local_defaults(self):
        for name in ("core-service", "ai-service", "ops-service"):
            row = next(r for r in self.rows if r["kind"] in ("Deployment", "Rollout") and r["metadata"]["name"] == name)
            self.assertEqual(row["metadata"]["annotations"]["govbiz.io/langfuse-environment"], "production")
            self.assertEqual(
                [item for item in row["spec"]["template"]["spec"]["containers"][0]["env"]
                 if item["name"] == "LANGFUSE_ENVIRONMENT"],
                [{"name": "LANGFUSE_ENVIRONMENT", "value": "production"}],
            )
            path = ROOT / f"infrastructure/gitops/applications/overlays/local/{name}/deployment-patch.yaml"
            container = yaml.safe_load(path.read_text())["spec"]["template"]["spec"]["containers"][0]
            self.assertIn({"name": "LANGFUSE_ENVIRONMENT", "value": "development"}, container["env"])

    def test_public_env_wins_for_new_and_legacy_applications_including_both_hooks(self):
        runtime = self.runtime()
        managed = gitops.public_environment(self.settings)
        for row in runtime["items"]:
            name = row["metadata"]["name"]
            for container in row["spec"]["template"]["spec"]["containers"]:
                env = container["env"]
                for item in env:
                    if item["name"] in {"LANGFUSE_ENVIRONMENT", "DB_HOST", "REDIS_HOST", "JAVA_TOOL_OPTIONS"}:
                        item["value"] = "stale"
        before = copy.deepcopy(runtime)
        app = self.declared()[1]
        self.assertEqual(runtime, before)
        self.assertNotIn("helm", app["spec"]["source"])
        self.assertFalse(any(path.startswith("release/") for path in self.files))
        self.assertIn(app["spec"]["source"]["path"] + "/kustomization.yaml", self.files)
        for name, config in runtime_config(app).items():
            self.assertTrue(set(managed.get(name, ())).isdisjoint(item["name"] for item in config["env"]))
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                candidate = copy.deepcopy(app)
                if legacy:
                    self.add_stale_values(candidate)
                    with self.assertRaises(ValueError):
                        gitops.check_application(candidate)
                    continue
                gitops.check_application(candidate)
                for row in render_release(self.files, candidate):
                    if row["kind"] not in ("Deployment", "Rollout", "Job"):
                        continue
                    name = row["metadata"]["name"]
                    service = "ops-service" if row["kind"] == "Job" else name
                    if service not in managed:
                        continue
                    original = next(r for r in before["items"] if r["metadata"]["name"] == service)
                    previous = original["spec"]["template"]["spec"]["containers"][0]["env"]
                    template = row["spec"]["template"]
                    if row["kind"] == "Job":
                        self.assertEqual(template["metadata"]["labels"], {"app.kubernetes.io/name": "ops-service"})
                        self.assertEqual(template["spec"]["containers"][0]["command"][2:4],
                                         ["argo_release", name.split("-")[-1]])
                    public = managed[service]
                    for container in template["spec"]["containers"]:
                        actual = container["env"]
                        self.assertEqual(len(actual), len({item["name"] for item in actual}))
                        self.assertEqual(
                            [item for item in actual if item["name"] not in public],
                            [item for item in previous if item["name"] not in public],
                        )
                        self.assertCountEqual(
                            [item for item in actual if item["name"] in public],
                            [{"name": k, "value": v} for k, v in public.items()],
                        )

    def test_new_values_reach_an_existing_application_without_updating_private_values(self):
        app, _, _ = self.success()
        settings = copy.deepcopy(self.settings)
        settings["runtime"]["core-service"]["env"]["SERVER_SHUTDOWN"] = "immediate"
        settings["runtime"]["catalog-service"]["env"]["CUSTOM_PUBLIC_FLAG"] = "false"
        settings["runtime"]["ops-service"]["env"]["OPS_WEB_URL"] = "https://new.example.org"
        files = dict(self.source_files)
        for name in ("core-service", "catalog-service", "ops-service"):
            path = f"{gitops.APP_PATH}/overlays/eks/{name}/deployment-patch.yaml"
            patch = yaml.safe_load(files[path])
            env = patch["spec"]["template"]["spec"]["containers"][0]["env"]
            if name == "catalog-service":
                env.append({"name": "CUSTOM_PUBLIC_FLAG", "value": "false"})
            else:
                for entry in env:
                    if "value" in entry:
                        entry["value"] = settings["runtime"][name]["env"][entry["name"]]
            files[path] = yaml.safe_dump(patch).encode()
        sha = commit_tree(self.root, files)
        gitops.check_application(app)
        rendered = render_release(gitops.bundle(self.root, receipt(sha), TAG), app)
        checked = []
        for row in rendered:
            if row["kind"] not in ("Deployment", "Rollout", "Job"):
                continue
            name = row["metadata"]["name"]
            service = "ops-service" if row["kind"] == "Job" else name
            if service not in settings["services"]:
                continue
            for container in row["spec"]["template"]["spec"]["containers"]:
                checked.append((name, container["name"]))
                for key, value in settings["runtime"][service]["env"].items():
                    self.assertEqual(
                        [item for item in container["env"] if item["name"] == key],
                        [{"name": key, "value": value}],
                    )
        self.assertEqual(len(checked), 7)

    def test_single_writer_deployments_follow_their_database_nodes(self):
        deployments = {
            row["metadata"]["name"]: row for row in self.rows if row["kind"] in ("Deployment", "Rollout")
        }
        for name, database in (
            ("catalog-service", "catalog-mysql"),
            ("ops-service", "ops-mysql"),
        ):
            with self.subTest(service=name):
                row = deployments[name]
                self.assertEqual(row["spec"]["strategy"], {"type": "Recreate"})
                self.assertEqual(
                    row["spec"]["template"]["spec"]["affinity"],
                    {
                        "podAffinity": {
                            "requiredDuringSchedulingIgnoredDuringExecution": [
                                {
                                    "labelSelector": {
                                        "matchLabels": {"app.kubernetes.io/name": database}
                                    },
                                    "namespaces": ["govbiz-msa"],
                                    "topologyKey": "kubernetes.io/hostname",
                                }
                            ]
                        }
                    },
                )

    def test_database_affinity_excludes_http_and_release_hooks(self):
        for row in self.rows:
            if row["kind"] == "Job" or (
                row["kind"] in ("Deployment", "Rollout")
                and row["metadata"]["name"] in ("core-service", "ai-service")
            ):
                with self.subTest(kind=row["kind"], name=row["metadata"]["name"]):
                    self.assertNotIn("affinity", row["spec"]["template"]["spec"])

    def test_opted_in_release_shares_only_http_placement_from_tested_source(self):
        files = self.scaled_files
        sha = commit_tree(self.root, files)
        rendered = gitops.bundle(self.root, receipt(sha), TAG)
        rows = render_release(rendered)
        self.assertEqual(
            {r["metadata"]["name"] for r in rows if r["kind"] == "HorizontalPodAutoscaler"},
            {"core-service", "ai-service"},
        )
        for row in rows:
            if row["kind"] in ("Deployment", "Rollout", "Job"):
                http = row["metadata"]["name"] in ("core-service", "ai-service")
                pool = (
                    "observability"
                    if row["metadata"]["name"] == "evaluation-runner"
                    else "application"
                )
                self.assertEqual(
                    row["spec"]["template"]["spec"]["nodeSelector"],
                    {"govbiz.io/http-pool": "shared"}
                    if http else {"govbiz.io/workload-pool": pool},
                )
            if row["kind"] in ("Deployment", "Rollout"):
                if row["metadata"]["name"] in ("core-service", "ai-service"):
                    self.assertNotIn("replicas", row["spec"])
                    if row["metadata"]["name"] == "core-service":
                        self.assertEqual(row["kind"], "Rollout")
                        canary = row["spec"]["strategy"]["canary"]
                        self.assertEqual((canary["maxSurge"], canary["maxUnavailable"]), (0, 1))
                        self.assertIn("analysis", canary["steps"][-2])
                    else:
                        self.assertEqual(row["spec"]["strategy"], {
                            "type": "RollingUpdate",
                            "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1},
                        })
                    pod = row["spec"]["template"]["spec"]
                    self.assertNotIn("topologySpreadConstraints", pod)
                    self.assertEqual(pod["affinity"], {
                        "podAntiAffinity": {
                            "requiredDuringSchedulingIgnoredDuringExecution": [{
                                "labelSelector": row["spec"]["selector"],
                                "namespaces": ["govbiz-msa"],
                                "topologyKey": "kubernetes.io/hostname",
                            }],
                        },
                    })
                else:
                    self.assertEqual(row["spec"]["replicas"], 1)
                    self.assertNotIn("podAntiAffinity", row["spec"]["template"]["spec"].get("affinity", {}))
            if row["kind"] == "HorizontalPodAutoscaler":
                self.assertEqual(row["spec"]["minReplicas"], 2)
                self.assertEqual(row["spec"]["maxReplicas"], 3)
            if row["kind"] == "Job":
                self.assertNotIn("affinity", row["spec"]["template"]["spec"])

    def test_http_disruption_budgets_allow_node_removal_without_losing_every_replica(self):
        from infrastructure.gitops.scripts.release.app_manifests import check_eks_budgets

        rows = [row for row in self.rows if row["kind"] == "PodDisruptionBudget"]
        self.assertEqual(len(rows), 5)
        check_eks_budgets(rows)
        self.assertIn({"group": "policy", "kind": "PodDisruptionBudget"},
                      self.registration[0]["spec"]["namespaceResourceWhitelist"])
        with self.assertRaisesRegex(ValueError, "Missing"):
            check_eks_budgets(rows[1:])
        wrong = copy.deepcopy(rows)
        wrong[0]["spec"]["minAvailable"] = 0
        with self.assertRaisesRegex(ValueError, "disruption budget"):
            check_eks_budgets(wrong)
        for name in ("core-service", "ai-service"):
            matching = [
                row for row in rows
                if row["spec"]["selector"]["matchLabels"].get("app.kubernetes.io/name") == name
            ]
            self.assertEqual(len(matching), 1)
            self.assertEqual(matching[0]["metadata"]["namespace"], "govbiz-msa")
            self.assertEqual(matching[0]["spec"], {
                "minAvailable": 1,
                "selector": {"matchLabels": {
                    "app.kubernetes.io/name": name,
                    "app.kubernetes.io/instance": name,
                }},
            })

    def test_ci_rejects_a_single_replica_minimum(self):
        for name in ("core-service", "ai-service"):
            files = dict(self.scaled_files)
            path = f"{gitops.APP_PATH}/overlays/eks/{name}/hpa.yaml"
            hpa = yaml.safe_load(files[path])
            hpa["spec"]["minReplicas"] = 1
            files[path] = yaml.safe_dump(hpa).encode()
            with self.subTest(service=name), tempfile.TemporaryDirectory() as tmp:
                gitops.write_files(Path(tmp).resolve(), files)
                with self.assertRaisesRegex(ValueError, "at least two"):
                    check_overlay("eks", Path(tmp))

    def test_service_applications_reject_unexpected_comparison_exceptions(self):
        for name in gitops.ORDER:
            app = copy.deepcopy(rendered_units("eks")[gitops.APPS[name]][1])
            gitops.check_application(app)
            for field in ("/spec/replicas", "/spec/template"):
                with self.subTest(service=name, field=field), patch.dict(app["spec"], ignoreDifferences=[{
                    "group": "apps", "kind": "Deployment", "name": name, "jsonPointers": [field],
                }]):
                    with self.assertRaisesRegex(ValueError, "sync policy"):
                        gitops.check_application(app)
            app["spec"]["syncPolicy"]["syncOptions"].append("RespectIgnoreDifferences=true")
            with self.assertRaisesRegex(ValueError, "sync policy"):
                gitops.check_application(app)

    def test_sync_relies_on_argo_for_replica_drift_but_checks_images_and_source(self):
        settings = self.scaling_settings()
        app, record, deployments = self.success(settings)
        for name in gitops.ORDER:
            with self.subTest(service=name):
                current = self.live_app(app, gitops.APPS[name])
                row = copy.deepcopy(deployments[name])
                del row["spec"]["replicas"]
                self.assertTrue(gitops.synced(current, record, {name: row}, settings))
                with patch.dict(current["status"]["sync"], status="OutOfSync"):
                    self.assertFalse(gitops.synced(current, record, {name: row}, settings))
                    with patch.object(gitops, "kube", return_value=current):
                        with self.assertRaisesRegex(ValueError, "Recover the previous release"):
                            gitops.live_baseline("unused", name, {})
        for mutate in (
            lambda d: d["core-service"]["spec"]["template"]["metadata"].update(annotations={}),
            lambda d: d["core-service"]["spec"]["template"]["spec"]["containers"][0].update(image="old"),
        ):
            wrong = copy.deepcopy(deployments)
            mutate(wrong)
            self.assertFalse(gitops.synced(app, record, wrong, settings))

    def test_application_preserves_env_and_pvc_without_hiding_image_updates(self):
        project, app = self.declared()
        gitops.check_application(app)
        gitops.check_application(app)
        self.assertEqual(project["spec"]["clusterResourceWhitelist"], [])
        for row in render_release(self.files, app):
            if row["kind"] == "Job":
                self.assertIn(
                    {"name": "LANGFUSE_PUBLIC_KEY", "valueFrom": {"secretKeyRef": {
                        "name": "ops-langfuse", "key": "LANGFUSE_PUBLIC_KEY",
                    }}},
                    row["spec"]["template"]["spec"]["containers"][0]["env"],
                )
            if row["kind"] in ("Deployment", "Rollout"):
                for c in row["spec"]["template"]["spec"]["containers"]:
                    self.assertIn(c["image"], self.record["images"].values())
                if row["metadata"]["name"] == "core-service":
                    environment = row["spec"]["template"]["spec"]["containers"][0]["env"]
                    self.assertEqual(
                        [item for item in environment if item["name"] == gitops.DOCUMENT_JOBS_FLAG],
                        [{"name": gitops.DOCUMENT_JOBS_FLAG, "value": "true"}],
                    )
                    self.assertTrue(any(e["name"] == "ACCOUNT_JWT_SECRET" and "valueFrom" in e for e in environment))

    def add_stale_values(self, app):
        values = runtime_config(app)
        for name, config in values.items():
            managed = self.settings["runtime"].get(name, {}).get("env", {})
            config["env"].extend({"name": key, "value": "stale"} for key in managed)
        replace_config(app, values)

    def test_trace_environment_rejects_private_references_and_duplicate_names(self):
        invalid = [
            [{"name": "LANGFUSE_ENVIRONMENT", "valueFrom": {"secretKeyRef": {"name": "runtime", "key": "environment"}}}],
            [{"name": "LANGFUSE_ENVIRONMENT", "value": "development"}] * 2,
            [{"name": "LANGFUSE_ENVIRONMENT", "value": None}],
        ]
        for name in ("core-service", "ai-service", "ops-service"):
            for entries in invalid:
                rows = copy.deepcopy(self.rows)
                deployment = next(row for row in rows if row["kind"] in ("Deployment", "Rollout")
                                  and row["metadata"]["name"] == name)
                deployment["spec"]["template"]["spec"]["containers"][0]["env"].extend(entries)
                with self.subTest(name=name, entries=entries), self.assertRaises(ValueError):
                    gitops.validate_rendered_runtime(rows, gitops.git_references(self.settings["runtime"]), self.settings)

    def test_final_tag_still_checks_public_values_and_placement_before_argo_sync(self):
        for name, index, key in (
            ("core-service", 0, "LANGFUSE_ENVIRONMENT"),
            ("ai-service", 0, "LLMOPS_PROMPT_RELEASES_ENABLED"),
            ("ops-service", 0, "LLMOPS_PROMPT_RELEASES_ENABLED"),
            ("ops-service", 1, "LLMOPS_PROMPT_RELEASES_ENABLED"),
            ("ops-service", 1, "OPS_WEB_URL"),
            ("catalog-service", 0, None),
        ):
            rows = copy.deepcopy(self.rows)
            dep = next(r for r in rows if r["kind"] in ("Deployment", "Rollout") and r["metadata"]["name"] == name)
            pod = dep["spec"]["template"]["spec"]
            if key:
                env = pod["containers"][index]["env"]
                next(item for item in env if item["name"] == key)["value"] = "stale"
            else:
                pod["nodeSelector"] = {"pool": "wrong"}
            with self.subTest(name=name, index=index, key=key), self.assertRaisesRegex(ValueError, "preserve env"):
                gitops.validate_rendered_runtime(rows, gitops.git_references(self.settings["runtime"]), self.settings)

    def test_preserved_ops_trace_configuration_is_required_in_every_execution_path(self):
        for position, original in enumerate(self.rows):
            if original["kind"] != "Job" and original["metadata"]["name"] != gitops.OPS:
                continue
            if original["kind"] not in ("Deployment", "Rollout", "Job"):
                continue
            for index in range(len(original["spec"]["template"]["spec"]["containers"])):
                for key in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
                    rows = copy.deepcopy(self.rows)
                    container = rows[position]["spec"]["template"]["spec"]["containers"][index]
                    container["env"] = [entry for entry in container["env"] if entry["name"] != key]
                    with self.subTest(name=original["metadata"]["name"], index=index, key=key), self.assertRaisesRegex(
                        ValueError, "preserve env"
                    ):
                        gitops.validate_rendered_runtime(rows, gitops.git_references(self.settings["runtime"]), self.settings)

    def test_ops_trace_configuration_rejects_unsafe_sources_and_duplicates(self):
        changes = [
            {"name": "LANGFUSE_BASE_URL", "value": "https://public-langfuse.example"},
            {"name": "LANGFUSE_BASE_URL", "value": LANGFUSE_ORIGIN + "/api"},
            {"name": "LANGFUSE_SECRET_KEY", "value": "private-key-must-not-be-printed"},
            {"name": "LANGFUSE_PUBLIC_KEY", "valueFrom": {"secretKeyRef": {
                "name": "ops-runtime", "key": "LANGFUSE_PUBLIC_KEY",
            }}},
            {"name": "LANGFUSE_SECRET_KEY", "valueFrom": {"secretKeyRef": {
                "name": "ops-langfuse", "key": "OTHER_SECRET",
            }}},
            {"name": "LANGFUSE_SECRET_KEY", "valueFrom": {"secretKeyRef": {
                "name": "ops-langfuse", "key": "LANGFUSE_SECRET_KEY", "optional": True,
            }}},
        ]
        for changed in changes:
            rows = copy.deepcopy(self.rows)
            ops = next(row for row in rows if row["kind"] in ("Deployment", "Rollout") and row["metadata"]["name"] == gitops.OPS)
            container = ops["spec"]["template"]["spec"]["containers"][0]
            container["env"] = [
                changed if item["name"] == changed["name"] else item for item in container["env"]
            ]
            with self.subTest(entry=changed), self.assertRaises(ValueError):
                gitops.validate_rendered_runtime(rows, gitops.git_references(self.settings["runtime"]), self.settings)
        for position, row in enumerate(self.rows):
            if row["kind"] == "Job" or (row["kind"] in ("Deployment", "Rollout") and row["metadata"]["name"] == gitops.OPS):
                changed = copy.deepcopy(self.rows)
                env = changed[position]["spec"]["template"]["spec"]["containers"][0]["env"]
                env.append({"name": "LANGFUSE_BASE_URL", "value": LANGFUSE_ORIGIN})
                with self.subTest(name=row["metadata"]["name"]), self.assertRaisesRegex(ValueError, "Duplicate"):
                    gitops.validate_rendered_runtime(changed, gitops.git_references(self.settings["runtime"]), self.settings)

    def test_ops_trace_configuration_rejects_missing_environment(self):
        app, _, _ = self.success()
        remove_env(app, "ops-service")
        with self.assertRaisesRegex(ValueError, "overrides"):
            gitops.check_application(app)

    def test_broad_or_unknown_kustomize_targets_cannot_erase_valid_ops_configuration(self):
        for name in ("ops-.*", "ops-service-release-.*", "ops-sync", "ops-service-release", ""):
            app, _, _ = self.success()
            patch_for(app, "ops-service")["target"]["name"] = name
            with self.subTest(name=name), self.assertRaises(ValueError):
                gitops.check_application(app)

    def test_missing_preserved_ops_trace_configuration_stops_preflight(self):
        app, _, _ = self.success()
        values = runtime_config(app)
        config = values["ops-service"]
        config["env"] = [item for item in config["env"] if not item["name"].startswith("LANGFUSE_")]
        replace_config(app, values)
        with (
            patch.object(gitops, "connect"),
            patch.object(gitops, "kube", return_value=app) as kube,
            patch.object(gitops.subprocess, "run") as run,
            self.assertRaisesRegex(ValueError, "overrides"),
        ):
            gitops.preflight()
        kube.assert_called_once_with("argocd", "application", "govbiz-ops")
        run.assert_not_called()

    def test_kustomize_rejects_missing_claim_missing_values_and_unsafe_parameters(self):
        for mutate in (
            lambda v: v.clear(),
            lambda v: v.pop(),
            lambda v: v[-1].update(value=""),
            lambda v: v.append({"op": "add", "path": "/spec/template/spec/containers/0/image",
                                "value": "other"}),
        ):
            app, _, _ = self.success()
            patch = patch_for(app, "evaluation-runner")
            operations = json.loads(patch["patch"])
            mutate(operations)
            patch["patch"] = json.dumps(operations)
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                render_release(self.files, app)
        app, _, _ = self.success()
        values = runtime_config(app)
        values["ops-service"]["env"].append({"name": "LANGFUSE_BASE_URL", "value": LANGFUSE_ORIGIN})
        replace_config(app, values)
        with self.assertRaises(ValueError):
            gitops.check_application(app)

    def test_final_render_checks_hooks_as_well_as_deployments_before_publication(self):
        app, _, _ = self.success()
        values = runtime_config(app)
        rows = render_release(self.files, app)
        gitops.validate_rendered_runtime(rows, values, self.settings)
        for name in ("ops-service-release-prepare", "evaluation-runner-release-resume"):
            changed = copy.deepcopy(rows)
            job = next(r for r in changed if r["metadata"]["name"] == name)
            for missing in ("LANGFUSE_ENVIRONMENT", "LANGFUSE_PUBLIC_KEY"):
                container = job["spec"]["template"]["spec"]["containers"][0]
                original = container["env"]
                container["env"] = [e for e in original if e["name"] != missing]
                with self.subTest(name=name, missing=missing), self.assertRaises(ValueError):
                    gitops.validate_rendered_runtime(changed, values, self.settings)
                container["env"] = original

    def test_live_evaluation_switch_and_rollback_preserve_runner_references(self):
        profiles = {}
        for live in (False, True):
            files = self.source_files.copy()
            for service in (gitops.OPS, gitops.RUNNER):
                path = f"{gitops.EKS_OVERLAYS}/{service}/kustomization.yaml"
                cfg = yaml.safe_load(files[path])
                cfg["components"] = ["live"] if live else []
                files[path] = yaml.safe_dump(cfg).encode()
            sha = commit_tree(self.root, files)
            settings = gitops.source_inputs(self.root, sha, gitops.ORDER, "kubectl")[2]
            gates = gitops.release_settings(self.root, sha)
            self.assertEqual(gates["runtime"][gitops.RUNNER]["env"]["LLMOPS_LIVE_ENABLED"], str(live).lower())
            rows = render_release(gitops.bundle(self.root, receipt(sha), TAG))
            values = gitops.git_references(settings["runtime"])
            gitops.validate_rendered_runtime(rows, values, settings)
            runner = settings["runtime"]["evaluation-runner"]
            self.assertEqual(runner["env"]["LLMOPS_LIVE_ENABLED"], str(live).lower())
            self.assertEqual(runner["existingClaim"], "restored-results")
            self.assertEqual("OPENAI_API_KEY" in [e["name"] for e in runner["references"]], live)
            policy, = [r for r in rows if r["kind"] == "NetworkPolicy"]
            rules = policy["spec"]["egress"]
            self.assertEqual(len(rules), 4 + int(live))
            self.assertEqual(policy["metadata"]["name"], "evaluation-runner")
            profiles[live] = settings, rows, rules
        off, _, internal = profiles[False]
        on, live_rows, rules = profiles[True]
        self.assertEqual(rules[:-1], internal)
        self.assertEqual(rules[-1]["ports"], [{"port": 443, "protocol": "TCP"}])
        for live, (_, rows, _) in profiles.items():
            check_eks_bindings(rows, live)
            with self.assertRaisesRegex(ValueError, "Secret"):
                check_eks_bindings(rows, not live)
        with self.assertRaisesRegex(ValueError, "network peers"):
            check_eks_runner(live_rows, off["runtime"])
        with self.assertRaisesRegex(ValueError, "network peers"):
            check_eks_runner(profiles[False][1], on["runtime"])
        wrong = copy.deepcopy(on["runtime"])
        wrong["ops-service"]["env"]["LLMOPS_LIVE_FORCE_DISABLED"] = "true"
        with self.assertRaisesRegex(ValueError, "flags"):
            check_eks_runner(live_rows, wrong)
        wrong = copy.deepcopy(on["runtime"])
        refs = wrong["evaluation-runner"]["references"]
        next(e for e in refs if e["name"] == "OPENAI_API_KEY")["valueFrom"]["secretKeyRef"]["name"] = "wrong"
        with self.assertRaisesRegex(ValueError, "Secret"):
            check_eks_runner(live_rows, wrong)
        rules[-1]["to"][0]["ipBlock"]["except"].remove("169.254.0.0/16")
        with self.assertRaisesRegex(ValueError, "network peers"):
            check_eks_runner(live_rows, on["runtime"])

    def test_argo_owns_binding_env_and_placement_drift_without_reading_old_source(self):
        app, record, deployments = self.success()
        pod = deployments["catalog-service"]["spec"]["template"]["spec"]
        pod["nodeSelector"] = {"pool": "old"}
        runner = deployments[gitops.RUNNER]["spec"]["template"]["spec"]
        runner["volumes"][0]["persistentVolumeClaim"]["claimName"] = "other"
        ref = next(e for e in pod["containers"][0]["env"] if "valueFrom" in e)
        ref["valueFrom"]["secretKeyRef"]["name"] = "other"
        env = deployments["ops-service"]["spec"]["template"]["spec"]["containers"][1]["env"]
        next(item for item in env if item["name"] == "OPS_WEB_URL")["value"] = "stale"
        env.append({"name": "EXTRA_PUBLIC_FLAG", "value": "old"})
        with (
            patch.object(gitops, "kube", side_effect=lambda ns, *args: self.live_app(app, args[1]) if ns == "argocd" else deployments[args[1]]),
            patch.object(gitops, "release_settings", side_effect=AssertionError("unexpected source lookup")),
        ):
            gitops.check_installation()
            self.assertTrue(gitops.synced(app, record, deployments, self.settings))
            app["status"]["sync"]["status"] = "OutOfSync"
            self.assertFalse(gitops.synced(app, record, deployments, self.settings))
            with self.assertRaisesRegex(ValueError, "Recover"):
                gitops.live_baseline("govbiz-msa", "catalog-service", {})

    def test_missing_private_environment_cannot_revert_to_portfolio_defaults(self):
        app, _, _ = self.success()
        for name in ("core-service", "catalog-service", "ai-service"):
            wrong = copy.deepcopy(app)
            remove_env(wrong, name)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "overrides"):
                gitops.check_application(wrong)

    def test_document_jobs_policy_is_enforced_in_the_eks_settings(self):
        settings = copy.deepcopy(self.settings)
        settings["runtime"]["core-service"]["env"][gitops.DOCUMENT_JOBS_FLAG] = "false"
        with self.assertRaisesRegex(ValueError, "Enable document jobs"):
            check_eks_settings(settings)

    def test_required_public_keys_cannot_silently_fall_back_to_private_values(self):
        for name, key in (
            ("ai-service", "LANGFUSE_ENABLED"),
            ("ops-service", "LLMOPS_PROMPT_RELEASES_ENABLED"),
            ("core-service", "LANGFUSE_ENVIRONMENT"),
        ):
            settings = copy.deepcopy(self.settings)
            del settings["runtime"][name]["env"][key]
            with self.subTest(name=name, key=key), self.assertRaisesRegex(ValueError, "Missing EKS"):
                check_eks_settings(settings)

    def test_paid_evaluation_gates_remain_checked_after_sync(self):
        for name, key in ((gitops.OPS, "LLMOPS_LIVE_FORCE_DISABLED"), (gitops.RUNNER, "LLMOPS_LIVE_ENABLED")):
            app, record, deployments = self.success()
            env = deployments[name]["spec"]["template"]["spec"]["containers"][0]["env"]
            next(item for item in env if item["name"] == key)["value"] = "unexpected"
            with self.subTest(service=name):
                self.assertFalse(gitops.synced(app, record, deployments))

    def test_live_disabled_document_jobs_block_preflight_and_success(self):
        app, record, deployments = self.success()
        environment = deployments["core-service"]["spec"]["template"]["spec"]["containers"][0]["env"]
        next(item for item in environment if item["name"] == gitops.DOCUMENT_JOBS_FLAG)["value"] = "false"
        self.assertFalse(gitops.synced(app, record, deployments))
        with (
            patch.object(gitops, "connect"),
            patch.object(gitops, "kube", side_effect=lambda ns, *args: self.live_app(app, args[1]) if ns == "argocd" else deployments[args[1]]),
            patch.object(gitops.subprocess, "run") as run,
        ):
            with self.assertRaisesRegex(ValueError, "document jobs to be enabled"):
                gitops.preflight()
            run.assert_not_called()

    def test_receipt_rejects_wrong_revision_registry_and_target(self):
        gitops.validate_record(self.record, self.sha, ENV)
        for mutate in (
            lambda r: r.update(sourceSha="c" * 40),
            lambda r: r.update(account="999999999999"),
            lambda r: r["images"].pop("evaluation-runner"),
            lambda r: r["images"].update({"core-service": "evil/image:latest"}),
        ):
            record = copy.deepcopy(self.record)
            mutate(record)
            with self.assertRaises(ValueError):
                gitops.validate_record(record, self.sha, ENV)

    def test_argo_decides_rollout_health_and_hook_success(self):
        app, record, deployments = self.success()
        operation = app["status"]["operationState"]
        # No per-hook phase or live Deployment status is needed for a successful sync.
        deployments["core-service"]["status"] = {"observedGeneration": 1, "readyReplicas": 0}
        self.assertTrue(gitops.synced(app, record, deployments))
        for phase in ("Failed", "Error"):
            operation["phase"] = phase
            with self.subTest(phase=phase), self.assertRaisesRegex(ValueError, "Argo sync failed"):
                gitops.synced(app, record, deployments)

    def test_expected_job_must_be_present_as_the_correct_hook(self):
        for index in (0, 1):
            for change in ({"kind": "Pod"}, {"hookType": "Sync"}, {"name": "other-job"}, {}):
                app, record, deployments = self.success()
                job = app["status"]["operationState"]["syncResult"]["resources"][index]
                if change:
                    job.update(change)
                else:
                    job.pop("hookType")
                with self.subTest(index=index, change=change):
                    self.assertFalse(gitops.synced(app, record, deployments))

    def test_exact_revision_both_hooks_health_and_every_image_are_required(self):
        app, record, deployments = self.success()
        self.assertTrue(gitops.synced(app, record, deployments))
        for mutate in (
            lambda a, d: a["status"]["sync"].update(revision="c" * 40),
            lambda a, d: a["status"]["health"].update(status="Degraded"),
            lambda a, d: a["status"]["operationState"]["syncResult"]["resources"].pop(),
            lambda a, d: a.update(operation={"sync": {}}),
            lambda a, d: a["status"]["health"].update(status="Progressing"),
            lambda a, d: a["status"]["operationState"].update(phase="Running"),
            lambda a, d: a["status"]["operationState"]["syncResult"].update(revision="c" * 40),
            lambda a, d: d["ops-service"]["spec"]["template"]["spec"]["containers"][1].update(
                image="wrong"
            ),
            lambda a, d: d["evaluation-runner"]["spec"]["template"]["spec"]["containers"][0].update(
                image="wrong"
            ),
        ):
            app, record, deployments = self.success()
            mutate(app, deployments)
            self.assertFalse(gitops.synced(app, record, deployments))
        app["status"]["operationState"]["phase"] = "Failed"
        with self.assertRaisesRegex(ValueError, "Argo sync failed"):
            gitops.synced(app, record, deployments)

    def test_override_cannot_mask_the_tested_image(self):
        app, _, _ = self.success()
        item = patch_for(app, "core-service")
        item["patch"] = json.dumps(json.loads(item["patch"]) + [{
            "op": "add", "path": "/spec/template/spec/containers/0/image", "value": "old/image:latest",
        }])
        with self.assertRaisesRegex(ValueError, "overrides"):
            gitops.check_application(app)
        for override in ("images", "replicas", "components", "namespace", "namePrefix"):
            app, _, _ = self.success()
            app["spec"]["source"]["kustomize"] = {override: "spoofed"}
            with self.subTest(override=override), self.assertRaisesRegex(ValueError, "overrides"):
                gitops.check_application(app)
        app, _, _ = self.success()
        app["spec"]["syncPolicy"]["syncOptions"].append("Replace=true")
        with self.assertRaisesRegex(ValueError, "sync policy"):
            gitops.check_application(app)

    def test_eks_tags_are_immutable_and_rechecked_before_push(self):
        calls = []

        def git(root, *args):
            calls.append(args)
            return b""

        gate = Mock()
        with (
            patch.object(local_release, "git_bytes", side_effect=git),
            patch.object(local_release, "commit_tree", return_value="b" * 40),
        ):
            revision = gitops.publish_tag(
                self.root,
                gitops.Fork(gitops.release.SOURCE),
                self.sha,
                TAG,
                self.files,
                gate,
                tag_prefix=gitops.TAG_PREFIX,
            )
            self.assertEqual(revision, "b" * 40)
            gate.assert_called_once_with()
            self.assertEqual(calls[-1][-1], revision + ":refs/tags/" + TAG)
            self.assertNotIn("--force", calls[-1])
            calls.clear()
            gate.side_effect = ValueError("CI changed")
            with self.assertRaisesRegex(ValueError, "CI changed"):
                gitops.publish_tag(
                    self.root,
                    gitops.Fork(gitops.release.SOURCE),
                    self.sha,
                    TAG,
                    self.files,
                    gate,
                    tag_prefix=gitops.TAG_PREFIX,
                )
            self.assertFalse(any(c[0] == "push" for c in calls))
        with (
            patch.object(
                local_release, "git_bytes", return_value=("b" * 40 + "\trefs/tags/" + TAG).encode()
            ),
            patch.object(local_release, "tracked_files", return_value={"different": b"input"}),
            self.assertRaisesRegex(ValueError, "different contents"),
        ):
            gitops.publish_tag(
                self.root,
                gitops.Fork(gitops.release.SOURCE),
                self.sha,
                TAG,
                self.files,
                Mock(),
                tag_prefix=gitops.TAG_PREFIX,
            )

    def test_publication_rechecks_ci_ecr_and_argo_operation_before_writing_receipt(self):
        env = {**ENV, "GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1"}
        for failure in (None, "ci", "ecr", "operation"):
            app, _, deployments = self.success()
            if failure == "operation":
                app["operation"] = {"sync": {}}
            checks = 0

            def check(sha, *, evidence, failure=failure):
                nonlocal checks
                checks += 1
                evidence.append({"runId": 2 if failure == "ci" and checks == 2 else 1})

            def tag(root, fork, sha, name, files, recheck, *, tag_prefix):
                self.assertEqual(json.loads(files["source-checks.json"]), [{"runId": 1}])
                recheck()
                return "b" * 40

            with (
                self.subTest(failure=failure),
                tempfile.TemporaryDirectory() as temp,
                patch.dict(os.environ, env),
                patch.object(gitops, "ROOT", self.root),
                patch.object(gitops.release, "check", side_effect=check),
                patch.object(
                    gitops.release,
                    "digest",
                    return_value="sha256:" + ("c" if failure == "ecr" else "a") * 64,
                ),
                patch.object(gitops, "kube", side_effect=lambda ns, *args: (
                    self.live_app(app, args[1]) if ns == "argocd" else deployments[args[1]]
                )),
                patch.object(gitops, "selection", return_value=self.record["selection"]),
                patch.object(gitops, "bundle", return_value=dict(self.files)),
                patch.object(gitops, "publish_tag", side_effect=tag),
            ):
                path = Path(temp) / "receipt.json"
                path.write_text(json.dumps(self.record))
                if failure:
                    with self.assertRaisesRegex(
                        ValueError, {"ci": "CI evidence changed", "ecr": "ECR receipt differs",
                                     "operation": "Finish the existing Argo operation"}[failure]
                    ):
                        gitops.publish(self.sha, path)
                    self.assertEqual(json.loads(path.read_text()), self.record)
                else:
                    gitops.publish(self.sha, path)
                    self.assertEqual(json.loads(path.read_text())["gitopsRevision"], "b" * 40)

    def test_bootstrap_is_dispatch_only_and_rejects_any_live_workload(self):
        with patch.dict(os.environ, EKS_RELEASE_TARGET="bootstrap", GITHUB_EVENT_NAME="workflow_run"):
            with self.assertRaisesRegex(ValueError, "explicit dispatch"):
                gitops.bootstrap_release()
        with patch.dict(os.environ, EKS_RELEASE_TARGET="bootstrap", GITHUB_EVENT_NAME="workflow_dispatch"):
            for index in range(10):
                live = [None] * 10
                live[index] = {"metadata": {"name": "existing"}}
                with patch.object(gitops, "kube", side_effect=live), self.assertRaisesRegex(ValueError, "First release"):
                    gitops.check_installation()
            with patch.object(gitops, "kube", return_value=None) as get:
                self.assertIsNone(gitops.check_installation())
                self.assertEqual(get.call_count, 10)

    def test_bootstrap_waits_for_registration_then_verifies_exact_release(self):
        app, record, deployments = self.success()
        apps = {name: self.live_app(app, name) for name in gitops.APPS.values()}
        core = iter([None, apps["govbiz-core"]])

        def responses(namespace, kind, name):
            if kind in ("deployment", "rollouts.argoproj.io"):
                return deployments[name]
            return next(core) if name == "govbiz-core" else apps[name]

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, ENV, EKS_RELEASE_TARGET="bootstrap", GITHUB_EVENT_NAME="workflow_dispatch"),
            patch.object(gitops, "ROOT", self.root),
            patch.object(gitops, "connect"),
            patch.object(gitops.release, "check") as ci,
            patch.object(gitops.release.gate, "api", return_value={"object": {"sha": self.sha}}),
            patch.object(gitops, "kube", side_effect=responses),
            patch.object(gitops, "time", Mock(monotonic=Mock(side_effect=[0, 1] + [5900] * 5), sleep=Mock())) as clock,
        ):
            path = Path(tmp) / "receipt.json"
            path.write_text(json.dumps(record))
            gitops.wait(self.sha, path)
            clock.sleep.assert_called_once_with(15)
            self.assertEqual(ci.call_count, 2)

    def test_first_install_uses_git_and_requires_all_five_workloads_absent(self):
        app = self.declared()[1]
        self.assertEqual(app["spec"]["source"]["targetRevision"], ">=1.0.0 <2.0.0")
        apps = [self.live_app(app, n) for n in gitops.APPS.values()]
        for rows in ([None] * 5, [{"kind": "Deployment"}] + [None] * 4):
            with patch.object(gitops, "kube", side_effect=apps + rows), self.assertRaisesRegex(ValueError, "Incomplete"):
                gitops.check_installation()
        apps[0]["status"] = {"history": [{"id": 1}]}
        with patch.object(gitops, "kube", side_effect=apps + [None] * 5), self.assertRaisesRegex(ValueError, "Incomplete"):
            gitops.check_installation()

    def test_missing_deployment_waits_but_read_errors_propagate(self):
        app, record, deployments = self.success()
        deployments["core-service"] = None
        self.assertFalse(gitops.synced(app, record, deployments))
        with patch.object(gitops.release, "run", return_value=Mock(stdout="")) as run:
            self.assertIsNone(gitops.kube("govbiz-msa", "deployment", "core-service"))
            self.assertIn("--ignore-not-found", run.call_args.args)
        with patch.object(gitops.release, "run", side_effect=subprocess.CalledProcessError(1, "kubectl")):
            with self.assertRaises(subprocess.CalledProcessError):
                gitops.kube("govbiz-msa", "deployment", "core-service")

    def test_permission_probes_are_bounded_parallel_and_complete(self):
        from threading import Lock
        barrier = Barrier(4, timeout=5)
        lock = Lock()
        probes = set()
        def denied(args, **kwargs):
            with lock:
                probes.add(tuple(args))
                first = len(probes) <= 4
            if first:
                barrier.wait()
            return subprocess.CompletedProcess(args, 1, stdout="no")
        with (patch.object(gitops, "connect"), patch.object(gitops, "check_installation"),
              patch.object(gitops.subprocess, "run", side_effect=denied),
              patch.object(gitops, "ThreadPoolExecutor", wraps=gitops.ThreadPoolExecutor) as pool):
            gitops.preflight()
            pool.assert_called_once_with(max_workers=4)
        self.assertEqual(len(probes), 49)
        self.assertEqual(sum("--subresource=scale" in probe for probe in probes), 15)

    def test_preflight_refuses_legacy_codebuild_writer(self):
        app, _, _ = self.success()
        for result, ok in (
            (Mock(returncode=0, stdout="yes\n"), False),
            (Mock(returncode=1, stdout="no\n"), True),
            (Mock(returncode=1, stdout=""), False),
        ):
            with (
                patch.object(gitops, "connect"),
                patch.object(
                    gitops,
                    "kube",
                    side_effect=lambda ns, *args: (
                        self.live_app(app, args[1]) if ns == "argocd" else self.success()[2][args[1]]
                    ),
                ),
                patch.object(gitops.subprocess, "run", return_value=result),
            ):
                if ok:
                    gitops.preflight()
                else:
                    with self.assertRaises(ValueError):
                        gitops.preflight()

    def test_preflight_only_requires_positive_replica_counts_for_all_services(self):
        settings = self.scaling_settings()
        app, _, deployments = self.success(settings)
        with (
            patch.object(gitops, "connect"),
            patch.object(
                gitops,
                "kube",
                side_effect=lambda namespace, *args: (
                    self.live_app(app, args[1]) if namespace == "argocd" else deployments[args[1]]
                ),
            ),
            patch.object(gitops.subprocess, "run", return_value=Mock(returncode=1, stdout="no\n")),
        ):
            gitops.preflight()
            for name in gitops.ORDER:
                spec = deployments[name]["spec"]
                for replicas in (1, 4):
                    with self.subTest(service=name, replicas=replicas), patch.dict(spec, replicas=replicas):
                        gitops.check_installation()
                for replicas in (0, None, True, -1):
                    with self.subTest(service=name, replicas=replicas), patch.dict(spec, replicas=replicas):
                        with self.assertRaisesRegex(ValueError, "stopped"):
                            gitops.check_installation()

    @patch.object(gitops, "point_services", return_value=None)
    def test_timeout_and_superseded_main_do_not_report_success(self, point):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, ENV):
            _, record, _ = self.success()
            path = Path(temp) / "receipt.json"
            path.write_text(json.dumps(record))
            with (
                patch.object(gitops, "ROOT", self.root),
                patch.object(gitops, "connect"),
                patch.object(gitops.release, "check") as check,
            ):
                with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_TIMEOUT"):
                    gitops.wait(self.sha, path, timeout=0)
                check.side_effect = ValueError("Source superseded; deploy the latest tested main")
                with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "SOURCE_SUPERSEDED"):
                    gitops.wait(self.sha, path)

    def wait_cli(self, *, check=None, kube=None, source=None, app=None, timeout=1200):
        ready_app, record, deployments = self.success()
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.dict(os.environ, ENV),
            patch.object(gitops, "ROOT", self.root),
            patch.object(gitops, "connect"),
            patch.object(gitops, "point_services"),
            patch.object(gitops.release, "check", side_effect=check) as ci,
            patch.object(gitops.release.gate, "api", side_effect=source,
                         return_value={"object": {"sha": self.sha}}),
            patch.object(gitops, "kube", side_effect=kube or (
                lambda namespace, *args: self.live_app(app or ready_app, args[1]) if namespace == "argocd" else deployments[args[1]]
            )),
            patch.object(gitops, "time", Mock(monotonic=gitops.time.monotonic, sleep=Mock())) as clock,
            redirect_stdout(stdout), redirect_stderr(stderr),
        ):
            path = Path(temp) / "receipt.json"
            path.write_text(json.dumps(record))
            with patch.object(gitops, "main", side_effect=lambda: gitops.wait(self.sha, path, timeout)):
                result = gitops.cli()
            clock.sleep.assert_not_called()  # Do not intercept subprocess polling in the shared time module.
        return result, stdout.getvalue(), stderr.getvalue(), ci.call_count

    def test_final_ci_rate_limit_is_distinct_from_successful_argo_sync(self):
        secret = "private-credential-must-not-appear"
        error = subprocess.CalledProcessError(
            1, ["gh", "api", "private-url?token=" + secret],
            output=secret, stderr="gh: API rate limit exceeded " + secret + " (HTTP 403)",
        )
        result, stdout, stderr, calls = self.wait_cli(check=[None, error])
        self.assertEqual(result, 1)
        self.assertEqual(calls, 2)
        self.assertEqual(json.loads(stdout), {
            "event": "eks_gitops_checkpoint", "stage": "wait.argo_verified",
        })
        self.assertEqual(json.loads(stderr), {
            "event": "eks_gitops_error", "stage": "wait.final_ci",
            "error_type": "CalledProcessError", "code": "RATE_LIMITED",
            "tool": "gh", "exit_code": 1, "http_status": 403,
        })
        self.assertNotIn(secret, stdout + stderr)
        self.assertNotIn("selected workloads", stdout)

    def test_github_query_and_changed_main_stop_before_success(self):
        for error, code, error_type in (
            (subprocess.CalledProcessError(1, ["gh", "api"], stderr="gh: unavailable (HTTP 503)"),
             "REMOTE_SERVER_ERROR", "CalledProcessError"),
            (lambda _: {"object": {"sha": "c" * 40}}, "SOURCE_SUPERSEDED", "ValueError"),
        ):
            with self.subTest(code=code):
                result, stdout, stderr, calls = self.wait_cli(source=error)
                diagnostic = json.loads(stderr)
                self.assertEqual((result, calls, stdout), (1, 1, ""))
                self.assertEqual(diagnostic["stage"], "wait.source")
                self.assertEqual(diagnostic["code"], code)
                self.assertEqual(diagnostic["error_type"], error_type)

    def test_kubernetes_errors_identify_the_resource_without_command_output(self):
        app, _, deployments = self.success()
        secret = "private-runtime-value"
        for target, error, stage, code in (
            ("govbiz-ops", subprocess.CalledProcessError(
                1, ["kubectl", "get", "application", secret], output=secret,
                stderr="Error from server (Forbidden): " + secret,
            ), "wait.application", "ACCESS_DENIED"),
            ("core-service", subprocess.TimeoutExpired(
                ["kubectl", "get", "deployment", secret], 20, output=secret, stderr=secret,
            ), "wait.deployment", "COMMAND_TIMEOUT"),
        ):
            def kube(namespace, *args):
                if args[1] == target:
                    raise error
                return self.live_app(app, args[1]) if namespace == "argocd" else deployments[args[1]]

            with self.subTest(resource=target):
                result, stdout, stderr, calls = self.wait_cli(kube=kube)
                diagnostic = json.loads(stderr)
                self.assertEqual((result, calls, stdout), (1, 1, ""))
                self.assertEqual(diagnostic["stage"], stage)
                self.assertEqual(diagnostic["resource"], target)
                self.assertEqual(diagnostic["code"], code)
                self.assertNotIn(secret, stderr)

    def test_argo_failure_and_timeout_remain_failed_and_skip_final_ci(self):
        app, _, _ = self.success()
        app["status"]["operationState"]["phase"] = "Failed"
        app["status"]["operationState"]["message"] = "secret-in-hook-error"
        for options, stage, code in (
            ({"app": app}, "wait.verify", "ARGO_SYNC_FAILED"),
            ({"timeout": 0}, "wait.timeout", "ARGO_SYNC_TIMEOUT"),
        ):
            with self.subTest(code=code):
                result, stdout, stderr, calls = self.wait_cli(**options)
                diagnostic = json.loads(stderr)
                self.assertEqual((result, calls, stdout), (1, 1, ""))
                self.assertEqual((diagnostic["stage"], diagnostic["code"]), (stage, code))
                self.assertNotIn("secret-in-hook-error", stderr)

    def test_success_still_requires_final_ci_and_reports_a_checkpoint(self):
        result, stdout, stderr, calls = self.wait_cli()
        self.assertEqual((result, stderr, calls), (0, "", 2))
        self.assertEqual(json.loads(stdout.splitlines()[0])["stage"], "wait.argo_verified")
        self.assertIn("selected workloads", stdout)

    def test_ci_policy_rejection_at_either_gate_cannot_report_success(self):
        error = ValueError("Required CI is not ready: ci_run_changed:infra-ci.yml")
        for effects, stage in (([error], "wait.initial_ci"), ([None, error], "wait.final_ci")):
            with self.subTest(stage=stage):
                result, stdout, stderr, calls = self.wait_cli(check=effects)
                diagnostic = json.loads(stderr)
                self.assertEqual((result, calls), (1, len(effects)))
                self.assertEqual(diagnostic["stage"], stage)
                self.assertEqual(diagnostic["code"], "REQUIRED_CI_NOT_READY")
                self.assertEqual(diagnostic["reason"], "ci_run_changed")
                self.assertEqual(diagnostic["workflow"], "infra-ci.yml")
                self.assertNotIn("selected workloads", stdout)


class EksGitOpsDiagnosticRedactionTests(unittest.TestCase):
    def test_unexpected_failure_outside_a_stage_is_also_redacted(self):
        stderr = io.StringIO()
        with patch.object(gitops, "main", side_effect=RuntimeError("private-secret")), redirect_stderr(stderr):
            self.assertEqual(gitops.cli(), 1)
        self.assertEqual(json.loads(stderr.getvalue()), {
            "event": "eks_gitops_error", "stage": "cli",
            "error_type": "RuntimeError", "code": "UNEXPECTED_ERROR",
        })

    def test_raw_errors_never_escape_the_cli_and_nested_stages_keep_the_origin(self):
        secret = "private-value\n::error::injected-message"
        for error, code in (
            (ValueError(secret), "VALIDATION_REJECTED"),
            (KeyError(secret), "MISSING_FIELD"),
            (TypeError(secret), "INVALID_TYPE"),
            (RuntimeError(secret), "UNEXPECTED_ERROR"),
            (PermissionError(13, secret, secret), "OS_ERROR"),
            (json.JSONDecodeError(secret, secret, 0), "INVALID_JSON"),
            (yaml.YAMLError(secret), "INVALID_YAML"),
            (subprocess.CalledProcessError(1, ["kubectl", secret], output=secret, stderr=secret),
             "COMMAND_FAILED"),
        ):
            def fail():
                with gitops.diagnostic_stage("wait"):
                    with gitops.diagnostic_stage("wait.settings"):
                        raise error

            stdout, stderr = io.StringIO(), io.StringIO()
            with self.subTest(code=code), patch.object(gitops, "main", side_effect=fail), redirect_stdout(stdout), redirect_stderr(stderr):
                self.assertEqual(gitops.cli(), 1)
            diagnostic = json.loads(stderr.getvalue())
            self.assertEqual(diagnostic["stage"], "wait.settings")
            self.assertEqual(diagnostic["code"], code)
            self.assertEqual(stdout.getvalue(), "")
            self.assertNotIn(secret, stderr.getvalue())
            self.assertNotIn("injected-message", stderr.getvalue())
            self.assertNotIn("Traceback", stderr.getvalue())

    def test_http_status_and_ci_reasons_are_allowlisted(self):
        for status, code in ((401, "ACCESS_DENIED"), (403, "ACCESS_DENIED"),
                             (429, "RATE_LIMITED"), (500, "REMOTE_SERVER_ERROR"),
                             (404, "HTTP_ERROR")):
            error = subprocess.CalledProcessError(
                1, ["gh", "api", "private"], stderr=f"gh: private details (HTTP {status})".encode(),
            )
            diagnostic = gitops.failure_diagnostic("wait.final_ci", error)
            self.assertEqual((diagnostic["http_status"], diagnostic["code"]), (status, code))
            self.assertNotIn("private", json.dumps(diagnostic))
        for reason, visible in (("ci_run_changed:infra-ci.yml", True),
                                ("private:infra-ci.yml", False),
                                ("ci_run_changed:private-secret", False)):
            diagnostic = gitops.failure_diagnostic(
                "wait.final_ci", ValueError("Required CI is not ready: " + reason),
            )
            self.assertEqual(diagnostic["code"], "REQUIRED_CI_NOT_READY")
            self.assertEqual("workflow" in diagnostic, visible)
            self.assertNotIn("private", json.dumps(diagnostic))

    def test_real_cli_rejects_invalid_private_plan_without_a_traceback(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "private-plan.json"
            path.write_text("private-secret-invalid-json")
            result = subprocess.run(
                [sys.executable, "-B", str(ROOT / "infrastructure/eks/scripts/gitops.py"),
                 "deploy", "--sha", "a" * 40, "--plan", str(path), "--receipt", str(path.parent / "receipt.json")],
                text=True, capture_output=True, timeout=10,
            )
            with self.assertRaises(gitops.GitOpsDiagnosticError) as error:
                gitops.wait("a" * 40, path)
            self.assertEqual(error.exception.details["stage"], "wait.receipt")
            self.assertEqual(error.exception.details["code"], "INVALID_JSON")
            self.assertNotIn("private-secret", str(error.exception))
            self.assertNotIn(str(path), str(error.exception))
        self.assertEqual(result.returncode, 1)
        diagnostic = json.loads(result.stderr)
        self.assertEqual((diagnostic["stage"], diagnostic["code"]), ("deploy", "INVALID_JSON"))
        self.assertEqual(result.stdout, "")
        self.assertNotIn("private-secret", result.stderr)
        self.assertNotIn(str(path), result.stderr)


class EksArgoDashboardTests(unittest.TestCase):
    def setUp(self):
        self.rows = gitops.build(ROOT / "infrastructure/gitops/argocd/dashboard")
        self.resources = {row["kind"]: row for row in self.rows}

    def test_installation_cannot_overwrite_core_or_application_resources(self):
        server_kinds = {
            "ServiceAccount",
            "Role",
            "RoleBinding",
            "ClusterRole",
            "ClusterRoleBinding",
            "Deployment",
            "Service",
        }
        expected = {(kind, "argocd-server") for kind in server_kinds}
        expected.add(("NetworkPolicy", "argocd-server-ingress"))
        self.assertEqual(len(self.rows), len(expected))
        self.assertEqual(
            {(row["kind"], row["metadata"]["name"]) for row in self.rows}, expected
        )
        for row in self.rows:
            if row["kind"] not in {"ClusterRole", "ClusterRoleBinding"}:
                self.assertEqual(row["metadata"]["namespace"], "argocd")
        for kind in ("RoleBinding", "ClusterRoleBinding"):
            self.assertEqual(
                self.resources[kind]["subjects"],
                [{"kind": "ServiceAccount", "name": "argocd-server", "namespace": "argocd"}],
            )

    def test_dashboard_requires_authentication_and_private_tls_access(self):
        deployment = self.resources["Deployment"]
        pod = deployment["spec"]["template"]["spec"]
        container = pod["containers"][0]
        self.assertEqual(
            container["args"],
            ["/usr/local/bin/argocd-server", "--insecure=false", "--disable-auth=false", "--rootpath=/argocd"],
        )
        self.assertEqual(pod["serviceAccountName"], "argocd-server")
        self.assertFalse(pod.get("hostNetwork"))
        self.assertTrue(all("hostPort" not in port for port in container["ports"]))
        service = self.resources["Service"]["spec"]
        self.assertEqual(service["type"], "ClusterIP")
        self.assertNotIn("externalIPs", service)
        self.assertEqual(service["ports"], [{"name": "https", "port": 8080, "protocol": "TCP", "targetPort": 8080}])
        self.assertTrue(all("nodePort" not in port for port in service["ports"]))
        policy = self.resources["NetworkPolicy"]["spec"]
        self.assertEqual(policy["podSelector"]["matchLabels"], service["selector"])
        self.assertEqual(
            service["selector"]["app.kubernetes.io/name"],
            deployment["spec"]["template"]["metadata"]["labels"]["app.kubernetes.io/name"],
        )
        self.assertEqual(policy["policyTypes"], ["Ingress"])
        self.assertEqual(policy["ingress"], [{
            "from": [{
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "govbiz-msa"}},
                "podSelector": {"matchLabels": {"app.kubernetes.io/name": "api-gateway"}},
            }],
            "ports": [{"protocol": "TCP", "port": 8080}],
        }])
        self.assertNotIn("egress", policy)

    def test_server_reuses_redis_and_fits_the_existing_observability_pool(self):
        deployment = self.resources["Deployment"]["spec"]
        pod = deployment["template"]["spec"]
        self.assertEqual(deployment["replicas"], 1)
        self.assertEqual(deployment["strategy"]["rollingUpdate"]["maxSurge"], 0)
        self.assertEqual(deployment["strategy"]["rollingUpdate"]["maxUnavailable"], 1)
        self.assertEqual(pod["nodeSelector"]["govbiz.io/workload-pool"], "observability")
        self.assertEqual(len(pod["containers"]), 1)
        self.assertFalse(pod.get("initContainers"))
        container = pod["containers"][0]
        self.assertEqual(container["image"], "quay.io/argoproj/argocd:v3.5.3")
        self.assertEqual(container["resources"]["requests"], {"cpu": "50m", "memory": "128Mi"})
        self.assertEqual(container["resources"]["limits"], {"cpu": "500m", "memory": "384Mi"})
        redis = next(env for env in container["env"] if env["name"] == "REDIS_PASSWORD")
        self.assertEqual(
            redis["valueFrom"]["secretKeyRef"], {"key": "auth", "name": "argocd-redis"}
        )


if __name__ == "__main__":
    unittest.main()
