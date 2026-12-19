"""Shared Argo CD registration paths, Git source and cluster inventory checks."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
ARGO = ROOT / "infrastructure/gitops/argocd"


def git_source(project, app, expected_repo):
    spec = app["spec"]
    sources = spec["sources"] if "sources" in spec else [spec["source"]]
    git = [source for source in sources if source["repoURL"] == expected_repo]
    if len(git) != 1 or expected_repo not in project["spec"]["sourceRepos"]:
        raise ValueError("Git origin differs from the fixed Argo CD repository")
    return git[0]


def identity(row):
    return row["metadata"]["namespace"], row["kind"], row["metadata"]["name"]


OFFICIAL_APPS = {
    "qdrant": "govbiz-data-qdrant",
    "prefect": "govbiz-evaluation-prefect",
    "langfuse": "govbiz-observability",
}


def index_inventory(rows):
    inventory = {}
    for row in rows:
        if row["kind"] == "Secret":
            raise ValueError("Do not export Secrets")
        key = identity(row)
        if key in inventory:
            raise ValueError("Duplicate cluster object")
        inventory[key] = row
    return inventory
