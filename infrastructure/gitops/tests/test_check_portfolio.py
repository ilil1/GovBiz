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
            for name in ("applications", "bootstrap/smoke"):
                shutil.copytree(ROOT / name, root / name)
            path = root / relative
            data = yaml.safe_load(path.read_text())
            mutate(data)
            path.write_text(yaml.safe_dump(data))
            self.assertTrue(errors(root))

    def test_current_portfolio_policy(self):
        self.assertEqual(errors(), [])

    def test_private_pull_reference_required(self):
        self.check_change("bootstrap/smoke/registry.yaml", lambda v: v.update(imagePullSecrets=[]))

    def test_registry_and_receipt_identity_required(self):
        self.check_change("bootstrap/smoke/registry.yaml", lambda v: v["images"].update({"ai-service": "evil.example/image@sha256:" + "a" * 64}))

    def test_no_paid_llm_or_external_collection(self):
        self.check_change("bootstrap/smoke/registry.yaml", lambda v: v["env"]["ai-service"].update(OPENAI_BASE_URL="https://api.openai.com/v1"))
        self.check_change("bootstrap/smoke/catalog-service.yaml", lambda v: v["env"].update(BIZINFO_SYNC_ENABLED="true"))

    def test_smoke_inherits_resources_and_only_selected_local_settings(self):
        from infrastructure.gitops.scripts.local.bootstrap_apps import service_settings

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("applications", "bootstrap/smoke"):
                shutil.copytree(ROOT / name, root / name)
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
