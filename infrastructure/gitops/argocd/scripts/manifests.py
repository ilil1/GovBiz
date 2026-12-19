"""Read reviewed Argo CD resources. Substitute only the selected Git origin and runtime pins."""

import re
from pathlib import Path

import yaml

from infrastructure.gitops.scripts.release.promote_image import UniqueLoader

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://github.com/ilil1/GovBiz.git"
SERVER = "https://kubernetes.default.svc"


def _read(directory, environment, name, kind):
    if environment not in {"eks", "local", "local-evaluation", "common"} or not re.fullmatch(
        r"govbiz-[a-z0-9-]+", name
    ):
        raise ValueError("Unknown Argo CD deployment unit")
    path = ROOT / directory / environment / (name + ".yaml")
    row = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueLoader)
    if (row["apiVersion"] != "argoproj.io/v1alpha1" or row["kind"] != kind
            or row["metadata"] != {"name": name, "namespace": "argocd"}):
        raise ValueError(f"Unexpected Argo CD identity in {path}")
    return row


def project(environment, name, repo):
    if environment in ("eks", "local") and (ROOT / "projects/common" / (name + ".yaml")).is_file():
        if (ROOT / "projects" / environment / (name + ".yaml")).exists():
            raise ValueError("Duplicate common and environment AppProject: " + name)
        environment = "common"
    row = _read("projects", environment, name, "AppProject")
    spec = row["spec"]
    repos = spec["sourceRepos"]
    if (repos.count(ORIGIN) != 1 or spec["clusterResourceWhitelist"] != []
            or any(d["server"] != SERVER or d["namespace"] not in
                   {"govbiz-msa", "govbiz-evaluation", "govbiz-observability"} for d in spec["destinations"])):
        raise ValueError("Unexpected Argo CD project scope")
    repos[repos.index(ORIGIN)] = repo
    return row


def application(environment, name, project_row, repo, *, revision=None):
    row = _read("applications", environment, name, "Application")
    spec = row["spec"]
    scope = project_row["spec"]
    if (spec["project"] != project_row["metadata"]["name"] or spec["destination"] not in scope["destinations"]
            or ("source" in spec) == ("sources" in spec)):
        raise ValueError("Application does not match the declared project")
    sources = spec["sources"] if "sources" in spec else [spec["source"]]
    git, = [s for s in sources if s["repoURL"] == ORIGIN]
    git["repoURL"] = repo
    if any(s["repoURL"] not in scope["sourceRepos"] for s in sources):
        raise ValueError("Application repositories differ from its project")
    if git["targetRevision"] == "REQUIRED_GIT_SHA":
        if not re.fullmatch("[0-9a-f]{40}", revision or ""):
            raise ValueError("A pinned Git commit is required")
        git["targetRevision"] = revision
    elif revision is not None:
        raise ValueError("Unexpected revision override")
    return row


def platform_unit(environment, name, repo):
    """Each platform Application has its own same-named AppProject."""
    scope = project(environment, name, repo)
    return scope, application(environment, name, scope, repo)
