"""Build Argo CD sources and check an unmodified, pinned upstream chart offline."""

import hashlib
import io
import json
import re
import subprocess
import tarfile
from pathlib import Path

import yaml

from infrastructure.gitops.scripts.release.chart_paths import PREFIX
from infrastructure.gitops.scripts.release.promote_image import UniqueLoader

UPSTREAM = PREFIX + "official-charts"
CHARTS = {
    "qdrant": ("qdrant", "https://qdrant.github.io/qdrant-helm"),
    "prefect": ("prefect-server", "https://prefecthq.github.io/prefect-helm"),
    "langfuse": ("langfuse", "https://langfuse.github.io/langfuse-k8s"),
}


def values_path(profile, environment):
    if environment not in ("eks", "local") or profile not in CHARTS:
        raise ValueError("Unsupported chart or environment")
    return f"{UPSTREAM}/{profile}/{environment}/values.yaml"


def inputs(files, profile, environment):
    directory = f"{UPSTREAM}/{profile}/"
    return {k: v for k, v in files.items() if k == values_path(profile, environment)
            or k == directory + "chart.lock.yaml" or (k.startswith(directory) and k.endswith(".tgz"))}


def package(files, profile):
    prefix = f"{UPSTREAM}/{profile}/"
    lock = yaml.load(files[prefix + "chart.lock.yaml"], Loader=UniqueLoader)
    name, repo = CHARTS[profile]
    version = lock["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or (lock["name"], lock["repository"]) != (name, repo):
        raise ValueError("Unexpected upstream chart coordinates")
    archive = f"{name}-{version}.tgz"
    url = {
        "qdrant": f"https://github.com/qdrant/qdrant-helm/releases/download/qdrant-{version}/",
        "prefect": repo + "/charts/",
        "langfuse": f"https://github.com/langfuse/langfuse-k8s/releases/download/langfuse-{version}/",
    }[profile] + archive
    payload = files[prefix + archive]
    if lock["url"] != url or hashlib.sha256(payload).hexdigest() != lock["sha256"]:
        raise ValueError("Official chart URL or digest mismatch")
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as chart:
        meta = yaml.load(chart.extractfile(name + "/Chart.yaml"), Loader=UniqueLoader)
    if any(str(meta[key]) != lock[key] for key in ("name", "version", "appVersion")):
        raise ValueError("Official Chart.yaml does not match the lock")
    return lock, payload


def branch(profile, environment, version):
    # An old Application must never consume values intended for another chart version.
    return f"deploy/values/{environment}/{profile}/{version}"


def sources(files, profile, environment, repo, name):
    lock, _ = package(files, profile)
    path = values_path(profile, environment)
    if not isinstance(yaml.load(files[path], Loader=UniqueLoader), dict):
        raise ValueError("Expected environment Helm values")
    return [
        {"repoURL": lock["repository"], "chart": lock["name"], "targetRevision": lock["version"],
         "helm": {"releaseName": name, "valueFiles": ["$values/" + path]}},
        {"repoURL": repo, "ref": "values", "targetRevision": branch(profile, environment, lock["version"])},
    ]


def render(checkout, sources, namespace, helm="helm"):
    chart, _ = sources
    path = chart["helm"]["valueFiles"][0].removeprefix("$values/")
    values = checkout / path
    archive = values.parent.parent / (chart["chart"] + "-" + chart["targetRevision"] + ".tgz")
    raw = subprocess.check_output(
        [helm, "template", chart["helm"]["releaseName"], str(archive), "--namespace", namespace,
         "--skip-tests", "--include-crds", "-f", str(values)], stderr=subprocess.PIPE, timeout=45,
    )
    return [obj for obj in yaml.load_all(raw, Loader=UniqueLoader) if obj]


LANGFUSE_STORES = ("postgres", "redis", "clickhouse", "minio")


LANGFUSE_STORAGE = {
    "NetworkPolicy": ["deny-all", "langfuse-web-ingress", "langfuse-app-egress",
                      *(name + "-ingress" for name in LANGFUSE_STORES)],
    "ConfigMap": ["clickhouse-memory"],
    "Service": list(LANGFUSE_STORES),
    "StatefulSet": list(LANGFUSE_STORES),
}


def validate_langfuse_storage(rows):
    expected = {(kind, name) for kind, names in LANGFUSE_STORAGE.items() for name in names}
    if (len(rows) != len(expected) or {(r["kind"], r["metadata"]["name"]) for r in rows} != expected
            or any(r["metadata"]["namespace"] != "govbiz-observability" for r in rows)):
        raise ChartMismatch("Unexpected Langfuse storage resources")
    for row in rows:
        wave = "-2" if row["kind"] == "StatefulSet" else "-3"
        if row["metadata"].get("annotations", {}).get("argocd.argoproj.io/sync-wave") != wave:
            raise ChartMismatch("Unexpected Langfuse storage wave")
        if row["kind"] != "StatefulSet":
            continue
        name, spec = row["metadata"]["name"], row["spec"]
        pod = spec["template"]["spec"]
        container, = pod["containers"]
        claims = [v["persistentVolumeClaim"]["claimName"] for v in pod["volumes"] if "persistentVolumeClaim" in v]
        refs = [v["valueFrom"]["secretKeyRef"] for v in container["env"] if "valueFrom" in v]
        if (not container.get("readinessProbe") or spec["replicas"] != 1 or spec.get("volumeClaimTemplates") or claims != [name]
                or pod["nodeSelector"] != {"govbiz.io/workload-pool": "observability"}
                or not re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", container["image"])
                or refs != [{"name": "langfuse-storage", "key": name.upper() + "_PASSWORD"}]):
            raise ChartMismatch("Unexpected Langfuse storage configuration for " + name)


class ChartMismatch(ValueError):
    """Only report resource identities and field names, never inventory values."""


def check_installation(profile, namespace, documents, wanted):
    seen = set()
    issues = []
    for obj in documents:
        kind, meta = obj["kind"], obj["metadata"]
        key = (meta.get("namespace", namespace), kind, meta["name"])
        label = f"{kind}/{meta['name']}"
        if key in seen:
            issues.append(label + " duplicate")
        seen.add(key)
        if key not in wanted or kind in ("Secret", "PersistentVolumeClaim", "PersistentVolume"):
            issues.append(label + " unexpected")
            continue
        expected = wanted[key]
        if "namespace" not in meta:
            obj = {**obj, "metadata": {**meta, "namespace": namespace}}
        if kind in ("StatefulSet", "Deployment"):
            spec = obj["spec"]
            if spec.get("volumeClaimTemplates"):
                issues.append(label + " volumeClaimTemplates")
            if spec.get("selector") != expected["spec"].get("selector"):
                issues.append(label + " selector")
            for field in ("volumes", "containers", "initContainers"):
                if spec["template"]["spec"].get(field) != expected["spec"]["template"]["spec"].get(field):
                    issues.append(label + " " + field)
        if json.dumps(obj, sort_keys=True) != json.dumps(expected, sort_keys=True):
            issues.append(label + " changed")
    issues.extend(f"{kind}/{name} missing" for _, kind, name in sorted(wanted.keys() - seen))
    if issues:
        raise ChartMismatch(profile + ": " + ", ".join(issues))


# The rendered resource set and the permitted namespaced kinds are deliberately small.
FRESH = {
    "qdrant": {"StatefulSet": ["qdrant"], "Service": ["qdrant", "qdrant-headless"],
               "ServiceAccount": ["qdrant"], "ConfigMap": ["qdrant"]},
    "prefect": {"Deployment": ["prefect"], "Service": ["prefect"],
                "PersistentVolumeClaim": ["prefect-sqlite"]},
    "langfuse": {"Deployment": ["langfuse-web", "langfuse-worker"], "Service": ["langfuse-web"],
                 "Secret": ["langfuse-app"]},
}


def fresh_resources(profile, environment):
    if profile != "langfuse" or environment != "eks":
        return FRESH[profile]
    return {**FRESH[profile], **LANGFUSE_STORAGE,
            "Service": [*LANGFUSE_STORES, "langfuse-web"], "Job": ["create-langfuse-bucket"]}


def check_langfuse_waves(objects, inventory, namespace):
    validate_langfuse_storage([objects[kind, name] for kind, names in LANGFUSE_STORAGE.items() for name in names])
    for name in LANGFUSE_STORES:
        claim = inventory.get((namespace, "PersistentVolumeClaim", name))
        if (not claim or claim["metadata"].get("deletionTimestamp")
                or claim.get("status", {}).get("phase") == "Lost"):
            raise ChartMismatch("langfuse: missing or unavailable PVC " + name)
    job = objects["Job", "create-langfuse-bucket"]
    annotations = job["metadata"].get("annotations", {})
    container, = job["spec"]["template"]["spec"]["containers"]
    if (annotations.get("argocd.argoproj.io/hook") != "Sync"
            or annotations.get("argocd.argoproj.io/sync-wave") != "-1"
            or annotations.get("argocd.argoproj.io/hook-delete-policy") != "BeforeHookCreation,HookSucceeded"
            or container["args"] != ["mb", "--ignore-existing", "local/langfuse"]
            or not re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", container["image"])):
        raise ChartMismatch("langfuse: unexpected bucket hook")
    for name in FRESH["langfuse"]["Deployment"]:
        meta = objects["Deployment", name]["metadata"]
        if meta.get("annotations", {}).get("argocd.argoproj.io/sync-wave", "0") != "0":
            raise ChartMismatch("langfuse: unexpected application wave")


def check_fresh(profile, namespace, documents, inventory, secret_names, environment):
    """Prepare a new install only. Never adopt an existing writer or claim implicitly."""
    expected = {(kind, name) for kind, names in fresh_resources(profile, environment).items() for name in names}
    objects = {(row["kind"], row["metadata"]["name"]): row for row in documents}
    if (set(objects) != expected or len(objects) != len(documents)
            or any(row["metadata"].get("namespace", namespace) != namespace for row in documents)):
        raise ChartMismatch(f"{profile}: unexpected upstream resource set")
    for (kind, name), row in objects.items():
        if (namespace, kind, name) in inventory:
            raise ChartMismatch(f"{profile}: {kind}/{name} already exists")
        if kind == "Secret" and (name in secret_names or row.get("data") or row.get("stringData")):
            raise ChartMismatch(f"{profile}: unexpected or existing chart Secret")
    if profile == "langfuse":
        if environment == "eks":
            check_langfuse_waves(objects, inventory, namespace)
            inventory = {(namespace, kind, name): obj for (kind, name), obj in objects.items()}
        for service, ports in {"postgres": {5432}, "redis": {6379}, "clickhouse": {8123, 9000},
                               "minio": {9000}}.items():
            svc = inventory.get((namespace, "Service", service), {})
            available = {p["port"] for p in svc.get("spec", {}).get("ports", [])}
            if not ports <= available or svc["metadata"].get("deletionTimestamp"):
                raise ChartMismatch(f"langfuse: missing backing service or port for {service}")
        if not {"langfuse-storage", "langfuse-runtime"} <= secret_names:
            raise ChartMismatch("langfuse: missing external Secret names")
        return
    if profile == "qdrant":
        spec = objects["StatefulSet", "qdrant"]["spec"]
        if spec.get("replicas") != 1 or len(spec.get("volumeClaimTemplates", [])) != 1:
            raise ChartMismatch("qdrant: expected a single new data volume")
        pvc = spec["volumeClaimTemplates"][0]
        generated = pvc["metadata"]["name"] + "-qdrant-0"
        if (namespace, "PersistentVolumeClaim", generated) in inventory:
            raise ChartMismatch("qdrant: generated data PVC already exists")
    else:
        pvc = objects["PersistentVolumeClaim", "prefect-sqlite"]
        spec = objects["Deployment", "prefect"]["spec"]
        if spec.get("replicas") != 1 or spec["strategy"]["type"] != "Recreate":
            raise ChartMismatch("prefect: expected a single SQLite writer")
    claims = [vol["persistentVolumeClaim"]["claimName"] for vol in spec["template"]["spec"].get("volumes", [])
              if "persistentVolumeClaim" in vol]
    if claims != (["prefect-sqlite"] if profile == "prefect" else []):
        raise ChartMismatch(f"{profile}: unexpected data claim")
    if (pvc["spec"].get("volumeName") or pvc["spec"].get("selector") or pvc["spec"].get("dataSource")
            or pvc["spec"].get("dataSourceRef")
            or (environment == "eks" and pvc["spec"].get("storageClassName") != "govbiz-ebs-gp3")):
        raise ChartMismatch(f"{profile}: expected dynamic provisioning")


def render_kind(product, namespace, environment, helm="helm"):
    """Use the same verified chart archive for personal and isolated kind clusters."""
    if environment not in ("local", "integration-test"):
        raise ValueError("Expected kind chart values")
    root = Path(__file__).resolve().parents[2]
    directory = root / "official-charts" / product
    files = {
        path.relative_to(root.parents[1]).as_posix(): path.read_bytes()
        for path in (directory / "chart.lock.yaml", *directory.glob("*.tgz"))
    }
    lock, _ = package(files, product)
    archive = directory / f"{lock['name']}-{lock['version']}.tgz"
    output = subprocess.check_output([
        helm, "template", product, str(archive), "--namespace", namespace,
        "--skip-tests", "-f", str(directory / environment / "values.yaml"),
    ], timeout=45)
    rows = [row for row in yaml.safe_load_all(output) if row]
    for row in rows:
        if row["metadata"].setdefault("namespace", namespace) != namespace:
            raise ValueError("Unexpected kind namespace")
    return rows


def kind_qdrant(environment, helm="helm"):
    rows = render_kind("qdrant", "govbiz-msa", environment, helm)
    check_fresh("qdrant", "govbiz-msa", rows, {}, set(), environment)
    spec = next(r["spec"] for r in rows if r["kind"] == "StatefulSet")
    claim, = spec["volumeClaimTemplates"]
    if claim["metadata"]["name"] != "qdrant-storage":
        raise ValueError("Unexpected Qdrant volume template")
    if environment == "integration-test" and claim["spec"]["resources"]["requests"]["storage"] != "1Gi":
        raise ValueError("Expected a disposable 1Gi volume")
    spec["template"]["spec"]["automountServiceAccountToken"] = False
    spec["persistentVolumeClaimRetentionPolicy"] = {"whenDeleted": "Retain", "whenScaled": "Retain"}
    return rows
