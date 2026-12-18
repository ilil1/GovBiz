"""Prepare independent auto-sync Applications for existing stores, services and Gateway.

Check an offline inventory against a reviewed Git tree. No cluster mutations or Secret exports.
"""

import argparse
import copy
import json
import os
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path

import yaml

from app_manifests import build, synced_version
from deployment_candidate import HELM_VERSION, tracked_files, write_files
from local_release import runtime_environment
import official_charts as official
from platform_release import (
    DATA_CHARTS, DATA_PATHS, GATEWAY, LEGACY_CHART, chart_profiles, data_source, tracking, verify_baseline,
)
from repository import from_origin

ROOT = Path(__file__).resolve().parents[3]
SERVER = "https://kubernetes.default.svc"
VERSIONS = {
    "HorizontalPodAutoscaler": "autoscaling/v2", "Ingress": "networking.k8s.io/v1",
    "StatefulSet": "apps/v1", "Deployment": "apps/v1", "Service": "v1",
    "NetworkPolicy": "networking.k8s.io/v1", "ConfigMap": "v1",
    "PersistentVolumeClaim": "v1", "Secret": "v1", "ServiceAccount": "v1",
}
ARGO = "argoproj.io/v1alpha1"


def identity(row):
    return row["metadata"]["namespace"], row["kind"], row["metadata"]["name"]


def installed_annotations(row, app_name):
    metadata = row["metadata"]
    if metadata.get("deletionTimestamp") or metadata.get("ownerReferences"):
        raise ValueError("Resource is deleting or controlled by another owner")
    annotations = dict(metadata.get("annotations", {}))
    owner = annotations.pop("argocd.argoproj.io/tracking-id", "")
    if owner and not owner.startswith(app_name + ":"):
        raise ValueError("Another Argo Application already tracks this resource")
    if any(
        key.startswith("meta.helm.sh/")
        or (key.startswith("argocd.argoproj.io/") and key != "argocd.argoproj.io/sync-wave")
        for key in annotations
    ):
        raise ValueError("Review existing Helm ownership or Argo overrides before adoption")
    for key in ("kubectl.kubernetes.io/last-applied-configuration", "deployment.kubernetes.io/revision"):
        annotations.pop(key, None)
    return annotations


def clean(row, app_name):
    metadata = row["metadata"]
    annotations = installed_annotations(row, app_name)
    result = {"apiVersion": row["apiVersion"], "kind": row["kind"],
              "metadata": {"name": metadata["name"], "namespace": metadata["namespace"]}}
    if metadata.get("labels"):
        result["metadata"]["labels"] = metadata["labels"]
    if annotations:
        result["metadata"]["annotations"] = annotations
    if row["kind"] == "ConfigMap":
        if row.get("binaryData") or set(row["data"]) != {"memory.xml"}:
            raise ValueError("Only the existing ClickHouse memory configuration is supported")
        result["data"] = row["data"]
        if "immutable" in row:
            raise ValueError("Review immutable ConfigMap ownership")
    else:
        result["spec"] = row["spec"]
    return result


