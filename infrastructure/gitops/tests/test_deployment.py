"""Pinned publication tests: no GitHub writes, registry pulls or cluster access."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from infrastructure.gitops.scripts.release import deployment as deploy
from infrastructure.gitops.scripts.release import publication_inputs as bundle
import gate
from infrastructure.gitops.scripts.validation.check_msa import REPOSITORY_ROOT, SERVICES
from repository import Fork
from test_sync_images import SHA, ci_results

FORK = Fork("alice/project")
BASE = "b" * 40
CHECKS = [
    {"workflow": name, "runId": i + 100, "runAttempt": 1}
    for i, name in enumerate(gate.WORKFLOWS)
]


class SourceFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix="deployment-test-")
        cls.addClassCleanup(cls.directory.cleanup)
        cls.root = Path(cls.directory.name).resolve()
        bundle.git_bytes(cls.root, "init", "--quiet")
        cls.source = {}
        for directory in (*bundle.SERVICE_BASES, *bundle.SETTINGS_PATHS):
            for path in (REPOSITORY_ROOT / directory).rglob("*"):
                if path.is_file():
                    cls.source[path.relative_to(REPOSITORY_ROOT).as_posix()] = (
                        path.read_bytes()
                    )
        cls.source["infrastructure/release/policy.txt"] = b"policy fixture\n"
        for service in SERVICES:
            cls.source[f"backend/{service}/source.txt"] = service.encode()
        cls.sha = deploy.commit_tree(cls.root, cls.source)
        bundle.git_bytes(cls.root, "update-ref", "HEAD", cls.sha)
        cls.receipts = cls.receipts_for(cls.sha)

    @classmethod
    def receipts_for(cls, sha):
        result = []
        release = (
            bundle.git_bytes(cls.root, "rev-parse", sha + ":infrastructure/release")
            .decode()
            .strip()
        )
        for index, service in enumerate(SERVICES):
            tree = (
                bundle.git_bytes(cls.root, "rev-parse", sha + ":backend/" + service)
                .decode()
                .strip()
            )
            key = bundle.digest(f"v1\nlinux/amd64\n{tree}\n{release}\n".encode())
            shared = {path: bundle.git_bytes(cls.root, "rev-parse", sha + ":" + path).decode().strip()
                      for path in bundle.SERVICE_PATHS.get(service, ())
                      if bundle.git_bytes(cls.root, "ls-tree", sha, "--", path).strip()}
            provenance = {"schemaVersion": 2, "sourceTree": tree}
            if len(shared) > 1:
                from publish import workspace_input_key
                key = workspace_input_key(service, shared, release)
                provenance = {"schemaVersion": 5, "sourceInputs": shared, "publisherTree": release}
            result.append(
                {
                    **provenance,
                    "visibility": "public",
                    "service": service,
                    "repository": FORK.image(service),
                    "digest": "sha256:" + str(index) * 64,
                    "platform": "linux/amd64",
                    "verifiedRevision": sha,
                    "inputKey": key,
                    "tag": "src-" + key,
                }
            )
        return result

    def mocked_renderer(self):
        return patch.object(
            bundle, "render", return_value={s: b"[]\n" for s in SERVICES}
        )


class PublicationInputTests(SourceFixture):
    def test_runner_settings_are_read_from_one_pinned_layout(self):
        overlay = bundle.PREFIX + "applications/overlays/integration-test"
        config = bundle.TEST_CONFIG
        files = {overlay + "/registry.yaml": b"old", overlay + "/core-service/settings.yaml": b"old"}
        with patch.object(bundle, "tracked_files", return_value=files):
            inputs, _ = bundle.bootstrap_inputs(self.root, self.sha, (overlay, config))
            self.assertEqual(inputs[config + "/registry.yaml"], b"old")
            self.assertEqual(inputs[config + "/core-service/settings.yaml"], b"old")
            files[config + "/registry.yaml"] = b"new"
            inputs, _ = bundle.bootstrap_inputs(self.root, self.sha, (overlay, config))
            self.assertEqual(inputs[config + "/registry.yaml"], b"new")
            self.assertNotIn(config + "/core-service/settings.yaml", inputs)

    def test_pinned_overlay_uses_one_directory_without_mixing_layouts(self):
        current = bundle.PREFIX + "applications/overlays/integration-test"
        previous = bundle.PREFIX + "applications/overlays/smoke"
        files = {previous + "/registry.yaml": b"previous"}
        with patch.object(bundle, "tracked_files", return_value=files):
            inputs, _ = bundle.bootstrap_inputs(self.root, self.sha, (current,))
            self.assertEqual(inputs, {current + "/registry.yaml": b"previous"})
            files[current + "/kustomization.yaml"] = b"current"
            inputs, _ = bundle.bootstrap_inputs(self.root, self.sha, (current,))
            self.assertEqual(inputs, {current + "/kustomization.yaml": b"current"})

    def test_missing_ops_base_is_not_a_valid_release(self):
        source = dict(self.source)
        del source[bundle.SERVICE_BASES[-1] + "/kustomization.yaml"]
        sha = deploy.commit_tree(self.root, source, self.sha)
        with self.assertRaisesRegex(ValueError, "four Kustomize bases"):
            bundle.release_files(self.root, FORK, sha, 123, self.receipts_for(sha))

    def test_commit_tree_preserves_checkout_index_and_branch_and_pins_parent(self):
        before = [
            bundle.git_bytes(self.root, *args)
            for args in (
                ("rev-parse", "HEAD"),
                ("status", "--porcelain"),
                ("ls-files", "--stage"),
            )
        ]
        revision = deploy.commit_tree(self.root, self.source, self.sha)
        self.assertEqual(bundle.tracked_files(self.root, revision), self.source)
        self.assertEqual(
            bundle.git_bytes(self.root, "rev-parse", revision + "^"), before[0]
        )
        after = [
            bundle.git_bytes(self.root, *args)
            for args in (
                ("rev-parse", "HEAD"),
                ("status", "--porcelain"),
                ("ls-files", "--stage"),
            )
        ]
        self.assertEqual(before, after)
        empty = deploy.commit_tree(self.root, {})
        self.assertEqual(bundle.tracked_files(self.root, empty), {})

    def test_untracked_files_are_excluded_and_symlink_git_blobs_are_rejected(self):
        (self.root / "untracked-secret.txt").write_text("fixture", encoding="utf-8")
        self.addCleanup((self.root / "untracked-secret.txt").unlink)
        self.assertNotIn(
            "untracked-secret.txt",
            bundle.tracked_files(self.root, self.sha, (*bundle.SERVICE_BASES, *bundle.SETTINGS_PATHS)),
        )
        listing = b"120000 blob " + b"a" * 40 + b"\tsecret\0"
        with (
            patch.object(bundle, "git_bytes", return_value=listing),
            self.assertRaisesRegex(ValueError, "regular tracked"),
        ):
            bundle.tracked_files(self.root, self.sha)
        with (
            tempfile.TemporaryDirectory() as directory,
            self.assertRaisesRegex(ValueError, "escapes"),
        ):
            bundle.write_files(Path(directory), {"../outside": b"bad"})

    def test_real_kustomize_renders_and_verifies_all_four_images_and_rejects_hidden_paid_override(
        self,
    ):
        self.assertIsNotNone(
            shutil.which("kubectl"), "kubectl is required for Kustomize rendering"
        )
        files = bundle.release_files(
            self.root, FORK, self.sha, 123, self.receipts
        )
        for service in SERVICES:
            objects = json.loads(files[bundle.PREFIX + f"rendered/{service}.json"])
            deployment = next(item for item in objects if item["kind"] == "Deployment")
            expected = next(r for r in self.receipts if r["service"] == service)
            self.assertEqual(
                deployment["spec"]["template"]["spec"]["containers"][0]["image"],
                expected["repository"] + "@" + expected["digest"],
            )
        source = dict(self.source)
        name = bundle.PREFIX + "scripts/smoke/config/registry.yaml"
        source[name] = source[name].replace(b"http://disabled-openai.invalid/v1", b"https://api.openai.com/v1")
        self.assertNotEqual(source[name], self.source[name])
        sha = deploy.commit_tree(self.root, source, self.sha)
        with self.assertRaises(ValueError):
            bundle.release_files(
                self.root, FORK, sha, 123, self.receipts_for(sha)
            )


    def test_source_evidence_has_all_five_latest_run_attempts(self):
        evidence = []
        # Reuse the real gate fixture identity, not this class's source fixture identity.
        from test_promote_image import FORK as gate_fork

        self.assertIsNone(
            gate.blocked_reason(
                SHA, gate_fork, ci_results(["success"]), evidence=evidence
            )
        )
        self.assertEqual(evidence, CHECKS)
        with (
            patch.object(deploy, "head", return_value=BASE),
            patch.object(deploy, "blocked_reason") as gate_call,
            self.assertRaisesRegex(ValueError, "Source advanced"),
        ):
            deploy.source_checks(FORK, SHA)
        gate_call.assert_not_called()
