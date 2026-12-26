"""Check the nested GitOps boundary and links inside the unified repository.

This is not a Kubernetes schema, cluster, or Argo CD deployment check.
"""

from pathlib import Path
import re
import subprocess
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[2]
REQUIRED = (
    "README.md",
    "kind/local.yaml",
    "argocd/argocd-config.yaml",
    *(f"cluster/eks/{file}" for file in ("Kustomization", "namespaces.yaml", "storage-class.yaml", "claims.yaml")),
    *(f"argocd/{kind}/eks/foundation/{file}" for kind in ("applications", "projects")
      for file in ("Kustomization", "govbiz-eks-foundation.yaml")),
    *(f"argocd/{kind}/eks/mysql-backup/{file}" for kind in ("applications", "projects")
      for file in ("Kustomization", "govbiz-mysql-backup.yaml")),
    *(f"reliability/base/{file}" for file in ("kustomization.yaml", "cronjob.yaml", "pvc.yaml")),
    *(f"reliability/overlays/eks/{file}" for file in ("kustomization.yaml", "mysql.py", "deletions.py", "service-accounts.yaml")),
    *(f"reliability/overlays/eks/{service}/kustomization.yaml" for service in ("core", "catalog", "ops")),
    "argocd/release-rbac/Kustomization",
    "argocd/release-rbac/release-rbac.yaml",
    *(f"argocd/{kind}/eks/release-rbac/{file}" for kind in ("applications", "projects")
      for file in ("Kustomization", "govbiz-eks-release.yaml")),
    *(f"argocd/applications/{env}/Kustomization" for env in ("eks", "local", "local-evaluation")),
    *(f"argocd/projects/{env}/Kustomization" for env in ("eks", "local", "local-evaluation")),
    *(f"argocd/{kind}/{env}/{stage}/Kustomization"
      for kind in ("applications", "projects") for env in ("eks", "local")
      for stage in ("services", "platform" if kind == "applications" else "langfuse")),
    *(f"argocd/{kind}/eks/gateway/Kustomization" for kind in ("applications", "projects")),
    "argocd/applications/eks/gateway/govbiz-api-gateway.yaml",
    "applications/overlays/eks/api-gateway/hpa.yaml",
    *(f"argocd/applications/{env}/platform/{profile}/Kustomization"
      for env in ("eks", "local") for profile in ("prefect", "qdrant", "langfuse")),
    *(f"argocd/projects/{env}/{profile}/Kustomization" for env in ("local", "eks") for profile in ("data", "prefect", "qdrant")),
    "scripts/argocd/registration_checks.py",
    "official-charts/argo-cd/chart.lock.yaml",
    "official-charts/argo-cd/eks/values.yaml",
    "official-charts/argo-cd/local/values.yaml",
    "official-charts/argo-cd/common.yaml",
    "official-charts/argo-rollouts/chart.lock.yaml",
    "official-charts/argo-rollouts/eks/values.yaml",
    "tests/observability_placement.py",
    "scripts/helm/argocd.py",
    "scripts/helm/plugins/govbiz-argocd/render.py",
    "scripts/helm/plugins/govbiz-argocd/plugin.yaml",
    "official-charts/cluster-autoscaler/chart.lock.yaml",
    "official-charts/cluster-autoscaler/eks/values.yaml",
    "official-charts/cluster-autoscaler/eks/rbac.yaml",
    "official-charts/cluster-autoscaler/eks/kustomization.yaml",
    "argocd/applications/eks/platform/cluster-autoscaler/Kustomization",
    "argocd/projects/eks/cluster-autoscaler/Kustomization",
    "argocd/applications/eks/platform/cluster-autoscaler/govbiz-cluster-autoscaler.yaml",
    "argocd/projects/eks/cluster-autoscaler/govbiz-cluster-autoscaler.yaml",
    "scripts/helm/official_charts.py",
    "argocd/README.md",
    *(f"argocd/projects/{env}/prefect/govbiz-evaluation-prefect.yaml" for env in ("eks", "local")),
    *(f"argocd/projects/{env}/data/govbiz-data-{name}.yaml" for env in ("eks", "local")
      for name in ("core-mysql", "catalog-mysql", "ops-mysql", "redis", "elasticsearch", "rabbitmq")),
    *(f"argocd/projects/{env}/qdrant/govbiz-data-qdrant.yaml" for env in ("eks", "local")),
    *(f"official-charts/{profile}/eks/pdb/{file}" for profile in ("prefect", "qdrant")
      for file in ("Chart.yaml", "values.yaml", "templates/pdb.yaml")),
    *(f"argocd/{kind}/local/services/govbiz-local.yaml" for kind in ("applications", "projects")),
    *(f"argocd/{kind}/eks/services/{service}/{file}" for kind in ("applications", "projects")
      for service in ("core-service", "catalog-service", "ai-service", "ops-service", "evaluation-runner")
      for file in ("Kustomization", "govbiz-" + service.removesuffix("-service") + ".yaml")),
    "official-charts/qdrant/local/values.yaml",
    "official-charts/qdrant/integration-test/values.yaml",
    "official-charts/prefect/integration-test/values.yaml",
    "official-charts/langfuse/integration-test/values.yaml",
    "applications/overlays/integration-test/evaluation-runner/kustomization.yaml",
    "docs/local-auto-sync.md",
    "kind/README.md",
    "scripts/smoke/config/registry.yaml",
    *(f"scripts/smoke/config/{name}/settings.yaml"
      for name in ("core-service", "catalog-service", "ai-service", "ops-service", "web")),
    "applications/overlays/integration-test/kustomization.yaml",
    *(f"applications/base/{name}/kustomization.yaml"
      for name in ("core-service", "catalog-service", "ai-service", "ops-service", "web", "evaluation-runner")),
    "applications/overlays/local/kustomization.yaml",
    "applications/overlays/eks/kustomization.yaml",
    *(f"applications/overlays/eks/{service}/kustomization.yaml" for service in (
        "core-service", "catalog-service", "ai-service", "ops-service", "evaluation-runner",
        "ops-service/live", "evaluation-runner/live",
    )),
    "applications/overlays/local/evaluation-runner/kustomization.yaml",
    "applications/overlays/local/evaluation-runner/deployment-patch.yaml",
    "official-charts/prefect/local/values.yaml",
    "official-charts/prefect/local/existing-pvc.yaml",
    "official-charts/prefect/local/networkpolicy.yaml",
    "docs/repository-transition.md",
)
MOVED = (
    ".gitmodules",
    ".env.example",
    "compose.yaml",
    "compose.django.yaml",
    "compose.existing-data.yaml",
    "scripts/check-compose.py",
    "infrastructure/scripts/check-compose.py",
    ".github/workflows",
)


