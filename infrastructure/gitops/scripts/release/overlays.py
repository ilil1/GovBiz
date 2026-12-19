"""Kustomize patches for a pinned Git source and its offline preview."""

import json
import shutil
import tempfile
from pathlib import Path

import yaml


def declared_containers(source, name):
    matches = [
        patch
        for patch in source["kustomize"]["patches"]
        if patch["target"] == {"kind": "Deployment", "name": name}
    ]
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous Deployment patch")
    containers = [
        item["value"]
        for item in json.loads(matches[0]["patch"])
        if item.get("op") == "add" and item.get("path") == "/spec/template/spec/containers"
    ]
    if len(containers) != 1:
        raise ValueError("Missing or ambiguous container settings")
    return containers[0]


def patches(rows):
    result = []
    for row in rows:
        spec = row["spec"]
        kind = row["kind"]
        if kind == "Service":
            continue
        if kind == "NetworkPolicy":
            changes = {"/spec/egress": spec["egress"]}
        else:
            template = spec["template"]
            pod = template["spec"]
            changes = {
                "/spec/template/spec/" + key: pod[key]
                for key in (
                    "containers",
                    "initContainers",
                    "nodeSelector",
                    "volumes",
                    "imagePullSecrets",
                )
                if key in pod
            }
            if kind == "Job":
                changes["/spec/template/metadata/labels"] = template["metadata"]["labels"]
        operations = [{"op": "add", "path": k, "value": v} for k, v in changes.items()]
        result.append(
            {
                "target": {"kind": kind, "name": row["metadata"]["name"]},
                "patch": json.dumps(operations, sort_keys=True, separators=(",", ":")),
            }
        )
    return result


def evaluation_settings(name, rows):
    replicas = next(r["spec"]["replicas"] for r in rows if r["kind"] == "Deployment")
    return {"patches": patches(rows), "replicas": [{"name": name, "count": replicas}]}


def kustomization(resource, rows):
    return {
        "apiVersion": "kustomize.config.k8s.io/v1beta1",
        "kind": "Kustomization",
        "resources": [resource],
        "patches": patches(rows),
    }


def verify_overlay(base, rows, settings=None, *, checkout=None):
    from infrastructure.gitops.scripts.release.app_manifests import build

    with tempfile.TemporaryDirectory(dir=checkout) as tmp:
        path = Path(tmp)
        if checkout is None:
            resource = "base"
            shutil.copytree(base, path / resource)
        else:
            # Keep relative references from the pinned overlay to its sibling bases.
            resource = "../" + base.relative_to(checkout).as_posix()
        (path / "kustomization.yaml").write_text(
            yaml.safe_dump(kustomization(resource, rows) | (settings or {}))
        )
        rendered = build(path)
    if sorted(rendered, key=lambda r: r["kind"]) != sorted(rows, key=lambda r: r["kind"]):
        raise ValueError("Kustomize overlay differs from the verified resources")
