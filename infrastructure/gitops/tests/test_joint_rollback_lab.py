"""Offline checks only. CI never dispatches a private workflow or provisions a runner."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

LAB = Path(__file__).resolve().parents[1] / "scripts/smoke/joint_rollback"
with patch.object(sys, "path", [str(LAB), *sys.path]):
    import proof
    import prepare
    import interrupt
    import verify


class JointLab(unittest.TestCase):
    def test_only_dedicated_workers(self):
        deploy, watch = [yaml.safe_load((LAB / f"{name}.yml.in").read_text())
                         for name in ("release", "watch")]
        self.assertEqual(deploy[True], "workflow_dispatch")
        self.assertEqual(watch[True]["workflow_run"], dict(workflows=[deploy["name"]],
                                                          types=["completed"], branches=["main"]))
        for workflow, job, role, permissions in (
            (deploy, "backend-deploy", "deploy", {"contents": "write"}),
            (watch, "recover", "watch", {"actions": "write", "contents": "read"}),
        ):
            self.assertEqual(workflow["permissions"], {})
            self.assertEqual(list(workflow["jobs"]), [job])
            self.assertEqual(workflow["jobs"][job]["runs-on"], ["self-hosted", "joint-" + role])
            self.assertEqual(workflow["jobs"][job]["permissions"], permissions)
        script = (LAB / "worker.sh").read_text()
        self.assertIn("--ephemeral", script)
        self.assertNotIn("docker.sock", script)
        self.assertNotIn("--privileged", script)

    def test_reject_wrong_context_and_public_repository(self):
        with patch.dict(os.environ, LAB_NAME="joint-proof-abcdef0"), patch.object(
            prepare, "kubectl", return_value="kind-local"
        ), self.assertRaises(SystemExit):
            prepare.guard()
        with tempfile.TemporaryDirectory() as directory:
            event = Path(directory) / "event"
            repo = "ilil1/govbiz-joint-lab-abcdef0"
            event.write_text(json.dumps({"repository": {"private": False, "full_name": repo}}))
            with patch.dict(os.environ, GITHUB_EVENT_PATH=str(event), GITHUB_REPOSITORY=repo):
                with self.assertRaises(SystemExit):
                    proof.private_lab()

    def test_kill_only_targets_our_disposable_deploy_worker(self):
        name, short = "joint-proof-abcdef0", "a" * 12
        timing = dict(run=123, container=short)
        info = dict(Id=short * 5 + "ffff", Name="/" + name + "-deploy-234",
                    Config=dict(Hostname=short, Image=name + ":actions",
                                Env=["LAB_NAME=" + name, "LAB_LABEL=joint-deploy"]),
                    NetworkSettings=dict(Networks={name: {}}), State=dict(Running=True),
                    HostConfig=dict(AutoRemove=True))
        self.assertEqual(interrupt.target(name, timing, 123, info), info["Id"])
        for changed in (dict(Id="b" * 64), dict(Name="/" + name + "-watch-234"),
                        dict(NetworkSettings=dict(Networks={"bridge": {}})), dict(HostConfig=dict(AutoRemove=False))):
            with self.assertRaises(ValueError):
                interrupt.target(name, timing, 123, dict(info, **changed))
        with self.assertRaises(ValueError):
            interrupt.target(name, timing, 124, info)

    def test_only_candidate_runner_postsync_fails(self):
        record = dict(tag="govbiz-eks/v1.123.1", images=proof.images("lab"),
                      sourceSha="a" * 40, selection={"deploy": proof.PAIR})
        normal = proof.files(record)
        failed = proof.files(record, fault=True)
        path, = [p for p in normal if normal[p] != failed[p]]
        self.assertTrue(path.endswith("/evaluation-runner/hook.json"))
        job = json.loads(failed[path])
        self.assertEqual(job["metadata"]["annotations"]["argocd.argoproj.io/hook"], "PostSync")
        self.assertIn("SystemExit(42)", job["spec"]["template"]["spec"]["containers"][0]["command"][-1])

    def test_recovery_requires_same_run_actor_and_admission_version(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, GITHUB_TRIGGERING_ACTOR="github-actions[bot]", GITHUB_RUN_ATTEMPT="2"
        ):
            path = Path(directory) / "timing.json"
            path.write_text(json.dumps(dict(run=12, ops="ops", failed=1, ready=2, container="abc", blocked=4)))
            path.with_suffix(".kill").write_text(json.dumps(dict(run=12, interrupted=3, container="abc")))
            path.with_name("rollback-evaluation.json").write_text(json.dumps(dict(
                state="verified", restored=proof.PAIR, recoveryRevisions={proof.OPS: "ops", proof.RUNNER: "run"}
            )))
            with self.assertRaises(ValueError):
                proof.resume("sha", 13, path)
            with patch.dict(os.environ, GITHUB_TRIGGERING_ACTOR="developer"), self.assertRaises(ValueError):
                proof.resume("sha", 12, path)
            for version in (6, 5):
                with patch.object(proof.g, "resume_joint_rollback", side_effect=ValueError(
                    "Joint rollback verified; deployment remains failed"
                )), patch.object(proof, "admission", side_effect=[dict(accepting=False),
                    dict(accepting=True, version=version)]), patch.object(proof.time, "time", side_effect=[7, 12]):
                    if version == 6:
                        with self.assertRaises(ValueError):
                            proof.resume("sha", 12, path)
                    else:
                        proof.resume("sha", 12, path)
            result = json.loads(path.with_name("proof.json").read_text())
            self.assertEqual((result["failureToVerified"], result["interruptToVerified"],
                              result["interruptToResume"]), (11, 9, 4))

    def test_recorded_runner_timing(self):
        result = json.loads((LAB / "runner-measurement.json").read_text())
        self.assertNotEqual(result["container"], result["recoveryContainer"])
        self.assertEqual(result["admissionVersion"], result["initial"] + 2)
        self.assertEqual(result["ops"], result["recovery"]["ops-service"])
        self.assertAlmostEqual(result["interruptToVerified"], result["killToJobCompletion"]
                               + result["jobCompletionToResume"] + result["resumeToVerified"], delta=0.002)

    def test_host_requires_open_first_attempt_and_verified_second_attempt(self):
        result = dict(run=12, attempt=2, failedRevision="failed", ops="a", recovery={proof.RUNNER: "b"})
        prefix = "refs/tags/govbiz-joint/12/"
        refs = {prefix + name: "failed" for name in ("1/sha/2/a/old", "2/sha/2/a/b", "2/verified")}
        verify.verify_tags(result, "sha", refs)
        with self.assertRaises(ValueError):
            verify.verify_tags(result, "sha", {**refs, prefix + "1/blocked": "failed"})
        with self.assertRaises(ValueError):
            verify.verify_tags(result, "sha", {**refs, prefix + "2/verified": "stale"})

    def test_host_cross_checks_github_timing_and_argo(self):
        result = dict(run=12, attempt=2, failed=1, ready=2, container="abc", recoveryContainer="def", interrupted=3, resumed=7, verified=12,
                      failureToVerified=11, interruptToVerified=9, interruptToResume=4,
                      initial=2, blocked=3, admissionVersion=4, ops="a",
                      recovery={proof.OPS: "a", proof.RUNNER: "b"})
        first = dict(id=12, run_attempt=1, conclusion="failure", head_branch="main", head_sha="sha")
        last = dict(first, run_attempt=2, conclusion="success", triggering_actor={"login": "github-actions[bot]"})
        apps = {name: dict(status=dict(sync=dict(status="Synced", revision=rev),
                                       operationState=dict(phase="Succeeded", syncResult=dict(revision=rev)),
                                       health=dict(status="Healthy"))) for name, rev in result["recovery"].items()}
        verify.verify(result, [first, last], apps)
        for altered in (dict(result, interruptToResume=0), dict(result, ops="c")):
            with self.assertRaises(ValueError):
                verify.verify(altered, [first, last], apps)
        with self.assertRaises(ValueError):
            verify.verify(result, [first, dict(last, head_sha="other")], apps)
        apps[proof.RUNNER]["status"]["sync"]["revision"] = "stale"
        with self.assertRaises(ValueError):
            verify.verify(result, [first, last], apps)
