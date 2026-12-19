#!/bin/sh
# Register only after AWS preparation and the initial Deployment checks.
set -eu
cd "$(dirname "$0")"
[ "$#" -eq 1 ] && [ "$1" = "--register" ] || exit 1
live=$(kubectl -n kube-system get deployment cluster-autoscaler -o json)
printf '%s\n' "$live" | jq -es '
  length == 1 and (.[0] |
    .kind == "Deployment" and .metadata.namespace == "kube-system" and
    .metadata.name == "cluster-autoscaler" and .metadata.deletionTimestamp == null and
    (.metadata.annotations["argocd.argoproj.io/tracking-id"] // "") == "" and
    (.spec.template.spec |
      .serviceAccountName == "cluster-autoscaler" and
      (.containers | length == 1) and
      (.containers[0] |
        .name == "cluster-autoscaler" and
        .ports[0].name == "health" and .ports[0].containerPort == 8085 and
        .livenessProbe.httpGet.path == "/health-check" and .livenessProbe.httpGet.port == "health" and
        .livenessProbe.initialDelaySeconds == 60 and .livenessProbe.periodSeconds == 20))
  )' >/dev/null || {
  echo 'Check the existing Autoscaler owner, ServiceAccount and health probe before initial registration' >&2
  exit 1
}
# create -k can partially succeed. Stop before writing if either name is taken.
for kind in appprojects.argoproj.io applications.argoproj.io; do
  existing=$(kubectl -n argocd get "$kind" govbiz-cluster-autoscaler --ignore-not-found -o name)
  if [ -n "$existing" ]; then
    echo "Already registered: $existing" >&2
    exit 1
  fi
done
kubectl create -k ../applications/eks/platform/cluster-autoscaler
