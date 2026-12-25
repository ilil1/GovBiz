#!/usr/bin/env bash
# Validate the committed AWS configuration without opening an operator's backend or variable files.
set -euo pipefail
root="$(cd "$(dirname "$0")/../terraform" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
cd "$root"
cp .terraform.lock.hcl ./*.tf "$work/"
cp -R viewer tests "$work/"
cd "$work"
unset TF_DATA_DIR TF_WORKSPACE TF_CLI_ARGS TF_CLI_ARGS_init TF_CLI_ARGS_test
export TF_IN_AUTOMATION=1 CHECKPOINT_DISABLE=1 AWS_EC2_METADATA_DISABLED=true
terraform fmt -check -recursive -diff
terraform init -input=false -backend=false -lockfile=readonly
terraform validate
terraform test
