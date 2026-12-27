#!/usr/bin/env bash
# Linux x86_64 GitHub-hosted runner. Do not print secret-bearing matches.
set -euo pipefail
cd "$(dirname "$0")/../.."
tools=$(mktemp -d)
trap 'rm -rf "$tools"' EXIT

install_tool() {
  local name=$1 url=$2 checksum=$3
  curl --fail --silent --show-error --location --retry 3 "$url" -o "$tools/archive"
  echo "$checksum  $tools/archive" | sha256sum --check -
  tar -xzf "$tools/archive" -C "$tools" "$name"
}

case "${1:-}" in
  secrets)
    install_tool gitleaks \
      https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_linux_x64.tar.gz \
      551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
    GITLEAKS_BIN="$tools/gitleaks" python3 -m unittest infrastructure.security.test_policy.SecretPolicyTests
    # Include tracked files only, including files ignored after they were committed.
    mkdir "$tools/tree"
    git checkout-index --all --prefix="$tools/tree/"
    "$tools/gitleaks" dir --config infrastructure/security/gitleaks.toml --no-banner --redact=100 "$tools/tree"
    ;;
  dependencies)
    install_tool trivy \
      https://github.com/aquasecurity/trivy/releases/download/v0.77.0/trivy_0.77.0_Linux-64bit.tar.gz \
      c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6
    python3 infrastructure/security/render.py "$tools/rendered"
    # Helm templates need the application's values and namespace. Check those manifests
    # separately so a lockfile failure cannot prevent the Kubernetes check or vice versa.
    status=0
    "$tools/trivy" config --misconfig-scanners kubernetes --severity CRITICAL --include-non-failures \
      --format json --output "$tools/report.json" "$tools/rendered"
    python3 infrastructure/security/coverage.py "$tools/rendered" "$tools/report.json" || status=1
    # Use a distinct exit code for findings, so scanner errors still fail the job.
    scan_status=0
    "$tools/trivy" fs --scanners vuln,misconfig --severity CRITICAL --exit-code 42 --no-progress \
      --format json --output "$tools/filesystem.json" \
      --misconfig-scanners azure-arm,cloudformation,dockerfile,kubernetes,terraform,terraformplan-json,terraformplan-snapshot,ansible . || scan_status=$?
    python3 infrastructure/security/trivy_policy.py "$tools/filesystem.json" "$scan_status" || status=1
    exit "$status"
    ;;
  *) echo "Expected secrets or dependencies" >&2; exit 2 ;;
esac
