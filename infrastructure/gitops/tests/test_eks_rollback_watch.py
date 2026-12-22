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
        self.assertEqual(job["steps"][0]["with"]["ref"], "refs/heads/main")
        self.assertEqual(job["steps"][0]["with"]["persist-credentials"], "false")
        self.assertIn("rollback_watch.py", job["steps"][1]["run"])
        self.assertEqual(release["jobs"]["backend-deploy"]["permissions"]["actions"], "read")
