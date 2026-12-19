from pathlib import Path
import shutil
import tempfile
import unittest

import yaml

from infrastructure.gitops.scripts.validation.check_msa import ROOT
from infrastructure.gitops.scripts.validation.check_portfolio import errors


@unittest.skipUnless(shutil.which("kubectl"), "Kustomize rendering requires kubectl")
class PortfolioPolicies(unittest.TestCase):
    def check_change(self, relative, mutate):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for source_dir in ("applications", "scripts/smoke/config"):
                shutil.copytree(ROOT / source_dir, root / source_dir)
            path = root / relative
            data = yaml.safe_load(path.read_text())
            mutate(data)
            path.write_text(yaml.safe_dump(data))
            self.assertTrue(errors(root))

    def test_current_portfolio_policy(self):
        self.assertEqual(errors(), [])

    def test_private_pull_reference_required(self):
        self.check_change("scripts/smoke/config/registry.yaml", lambda v: v.update(imagePullSecrets=[]))

    def test_registry_and_receipt_identity_required(self):
        self.check_change("scripts/smoke/config/registry.yaml", lambda v: v["images"].update({"ai-service": "evil.example/image@sha256:" + "a" * 64}))

    def test_no_paid_llm_or_external_collection(self):
        self.check_change("scripts/smoke/config/registry.yaml", lambda v: v["env"]["ai-service"].update(OPENAI_BASE_URL="https://api.openai.com/v1"))

        def enable_sync(patch):
            patch["spec"]["template"]["spec"]["containers"][0]["env"] = [
                {"name": "BIZINFO_SYNC_ENABLED", "value": "true"}
            ]

        self.check_change("applications/overlays/integration-test/catalog-service/deployment-patch.yaml", enable_sync)

    def test_integration_overlay_inherits_resources_and_only_selected_local_settings(self):
        from infrastructure.gitops.scripts.local.bootstrap_apps import service_settings
        from infrastructure.gitops.scripts.validation.check_kubernetes import check_integration_test

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "infrastructure/gitops"
            for source_dir in ("applications", "scripts/smoke/config"):
                shutil.copytree(ROOT / source_dir, root / source_dir)
            path = root / "applications/overlays/local/core-service/deployment-patch.yaml"
            patch = yaml.safe_load(path.read_text())
            container = patch["spec"]["template"]["spec"]["containers"][0]
            container["resources"]["requests"]["cpu"] = "123m"
            cookie = next(item for item in container["env"] if item["name"] == "ACCOUNT_COOKIE_SECURE")
            cookie["value"] = "true"
            container["env"].append({"name": "UNRELATED_LOCAL_OPTION", "value": "local"})
            path.write_text(yaml.safe_dump(patch))
            settings = service_settings("core-service", root)
            self.assertEqual(settings["resources"]["requests"]["cpu"], "123m")
            self.assertEqual(settings["env"]["ACCOUNT_COOKIE_SECURE"], "true")
            self.assertNotIn("UNRELATED_LOCAL_OPTION", settings["env"])
            with self.assertRaisesRegex(ValueError, "Integration-test overlay differs"):
                check_integration_test(Path(directory))