def validate_workload(row, inventory, used):
    namespace, kind, name = identity(row)
    spec = row["spec"]
    if spec.get("volumeClaimTemplates") or spec["replicas"] not in (0, 1):
        raise ValueError("A retained platform requires explicit existing claims and single writers")
    if any(value != "Retain" for value in spec.get("persistentVolumeClaimRetentionPolicy", {}).values()):
        raise ValueError("PVC retention must be Retain")
    pod = spec["template"]["spec"]
    for container in pod["containers"] + pod.get("initContainers", []):
        runtime_environment(container.get("env", []), ())
        if not re.fullmatch(r"[^\s@]+@sha256:[0-9a-f]{64}", container["image"]):
            raise ValueError("Pin the installed platform images by digest before adoption")
    if any("hostPath" in vol for vol in pod.get("volumes", [])):
        raise ValueError("Host-bound storage cannot be adopted")
    volumes = [vol for vol in pod.get("volumes", []) if "persistentVolumeClaim" in vol]
    needs_claim = kind == "StatefulSet" or name == "prefect"
    if len(volumes) != int(needs_claim):
        raise ValueError("Expected the installed data volume")
    if not volumes:
        return None
    volume = volumes[0]
    claim = volume["persistentVolumeClaim"]["claimName"]
    if not any(m["name"] == volume["name"] for c in pod["containers"] for m in c.get("volumeMounts", [])):
        raise ValueError("Data volume is not mounted")
    pvc = inventory.get((namespace, "PersistentVolumeClaim", claim))
    if (not pvc or pvc["metadata"].get("deletionTimestamp") or pvc.get("status", {}).get("phase") != "Bound"
            or not pvc.get("spec", {}).get("volumeName")):
        raise ValueError("Existing PVC must be present and Bound")
    for (ns, other_kind, other_name), other in inventory.items():
        if (ns != namespace or other_kind not in ("StatefulSet", "Deployment")
                or (other_kind, other_name) == (kind, name)):
            continue
        volumes = other["spec"]["template"]["spec"].get("volumes", [])
        if any(v.get("persistentVolumeClaim", {}).get("claimName") == claim for v in volumes):
            raise ValueError("Another installed workload uses the data PVC")
    volume_name = pvc["spec"]["volumeName"]
    if volume_name in used:
        raise ValueError("Storage volume already assigned to a different workload")
    used.add(volume_name)
    return claim


def profile_values(profile, layout, app_name, inventory, used):
    values = {"profile": profile, "resources": {}, "existingClaims": {}}
    wanted = {}
    for kind, names in layout["resources"].items():
        for name in names:
            key = layout["namespace"], kind, name
            if key not in inventory or inventory[key]["apiVersion"] != VERSIONS[kind]:
                raise ValueError("Missing or incompatible platform resource " + "/".join(key))
            obj = clean(inventory[key], app_name)
            wanted[key] = obj
            if kind in ("StatefulSet", "Deployment"):
                claim = validate_workload(obj, inventory, used)
                if claim:
                    values["existingClaims"][name] = claim
            data = {k: v for k, v in obj["metadata"].items() if k in ("annotations", "labels")}
            field = "data" if kind == "ConfigMap" else "spec"
            data[field] = copy.deepcopy(obj[field])
            values["resources"].setdefault(kind, {})[name] = data
    return values, wanted


def project_and_application(name, namespace, source, kinds):
    multiple = isinstance(source, list)
    repos = [item["repoURL"] for item in source] if multiple else [source["repoURL"]]
    destination = {"server": SERVER, "namespace": namespace}
    metadata = {"name": name, "namespace": "argocd"}
    project = {
        "apiVersion": ARGO, "kind": "AppProject", "metadata": dict(metadata),
        "spec": {
            "sourceRepos": repos, "destinations": [dict(destination)],
            "clusterResourceWhitelist": [],
            "namespaceResourceWhitelist": [
                {"group": VERSIONS[kind].partition("/")[0] if "/" in VERSIONS[kind] else "", "kind": kind}
                for kind in sorted(kinds)
            ],
        },
    }
    app = {
        "apiVersion": ARGO, "kind": "Application", "metadata": dict(metadata),
        "spec": {
            "project": name, ("sources" if multiple else "source"): source, "destination": destination,
            "syncPolicy": {
                "automated": {"enabled": True, "prune": False, "selfHeal": False},
                "syncOptions": ["FailOnSharedResource=true"], "retry": {"limit": 0},
            },
        },
    }
    return project, app


def index_inventory(rows):
    inventory = {}
    for row in rows:
        if row["kind"] == "Secret":
            raise ValueError("Do not export Secrets")
        key = identity(row)
        if key in inventory:
            raise ValueError("Duplicate cluster object")
        inventory[key] = row
    return inventory


