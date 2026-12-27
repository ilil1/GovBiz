"""Offline policy checks for CI. The sentinel is synthetic and never authenticates."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import unittest

from infrastructure.security.coverage import verify
from infrastructure.security.trivy_policy import check
ROOT = Path(__file__).resolve().parents[2]


class SecurityPolicyTests(unittest.TestCase):
    def test_only_four_exact_trivy_findings_are_accepted_once(self):
        output = self.enterContext(redirect_stdout(StringIO()))
        issue = {"VulnerabilityID": "CVE-2026-120506", "PkgName": "orjson",
                 "InstalledVersion": "3.12.0", "Status": "affected", "Severity": "CRITICAL"}
        ai, pipeline = [
            {"Target": path, "Type": "uv", "Vulnerabilities": [issue]}
            for path in ("backend/ai-service/uv.lock", "llm-evaluation-pipelines/uv.lock")
        ]
        eks, build = [
            {"Target": f"infrastructure/eks/terraform/{name}.tf", "Type": "terraform",
             "Misconfigurations": [{"ID": rule, "Status": "FAIL", "Severity": "CRITICAL",
                                    "CauseMetadata": {"Resource": resource}}]}
            for name, rule, resource in (
                ("cluster", "AWS-0040", "aws_eks_cluster.govbiz"),
                ("release", "AWS-0104", 'aws_vpc_security_group_egress_rule.deploy["443"]'),
            )
        ]
        report = {"SchemaVersion": 2, "ArtifactType": "filesystem", "Results": [ai, pipeline, eks, build]}
        self.assertEqual(check(report, 42), 0)
        self.assertEqual(output.getvalue().count("ACCEPTED "), 4)
        checkout = {**report, "ArtifactType": "repository"}
        self.assertEqual(check(checkout, 42), 0)
        self.assertEqual(check({**checkout, "Results": checkout["Results"] + [build]}, 42), 1)
        with self.assertRaises(ValueError):
            check(report, 0)
        self.assertEqual(check({**report, "Results": [ai]}, 42), 0)
        for extra in (ai, pipeline, eks, build, {**ai, "Target": "other/uv.lock"}):
            self.assertEqual(check({**report, "Results": report["Results"] + [extra]}, 42), 1)
        for change in ({"VulnerabilityID": "CVE-other"}, {"PkgName": "another"},
                       {"InstalledVersion": "3.12.1"}, {"FixedVersion": "available"},
                       {"Status": "fixed"}, {"Severity": "HIGH"}):
            row = {**ai, "Vulnerabilities": [{**issue, **change}]}
            self.assertEqual(check({**report, "Results": [row]}, 42), 1)
        for row in (eks, build):
            finding = row["Misconfigurations"][0]
            for change in ({"CauseMetadata": {"Resource": "other"}}, {"ID": "AWS-other"}):
                changed = {**row, "Misconfigurations": [{**finding, **change}]}
                self.assertEqual(check({**report, "Results": [changed]}, 42), 1)
            for change in ({"Target": "other.tf"}, {"Type": "kubernetes"}):
                self.assertEqual(check({**report, "Results": [{**row, **change}]}, 42), 1)

    def test_trivy_scan_errors_and_incomplete_reports_still_fail(self):
        self.enterContext(redirect_stdout(StringIO()))
        clean = {"SchemaVersion": 2, "ArtifactType": "filesystem",
                 "Results": [{"Type": "uv", "Target": "backend/ai-service/uv.lock"}]}
        self.assertEqual(check(clean, 0), 0)
        for code in (1, 42):
            with self.assertRaises(ValueError):
                check(clean, code)
        for change in ({"SchemaVersion": 3}, {"ArtifactType": "container_image"}, {"Results": []}):
            with self.assertRaises(ValueError):
                check({**clean, **change}, 0)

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
