"""Render the shared Helm stores for disposable kind clusters."""

import argparse
import subprocess
import sys
from pathlib import Path

import yaml

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from infrastructure.gitops.scripts.release.platform_release import DATA_CHARTS, ROOT

STORES = ("core-mysql", "catalog-mysql", "ops-mysql", "redis", "qdrant", "elasticsearch")


def disposable(elasticsearch=None, *, rabbitmq=False):
    return {"allowDisposableData": True, "rabbitmq": rabbitmq, "elasticsearch": elasticsearch}


def _store(name, helm, elasticsearch):
    if name == "qdrant":
        # The official EKS chart uses a different StatefulSet and claim layout.
        command = ["kubectl", "kustomize", str(ROOT / "infrastructure/gitops/applications/overlays/integration-test/qdrant")]
    else:
        chart = ROOT / DATA_CHARTS[name]
        command = [
            helm, "template", "smoke-" + name, str(chart), "-n", "govbiz-msa",
            "-f", str(chart / "environments/local" / name / "values.yaml"),
            "-f", str(chart / "environments/integration-test/values.yaml"),
        ]
        if name == "elasticsearch" and elasticsearch is not None:
            command += ["--set-literal", "smoke.image=" + elasticsearch]
    return [row for row in yaml.safe_load_all(subprocess.check_output(command, timeout=30)) if row]


def render_data(values, helm="helm", *, only=None):
    """Only render explicitly requested disposable stores. Never attach a retained claim."""
    if values.get("allowDisposableData") is not True or set(values) - {"allowDisposableData", "rabbitmq", "elasticsearch"}:
        raise ValueError("Disposable stores require explicit opt-in and no existing PVCs")
    if type(values.get("rabbitmq")) is not bool:
        raise ValueError("Expected a boolean RabbitMQ flag")
    names = STORES + (("rabbitmq",) if values["rabbitmq"] else ())
    if only is not None and not set(only) <= set(names):
        raise ValueError("Requested an unknown or disabled store")
    resources = []
    for name in names:
        if only is not None and name not in only:
            continue
        rows = _store(name, helm, values.get("elasticsearch"))
        if len(rows) != 2 or {(r["kind"], r["metadata"]["name"]) for r in rows} != {("Service", name), ("StatefulSet", name)}:
            raise ValueError(f"Unexpected resources for {name}")
        spec = next(r["spec"] for r in rows if r["kind"] == "StatefulSet")
        expected = [{"metadata": {"name": "data"}, "spec": {
            "accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "1Gi"}},
        }}]
        if (spec.get("volumeClaimTemplates") != expected or spec["template"]["spec"].get("volumes")
                or spec.get("persistentVolumeClaimRetentionPolicy") != {"whenDeleted": "Retain", "whenScaled": "Retain"}):
            raise ValueError(f"Unexpected volume ownership or retention policy for {name}")
        resources.extend(rows)
    return resources


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.parse_args()
    data = disposable()
    print(yaml.safe_dump_all(render_data(data), sort_keys=False))
