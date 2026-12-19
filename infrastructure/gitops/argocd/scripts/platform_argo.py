"""Prepare Argo CD resources for new installations without changing the cluster."""

import argparse
import json
import os
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path

import yaml
import sys

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from infrastructure.gitops.argocd.scripts import manifests as argo_yaml
from infrastructure.gitops.scripts.release.publication_inputs import HELM_VERSION, tracked_files, write_files
from infrastructure.gitops.scripts.helm import official_charts as official
from infrastructure.gitops.scripts.release.platform_release import (
    DATA_CHARTS as DATA_CHARTS,
    DATA_PATHS, GATEWAY, chart_profiles, validate_data_source, tracking, verify_baseline,
)
from infrastructure.gitops.scripts.release.app_manifests import build
from repository import from_origin

ROOT = Path(__file__).resolve().parents[4]


def identity(row):
    return row["metadata"]["namespace"], row["kind"], row["metadata"]["name"]


def check_scope(project, namespace, rows):
    scope = project["spec"]
    allowed = scope["namespaceResourceWhitelist"]
    rendered = {(row["apiVersion"].rpartition("/")[0], row["kind"]) for row in rows}
    expected = [{"group": group, "kind": kind} for group, kind in sorted(rendered)]
    if (sorted(allowed, key=lambda rule: (rule["group"], rule["kind"])) != expected
            or scope["destinations"] != [{"server": argo_yaml.SERVER, "namespace": namespace}]
            or any(row["metadata"].get("namespace", namespace) != namespace for row in rows)):
        raise ValueError("Rendered resources differ from AppProject scope")


def data_unit(repo, profile, environment):
    project, app = argo_yaml.platform_unit(environment, "govbiz-data-" + profile, repo)
    validate_data_source(app["spec"]["source"], profile, environment)
    return project, app


def official_unit(files, profile, environment, repo, name):
    project, app = argo_yaml.platform_unit(environment, name, repo)
    official.validate_sources(files, profile, environment, name, app["spec"]["sources"])
    return project, app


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


def gateway_application(repo):
    project, app = argo_yaml.platform_unit("eks", "govbiz-api-gateway", repo)
    source = app["spec"]["source"]
    if (set(source) != {"repoURL", "tagPrefix", "targetRevision", "path", "kustomize"}
            or source["path"] != GATEWAY or source["kustomize"] != {}
            or any(source[key] != value for key, value in tracking("eks", "api-gateway").items())):
        raise ValueError("Unexpected Gateway overlay or release tracking")
    check_scope(project, "govbiz-msa", build(ROOT / source["path"]))
    return [project, app]


def render_data(checkout, source, namespace, helm="helm"):
    chart = checkout / source["path"]
    config = source["helm"]
    rendered = subprocess.check_output(
        [helm, "template", config["releaseName"], str(chart), "--namespace", namespace,
         "-f", str(chart / config["valueFiles"][0])],
        stderr=subprocess.PIPE, timeout=30,
    )
    return [row for row in yaml.safe_load_all(rendered) if row]


def fresh_install(root, repo, revision, rows, profile, *, environment="eks", helm="helm", secret_names=frozenset()):
    if profile not in official.CHARTS or not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("Expected one official chart and a full Git commit")
    version = subprocess.check_output(
        [helm, "version", "--template", "{{.Version}}"], text=True, timeout=15
    ).strip()
    if version != HELM_VERSION:
        raise ValueError("Use the pinned Helm version")
    files = tracked_files(root, revision, (*DATA_PATHS, official.UPSTREAM))
    layout = chart_profiles(files)[profile]
    if layout.get("imageDigests"):
        raise ValueError("Manage chart images through environment values")
    namespace = layout["namespace"]
    if not any(row["kind"] == "Namespace" and row["metadata"]["name"] == namespace
               and not row["metadata"].get("deletionTimestamp") for row in rows):
        raise official.ChartMismatch(f"{profile}: missing namespace inventory")
    inventory = index_inventory(row for row in rows if row["kind"] != "Namespace")
    name = {"prefect": "govbiz-evaluation-prefect", "langfuse": "govbiz-observability",
            "qdrant": "govbiz-data-qdrant"}[profile]
    for kind in ("Application", "AppProject"):
        if ("argocd", kind, name) in inventory:
            raise official.ChartMismatch(f"{profile}: existing Argo {kind}")
    project, app = official_unit(files, profile, environment, repo, name)
    with tempfile.TemporaryDirectory(prefix="govbiz-platform-") as tmp:
        checkout = Path(tmp).resolve()
        write_files(checkout, files)
        documents = official.render(checkout, app["spec"]["sources"], namespace, helm)
    official.check_fresh(profile, namespace, documents, inventory, secret_names, environment)
    check_scope(project, namespace, documents)
    return project, app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True, nargs="+")
    parser.add_argument("--revision", required=True, help="Full SHA for the new installation")
    parser.add_argument("--environment", choices=("eks", "local"), default="eks")
    parser.add_argument("--profile", required=True, choices=sorted(official.CHARTS), action="append")
    parser.add_argument("--fresh", action="store_true", required=True, help="Confirm a new installation")
    parser.add_argument("--secret-names", type=Path, help="Langfuse only, output of kubectl get secrets -o name")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--helm", default="helm")
    args = parser.parse_args()
    if len(args.profile) != 1:
        parser.error("Provide exactly one --profile")
    profile = args.profile[0]
    if bool(args.secret_names) != (profile == "langfuse"):
        parser.error("--secret-names is required only for Langfuse")
    try:
        if args.output.resolve().is_relative_to(ROOT):
            raise ValueError("Keep the private Application file outside Git")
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
        docs = fresh_install(ROOT, repo, args.revision, rows, profile, helm=args.helm,
                             environment=args.environment, secret_names=names)
        verify_baseline(ROOT, args.revision, args.environment, docs)
        payload = yaml.safe_dump_all(docs, sort_keys=False)
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
        print(f"Prepared {len(docs) // 2} private Argo Applications; nothing applied.")
    except official.ChartMismatch as error:
        raise SystemExit(f"신규 설치 차단 · {error} · 변경 파일을 생성하지 않았습니다.") from None
    except (ValueError, TypeError, KeyError, AttributeError, OSError, subprocess.SubprocessError, tarfile.TarError, yaml.YAMLError) as error:
        raise SystemExit(f"Platform inventory or render rejected ({type(error).__name__}); no sync requested.") from None


if __name__ == "__main__":
    main()
