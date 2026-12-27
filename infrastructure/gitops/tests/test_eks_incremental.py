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
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from infrastructure.eks.scripts import rollback_watch
from rendered_argo import rendered_units
from test_eks_gitops import ENV, ROOT, gitops, receipt
from infrastructure.gitops.scripts.release.deployment import commit_tree
from infrastructure.gitops.scripts.release.publication_inputs import git_bytes, tracked_files

OPS, RUNNER = gitops.OPS, gitops.RUNNER
CORE, CATALOG, AI = "core-service", "catalog-service", "ai-service"


class IncrementalReleaseTests(unittest.TestCase):
    def setUp(self):
        self.gateway = self.enterContext(patch.object(gitops, "gateway_changed", return_value=False))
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
        self.enterContext(patch.object(gitops.release, "authority",
                                       return_value=SimpleNamespace(repository=gitops.release.SOURCE, branch="main")))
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
                  self.sha + ":refs/heads/main",
                  base + ":refs/tags/" + gitops.GATEWAY_PREFIX + "v1.10.1",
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
        dep, = [row for row in rows if row["kind"] in ("Deployment", "Rollout")]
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
        with patch.object(gitops, "selection", wraps=gitops.selection) as select:
            self.gateway.reset_mock()
            with (patch.object(gitops, "kube", side_effect=AssertionError("No EKS in plan")),
                  patch.object(gitops.release, "aws", side_effect=AssertionError("No AWS in plan"))):
                plan = gitops.backend_plan(self.sha)
            select.assert_called_once()
            select.side_effect = AssertionError("Reuse the Git plan")
            required = gitops.deploy_required(plan)
            if plan["build"]:
                gitops.build_images(self.sha, self.output, plan)
            with patch.object(gitops.release, "publish", side_effect=AssertionError("Image publishing belongs to build")):
                if required:
                    gitops.deploy(self.sha, self.output, plan)
                else:
                    gitops.verify_unchanged(self.sha, self.output, plan)
            self.gateway.assert_called_once()
            return required

    def fail_sync(self, name):
        status = self.apps[gitops.APPS[name]][1]["status"]
        status["operationState"]["phase"] = "Failed"
        status["health"]["status"] = "Degraded"

    def test_canary_abort_restores_previous_core_without_waiting_for_timeout(self):
        self.check_canary_abort(CORE)

    def test_canary_abort_restores_previous_ai_without_waiting_for_timeout(self):
        self.check_canary_abort(AI)

    def check_canary_abort(self, service):
        self.configure([service])
        baseline = gitops.latest_services([service])[service][1]

        def abort(name):
            if len(self.tags) == 1:
                self.apps[gitops.APPS[name]][1]["status"]["health"]["status"] = "Degraded"
                self.live[name]["status"] = {"phase": "Degraded", "abort": True}

        self.after_push = abort
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
            self.deploy()
        report = json.loads((self.root / f"rollback-{service}.json").read_text())
        self.assertEqual(report["state"], "verified")
        self.assertEqual(self.render_tag(service, baseline), self.render_tag(service, report["recoveryRevision"]))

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
        deployment, = [r for r in rows if r["kind"] in ("Deployment", "Rollout")]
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

    def open_recoveries(self, attempt):
        refs = {ref: sha for sha, ref in (line.split() for line in
                git_bytes(self.root, "ls-remote", "--refs", self.remote).decode().splitlines())}
        run = dict(head_sha=self.sha, id=123, run_attempt=attempt)
        return rollback_watch.single_checkpoints(run, refs)

    def interrupt_single(self, name, *, before=False):
        self.configure([name])
        self.original_plan = gitops.backend_plan(self.sha)

        def stop(target):
            if self.tags == [name]:
                self.fail_sync(target)
            else:
                raise KeyboardInterrupt

        def before_push(target):
            if self.tags:
                raise KeyboardInterrupt

        self.after_push = stop
        if before:
            self.before_push = before_push
        with self.assertRaises(KeyboardInterrupt):
            self.deploy()
        self.before_push = self.after_push = lambda target: None
        # A different worker has the Git checkout and original plan, no local artifacts.
        for path in self.root.glob("*.json"):
            path.unlink()
        self.assertEqual(self.open_recoveries(1)[name]["published"], not before)
        os.environ.update(GITHUB_RUN_ATTEMPT="2", GITHUB_TRIGGERING_ACTOR="github-actions[bot]")

    def complete_single(self, name):
        with (patch.object(gitops, "checked_receipt", side_effect=AssertionError("No new deployment")),
              self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ROLLBACK_VERIFIED")):
            gitops.deploy(self.sha, self.output, self.original_plan)
        self.assertEqual(self.tags, [name, name])
        self.assertEqual(self.builds, [name])
        self.assertEqual(gitops.latest_services([name])[name][0], (123, 2))
        self.assertFalse(self.open_recoveries(int(os.environ["GITHUB_RUN_ATTEMPT"])))
        report = json.loads((self.root / f"rollback-{name}.json").read_text())
        self.assertEqual(report["state"], "verified")
        if name in (OPS, RUNNER):
            self.assertEqual(report["admissionTag"], "govbiz-eks/v1.123.1")

    def test_interrupted_core_before_push_reuses_prepared_commit(self):
        self.interrupt_single(CORE, before=True)
        expected = self.open_recoveries(1)[CORE]["prepared"]
        self.complete_single(CORE)
        self.assertEqual(gitops.latest_services([CORE])[CORE][1], expected)

    def test_interrupted_catalog_after_push_only_verifies(self):
        self.interrupt_single(CATALOG)
        self.complete_single(CATALOG)

    def test_interrupted_ai_can_resume_twice_without_new_tag(self):
        self.interrupt_single(AI)
        with patch.object(gitops, "service_ready", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            gitops.deploy(self.sha, self.output, self.original_plan)
        self.assertEqual(self.open_recoveries(1), self.open_recoveries(2))
        os.environ["GITHUB_RUN_ATTEMPT"] = "3"
        self.complete_single(AI)

    def test_interrupted_preparation_replans_for_recovery_only(self):
        self.configure([CORE])
        self.after_push = self.fail_sync
        with patch.object(gitops, "recovery_baseline", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.deploy()
        self.assertIsNone(self.open_recoveries(1)[CORE]["prepared"])
        self.after_push = lambda name: None
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        self.original_plan = gitops.backend_plan(self.sha)
        self.assertEqual(gitops.backend_action(self.original_plan), "deploy")
        self.assertEqual(self.original_plan["build"], [])
        self.assertEqual(self.original_plan["deploy"], [])
        self.assertEqual(self.original_plan["rollbackRetry"], [CORE])
        self.complete_single(CORE)

    def test_parallel_recovery_skips_verified_target_and_resumes_only_open_target(self):
        self.configure([CORE, CATALOG])
        self.original_plan = gitops.backend_plan(self.sha)
        both = Event()

        def fail_both(name):
            if self.tags.count(name) == 1:
                if len(self.tags) == 2:
                    both.set()
                self.assertTrue(both.wait(45))
                self.fail_sync(name)
            elif name == CATALOG:
                raise KeyboardInterrupt

        self.after_push = fail_both
        # deploy_services waits for all futures but surfaces the first group's exception.
        with self.assertRaises(KeyboardInterrupt):
            self.deploy()
        self.assertEqual(set(self.open_recoveries(1)), {CATALOG})
        before = gitops.latest_services([CORE, CATALOG])
        os.environ.update(GITHUB_RUN_ATTEMPT="2", GITHUB_TRIGGERING_ACTOR="github-actions[bot]")
        with (patch.object(gitops, "service_ready", wraps=gitops.service_ready) as ready,
              self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ROLLBACK_VERIFIED")):
            gitops.deploy(self.sha, self.output, self.original_plan)
        self.assertEqual([c.args[0] for c in ready.call_args_list], [CATALOG])
        self.assertEqual(gitops.latest_services([CORE, CATALOG]), before)
        self.assertFalse(self.open_recoveries(2))

    def test_interrupted_recovery_refuses_other_plan_or_source_checks(self):
        self.interrupt_single(AI, before=True)
        for plan in ({**self.original_plan, "deploy": [CORE]},
                     {**self.original_plan, "baselines": {AI: self.sha}}):
            with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ROLLBACK_CONFLICT"):
                gitops.deploy(self.sha, self.output, plan)
        self.check.side_effect = ValueError("Source superseded; deploy the latest tested main")
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "SOURCE_SUPERSEDED"):
            gitops.deploy(self.sha, self.output, self.original_plan)
        self.assertEqual(self.tags, [AI])

    def test_interrupted_solo_ops_before_push_preserves_pause_owner(self):
        self.interrupt_single(OPS, before=True)
        self.complete_single(OPS)

    def test_interrupted_solo_runner_after_push_does_not_restart_hooks(self):
        self.interrupt_single(RUNNER)
        self.complete_single(RUNNER)

    def test_open_single_must_not_overwrite_newer_tag_or_redeploy(self):
        self.interrupt_single(CORE, before=True)
        git_bytes(self.root, "push", "-q", self.remote, self.sha + ":refs/tags/govbiz-core/v1.124.1")
        self.assertFalse(self.open_recoveries(1))
        with patch.object(gitops, "deploy_services") as publish, self.assertRaises(gitops.GitOpsDiagnosticError):
            gitops.deploy(self.sha, self.output, self.original_plan)
        publish.assert_not_called()
        self.assertEqual(self.tags, [CORE])

    def test_open_single_requires_fresh_failure_and_ci(self):
        self.interrupt_single(AI, before=True)
        self.sync(AI, gitops.latest_services([AI])[AI][1])
        with self.assertRaises(gitops.GitOpsDiagnosticError):
            gitops.deploy(self.sha, self.output, self.original_plan)
        self.assertEqual(self.tags, [AI])
        self.assertFalse(self.open_recoveries(2))

    def test_recovered_runner_rechecks_ops_peer_on_fresh_worker(self):
        self.interrupt_single(RUNNER)
        self.fail_sync(OPS)
        with self.assertRaises(gitops.GitOpsDiagnosticError) as error:
            gitops.deploy(self.sha, self.output, self.original_plan)
        self.assertNotIn("ROLLBACK_VERIFIED", str(error.exception))
        self.assertEqual(self.tags, [RUNNER, RUNNER])
        self.assertFalse(self.open_recoveries(2))

    def interrupt_joint_rollback(self, stop_after, *, resumed=False):
        self.configure([OPS, RUNNER], runner_config=True)
        self.original_plan = gitops.backend_plan(self.sha)

        def interrupt(name):
            if len(self.tags) == 2:
                self.fail_sync(name)
                if resumed:
                    operation = self.apps[gitops.APPS[RUNNER]][1]["status"]["operationState"]
                    for row in operation["syncResult"]["resources"]:
                        if row.get("hookType") == "PostSync":
                            row["hookPhase"] = "Succeeded"
            if len(self.tags) == stop_after:
                raise KeyboardInterrupt

        self.after_push = interrupt
        with redirect_stdout(StringIO()) as log, self.assertRaises(KeyboardInterrupt):
            self.deploy()
        self.interrupted_log = log.getvalue().encode()
        self.after_push = lambda name: None
        # A fresh Actions worker has neither the previous report nor the build receipt.
        for path in self.root.glob("*.json"):
            path.unlink()
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"

    def test_joint_retry_after_ops_recovery_reuses_pause_and_publishes_only_runner(self):
        self.interrupt_joint_rollback(3)
        published = gitops.latest_services([OPS])[OPS]
        report = rollback_watch.interrupted(self.interrupted_log)
        refs = {"refs/heads/main": self.sha}
        for row in git_bytes(self.root, "ls-remote", "--refs", self.remote).decode().splitlines():
            sha, ref = row.split()
            refs[ref] = sha
        run = dict(head_sha=self.sha, id=123, run_attempt=1)
        self.assertTrue(rollback_watch.matches(run, report, refs))
        stored = rollback_watch.checkpoint(run, refs)
        self.assertEqual(stored["recoveryRevisions"], report["recoveryRevisions"])
        self.assertTrue(rollback_watch.matches(run, stored, refs))
        plan = gitops.backend_plan(self.sha)
        self.assertEqual(gitops.backend_action(plan), "deploy")
        self.assertEqual(plan["build"], [])
        with (patch.dict(os.environ, GITHUB_TRIGGERING_ACTOR="github-actions[bot]"),
              redirect_stdout(StringIO()) as recovered,
              self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "JOINT_ROLLBACK_VERIFIED")):
            self.deploy()
        self.assertIsNone(rollback_watch.interrupted(recovered.getvalue().encode()))
        self.assertEqual(self.tags, [OPS, RUNNER, OPS, RUNNER])
        self.assertCountEqual(self.builds, [OPS, RUNNER])
        latest = gitops.latest_services([OPS, RUNNER])
        closed = git_bytes(self.root, "ls-remote", "--refs", self.remote,
                           "refs/tags/govbiz-joint/123/2/verified")
        self.assertTrue(closed.startswith(report["failedRevision"].encode()))
        self.assertEqual(latest[OPS], published)
        self.assertEqual(latest[RUNNER][0], (123, 2))
        report = json.loads((self.root / "rollback-evaluation.json").read_text())
        self.assertEqual(report["state"], "verified")
        self.assertEqual(report["cause"], "ARGO_SYNC_FAILED")
        self.assertEqual(report["restored"], [OPS, RUNNER])
        job, = [r for r in self.render_tag(RUNNER, latest[RUNNER][1]) if r["kind"] == "Job"]
        self.assertEqual(job["spec"]["template"]["spec"]["containers"][0]["command"][-3:],
                         ["resume", "--release", "govbiz-eks/v1.123.1"])

    def test_joint_retry_after_runner_publication_rechecks_hooks_without_push(self):
        self.interrupt_joint_rollback(4, resumed=True)
        latest = gitops.latest_services([OPS, RUNNER])
        # Rerunning only the failed job reuses the original Actions plan.
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "JOINT_ROLLBACK_VERIFIED"):
            gitops.deploy(self.sha, self.output, self.original_plan)
        report = json.loads((self.root / "rollback-evaluation.json").read_text())
        self.assertEqual(report["admissionTag"], "govbiz-eks/v1.123.2")
        self.assertEqual(report["state"], "verified")
        self.assertEqual(gitops.latest_services([OPS, RUNNER]), latest)
        self.assertEqual(self.tags, [OPS, RUNNER, OPS, RUNNER])

    def test_joint_retry_before_first_recovery_tag_requires_failed_run(self):
        self.interrupt_joint_rollback(2)
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "JOINT_ROLLBACK_VERIFIED"):
            self.deploy()
        self.assertEqual(self.tags, [OPS, RUNNER, OPS, RUNNER])
        for version, _ in gitops.latest_services([OPS, RUNNER]).values():
            self.assertEqual(version, (123, 4))

    def test_joint_retry_before_first_tag_reestablishes_timeout(self):
        self.interrupt_joint_rollback(2)
        status = self.apps[gitops.APPS[RUNNER]][1]["status"]
        status["operationState"]["phase"] = "Succeeded"
        status["health"]["status"] = "Progressing"
        with patch.object(gitops, "time") as clock:
            clock.monotonic.side_effect = [0, 1199, 1200, 1201, 1202, 1203, 1204]
            with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "JOINT_ROLLBACK_VERIFIED"):
                self.deploy()
            clock.sleep.assert_called_once_with(1)
        report = json.loads((self.root / "rollback-evaluation.json").read_text())
        self.assertEqual(report["cause"], "ARGO_SYNC_TIMEOUT")
        self.assertEqual(report["admissionTag"], "govbiz-eks/v1.123.4")

    def test_joint_retry_healthy_original_release_verifies_without_rollback(self):
        self.configure([OPS, RUNNER])
        self.deploy()
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        self.deploy()
        self.assertEqual(self.tags, [OPS, RUNNER])
        self.assertFalse((self.root / "rollback-evaluation.json").exists())

    def test_joint_retry_blocks_changed_runner_or_failed_ops_recovery(self):
        self.interrupt_joint_rollback(3)
        self.fail_sync(OPS)
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
            self.deploy()
        plan = gitops.backend_plan(self.sha)
        rev = gitops.latest_services([RUNNER])[RUNNER][1]
        git_bytes(self.root, "push", "-q", self.remote, rev + ":refs/tags/govbiz-evaluation-runner/v1.124.1")
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "JOINT_ROLLBACK_CONFLICT"):
            gitops.deploy(self.sha, self.output, plan)
        self.assertEqual(self.tags, [OPS, RUNNER, OPS])

    def test_paired_recovery_stops_before_resume_when_ops_recovery_fails(self):
        self.configure([OPS, RUNNER])
        self.after_push = lambda name: self.fail_sync(name) if len(self.tags) >= 2 else None
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
            self.deploy()
        self.assertEqual(self.tags, [OPS, RUNNER, OPS])
        report = json.loads((self.root / "rollback-evaluation.json").read_text())
        self.assertEqual(report["restored"], [])
        self.assertNotEqual(report["state"], "verified")
        blocked = git_bytes(self.root, "ls-remote", "--refs", self.remote,
                            "refs/tags/govbiz-joint/123/1/blocked")
        self.assertTrue(blocked.startswith(report["failedRevision"].encode()))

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
            self.deploy()
        self.assertEqual(self.tags, [OPS])
        self.registry[RUNNER] = original
        self.deploy()
        self.assertEqual(self.tags, [OPS, RUNNER])
        self.assertCountEqual(self.builds, [OPS, RUNNER])
        latest = gitops.latest_services([OPS, RUNNER])
        self.assertEqual(latest[OPS], latest[RUNNER])
        self.assertEqual(latest[OPS][0], (123, 1))
        self.assertEqual(gitops.selection(self.sha)["deploy"], [])

    def test_late_upload_failure_blocks_all_tags_and_retry_reuses_core(self):
        self.configure([CORE, AI])
        core_uploaded = Event()
        def digest(repo, tag):
            value = self.digest(repo, tag)
            if repo.endswith("/" + CORE) and value:
                core_uploaded.set()
            return value

        gitops.release.digest.side_effect = digest

        def hold_ai(name):
            if name == AI:
                self.assertTrue(core_uploaded.wait(45))
                raise subprocess.CalledProcessError(1, ["docker", "push"])

        self.before_upload = hold_ai
        with self.assertRaises(subprocess.CalledProcessError):
            self.deploy()
        self.assertEqual(self.tags, [])
        self.assertFalse(self.output.exists())
        self.before_upload = lambda name: None
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        self.deploy()
        self.assertCountEqual(self.tags, [CORE, AI])
        self.assertEqual(self.builds.count(CORE), 1)
        self.assertEqual(self.builds.count(AI), 2)
        self.assertCountEqual(json.loads(self.output.read_text())["selection"]["deploy"], [CORE, AI])

    def test_gateway_retag_after_build_blocks_all_publication_even_for_same_commit(self):
        self.configure([CORE])
        plan = gitops.backend_plan(self.sha)
        gitops.build_images(self.sha, self.output, plan)
        gateway = json.loads(self.output.read_text())["selection"]["gateway"]
        self.assertIs(gateway["changed"], False)
        git_bytes(self.root, "push", "-q", self.remote,
                  gateway["sha"] + ":refs/tags/" + gitops.GATEWAY_PREFIX + "v1.11.1")
        with self.assertRaisesRegex(ValueError, "Gateway tag changed"):
            gitops.deploy(self.sha, self.output, plan)
        self.assertEqual(self.tags, [])
        self.gateway.assert_called_once()

    def test_complete_build_before_parallel_tags_then_ops_before_runner(self):
        self.configure(gitops.ORDER)
        ops_verified = Event()
        ready = gitops.service_ready

        def verify(name, record, settings):
            result = ready(name, record, settings)
            if name == OPS and result:
                ops_verified.set()
            return result

        def before_push(name):
            self.assertCountEqual(self.registry, gitops.ORDER)
            if name == RUNNER:
                self.assertTrue(ops_verified.is_set())

        self.before_push = before_push

        def gateway(sha, path, *, expected_upstreams, baseline):
            self.assertEqual(baseline[0], (10, 1))
            self.assertTrue({CORE, OPS, RUNNER} <= set(self.tags))
            self.assertEqual(expected_upstreams, gitops.gateway_upstreams())

        with (patch.object(gitops, "service_ready", side_effect=verify),
              patch.object(gitops, "deploy_gateway", side_effect=gateway) as route):
            self.gateway.return_value = True
            self.deploy()
        route.assert_called_once()
        self.assertCountEqual(self.tags, gitops.ORDER)
        self.assertLess(self.tags.index(OPS), self.tags.index(RUNNER))
        self.assertEqual(len({r[1] for r in gitops.latest_services(gitops.ORDER).values()}), 4)
        self.assertEqual(gitops.selection(self.sha)["deploy"], [])

    def test_unchanged_release_saves_receipt_but_gateway_only_still_deploys(self):
        self.configure([])
        with patch.object(gitops, "deploy", side_effect=AssertionError("Unexpected deployment")):
            self.assertFalse(self.deploy())
        record = json.loads(self.output.read_text())
        self.assertEqual(record["images"], record["selection"]["installed"])
        self.assertEqual(record["selection"]["deploy"], [])
        self.assertFalse(record["selection"]["gateway"]["changed"])
        tags = gitops.backend_tags()
        retagged = {**tags, "api-gateway": ((11, 1), tags["api-gateway"][1])}
        with patch.object(gitops, "backend_tags", side_effect=[tags, retagged]):
            with self.assertRaisesRegex(ValueError, "Gateway tag changed"):
                self.deploy()
        self.gateway.return_value = True
        with patch.object(gitops, "deploy_gateway") as route:
            self.assertTrue(self.deploy())
            route.assert_called_once()
        self.assertEqual(self.builds, [])
        self.assertEqual(self.tags, [])

    def test_ecr_reuse_and_same_sha_retry_verify_previous_argo_result(self):
        self.configure([CATALOG])
        self.registry[CATALOG] = "sha256:" + "c" * 64
        self.deploy()
        self.assertEqual(self.builds, [])
        self.assertEqual(self.tags, [CATALOG])
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        self.assertFalse(self.deploy())
        # A previously deployed service must still report the exact operation revision.
        operation = self.apps[gitops.APPS[CATALOG]][1]["status"]["operationState"]
        operation["syncResult"]["revision"] = "f" * 40
        with self.assertRaisesRegex(ValueError, "before web promotion"):
            self.deploy()
        self.assertEqual(self.tags, [CATALOG])

    def test_docs_skip_needs_previous_success_unchanged_tags_and_no_pending_work(self):
        self.configure([])
        base = self.sha
        self.sha = commit_tree(self.root, {"docs/intro.md": b"new"}, base=base)
        git_bytes(self.root, "update-ref", "HEAD", self.sha)
        with (patch.dict(os.environ, GITHUB_EVENT_NAME="workflow_run", BACKEND_VERIFIED_RUN="11",
                         VERIFIED_SHA=base, EKS_RELEASE_TARGET=""),
              patch.object(gitops, "kube", side_effect=AssertionError("No EKS for docs")),
              patch.object(gitops.release, "aws", side_effect=AssertionError("No AWS for docs"))):
            plan = gitops.backend_plan(self.sha)
            self.assertFalse(gitops.deploy_required(plan))
            with (patch.object(gitops, "git_bytes", wraps=git_bytes) as reads,
                  patch.object(gitops, "verified_baseline", side_effect=AssertionError("No history required")),
                  patch.object(gitops, "pending_runner", side_effect=AssertionError("Already checked in plan"))):
                gitops.reuse_backend(self.sha, plan, self.output)
                self.assertEqual([call.args[1] for call in reads.call_args_list], ["rev-parse", "ls-remote"])
            self.assertEqual(json.loads(self.output.read_text())["verifiedByRun"], 11)
            latest = gitops.backend_tags()
            for change in ({"GITHUB_RUN_ATTEMPT": "2"}, {"BACKEND_VERIFIED_RUN": "9"},
                           {"VERIFIED_SHA": ""}, {"VERIFIED_SHA": "f" * 40},
                           {"GITHUB_EVENT_NAME": "workflow_dispatch"}):
                with patch.dict(os.environ, change):
                    self.assertFalse(gitops.verified_baseline(self.sha, latest))
            with patch.object(gitops, "pending_runner", side_effect=ValueError("Incomplete evaluation release")):
                with self.assertRaisesRegex(ValueError, "Incomplete evaluation"):
                    gitops.backend_plan(self.sha)
            git_bytes(self.root, "push", "-q", self.remote,
                      latest[CORE][1] + ":refs/tags/govbiz-core/v1.12.1")
            with self.assertRaisesRegex(ValueError, "Cannot reuse"):
                gitops.reuse_backend(self.sha, plan, self.output)

    def test_platform_only_reuses_evidence_without_aws_and_rejects_changed_tags(self):
        self.configure([])
        base = self.sha
        self.sha = commit_tree(self.root, {"infrastructure/gitops/charts/redis/values.yaml": b"change"}, base=base)
        git_bytes(self.root, "update-ref", "HEAD", self.sha)
        with (patch.dict(os.environ, GITHUB_EVENT_NAME="workflow_run", BACKEND_VERIFIED_RUN="11", VERIFIED_SHA=base),
              patch.object(gitops, "kube", side_effect=AssertionError("No EKS when reusing")),
              patch.object(gitops.release, "aws", side_effect=AssertionError("No AWS when reusing"))):
            plan = gitops.backend_plan(self.sha)
            self.check.assert_not_called()
            self.assertFalse(gitops.deploy_required(plan))
            gitops.reuse_backend(self.sha, plan, self.output)
            self.assertEqual(json.loads(self.output.read_text())["verifiedByRun"], 11)
            for change in ({"GITHUB_RUN_ATTEMPT": "2"}, {"GITHUB_EVENT_NAME": "workflow_dispatch"},
                           {"BACKEND_VERIFIED_RUN": "9"}, {"BACKEND_VERIFIED_RUN": "123"}, {"VERIFIED_SHA": ""}):
                with patch.dict(os.environ, change), self.assertRaisesRegex(ValueError, "Cannot reuse"):
                    gitops.reuse_backend(self.sha, plan, self.output)
            latest = gitops.backend_tags()
            latest[CORE] = ((11, 1), latest[CORE][1])
            with patch.object(gitops, "backend_tags", return_value=latest), self.assertRaisesRegex(ValueError, "Cannot reuse"):
                gitops.reuse_backend(self.sha, plan, self.output)

    def test_verified_build_keeps_permission_guard_and_deploy_checks_live_state(self):
        self.configure([CORE])
        base = git_bytes(self.root, "rev-parse", "HEAD^").decode().strip()
        with patch.dict(os.environ, GITHUB_EVENT_NAME="workflow_run", BACKEND_VERIFIED_RUN="11", VERIFIED_SHA=base):
            plan = gitops.backend_plan(self.sha)
            path = self.root / "plan.json"
            path.write_text(json.dumps(plan))
            argv = ["gitops.py", "build", "--sha", self.sha, "--plan", str(path),
                    "--receipt", str(self.output)]
            target = (ENV["AWS_ACCOUNT_ID"], ENV["AWS_REGION"], ENV["EKS_CLUSTER_NAME"])
            original = subprocess.run
            probes = []
            def command(args, **kwargs):
                if args[0] == "kubectl" and "can-i" in args:
                    probes.append(tuple(args))
                    return subprocess.CompletedProcess(args, 1, stdout="no")
                return original(args, **kwargs)
            with (patch.object(gitops.sys, "argv", argv), patch.object(gitops, "connect", return_value=target),
                  patch.object(gitops.subprocess, "run", side_effect=command),
                  patch.object(gitops, "kube", side_effect=AssertionError("No installation reads before build")),
                  patch.object(gitops.release, "validate_selection", wraps=gitops.release.validate_selection) as validate,
                  patch.object(gitops, "verified_baseline", side_effect=AssertionError("No ancestry lookup")),
                  patch.object(gitops, "git_bytes", wraps=git_bytes) as reads):
                gitops.main()
                validate.assert_called_once_with(plan, self.sha)
                self.assertEqual(sum(c.args[1] == "rev-parse" for c in reads.call_args_list), 1)
            self.assertEqual(len(set(probes)), 49)
            self.assertEqual(self.builds, [CORE])
            self.check.assert_called_once_with(self.sha)
            self.live[CORE]["spec"]["template"]["spec"]["containers"][0]["image"] = "changed"
            with self.assertRaisesRegex(ValueError, "Live Deployment differs"):
                gitops.deploy(self.sha, self.output, plan)
            self.assertFalse(self.tags)

    def test_single_service_reuses_success_but_rechecks_git_tag(self):
        self.configure([CORE])
        with (patch.object(gitops, "service_ready", wraps=gitops.service_ready) as ready,
              patch.object(gitops, "latest_services", wraps=gitops.latest_services) as latest):
            self.deploy()
            self.assertEqual([call.args[0] for call in ready.call_args_list], [CORE])
            latest.assert_called_with(gitops.ORDER)

    def test_unchanged_cli_reuses_connection_and_snapshot_but_refreshes_health(self):
        self.configure([])
        plan = gitops.backend_plan(self.sha)
        path = self.root / "plan.json"
        path.write_text(json.dumps(plan))
        target = (ENV["AWS_ACCOUNT_ID"], ENV["AWS_REGION"], ENV["EKS_CLUSTER_NAME"])
        argv = ["gitops.py", "verify-unchanged", "--sha", self.sha, "--plan", str(path),
                "--receipt", str(self.output), "--check-web"]
        with (patch.object(gitops.sys, "argv", argv), patch.object(gitops, "connect", return_value=target) as connect,
              patch.object(gitops, "kube", side_effect=self.kube) as kube,
              patch.object(gitops.release, "settings", side_effect=AssertionError("Duplicate STS")),
              patch.object(gitops, "pre_build_check") as health):
            original = subprocess.run
            def command(args, **kwargs):
                if args[0] == "kubectl" and "can-i" in args:
                    return subprocess.CompletedProcess(args, 1, stdout="no")
                return original(args, **kwargs)
            with patch.object(gitops.subprocess, "run", side_effect=command):
                gitops.main()
            connect.assert_called_once_with()
            self.assertEqual(kube.call_count, 10)
            health.assert_called_once_with(self.sha, connected=True)

    def test_web_only_plan_requires_valid_records_and_matching_live_images(self):
        self.configure([])
        self.sha = commit_tree(self.root, {"frontend/web/src/page.tsx": b"web"}, base=self.sha)
        git_bytes(self.root, "update-ref", "HEAD", self.sha)
        plan = gitops.backend_plan(self.sha)
        self.assertEqual(plan["build"], [])
        self.assertFalse(gitops.deploy_required(plan))
        self.live[OPS]["spec"]["template"]["spec"]["containers"][0]["image"] = "changed"
        with self.assertRaisesRegex(ValueError, "Live Deployment differs"):
            gitops.verify_unchanged(self.sha, self.output, plan)
        self.assertFalse(self.output.exists())
        git_bytes(self.root, "push", "-q", self.remote, f"{self.sha}:refs/tags/govbiz-core/v1.77.1")
        with self.assertRaises(subprocess.CalledProcessError):
            gitops.backend_plan(self.sha)

    def test_tag_not_yet_seen_by_argo_blocks_republication(self):
        self.configure([CORE])
        old = gitops.latest_services([CORE])[CORE][1]
        pending = commit_tree(self.root, {"release-record.json": git_bytes(self.root, "show", old + ":release-record.json")}, base=old)
        git_bytes(self.root, "push", "-q", self.remote, f"{pending}:refs/tags/govbiz-core/v1.77.1")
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
        self.assertTrue(self.deploy())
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
            images.side_effect = lambda *args, **kwargs: stages.append("images")
            manifests.side_effect = lambda *args: stages.append("manifests")
            verify.side_effect = lambda *args, **kwargs: stages.append("verify")
            with (patch.object(gitops, "preflight", return_value=({}, None)),
                  patch.object(gitops.sys, "argv", ["gitops.py", "bootstrap", "--sha", self.sha,
                                                    "--receipt", str(self.output)])):
                gitops.main()
            self.assertEqual(stages, ["images", "manifests", "verify"])
            images.assert_called_once_with(self.sha, self.output, plan, target=None)


