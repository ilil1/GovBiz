"""Fail closed on missing rendered releases, without logging Kubernetes object bodies."""
import json
from pathlib import Path
import sys


def verify(folder, results):
    expected = {path.name for path in folder.glob("*.yaml")}
    checked = {Path(row["Target"]).name for row in results if row.get("Type") == "kubernetes"}
    if not expected or expected - checked:
        raise ValueError(f"Missing Trivy Kubernetes results: {sorted(expected - checked)}")
    print(f"Trivy inspected {len(expected)} rendered releases")
    failures = 0
    for row in results:
        for issue in row.get("Misconfigurations", []):
            if issue["Status"] == "FAIL":
                print(row["Target"], issue["ID"], issue["Severity"], issue["Title"])
                failures += 1
    return failures


if __name__ == "__main__":
    report = json.loads(Path(sys.argv[2]).read_text())
    sys.exit(int(bool(verify(Path(sys.argv[1]), report["Results"]))))
