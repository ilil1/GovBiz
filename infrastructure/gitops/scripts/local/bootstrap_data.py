"""Render the shared Helm stores for disposable kind clusters."""

import argparse
import subprocess
import sys
from pathlib import Path

import yaml

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from infrastructure.gitops.scripts.release.platform_release import DATA_CHARTS, ROOT

LOCAL = ROOT / "infrastructure/gitops/bootstrap/smoke"
STORES = ("core-mysql", "catalog-mysql", "ops-mysql", "redis", "qdrant", "elasticsearch")


def disposable(elasticsearch=None, *, rabbitmq=False):
    values = yaml.safe_load((LOCAL / "data.yaml").read_text())
    values["allowDisposableData"] = True
    values["rabbitmq"]["enabled"] = rabbitmq
    if elasticsearch is not None:
        values["stores"]["elasticsearch"]["image"] = elasticsearch
    return values


def _store(name, helm):
    if name == "qdrant":
        # The upstream StatefulSet creates a different claim and cannot adopt this PVC.
        return list(yaml.safe_load_all((LOCAL / "qdrant.yaml").read_text()))
    chart = ROOT / DATA_CHARTS[name]
    values = chart / "environments/local" / name / "values.yaml"
    output = subprocess.check_output(
        [helm, "template", name, str(chart), "-n", "govbiz-msa", "-f", str(values)], timeout=30
    )
    return [r for r in yaml.safe_load_all(output) if r]


def render_data(values, helm="helm", *, only=None):
    """Only create disposable volumes. Existing claims are managed by Helm."""
    if values.get("allowDisposableData") is not True or values.get("existingClaims", {}) != {}:
        raise ValueError("Disposable stores require explicit opt-in and no existing PVCs")
    broker = values.get("rabbitmq", {})
    enabled = broker.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError("Expected a boolean RabbitMQ flag")
    names = STORES + (("rabbitmq",) if enabled else ())
    if only is not None and not set(only) <= set(names):
        raise ValueError("Requested an unknown or disabled store")
    resources = []
    for name in names:
        mysql = name.endswith("-mysql")
        if mysql:
            config = {"image": values.get("mysqlImage")}
        elif name == "rabbitmq":
            config = broker
        else:
            config = values.get("stores", {}).get(name, {})
        image = config.get("image")
        policy = config.get("pullPolicy", "IfNotPresent")
        if not isinstance(image, str) or not image:
            raise ValueError(f"Missing image for {name}")
        if only is not None and name not in only:
            continue
        rows = _store(name, helm)
        if len(rows) != 2 or {(r["kind"], r["metadata"]["name"]) for r in rows} != {("Service", name), ("StatefulSet", name)}:
            raise ValueError(f"Unexpected resources for {name}")
        spec = next(r["spec"] for r in rows if r["kind"] == "StatefulSet")
        pod = spec["template"]["spec"]
        if spec.get("volumeClaimTemplates") or spec["persistentVolumeClaimRetentionPolicy"] != {
            "whenDeleted": "Retain", "whenScaled": "Retain"
        }:
            raise ValueError("Unexpected volume ownership or retention policy")
        if name != "qdrant" and pod.get("volumes") != [
            {"name": "data", "persistentVolumeClaim": {"claimName": name}}
        ]:
            raise ValueError(f"Review changed local chart volume bindings for {name}")
        container, = pod["containers"]
        container.update(image=image, imagePullPolicy=policy)
        if mysql or name == "rabbitmq":
            container.pop("imagePullPolicy", None)
        if mysql:
            db = values.get("databases", {}).get(name.removesuffix("-mysql"), {})
            for item in container["env"]:
                key = {"MYSQL_DATABASE": "database", "MYSQL_USER": "user"}.get(item["name"])
                if key in db:
                    item["value"] = db[key]
        elif name == "rabbitmq" and "secretName" in broker:
            for item in container["env"]:
                if "valueFrom" in item and "secretKeyRef" in item["valueFrom"]:
                    item["valueFrom"]["secretKeyRef"]["name"] = broker["secretName"]
        elif name in values.get("stores", {}):
            if "env" in config:
                env = {v["name"]: v["value"] for v in container.get("env", [])}
                env.update(config["env"])
                container["env"] = [{"name": k, "value": str(v)} for k, v in sorted(env.items())]
            if "memory" in config:
                container["resources"]["limits"]["memory"] = config["memory"]
            if "directory" in config:
                container["volumeMounts"][0]["mountPath"] = config["directory"]
            if "args" in config:
                container["args"] = config["args"]
            if "uid" in config:
                pod["securityContext"].update(dict.fromkeys(("runAsUser", "runAsGroup", "fsGroup"), config["uid"]))
            if "port" in config:
                service = next(r for r in rows if r["kind"] == "Service")
                service["spec"]["ports"][0]["port"] = container["ports"][0]["containerPort"] = config["port"]
        pod.pop("volumes", None)
        spec["volumeClaimTemplates"] = [{"metadata": {"name": "data"}, "spec": {
            "accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "1Gi"}},
        }}]
        resources.extend(rows)
    return resources


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.parse_args()
    data = disposable()
    print(yaml.safe_dump_all(render_data(data), sort_keys=False))