class PlatformPublicationTests(unittest.TestCase):
    def test_gateway_selection_uses_base_and_overlay_excluding_docs(self):
        paths = gitops.platform_release.GATEWAY_PATHS
        baseline = {path + "/kustomization.yaml": b"old" for path in paths}
        for path in paths:
            for filename, expected in (("README.md", False), ("kustomization.yaml", True)):
                new = {**baseline, path + "/" + filename: b"new"}
                with patch.object(gitops, "tracked_files", side_effect=[new, baseline]):
                    self.assertEqual(gitops.gateway_changed("new", "old"), expected)

    def test_deploy_consumes_build_plan_and_rejects_drift_before_scheduling(self):
        sha = "a" * 40
        record = receipt(sha)
        installed = record["images"].copy()
        plan = dict(sourceSha=sha, build=[CORE], deploy=[CORE, RUNNER],
                    installed=installed, baselines=dict.fromkeys(gitops.ORDER, "b" * 40),
                    gateway={"changed": False},
                    reuse={n: image for n, image in installed.items() if n != CORE})
        record["selection"] = plan
        record["images"][CORE] = installed[CORE].replace("a" * 64, "c" * 64)
        with (tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, ENV, GITHUB_RUN_ATTEMPT="1"),
              patch.object(gitops, "check_checkout"), patch.object(gitops, "selection") as select,
              patch.object(gitops, "live_baseline", return_value=("b" * 40, {"images": installed})),
              patch.object(gitops, "deploy_services") as start):
            path = Path(tmp) / "release.json"
            path.write_text(json.dumps(record))
            gitops.deploy(sha, path, plan)
            start.assert_called_once_with(sha, plan, record["images"], path)
            start.reset_mock()
            for change in (
                {"sourceSha": "f" * 40}, {"deploy": []}, {"deploy": [CORE, CORE]},
                {"build": [CORE, CORE]}, {"reuse": {}}, {"installed": {}},
                {"baselines": {**plan["baselines"], AI: "d" * 40}},
                {"installed": {**installed, CORE: record["images"][CORE]}},
                {"reuse": {**plan["reuse"], RUNNER: "changed"}},
            ):
                altered = {**plan, **change}
                with self.subTest(change=list(change)), self.assertRaises((ValueError, gitops.GitOpsDiagnosticError)):
                    path.write_text(json.dumps({**record, "selection": altered}))
                    gitops.deploy(sha, path, altered)
            with self.assertRaisesRegex(ValueError, "differs from deployment plan"):
                gitops.deploy(sha, path, plan)
            start.assert_not_called()
            select.assert_not_called()


