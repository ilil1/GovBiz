#!/usr/bin/env bash
# Use isolated roots, no operator variables, real state or cluster access.
set -euo pipefail
root="$(cd "$(dirname "$0")/../terraform" && pwd)"
gitops="$(cd "$root/../../gitops" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
tf="$work/eks/terraform"
mkdir -p "$tf/argocd"
ln -s "$gitops" "$work/gitops"
cp "$root/.terraform.lock.hcl" "$root"/*.tf "$tf/"
cp -R "$root/viewer" "$root/tests" "$tf/"
cp "$root/argocd/.terraform.lock.hcl" "$root"/argocd/*.tf "$tf/argocd/"
cp -R "$root/argocd/tests" "$tf/argocd/"
unset TF_DATA_DIR TF_WORKSPACE TF_CLI_ARGS TF_CLI_ARGS_init TF_CLI_ARGS_test
export TF_IN_AUTOMATION=1 CHECKPOINT_DISABLE=1 AWS_EC2_METADATA_DISABLED=true
export TF_PLUGIN_CACHE_DIR="${TF_PLUGIN_CACHE_DIR:-$work/plugins}"
mkdir -p "$TF_PLUGIN_CACHE_DIR"

validate_root() {
  terraform init -input=false -backend=false -lockfile=readonly
  terraform validate
}

cd "$tf"
terraform fmt -check -recursive -diff
validate_root
terraform test

cd "$tf/argocd"
validate_root
# Only the temporary root gets a real client-side helm_template. All managed resources stay mocked.
cp tests/render.tf offline.tf
terraform test -json -verbose | PYTHONPATH="$gitops/tests" python3 -B tests/compare.py
