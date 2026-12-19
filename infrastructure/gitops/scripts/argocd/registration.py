"""Prepare Argo CD registration units and check new installations without changing the cluster."""

import argparse
import json
import re
import subprocess
import sys
import tarfile
from pathlib import Path

import yaml

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from infrastructure.gitops.scripts.helm import official_charts as official
from repository import from_origin

ROOT = Path(__file__).resolve().parents[4]
ARGO = ROOT / "infrastructure/gitops/argocd"


def git_source(project, app, expected_repo):
    spec = app["spec"]
    sources = spec["sources"] if "sources" in spec else [spec["source"]]
    git = [source for source in sources if source["repoURL"] == expected_repo]
    if len(git) != 1 or expected_repo not in project["spec"]["sourceRepos"]:
        raise ValueError("Git origin differs from the fixed Argo CD repository")
    return git[0]


def argo_units(environment, expected_repo, *, revision=None):
    """Read the committed registration bundle. Never rewrite repository URLs."""
    if environment not in {"eks", "local", "local-evaluation"}:
        raise ValueError("Unknown Argo CD environment")
    if environment == "local-evaluation":
        if not re.fullmatch("[0-9a-f]{40}", revision or ""):
            raise ValueError("A pinned Git commit is required")
    elif revision is not None:
        raise ValueError("Unexpected revision override")

    projects = {}
    for path in (ARGO / "projects" / environment).glob("**/*.yaml"):
        if path.stem in projects:
            raise ValueError("Duplicate Argo project: " + path.stem)
        projects[path.stem] = path
    units = {}
    for path in sorted((ARGO / "applications" / environment).glob("**/*.yaml")):
        # AWS node groups, Pod Identity and the initial probe must be ready first.
        if path == ARGO / "applications/eks/platform/cluster-autoscaler/govbiz-cluster-autoscaler.yaml":
            continue
        name = path.stem
        project_name = "govbiz-evaluation" if environment == "local-evaluation" else name
        if name in units:
            raise ValueError("Duplicate Argo application: " + name)
        project = yaml.safe_load(projects[project_name].read_bytes())
        app = yaml.safe_load(path.read_bytes())
        for row, kind, expected in ((project, "AppProject", project_name), (app, "Application", name)):
            if (row["kind"] != kind or row["metadata"]["name"] != expected
                    or row["metadata"]["namespace"] != "argocd"):
                raise ValueError("Unexpected registration identity: " + name)
        if app["spec"]["project"] != project_name:
            raise ValueError("Unexpected Argo project: " + name)
        source = git_source(project, app, expected_repo)
        if revision is not None:
            if source["targetRevision"] != "REQUIRED_GIT_SHA":
                raise ValueError("Missing evaluation Git SHA placeholder")
            source["targetRevision"] = revision
        units[name] = project, app
    return units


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


def fresh_install(repo, rows, profile, preview, *, environment="eks", secret_names=frozenset()):
    name = OFFICIAL_APPS[profile]
    project, app = preview
    if (identity(project) != ("argocd", "AppProject", name)
            or identity(app) != ("argocd", "Application", name)
            or app["spec"]["project"] != name
            or "FailOnSharedResource=true" not in app["spec"]["syncPolicy"]["syncOptions"]):
        raise ValueError("Unexpected platform registration or shared resource policy")
    git_source(project, app, repo)
    chart, ref = app["spec"]["sources"]
    if ((chart["chart"], chart["repoURL"]) != official.CHARTS[profile]
            or ref["targetRevision"] != official.branch(profile, environment, chart["targetRevision"])
            or chart["helm"]["valueFiles"] != ["$values/" + official.values_path(profile, environment)]):
        raise ValueError("Unexpected chart or values source")
    namespace = app["spec"]["destination"]["namespace"]
    if not any(row["kind"] == "Namespace" and row["metadata"]["name"] == namespace
               and not row["metadata"].get("deletionTimestamp") for row in rows):
        raise official.ChartMismatch(f"{profile}: missing namespace inventory")
    inventory = index_inventory(row for row in rows if row["kind"] != "Namespace")
    for kind in ("Application", "AppProject"):
        if ("argocd", kind, name) in inventory:
            raise official.ChartMismatch(f"{profile}: existing Argo {kind}")
    official.check_inventory(profile, namespace, inventory, secret_names, environment)
    return project, app


def main():
    from infrastructure.gitops.scripts.release.platform_release import verify_baseline

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True, nargs="+")
    parser.add_argument("--revision", required=True, help="Full SHA for the new installation")
    parser.add_argument("--environment", choices=("eks", "local"), default="eks")
    parser.add_argument("--profile", required=True, choices=sorted(OFFICIAL_APPS), action="append")
    parser.add_argument("--fresh", action="store_true", required=True, help="Confirm a new installation")
    parser.add_argument("--secret-names", type=Path, help="Langfuse only, output of kubectl get secrets -o name")
    parser.add_argument("--context", required=True, help="kubectl context for server-side dry-run")
    parser.add_argument("--print-path", action="store_true", required=True, help="Print the checked directory for kubectl create -k")
    args = parser.parse_args()
    if len(args.profile) != 1:
        parser.error("Provide exactly one --profile")
    if not re.fullmatch("[0-9a-f]{40}", args.revision):
        parser.error("Provide a full Git commit")
    profile = args.profile[0]
    if bool(args.secret_names) != (profile == "langfuse"):
        parser.error("--secret-names is required only for Langfuse")
    try:
        if not args.context.strip():
            raise ValueError("Specify a kubectl context")
        rows = []
        for path in args.inventory:
            data = json.loads(path.read_bytes())
            rows.extend(data["items"] if data.get("kind", "").endswith("List") else [data])
        repo = from_origin(ROOT).require_personal_publish().url
        names = set()
        if args.secret_names:
            for line in args.secret_names.read_text().splitlines():
                if not re.fullmatch(r"secret/[a-z0-9.-]+", line):
                    raise ValueError("Supply only Secret resource names")
                names.add(line.split("/")[1])
        directory = ARGO / "applications" / args.environment / "platform" / profile
        preview = subprocess.check_output([
            "kubectl", "--context", args.context, "-n", "argocd", "create",
            "--dry-run=server", "-k", str(directory), "-o", "yaml",
        ])
        docs = fresh_install(repo, rows, profile, yaml.safe_load_all(preview),
                             environment=args.environment, secret_names=names)
        verify_baseline(ROOT, args.revision, args.environment, docs)
        print(directory)
    except official.ChartMismatch as error:
        raise SystemExit(f"신규 설치 차단 · {error} · 변경 파일을 생성하지 않았습니다.") from None
    except (ValueError, TypeError, KeyError, AttributeError, OSError, subprocess.SubprocessError, tarfile.TarError, yaml.YAMLError) as error:
        raise SystemExit(f"Platform inventory or configuration rejected ({type(error).__name__}); no sync requested.") from None


if __name__ == "__main__":
    main()
