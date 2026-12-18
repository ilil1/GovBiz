"""Validate active chart and workload locations."""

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


if __name__ == "__main__":
    unittest.main()
