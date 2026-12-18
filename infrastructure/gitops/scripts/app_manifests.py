"""Build native Kustomize releases and constrain the private Argo CD overlay."""

import json
import re
import subprocess
import tempfile
from pathlib import Path

import yaml

from chart_paths import PREFIX
from check_evaluation import runner_egress
from check_msa import policy_errors
from deployment_candidate import write_files

APP_PATH = PREFIX + "applications"
RUNNER = "evaluation-runner"
OPS = "ops-service"
HOOKS = tuple(f"{OPS}-release-{phase}" for phase in ("prepare", "resume"))
POD = "/spec/template/spec/"
CLAIM = "volumes/0/persistentVolumeClaim/claimName"
API = "kustomize.config.k8s.io/v1beta1"


def build(path, kubectl="kubectl"):
    output = subprocess.check_output(
        [kubectl, "kustomize", str(path)], stderr=subprocess.PIPE, timeout=45
    )
    return [obj for obj in yaml.safe_load_all(output) if obj]


def check_runner(deployment, policy):
    """Keep the result writer and its private network separate from the Prefect server."""
    spec = deployment["spec"]
    pod = spec["template"]["spec"]
    container = pod["containers"][0]
    volumes = pod.get("volumes", [])
    mounts = [m for m in container["volumeMounts"] if m["name"] == "data"]
    if (spec.get("replicas") != 1 or spec["strategy"]["type"] != "Recreate"
            or not volumes or volumes[0].get("name") != "data"
            or volumes[0].get("persistentVolumeClaim") != {
                "readOnly": False, "claimName": "results-claim-required",
            }
            or any("persistentVolumeClaim" in v for v in volumes[1:])
            or mounts != [{"name": "data", "mountPath": "/results", "readOnly": False}]):
        raise ValueError("Runner requires one writer and one existing results volume")
    env = {entry["name"]: entry.get("value") for entry in container["env"]}
    expected = runner_egress({
        "opsApiUrl": env.get("LLMOPS_OPS_API_URL"), "langfuseUrl": env.get("LANGFUSE_BASE_URL"),
    })
    if policy["spec"] != {
        "podSelector": spec["selector"], "policyTypes": ["Ingress", "Egress"],
        "ingress": [], "egress": expected,
    }:
        raise ValueError("Unexpected runner network peers")


def runtime_settings(contents):
    """Read the same strategic merge patches used by kubectl, including at a pinned SHA."""
    result = {}
    for row in yaml.safe_load_all(contents):
        name = row["metadata"]["name"]
        pod = row["spec"]["template"]["spec"]
        container, = pod["containers"]
        env = {}
        for entry in container["env"]:
            key = entry["name"]
            if (set(entry) != {"name", "value"} or not isinstance(entry["value"], str)
                    or key in env or key.endswith(("_API_KEY", "_PASSWORD", "_SECRET", "_SECRET_KEY", "_TOKEN"))):
                raise ValueError("Expected unique public string settings in runtime.yaml")
            env[key] = entry["value"]
        if name in result or container["name"] != name or not isinstance(pod.get("nodeSelector", {}), dict):
            raise ValueError("Unexpected workload or placement in runtime.yaml")
        result[name] = {"env": env, "nodeSelector": pod.get("nodeSelector", {})}
    return result


