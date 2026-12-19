"""Tracked paths for the current GitOps layout."""

PREFIX = "infrastructure/gitops/"
SERVICE_BASES = tuple(
    PREFIX + "applications/base/" + name
    for name in ("core-service", "catalog-service", "ai-service", "ops-service")
)
RUNNER_BASE = PREFIX + "applications/base/evaluation-runner"
EVALUATION_OVERLAYS = {
    "evaluation-runner": PREFIX + "applications/overlays/local/evaluation-runner"
}
PREFECT_DIR = PREFIX + "official-charts/prefect"
PREFECT_PROFILE = PREFECT_DIR + "/local/evaluation"
EVALUATION_INPUTS = (RUNNER_BASE, *EVALUATION_OVERLAYS.values(), PREFECT_DIR)


def evaluation_source_matches(name, path):
    return name == "evaluation-runner" and path in (EVALUATION_OVERLAYS[name], RUNNER_BASE)


def publication_file(files, name):
    return files[PREFIX + "published/" + name]
