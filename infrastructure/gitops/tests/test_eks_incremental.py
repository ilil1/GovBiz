"""Exercise the production EKS pipeline with offline Git, kubectl and simulated ECR/Argo."""
from contextlib import redirect_stdout
from io import StringIO
from itertools import combinations
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from rendered_argo import rendered_units
from test_eks_gitops import ENV, ROOT, gitops, receipt
from infrastructure.gitops.scripts.release.deployment import commit_tree
from infrastructure.gitops.scripts.release.publication_inputs import git_bytes, tracked_files

OPS, RUNNER = gitops.OPS, gitops.RUNNER
CORE, CATALOG, AI = "core-service", "catalog-service", "ai-service"


class IncrementalReleaseTests(unittest.TestCase):
    def setUp(self):
        self.gateway = self.enterContext(patch.object(gitops, "gateway_changed", return_value=False))
        self.enterContext(patch.object(gitops, "wait_for_platform"))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.remote = str(self.root / "remote.git")
        self.output = self.root / "release.json"
        git_bytes(self.root, "init", "-q")
        git_bytes(self.root, "init", "--bare", "-q", self.remote)
        self.enterContext(patch.dict(os.environ, ENV, GITHUB_ACTIONS="true", GITHUB_RUN_ID="123",
                                     GITHUB_RUN_ATTEMPT="1", EKS_RELEASE_TARGET="eks"))
        self.enterContext(patch.object(gitops, "ROOT", self.root))
        self.enterContext(patch.object(gitops, "connect"))
        self.enterContext(patch.object(gitops, "Fork")).return_value.url = self.remote
        self.check = self.enterContext(patch.object(gitops.release, "check"))
        self.enterContext(patch.object(gitops.release, "settings", return_value=(
            ENV["AWS_ACCOUNT_ID"], ENV["AWS_REGION"], ENV["EKS_CLUSTER_NAME"],
        )))
        self.aws = self.enterContext(patch.object(gitops.release, "aws", return_value={
            "images": [{"imageId": {"imageDigest": "sha256:" + "a" * 64}}],
            "repositories": [{"imageTagMutability": "IMMUTABLE"}],
        }))
        self.enterContext(patch.object(gitops.release, "archive"))
        self.enterContext(patch.object(gitops.release, "run", side_effect=self.command))
        self.enterContext(patch.object(gitops.release, "digest", side_effect=self.digest))
        self.enterContext(patch.object(gitops, "kube", side_effect=self.kube))
        self.enterContext(patch.object(gitops.release.gate, "api",
                                       side_effect=lambda path: {"object": {"sha": self.sha}}))
        self.registry = {}
        self.builds = []
        self.tags = []
        self.live = {}
        self.before_push = lambda name: None
        self.after_push = lambda name: None
        self.before_upload = lambda name: None
        self.apps = rendered_units("eks")

    def configure(self, changes, *, runner_config=False, core_config=False):
        source = {p.relative_to(ROOT).as_posix(): p.read_bytes()
                  for p in (ROOT / gitops.APP_PATH).rglob("*") if p.is_file()}
        # Only the changed inputs need Git objects. Render the real overlay at each revision.
        def inputs(root, rev, paths=()):
            if paths != gitops.SOURCE_PATHS:
                return tracked_files(root, rev, paths)
            return {**source, **config} if rev == self.sha else source

        self.enterContext(patch.object(gitops, "tracked_files", side_effect=inputs))
        base = commit_tree(self.root, {"README": b"base"})
        config = {}
        if runner_config:
            path = f"{gitops.EKS_OVERLAYS}/{RUNNER}/deployment-patch.yaml"
            config[path] = source[path] + b"\n# updated runner settings\n"
        if core_config:
            path = f"{gitops.EKS_OVERLAYS}/{CORE}/hpa.yaml"
            config[path] = source[path].replace(b"maxReplicas: 3", b"maxReplicas: 4")
            self.assertNotEqual(source[path], config[path])
        changed = dict(config)
        for name in changes:
            path = gitops.release.build_paths(name)[0]
            changed[path] = b"changed"
        self.sha = commit_tree(self.root, changed, base=base)
        git_bytes(self.root, "update-ref", "HEAD", self.sha)
        initial = receipt(base)
        files = gitops.bundle(self.root, initial, "govbiz-eks/v1.10.1")
        files["source-checks.json"] = b"[]"
        rev = commit_tree(self.root, files, base=base)
        git_bytes(self.root, "push", "-q", self.remote,
                  *(rev + ":refs/tags/" + app + "/v1.10.1" for app in gitops.APPS.values()))
        for name in gitops.ORDER:
            self.sync(name, rev)
        self.push = gitops.point_services
        self.enterContext(patch.object(gitops, "point_services", side_effect=self.publish))

    def render_tag(self, name, rev):
        # Read only the tag's Git tree, just as Argo CD does in an empty checkout.
        path = self.apps[gitops.APPS[name]][1]["spec"]["source"]["path"]
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp).resolve()
            gitops.write_files(checkout, tracked_files(self.root, rev, (path, f"{gitops.APP_PATH}/base/{name}")))
            return gitops.build(checkout / path)

    def sync(self, name, rev):
        rows = self.render_tag(name, rev)
        dep, = [row for row in rows if row["kind"] == "Deployment"]
        replicas = dep["spec"].get("replicas", 2 if name in (CORE, AI) else 1)
        dep["spec"]["replicas"] = replicas
        hooks = [dict(kind="Job", name=row["metadata"]["name"],
                      hookType=row["metadata"]["annotations"]["argocd.argoproj.io/hook"])
                 for row in rows if row["kind"] == "Job"]
        app = self.apps[gitops.APPS[name]][1]
        app["spec"]["source"]["repoURL"] = self.remote
        app["status"] = dict(sync=dict(status="Synced", revision=rev), health=dict(status="Healthy"),
                             operationState=dict(phase="Succeeded", syncResult=dict(revision=rev, resources=hooks)))
        self.live[name] = dep

    def kube(self, ns, kind, name):
        if kind == "application":
            return self.apps[name][1]
        return self.live[name]

    def command(self, *args, **kwargs):
        if args[:2] == ("docker", "build"):
            name = args[args.index("--tag") + 1].split("/")[-1].split(":")[0]
            self.builds.append(name)
        elif args[:2] == ("docker", "push"):
            name = args[2].split("/")[-1].split(":")[0]
            self.before_upload(name)
            self.registry[name] = "sha256:" + "b" * 64
        return subprocess.CompletedProcess(args, 0, self.sha)

    def digest(self, repo, tag):
        self.assertEqual(tag, "git-" + self.sha)
        return self.registry.get(repo.split("/")[-1])

    def publish(self, record, names, **kwargs):
        name, = names
        self.before_push(name)
        self.push(record, names, **kwargs)
        self.tags.append(name)
        self.sync(name, record["gitopsRevision"])
        self.after_push(name)

    def deploy(self):
        gitops.deploy(self.sha, None, self.output)

    def fail_sync(self, name):
        status = self.apps[gitops.APPS[name]][1]["status"]
        status["operationState"]["phase"] = "Failed"
        status["health"]["status"] = "Degraded"

    def test_config_only_timeout_restores_previous_hpa_without_rebuilding(self):
        self.configure([], core_config=True)
        baseline = gitops.latest_services([CORE])[CORE][1]

        def degrade(name):
            if len(self.tags) == 1:
                self.apps[gitops.APPS[name]][1]["status"]["health"]["status"] = "Degraded"

        self.after_push = degrade
        with patch.object(gitops, "time") as clock:
            clock.monotonic.side_effect = [0, 1, 1201, 1202, 1203]
            with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_TIMEOUT"):
                self.deploy()
        self.assertEqual(self.builds, [])
        self.assertEqual(self.tags, [CORE, CORE])
        report = json.loads((self.root / "rollback-core-service.json").read_text())
        self.assertEqual(report["state"], "verified")
        original = self.render_tag(CORE, baseline)
        self.assertNotEqual(original, self.render_tag(CORE, report["failedRevision"]))
        self.assertEqual(original, self.render_tag(CORE, report["recoveryRevision"]))

    def test_rollback_requires_matching_finished_failed_operation(self):
        app = self.apps[gitops.APPS[AI]][1]
        app["spec"]["source"]["repoURL"] = self.remote
        rev = "a" * 40
        app["status"] = {"sync": {"revision": rev}, "health": {"status": "Healthy"},
                         "operationState": {"phase": "Succeeded", "syncResult": {"revision": rev}}}
        self.assertFalse(gitops.failed_revision(AI, rev, timed_out=True))
        app["status"]["health"]["status"] = "Unknown"
        self.assertFalse(gitops.failed_revision(AI, rev, timed_out=True))
        app["status"]["operationState"]["phase"] = "Error"
        self.assertTrue(gitops.failed_revision(AI, rev, timed_out=False))
        self.assertFalse(gitops.failed_revision(AI, "b" * 40, timed_out=False))
        app["operation"] = {"sync": {"revision": rev}}
        self.assertFalse(gitops.failed_revision(AI, rev, timed_out=True))

    def test_failed_core_restores_exact_release_and_retry_uses_newer_tag(self):
        self.configure([CORE])
        baseline = gitops.latest_services([CORE])[CORE][1]
        self.after_push = lambda name: self.fail_sync(name) if len(self.tags) == 1 else None
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
            self.deploy()
        self.assertEqual(self.tags, [CORE, CORE])
        self.assertEqual(self.builds, [CORE])
        version, recovered = gitops.latest_services([CORE])[CORE]
        self.assertEqual(version, (123, 2))
        self.assertNotEqual(recovered, baseline)
        self.assertEqual(self.render_tag(CORE, recovered), self.render_tag(CORE, baseline))
        report = json.loads((self.root / "rollback-core-service.json").read_text())
        self.assertEqual(report["state"], "verified")
        self.assertEqual(report["recoveryRevision"], recovered)
        self.assertEqual(report["baseline"], baseline)
        failed = json.loads((self.root / "release-core-service.json").read_text())
        self.assertNotIn("verified", failed)
        self.assertEqual(report["failedRevision"], failed["gitopsRevision"])
        old_tag = git_bytes(self.root, "ls-remote", self.remote, "refs/tags/govbiz-core/v1.123.1")
        self.assertEqual(old_tag.decode().split()[0], report["failedRevision"])
        self.assertIn(CORE, gitops.selection(self.sha)["deploy"])
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        self.deploy()
        self.assertEqual(gitops.latest_services([CORE])[CORE][0], (123, 3))
        self.assertEqual(self.builds, [CORE])

    def test_failed_ai_does_not_revert_successful_catalog(self):
        self.configure([CATALOG, AI])
        published = Event()
        def after(name):
            if name == CATALOG:
                published.set()
            elif self.tags.count(AI) == 1:
                self.assertTrue(published.wait(45))
                self.fail_sync(name)
        self.after_push = after
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
            self.deploy()
        self.assertCountEqual(self.tags, [CATALOG, AI, AI])
        self.assertEqual(gitops.selection(self.sha)["deploy"], [AI])

    def test_catalog_failed_recovery_never_loops(self):
        self.configure([CATALOG])
        self.after_push = self.fail_sync
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
            self.deploy()
        self.assertEqual(self.tags, [CATALOG, CATALOG])
        report = json.loads((self.root / "rollback-catalog-service.json").read_text())
        self.assertNotEqual(report["state"], "verified")

    def test_superseded_main_before_recovery_blocks_rollback_tag(self):
        self.configure([CORE])
        def supersede(name):
            self.fail_sync(name)
            self.check.side_effect = ValueError("Source superseded; deploy the latest tested main")

        self.after_push = supersede
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "SOURCE_SUPERSEDED"):
            self.deploy()
        self.assertEqual(self.tags, [CORE])
        self.assertEqual(gitops.latest_services([CORE])[CORE][0], (123, 1))

    def test_unconfirmed_previous_sync_cannot_be_used_as_rollback_baseline(self):
        self.configure([AI])
        operation = self.apps[gitops.APPS[AI]][1]["status"]["operationState"]
        operation["syncResult"]["revision"] = "f" * 40
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "wait.publish"):
            self.deploy()
        self.assertEqual(self.tags, [])

    def test_newer_tag_prevents_rollback(self):
        self.configure([AI])
        def replace(name):
            self.fail_sync(name)
            git_bytes(self.root, "push", "-q", self.remote, f"{self.sha}:refs/tags/govbiz-ai/v1.124.1")
        self.after_push = replace
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
            self.deploy()
        self.assertEqual(self.tags, [AI])
        self.assertEqual(gitops.latest_services([AI])[AI], ((124, 1), self.sha))

    def test_missing_previous_image_prevents_rollback(self):
        self.configure([CORE])
        self.aws.return_value["images"] = []
        self.after_push = self.fail_sync
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "rollback"):
            self.deploy()
        self.assertEqual(self.tags, [CORE])

    def test_runner_rollback_restores_workload_and_reuses_pause_with_current_ops(self):
        self.configure([RUNNER], runner_config=True)
        baseline = gitops.latest_services([RUNNER])[RUNNER][1]
        # Ops was independently upgraded after the previous combined installation.
        ops = receipt(git_bytes(self.root, "rev-parse", self.sha + "^").decode().strip())
        ops["selection"] = {"deploy": [OPS], "build": [OPS]}
        ops["images"][OPS] = ops["images"][OPS].split("@")[0] + "@sha256:" + "c" * 64
        ops_revision = commit_tree(self.root, gitops.bundle(self.root, ops, "govbiz-eks/v1.11.1"),
                                   base=baseline)
        git_bytes(self.root, "push", "-q", self.remote, ops_revision + ":refs/tags/govbiz-ops/v1.11.1")
        self.sync(OPS, ops_revision)
        self.after_push = lambda name: self.fail_sync(name) if len(self.tags) == 1 else None
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
            self.deploy()
        self.assertEqual(self.tags, [RUNNER, RUNNER])
        self.assertEqual(self.builds, [RUNNER])
        report = json.loads((self.root / "rollback-evaluation-runner.json").read_text())
        self.assertEqual(report["state"], "verified")
        self.assertEqual(report["admissionTag"], "govbiz-eks/v1.123.1")
        version, revision = gitops.latest_services([RUNNER])[RUNNER]
        self.assertEqual(version, (123, 2))
        rows = self.render_tag(RUNNER, revision)
        deployment, = [r for r in rows if r["kind"] == "Deployment"]
        annotations = deployment["metadata"]["annotations"]
        self.assertEqual(annotations.pop(gitops.RECOVERY_TAG), "govbiz-eks/v1.123.2")
        if not annotations:
            del deployment["metadata"]["annotations"]
        self.assertEqual([r for r in rows if r["kind"] != "Job"],
                         [r for r in self.render_tag(RUNNER, baseline) if r["kind"] != "Job"])
        jobs = [r for r in rows if r["kind"] == "Job"]
        self.assertEqual(len(jobs), 2)
        for job in jobs:
            container, = job["spec"]["template"]["spec"]["containers"]
            self.assertEqual(container["image"], ops["images"][OPS])
            pre = job["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "PreSync"
            self.assertEqual(container["command"], [
                "python", "manage.py", "argo_release", "prepare" if pre else "resume",
                "--release", report["admissionTag"], *(["--runner-only"] if pre else []),
            ])
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        self.deploy()
        self.assertEqual(gitops.latest_services([RUNNER])[RUNNER][0], (123, 3))

    def test_runner_timeout_after_successful_postsync_uses_new_pause(self):
        self.configure([], runner_config=True)

        def degrade(name):
            if len(self.tags) == 1:
                self.apps[gitops.APPS[name]][1]["status"]["health"]["status"] = "Degraded"

        self.after_push = degrade
        with patch.object(gitops, "time") as clock:
            clock.monotonic.side_effect = [0, 1, 1201, 1202, 1203]
            with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_TIMEOUT"):
                self.deploy()
        report = json.loads((self.root / "rollback-evaluation-runner.json").read_text())
        self.assertEqual(report["state"], "verified")
        self.assertEqual(report["admissionTag"], "govbiz-eks/v1.123.2")
        self.assertFalse(self.builds)

    def test_runner_rollback_after_prepare_failure_syncs_even_when_previous_pod_never_changed(self):
        self.configure([RUNNER])
        previous = self.live[RUNNER]

        def fail_prepare(name):
            if len(self.tags) == 1:
                self.live[name] = previous
                self.fail_sync(name)

        self.after_push = fail_prepare
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
            self.deploy()
        self.assertEqual(self.live[RUNNER]["spec"], previous["spec"])
        self.assertEqual(self.live[RUNNER]["metadata"]["annotations"][gitops.RECOVERY_TAG],
                         "govbiz-eks/v1.123.2")
        # A second failed attempt must be able to use a recovery commit as its baseline.
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        self.after_push = lambda name: self.fail_sync(name) if len(self.tags) == 3 else None
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
            self.deploy()
        self.assertEqual(self.live[RUNNER]["metadata"]["annotations"][gitops.RECOVERY_TAG],
                         "govbiz-eks/v1.123.4")

    def test_runner_recovery_requires_healthy_ops(self):
        self.configure([RUNNER])

        def fail(name):
            self.fail_sync(name)
            self.fail_sync(OPS)

        self.after_push = fail
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "rollback"):
            self.deploy()
        self.assertEqual(self.tags, [RUNNER])

    def test_paired_runner_failure_restores_both_sources_before_resume(self):
        self.configure([OPS, RUNNER], runner_config=True)
        # Ops and Runner need not share a source commit or a deployment revision.
        ops = receipt(commit_tree(self.root, {"README": b"independent Ops"}))
        ops["selection"] = {"deploy": [OPS], "build": [OPS]}
        ops["images"][OPS] = ops["images"][OPS].split("@")[0] + "@sha256:" + "c" * 64
        payload = gitops.bundle(self.root, ops, "govbiz-eks/v1.11.1")
        payload["source-checks.json"] = b"[]"
        baseline = commit_tree(self.root, payload, base=ops["sourceSha"])
        git_bytes(self.root, "push", "-q", self.remote, baseline + ":refs/tags/govbiz-ops/v1.11.1")
        self.sync(OPS, baseline)
        initial = self.live.copy()
        self.aws.side_effect = lambda *args: {
            "images": [{"imageId": {"imageDigest": args[-1].split("=")[-1]}}],
            "repositories": [{"imageTagMutability": "IMMUTABLE"}],
        }
        self.after_push = lambda name: self.fail_sync(name) if len(self.tags) == 2 else None
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
            self.deploy()
        self.assertEqual(self.tags, [OPS, RUNNER, OPS, RUNNER])
        report = json.loads((self.root / "rollback-evaluation.json").read_text())
        self.assertEqual(report["state"], "verified")
        self.assertEqual(report["restored"], [OPS, RUNNER])
        self.assertEqual(report["admissionTag"], "govbiz-eks/v1.123.1")
        for name, phase in ((OPS, "prepare"), (RUNNER, "resume")):
            self.assertEqual(self.live[name]["spec"], initial[name]["spec"])
            version, revision = gitops.latest_services([name])[name]
            self.assertEqual(version, (123, 2))
            self.assertEqual(revision, report["recoveryRevisions"][name])
            job, = [row for row in self.render_tag(name, revision) if row["kind"] == "Job"]
            container, = job["spec"]["template"]["spec"]["containers"]
            self.assertEqual(container["image"], ops["images"][OPS])
            self.assertEqual(container["command"], [
                "python", "manage.py", "argo_release", phase, "--release", report["admissionTag"],
                *(["--runner-only"] if name == OPS else []),
            ])
        self.assertEqual(gitops.selection(self.sha)["deploy"], [OPS, RUNNER])

    def test_paired_recovery_stops_before_resume_when_ops_recovery_fails(self):
        self.configure([OPS, RUNNER])
        self.after_push = lambda name: self.fail_sync(name) if len(self.tags) >= 2 else None
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
            self.deploy()
        self.assertEqual(self.tags, [OPS, RUNNER, OPS])
        report = json.loads((self.root / "rollback-evaluation.json").read_text())
        self.assertEqual(report["restored"], [])
        self.assertNotEqual(report["state"], "verified")

    def test_interrupted_pair_uses_original_pause_when_runner_fails_on_retry(self):
        self.configure([OPS, RUNNER])

        def interrupt(name):
            if name == RUNNER:
                raise ValueError("stop after Ops")

        self.before_push = interrupt
        with self.assertRaises(gitops.GitOpsDiagnosticError):
            self.deploy()
        self.assertEqual(self.tags, [OPS])
        self.before_push = lambda name: None
        self.after_push = lambda name: self.fail_sync(name) if len(self.tags) == 2 else None
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
            self.deploy()
        self.assertEqual(self.tags, [OPS, RUNNER, OPS, RUNNER])
        report = json.loads((self.root / "rollback-evaluation.json").read_text())
        self.assertEqual(report["state"], "verified")
        self.assertEqual(report["admissionTag"], "govbiz-eks/v1.123.1")
        for name in (OPS, RUNNER):
            self.assertEqual(gitops.latest_services([name])[name][0], (123, 4))

    def test_joint_recovery_preflights_both_images_before_any_recovery_tag(self):
        self.configure([OPS, RUNNER])

        def fail(name):
            if name == RUNNER:
                self.fail_sync(name)
                self.aws.side_effect = [self.aws.return_value, {"images": []}]

        self.after_push = fail
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ROLLBACK_IMAGE_UNAVAILABLE"):
            self.deploy()
        self.assertEqual(self.tags, [OPS, RUNNER])

    def test_ops_only_rollback_restores_api_sync_and_admission_without_migrating(self):
        self.configure([OPS])
        initial = self.live[OPS]
        self.after_push = lambda name: self.fail_sync(name) if len(self.tags) == 1 else None
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
            self.deploy()
        self.assertEqual(self.tags, [OPS, OPS])
        self.assertEqual(self.builds, [OPS])
        self.assertEqual(self.live[OPS]["spec"], initial["spec"])
        report = json.loads((self.root / "rollback-ops-service.json").read_text())
        self.assertEqual(report["state"], "verified")
        self.assertEqual(report["admissionTag"], "govbiz-eks/v1.123.1")
        self.assertEqual(self.live[OPS]["metadata"]["annotations"][gitops.recovery_marker(OPS)],
                         "govbiz-eks/v1.123.2")
        jobs = [r for r in self.render_tag(OPS, report["recoveryRevision"]) if r["kind"] == "Job"]
        self.assertEqual(len(jobs), 2)
        for job in jobs:
            container, = job["spec"]["template"]["spec"]["containers"]
            self.assertEqual(container["image"], receipt(self.sha)["images"][OPS])
            pre = job["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "PreSync"
            self.assertEqual(container["command"], [
                "python", "manage.py", "argo_release", "prepare" if pre else "resume",
                "--release", report["admissionTag"], *(["--runner-only"] if pre else []),
            ])
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        self.deploy()
        self.assertEqual(gitops.latest_services([OPS])[OPS][0], (123, 3))

    def test_ops_rollback_blocked_if_runner_is_unhealthy(self):
        self.configure([OPS])
        def fail(name):
            self.fail_sync(name)
            self.fail_sync(RUNNER)
        self.after_push = fail
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "rollback"):
            self.deploy()
        self.assertEqual(self.tags, [OPS])

    def test_paired_ops_failure_keeps_unchanged_runner_and_resumes_on_ops(self):
        self.configure([OPS, RUNNER])
        initial = self.live.copy()
        self.after_push = lambda name: self.fail_sync(name) if len(self.tags) == 1 else None
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
            self.deploy()
        self.assertEqual(self.tags, [OPS, OPS])
        self.assertIs(self.live[RUNNER], initial[RUNNER])
        self.assertEqual(self.live[OPS]["spec"], initial[OPS]["spec"])
        report = json.loads((self.root / "rollback-evaluation.json").read_text())
        self.assertEqual(report["state"], "verified")
        self.assertEqual(report["restored"], [OPS])
        jobs = [r for r in self.render_tag(OPS, report["recoveryRevision"]) if r["kind"] == "Job"]
        self.assertCountEqual([j["metadata"]["annotations"]["argocd.argoproj.io/hook"] for j in jobs],
                              ["PreSync", "PostSync"])

    def test_ops_success_then_interrupted_runner_reuses_same_commit_and_pause(self):
        self.configure([OPS, RUNNER])

        def interrupt(name):
            if name == RUNNER:
                raise ValueError("interrupted after Ops")

        self.before_push = interrupt
        with self.assertRaises(gitops.GitOpsDiagnosticError):
            self.deploy()
        self.assertEqual(self.tags, [OPS])
        self.assertCountEqual(self.builds, [OPS, RUNNER])
        self.before_push = lambda name: None
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        plan = gitops.selection(self.sha)
        with self.assertRaisesRegex(ValueError, "Incomplete evaluation release"):
            gitops.pending_runner("d" * 40, plan)
        original = self.registry[RUNNER]
        self.registry[RUNNER] = "sha256:" + "c" * 64
        with self.assertRaises(gitops.GitOpsDiagnosticError):
            gitops.deploy(self.sha, plan, self.output)
        self.assertEqual(self.tags, [OPS])
        self.registry[RUNNER] = original
        self.deploy()
        self.assertEqual(self.tags, [OPS, RUNNER])
        self.assertCountEqual(self.builds, [OPS, RUNNER])
        latest = gitops.latest_services([OPS, RUNNER])
        self.assertEqual(latest[OPS], latest[RUNNER])
        self.assertEqual(latest[OPS][0], (123, 1))
        self.assertEqual(gitops.selection(self.sha)["deploy"], [])

    def test_early_core_tag_survives_late_upload_failure_and_retry_skips_core(self):
        self.configure([CORE, AI])
        core_published = Event()
        self.after_push = lambda name: core_published.set() if name == CORE else None

        def hold_ai(name):
            if name == AI:
                self.assertTrue(core_published.wait(45))
                raise subprocess.CalledProcessError(1, ["docker", "push"])

        self.before_upload = hold_ai
        with self.assertRaises(subprocess.CalledProcessError):
            self.deploy()
        self.assertEqual(self.tags, [CORE])
        self.assertFalse(self.output.exists())
        self.before_upload = lambda name: None
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        self.deploy()
        self.assertEqual(self.tags, [CORE, AI])
        self.assertEqual(self.builds.count(CORE), 1)
        self.assertEqual(self.builds.count(AI), 2)
        self.assertEqual(json.loads(self.output.read_text())["selection"]["deploy"], [AI])

    def test_independent_tags_while_runner_upload_is_blocked_then_ops_before_runner(self):
        self.configure(gitops.ORDER)
        uploaded = Event()
        finished = {name: Event() for name in (CORE, AI, CATALOG)}
        ops_verified = Event()
        ready = gitops.service_ready

        def verify(name, record, settings):
            result = ready(name, record, settings)
            if name == OPS and result:
                ops_verified.set()
            return result

        def before_upload(name):
            if name == RUNNER:
                for event in finished.values():
                    self.assertTrue(event.wait(60))
                uploaded.set()

        def before_push(name):
            if name in (OPS, RUNNER):
                self.assertTrue(uploaded.is_set())
                self.assertIn(OPS, self.registry)
                self.assertIn(RUNNER, self.registry)
            if name == RUNNER:
                self.assertTrue(ops_verified.is_set())

        def after_push(name):
            if name in finished:
                finished[name].set()

        self.before_upload = before_upload
        self.before_push = before_push
        self.after_push = after_push
        def gateway(sha, path, *, expected_upstreams):
            self.assertEqual(self.tags[-2:], [OPS, RUNNER])
            self.assertEqual(expected_upstreams, gitops.gateway_upstreams())

        with (patch.object(gitops, "service_ready", side_effect=verify),
              patch.object(gitops, "deploy_gateway", side_effect=gateway) as route):
            self.gateway.return_value = True
            gitops.deploy(self.sha, None, self.output)
        route.assert_called_once()
        self.assertCountEqual(self.tags[:3], [CORE, AI, CATALOG])
        self.assertEqual(self.tags[3:], [OPS, RUNNER])
        self.assertEqual(len({r[1] for r in gitops.latest_services(gitops.ORDER).values()}), 4)
        self.assertEqual(gitops.selection(self.sha)["deploy"], [])

    def test_ecr_reuse_and_same_sha_retry_verify_previous_argo_result(self):
        self.configure([CATALOG])
        self.registry[CATALOG] = "sha256:" + "c" * 64
        self.deploy()
        self.assertEqual(self.builds, [])
        self.assertEqual(self.tags, [CATALOG])
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        # A previously deployed service must still report the exact operation revision.
        operation = self.apps[gitops.APPS[CATALOG]][1]["status"]["operationState"]
        operation["syncResult"]["revision"] = "f" * 40
        with self.assertRaisesRegex(ValueError, "before web promotion"):
            self.deploy()
        self.assertEqual(self.tags, [CATALOG])

    def test_tag_not_yet_seen_by_argo_blocks_republication(self):
        self.configure([CORE])
        git_bytes(self.root, "push", "-q", self.remote, f"{self.sha}:refs/tags/govbiz-core/v1.77.1")
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "SERVICE_TAG_PENDING"):
            self.deploy()
        self.assertEqual(self.tags, [])
        self.assertEqual(self.builds, [])

    def test_runner_tag_blocked_if_ops_loses_health_before_publication(self):
        self.configure([], runner_config=True)
        ops = self.apps[gitops.APPS[OPS]][1]["status"]

        def degrade_ops(name):
            self.assertEqual(name, RUNNER)
            ops["health"]["status"] = "Degraded"

        self.before_push = degrade_ops
        with self.assertRaises(gitops.GitOpsDiagnosticError):
            self.deploy()
        self.assertEqual(ops["health"]["status"], "Degraded")
        self.assertEqual(self.tags, [])
        self.assertEqual(gitops.latest_services([RUNNER])[RUNNER][0], (10, 1))

    def test_config_only_runner_uses_live_ops_image_and_both_hooks_without_docker(self):
        self.configure([], runner_config=True)
        self.deploy()
        self.assertFalse(self.builds)
        self.assertEqual(self.tags, [RUNNER])
        revision = gitops.latest_services([RUNNER])[RUNNER][1]
        rows = self.render_tag(RUNNER, revision)
        jobs = [r for r in rows if r["kind"] == "Job"]
        self.assertCountEqual([j["metadata"]["annotations"]["argocd.argoproj.io/hook"] for j in jobs],
                              ["PreSync", "PostSync"])
        for job in jobs:
            container, = job["spec"]["template"]["spec"]["containers"]
            self.assertEqual(container["image"], receipt(self.sha)["images"][OPS])
            phase = job["metadata"]["annotations"]["argocd.argoproj.io/hook"]
            self.assertEqual("--runner-only" in container["command"], phase == "PreSync")

    def test_first_install_preserves_complete_publication_before_registration(self):
        self.sha = "a" * 40
        with (patch.dict(os.environ, EKS_RELEASE_TARGET="bootstrap", GITHUB_EVENT_NAME="workflow_dispatch"),
              patch.object(gitops, "check_checkout"),
              patch.object(gitops.release, "publish") as images,
              patch.object(gitops, "publish") as manifests,
              patch.object(gitops, "wait") as verify):
            plan = gitops.selection(self.sha)
            self.assertEqual(plan["build"], list(gitops.ORDER))
            stages = []
            images.side_effect = lambda *args: stages.append("images")
            manifests.side_effect = lambda *args: stages.append("manifests")
            verify.side_effect = lambda *args: stages.append("verify")
            gitops.deploy(self.sha, plan, self.output)
            self.assertEqual(stages, ["images", "manifests", "verify"])
            images.assert_called_once_with(self.sha, self.output, plan)


class PlatformPublicationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, GITHUB_RUN_ID="123", GITHUB_RUN_ATTEMPT="2"))
        self.api = self.enterContext(patch.object(gitops.release.gate, "api"))
        self.check = self.enterContext(patch.object(gitops.release, "check"))

    def test_exact_attempt_and_latest_source_required(self):
        self.api.side_effect = [
            {"jobs": [{"name": "platform-rollout", "status": "completed", "conclusion": "success"},
                      {"name": "platform-publish", "status": "in_progress"}]},
            {"jobs": [{"name": "platform-publish", "status": "completed", "conclusion": "success"}]},
        ]
        stop = Event()
        with patch.object(stop, "wait") as wait:
            gitops.wait_for_platform("a" * 40, stop)
        wait.assert_called_once()
        self.api.assert_called_with("repos/ilil1/GovBiz/actions/runs/123/attempts/2/jobs?per_page=100")
        self.check.assert_called_once_with("a" * 40)

    def test_image_failure_during_ci_recheck_keeps_deployments_blocked(self):
        stop = Event()
        self.api.return_value = {"jobs": [{"name": "platform-publish", "status": "completed", "conclusion": "success"}]}
        self.check.side_effect = lambda sha: stop.set()
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "wait.platform"):
            gitops.wait_for_platform("a" * 40, stop)
        self.check.assert_called_once()

    def test_unconfirmed_platform_never_unlocks(self):
        for outcome in ("failure", "skipped", "cancelled", "timed_out", "success", "missing", "error"):
            with self.subTest(outcome=outcome):
                stop = Event()
                self.api.side_effect = OSError() if outcome == "error" else None
                self.api.return_value = {"jobs": [{"name": "platform-publish", "status": "completed", "conclusion": outcome}]}
                self.check.side_effect = ValueError("main changed")
                with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "wait.platform"):
                    gitops.wait_for_platform("a" * 40, stop, timeout=0 if outcome == "missing" else 1)
                self.assertTrue(stop.is_set())

    def test_gateway_selection_uses_base_and_overlay_excluding_docs(self):
        paths = gitops.platform_release.GATEWAY_PATHS
        baseline = {path + "/kustomization.yaml": b"old" for path in paths}
        for path in paths:
            for filename, expected in (("README.md", False), ("kustomization.yaml", True)):
                new = {**baseline, path + "/" + filename: b"new"}
                with (patch.object(gitops.platform_release, "latest_tags", return_value={"api-gateway": ((1, 1), "old")}),
                      patch.object(gitops, "tracked_files", side_effect=[new, baseline])):
                    self.assertEqual(gitops.gateway_changed("new"), expected)

    def test_parallel_images_wait_for_platform_even_with_reuse_or_gateway_only(self):
        for selected in ([], [AI], [CORE, OPS, RUNNER]):
            for outcome in ("failure", "success"):
                with self.subTest(selected=selected, outcome=outcome):
                    self.exercise(selected, outcome)

    def exercise(self, selected, outcome):
        polling, prepared = Event(), Event()
        sha = "a" * 40
        plan = {"deploy": selected, "build": selected[1:], "baselines": {CORE: "core", OPS: "ops"}}

        def status(path):
            polling.set()
            if not prepared.wait(5):
                raise AssertionError("Image preparation blocked by platform")
            return {"jobs": [{"name": "platform-publish", "status": "completed", "conclusion": outcome}]}

        def images(*args, on_ready, failed):
            self.assertTrue(polling.wait(5))
            for name in selected:
                on_ready(name, name)
            service.assert_not_called()
            gateway.assert_not_called()
            prepared.set()

        self.api.side_effect = status
        with (tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()),
              patch.dict(os.environ, EKS_RELEASE_TARGET="eks"),
              patch.object(gitops, "check_checkout"), patch.object(gitops, "selection", return_value=plan),
              patch.object(gitops, "release_settings"), patch.object(gitops, "check_baselines"),
              patch.object(gitops, "gateway_changed", return_value=True),
              patch.object(gitops, "pending_runner", return_value=None),
              patch.object(gitops.release, "publish", side_effect=images),
              patch.object(gitops, "deploy_group", return_value={"gitopsRevision": sha}) as service,
              patch.object(gitops, "deploy_gateway") as gateway, patch.object(gitops, "verify_deployed") as verify):
            receipt = Path(tmp) / "release.json"
            if outcome == "failure":
                with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "wait.platform"):
                    gitops.deploy(sha, plan, receipt)
                gateway.assert_not_called()
                service.assert_not_called()
                verify.assert_not_called()
            else:
                gitops.deploy(sha, plan, receipt)
                gateway.assert_called_once()
                self.assertEqual(service.call_count, len(selected) - int(RUNNER in selected))
                verify.assert_called_once()


