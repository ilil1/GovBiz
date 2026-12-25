#!/usr/bin/env bash
# Run from GovBiz root on a disposable linux/amd64 Docker engine.
set -euo pipefail
umask 077
P=infrastructure/gitops/scripts/smoke/joint_rollback
D=${LAB_DIR:?}
N=${LAB_NAME:?}
[[ "$D" == /* && "$N" =~ ^joint-proof-[0-9a-f]{7,12}$ ]]
[[ "$(docker info --format '{{.Architecture}}')" == x86_64 ]]
mkdir "$D"
mkdir -m 755 "$D/source"
umask 022
git archive HEAD infrastructure/eks/scripts infrastructure/release infrastructure/gitops/scripts |
  tar -x -C "$D/source"
umask 077
export KUBECONFIG="$D/kubeconfig" KIND_EXPERIMENTAL_DOCKER_NETWORK="$N"
docker network create "$N"
kind create cluster --name "$N" --config infrastructure/gitops/kind/local.yaml --kubeconfig "$KUBECONFIG"
kind get kubeconfig --name "$N" --internal > "$D/internal"
# Parent stays mode 0700. Container user reads only the bind-mounted file.
chmod 644 "$D/internal"
[[ "$(kubectl config current-context)" == "kind-$N" ]]
curl -fsSL https://raw.githubusercontent.com/argoproj/argo-cd/v3.5.3/manifests/core-install.yaml -o "$D/argo.yaml"
echo "1a87025d8eb2eae621653fd312fb9ca51df1b4b3b6992a030e3a9ef38e45c448  $D/argo.yaml" | shasum -a 256 -c -
kubectl create namespace govbiz-gitops
# Relocate the pinned ClusterRoleBinding subject as well as namespaced objects.
sed 's/^  namespace: argocd$/  namespace: govbiz-gitops/' "$D/argo.yaml" |
  kubectl -n govbiz-gitops apply --server-side -f -
docker build -t "$N:actions" "$P"
docker build -t "$N:ops" -f backend/ops-service/Dockerfile .
docker build -t "$N:runner" -f infrastructure/llmops/Dockerfile.runner .
bash "$P/load-images.sh" ops runner
docker volume create "$N-git"
docker run --rm --user root -v "$N-git:/mirror" "$N:actions" chown 1001 /mirror
docker run -d --name "$N-git" --network "$N" -v "$N-git:/mirror" --cap-drop=ALL --security-opt=no-new-privileges "$N:actions" bash -ec '
  git init -b main --bare /mirror/lab.git
  exec git daemon --export-all --base-path=/mirror /mirror/lab.git'
docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$N-git" > "$D/git-ip"
python3 -B "$P/prepare.py"
kubectl -n govbiz-gitops rollout status statefulset/argocd-application-controller --timeout=300s
kubectl -n govbiz-gitops rollout status deployment/argocd-repo-server --timeout=300s
kubectl -n govbiz-msa wait --for=condition=Ready pod/mysql --timeout=300s
kubectl -n govbiz-evaluation wait --for=condition=Ready pod/prefect --timeout=300s
