import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from infrastructure.gitops.scripts.local import dev


def runner_production_modules(package):
    return sorted(module for module in package.rglob("*.py")
                  if not {"tests", "build"}.intersection(module.relative_to(package).parts))


class DevTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        subprocess.run(["git", "init", "--quiet", self.root], check=True)
        self.state = self.root / ".local"
        self.state.mkdir()
        (self.root / ".gitignore").write_text(".local/\n.env*\n__pycache__/\nignored.py\n")
        self.context = self.root / "backend/ai-service"
        (self.context / "app").mkdir(parents=True)
        (self.context / "app/main.py").write_text("print('initial')\n")
        (self.context / "Dockerfile").write_text(
            "FROM scratch\nCOPY backend/ai-service/app /app\nCOPY packages/govbiz-ai-runtime /runtime\n"
        )
        (self.context / "Dockerfile.dockerignore").write_bytes(
            (dev.REPOSITORY_ROOT / "backend/ai-service/Dockerfile.dockerignore").read_bytes()
        )
        self.shared = self.root / "packages/govbiz-ai-runtime"
        (self.shared / "src/govbiz_ai_runtime").mkdir(parents=True)
        (self.shared / "pyproject.toml").write_text("[project]\nname = 'govbiz-ai-runtime'\n")
        (self.shared / "src/govbiz_ai_runtime/agent.py").write_text("# shared implementation\n")
        (self.context / "uv.lock").write_text("version = 1\n")
        (self.context / "pyproject.toml").write_text("[project]\nname = 'fixture'\n")
        subprocess.run(["git", "-C", self.root, "add", "."], check=True)
        self.settings = self.make_settings("alice/project")
        self.current = "ghcr.io/alice/project-ai-service@sha256:" + "1" * 64
        self.initial = self.current
        self.calls = []
        self.labels = {}
        self.annotations = {}
        self.fail_build = False
        self.fail_rollouts = 0
        self.patchers = [patch("infrastructure.gitops.scripts.local.dev.run", side_effect=self.fake_run),
                         patch("infrastructure.gitops.scripts.local.dev.require_dev"),
                         patch("infrastructure.gitops.scripts.local.dev.load_settings", side_effect=lambda state: self.settings)]
        for item in self.patchers:
            item.start()
            self.addCleanup(item.stop)

    @staticmethod
    def make_settings(repository):
        return {"schemaVersion": 1, "repository": repository, "branch": "main",
                "cluster": "govbiz-" + hashlib.sha256(repository.lower().encode()).hexdigest()[:10],
                "namespace": "govbiz-msa", "mode": "dev", "platform": "linux/amd64"}

    def fake_run(self, command, data=None, capture=False, timeout=600):
        command = [str(part) for part in command]
        self.calls.append(command)
        if command[0] == "git":
            return subprocess.check_output(command, text=True)
        if command[:3] == ["docker", "image", "ls"]:
            return ""
        if command[:2] == ["docker", "build"]:
            context = Path(command[-1])
            service = context / "backend/ai-service"
            self.assertTrue((service / "app/main.py").is_file())
            self.assertTrue((context / "packages/govbiz-ai-runtime/src/govbiz_ai_runtime/agent.py").is_file())
            self.assertEqual(Path(command[command.index("--file") + 1]), service / "Dockerfile")
            self.assertFalse((context / ".env").exists())
            self.assertFalse((service / "app/.env.production").exists())
            if self.fail_build:
                raise subprocess.CalledProcessError(1, command)
            return ""
        if command[:3] == ["kind", "load", "docker-image"]:
            return ""
        if command[0] == "kubectl":
            self.assertIn("--kubeconfig", command)
            self.assertIn(str(self.state / "kubeconfig"), command)
            self.assertIn("--context", command)
            self.assertIn("kind-" + self.settings["cluster"], command)
            self.assertIn(self.settings["namespace"], command)
            if "get" in command:
                return json.dumps({"metadata": {"labels": self.labels, "annotations": self.annotations},
                                   "spec": {"template": {"spec": {"containers": [{"name": "ai-service",
                                                 "image": self.current, "imagePullPolicy": "IfNotPresent"}]}}}})
            if "set" in command:
                self.current = command[-1].split("=", 1)[1]
                return ""
            if "rollout" in command:
                if self.fail_rollouts:
                    self.fail_rollouts -= 1
                    raise subprocess.CalledProcessError(1, command)
                return ""
        raise AssertionError("Unexpected command: " + repr(command))

    def sync(self):
        return dev.sync_service(self.root, self.state, self.settings, "ai-service")

    def test_saved_tracked_and_new_untracked_sources_change_fingerprint(self):
        initial = dev.snapshot(self.root, "ai-service")
        (self.context / "app/main.py").write_text("print('saved')\n")
        modified = dev.snapshot(self.root, "ai-service")
        self.assertNotEqual(initial, modified)
        (self.context / "app/new.py").write_text("answer = 42\n")
        added = dev.snapshot(self.root, "ai-service")
        self.assertNotEqual(modified, added)
        (self.context / "app/main.py").unlink()
        self.assertNotEqual(added, dev.snapshot(self.root, "ai-service"))

    def test_lock_and_dockerfile_changes_are_watched(self):
        for filename in ("uv.lock", "pyproject.toml", "Dockerfile", "Dockerfile.dockerignore"):
            before = dev.snapshot(self.root, "ai-service")
            with (self.context / filename).open("a") as file:
                file.write("\n# changed\n")
            self.assertNotEqual(before, dev.snapshot(self.root, "ai-service"))

    def test_git_ignored_env_keys_logs_caches_and_state_are_not_inputs(self):
        before = dev.snapshot(self.root, "ai-service")
        (self.context / "app/__pycache__").mkdir()
        for relative in (".env", "app/.env.production", "app/ignored.py", "app/__pycache__/main.pyc", "app/service.log", "app/private.key"):
            (self.context / relative).write_text("do-not-send")
        (self.state / "settings.json").write_text("{}")
        self.assertEqual(before, dev.snapshot(self.root, "ai-service"))
        # Even a mistakenly tracked dotenv file never enters the snapshot.
        subprocess.run(["git", "-C", self.root, "add", "--force", "backend/ai-service/app/.env.production"], check=True)
        self.assertEqual(before, dev.snapshot(self.root, "ai-service"))

    def test_only_allowlisted_inputs_enter_temporary_build_context(self):
        (self.context / "README.md").write_text("documentation")
        (self.context / "app/.env.production").write_text("never-in-image")
        self.assertTrue(self.sync())
        builds = [c for c in self.calls if c[:2] == ["docker", "build"]]
        self.assertEqual(len(builds), 1)
        self.assertIn("--platform", builds[0])
        self.assertFalse(Path(builds[0][-1]).exists())
        self.assertFalse(any("push" in c for c in self.calls))

    def test_shared_runtime_edits_additions_and_deletions_trigger_only_its_consumer(self):
        self.sync()
        original = dev.snapshot(self.root, "ai-service")
        shared_code = self.shared / "src/govbiz_ai_runtime/agent.py"
        shared_code.write_text("# updated shared implementation\n")
        self.assertNotEqual(original, dev.snapshot(self.root, "ai-service"))
        self.calls.clear()
        self.assertTrue(self.sync())
        self.assertEqual(len([c for c in self.calls if c[:2] == ["docker", "build"]]), 1)
        before = dev.snapshot(self.root, "ai-service")
        added = self.shared / "src/govbiz_ai_runtime/new.py"
        added.write_text("# untracked package input\n")
        self.assertNotEqual(before, dev.snapshot(self.root, "ai-service"))
        added.unlink()
        self.assertEqual(before, dev.snapshot(self.root, "ai-service"))
        shared_code.unlink()
        self.assertNotEqual(before, dev.snapshot(self.root, "ai-service"))

    def test_shared_package_secrets_and_unrelated_packages_do_not_enter_snapshot(self):
        before = dev.snapshot(self.root, "ai-service")
        for relative in (".env", "src/govbiz_ai_runtime/private.key", "src/govbiz_ai_runtime/cache.log"):
            (self.shared / relative).write_text("do-not-send")
        cache = self.shared / "src/govbiz_ai_runtime/__pycache__"
        cache.mkdir()
        (cache / "agent.pyc").write_bytes(b"cache")
        other = self.root / "packages/govbiz-evaluation-contracts"
        other.mkdir()
        (other / "unrelated.py").write_text("# other service only\n")
        subprocess.run(["git", "-C", self.root, "add", "--force", self.shared / ".env"], check=True)
        snapshot = self.root / "snapshot"
        self.assertEqual(before, dev.snapshot(self.root, "ai-service", snapshot))
        files = {p.relative_to(snapshot).as_posix() for p in snapshot.rglob("*") if p.is_file()}
        self.assertFalse(any(".env" in name or "private.key" in name or "__pycache__" in name for name in files))
        self.assertFalse(any("govbiz-evaluation-contracts" in name for name in files))

    def test_ops_snapshot_includes_and_fingerprints_its_shared_contract(self):
        service = self.root / "backend/ops-service"
        service.mkdir()
        for name in ("Dockerfile", "Dockerfile.dockerignore"):
            (service / name).write_bytes((dev.REPOSITORY_ROOT / "backend/ops-service" / name).read_bytes())
        shared = self.root / "packages/govbiz-evaluation-contracts"
        shared.mkdir()
        module = shared / "contract.py"
        module.write_text("# contract\n")
        fixture = self.root / "evaluation/answer-history/fixture.json"
        fixture.parent.mkdir(parents=True)
        fixture.write_text("{}")
        destination = self.root / "ops-snapshot"
        before = dev.snapshot(self.root, "ops-service", destination)
        self.assertTrue((destination / fixture.relative_to(self.root)).is_file())
        self.assertTrue((destination / "packages/govbiz-evaluation-contracts/contract.py").is_file())
        self.assertFalse((destination / "packages/govbiz-ai-runtime").exists())
        module.write_text("# updated contract\n")
        after = dev.snapshot(self.root, "ops-service")
        self.assertNotEqual(before, after)
        fixture.write_text('{"updated":true}')
        self.assertNotEqual(after, dev.snapshot(self.root, "ops-service"))

    def test_shared_package_symlinks_are_rejected(self):
        link = self.shared / "src/govbiz_ai_runtime/private.py"
        link.symlink_to(self.root / ".gitignore")
        with self.assertRaisesRegex(ValueError, "Symlink"):
            dev.snapshot(self.root, "ai-service")

    def test_unchanged_second_run_does_not_build_or_rollout(self):
        self.assertTrue(self.sync())
        self.calls.clear()
        self.assertFalse(self.sync())
        self.assertFalse(any(c[:2] == ["docker", "build"] or "set" in c for c in self.calls))

    def test_different_service_source_does_not_trigger_selected_service_build(self):
        self.sync()
        other = self.root / "backend/core-service/src"
        other.mkdir(parents=True)
        (other / "Changed.kt").write_text("// not an AI service input\n")
        self.calls.clear()
        self.assertFalse(self.sync())
        self.assertFalse(any(c[:2] == ["docker", "build"] for c in self.calls))

    def test_changed_settings_during_build_prevent_mutation(self):
        with patch("infrastructure.gitops.scripts.local.dev.load_settings", return_value=self.make_settings("bob/project")):
            with self.assertRaisesRegex(ValueError, "settings changed"):
                self.sync()
        self.assertEqual(self.current, self.initial)
        self.assertFalse(any("set" in c for c in self.calls))

    def test_existing_local_image_tag_is_never_overwritten(self):
        original = self.fake_run

        def image_exists(command, **kwargs):
            if list(command)[:3] == ["docker", "image", "ls"]:
                return "previous-image-id\n"
            return original(command, **kwargs)

        with patch("infrastructure.gitops.scripts.local.dev.run", side_effect=image_exists):
            with self.assertRaisesRegex(ValueError, "refusing overwrite"):
                self.sync()
        self.assertFalse(any(c[:2] == ["docker", "build"] for c in self.calls))

    def test_two_forks_get_different_clusters_and_local_image_names(self):
        self.sync()
        alice_image = self.current
        other_state = self.root / "bob-state"
        other_state.mkdir()
        self.state = other_state
        self.settings = self.make_settings("bob/project")
        self.sync()
        self.assertNotEqual(self.current.split("/")[0], alice_image.split("/")[0])
        self.assertTrue(self.current.startswith(self.settings["cluster"] + "/ai-service:dev-"))

    def test_build_failure_keeps_deployment_and_no_ledger(self):
        self.fail_build = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.sync()
        self.assertEqual(self.current, self.initial)
        self.assertFalse(any("set" in c for c in self.calls))
        self.assertFalse((self.state / "dev-images.json").exists())

    def test_image_query_timeout_never_builds_or_changes_deployment(self):
        def execute(command, **kwargs):
            if command[:3] == ["docker", "image", "ls"]:
                self.assertEqual(kwargs["timeout"], 15)
                raise subprocess.TimeoutExpired(command, 15)
            return self.fake_run(command, **kwargs)

        with patch("infrastructure.gitops.scripts.local.dev.run", side_effect=execute), self.assertRaises(subprocess.TimeoutExpired):
            self.sync()
        self.assertEqual(self.current, self.initial)
        self.assertFalse(any(c[:2] == ["docker", "build"] or "set" in c for c in self.calls))
        self.assertFalse((self.state / "dev-images.json").exists())

    def test_cli_docker_timeout_exits_without_building_or_exposing_tool_output(self):
        with (
            patch("sys.argv", ["dev.py", "--once", "--service", "ai-service"]),
            patch("infrastructure.gitops.scripts.local.dev.sys.platform", "linux"),
            patch("infrastructure.gitops.scripts.local.dev.run", side_effect=subprocess.TimeoutExpired("docker", 15, output="PRIVATE")) as run,
            patch("sys.stderr", new_callable=io.StringIO) as output,
        ):
            result = dev.main()
        self.assertEqual(result, 1)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.kwargs["timeout"], 15)
        self.assertNotIn("PRIVATE", output.getvalue())
        self.assertEqual(self.current, self.initial)

    def test_failed_rollout_restores_previous_image_and_reports_failure(self):
        self.fail_rollouts = 1
        with self.assertRaises(subprocess.CalledProcessError):
            self.sync()
        self.assertEqual(self.current, self.initial)
        self.assertEqual(dev.read_ledger(self.state, self.settings)["images"], {})
        self.assertEqual(len([c for c in self.calls if "set" in c]), 2)

    def test_rollback_to_earlier_dev_image_preserves_original_registry_image(self):
        self.sync()
        first = self.current
        (self.context / "app/main.py").write_text("print('new')\n")
        self.fail_rollouts = 1
        with self.assertRaises(subprocess.CalledProcessError):
            self.sync()
        self.assertEqual(self.current, first)
        entry = dev.read_ledger(self.state, self.settings)["images"]["ai-service"]
        self.assertEqual(entry["image"], first)
        self.assertEqual(entry["previousImage"], self.initial)

    def test_restore_baseline_removes_ledger_only_after_success(self):
        self.sync()
        dev.restore(self.state, self.settings, ("ai-service",))
        self.assertEqual(self.current, self.initial)
        self.assertFalse((self.state / "dev-images.json").exists())

    def test_restore_refuses_unrelated_deployment_change(self):
        self.sync()
        self.current = "somebody-elses-image:unique"
        with self.assertRaisesRegex(ValueError, "changed outside"):
            dev.restore(self.state, self.settings, ("ai-service",))
        self.assertEqual(self.current, "somebody-elses-image:unique")

    def test_gitops_mode_or_tracking_is_refused_before_build(self):
        with patch("infrastructure.gitops.scripts.local.dev.require_dev", side_effect=ValueError("GitOps mode")):
            with self.assertRaisesRegex(ValueError, "GitOps"):
                self.sync()
        for field in (self.labels, self.annotations):
            field["argocd.argoproj.io/tracking-id"] = "managed"
            with self.assertRaisesRegex(ValueError, "Argo CD tracks"):
                self.sync()
            field.clear()
        self.assertFalse(any(c[:2] == ["docker", "build"] for c in self.calls))

    def test_symlinks_and_new_copy_roots_refused(self):
        (self.context / "app/link.py").symlink_to(self.root / ".gitignore")
        with self.assertRaisesRegex(ValueError, "Symlink"):
            dev.snapshot(self.root, "ai-service")
        (self.context / "app/link.py").unlink()
        (self.context / "Dockerfile").write_text("FROM scratch\nCOPY . /app\n")
        with self.assertRaisesRegex(ValueError, "outside the watched"):
            dev.snapshot(self.root, "ai-service")

    def test_owner_mismatched_ledger_and_parallel_process_are_refused(self):
        self.sync()
        with self.assertRaisesRegex(ValueError, "different fork"):
            dev.read_ledger(self.state, self.make_settings("bob/project"))
        with dev.locked(self.state):
            with self.assertRaisesRegex(ValueError, "Another development"):
                with dev.locked(self.state):
                    self.fail("Must not acquire another watcher's lock")
        self.assertFalse((self.state / "dev.lock").exists())

    def test_failed_watch_does_not_retry_same_input_forever(self):
        with patch("infrastructure.gitops.scripts.local.dev.sync_service", side_effect=subprocess.CalledProcessError(1, ["docker", "build"])) as sync:
            with patch("infrastructure.gitops.scripts.local.dev.time.sleep", side_effect=[None, KeyboardInterrupt]):
                with self.assertRaises(KeyboardInterrupt):
                    dev.watch(self.root, self.state, self.settings, ("ai-service",))
        self.assertEqual(sync.call_count, 1)

    def test_real_service_dockerfiles_remain_within_allowlist(self):
        for service, roots in dev.INPUTS.items():
            dev.check_dockerfile((dev.REPOSITORY_ROOT / "backend" / service / "Dockerfile").read_text(), roots)

    def test_core_compiler_settings_are_copied_and_changes_trigger_rebuild(self):
        context = self.root / "backend/core-service"
        context.mkdir(parents=True)
        actual = dev.REPOSITORY_ROOT / "backend/core-service"
        for name in ("Dockerfile", ".dockerignore", "gradle.properties"):
            (context / name).write_bytes((actual / name).read_bytes())
        (context / "gradle.properties.local").write_text("not-a-build-input\n")
        destination = self.root / "snapshot"
        initial = dev.snapshot(self.root, "core-service", destination)
        self.assertEqual((destination / "gradle.properties").read_bytes(),
                         (actual / "gradle.properties").read_bytes())
        self.assertFalse((destination / "gradle.properties.local").exists())
        with (context / "gradle.properties").open("a") as settings:
            settings.write("\norg.gradle.parallel=false\n")
        self.assertNotEqual(initial, dev.snapshot(self.root, "core-service"))

    def test_ignore_matching_current_allowlist_and_deep_exclusions(self):
        rules = "**\n!app/\n!app/**\n**/__pycache__\n**/*.py[cod]\n"
        self.assertTrue(dev.included("app/deep/new.py", rules))
        self.assertFalse(dev.included("app/deep/__pycache__/other", rules))
        self.assertFalse(dev.included("app/main.pyc", rules))
        self.assertFalse(dev.included("README.md", rules))

    def test_runner_build_context_includes_every_evaluation_module(self):
        root = dev.REPOSITORY_ROOT
        packages = (root / "llm-evaluation-pipelines/engine",
                    root / "llm-evaluation-pipelines/orchestration")
        rules = (root / "infrastructure/llmops/Dockerfile.runner.dockerignore").read_text()
        modules = []
        for package in packages:
            found = runner_production_modules(package)
            self.assertTrue(found, f"The evaluation package must contain Python modules: {package}")
            modules.extend(found)
        for module in modules:
            for path in (module, *module.parents):
                if path == root:
                    break
                relative = path.relative_to(root).as_posix()
                with self.subTest(path=relative):
                    self.assertTrue(
                        dev.included(relative, rules), relative + " is excluded from the runner context"
                    )

    def test_runner_context_includes_both_ai_judges(self):
        root = dev.REPOSITORY_ROOT
        rules = (root / "infrastructure/llmops/Dockerfile.runner.dockerignore").read_text()
        for name in ("faithfulness.py", "answer_relevancy.py"):
            source = root / "llm-evaluation-pipelines/engine/evaluators" / name
            with self.subTest(judge=name):
                self.assertTrue(source.is_file(), name)
                self.assertTrue(dev.included(source.relative_to(root).as_posix(), rules))

    def test_runner_module_guard_detects_missing_production_file(self):
        package = self.root / "evaluation"
        (package / "nested").mkdir(parents=True)
        (package / "tests").mkdir()
        for name in ("__init__.py", "nested/module.py", "tests/test_module.py"):
            (package / name).write_text("# fixture\n")
        modules = [module.relative_to(self.root).as_posix()
                   for module in runner_production_modules(package)]
        self.assertEqual(modules, ["evaluation/__init__.py", "evaluation/nested/module.py"])
        rules = "**\n!evaluation/\n!evaluation/**\nevaluation/nested/module.py\n"
        self.assertEqual([module for module in modules if not dev.included(module, rules)],
                         ["evaluation/nested/module.py"])

    def test_runner_build_context_excludes_evaluation_tests(self):
        root = dev.REPOSITORY_ROOT
        rules = (root / "infrastructure/llmops/Dockerfile.runner.dockerignore").read_text()
        for package in (root / "llm-evaluation-pipelines/engine",
                        root / "llm-evaluation-pipelines/orchestration"):
            tests = sorted((package / "tests").rglob("*.py"))
            self.assertTrue(tests, f"The evaluation package must contain tests: {package}")
            for module in tests:
                relative = module.relative_to(root).as_posix()
                with self.subTest(path=relative):
                    paths = (module, *module.parents)
                    self.assertTrue(
                        any(not dev.included(path.relative_to(root).as_posix(), rules)
                            for path in paths if path != root and root in path.parents),
                        relative + " is included in the runner context",
                    )


    def test_only_ops_image_includes_retired_evaluation_inputs(self):
        root = dev.REPOSITORY_ROOT
        rules = (root / "infrastructure/llmops/Dockerfile.runner.dockerignore").read_text()
        ops_rules = (root / "backend/ops-service/Dockerfile.dockerignore").read_text()
        catalog_path = root / "packages/govbiz-evaluation-contracts/src/govbiz_evaluation_contracts/capture_catalog.json"
        catalog = json.loads(catalog_path.read_text())
        for dataset in catalog:
            inputs = [dataset["fixture"], *(capture["path"] for capture in dataset["captures"])]
            for path in inputs:
                source = root / "evaluation/answer-history" / path
                with self.subTest(path=path):
                    self.assertTrue(source.is_file(), path)
                    relative = source.relative_to(root).as_posix()
                    self.assertFalse(dev.included(relative, rules), path)
                    self.assertTrue(dev.included(relative, ops_rules), path)


if __name__ == "__main__":
    unittest.main()