def matches_declared_fields(desired, installed):
    """Check every Kustomize field, allowing API defaults such as the allocated clusterIP."""
    if isinstance(desired, dict):
        return isinstance(installed, dict) and all(
            key in installed and matches_declared_fields(value, installed[key]) for key, value in desired.items()
        )
    if isinstance(desired, list):
        return isinstance(installed, list) and len(desired) == len(installed) and all(
            matches_declared_fields(value, actual) for value, actual in zip(desired, installed, strict=True)
        )
    return desired == installed


def gateway_plan(root, repo, revision, rows):
    """Adopt the existing ingress only. Refuse to create a new load balancer."""
    name, namespace = "govbiz-api-gateway", "govbiz-msa"
    kinds = {"Deployment", "Service", "Ingress", "ConfigMap", "HorizontalPodAutoscaler", "NetworkPolicy"}
    inventory = index_inventory(rows)
    with tempfile.TemporaryDirectory(prefix="govbiz-gateway-") as tmp:
        checkout = Path(tmp).resolve()
        write_files(checkout, tracked_files(root, revision, (GATEWAY,)))
        desired = build(checkout / GATEWAY)
    if len(desired) != len(kinds) or {r["kind"] for r in desired} != kinds:
        raise ValueError("Unexpected gateway resources")
    for row in desired:
        ns, kind, resource = identity(row)
        installed = inventory.get((ns, kind, resource))
        if (ns != namespace or not installed or installed["apiVersion"] != VERSIONS[kind]
                or (kind != "ConfigMap" and resource != "api-gateway")):
            raise ValueError("The gateway must already be installed")
        annotations = installed_annotations(installed, name)
        if kind == "Ingress" and any(
                annotations.get(key) != value for key, value in row["metadata"]["annotations"].items()):
            raise ValueError("Review installed ingress settings")
        if kind == "ConfigMap" and installed.get("data") != row["data"]:
            raise ValueError("Review installed gateway configuration")
        if kind != "ConfigMap" and not matches_declared_fields(row["spec"], installed["spec"]):
            raise ValueError("Review installed Gateway settings before enabling automatic sync")
        if kind == "Deployment":
            current = installed["spec"]["template"]["spec"]
            pod = row["spec"]["template"]["spec"]
            if (current.get("initContainers")
                    or current.get("nodeSelector") != pod.get("nodeSelector")
                    or current["containers"][0].get("env") != pod["containers"][0]["env"]
                    or current["containers"][0].get("envFrom")
                    or any("persistentVolumeClaim" in vol for vol in current["volumes"])):
                raise ValueError("Review installed gateway runtime")
    return gateway_application(repo, kinds)


def gateway_application(repo, kinds):
    name, namespace = "govbiz-api-gateway", "govbiz-msa"
    source = {"repoURL": repo, **tracking("eks", "api-gateway"), "path": GATEWAY, "kustomize": {}}
    project, app = project_and_application(name, namespace, source, kinds)
    app["spec"]["ignoreDifferences"] = [{
        "group": "apps", "kind": "Deployment", "namespace": namespace,
        "name": "api-gateway", "jsonPointers": ["/spec/replicas"],
    }]
    app["spec"]["syncPolicy"]["syncOptions"].append("RespectIgnoreDifferences=true")
    return [project, app]


def render_data(checkout, source, namespace, helm="helm"):
    chart = checkout / source["path"]
    config = source["helm"]
    rendered = subprocess.check_output(
        [helm, "template", config["releaseName"], str(chart), "--namespace", namespace,
         "-f", str(chart / config["valueFiles"][0]), "--set-string", "image=" + config["parameters"][0]["value"]],
        stderr=subprocess.PIPE, timeout=30,
    )
    return [row for row in yaml.safe_load_all(rendered) if row]


