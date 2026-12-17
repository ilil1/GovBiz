"""Chart locations shared by Helm renderers and Argo CD source validation."""

PREFIX = "infrastructure/gitops/"
HTTP_CHART = PREFIX + "charts/govbiz-service"
OPS_CHART = PREFIX + "charts/govbiz-ops"
SERVICE_CHARTS = (HTTP_CHART, OPS_CHART)
EVALUATION_CHARTS = {
    "prefect": PREFIX + "charts/govbiz-evaluation",
    "evaluation-runner": PREFIX + "charts/govbiz-evaluation-runner",
}


def service_chart(service):
    if service == "ops-service":
        return OPS_CHART
    if service in ("core-service", "catalog-service", "ai-service", "web"):
        return HTTP_CHART
    raise ValueError("Unknown service for Helm rendering")


def service_chart_dir(gitops, service):
    """The local tools also operate on standalone copies of the GitOps directory."""
    return gitops / service_chart(service).removeprefix(PREFIX)
