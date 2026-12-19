"""Tracked paths for the current GitOps layout."""

PREFIX = "infrastructure/gitops/"
SERVICE_BASES = tuple(
    PREFIX + "applications/base/" + name
    for name in ("core-service", "catalog-service", "ai-service", "ops-service")
)
RUNNER_BASE = PREFIX + "applications/base/evaluation-runner"
EVALUATION_OVERLAYS = {
    name: PREFIX + "applications/overlays/local/" + name for name in ("prefect", "evaluation-runner")
}
EVALUATION_INPUTS = (RUNNER_BASE, *EVALUATION_OVERLAYS.values(), PREFIX + "official-charts/prefect")


def evaluation_source_matches(name, path):
    return path == EVALUATION_OVERLAYS[name] or (name == "evaluation-runner" and path == RUNNER_BASE)


def publication_file(files, name):
    return files[PREFIX + "published/" + name]
