"""Offline workflow_run / jobs API fixtures. No AWS or GitHub writes."""
import json
import subprocess
from pathlib import Path
import unittest
from unittest.mock import patch

import yaml

from infrastructure.eks.scripts import rollback_watch as watch

ROOT = Path(__file__).resolve().parents[3]
SHA, FAILED, OPS_REV, RUNNER_REV = (c * 40 for c in "abcd")
OPS, RUNNER = watch.OPS, watch.RUNNER


class RollbackWatchTests(unittest.TestCase):
    def setUp(self):
        self.run = dict(id=123, run_attempt=1, head_sha=SHA, head_branch="main",
                        head_repository={"full_name": watch.REPO}, path=watch.WORKFLOW,
                        event="workflow_run", conclusion="failure", status="completed")
        self.event = dict(repository={"full_name": watch.REPO}, workflow_run=self.run)
        self.job = dict(id=456, run_id=123, name="backend-deploy", status="completed",
                        conclusion="failure", head_sha=SHA)
        self.report = dict(event="service_rollback", service=RUNNER, cause="ARGO_SYNC_FAILED",
                           sourceSha=SHA, run=123, attempt=1, failedRevision=FAILED,
                           restore=[OPS, RUNNER], restored=[OPS], state="restored",
                           recoveryRevisions={OPS: OPS_REV, RUNNER: RUNNER_REV})
        self.refs = {"refs/heads/main": SHA, "refs/tags/govbiz-ops/v1.123.1": FAILED,
                     "refs/tags/govbiz-evaluation-runner/v1.123.1": FAILED,
                     "refs/tags/govbiz-ops/v1.123.2": OPS_REV}
        self.current = {}
        self.extra = []
        self.posts = []
        self.enterContext(patch.object(watch, "api", side_effect=self.api))
        self.enterContext(patch.object(watch, "pointers", return_value=self.refs))

    def api(self, path, *, method="GET"):
        if method == "POST":
            self.posts.append(path)
            return b""
        if path == "actions/runs/123":
            return json.dumps({**self.run, **self.current})
        if path == "actions/jobs/456/logs":
            return "".join("2026-01-01T12:00:00.123Z " + json.dumps(row, sort_keys=True) + "\n"
                           for row in [self.report, *self.extra]).encode()
        self.assertEqual(path, f"actions/runs/123/attempts/{self.run['run_attempt']}/jobs?per_page=100")
        return json.dumps({"jobs": [self.job]})

    def test_only_two_reruns_even_when_each_worker_loses_its_report(self):
        for attempt in (1, 2, 3, 4):
            self.run["run_attempt"] = self.report["attempt"] = attempt
            self.assertEqual(watch.watch(self.event), attempt <= 2)
        self.assertEqual(self.posts, ["actions/jobs/456/rerun"] * 2)

    def test_before_ops_and_after_runner_publication(self):
        self.run.update(event="workflow_dispatch", conclusion="timed_out")
        self.job["conclusion"] = "timed_out"
        self.report.update(state="prepared", restored=[])
        del self.refs["refs/tags/govbiz-ops/v1.123.2"]
        self.assertTrue(watch.watch(self.event))
        self.refs.update({"refs/tags/govbiz-ops/v1.123.2": OPS_REV,
                          "refs/tags/govbiz-evaluation-runner/v1.123.2": RUNNER_REV})
        self.report.update(state="published", restored=[OPS])
        self.extra = [dict(event="eks_gitops_error", code="ROLLBACK_TIMEOUT")]
        self.assertTrue(watch.watch(self.event))
        self.extra = [dict(self.report, state="verified", restored=[OPS, RUNNER])]
        self.assertFalse(watch.watch(self.event))

    def test_cancelled_foreign_or_superseded_runs_do_not_post(self):
        for change in (dict(conclusion="cancelled"), dict(conclusion="success"), dict(head_branch="dev"),
                       dict(head_repository={"full_name": "another/repo"}), dict(path="other"),
                       dict(event="pull_request"), dict(run_attempt=0)):
            with self.subTest(change=change), patch.dict(self.run, change):
                self.assertFalse(watch.watch(self.event))
        for change in (dict(run_attempt=2), dict(status="in_progress"), dict(head_sha=FAILED)):
            self.current = change
            self.assertFalse(watch.watch(self.event))
        self.current = {}
        for change in (dict(name="backend-build"), dict(conclusion="success"), dict(conclusion="cancelled"),
                       dict(run_id=999), dict(run_attempt=2), dict(head_sha=FAILED)):
            with patch.dict(self.job, change):
                self.assertFalse(watch.watch(self.event))
        self.assertFalse(self.posts)

    def test_rejects_unrelated_failures_validation_conflicts_and_finished_recovery(self):
        for change in (dict(restore=[OPS]), dict(state="skipped"), dict(state="verified"),
                       dict(attempt=2), dict(run=122), dict(sourceSha=FAILED), dict(tag="wrong"),
                       dict(event="other"), dict(failedRevision=OPS_REV)):
            with patch.dict(self.report, change):
                self.assertFalse(watch.watch(self.event))
        for code in ("ROLLBACK_IMAGE_UNAVAILABLE", "ROLLBACK_CONFIG_MISMATCH", "ACCESS_DENIED",
                     "JOINT_ROLLBACK_VERIFIED", "JOINT_ROLLBACK_CONFLICT", "ARGO_SYNC_FAILED"):
            self.extra = [dict(event="eks_gitops_error", code=code)]
            self.assertFalse(watch.watch(self.event))
        self.assertFalse(self.posts)

    def test_transient_errors_are_distinct_from_validation_failures(self):
        for diagnostic in (dict(code="REMOTE_SERVER_ERROR", http_status=503),
                           dict(code="RATE_LIMITED"), dict(code="COMMAND_TIMEOUT")):
            self.extra = [dict(event="eks_gitops_error", **diagnostic)]
            self.assertTrue(watch.watch(self.event))
        self.job["steps"] = [dict(name="Check deployment baselines and deploy planned services and Gateway",
                                  conclusion="success")]
        self.assertFalse(watch.watch(self.event))

    def test_no_evidence_or_ambiguous_api_response_never_retries_post(self):
        self.assertIsNone(watch.interrupted(b"no structured recovery event"))
        def request(path, *, method="GET"):
            if method == "POST":
                self.posts.append(path)
                raise TimeoutError()
            return self.api(path, method=method)
        with patch.object(watch, "api", side_effect=request), self.assertRaises(TimeoutError):
            watch.watch(self.event)
        self.assertEqual(self.posts, ["actions/jobs/456/rerun"])

    def test_stale_tags_and_changed_main_block_recovery(self):
        for ref in ("refs/heads/main", "refs/tags/govbiz-ops/v1.123.2",
                    "refs/tags/govbiz-evaluation-runner/v1.123.1",
                    "refs/tags/govbiz-evaluation-runner/v1.124.1", "refs/tags/govbiz-ops/v1.124.1"):
            with patch.dict(self.refs, {ref: "f" * 40}):
                self.assertFalse(watch.watch(self.event))
        self.assertFalse(self.posts)

    def no_logs(self, error=None):
        def request(path, *, method="GET"):
            if path.endswith("/logs"):
                if error:
                    raise error
                return b"no structured events"
            return self.api(path, method=method)
        return patch.object(watch, "api", side_effect=request)

    def test_git_only_before_between_and_after_recovery_pushes(self):
        prefix = "refs/tags/govbiz-joint/123/1/"
        self.refs[prefix + f"{SHA}/2/{OPS_REV}/{RUNNER_REV}"] = FAILED
        ops = self.refs.pop("refs/tags/govbiz-ops/v1.123.2")
        with self.no_logs():
            self.assertTrue(watch.watch(self.event))
        self.refs["refs/tags/govbiz-ops/v1.123.2"] = ops
        with self.no_logs(subprocess.CalledProcessError(1, ["gh"])):
            self.assertTrue(watch.watch(self.event))
        self.refs["refs/tags/govbiz-evaluation-runner/v1.123.2"] = RUNNER_REV
        with self.no_logs(subprocess.TimeoutExpired("gh", 45)):
            self.assertTrue(watch.watch(self.event))
        self.assertEqual(len(self.posts), 3)

    def single(self, name="core-service", *, published=False):
        app = {"core-service": "govbiz-core", "catalog-service": "govbiz-catalog",
               "ai-service": "govbiz-ai", OPS: "govbiz-ops", RUNNER: "govbiz-evaluation-runner",
               "api-gateway": "govbiz-platform-eks/api-gateway"}[name]
        prefix = f"refs/tags/govbiz-rollback/123/1/{name}/"
        tag = f"refs/tags/{app}/v1."
        gateway = name == "api-gateway"
        if gateway:
            self.refs["refs/tags/govbiz-core/v1.123.1"] = OPS_REV
            self.refs["refs/tags/govbiz-ops/v1.123.2"] = RUNNER_REV
        suffix = f"/{OPS_REV}/{RUNNER_REV}" if gateway else ""
        pending = prefix + f"pending/{SHA}/1/ARGO_SYNC_FAILED" + suffix
        self.refs.update({tag + "122.1": OPS_REV, tag + "123.1": SHA if gateway else FAILED,
                          pending: OPS_REV if gateway else FAILED})
        if published:
            if not gateway:
                self.refs[prefix + "prepared"] = RUNNER_REV
            self.refs[tag + "123.2"] = OPS_REV if gateway else RUNNER_REV
        return prefix, pending, tag

    def test_each_single_target_can_resume_before_or_after_push_without_logs(self):
        for name in ("core-service", "catalog-service", "ai-service", OPS, RUNNER, "api-gateway"):
            for published in (False, True):
                with self.subTest(name=name, published=published), self.no_logs():
                    self.refs.clear()
                    self.refs["refs/heads/main"] = SHA
                    prefix, _, _ = self.single(name, published=published)
                    self.assertTrue(watch.watch(self.event))
                    for state in ("verified", "blocked"):
                        with patch.dict(self.refs, {prefix + state: FAILED}):
                            self.assertFalse(watch.watch(self.event))
        self.assertEqual(self.posts, ["actions/jobs/456/rerun"] * 12)

    def test_single_scope_is_bound_to_main_attempt_original_and_recovery(self):
        prefix, pending, tag = self.single(published=True)
        with self.no_logs():
            for change in ({"refs/heads/main": FAILED}, {tag + "123.1": SHA}, {tag + "123.2": SHA},
                           {tag + "124.1": RUNNER_REV}, {prefix + "prepared": SHA},
                           {pending.replace("FAILED", "TIMEOUT"): FAILED}, {prefix + "unknown": FAILED}):
                with self.subTest(change=change), patch.dict(self.refs, change):
                    self.assertFalse(watch.watch(self.event))
            del self.refs[prefix + "prepared"]
            self.assertFalse(watch.watch(self.event))
            del self.refs[tag + "123.2"]
            self.run["run_attempt"] = 2
            self.assertFalse(watch.watch(self.event))
            self.refs[pending.replace("/123/1/", "/123/2/")] = FAILED
            self.assertTrue(watch.watch(self.event))
            self.run["run_attempt"] = 3
            self.refs[pending.replace("/123/1/", "/123/3/")] = FAILED
            self.assertFalse(watch.watch(self.event))
        self.assertEqual(len(self.posts), 1)

    def test_parallel_markers_trigger_one_job_and_exclude_closed_targets(self):
        closed, _, _ = self.single(published=True)
        self.refs[closed + "verified"] = FAILED
        self.single("ai-service")
        self.single("catalog-service", published=True)
        with self.no_logs():
            self.assertTrue(watch.watch(self.event))
        self.assertEqual(self.posts, ["actions/jobs/456/rerun"])
        self.assertEqual(set(watch.single_checkpoints(self.run, self.refs)), {"ai-service", "catalog-service"})

    def test_platform_gateway_step_can_fail_while_other_step_is_skipped(self):
        self.run["event"] = "workflow_dispatch"
        self.job["steps"] = [
            dict(name="Verify live routes and deploy Gateway for platform-only releases", conclusion="failure"),
            dict(name="Check deployment baselines and deploy planned services and Gateway", conclusion="skipped"),
        ]
        with self.no_logs():
            self.single()
            self.assertFalse(watch.watch(self.event))
            _, _, tag = self.single("api-gateway", published=True)
            self.assertTrue(watch.watch(self.event))
            with patch.dict(self.refs, {tag + "122.2": RUNNER_REV}):
                self.assertFalse(watch.watch(self.event))
            with patch.dict(self.refs, {"refs/tags/govbiz-ops/v1.124.1": FAILED}):
                self.assertFalse(watch.watch(self.event))
            self.job["steps"][0]["conclusion"] = "success"
            self.assertFalse(watch.watch(self.event))
        self.assertEqual(len(self.posts), 1)

    def test_incomplete_runner_step_requires_failed_job_and_durable_tags(self):
        self.job["steps"] = [dict(name=watch.GATEWAY_STEP, conclusion="skipped"),
                             dict(name=watch.DEPLOY_STEP, conclusion=None)]
        self.single()
        self.assertTrue(watch.watch(self.event))
        self.job["conclusion"] = "cancelled"
        self.assertFalse(watch.watch(self.event))

    def test_retry_cannot_revive_a_closed_or_changed_checkpoint(self):
        prefix, key, _ = self.single()
        self.run["run_attempt"] = 2
        retry = key.replace("/123/1/", "/123/2/")
        with self.no_logs():
            for change in ({prefix + "verified": FAILED, retry: FAILED},
                           {prefix + "blocked": FAILED, retry: FAILED},
                           {retry.replace("FAILED", "TIMEOUT"): FAILED},
                           {prefix + "prepared": RUNNER_REV, retry: FAILED}):
                with patch.dict(self.refs, change):
                    self.assertFalse(watch.watch(self.event))
        self.assertFalse(self.posts)

    def test_only_preparing_log_survived(self):
        self.refs[f"refs/tags/govbiz-joint/123/1/{SHA}/2/{OPS_REV}/{RUNNER_REV}"] = FAILED
        self.report.update(state="preparing", restored=[])
        del self.report["recoveryRevisions"]
        self.assertTrue(watch.watch(self.event))
        self.report["failedRevision"] = RUNNER_REV
        self.assertFalse(watch.watch(self.event))

    def test_missing_logs_require_unambiguous_current_open_checkpoint(self):
        prefix = "refs/tags/govbiz-joint/123/1/"
        marker = prefix + f"{SHA}/2/{OPS_REV}/{RUNNER_REV}"
        with self.no_logs():
            self.assertFalse(watch.watch(self.event))
            for bad in (marker.replace("/1/", "/2/"), marker.replace(SHA, FAILED),
                        marker.replace("/2/", "/4/"), marker.replace(OPS_REV, SHA), marker + "/extra"):
                with patch.dict(self.refs, {bad: FAILED}):
                    self.assertFalse(watch.watch(self.event))
            self.refs[marker] = FAILED
            for changed in ({prefix + "verified": FAILED}, {prefix + "blocked": FAILED},
                            {marker: SHA}, {"refs/heads/main": FAILED},
                            {marker.replace(OPS_REV, SHA): FAILED},
                            {"refs/tags/govbiz-evaluation-runner/v1.123.2": SHA}):
                with patch.dict(self.refs, changed):
                    self.assertFalse(watch.watch(self.event))
        self.extra = [dict(event="eks_gitops_error", code="ACCESS_DENIED")]
        self.assertFalse(watch.watch(self.event))
        self.assertFalse(self.posts)

    def test_watcher_has_only_read_checkout_and_job_rerun_permissions(self):
        def load(name):
            return yaml.load((ROOT / ".github/workflows" / name).read_text(), Loader=yaml.BaseLoader)
        watcher = load("eks-rollback-watch.yml")
        release = load("eks-release.yml")
        self.assertEqual(watcher["on"], {"workflow_run": {"workflows": [release["name"]],
                                                         "types": ["completed"], "branches": ["main"]}})
        job = watcher["jobs"]["recover"]
        self.assertEqual(job["permissions"], {"actions": "write", "contents": "read"})
        self.assertEqual(job["runs-on"], "ubuntu-24.04")
        self.assertIn("vars.EKS_RELEASE_ENABLED", job["if"])
        self.assertIn(f"workflow_run.run_attempt <= {watch.MAX_RETRIES}", job["if"])
        self.assertEqual(watch.MAX_RETRIES, 2)
        self.assertEqual(watcher["concurrency"]["cancel-in-progress"], "false")
        self.assertEqual(job["steps"][0]["with"]["ref"], "refs/heads/main")
        self.assertEqual(job["steps"][0]["with"]["persist-credentials"], "false")
        self.assertIn("rollback_watch.py", job["steps"][1]["run"])
        deploy = release["jobs"]["backend-deploy"]
        self.assertEqual(deploy["permissions"]["actions"], "read")
        steps = {step.get("name"): step for step in deploy["steps"]}
        self.assertIn("gitops.py deploy ", steps[watch.DEPLOY_STEP]["run"])
        self.assertIn("gitops.py gateway ", steps[watch.GATEWAY_STEP]["run"])
        self.assertEqual(deploy["steps"][0]["with"]["fetch-depth"], "0")
