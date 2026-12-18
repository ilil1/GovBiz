"""The submitted snapshot must not reuse the former personal deployment identity."""

import os
import subprocess
import sys
import unittest

from infrastructure.gitops.scripts.validation.check_msa import ROOT, REPOSITORY_ROOT


class MigrationGuards(unittest.TestCase):
    def test_checkout_root_is_above_nested_gitops(self):
        self.assertEqual(REPOSITORY_ROOT / "infrastructure/gitops", ROOT)

    def test_bootstrap_charts_are_separate_from_platform_release_inputs(self):
        from infrastructure.gitops.scripts.release.chart_paths import EVALUATION_BASES, SERVICE_BASES, PREFIX
        from infrastructure.gitops.scripts.release.platform_release import DATA_PATHS

        def chart_paths(directory):
            return {p.parent.relative_to(REPOSITORY_ROOT).as_posix()
                    for p in (ROOT / directory).glob("*/Chart.yaml")}

        self.assertEqual(chart_paths("charts"), set(DATA_PATHS) | {PREFIX + "charts/govbiz-observability"})
        self.assertFalse((ROOT / "bootstrap/charts").exists())
        for directory in [*SERVICE_BASES, *EVALUATION_BASES.values()]:
            self.assertTrue((REPOSITORY_ROOT / directory / "kustomization.yaml").is_file())

    def test_personal_promotion_is_opt_in_and_school_publication_is_denied(self):
        for repository, enabled in (("alice/project", "false"),
                                    ("SKNETWORKS-FAMILY-AICAMP/SKN34-4th-1Team", "true")):
            with self.subTest(repository=repository):
                result = subprocess.run(
                    [sys.executable, "-B", str(ROOT / "scripts/release/sync_images.py"), "--write"],
                    capture_output=True, text=True, timeout=10,
                    env=os.environ | {"GITHUB_REPOSITORY": repository, "MSA_PROMOTION_ENABLED": enabled,
                                      "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main"},
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("disabled", result.stderr)


if __name__ == "__main__":
    unittest.main()