def render_apps(checkout, profile, images, settings=None, kubectl="kubectl"):
    """Render only the tested tree. Private environment values are applied later, by Argo."""
    overlay = checkout / APP_PATH / "overlays" / profile
    path = overlay / "kustomization.yaml"
    config = yaml.safe_load(path.read_text())
    config["images"] = []
    for name, image in images.items():
        repository, separator, digest = image.partition("@")
        if not separator or not repository or not re.fullmatch("sha256:[0-9a-f]{64}", digest):
            raise ValueError("Every app needs a verified image digest")
        config["images"].append({"name": "govbiz/" + name, "newName": repository, "digest": digest})

    services = settings["services"] if settings else {}
    if profile == "eks":
        config["components"] = [
            component for component in config["components"]
            if services[Path(component).name].get("autoscaling", {}).get("enabled")
        ]
        for name, values in {**services, RUNNER: settings["evaluation"][RUNNER]}.items():
            patch = {"name": name}
            if "resources" in values:
                patch["resources"] = values["resources"]
            if len(patch) > 1:
                data = {
                    "apiVersion": "apps/v1", "kind": "Deployment",
                    "metadata": {"name": name, "namespace": namespace(name)},
                    "spec": {"template": {"spec": {"containers": [patch]}}},
                }
                config["patches"].append({"patch": yaml.safe_dump(data)})
            scale = values.get("autoscaling", {})
            if scale.get("enabled"):
                config["patches"].append({
                    "target": {"kind": "HorizontalPodAutoscaler", "name": name},
                    "patch": json.dumps([
                        {"op": "replace", "path": "/spec/" + key, "value": value}
                        for key, value in (
                            ("minReplicas", scale.get("minReplicas", 1)),
                            ("maxReplicas", scale.get("maxReplicas", 3)),
                            ("metrics/0/containerResource/target/averageUtilization",
                             scale.get("targetCPUUtilizationPercentage", 70)),
                        )
                    ]),
                })
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    files = {name: [] for name in images}
    for row in build(overlay, kubectl):
        kind = row["kind"]
        name = row["metadata"]["name"]
        if kind == "Job" and name == "ops-service-migrate":
            name = OPS
        if name not in files or row["metadata"]["namespace"] != namespace(name):
            raise ValueError("Resource outside the app release")
        if kind in ("Deployment", "Job"):
            pod = row["spec"]["template"]["spec"]
            if name != RUNNER and any("persistentVolumeClaim" in v for v in pod.get("volumes", [])):
                raise ValueError("Only the evaluation runner can reference the results volume")
            if pod.get("initContainers") or any(c["image"] != images[name] for c in pod["containers"]):
                raise ValueError("Unverified container image in app release")
        files[name].append(row)
    for name, rows in files.items():
        if name in (RUNNER, "web"):
            pair = "NetworkPolicy" if name == RUNNER else "Service"
            if sorted(r["kind"] for r in rows) != ["Deployment", pair]:
                raise ValueError("Unexpected runner or web release resources")
            deployment = next(r for r in rows if r["kind"] == "Deployment")
            pod = deployment["spec"]["template"]["spec"]
            if [c["name"] for c in pod["containers"]] != [name]:
                raise ValueError("Unexpected runner or web container layout")
            if name == RUNNER:
                check_runner(deployment, next(r for r in rows if r["kind"] == "NetworkPolicy"))
        else:
            errors = policy_errors(
                name, rows, ops_sync_enabled=name == OPS,
                autoscaling=services.get(name, {}).get("autoscaling"), eks=profile == "eks",
            )
            if errors:
                raise ValueError("Application policy failed: " + "; ".join(errors))
    return files


def namespace(name):
    return "govbiz-evaluation" if name == RUNNER else "govbiz-msa"


def target(name):
    return {"kind": "Job" if name in HOOKS else "Deployment", "name": name, "namespace": namespace(name)}


def synced_version(app):
    status = app.get("status", {})
    operation = status.get("operationState", {})
    revision = status.get("sync", {}).get("revision")
    version = app["metadata"].get("resourceVersion")
    if not (
        not app.get("operation") and status.get("sync", {}).get("status") == "Synced"
        and status.get("health", {}).get("status") == "Healthy"
        and operation.get("phase") == "Succeeded" and revision
        and operation.get("syncResult", {}).get("revision") == revision and version
    ):
        raise ValueError("Export a healthy, fully synced Application with its resourceVersion")
    return version


def runtime_overlay(values):
    """Expand the same Ops settings to sync and both Jobs, retaining hook-specific overrides."""
    patches = []
    for name in [n for n in values if n not in HOOKS] + list(HOOKS):
        settings = values[name] if name not in HOOKS else {**values[OPS], **values.get(name, {})}
        fields = {"containers/0/env": settings["env"]}
        if name == OPS:
            fields["containers/1/env"] = settings["env"]
        if name == RUNNER:
            fields[CLAIM] = settings["existingClaim"]
        operations = [
            {"op": "add", "path": POD + key, "value": val} for key, val in fields.items()
        ]
        patches.append({"target": target(name), "patch": json.dumps(operations, separators=(",", ":"))})
    return {"patches": patches}


