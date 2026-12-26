"""Compare the Terraform Helm engine and the original EKS Helm 4 install without a cluster."""

import json
import subprocess
import sys

from test_argocd_helm import objects, render


def compare(resources):
    release = resources["helm_release.argocd"]
    # helm_template exposes the raw manifests. Use the release's exact postrender command.
    command = release["postrender"]
    actual = objects(subprocess.check_output(
        [command["binary_path"], *command["args"]], text=True,
        input=resources["data.helm_template.eks"]["manifest"],
    ))
    expected = objects(render("eks")["manifest"])
    owner = resources["kubernetes_namespace_v1.gitops"]["metadata"][0]["labels"]["govbiz.io/bootstrap"]
    expected["Service", "argocd-server"]["metadata"]["labels"]["govbiz.io/bootstrap"] = owner
    changes = [key for key in sorted(actual.keys() | expected.keys()) if actual.get(key) != expected.get(key)]
    if changes:
        raise SystemExit(f"Terraform changed Argo CD resources: {changes}")
    print(f"PASS: {len(actual)} Argo CD resources match Helm 4 with the installation label.")


if __name__ == "__main__":
    rendered = False
    summary = {}
    diagnostics = []
    for line in sys.stdin.buffer:
        if b'"test_plan":' in line:  # Skip large provider schemas for the negative plan tests.
            continue
        event = json.loads(line)
        if event["type"] == "test_state" and event["@testrun"] == "new_cluster":
            rows = event["test_state"]["root_module"]["resources"]
            compare({row["address"]: row["values"] for row in rows})
            rendered = True
        elif event["type"] == "diagnostic":
            # Terraform also emits errors for passing expect_failures cases in verbose mode.
            diagnostic = event["@message"] + " " + event["diagnostic"].get("detail", "")
            if event["diagnostic"]["severity"] == "error":
                diagnostics.append(diagnostic)
            else:
                print(diagnostic, file=sys.stderr)
        elif event["type"] == "test_run" and event["test_run"]["progress"] == "complete":
            print(event["@message"])
        elif event["type"] == "test_summary":
            summary = event["test_summary"]
            print(event["@message"])
    if summary.get("status") != "pass" or summary["skipped"]:
        raise SystemExit("\n".join(diagnostics) or "Incomplete Terraform tests")
    if not rendered:
        raise SystemExit("No Terraform Argo CD rendering was verified.")
