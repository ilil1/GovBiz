"""Prepare Argo CD resources for new installations without changing the cluster."""

import argparse
import json
import os
import re
import subprocess
import tarfile
from pathlib import Path

import yaml
import sys

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from infrastructure.gitops.argocd.scripts import manifests as argo_yaml
from infrastructure.gitops.scripts.helm import official_charts as official
from infrastructure.gitops.scripts.release.platform_release import verify_baseline
from repository import from_origin

ROOT = Path(__file__).resolve().parents[4]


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


def fresh_install(repo, rows, profile, *, environment="eks", secret_names=frozenset()):
    name = OFFICIAL_APPS[profile]
    project, app = argo_yaml.platform_unit(environment, name, repo)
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True, nargs="+")
    parser.add_argument("--revision", required=True, help="Full SHA for the new installation")
    parser.add_argument("--environment", choices=("eks", "local"), default="eks")
    parser.add_argument("--profile", required=True, choices=sorted(OFFICIAL_APPS), action="append")
    parser.add_argument("--fresh", action="store_true", required=True, help="Confirm a new installation")
    parser.add_argument("--secret-names", type=Path, help="Langfuse only, output of kubectl get secrets -o name")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if len(args.profile) != 1:
        parser.error("Provide exactly one --profile")
    if not re.fullmatch("[0-9a-f]{40}", args.revision):
        parser.error("Provide a full Git commit")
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
        docs = fresh_install(repo, rows, profile,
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
        raise SystemExit(f"Platform inventory or configuration rejected ({type(error).__name__}); no sync requested.") from None


if __name__ == "__main__":
    main()
