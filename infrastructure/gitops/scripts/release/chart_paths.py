"""Current Kustomize inputs and read-only recognition of pinned Helm installations."""

PREFIX = "infrastructure/gitops/"
HTTP_CHART = PREFIX + "bootstrap/charts/govbiz-service"
OPS_CHART = PREFIX + "bootstrap/charts/govbiz-ops"
SERVICE_BASES = tuple(
    PREFIX + "applications/base/" + name
    for name in ("core-service", "catalog-service", "ai-service", "ops-service")
)
EVALUATION_BASES = {
    "prefect": PREFIX + "bootstrap/environments/evaluation/prefect-restore",
    "evaluation-runner": PREFIX + "applications/base/evaluation-runner",
}


def fork_overlay(service):
    if PREFIX + "applications/base/" + service not in SERVICE_BASES:
        raise ValueError("Unknown fork service")
    return PREFIX + "applications/overlays/fork/" + service


def previous_path(path):
    """Read commits from before the GitOps directory split."""
    return path.replace("/bootstrap/charts/", "/bootstrap-charts/").replace(
        "/bootstrap/environments/", "/environments/"
    )


def split_path(path):
    """Resolve the former sibling bootstrap/ and local/ layout for pinned commits."""
    return (
        path.replace("/bootstrap/charts/", "/bootstrap/")
        .replace("/bootstrap/environments/", "/local/environments/")
        .replace("../../environments/", "../../local/environments/")
    )


def previous_layout(files):
    return next(
        (
            convert
            for convert in (split_path, previous_path)
            if convert(HTTP_CHART) + "/Chart.yaml" in files
        ),
        None,
    )


def fork_file(files, name):
    path = PREFIX + "bootstrap/environments/fork/" + name
    convert = previous_layout(files)
    return files[convert(path) if convert else path]


def installed_evaluation_chart(component, path):
    """Read pinned installations without publishing old paths."""
    current = (
        PREFIX + "bootstrap/charts/govbiz-" + ("evaluation" if component == "prefect" else component)
    )
    return path in (
        current,
        split_path(current),
        previous_path(current),
        current.replace("/bootstrap/charts/", "/charts/"),
    )


def service_chart(service):
    if service == "ops-service":
        return OPS_CHART
    if service in ("core-service", "catalog-service", "ai-service", "web"):
        return HTTP_CHART
    raise ValueError("Unknown service for Helm rendering")
