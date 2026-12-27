"""Apply the four reviewed exceptions to the repository scan, never to Helm."""
import json
from pathlib import Path
import sys


def check(report, exit_code):
    # Trivy returns 42 only for findings. A scanner error must never be waived.
    if exit_code not in (0, 42):
        raise ValueError(f"Trivy scan failed with exit code {exit_code}")
    # 'trivy fs' labels a Git checkout as repository and an exported tree as filesystem.
    if (report.get("SchemaVersion") != 2 or report.get("ArtifactType") not in ("filesystem", "repository")
            or not report.get("Results")):
        raise ValueError("Missing or unsupported trivy fs report")

    remaining = {
        ("terraform", "infrastructure/eks/terraform/cluster.tf", "AWS-0040", "aws_eks_cluster.govbiz"),
        ("terraform", "infrastructure/eks/terraform/release.tf", "AWS-0104",
         'aws_vpc_security_group_egress_rule.deploy["443"]'),
        ("uv", "backend/ai-service/uv.lock", "CVE-2026-120506", "orjson", "3.12.0"),
        ("uv", "llm-evaluation-pipelines/uv.lock", "CVE-2026-120506", "orjson", "3.12.0"),
    }
    findings = blocked = 0
    for row in report["Results"]:
        target = row["Target"]
        for category in ("Misconfigurations", "Vulnerabilities"):
            for issue in row.get(category, []):
                findings += 1
                if category == "Misconfigurations":
                    key = (row["Type"], target, issue["ID"], issue.get("CauseMetadata", {}).get("Resource"))
                    eligible = issue.get("Status") == "FAIL"
                else:
                    key = (row["Type"], target, issue["VulnerabilityID"], issue["PkgName"],
                           issue["InstalledVersion"])
                    eligible = issue.get("Status") == "affected" and not issue.get("FixedVersion")
                if eligible and issue["Severity"] == "CRITICAL" and key in remaining:
                    remaining.remove(key)
                    print("ACCEPTED", *key)
                else:
                    blocked += 1
                    print("BLOCKED", *key, issue.get("FixedVersion", ""))
    if bool(findings) != (exit_code == 42):
        raise ValueError("Trivy exit code and reported findings disagree")
    print(f"Trivy CRITICAL: {findings} reported, {findings - blocked} accepted, {blocked} blocked")
    return blocked


if __name__ == "__main__":
    result = check(json.loads(Path(sys.argv[1]).read_text()), int(sys.argv[2]))
    sys.exit(int(bool(result)))
