#!/usr/bin/env bash
set -euo pipefail
dir=${LAB_DIR:?}
name=${LAB_NAME:?}
[[ $name =~ ^joint-proof-[0-9a-f]{7,12}$ && $dir == /* ]]
repo=ilil1/govbiz-joint-lab-${name#joint-proof-}
[[ "$(gh api "repos/$repo" --jq .private)" == true ]]
role=${1:?}
args=()
case "$role" in
  deploy)
    args=(--network "$name" -v "$dir/internal:/lab/config:ro" -e KUBECONFIG=/lab/config
      -e LAB_NAME="$name" -e LAB_GIT="git://$(cat "$dir/git-ip")/lab.git" -v "$name-git:/mirror")
    ;;
  watch) args=(--network bridge) ;;
  *) exit 2 ;;
esac
gh api --method POST "repos/$repo/actions/runners/registration-token" --jq .token |
  docker run --rm -i --name "$name-$role-$$" --cap-drop=ALL --security-opt=no-new-privileges -e ACTIONS_RUNNER_PRINT_LOG_TO_STDOUT=0 \
    -v "$dir/source:/source:ro" -e PYTHONPATH=/source -e LAB_REPO="$repo" -e LAB_LABEL="joint-$role" \
    "${args[@]}" "$name:actions" bash -ec '
      read -r token
      ./config.sh --unattended --ephemeral --url "https://github.com/$LAB_REPO" \
        --token "$token" --labels "$LAB_LABEL" --name "$LAB_LABEL-$HOSTNAME" --work _work
      unset token
      exec ./run.sh'
