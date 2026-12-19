"""Render only the locked upstream packages for disposable integration clusters."""

from pathlib import Path

import yaml

from infrastructure.gitops.scripts.argocd import official_charts

ROOT = Path(__file__).resolve().parents[2]


def prefect(value, namespace, helm="helm"):
    """Initialize a fresh SQLite database only for the dedicated evaluation test."""
    rows = official_charts.render_kind("prefect", namespace, "integration-test", helm)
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
    policy = yaml.safe_load((ROOT / "official-charts/prefect/local/networkpolicy.yaml").read_text())
    policy["metadata"]["namespace"] = namespace
    if namespace.startswith("govbiz-evaluation-test-"):
        # Empty, dedicated claim. The restored DB path below remains migration-free.
        for entry in container["env"]:
            if entry["name"] in ("PREFECT_API_DATABASE_MIGRATE_ON_START", "PREFECT_API_BLOCKS_REGISTER_ON_START"):
                entry["value"] = "true"
        container["imagePullPolicy"] = "IfNotPresent"
        return [policy, service, deploy]
    fixture = yaml.safe_load((ROOT / "official-charts/prefect/local/existing-pvc.yaml").read_text())["server"]
    init, = fixture["extraInitContainers"]
    init.update(image=container["image"], imagePullPolicy="Never")
    init["volumeMounts"] = [{"mountPath": "/data", "name": volume["name"]},
                            {"mountPath": "/tmp", "name": "scratch", "subPath": "tmp"}]
    pod["initContainers"] = [init]
    pod["terminationGracePeriodSeconds"] = fixture["terminationGracePeriodSeconds"]
    return [policy, service, deploy]