class SchedulingTests(unittest.TestCase):
    def setUp(self):
        self.gateway = self.enterContext(patch.object(gitops, "gateway_changed", return_value=False))
        self.enterContext(patch.object(gitops, "wait_for_platform"))

    def test_deploy_cli_requires_preflight_before_selection_or_images(self):
        sha = "a" * 40
        argv = ["gitops.py", "deploy", "--sha", sha, "--receipt", "release.json"]
        with (patch.object(gitops.sys, "argv", argv), patch.object(gitops, "preflight") as preflight,
              patch.object(gitops, "deploy") as deploy):
            preflight.side_effect = ValueError("Unexpected Argo sync policy")
            with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "preflight"):
                gitops.main()
            deploy.assert_not_called()
            preflight.assert_called_once_with()
            preflight.side_effect = None
            gitops.main()
            deploy.assert_called_once_with(sha, None, Path("release.json"))

    def test_gateway_waits_only_for_routing_dependencies(self):
        for selected, resume, blocked in (
            ([], False, set()), ([CATALOG, AI, RUNNER], False, set()),
            ([CORE, AI], False, {CORE}), ([OPS, CATALOG], False, {OPS}),
            ([OPS, CORE, RUNNER, AI], False, {OPS, CORE, RUNNER}),
            ([RUNNER], True, {RUNNER}),
        ):
            with self.subTest(selected=selected, resume=resume):
                self.exercise_gateway(selected, resume, blocked)

    def test_upstream_failure_including_pair_recovery_prevents_gateway(self):
        for selected, resume in (([CORE], False), ([OPS, RUNNER], False), ([RUNNER], True)):
            with self.subTest(selected=selected):
                self.exercise_gateway(selected, resume, set(selected), fail="service")

    def test_gateway_recovery_still_blocks_web(self):
        self.exercise_gateway([CORE], False, {CORE}, fail="gateway")

    def exercise_gateway(self, selected, resume, blocked, fail=None):
        started = Event()
        completed = set()
        plan = {"deploy": selected, "build": [], "baselines": {CORE: "old-core", OPS: "old-ops"}}

        def publish(*args, on_ready, failed):
            for name in reversed(selected):
                on_ready(name, name)
            if not fail:
                # The build coordinator has not returned yet.
                self.assertTrue(started.wait(5))

        def service(sha, plan, images, *args):
            if fail == "service":
                raise ValueError("service restored")
            if not blocked.intersection(images):
                self.assertTrue(started.wait(5))
            completed.update(images)
            return {"gitopsRevision": "new-" + next(iter(images))}

        def gateway(sha, path, *, expected_upstreams):
            self.assertTrue(blocked <= completed)
            self.assertEqual(path.name, "gateway.json")
            self.assertEqual(expected_upstreams, {
                CORE: "new-" + CORE if CORE in blocked else "old-core",
                OPS: "new-" + OPS if OPS in blocked else "old-ops",
            })
            started.set()
            if fail == "gateway":
                raise ValueError("gateway restored")

        with (tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()),
              patch.dict(os.environ, EKS_RELEASE_TARGET="eks"),
              patch.object(gitops, "check_checkout"), patch.object(gitops, "selection", return_value=plan),
              patch.object(gitops.release, "check"), patch.object(gitops, "release_settings"),
              patch.object(gitops, "check_baselines"), patch.object(gitops, "pending_runner", return_value=resume),
              patch.object(gitops.release, "publish", side_effect=publish),
              patch.object(gitops, "deploy_group", side_effect=service),
              patch.object(gitops, "deploy_gateway", side_effect=gateway) as deploy,
              patch.object(gitops, "verify_deployed") as verify):
            def run():
                self.gateway.return_value = True
                gitops.deploy("a" * 40, plan, Path(tmp) / "release.json")
            if fail:
                with self.assertRaises(gitops.GitOpsDiagnosticError):
                    run()
                verify.assert_not_called()
                self.assertEqual(deploy.call_count, int(fail == "gateway"))
            else:
                run()
                deploy.assert_called_once()
                verify.assert_called_once()

    def test_all_service_combinations_in_both_digest_orders(self):
        sha = "a" * 40
        with (tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()),
              patch.dict(os.environ, EKS_RELEASE_TARGET="eks"),
              patch.object(gitops, "connect"), patch.object(gitops, "check_checkout"),
              patch.object(gitops, "selection") as select, patch.object(gitops.release, "check"),
              patch.object(gitops, "release_settings"), patch.object(gitops, "check_baselines"),
              patch.object(gitops, "pending_runner", return_value=None),
              patch.object(gitops, "verify_deployed") as verify,
              patch.object(gitops.release, "publish") as publish,
              patch.object(gitops, "deploy_group") as deploy_group):
            for count in range(len(gitops.ORDER) + 1):
                for names in combinations(gitops.ORDER, count):
                    for order in (names, names[::-1]):
                        with self.subTest(names=names, order=order):
                            deploy_group.reset_mock()
                            select.return_value = {"build": list(names), "deploy": list(names)}

                            def publish_images(*args, on_ready, failed, sequence=order):
                                for name in sequence:
                                    on_ready(name, name + "-digest")

                            publish.side_effect = publish_images
                            gitops.deploy(sha, select.return_value, Path(tmp) / "release.json")
                            expected = [[name] for name in names if name not in (OPS, RUNNER)]
                            evaluation = [name for name in names if name in (OPS, RUNNER)]
                            if evaluation:
                                expected.append(evaluation)
                            self.assertCountEqual([c.args[2] for c in deploy_group.call_args_list],
                                                  [{name: name + "-digest" for name in g} for g in expected])
                            self.assertCountEqual(verify.call_args.args[2], names)
