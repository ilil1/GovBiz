"""Read the same EKS and local registration bundles as kubectl create -k."""
from copy import deepcopy
from functools import cache

from infrastructure.gitops.scripts.argocd.registration_checks import ARGO
from infrastructure.gitops.scripts.release.app_manifests import build


@cache
def _render(environment):
    projects, apps = {}, {}
    for row in build(ARGO / "applications" / environment):
        kind, meta = row["kind"], row["metadata"]
        name = meta["name"]
        group = {"AppProject": projects, "Application": apps}[kind]
        if meta["namespace"] != "govbiz-gitops" or name in group:
            raise ValueError("Unexpected registration identity: " + name)
        group[name] = row
    if projects.keys() != apps.keys() or any(app["spec"]["project"] != name for name, app in apps.items()):
        raise ValueError("Expected one matching AppProject per Application")
    return {name: (projects[name], app) for name, app in apps.items()}


def rendered_units(environment):
    # Some tests mutate sources and permissions to exercise rejection paths.
    return deepcopy(_render(environment))