def overlay_values(overlay, workloads, *, legacy=False):
    """Reject other selectors, duplicate paths, commands, image changes and partial ownership."""
    if not isinstance(overlay, dict) or set(overlay) != {"patches"} or not isinstance(overlay["patches"], list):
        raise ValueError("Unexpected Kustomize overrides")
    expected = set(workloads) | set(HOOKS)
    result = {}
    for item in overlay["patches"]:
        name = item.get("target", {}).get("name")
        if (name not in expected or item["target"] != target(name)
                or set(item) != {"target", "patch"} or not isinstance(item["patch"], str)):
            raise ValueError("Unexpected or duplicate Kustomize target")
        expected.remove(name)
        fields = {}
        operations = json.loads(item["patch"])
        if not isinstance(operations, list):
            raise ValueError("Expected JSON patch operations")
        for op in operations:
            if (not isinstance(op, dict) or set(op) != {"op", "path", "value"}
                    or op["op"] not in (("add", "replace") if legacy else ("add",))
                    or not op["path"].startswith(POD) or op["path"] in fields):
                raise ValueError("Unexpected or duplicate Kustomize operation")
            fields[op["path"]] = op["value"]
        value = {}
        if not legacy or name != RUNNER or POD + "containers/0/env" in fields:
            env = fields.pop(POD + "containers/0/env", None)
            if not isinstance(env, list):
                raise ValueError("Ops trace runtime configuration is missing" if name == OPS or name in HOOKS
                                 else "Missing service environment")
            if name == OPS and fields.pop(POD + "containers/1/env", None) != env:
                raise ValueError("Ops API and sync environment must agree")
            value["env"] = env
        if legacy and POD + "nodeSelector" in fields:
            value["nodeSelector"] = fields.pop(POD + "nodeSelector")
        if name == RUNNER:
            claim = fields.pop(POD + CLAIM, None)
            if not isinstance(claim, str) or not claim:
                raise ValueError("Missing existing results PVC")
            value["existingClaim"] = claim
        if fields:
            raise ValueError("Unsupported Kustomize override")
        result[name] = value
    if expected:
        raise ValueError("Missing Kustomize workload or hook")
    return result


def public_transformer(row, keys):
    """Apply public, name-based entries after the Application replaces the private env array."""
    containers = []
    for container in row["spec"]["template"]["spec"]["containers"]:
        entries = [e for e in container["env"] if e["name"] in keys]
        if (len(entries) != len(keys) or {e["name"] for e in entries} != set(keys)
                or any(set(e) != {"name", "value"} or not isinstance(e["value"], str) for e in entries)):
            raise ValueError("Missing public environment setting or conflicting reference")
        if any(entry["value"] != keys[entry["name"]] for entry in entries):
            raise ValueError("Rendered environment differs from runtime.yaml")
        containers.append({"name": container["name"], "env": entries})
        container["env"] = [e for e in container["env"] if e["name"] not in keys]
    metadata = row["metadata"]
    patch = {
        "apiVersion": row["apiVersion"], "kind": row["kind"],
        "metadata": {"name": metadata["name"], "namespace": metadata["namespace"]},
        "spec": {"template": {"spec": {"containers": containers}}},
    }
    return yaml.safe_dump({
        "apiVersion": "builtin", "kind": "PatchTransformer",
        "metadata": {"name": metadata["name"] + "-public-env"},
        "patch": yaml.safe_dump(patch, sort_keys=False),
    })


def release_files(workloads, managed):
    files = {}
    config = {"apiVersion": API, "kind": "Kustomization", "resources": [], "transformers": []}
    for name, rows in workloads.items():
        for row in rows:
            if row["kind"] not in ("Deployment", "Job"):
                continue
            if managed.get(name):
                config["transformers"].append(public_transformer(row, managed[name]))
            if name == RUNNER:
                # Never publish an installed PVC name. Argo supplies it with the private overlay.
                data = row["spec"]["template"]["spec"]["volumes"][0]
                data["persistentVolumeClaim"].pop("claimName")
        config["resources"].append(name + ".yaml")
        files["release/" + name + ".yaml"] = yaml.safe_dump_all(rows, sort_keys=False).encode()
    files["release/kustomization.yaml"] = yaml.safe_dump(config, sort_keys=False).encode()
    return files


def render_release(files, overlay=None, kubectl="kubectl"):
    """Rehearse the tag and the same inline JSON patches Argo applies, without any cluster access."""
    with tempfile.TemporaryDirectory(prefix="govbiz-kustomize-") as directory:
        root = Path(directory).resolve()
        write_files(root, files)
        path = root / "release/kustomization.yaml"
        if overlay is not None:
            config = yaml.safe_load(path.read_bytes())
            names = [Path(name).stem for name in config["resources"]]
            overlay_values(overlay, names)
            config.update(overlay)
            path.write_text(yaml.safe_dump(config, sort_keys=False))
        return build(path.parent, kubectl)
