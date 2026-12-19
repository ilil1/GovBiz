#!/bin/sh
# Render only. Do not change the active kubeconfig or install a second Helm release.
set -eu
cd "$(dirname "$0")"
version=$(awk '/^version:/ {print $2}' chart.lock.yaml)
chart="cluster-autoscaler-$version.tgz"
digest=$(awk '/^sha256:/ {print $2}' chart.lock.yaml)
printf '%s  %s\n' "$digest" "$chart" | shasum -a 256 -c - >&2
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp eks/kustomization.yaml eks/deployment-patch.yaml eks/rbac.yaml "$work/"
helm template cluster-autoscaler "./$chart" --namespace kube-system --kube-version 1.36.0 \
  --values eks/values.yaml > "$work/rendered.yaml"
kubectl kustomize "$work"
