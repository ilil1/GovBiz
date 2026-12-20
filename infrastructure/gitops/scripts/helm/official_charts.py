"""Validate Argo CD sources and check an unmodified, pinned upstream chart offline."""

import hashlib
import io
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


# Published with platform values, registered separately after AWS setup.
EKS_CHARTS = {**CHARTS, "cluster-autoscaler": ("cluster-autoscaler", "https://kubernetes.github.io/autoscaler")}


def release_charts(environment):
    return EKS_CHARTS if environment == "eks" else CHARTS


def values_path(profile, environment):
    if environment not in ("eks", "local") or profile not in release_charts(environment):
        raise ValueError("Unsupported chart or environment")
    return f"{UPSTREAM}/{profile}/{environment}/values.yaml"


def pdb_chart(profile, environment):
    if environment == "eks" and profile in ("qdrant", "prefect"):
        return f"{UPSTREAM}/{profile}/eks/pdb"
    return None


def inputs(files, profile, environment):
    directory = f"{UPSTREAM}/{profile}/"
    pdb = pdb_chart(profile, environment)
    paths = {values_path(profile, environment)}
    if profile == "cluster-autoscaler" and environment == "eks":
        paths.update(directory + "eks/" + name for name in ("rbac.yaml", "kustomization.yaml"))
    return {k: v for k, v in files.items() if k in paths
            or (pdb and k.startswith(pdb + "/"))
            or k == directory + "chart.lock.yaml" or (k.startswith(directory) and k.endswith(".tgz"))}