def index_errors(entries):
    errors = []
    for entry in entries:
        metadata, path = entry.split("\t", 1)
        if metadata.split()[0] == "160000":
            errors.append(f"Application submodule still tracked: {path}")
        elif path.startswith("services/"):
            errors.append(f"Application source still tracked: {path}")
    return errors


def file_errors(root, repository_root=None):
    root = root.resolve()
    repository_root = root if repository_root is None else repository_root.resolve()
    errors = []
    if (root / "applications/overlays/local/evaluation").exists():
        errors.append("Keep local evaluation settings in the prefect and evaluation-runner overlays")
    if (root / "kind/qdrant").exists():
        errors.append("Use official-charts/qdrant instead of kind/qdrant")
    for name in REQUIRED:
        if not (root / name).is_file():
            errors.append(f"Missing required GitOps file: {name}")
    for name in MOVED:
        if (root / name).exists():
            errors.append(f"Configuration belongs at the unified repository root, not inside GitOps: {name}")
    for path in (root / "applications/overlays").rglob("*.yaml"):
        if path.name in {"settings.yaml", "registry.yaml"}:
            errors.append(f"Test configuration belongs in scripts/smoke/config: {path.relative_to(root)}")
    if (root / "bootstrap").exists():
        errors.append("Obsolete bootstrap directory. Use kind/local.yaml for cluster configuration.")
    if (root / "local").is_dir():
        errors.append("Obsolete top-level local directory. Keep kind configuration under kind.")
    documents = list(root.glob("*.md"))
    for name in ("docs", "argocd", "official-charts", "kind", "scripts/smoke/config", "applications/overlays/integration-test"):
        documents.extend((root / name).rglob("*.md"))
    for document in documents:
        # Do not inspect ignored legacy services, .env files, or network resources.
        for link in re.findall(r"\[[^\]]*\]\(([^\s)]+)\)", document.read_text(encoding="utf-8")):
            parsed = urlsplit(link.strip("<>"))
            if parsed.scheme or parsed.netloc or not parsed.path:
                continue
            target = (document.parent / unquote(parsed.path)).resolve()
            if not target.is_relative_to(repository_root) or not target.exists():
                errors.append(f"Broken or external local link in {document.relative_to(root)}: {link}")
    return errors


def main():
    index = subprocess.run(
        ["git", "ls-files", "--stage", "-z", "--", "."],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    errors = index_errors(entry for entry in index.split("\0") if entry)
    errors.extend(file_errors(ROOT, ROOT.parents[1]))
    if errors:
        raise SystemExit("\n".join(errors))
    print("PASS: nested GitOps boundary and unified-repository documentation links.")
    print("This boundary check does not validate Kubernetes resources or Argo CD runtime; run their separate checks.")


if __name__ == "__main__":
    main()
