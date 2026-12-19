"""Offline EKS selection, service rendering, hook ownership and immutable tag tests."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


from test_eks_gitops import ENV, ROOT, TAG, gitops, receipt
from infrastructure.gitops.scripts.release.app_manifests import build
from infrastructure.gitops.scripts.release.publication_inputs import git_bytes, write_files


class ServiceReleases(unittest.TestCase):
    def test_service_tags_render_only_the_selected_objects_and_distinct_hooks(self):
        record = receipt("a" * 40)
        apps = ROOT / gitops.APP_PATH
        source = {p.relative_to(ROOT).as_posix(): p.read_bytes() for p in apps.rglob("*") if p.is_file()}
        with patch.object(gitops, "tracked_files", return_value=source):
            files = gitops.bundle(ROOT, record, TAG)
        cases = [
            (["catalog-service"], {}),
            ([gitops.OPS], {gitops.OPS: ["prepare", "resume"]}),
            ([gitops.RUNNER], {gitops.RUNNER: ["prepare", "resume"]}),
            (gitops.ORDER, {gitops.OPS: ["prepare"], gitops.RUNNER: ["resume"]}),
        ]
        for selected, phases in cases:
            with self.subTest(selected=selected), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                write_files(root, gitops.service_files(files, selected))
                self.assertCountEqual([p.name for p in (root / "release").iterdir()], selected)
                seen = set()
                for name in selected:
                    directory = gitops.DECLARATIONS / name
                    project, app = build(directory)
                    gitops.check_application(app)
                    self.assertEqual(app["spec"]["source"]["tagPrefix"], gitops.APPS[name] + "/")
                    rows = build(root / app["spec"]["source"]["path"])
                    deployment, = [r for r in rows if r["kind"] == "Deployment"]
                    self.assertEqual(deployment["metadata"]["name"], name)
                    budget, = [r for r in rows if r["kind"] == "PodDisruptionBudget"]
                    selector = budget["spec"]["selector"]["matchLabels"]
                    self.assertEqual(selector["app.kubernetes.io/name"], name)
                    self.assertEqual(budget["metadata"]["namespace"], deployment["metadata"]["namespace"])
                    self.assertEqual(budget["spec"]["minAvailable"], 1)
                    self.assertLessEqual(selector.items(), deployment["spec"]["template"]["metadata"]["labels"].items())
                    jobs = [r for r in rows if r["kind"] == "Job"]
                    self.assertCountEqual([r["metadata"]["name"] for r in jobs],
                                          [name + "-release-" + phase for phase in phases.get(name, [])])
                    for job in jobs:
                        container, = job["spec"]["template"]["spec"]["containers"]
                        self.assertEqual(container["image"], record["images"][gitops.OPS])
                        self.assertEqual(container["command"][-1], TAG)
                        self.assertEqual(job["metadata"]["namespace"], "govbiz-msa")
                    for row in rows:
                        key = (row["kind"], row["metadata"]["namespace"], row["metadata"]["name"])
                        self.assertNotIn(key, seen)
                        seen.add(key)
                        self.assertIn(key[1], [d["namespace"] for d in project["spec"]["destinations"]])
                        self.assertIn(key[0], [d["kind"] for d in project["spec"]["namespaceResourceWhitelist"]])

    def test_live_baselines_shared_inputs_config_only_and_no_change(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, ENV, EKS_RELEASE_TARGET="eks"):
            root = Path(tmp)
            def git(*args):
                return git_bytes(root, *args).decode().strip()
            def commit(path, content):
                f = root / path
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(content)
                git("add", path)
                git("-c", "user.name=test", "-c", "user.email=test@example.org",
                    "-c", "commit.gpgsign=false", "commit", "-qm", "change")
                return git("rev-parse", "HEAD")
            git("init", "-q")
            base = commit("README.md", "initial")
            previous = receipt(base)
            rev = commit("release-record.json", json.dumps(previous))
            app = {"status": {"sync": {"status": "Synced", "revision": rev},
                              "operationState": {"phase": "Succeeded"}, "health": {"status": "Healthy"}}}
            def live(ns, kind, name):
                if kind == "application":
                    return app
                mapping = next(m for _, n, m in gitops.release.TARGETS if n == name)
                return {"spec": {"template": {"metadata": {"annotations": {"govbiz.io/source-sha": base}},
                    "spec": {"containers": [{"name": k, "image": previous["images"][v]} for k, v in mapping.items()]}}}}
            def rendered(sha):
                return {n: (n == "core-service" and sha == config) for n in gitops.ORDER}
            with (patch.object(gitops, "ROOT", root), patch.object(gitops, "kube", side_effect=live),
                  patch.object(gitops, "rendered_inputs", side_effect=rendered)):
                config = None
                self.assertEqual(gitops.selection(rev)["deploy"], [])
                config = commit("patch.yaml", "new limits")
                plan = gitops.selection(config)
                self.assertEqual(plan["deploy"], ["core-service"])
                self.assertEqual(plan["build"], [])
                self.assertEqual(plan["reuse"], previous["images"])
                sha = commit("backend/catalog-service/src/main/new.kt", "catalog")
                self.assertEqual(gitops.selection(sha)["deploy"], ["catalog-service"])
                sha = commit("packages/govbiz-ai-runtime/runtime.py", "ai")
                self.assertCountEqual(gitops.selection(sha)["build"], ["ai-service", "catalog-service", gitops.RUNNER])
                sha = commit("packages/govbiz-evaluation-contracts/contract.py", "contract")
                self.assertEqual(gitops.selection(sha)["deploy"], [gitops.OPS, "catalog-service", "ai-service", gitops.RUNNER])
                app["status"]["health"]["status"] = "Degraded"
                with self.assertRaisesRegex(ValueError, "Recover"):
                    gitops.selection(sha)

    def test_selective_docker_build_and_reused_digests(self):
        r = gitops.release
        sha = "a" * 40
        with (tempfile.TemporaryDirectory() as tmp, patch.object(r, "check"),
              patch.object(r, "settings", return_value=(ENV["AWS_ACCOUNT_ID"], ENV["AWS_REGION"], ENV["EKS_CLUSTER_NAME"])),
              patch.object(r, "run", return_value=subprocess.CompletedProcess([], 0, sha)) as run,
              patch.object(r, "archive") as archive,
              patch.object(r, "aws", return_value={"repositories": [{"imageTagMutability": "IMMUTABLE"}]}),
              patch.object(r, "digest", side_effect=[None, "sha256:" + "b" * 64])):
            out = Path(tmp) / "receipt.json"
            for changed in ([], ["catalog-service"]):
                reuse = {k: v for k, v in receipt(sha)["images"].items() if k not in changed}
                r.publish(sha, out, dict(sourceSha=sha, build=changed, deploy=changed, reuse=reuse))
                actual = json.loads(out.read_text())["images"]
                self.assertTrue(reuse.items() <= actual.items())
                self.assertEqual(archive.call_count, len(changed))
            self.assertEqual(archive.call_args.args[1], ("backend/catalog-service",))
            self.assertEqual(len([c for c in run.call_args_list if c.args[:2] == ("docker", "build")]), 1)

    def test_selected_tags_use_verified_commit_and_reject_other_services(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            remote = root / "remote.git"
            git_bytes(root, "init", "-q")
            git_bytes(root, "init", "-q", "--bare", str(remote))
            selected = ["catalog-service", "ai-service"]
            record = {**receipt("a" * 40), "tag": TAG, "selection": {"deploy": selected}}
            (root / "release-record.json").write_text(json.dumps(record))
            git_bytes(root, "add", "release-record.json")
            git_bytes(root, "-c", "user.name=test", "-c", "user.email=test@example.org",
                      "-c", "commit.gpgsign=false", "commit", "-qm", "release")
            revision = git_bytes(root, "rev-parse", "HEAD").decode().strip()
            record["gitopsRevision"] = revision
            with (patch.object(gitops, "ROOT", root), patch.object(gitops, "Fork") as fork,
                  patch.object(gitops.release, "check") as check):
                fork.return_value.url = str(remote)
                check.side_effect = ValueError("CI failed")
                with self.assertRaisesRegex(ValueError, "CI failed"):
                    gitops.point_services(record, selected)
                self.assertFalse(git_bytes(root, "ls-remote", "--tags", str(remote)))
                check.side_effect = None
                with self.assertRaisesRegex(ValueError, "Unselected"):
                    gitops.point_services(record, ["core-service"])
                # One pre-existing tag must prevent publication of the other tag in the batch.
                conflict = root / "conflict.git"
                git_bytes(root, "init", "-q", "--bare", str(conflict))
                ai_ref = "refs/tags/govbiz-ai/v1.123.1"
                git_bytes(root, "push", str(conflict), "HEAD:" + ai_ref)
                fork.return_value.url = str(conflict)
                (root / "other").write_text("another release")
                git_bytes(root, "add", "other")
                git_bytes(root, "-c", "user.name=test", "-c", "user.email=test@example.org",
                          "-c", "commit.gpgsign=false", "commit", "-qm", "conflicting release")
                other = git_bytes(root, "rev-parse", "HEAD").decode().strip()
                with self.assertRaises(subprocess.CalledProcessError):
                    gitops.point_services({**record, "gitopsRevision": other}, selected)
                self.assertEqual(git_bytes(root, "ls-remote", "--tags", str(conflict)).decode().split(),
                                 [revision, ai_ref])
                fork.return_value.url = str(remote)
                gitops.point_services(record, selected)
                self.assertEqual(git_bytes(root, "ls-remote", "--tags", str(remote)).decode().split(),
                                 [revision, "refs/tags/govbiz-ai/v1.123.1",
                                  revision, "refs/tags/govbiz-catalog/v1.123.1"])
                record["sourceSha"] = "c" * 40
                with self.assertRaisesRegex(ValueError, "receipt differs"):
                    gitops.point_services(record, ["catalog-service"])

    def test_ops_failure_stops_before_runner_tag(self):
        record = {**receipt("a" * 40), "tag": TAG, "gitopsRevision": "b" * 40}
        record["selection"]["deploy"] = [gitops.OPS, gitops.RUNNER]
        app = {"metadata": {"name": gitops.APPS[gitops.OPS]}}
        with (tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, ENV, EKS_RELEASE_TARGET="eks"),
              patch.object(gitops, "connect"), patch.object(gitops, "read_settings"),
              patch.object(gitops.release, "check"), patch.object(gitops, "point_services") as publish,
              patch.object(gitops.release.gate, "api", return_value={"object": {"sha": record["sourceSha"]}}),
              patch.object(gitops, "kube", return_value=app),
              patch.object(gitops, "synced", side_effect=ValueError("Argo sync failed; inspect hooks before retrying"))):
            path = Path(tmp) / "receipt.json"
            path.write_text(json.dumps(record))
            with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
                gitops.wait(record["sourceSha"], path)
            publish.assert_called_once_with(record, [gitops.OPS])
