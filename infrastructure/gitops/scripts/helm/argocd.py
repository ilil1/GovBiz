"""Helm 4 inputs for kind installation and the EKS Terraform rendering comparison."""

import hashlib
import os
from pathlib import Path
import sys

import yaml

GITOPS = Path(__file__).resolve().parents[2]
ARGO_CHART = GITOPS / "official-charts/argo-cd"
HELM_PLUGINS = GITOPS / "scripts/helm/plugins"
ARGO_RENDERER = "govbiz-argocd"


def chart_args(environment):
    if environment not in ("local", "eks"):
        raise ValueError("Unknown Argo CD environment")
    lock = yaml.safe_load((ARGO_CHART / "chart.lock.yaml").read_text())
    archive = ARGO_CHART / f"argo-cd-{lock['version']}.tgz"
    if hashlib.sha256(archive.read_bytes()).hexdigest() != lock["sha256"]:
        raise ValueError("Unexpected Argo CD chart checksum")
    return ("argocd", str(archive), "--namespace", "govbiz-gitops",
            "--values", str(ARGO_CHART / "common.yaml"),
            "--values", str(ARGO_CHART / environment / "values.yaml"),
            "--post-renderer", ARGO_RENDERER,
            "--post-renderer-args", str(HELM_PLUGINS / ARGO_RENDERER / "render.py"))


def helm_env():
    # Scope the post-renderer to this Helm invocation and reuse bootstrap's PyYAML interpreter.
    env = {k: v for k, v in os.environ.items() if not k.startswith("HELM_KUBE")}
    return {**env, "HELM_PLUGINS": str(HELM_PLUGINS), "HELM_DRIVER": "secret",
            "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]}