def plan(root, repo, revision, rows, helm="helm", selected=None, *, environment="eks", fresh=False, secret_names=frozenset()):
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("Use a reviewed full Git commit")
    version = subprocess.check_output(
        [helm, "version", "--template", "{{.Version}}"], text=True, timeout=15
    ).strip()
    if version != HELM_VERSION:
        raise ValueError("Use the pinned Helm version")
    if fresh and (not selected or len(selected) != 1 or selected[0] not in official.CHARTS):
        raise ValueError("Fresh installs require one upstream profile")
    namespaces = {row["metadata"]["name"] for row in rows if row["kind"] == "Namespace"
                  and not row["metadata"].get("deletionTimestamp")}
    inventory = index_inventory([row for row in rows if row["kind"] != "Namespace"] if fresh else rows)
    manifests = []
    blocked = []
    used = set()
    with tempfile.TemporaryDirectory(prefix="govbiz-platform-") as tmp:
        checkout = Path(tmp).resolve()
        upstream = official.UPSTREAM if not selected or official.CHARTS.keys() & set(selected) else official.UPSTREAM + "/profiles.yaml"
        files = tracked_files(root, revision, (*DATA_PATHS, upstream))
        write_files(checkout, files)
        profiles = chart_profiles(files)
        if selected and set(selected) - profiles.keys():
            raise ValueError("Unknown platform profile")
        for profile, layout in profiles.items():
            if selected and profile not in selected:
                continue
            namespace = layout["namespace"]
            if (not selected and profile == "rabbitmq"
                    and not any((namespace, kind, profile) in inventory for kind in ("StatefulSet", "Service"))):
                continue
            name = {"prefect": "govbiz-evaluation-prefect", "langfuse": "govbiz-observability"}.get(
                profile, "govbiz-data-" + profile
            )
            if not fresh:
                _, wanted = profile_values(profile, layout, name, inventory, used)
            if profile in official.CHARTS:
                if layout.get("imageDigests"):
                    raise ValueError("Manage chart images through environment values")
                sources = official.sources(files, profile, environment, repo, name)
                documents = official.render(checkout, sources, namespace, helm)
                if fresh:
                    if namespace not in namespaces:
                        raise official.ChartMismatch(f"{profile}: missing namespace inventory")
                    for kind in ("Application", "AppProject"):
                        if ("argocd", kind, name) in inventory:
                            raise official.ChartMismatch(f"{profile}: existing Argo {kind}")
                    official.check_fresh(profile, namespace, documents, inventory, secret_names, environment)
                    manifests.extend(project_and_application(name, namespace, sources, official.FRESH[profile]))
                    continue
                try:
                    official.check_installation(profile, namespace, documents, wanted)
                except official.ChartMismatch as error:
                    blocked.append(str(error))
                    continue
                manifests.extend(project_and_application(name, namespace, sources, layout["resources"]))
                continue
            pod = wanted[namespace, "StatefulSet", profile]["spec"]["template"]["spec"]
            source = data_source(repo, profile, environment, pod["containers"][0]["image"])
            documents = render_data(checkout, source, namespace, helm)
            actual = {identity(row): row for row in documents}
            if (len(documents) != len(wanted)
                    or any(key not in actual or json.dumps(obj, sort_keys=True) != json.dumps(actual[key], sort_keys=True)
                           for key, obj in wanted.items())):
                raise ValueError("Helm render changed an installed resource; no Application written")
            manifests.extend(project_and_application(name, namespace, source, layout["resources"]))
    if blocked:
        raise official.ChartMismatch("\n".join(blocked))
    return manifests


