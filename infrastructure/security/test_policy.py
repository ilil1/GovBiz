"""Offline policy checks for CI. The sentinel is synthetic and never authenticates."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(os.environ.get("GITLEAKS_BIN"), "run by the Gitleaks CI step")
class SecretPolicyTests(unittest.TestCase):
    def test_edge_allowlist_only_recognizes_the_terraform_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            file = folder / "infrastructure/eks/terraform/edge.tf"
            file.parent.mkdir(parents=True)
            for value, expected in (("var.argo_allowed_ipv4", 0), (f'"{secrets.token_hex(24)}"', 1)):
                file.write_text("    var.enable_api_edge ? { api = " + value + " } : {},\n")
                run = subprocess.run([os.environ["GITLEAKS_BIN"], "dir", "--redact=100", "--no-banner",
                                      "--config", ROOT / "infrastructure/security/gitleaks.toml", folder],
                                     capture_output=True, timeout=30)
                self.assertEqual(run.returncode, expected, run.stderr)

    def test_exceptions_do_not_hide_changed_values_or_production_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "snapshot"
            sample = "test-jwt-secret-" + "0123456789abcdef0123456789"
            for scope, value in (("test", sample), ("main", sample), ("test", sample[:-8] + "aBcDxYz9")):
                file = folder / "backend/core-service/src" / scope / "Example.kt"
                file.parent.mkdir(exist_ok=True, parents=True)
                file.write_text(f'"app.account.jwt-secret={value}"')
                report = Path(tmp) / "results.json"
                run = subprocess.run([os.environ["GITLEAKS_BIN"], "dir", "--redact=100", "--no-banner",
                                      "--config", ROOT / "infrastructure/security/gitleaks.toml",
                                      "--report-format", "json", "--report-path", report, folder],
                                     capture_output=True, timeout=30)
                expected = int(scope == "main" or value != sample)
                self.assertEqual(run.returncode, expected, (scope, run.stderr))
                self.assertEqual(len(json.loads(report.read_text())), expected)
                file.unlink()