class SchedulingTests(unittest.TestCase):
    def test_backend_action_requires_a_verified_unchanged_plan_for_reuse(self):
        plan = {"deploy": [], "gateway": {"changed": False}}
        self.assertEqual(gitops.backend_action(plan), "verify")
        plan["verifiedBaseline"] = {"run": 11}
        self.assertEqual(gitops.backend_action(plan), "reuse")
        plan["gateway"]["changed"] = True
        self.assertEqual(gitops.backend_action(plan), "deploy")
        plan["gateway"]["changed"] = False
        plan["deploy"] = [CORE]
        self.assertEqual(gitops.backend_action(plan), "deploy")

    def setUp(self):
        self.baseline = ((10, 1), "b" * 40)
        self.enterContext(patch.object(gitops, "backend_baselines", return_value=self.baseline))
        self.enterContext(patch.object(gitops, "gateway_changed", side_effect=AssertionError("already planned")))

    def test_plan_cli_outputs_only_after_success_without_cluster_credentials(self):
        sha = "a" * 40
        argv = ["gitops.py", "plan", "--sha", sha]
        with (patch.object(gitops.sys, "argv", argv), patch.object(gitops, "preflight") as preflight,
              patch.object(gitops, "backend_plan") as select, tempfile.TemporaryDirectory() as tmp,
              patch.dict(os.environ, GITHUB_OUTPUT=str(Path(tmp) / "output"))):
            path = Path(tmp) / "output"
            for build, deploy, gateway in (([], [], False), ([], [], True), ([], [CORE], False), ([AI], [AI], False)):
                plan = {"build": build, "deploy": deploy, "gateway": {"changed": gateway}}
                select.return_value = plan
                path.write_text("")
                gitops.main()
                values = dict(line.split("=", 1) for line in path.read_text().splitlines())
                self.assertEqual(json.loads(values["plan"]), plan)
                self.assertEqual(values["gateway_changed"], json.dumps(gateway))
                self.assertEqual(values["build_required"], json.dumps(bool(build)))
                self.assertEqual(values["backend_action"], "deploy" if deploy or gateway else "verify")
            select.side_effect = ValueError("Missing record")
            path.write_text("")
            with self.assertRaises(gitops.GitOpsDiagnosticError):
                gitops.main()
            self.assertFalse(path.read_text())
            preflight.assert_not_called()

    def test_build_deploy_and_skip_require_preflight_and_use_plan(self):
        sha = "a" * 40
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            plan = dict(sourceSha=sha, build=[CORE], deploy=[CORE], gateway={"changed": False},
                        reuse={n: "digest" for n in gitops.ORDER if n != CORE})
            path.write_text(json.dumps(plan))
            for command, fn in (("build", "build_images"), ("deploy", "deploy"), ("verify-unchanged", "verify_unchanged")):
                argv = ["gitops.py", command, "--sha", sha, "--receipt", "release.json", "--plan", str(path)]
                with (patch.object(gitops.sys, "argv", argv), patch.object(gitops, "preflight") as preflight,
                      patch.object(gitops, fn) as run, patch.object(gitops, "publish") as publish):
                    preflight.side_effect = ValueError("Unexpected Argo sync policy")
                    with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "preflight"):
                        gitops.main()
                    run.assert_not_called()
                    preflight.side_effect = None
                    preflight.return_value = ({}, None)
                    gitops.main()
                    run.assert_called_once_with(sha, Path("release.json"), plan, snapshot={}, target=None)
                    publish.assert_not_called()

    def test_automatic_rerun_cannot_fall_through_to_normal_deployment(self):
        with (patch.dict(os.environ, GITHUB_TRIGGERING_ACTOR="github-actions[bot]", GITHUB_RUN_ATTEMPT="2"),
              patch.object(gitops, "check_checkout"), patch.object(gitops, "resume_joint_rollback"),
              patch.object(gitops, "deploy_services") as publish,
              self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "JOINT_ROLLBACK_CONFLICT")):
            gitops.deploy("a" * 40, Path("release.json"), {"deploy": [OPS, RUNNER]})
        publish.assert_not_called()

    def test_rerun_checks_permissions_then_recovery_before_idle_installation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            path.write_text(json.dumps({"deploy": [OPS, RUNNER], "gateway": {"changed": False}}))
            argv = ["gitops.py", "deploy", "--sha", "a" * 40, "--receipt", "release.json", "--plan", str(path)]
            events = []
            with (patch.object(gitops.sys, "argv", argv), patch.dict(os.environ, GITHUB_RUN_ATTEMPT="2"),
                  patch.object(gitops, "preflight", return_value=(None, None)) as preflight,
                  patch.object(gitops, "check_checkout"),
                  patch.object(gitops, "resume_joint_rollback", side_effect=lambda *a: events.append("resume")),
                  patch.object(gitops, "check_installation", side_effect=lambda **kw: events.append("idle")),
                  patch.object(gitops, "checked_receipt", side_effect=ValueError("No receipt")),
                  self.assertRaises(gitops.GitOpsDiagnosticError)):
                gitops.main()
            preflight.assert_called_once_with(permissions_only=True)
            self.assertEqual(events, ["resume", "idle"])

    def test_bad_gateway_plan_blocks_service_and_gateway_before_any_tags(self):
        valid = {"changed": True, "version": [10, 1], "sha": self.baseline[1]}
        with (patch.object(gitops.release, "check"), patch.object(gitops, "release_settings"),
              patch.object(gitops, "deploy_group") as group, patch.object(gitops, "deploy_gateway") as gateway):
            for item in (None, {}, {**valid, "changed": "false"}, {**valid, "sha": "c" * 40},
                         {**valid, "version": [10, 2]}):
                with self.subTest(item=item), self.assertRaisesRegex(ValueError, "Gateway"):
                    gitops.deploy_services("a" * 40, {"deploy": [CORE], "gateway": item}, {}, Path("release.json"))
            group.assert_not_called()
            gateway.assert_not_called()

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
        plan = {"gateway": {"changed": True, "version": [10, 1], "sha": self.baseline[1]},
                "deploy": selected, "build": [], "baselines": {CORE: "old-core", OPS: "old-ops"}}

        def service(sha, plan, images, *args):
            if fail == "service":
                raise ValueError("service restored")
            if not blocked.intersection(images):
                self.assertTrue(started.wait(5))
            completed.update(images)
            return {"gitopsRevision": "new-" + next(iter(images))}

        def gateway(sha, path, *, expected_upstreams, baseline):
            self.assertEqual(baseline, self.baseline)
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
              patch.object(gitops, "deploy_group", side_effect=service),
              patch.object(gitops, "deploy_gateway", side_effect=gateway) as deploy,
              patch.object(gitops, "verify_deployed") as verify):
            def run():
                gitops.deploy_services("a" * 40, plan, {n: n for n in selected}, Path(tmp) / "release.json")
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
              patch.dict(os.environ, EKS_RELEASE_TARGET="eks", GITHUB_RUN_ATTEMPT="1"),
              patch.object(gitops, "connect"), patch.object(gitops, "check_checkout"),
              patch.object(gitops.release, "check"),
              patch.object(gitops, "release_settings"), patch.object(gitops, "check_baselines"),
              patch.object(gitops, "pending_runner", return_value=None),
              patch.object(gitops, "verify_deployed") as verify,
              patch.object(gitops, "deploy_group") as deploy_group):
            for count in range(len(gitops.ORDER) + 1):
                for names in combinations(gitops.ORDER, count):
                    for order in (names, names[::-1]):
                        with self.subTest(names=names, order=order):
                            deploy_group.reset_mock()
                            plan = {"build": list(names), "deploy": list(names),
                                    "gateway": {"changed": False, "version": [10, 1], "sha": self.baseline[1]}}
                            images = {name: name + "-digest" for name in order}
                            gitops.deploy_services(sha, plan, images, Path(tmp) / "release.json")
                            expected = [[name] for name in names if name not in (OPS, RUNNER)]
                            evaluation = [name for name in names if name in (OPS, RUNNER)]
                            if evaluation:
                                expected.append(evaluation)
                            self.assertCountEqual([c.args[2] for c in deploy_group.call_args_list],
                                                  [{name: name + "-digest" for name in g} for g in expected])
                            self.assertCountEqual(verify.call_args.args[2], names)
                            self.assertEqual(verify.call_args.kwargs["just_verified"],
                                             names[0] if count == 1 and not evaluation else None)
