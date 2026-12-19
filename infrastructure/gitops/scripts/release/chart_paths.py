"""Tracked paths for the current GitOps layout."""

PREFIX = "infrastructure/gitops/"
SERVICE_BASES = tuple(
    PREFIX + "applications/base/" + name
    for name in ("core-service", "catalog-service", "ai-service", "ops-service")
)
EVALUATION_BASES = {
    "prefect": PREFIX + "applications/base/prefect-sqlite",
    "evaluation-runner": PREFIX + "applications/base/evaluation-runner",
}


EVALUATION_OVERLAYS = {
    name: PREFIX + "applications/overlays/local/" + name for name in EVALUATION_BASES
}
EVALUATION_INPUTS = (*EVALUATION_BASES.values(), *EVALUATION_OVERLAYS.values())


def publication_file(files, name):
    return files[PREFIX + "published/" + name]
