"""Render only the locked upstream packages for disposable integration clusters."""

import subprocess
from pathlib import Path

import yaml

from infrastructure.gitops.scripts.argocd import official_charts

ROOT = Path(__file__).resolve().parents[2]


def _render(product, namespace, helm):
    directory = ROOT / "official-charts" / product
    files = {
        path.relative_to(ROOT.parents[1]).as_posix(): path.read_bytes()
        for path in (directory / "chart.lock.yaml", *directory.glob("*.tgz"))
    }
    lock, _ = official_charts.package(files, product)
    archive = directory / f"{lock['name']}-{lock['version']}.tgz"
    output = subprocess.check_output([
        helm, "template", product, str(archive), "--namespace", namespace,
        "--skip-tests", "-f", str(directory / "integration-test/values.yaml"),
    ], timeout=45)
    rows = [row for row in yaml.safe_load_all(output) if row]
    for row in rows:
        if row["metadata"].setdefault("namespace", namespace) != namespace:
            raise ValueError("Unexpected integration namespace")
    return rows


def qdrant(helm="helm"):
    rows = _render("qdrant", "govbiz-msa", helm)
    expected = {("ServiceAccount", "qdrant"), ("ConfigMap", "qdrant"), ("Service", "qdrant"),
                ("Service", "qdrant-headless"), ("StatefulSet", "qdrant")}
    if len(rows) != len(expected) or {(r["kind"], r["metadata"]["name"]) for r in rows} != expected:
        raise ValueError("Unexpected Qdrant chart resources")
    spec = next(r["spec"] for r in rows if r["kind"] == "StatefulSet")
    pod = spec["template"]["spec"]
    claim, = spec["volumeClaimTemplates"]
    if (spec["replicas"] != 1 or claim["spec"]["resources"]["requests"]["storage"] != "1Gi"
            or any("persistentVolumeClaim" in volume for volume in pod.get("volumes", []))):
        raise ValueError("Qdrant requires one disposable volume")
    pod["automountServiceAccountToken"] = False
    return rows


def prefect(value, namespace, helm="helm"):
    """Keep the restored SQLite claim and read-only database check in the owned test namespace."""
    rows = _render("prefect", namespace, helm)
    if sorted(row["kind"] for row in rows) != ["Deployment", "Service"]:
        raise ValueError("Unexpected Prefect chart resources")
    deploy, service = sorted(rows, key=lambda row: row["kind"])
    pod = deploy["spec"]["template"]["spec"]
    container, = pod["containers"]
    volume, = [v for v in pod["volumes"] if "persistentVolumeClaim" in v]
    env = {entry["name"]: entry.get("value") for entry in container["env"]}
    if (volume["persistentVolumeClaim"] != {"claimName": "prefect"}
            or env.get("PREFECT_SERVER_DATABASE_CONNECTION_URL") != "sqlite+aiosqlite:////data/prefect.db"
            or env.get("PREFECT_API_DATABASE_MIGRATE_ON_START") != "false"
            or env.get("PREFECT_SERVER_SERVICES_SCHEDULER_ENABLED") != "false"
            or value["storage"]["existingClaim"] != "prefect"
            or container["image"] != value["image"] or container["imagePullPolicy"] != "Never"):
        raise ValueError("Unexpected Prefect storage or image in isolated evaluation")
    pod["nodeSelector"] = {"kubernetes.io/hostname": value["storage"]["node"]}
    base = ROOT / "applications/base/prefect-sqlite"
    policy = yaml.safe_load((base / "networkpolicy.yaml").read_text())
    policy["metadata"]["namespace"] = namespace
    fixture = yaml.safe_load((base / "deployment.yaml").read_text())["spec"]["template"]["spec"]
    init, = fixture["initContainers"]
    init.update(image=container["image"], imagePullPolicy="Never")
    init["volumeMounts"] = [{"mountPath": "/data", "name": volume["name"]},
                            {"mountPath": "/tmp", "name": "scratch", "subPath": "tmp"}]
    pod["initContainers"] = [init]
    pod["terminationGracePeriodSeconds"] = fixture["terminationGracePeriodSeconds"]
    return [policy, service, deploy]
