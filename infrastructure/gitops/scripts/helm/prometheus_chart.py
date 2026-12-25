"""Render the pinned Prometheus sources only for CI and disposable kind drills."""
import hashlib
from pathlib import Path
import subprocess

import yaml

CHART = Path(__file__).resolve().parents[2] / "official-charts/prometheus"


def render():
    lock = yaml.safe_load((CHART / "chart.lock.yaml").read_text())
    archive = CHART / f"prometheus-{lock['version']}.tgz"
    if hashlib.sha256(archive.read_bytes()).hexdigest() != lock["sha256"]:
        raise ValueError("Prometheus chart checksum mismatch")
    config = CHART / "eks"
    helm = subprocess.check_output(["helm", "template", "govbiz-prometheus", archive,
                                    "-n", "govbiz-observability", "--skip-tests", "-f", config / "values.yaml"])
    extra = subprocess.check_output(["kubectl", "kustomize", config])
    rows = [*yaml.safe_load_all(helm), *yaml.safe_load_all(extra)]
    return sorted(rows, key=lambda row: int(row["metadata"].get("annotations", {}).get(
        "argocd.argoproj.io/sync-wave", "0")))
