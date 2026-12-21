"""Offline EKS selection, service rendering, hook ownership and immutable tag tests."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from rendered_argo import rendered_units
from test_eks_gitops import ENV, ROOT, TAG, gitops, receipt
from infrastructure.gitops.scripts.release.app_manifests import build
from infrastructure.gitops.scripts.validation.check_kubernetes import check_overlay
from infrastructure.gitops.scripts.release.publication_inputs import git_bytes, write_files


class ServiceReleases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        apps = ROOT / gitops.APP_PATH
        cls.inputs = {p.relative_to(ROOT).as_posix(): p.read_bytes() for p in apps.rglob("*.yaml")}

    def setUp(self):
        # Different fixtures can use the same synthetic SHA.
        gitops.source_files.cache_clear()
        self.addCleanup(gitops.source_files.cache_clear)
        gitops.render_source.cache_clear()
        self.addCleanup(gitops.render_source.cache_clear)

    def test_same_commit_shares_only_git_bytes_across_services_and_recovery(self):
        revision = "c" * 40
        record = receipt("a" * 40)
        self.addCleanup(gitops._release_record_bytes.cache_clear)
        gitops._release_record_bytes.cache_clear()
        with (patch.dict(os.environ, ENV),
              patch.object(gitops, "git_bytes", return_value=json.dumps(record).encode()) as read,
              patch.object(gitops.release, "aws") as ecr):
            with ThreadPoolExecutor(max_workers=5) as pool:
                copies = list(pool.map(lambda name: gitops.service_record(name, revision), gitops.ORDER))
            copies[0]["images"].clear()
            self.assertEqual(copies[1], record)
            self.assertIsNone(gitops.pending_runner("a" * 40, {"baselines": {gitops.OPS: revision}}))
            with patch.dict(os.environ, AWS_ACCOUNT_ID="999999999999"), self.assertRaisesRegex(ValueError, "target mismatch"):
                gitops.service_record(gitops.OPS, revision)
            ecr.return_value = {"images": [{"imageId": {"imageDigest": "sha256:" + "a" * 64}}]}
            self.assertEqual(gitops.recovery_baseline(gitops.OPS, revision), record)
            ecr.return_value = {"images": []}
            with self.assertRaisesRegex(ValueError, "unavailable"):
                gitops.recovery_baseline(gitops.OPS, revision)
            read.assert_called_once_with(ROOT, "show", revision + ":release-record.json")
            gitops.read_release_record("d" * 40)
            self.assertEqual(read.call_count, 2)
            with self.assertRaisesRegex(ValueError, "immutable"):
                gitops.read_release_record("HEAD")

    def test_failed_record_read_is_not_cached_and_cli_starts_fresh(self):
        revision = "e" * 40
        self.addCleanup(gitops._release_record_bytes.cache_clear)
        gitops._release_record_bytes.cache_clear()
        with (patch.object(gitops, "git_bytes", side_effect=[OSError(), b"{}", b"{}"]) as read,
              patch.object(gitops.sys, "argv", ["gitops.py", "final-health-check", "--sha", revision]),
              patch.object(gitops, "final_health_check", side_effect=gitops.read_release_record)):
            with self.assertRaises(OSError):
                gitops.read_release_record(revision)
            self.assertEqual(gitops.read_release_record(revision), {})
            gitops.main()
            self.assertEqual(read.call_count, 3)

    def test_only_selected_sources_and_hook_dependencies_are_rendered(self):
        sha = "a" * 40
        real_run = subprocess.run
        with (patch.object(gitops, "tracked_files", return_value=self.inputs) as read,
              patch.object(gitops, "build", wraps=build) as render,
              patch.object(gitops, "connect"), patch.object(gitops, "check_installation") as installed,
              patch.object(gitops.subprocess, "run") as run):
            # Only mock the read-only RBAC probes, leaving kubectl kustomize real.
            run.side_effect = lambda args, **kw: (
                subprocess.CompletedProcess(args, 1, stdout="no") if "auth" in args
                else real_run(args, **kw)
            )
            gitops.preflight()
            installed.assert_called_once_with(snapshot={})
            read.assert_not_called()
            render.assert_not_called()
            for name in ("core-service", "catalog-service", "ai-service", gitops.RUNNER):
                record = receipt(sha)
                record["selection"]["deploy"] = [name]
                files = gitops.bundle(ROOT, record, TAG)
                self.assertFalse(any("/ops-service/" in path for path in files))
            self.assertEqual(read.call_count, 1)
            self.assertEqual([call.args[0].name for call in render.call_args_list], [
                "core-service", "core-service", "catalog-service", "catalog-service",
                "ai-service", "ai-service", gitops.RUNNER, gitops.OPS, gitops.RUNNER,
            ])

    def test_changed_overlay_under_a_new_sha_must_be_rendered(self):
        path = f"{gitops.EKS_OVERLAYS}/core-service/hpa.yaml"
        hpa = yaml.safe_load(self.inputs[path])
        hpa["spec"]["maxReplicas"] += 1
        changed = {**self.inputs, path: yaml.safe_dump(hpa).encode()}
        with (patch.object(gitops, "tracked_files", side_effect=[self.inputs, changed]),
              patch.object(gitops, "build", wraps=build) as render):
            selected = ["core-service", "ai-service"]
            old = gitops.source_inputs(ROOT, "a" * 40, selected, "kubectl")[1]
            new = gitops.source_inputs(ROOT, "b" * 40, selected, "kubectl")[1]
            self.assertEqual([name for name in selected if old[name] != new[name]], ["core-service"])
            self.assertEqual([call.args[0].name for call in render.call_args_list],
                             ["core-service", "ai-service", "core-service"])

    def test_eks_application_cannot_deploy_the_aggregate_or_another_service(self):
        _, app = rendered_units("eks")["govbiz-core"]
        for path in (gitops.EKS_OVERLAYS, gitops.EKS_OVERLAYS + "/ai-service", "release/core-service"):
            app["spec"]["source"]["path"] = path
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "Unexpected Argo source"):
                gitops.check_application(app)

    def test_service_tag_cannot_drop_an_approved_pdb(self):
        record = receipt("a" * 40)
        record["selection"]["deploy"] = ["core-service"]
        original = gitops.service_overlay

        def omit_budget(*args):
            files = original(*args)
            key = gitops.EKS_OVERLAYS + "/core-service/kustomization.yaml"
            unit = yaml.safe_load(files[key])
            unit["resources"].remove("pdb.yaml")
            files[key] = yaml.safe_dump(unit).encode()
            return files

        with (patch.object(gitops, "tracked_files", return_value=self.inputs),
              patch.object(gitops, "service_overlay", side_effect=omit_budget),
              self.assertRaisesRegex(ValueError, "overlay differs from validated resources")):
            gitops.bundle(ROOT, record, TAG)

    def test_live_evaluation_requires_both_overlays_in_the_same_commit(self):
        for name in (gitops.OPS, gitops.RUNNER):
            path = f"{gitops.EKS_OVERLAYS}/{name}/kustomization.yaml"
            unit = yaml.safe_load(self.inputs[path])
            unit["components"] = [] if unit.get("components") else ["live"]
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                write_files(Path(tmp).resolve(), {**self.inputs, path: yaml.safe_dump(unit).encode()})
                with self.assertRaisesRegex(ValueError, "Inconsistent EKS live evaluation flags"):
                    check_overlay("eks", Path(tmp))

    def test_service_tags_render_only_the_selected_objects_and_distinct_hooks(self):
        record = receipt("a" * 40)
        cases = [
            (["catalog-service"], {}),
            ([gitops.OPS], {gitops.OPS: ["prepare", "resume"]}),
            ([gitops.RUNNER], {gitops.RUNNER: ["prepare", "resume"]}),
            ([gitops.OPS, gitops.RUNNER], {gitops.OPS: ["prepare"], gitops.RUNNER: ["resume"]}),
            (gitops.ORDER, {gitops.OPS: ["prepare"], gitops.RUNNER: ["resume"]}),
        ]
        for selected, phases in cases:
            with self.subTest(selected=selected), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                record["selection"]["deploy"] = list(selected)
                with patch.object(gitops, "tracked_files", return_value=self.inputs):
                    files = gitops.bundle(ROOT, record, TAG)
                write_files(root, files)
                self.assertFalse((root / "release").exists())
                self.assertEqual(json.loads(files["release-record.json"]), {**record, "tag": TAG})
                for directory in ("base", "overlays/eks"):
                    self.assertCountEqual([p.name for p in (root / gitops.APP_PATH / directory).iterdir()], selected)
                seen = set()
                for name in selected:
                    directory = gitops.DECLARATIONS / name
                    project, app = build(directory)
                    gitops.check_application(app)
                    path = app["spec"]["source"]["path"]
                    self.assertEqual(path, f"infrastructure/gitops/applications/overlays/eks/{name}")
                    config = yaml.safe_load(files[path + "/kustomization.yaml"])
                    self.assertIn("../../../base/" + name, config["resources"])
                    image, = config["images"]
                    self.assertEqual(image["newName"] + "@" + image["digest"], record["images"][name])
                    for key in (f"{gitops.APP_PATH}/base/{name}/deployment.yaml", path + "/deployment-patch.yaml"):
                        self.assertEqual(files[key], self.inputs[key])
                    self.assertEqual(app["spec"]["source"]["tagPrefix"], gitops.APPS[name] + "/")
                    rows = build(root / app["spec"]["source"]["path"])
                    deployment, = [r for r in rows if r["kind"] in ("Deployment", "Rollout")]
                    self.assertEqual(deployment["metadata"]["name"], name)
                    template = deployment["spec"]["template"]
                    self.assertEqual(template["metadata"]["annotations"]["govbiz.io/source-sha"], record["sourceSha"])
                    self.assertEqual({c["image"] for c in template["spec"]["containers"]}, {record["images"][name]})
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
                        phase = job["metadata"]["name"].split("-")[-1]
                        expected = ["python", "manage.py", "argo_release", phase, "--release", TAG]
                        if phase == "prepare" and gitops.OPS not in selected:
                            expected.append("--runner-only")
                        self.assertEqual(container["command"], expected)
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
            with (patch.object(gitops, "ROOT", root), patch.object(gitops, "kube", side_effect=live),
                  patch.object(gitops, "build", side_effect=AssertionError("selection must not render")),
                  patch.object(gitops, "source_inputs", side_effect=AssertionError("selection must not read overlays"))):
                self.assertEqual(gitops.selection(rev)["deploy"], [])
                core = gitops.EKS_OVERLAYS + "/core-service/hpa.yaml"
                config = commit(core, "new limits")
                plan = gitops.selection(config)
                self.assertEqual(plan["deploy"], ["core-service"])
                self.assertEqual(plan["build"], [])
                self.assertEqual(plan["reuse"], previous["images"])
                git("rm", core)
                sha = commit("backend/catalog-service/src/main/new.kt", "catalog")
                self.assertEqual(gitops.selection(sha)["deploy"], ["catalog-service"])
                sha = commit("packages/govbiz-ai-runtime/runtime.py", "ai")
                self.assertCountEqual(gitops.selection(sha)["build"], ["ai-service", "catalog-service", gitops.RUNNER])
                sha = commit("packages/govbiz-evaluation-contracts/contract.py", "contract")
                self.assertEqual(gitops.selection(sha)["deploy"], [gitops.OPS, "catalog-service", "ai-service", gitops.RUNNER])
                app["status"]["health"]["status"] = "Degraded"
                with self.assertRaisesRegex(ValueError, "Recover"):
                    gitops.selection(sha)

    def test_git_diff_per_installed_sha_handles_moves_deletions_and_exact_path_boundaries(self):
        from infrastructure.gitops.scripts.release.deployment import commit_tree

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, ENV, EKS_RELEASE_TARGET="eks"):
            root = Path(tmp)
            git_bytes(root, "init", "-q")
            core = f"{gitops.APP_PATH}/base/core-service/file with spaces.yaml"
            catalog = f"{gitops.EKS_OVERLAYS}/catalog-service/renamed.yaml"
            old = commit_tree(root, {core: b"same", "backend/ai-service/deleted": b"old"})
            recent = commit_tree(root, {core: b"same"}, base=old)
            current = commit_tree(root, {
                catalog: b"same",
                f"{gitops.EKS_OVERLAYS}/ops-service-extra/x.yaml": b"unrelated",
                f"{gitops.APP_PATH}/overlays/local/ops-service/x.yaml": b"local",
                f"{gitops.EKS_OVERLAYS}/api-gateway/x.yaml": b"gateway",
                "backend/ops-service-copy/x.py": b"unrelated",
                "llm-evaluation-pipelines/serve.py.bak": b"unrelated",
            }, base=recent)

            def baseline(ns, name, mapping, *, snapshot=None):
                return "r", receipt(recent if name == "ai-service" else old)

            with (patch.object(gitops, "ROOT", root), patch.object(gitops, "live_baseline", side_effect=baseline),
                  patch.object(gitops, "git_bytes", wraps=git_bytes) as git):
                plan = gitops.selection(current)
                self.assertEqual(plan["build"], [])
                self.assertEqual(plan["deploy"], ["catalog-service", "core-service"])
                self.assertEqual(git.call_count, 2)
                self.assertEqual(gitops.selection(recent)["deploy"], [])
                with patch.object(gitops, "live_baseline", return_value=("r", receipt(old))):
                    self.assertEqual(gitops.selection(recent)["build"], ["ai-service"])

    def test_rollback_does_not_make_applied_migrations_editable_again(self):
        from infrastructure.gitops.scripts.release.deployment import commit_tree
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, ENV, EKS_RELEASE_TARGET="eks"):
            root = Path(tmp)
            git_bytes(root, "init", "-q")
            path = "backend/core-service/src/main/resources/db/migration/V80__note.sql"
            base = commit_tree(root, {"README": b"base"})
            failed = commit_tree(root, {path: b"ALTER TABLE item ADD COLUMN note TEXT NULL;"}, base=base)
            edited = commit_tree(root, {path: b"ALTER TABLE item ADD COLUMN other TEXT NULL;"}, base=failed)

            def baseline(ns, name, mapping, *, snapshot=None):
                old = receipt(base)
                if name == "core-service":
                    old["rollback"] = {"failedSource": failed}
                return "r", old

            with patch.object(gitops, "ROOT", root), patch.object(gitops, "live_baseline", side_effect=baseline):
                self.assertIn("core-service", gitops.selection(failed)["build"])
                with self.assertRaisesRegex(ValueError, "edited"):
                    gitops.selection(edited)
                with self.assertRaisesRegex(ValueError, "deleted"):
                    gitops.selection(base)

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
              patch.object(gitops, "connect"), patch.object(gitops, "release_settings"),
              patch.object(gitops.release, "check"), patch.object(gitops, "point_services") as publish,
              patch.object(gitops.release.gate, "api", return_value={"object": {"sha": record["sourceSha"]}}),
              patch.object(gitops, "kube", return_value=app),
              patch.object(gitops, "synced", side_effect=ValueError("Argo sync failed; inspect hooks before retrying"))):
            path = Path(tmp) / "receipt.json"
            path.write_text(json.dumps(record))
            with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_FAILED"):
                gitops.wait(record["sourceSha"], path)
            publish.assert_called_once_with(record, [gitops.OPS])
