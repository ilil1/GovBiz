"""Offline policy checks for CI. The sentinel is synthetic and never authenticates."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from infrastructure.security.coverage import verify
ROOT = Path(__file__).resolve().parents[2]


class SecurityPolicyTests(unittest.TestCase):
    def test_helm_inputs_include_previously_unrenderable_releases(self):
        from infrastructure.security.render import deployments

        items = {name: args for name, args, _ in deployments()}
        for env in ("local", "eks"):
            for store in ("catalog-mysql", "core-mysql", "ops-mysql", "redis", "elasticsearch", "rabbitmq"):
                args = items[f"{env}-govbiz-data-{store}"]
                self.assertIn("govbiz-msa", args)
                self.assertTrue(str(args[-1]).endswith(f"environments/{env}/{store}/values.yaml"))
                self.assertIn(f"integration-test-{store}", items)
            self.assertTrue(str(items[f"{env}-govbiz-observability"][-1]).endswith(f"/langfuse/{env}/values.yaml"))
        self.assertIn("govbiz-msa", items["eks-govbiz-data-qdrant-pdb"])
        self.assertIn("govbiz-evaluation", items["eks-govbiz-evaluation-prefect-pdb"])
        self.assertIn("integration-test-langfuse", items)

    def test_missing_target_or_critical_finding_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "db.yaml").touch()
            result = {"Target": "db.yaml", "Type": "kubernetes"}
            self.assertEqual(verify(folder, [result]), 0)
            result["Misconfigurations"] = [
                {"Status": "FAIL", "ID": "example", "Severity": "CRITICAL", "Title": "test"}
            ]
            self.assertEqual(verify(folder, [result]), 1)
            (folder / "pdb.yaml").touch()
            with self.assertRaises(ValueError):
                verify(folder, [result])

    def test_builder_egress_and_apt_use_https(self):
        stack = (ROOT / "infrastructure/eks/cloudformation/release-stack.yaml").read_text()
        rules = stack.split("SecurityGroupEgress:", 1)[1].split("  ClusterApiIngress:", 1)[0]
        self.assertIn("FromPort: 443", rules)
        self.assertNotIn("FromPort: 80", rules)
        for app in ("ai", "ops"):
            dockerfile = (ROOT / f"backend/{app}-service/Dockerfile").read_text()
            for stage in dockerfile.split("FROM "):
                if "apt-get update" in stage:
                    self.assertIn("https://deb.debian.org/", stage.split("apt-get update")[0])


@unittest.skipUnless(os.environ.get("GITLEAKS_BIN"), "run by the Gitleaks CI step")
class SecretPolicyTests(unittest.TestCase):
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
