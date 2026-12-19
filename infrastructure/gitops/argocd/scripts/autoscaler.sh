#!/bin/sh
# Read a live Deployment from stdin. Print the branch-tracking Application without writing to EKS.
set -eu
cd "$(dirname "$0")"
[ "$#" -eq 0 ] || exit 1
jq -es '
  length == 1 and (.[0] |
    .kind == "Deployment" and .metadata.namespace == "kube-system" and
    .metadata.name == "cluster-autoscaler" and .metadata.deletionTimestamp == null and
    ((.metadata.annotations["argocd.argoproj.io/tracking-id"] // "") |
      . == "" or startswith("govbiz-cluster-autoscaler:")) and
    (.spec.template.spec |
      .serviceAccountName == "cluster-autoscaler" and
      (.containers | length == 1) and
      (.containers[0] |
        .name == "cluster-autoscaler" and
        .ports[0].name == "health" and .ports[0].containerPort == 8085 and
        .livenessProbe.httpGet.path == "/health-check" and .livenessProbe.httpGet.port == "health" and
        .livenessProbe.initialDelaySeconds == 60 and .livenessProbe.periodSeconds == 20))
  )' >/dev/null || {
  echo 'Check the existing Autoscaler owner, ServiceAccount and health probe before syncing' >&2
  exit 1
}
cat ../cluster-autoscaler/application.yaml
