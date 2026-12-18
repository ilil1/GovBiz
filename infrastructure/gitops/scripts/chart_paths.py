"""Chart locations shared by Helm renderers and Argo CD source validation."""

PREFIX = "infrastructure/gitops/"
HTTP_CHART = PREFIX + "bootstrap-charts/govbiz-service"
OPS_CHART = PREFIX + "bootstrap-charts/govbiz-ops"
SERVICE_CHARTS = (HTTP_CHART, OPS_CHART)
EVALUATION_CHARTS = {
    "prefect": PREFIX + "bootstrap-charts/govbiz-evaluation",
    "evaluation-runner": PREFIX + "bootstrap-charts/govbiz-evaluation-runner",
}


def installed_evaluation_chart(component, path):
    """Read pinned installations from before the move without publishing old paths."""
    current = EVALUATION_CHARTS[component]
    return path in (current, current.replace("/bootstrap-charts/", "/charts/"))


def service_chart(service):
    if service == "ops-service":
        return OPS_CHART
    if service in ("core-service", "catalog-service", "ai-service", "web"):
        return HTTP_CHART
    raise ValueError("Unknown service for Helm rendering")


def service_chart_dir(gitops, service):
    """The local tools also operate on standalone copies of the GitOps directory."""
    return gitops / service_chart(service).removeprefix(PREFIX)
