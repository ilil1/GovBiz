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
            for name in ("applications/base", "bootstrap/environments/portfolio"):
                shutil.copytree(ROOT / name, root / name)
            path = root / relative
            data = yaml.safe_load(path.read_text())
            mutate(data)
            path.write_text(yaml.safe_dump(data))
            self.assertTrue(errors(root))

    def test_current_portfolio_policy(self):
        self.assertEqual(errors(), [])

    def test_private_pull_reference_required(self):
        self.check_change("bootstrap/environments/portfolio/ai-service.yaml", lambda v: v.update(imagePullSecrets=[]))

    def test_registry_and_receipt_identity_required(self):
        self.check_change("bootstrap/environments/portfolio/ai-service.yaml", lambda v: v["image"].update(repository="evil.example/image"))

    def test_no_paid_llm_or_external_collection(self):
        self.check_change("bootstrap/environments/portfolio/ai-service.yaml", lambda v: v["env"].update(OPENAI_BASE_URL="https://api.openai.com/v1"))
        self.check_change("bootstrap/environments/portfolio/catalog-service.yaml", lambda v: v["env"].update(BIZINFO_SYNC_ENABLED="true"))
