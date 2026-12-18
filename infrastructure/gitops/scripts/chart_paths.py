"""Chart locations shared by Helm renderers and Argo CD source validation."""

PREFIX = "infrastructure/gitops/"
HTTP_CHART = PREFIX + "bootstrap/govbiz-service"
OPS_CHART = PREFIX + "bootstrap/govbiz-ops"
SERVICE_CHARTS = (HTTP_CHART, OPS_CHART)
EVALUATION_CHARTS = {
    "prefect": PREFIX + "bootstrap/govbiz-evaluation",
    "evaluation-runner": PREFIX + "bootstrap/govbiz-evaluation-runner",
}


def previous_path(path):
    """Paths stored in releases pinned before the GitOps directory split."""
    return path.replace("/bootstrap/", "/bootstrap-charts/").replace(
        "/local/environments/", "/environments/"
    )


def previous_layout(files):
    return previous_path(HTTP_CHART) + "/Chart.yaml" in files


def fork_file(files, name):
    path = PREFIX + "local/environments/fork/" + name
    return files[previous_path(path) if previous_layout(files) else path]


def installed_evaluation_chart(component, path):
    """Read pinned installations from before the move without publishing old paths."""
    current = EVALUATION_CHARTS[component]
    return path in (
        current,
        previous_path(current),
        current.replace("/bootstrap/", "/charts/"),
    )


def service_chart(service):
    if service == "ops-service":
        return OPS_CHART
    if service in ("core-service", "catalog-service", "ai-service", "web"):
        return HTTP_CHART
    raise ValueError("Unknown service for Helm rendering")


def service_chart_dir(gitops, service):
    """The local tools also operate on standalone copies of the GitOps directory."""
    return gitops / service_chart(service).removeprefix(PREFIX)
