"""Personal kind: one official Helm source and one pinned Git values/policy source."""
import json
import re
import subprocess
from pathlib import Path

import yaml

from infrastructure.gitops.scripts.argocd.official_charts import CHARTS, package
from infrastructure.gitops.scripts.release.chart_paths import PREFECT_DIR, PREFECT_PROFILE

ROOT = Path(__file__).resolve().parents[4]
VALUES = PREFECT_PROFILE + "/values.yaml"
EXISTING = PREFECT_PROFILE + "/existing-pvc.yaml"
POLICY = PREFECT_PROFILE + "/networkpolicy.yaml"
VALUE_FILES = ["$values/" + VALUES, "$values/" + EXISTING]
CHART, REPO = CHARTS["prefect"]


def locked_chart(root):
    directory = root / PREFECT_DIR
    files = {p.relative_to(root).as_posix(): p.read_bytes()
             for p in (directory / "chart.lock.yaml", *directory.glob("*.tgz"))}
    lock, _ = package(files, "prefect")
    return lock


def git_source(repo, sha):
    return {"repoURL": repo, "targetRevision": sha, "ref": "values", "path": PREFECT_PROFILE,
            "directory": {"include": "networkpolicy.yaml"}}


def image_name(image):
    return image["repository"] + ":" + image["prefectTag"]


def overrides(value, root=ROOT):
    storage = value["storage"]
    server = {
        "replicaCount": value.get("replicas", 0),
        "nodeSelector": {"kubernetes.io/hostname": storage["node"]},
        "extraVolumes": [{"name": "data", "persistentVolumeClaim": {
            "claimName": storage["existingClaim"], "readOnly": False}}],
    }
    if value.get("liveEvaluation"):
        server["env"] = yaml.safe_load((root / EXISTING).read_text())["server"]["env"]
        for item in server["env"]:
            if item["name"] == "PREFECT_SERVER_SERVICES_SCHEDULER_ENABLED":
                item["value"] = "true"
    if "resources" in value:
        server["resources"] = value["resources"]
    repository, tag = value["image"].split(":", 1)
    image = {"repository": repository, "prefectTag": tag}
    if value.get("allowLocalImages"):
        image["pullPolicy"] = "Never"
    if value.get("imagePullSecrets"):
        image["pullSecrets"] = value["imagePullSecrets"]
    return {"server": server, "global": {"prefect": {"image": image}}}


def sources(repo, sha, value, root=ROOT):
    lock = locked_chart(root)
    return [
        {"repoURL": REPO, "chart": CHART, "targetRevision": lock["version"],
         "helm": {"releaseName": "prefect", "skipTests": True,
                  "valueFiles": VALUE_FILES.copy(), "valuesObject": overrides(value, root)}},
        git_source(repo, sha),
    ]


def inspect_sources(spec, repo):
    """Validate source identities before reading status or backing up the stopped writer."""
    if spec.get("source") or len(spec.get("sources") or []) != 2:
        raise ValueError("Expected both Prefect sources")
    chart, git = spec["sources"]
    sha = git.get("targetRevision", "")
    helm = chart.get("helm", {})
    if (not re.fullmatch("[a-f0-9]{40}", sha)
            or git != git_source(repo, sha)
            or chart != {"repoURL": REPO, "chart": CHART, "targetRevision": locked_chart(ROOT)["version"], "helm": helm}
            or set(helm) != {"releaseName", "skipTests", "valueFiles", "valuesObject"}
            or helm["releaseName"] != "prefect" or helm["skipTests"] is not True
            or helm["valueFiles"] != VALUE_FILES):
        raise ValueError("Unexpected Prefect chart or Git source")
    return sha, helm["valuesObject"]


def render(value, namespace, root=ROOT, helm="helm"):
    lock = locked_chart(root)
    archive = root / PREFECT_DIR / (CHART + "-" + lock["version"] + ".tgz")
    output = subprocess.check_output([
        helm, "template", "prefect", str(archive), "--namespace", namespace, "--skip-tests",
        "-f", str(root / VALUES), "-f", str(root / EXISTING), "-f", "-",
    ], input=json.dumps(overrides(value, root)).encode(), timeout=45)
    rows = [r for r in yaml.safe_load_all(output) if r]
    if sorted(r["kind"] for r in rows) != ["Deployment", "Service"]:
        raise ValueError("Prefect must not create a new PVC or extra workload")
    deploy, service = sorted(rows, key=lambda r: r["kind"])
    policy = yaml.safe_load((root / POLICY).read_text())
    if policy["kind"] != "NetworkPolicy" or policy["metadata"]["namespace"] != "govbiz-evaluation":
        raise ValueError("Expected the dedicated Prefect NetworkPolicy")
    policy["metadata"]["namespace"] = namespace
    spec = deploy["spec"]
    pod = spec["template"]["spec"]
    container, = pod["containers"]
    init, = pod["initContainers"]
    data, = [v for v in pod["volumes"] if "persistentVolumeClaim" in v]
    env = {item["name"]: item.get("value") for item in container["env"]}
    labels = spec["template"]["metadata"]["labels"]
    if (any(r["metadata"]["name"] != "prefect" or r["metadata"]["namespace"] != namespace
            for r in (policy, service, deploy))
            or spec["replicas"] != value.get("replicas", 0) or spec["strategy"] != {"type": "Recreate"}
            or data != {"name": "data", "persistentVolumeClaim": {
                "claimName": value["storage"]["existingClaim"], "readOnly": False}}
            or any(not any(m["mountPath"] == "/data" and m["name"] == "data" and not m.get("readOnly")
                           for m in c["volumeMounts"]) or c["image"] != value["image"] for c in (init, container))
            or policy["spec"]["podSelector"]["matchLabels"] != {"app.kubernetes.io/name": "prefect"}
            or not policy["spec"]["podSelector"]["matchLabels"].items() <= labels.items()
            or not service["spec"]["selector"].items() <= labels.items()
            or len(env) != len(container["env"])
            or env.get("PREFECT_SERVER_DATABASE_CONNECTION_URL") != "sqlite+aiosqlite:////data/prefect.db"
            or env.get("PREFECT_API_DATABASE_MIGRATE_ON_START") != "false"
            or env.get("PREFECT_SERVER_SERVICES_SCHEDULER_ENABLED") != str(value.get("liveEvaluation", False)).lower()):
        raise ValueError("Unexpected Prefect SQLite, network or startup settings")
    port, = service["spec"]["ports"]
    if port.get("nodePort") is None:
        port.pop("nodePort", None)
    return [policy, service, deploy]