def package(files, profile):
    prefix = f"{UPSTREAM}/{profile}/"
    lock = yaml.load(files[prefix + "chart.lock.yaml"], Loader=UniqueLoader)
    name, repo = EKS_CHARTS[profile]
    version = lock["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or (lock["name"], lock["repository"]) != (name, repo):
        raise ValueError("Unexpected upstream chart coordinates")
    archive = f"{name}-{version}.tgz"
    url = {
        "cluster-autoscaler": f"https://github.com/kubernetes/autoscaler/releases/download/cluster-autoscaler-chart-{version}/",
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


def render(checkout, sources, namespace, helm="helm"):
    chart, ref = sources
    path = chart["helm"]["valueFiles"][0].removeprefix("$values/")
    values = checkout / path
    archive = values.parent.parent / (chart["chart"] + "-" + chart["targetRevision"] + ".tgz")
    raw = subprocess.check_output(
        [helm, "template", chart["helm"]["releaseName"], str(archive), "--namespace", namespace,
         "--skip-tests", "--include-crds", "-f", str(values)], stderr=subprocess.PIPE, timeout=45,
    )
    rows = [obj for obj in yaml.load_all(raw, Loader=UniqueLoader) if obj]
    if ref.get("path"):
        expected = pdb_chart(values.parent.parent.name, values.parent.name)
        if ref["path"] != expected:
            raise ChartMismatch("Unexpected supplemental Helm chart")
        extra = subprocess.check_output(
            [helm, "template", chart["helm"]["releaseName"], str(checkout / expected),
             "--namespace", namespace, "--skip-tests"], stderr=subprocess.PIPE, timeout=45,
        )
        rows.extend(obj for obj in yaml.load_all(extra, Loader=UniqueLoader) if obj)
    return rows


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
    if pdb_chart(profile, environment):
        return {**FRESH[profile], "PodDisruptionBudget": [profile + "-singleton"]}
    if profile != "langfuse" or environment != "eks":
        return FRESH[profile]
    return {**FRESH[profile], **LANGFUSE_STORAGE,
            "Service": [*LANGFUSE_STORES, "langfuse-web"], "Job": ["create-langfuse-bucket"]}


def check_langfuse_waves(objects):
    validate_langfuse_storage([objects[kind, name] for kind, names in LANGFUSE_STORAGE.items() for name in names])
    job = objects["Job", "create-langfuse-bucket"]
    annotations = job["metadata"].get("annotations", {})
    spec = job["spec"]
    pod = spec["template"]["spec"]
    container, = pod["containers"]
    if (spec.get("activeDeadlineSeconds") != 300 or spec.get("backoffLimit") != 5
            or pod.get("restartPolicy") != "Never" or pod.get("initContainers")
            or pod.get("automountServiceAccountToken") is not False
            or any(container.get(key) for key in ("command", "lifecycle", "envFrom"))
            or container.get("env") != [
                {"name": "PASSWORD", "valueFrom": {"secretKeyRef": {"name": "langfuse-storage", "key": "MINIO_PASSWORD"}}},
                {"name": "MC_HOST_local", "value": "http://langfuse:$(PASSWORD)@minio:9000"},
            ]):
        raise ChartMismatch("langfuse: unsafe bucket retry configuration")
    if (annotations.get("argocd.argoproj.io/hook") != "Sync"
            or annotations.get("argocd.argoproj.io/sync-wave") != "-1"
            or annotations.get("argocd.argoproj.io/hook-delete-policy") != "BeforeHookCreation,HookSucceeded"
            or container["args"] != ["mb", "--ignore-existing", "local/langfuse"]
            or not re.fullmatch(r"cgr\.dev/chainguard/minio-client@sha256:[0-9a-f]{64}", container["image"])):
        raise ChartMismatch("langfuse: unexpected bucket hook")
    for name in FRESH["langfuse"]["Deployment"]:
        meta = objects["Deployment", name]["metadata"]
        if meta.get("annotations", {}).get("argocd.argoproj.io/sync-wave", "0") != "0":
            raise ChartMismatch("langfuse: unexpected application wave")


QDRANT_CLAIM = "qdrant-storage-qdrant-0"


def check_backing_services(inventory, namespace):
    for service, ports in {"postgres": {5432}, "redis": {6379}, "clickhouse": {8123, 9000},
                           "minio": {9000}}.items():
        svc = inventory.get((namespace, "Service", service), {})
        available = {p["port"] for p in svc.get("spec", {}).get("ports", [])}
        if not ports <= available or svc["metadata"].get("deletionTimestamp"):
            raise ChartMismatch(f"langfuse: missing backing service or port for {service}")


def check_inventory(profile, namespace, inventory, secret_names, environment):
    """Compare the CI-verified identities with the supplied installation inventory."""
    for kind, names in fresh_resources(profile, environment).items():
        for name in names:
            if (namespace, kind, name) in inventory:
                raise ChartMismatch(f"{profile}: {kind}/{name} already exists")
            if kind == "Secret" and name in secret_names:
                raise ChartMismatch(f"{profile}: existing chart Secret")
    if profile == "qdrant" and (namespace, "PersistentVolumeClaim", QDRANT_CLAIM) in inventory:
        raise ChartMismatch("qdrant: generated data PVC already exists")
    if profile != "langfuse":
        return
    if not {"langfuse-storage", "langfuse-runtime"} <= secret_names:
        raise ChartMismatch("langfuse: missing external Secret names")
    if environment == "local":
        check_backing_services(inventory, namespace)
        return
    for name in LANGFUSE_STORES:
        claim = inventory.get((namespace, "PersistentVolumeClaim", name))
        if (not claim or claim["metadata"].get("deletionTimestamp")
                or claim.get("status", {}).get("phase") == "Lost"):
            raise ChartMismatch("langfuse: missing or unavailable PVC " + name)


def check_budget(profile, budget, template):
    labels = {"app.kubernetes.io/name": profile}
    if (budget["apiVersion"] != "policy/v1" or budget["metadata"]["name"] != profile + "-singleton"
            or budget["spec"] != {"minAvailable": 1, "selector": {"matchLabels": labels}}
            or not labels.items() <= template["metadata"]["labels"].items()):
        raise ChartMismatch(f"{profile}: invalid EKS disruption budget")


def check_rendered(profile, namespace, documents, environment):
    expected = {(kind, name) for kind, names in fresh_resources(profile, environment).items() for name in names}
    objects = {(row["kind"], row["metadata"]["name"]): row for row in documents}
    if (set(objects) != expected or len(objects) != len(documents)
            or any(row["metadata"].get("namespace", namespace) != namespace for row in documents)):
        raise ChartMismatch(f"{profile}: unexpected upstream resource set")
    for (kind, _), row in objects.items():
        if kind == "Secret" and (row.get("data") or row.get("stringData")):
            raise ChartMismatch(f"{profile}: unexpected chart Secret contents")
    if profile == "langfuse":
        if environment == "eks":
            check_langfuse_waves(objects)
            check_backing_services({(namespace, *key): obj for key, obj in objects.items()}, namespace)
        return
    if profile == "qdrant":
        spec = objects["StatefulSet", "qdrant"]["spec"]
        if spec.get("replicas") != 1 or len(spec.get("volumeClaimTemplates", [])) != 1:
            raise ChartMismatch("qdrant: expected a single new data volume")
        pvc = spec["volumeClaimTemplates"][0]
        generated = pvc["metadata"]["name"] + "-qdrant-0"
        if generated != QDRANT_CLAIM:
            raise ChartMismatch("qdrant: unexpected generated PVC name")
    else:
        pvc = objects["PersistentVolumeClaim", "prefect-sqlite"]
        spec = objects["Deployment", "prefect"]["spec"]
        if spec.get("replicas") != 1 or spec["strategy"]["type"] != "Recreate":
            raise ChartMismatch("prefect: expected a single SQLite writer")
    if pdb_chart(profile, environment):
        check_budget(profile, objects["PodDisruptionBudget", profile + "-singleton"], spec["template"])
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
    check_rendered("qdrant", "govbiz-msa", rows, environment)
    spec = next(r["spec"] for r in rows if r["kind"] == "StatefulSet")
    claim, = spec["volumeClaimTemplates"]
    if environment == "integration-test" and claim["spec"]["resources"]["requests"]["storage"] != "1Gi":
        raise ValueError("Expected a disposable 1Gi volume")
    spec["template"]["spec"]["automountServiceAccountToken"] = False
    spec["persistentVolumeClaimRetentionPolicy"] = {"whenDeleted": "Retain", "whenScaled": "Retain"}
    return rows
