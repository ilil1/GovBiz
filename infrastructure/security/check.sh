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
  *) echo "Expected secrets" >&2; exit 2 ;;
esac