def migration_patch(current, desired, *, legacy_values=None):
    """Guard an in-place source switch with the reviewed inventory and resourceVersion."""
    version = synced_version(current)
    spec = current["spec"]
    source = dict(spec["source"])
    pinned = source.pop("targetRevision")
    sources = desired["spec"].get("sources")
    policy = spec.get("syncPolicy", {})
    automated = policy.get("automated")
    if (current.get("kind") != "Application" or current["metadata"].get("deletionTimestamp")
            or any(current["metadata"].get(k) != v for k, v in desired["metadata"].items())
            or spec.get("sources")
            or any(spec.get(k) != desired["spec"].get(k) for k in ("project", "destination", "ignoreDifferences"))
            or policy.get("syncOptions") != desired["spec"]["syncPolicy"]["syncOptions"]):
        raise ValueError("Existing Application does not match the reviewed destination and sync options")
    manual = (re.fullmatch("[0-9a-f]{40}", pinned) and pinned == current["status"]["sync"]["revision"]
              and (automated is None or (automated.get("enabled") is False and not any(automated.values()))))
    if sources:
        chart, ref = sources
        profile = legacy_values["profile"]
        environment = ref["targetRevision"].split("/")[2]
        tracking_fields = tracking(environment, profile)
        previous = {"repoURL": ref["repoURL"], "path": LEGACY_CHART,
                    "helm": {"releaseName": chart["helm"]["releaseName"], "valuesObject": legacy_values}}
        if source.get("path") == "release/official/" + profile:
            previous["path"] = source["path"]
            previous["helm"]["valueFiles"] = ["govbiz-values.yaml"]
            old = source["helm"]["valuesObject"]
            if (old["govbiz"]["profile"] != profile or old["govbiz"]["existingClaims"] != legacy_values["existingClaims"]):
                raise ValueError("Unexpected previous PVC bindings")
            previous["helm"]["valuesObject"] = old
        if not manual:
            previous["tagPrefix"] = tracking_fields["tagPrefix"]
            if (pinned != tracking_fields["targetRevision"] or not automated or not automated.get("enabled")
                    or automated.get("prune") or automated.get("selfHeal") or automated.get("allowEmpty")):
                raise ValueError("Review the existing automatic sync policy")
        if source != previous or policy.get("retry", {}).get("limit", 0) != 0:
            raise ValueError("Existing platform values differ from the reviewed installation")
        # A merge patch would keep stale Helm keys and interpret explicit nulls as deletions.
        return [
            {"op": "test", "path": "/metadata/resourceVersion", "value": version},
            {"op": "remove", "path": "/spec/source"},
            {"op": "add", "path": "/spec/sources", "value": sources},
            {"op": "add", "path": "/spec/syncPolicy/automated", "value": desired["spec"]["syncPolicy"]["automated"]},
        ]
    target = dict(desired["spec"]["source"])
    tracking_fields = {key: target.pop(key) for key in ("targetRevision", "tagPrefix")}
    if "helm" in target and "valuesObject" in source.get("helm", {}):
        profile = desired["metadata"]["name"].removeprefix("govbiz-data-")
        if not legacy_values or legacy_values["profile"] != profile or target["path"] != DATA_CHARTS[profile]:
            raise ValueError("Review the installed data profile")
        prefix = tracking_fields["tagPrefix"]
        if source["path"] == LEGACY_CHART:
            prefix = prefix.replace("govbiz-data-", "govbiz-platform-", 1)
            target["path"] = LEGACY_CHART
        target["helm"] = {"releaseName": target["helm"]["releaseName"], "valuesObject": legacy_values}
        if not manual:
            if (source.pop("tagPrefix", None) != prefix or pinned != tracking_fields["targetRevision"]
                    or automated != desired["spec"]["syncPolicy"]["automated"]
                    or policy.get("retry", {}).get("limit", 0) != 0):
                raise ValueError("Review the existing automatic sync policy")
        if source != target:
            raise ValueError("Existing platform values differ from the reviewed installation")
        return [
            {"op": "test", "path": "/metadata/resourceVersion", "value": version},
            {"op": "replace", "path": "/spec/source", "value": desired["spec"]["source"]},
            {"op": "add", "path": "/spec/syncPolicy/automated", "value": desired["spec"]["syncPolicy"]["automated"]},
        ]
    if not manual or source != target:
        raise ValueError("Existing Application differs from the reviewed manual configuration")
    return {
        "metadata": {"resourceVersion": version},
        "spec": {"source": tracking_fields, "syncPolicy": {"automated": {"enabled": True}}},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True, nargs="+")
    parser.add_argument("--revision", required=True, help="Full SHA for the offline preservation check")
    parser.add_argument("--environment", choices=("eks", "local"), default="eks")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--gateway", action="store_true", help="Prepare only the existing EKS Kustomize gateway")
    mode.add_argument("--profile", action="append", help="Repeat for specific installed components")
    parser.add_argument("--current-application", type=Path,
                        help="Export of one existing Application. Write a guarded patch only")
    parser.add_argument("--fresh", action="store_true", help="Prepare one new upstream install without adoption")
    parser.add_argument("--secret-names", type=Path, help="Langfuse only, output of kubectl get secrets -o name")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--helm", default="helm")
    args = parser.parse_args()
    if args.fresh and (args.current_application or args.gateway or len(args.profile or []) != 1
                       or args.profile[0] not in official.CHARTS):
        parser.error("--fresh requires one official --profile and cannot migrate an Application")
    if bool(args.secret_names) != (args.fresh and args.profile == ["langfuse"]):
        parser.error("--secret-names is required only for a fresh Langfuse install")
    if args.gateway and args.environment != "eks":
        parser.error("The API gateway only belongs to EKS")
    try:
        if args.output.resolve().is_relative_to(ROOT):
            raise ValueError("Keep the private Application file outside Git")
        rows = []
        for path in args.inventory:
            data = json.loads(path.read_bytes())
            rows.extend(data["items"] if data.get("kind", "").endswith("List") else [data])
        repo = from_origin(ROOT).require_personal_publish().url
        if args.gateway:
            docs = gateway_plan(ROOT, repo, args.revision, rows)
        else:
            names = set()
            if args.secret_names:
                for line in args.secret_names.read_text().splitlines():
                    if not re.fullmatch(r"secret/[a-z0-9.-]+", line):
                        raise ValueError("Supply only Secret resource names")
                    names.add(line.split("/")[1])
            docs = plan(ROOT, repo, args.revision, rows, args.helm, args.profile,
                        environment=args.environment, fresh=args.fresh, secret_names=names)
        verify_baseline(ROOT, args.revision, args.environment, docs)
        if args.current_application:
            if len(docs) != 2:
                raise ValueError("Migrate one Application at a time")
            current = json.loads(args.current_application.read_bytes())
            desired = docs[1]
            legacy = None
            path = None
            if "sources" in desired["spec"]:
                profile = desired["spec"]["sources"][1]["targetRevision"].split("/")[3]
                path = official.UPSTREAM + "/profiles.yaml"
            elif "helm" in desired["spec"]["source"]:
                profile = desired["metadata"]["name"].removeprefix("govbiz-data-")
                path = DATA_CHARTS[profile] + "/profiles.yaml"
            if path:
                layout = yaml.safe_load(tracked_files(ROOT, args.revision, (path,))[path])[profile]
                legacy, _ = profile_values(profile, layout, desired["metadata"]["name"], index_inventory(rows), set())
            patch = migration_patch(current, desired, legacy_values=legacy)
            patch_type = "json" if isinstance(patch, list) else "merge"
            payload = json.dumps(patch, indent=2) + "\n"
        else:
            payload = yaml.safe_dump_all(docs, sort_keys=False)
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
        print(f"Prepared a private migration patch (--type={patch_type}); nothing applied." if args.current_application
              else f"Prepared {len(docs) // 2} private Argo Applications; nothing applied.")
    except official.ChartMismatch as error:
        raise SystemExit(f"전환 차단 · {error} · 변경 파일을 생성하지 않았습니다.") from None
    except (ValueError, TypeError, KeyError, AttributeError, OSError, subprocess.SubprocessError, tarfile.TarError, yaml.YAMLError) as error:
        raise SystemExit(f"Platform inventory or render rejected ({type(error).__name__}); no sync requested.") from None


if __name__ == "__main__":
    main()
