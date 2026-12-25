#!/usr/bin/env bash
# Never use the developer's kubeconfig or Git remote.
set -euo pipefail
cd "$(dirname "$0")"
mode=${1:-canary}
case "$mode" in canary|ai-canary|recovery) ;; *) echo "Expected canary, ai-canary or recovery" >&2; exit 2 ;; esac
root=$(git rev-parse --show-toplevel)
export LAB_ROOT="$(mktemp -d)"
export LAB_NAME="govbiz-proof-$(python3 -c 'import secrets; print(secrets.token_hex(5))')"
export KUBECONFIG="$LAB_ROOT/kubeconfig" LAB_IMAGE="$LAB_NAME:core" LAB_MODE="$mode"
if [[ "$mode" == ai-canary ]]; then export LAB_IMAGE="$LAB_NAME:ai"; fi
echo "Test evidence: $LAB_ROOT"
if [[ -n "${GITHUB_OUTPUT:-}" ]]; then echo "results=$LAB_ROOT" >> "$GITHUB_OUTPUT"; fi
kind version | grep -F v0.33.0
python3 -c 'import yaml'
if [[ "$mode" == ai-canary ]]; then helm version --short; fi
docker info >/dev/null
fetch() {
  curl -fsSL --retry 3 "$1" -o "$LAB_ROOT/$2"
  python3 - "$LAB_ROOT/$2" "$3" <<'PY'
import hashlib, sys
from pathlib import Path
if hashlib.sha256(Path(sys.argv[1]).read_bytes()).hexdigest() != sys.argv[2]:
    sys.exit("Controller manifest checksum mismatch")
PY
}
if [[ "$mode" != recovery ]]; then
  fetch https://raw.githubusercontent.com/argoproj/argo-cd/v3.5.3/manifests/core-install.yaml argo.yaml 1a87025d8eb2eae621653fd312fb9ca51df1b4b3b6992a030e3a9ef38e45c448
  fetch https://github.com/argoproj/argo-rollouts/releases/download/v1.8.3/install.yaml rollout.yaml 6f4f581dab41450ca623a03d246156fa7fa79901f7f01693c5df66f7557fc145
fi
if [[ "$mode" == ai-canary ]]; then
  if [[ -n "${LAB_AI_RUNTIME:-}" && -z "${CI:-}" ]]; then
    runtime=$(docker image inspect "$LAB_AI_RUNTIME" --format '{{.Id}}')
    docker build -t "$LAB_IMAGE" --build-arg AI_RUNTIME="$LAB_AI_RUNTIME" -f ai.Dockerfile "$root"
    test "$(docker image inspect "$LAB_AI_RUNTIME" --format '{{.Id}}')" = "$runtime"
  else
    docker build -t "$LAB_IMAGE" -f "$root/backend/ai-service/Dockerfile" "$root"
  fi
elif [[ -n "${JAVA_HOME:-}" ]]; then
  # The local JDK can reuse the developer's Gradle cache.
  (cd "$root/backend/core-service" && ./gradlew bootJar --no-daemon)
  jar=$(find "$root/backend/core-service/build/libs" -name '*.jar' ! -name '*-plain.jar')
  mkdir "$LAB_ROOT/build"
  cp "$jar" "$LAB_ROOT/build/core.jar"
  printf 'FROM eclipse-temurin:21-jdk-jammy\nCOPY core.jar /app.jar\nUSER 10001\nENTRYPOINT ["java","-jar","/app.jar"]\n' |
    docker build -f - -t "$LAB_IMAGE" "$LAB_ROOT/build"
else
  docker build -t "$LAB_IMAGE" "$root/backend/core-service"
fi
images=("$LAB_IMAGE")
cleanup() {
  if [[ $? -ne 0 ]]; then
    # Capture only status fields, never Pod specs, logs or Secret values.
    {
      kubectl --request-timeout=10s get pods -A || true
      kubectl --request-timeout=10s -n govbiz-gitops get applications -o 'custom-columns=APP:.metadata.name,SYNC:.status.sync.status,REVISION:.status.sync.revision,HEALTH:.status.health.status,OPERATION:.status.operationState.phase,CONDITION:.status.conditions[*].type' || true
      kubectl --request-timeout=10s -n govbiz-msa get rollouts,analysisruns || true
      kubectl --request-timeout=10s get events -A --field-selector type=Warning -o 'custom-columns=RESOURCE:.involvedObject.name,REASON:.reason,COUNT:.count' || true
    } | tee "$LAB_ROOT/status.txt" || true
  fi
  kind delete cluster --name "$LAB_NAME" --kubeconfig "$KUBECONFIG"
  docker image rm "${images[@]}"
}
kind create cluster --name "$LAB_NAME" --config ../../../kind/local.yaml --kubeconfig "$KUBECONFIG" --wait 180s
trap cleanup EXIT
test "$(kubectl config current-context)" = "kind-$LAB_NAME"
kubectl create namespace govbiz-msa
if [[ "$mode" == ai-canary ]]; then
  kubectl create namespace govbiz-observability
  # Prove that Prometheus starts without the preferred observability pool.
  kubectl label node "${LAB_NAME}-control-plane" govbiz.io/workload-pool=application
fi
if [[ "$mode" != recovery ]]; then
  kubectl create namespace govbiz-gitops
  # Pinned upstream ClusterRoleBindings hard-code the ServiceAccount namespace.
  for manifest in argo rollout; do
    sed -E 's/^  namespace: (argocd|argo-rollouts)$/  namespace: govbiz-gitops/' "$LAB_ROOT/$manifest.yaml" |
      kubectl apply -n govbiz-gitops --server-side -f -
  done
  printf 'FROM %s\nLABEL govbiz.kind.scenario="candidate"\n' "$LAB_IMAGE" | docker build -t "$LAB_NAME:candidate" -
  images+=("$LAB_NAME:candidate")
fi
platform=$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')
docker image save --platform "$platform" "${images[@]}" |
  docker exec -i "$LAB_NAME-control-plane" ctr -n k8s.io images import --platform "$platform" -
if [[ "$mode" == recovery ]]; then
  python3 -Bu recovery.py
  exit 0
fi
kubectl -n govbiz-gitops rollout status statefulset/argocd-application-controller --timeout=300s
kubectl -n govbiz-gitops rollout status deployment/argo-rollouts --timeout=300s
python3 -Bu lab.py
