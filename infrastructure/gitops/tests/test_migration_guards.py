"""The submitted snapshot must not reuse the former personal deployment identity."""

import shutil
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from check_msa import ROOT, REPOSITORY_ROOT, argo_errors
from check_portfolio import errors


class MigrationGuards(unittest.TestCase):
    def test_checkout_root_is_above_nested_gitops(self):
        self.assertEqual(REPOSITORY_ROOT / "infrastructure/gitops", ROOT)

    def test_bootstrap_charts_are_separate_from_platform_release_inputs(self):
        from chart_paths import EVALUATION_CHARTS, SERVICE_CHARTS, PREFIX
        from platform_release import DATA_PATHS

        def chart_paths(directory):
            return {p.parent.relative_to(REPOSITORY_ROOT).as_posix()
                    for p in (ROOT / directory).glob("*/Chart.yaml")}

        self.assertEqual(chart_paths("charts"), set(DATA_PATHS))
        self.assertEqual(chart_paths("bootstrap"), {
            *SERVICE_CHARTS, *EVALUATION_CHARTS.values(),
            PREFIX + "bootstrap/govbiz-local-data",
            PREFIX + "bootstrap/govbiz-observability",
        })

    def test_personal_promotion_is_opt_in_and_school_publication_is_denied(self):
        for repository, enabled in (("alice/project", "false"),
                                    ("SKNETWORKS-FAMILY-AICAMP/SKN34-4th-1Team", "true")):
            with self.subTest(repository=repository):
                result = subprocess.run(
                    [sys.executable, "-B", str(ROOT / "scripts/sync_images.py"), "--write"],
                    capture_output=True, text=True, timeout=10,
                    env=os.environ | {"GITHUB_REPOSITORY": repository, "MSA_PROMOTION_ENABLED": enabled,
                                      "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main"},
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("disabled", result.stderr)

    def test_previous_repo_and_chart_path_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(ROOT / "local/argocd/local", root / "local/argocd/local")
            path = root / "local/argocd/local/applications.yaml"
            applications = list(yaml.safe_load_all(path.read_text()))
            applications[0]["spec"]["source"].update(
                repoURL="https://github.com/GovBiz-Team/GovBiz-infra.git",
                targetRevision="develop", path="charts/govbiz-service",
            )
            path.write_text(yaml.safe_dump_all(applications))
            self.assertIn("Application source mismatch", argo_errors(root))

    @unittest.skipUnless(shutil.which("helm"), "Helm required for rendered policy test")
    def test_auto_sync_cannot_be_enabled_by_accident(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in ("bootstrap", "local/argocd/portfolio", "local/environments/portfolio"):
                shutil.copytree(ROOT / relative, root / relative)
            path = root / "local/argocd/portfolio/applications.yaml"
            applications = list(yaml.safe_load_all(path.read_text()))
            applications[0]["spec"]["syncPolicy"]["automated"]["enabled"] = True
            path.write_text(yaml.safe_dump_all(applications))
            self.assertIn("Unexpected portfolio Argo source/sync policy", errors(root))


if __name__ == "__main__":
    unittest.main()
