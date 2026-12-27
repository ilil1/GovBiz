from pathlib import Path
import re
import tempfile
import unittest

import yaml

from infrastructure.gitops.scripts.validation.check_repository import REQUIRED, file_errors, index_errors


class RepositoryBoundaryTests(unittest.TestCase):
    def make_repository(self, root):
        for name in REQUIRED:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# Guide\n", encoding="utf-8")

    def test_reject_duplicate_local_evaluation_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repository(root)
            (root / "applications/overlays/local/evaluation").mkdir()
            self.assertTrue(any("evaluation settings" in msg for msg in file_errors(root)))

    def test_missing_deployment_inputs_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repository(root)
            for path in ("argocd/argocd-config.yaml",
                         "official-charts/argo-cd/eks/values.yaml",
                         "official-charts/argo-rollouts/eks/values.yaml",
                         "tests/observability_placement.py",
                         "argocd/applications/local-evaluation/Kustomization",
                         "argocd/projects/local/Kustomization",
                         "argocd/applications/eks/Kustomization",
                         "argocd/applications/local/services/Kustomization",
                         "argocd/applications/eks/gateway/Kustomization",
                         "argocd/applications/eks/mysql-backup/Kustomization",
                         "reliability/base/cronjob.yaml",
                         "reliability/overlays/eks/mysql.py",
                         "reliability/overlays/eks/deletions.py",
                         "reliability/overlays/eks/catalog/kustomization.yaml",
                         "argocd/applications/eks/platform/Kustomization",
                         "scripts/argocd/registration_checks.py",
                         "scripts/helm/official_charts.py",
                         "argocd/projects/eks/data/govbiz-data-redis.yaml",
                         "argocd/applications/eks/services/core-service/govbiz-core.yaml",
                         "argocd/projects/local/services/govbiz-local.yaml",
                         "applications/base/ops-service/kustomization.yaml",
                         "applications/overlays/eks/core-service/kustomization.yaml",
                         "applications/overlays/eks/ops-service/live/kustomization.yaml",
                         "applications/overlays/local/kustomization.yaml",
                         "official-charts/prefect/local/values.yaml",
                         "official-charts/prefect/local/existing-pvc.yaml",
                         "scripts/smoke/config/ai-service/settings.yaml"):
                (root / path).unlink()
                self.assertIn(f"Missing required GitOps file: {path}", file_errors(root))

    def test_duplicate_qdrant_manifest_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_repository(root)
            (root / "kind/qdrant").mkdir(parents=True)
            self.assertTrue(any("kind/qdrant" in e for e in file_errors(root)))

    def test_runner_settings_cannot_return_to_overlays(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_repository(root)
            overlay = root / "applications/overlays/integration-test"
            for relative in ("registry.yaml", "core-service/settings.yaml"):
                target = overlay / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.touch()
                self.assertTrue(any(relative in error for error in file_errors(root)))
                target.unlink()
            (root / "scripts/smoke/config/web/settings.yaml").unlink()
            self.assertTrue(any("web/settings.yaml" in error for error in file_errors(root)))

    def test_retired_bootstrap_layout_cannot_return(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_repository(root)
            (root / "bootstrap").mkdir()
            self.assertTrue(any("Obsolete bootstrap" in error for error in file_errors(root)))

    def test_kind_config_is_local_and_uses_a_pinned_node(self):
        config = Path(__file__).resolve().parents[1] / "kind/local.yaml"
        cluster = yaml.safe_load(config.read_text())
        self.assertEqual(cluster["kind"], "Cluster")
        self.assertEqual(cluster["networking"]["apiServerAddress"], "127.0.0.1")
        node, = cluster["nodes"]
        self.assertEqual(node["role"], "control-plane")
        self.assertRegex(node["image"], r"^kindest/node:v[0-9.]+@sha256:[a-f0-9]{64}$")

    def test_workflows_reference_existing_infrastructure_scripts(self):
        root = Path(__file__).resolve().parents[3]
        folders = tuple(root / "infrastructure" / name for name in ("gitops", "compose", "backup"))
        for workflow in (root / ".github/workflows").glob("*.yml"):
            config = yaml.safe_load(workflow.read_text(encoding="utf-8"))
            default = config.get("defaults", {}).get("run", {}).get("working-directory", ".")
            for job in config["jobs"].values():
                directory = job.get("defaults", {}).get("run", {}).get("working-directory", default)
                for step in job.get("steps", []):
                    cwd = root / step.get("working-directory", directory)
                    for path in re.findall(r"[\w./-]*scripts/[\w./-]+\.(?:py|mjs)\b", step.get("run", "")):
                        target = (cwd / path).resolve()
                        if any(target.is_relative_to(folder) for folder in folders):
                            with self.subTest(workflow=workflow.name, path=path):
                                self.assertTrue(target.is_file(), target)

    def test_application_gitlinks_and_source_are_rejected(self):
        entries = [
            "160000 " + "a" * 40 + " 0\tservices/GovBiz-web",
            "100644 " + "b" * 40 + " 0\tservices/GovBiz-ops/manage.py",
        ]
        self.assertEqual(len(index_errors(entries)), 2)

    def test_deployment_documents_are_allowed(self):
        self.assertEqual(index_errors(["100644 " + "a" * 40 + " 0\tREADME.md"]), [])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_repository(root)
            (root / "README.md").write_text(
                "[Guide](docs/repository-transition.md#local)\n[Remote](https://example.com)\n",
                encoding="utf-8",
            )
            self.assertEqual(file_errors(root), [])

    def test_kind_config_is_required_and_local_state_is_allowed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_repository(root)
            (root / ".local/fork").mkdir(parents=True)
            (root / "scripts/local").mkdir(parents=True)
            self.assertEqual(file_errors(root), [])
            (root / "local").mkdir()
            self.assertTrue(any("top-level local" in error for error in file_errors(root)))
            (root / "kind/local.yaml").unlink()
            self.assertTrue(any("kind/local.yaml" in error for error in file_errors(root)))

    def test_legacy_checkout_is_not_read_but_root_compose_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_repository(root)
            legacy = root / "services/GovBiz-web"
            legacy.mkdir(parents=True)
            (legacy / "README.md").write_text("[Broken](missing.md)\n", encoding="utf-8")
            self.assertEqual(file_errors(root), [])
            (root / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
            self.assertEqual(len(file_errors(root)), 1)

    def test_application_compose_checker_is_rejected_at_old_and_current_paths(self):
        for name in ("scripts/check-compose.py", "infrastructure/scripts/check-compose.py"):
            with self.subTest(path=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.make_repository(root)
                checker = root / name
                checker.parent.mkdir(parents=True, exist_ok=True)
                checker.write_text("# Application checker\n", encoding="utf-8")
                self.assertEqual(
                    file_errors(root),
                    [f"Configuration belongs at the unified repository root, not inside GitOps: {name}"],
                )

    def test_nested_gitops_links_can_reach_application_but_not_escape_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            root = repository / "infrastructure/gitops"
            self.make_repository(root)
            (repository / "README.md").write_text("# App\n", encoding="utf-8")
            (root / "README.md").write_text("[App](../../README.md)\n", encoding="utf-8")
            self.assertEqual(file_errors(root, repository), [])
            (root / "README.md").write_text("[Escape](../../../README.md)\n", encoding="utf-8")
            self.assertEqual(len(file_errors(root, repository)), 1)

    def test_nested_workflows_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_repository(root)
            (root / ".github/workflows").mkdir(parents=True)
            self.assertEqual(len(file_errors(root)), 1)

    def test_missing_guides_and_invalid_links_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(len(file_errors(root)), len(REQUIRED))
            self.make_repository(root)
            (root / "README.md").write_text(
                "[Missing](docs/missing.md)\n[Outside](../outside.md)\n",
                encoding="utf-8",
            )
            self.assertEqual(len(file_errors(root)), 2)


if __name__ == "__main__":
    unittest.main()
