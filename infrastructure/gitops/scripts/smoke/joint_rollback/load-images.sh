#!/usr/bin/env bash
set -euo pipefail
[[ "$LAB_NAME" =~ ^joint-proof-[0-9a-f]{7,12}$ && "$(kubectl config current-context)" == "kind-$LAB_NAME" ]]
node="$LAB_NAME-control-plane"
for role in "$@"; do
  [[ $role == ops || $role == runner ]]
  image="$LAB_NAME:$role"
  docker image inspect "$image" >/dev/null
  printf 'FROM %s\nLABEL govbiz.lab=candidate\n' "$image" | docker build -t "$image-candidate" -
  docker image save --platform linux/amd64 "$image" "$image-candidate" |
    docker exec -i "$node" ctr -n k8s.io images import --platform linux/amd64 -
done
