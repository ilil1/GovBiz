"""Build self-contained Kustomize releases and validate deployment inputs."""

import re
import subprocess
import tempfile
from pathlib import Path

import yaml

from infrastructure.gitops.scripts.release.chart_paths import PREFIX
from infrastructure.gitops.scripts.validation.check_evaluation import runner_egress
from infrastructure.gitops.scripts.validation.check_msa import SERVICES, policy_errors
from infrastructure.gitops.scripts.release.publication_inputs import write_files

APP_PATH = PREFIX + "applications"
RUNNER = "evaluation-runner"
OPS = "ops-service"
HOOKS = tuple(f"{OPS}-release-{phase}" for phase in ("prepare", "resume"))
API = "kustomize.config.k8s.io/v1beta1"


def build(path, kubectl="kubectl"):
    output = subprocess.check_output(
        [kubectl, "kustomize", str(path)], stderr=subprocess.PIPE, timeout=45
    )
    return [obj for obj in yaml.safe_load_all(output) if obj]


def check_runner(deployment, policy, *, live=False):
    """Keep the result writer and its private network separate from the Prefect server."""
    spec = deployment["spec"]
    pod = spec["template"]["spec"]
    container = pod["containers"][0]
    volumes = pod.get("volumes", [])
    mounts = [m for m in container["volumeMounts"] if m["name"] == "data"]
    if (spec.get("replicas") != 1 or spec["strategy"]["type"] != "Recreate"
            or not volumes or volumes[0].get("name") != "data"
            or not valid_resource_name(volumes[0].get("persistentVolumeClaim", {}).get("claimName"))
            or volumes[0].get("persistentVolumeClaim", {}).get("readOnly") is not False
            or any("persistentVolumeClaim" in v for v in volumes[1:])
            or mounts != [{"name": "data", "mountPath": "/results", "readOnly": False}]):
        raise ValueError("Runner requires one writer and one existing results volume")
    env = {entry["name"]: entry.get("value") for entry in container["env"]}
    expected = runner_egress({
        "opsApiUrl": env.get("LLMOPS_OPS_API_URL"), "langfuseUrl": env.get("LANGFUSE_BASE_URL"),
    })
    if live:
        # Independent release check for the exact EKS HTTPS exception.
        expected.append({
            "ports": [{"protocol": "TCP", "port": 443}],
            "to": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": [
                "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
                "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
                "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
                "224.0.0.0/4", "240.0.0.0/4",
            ]}}],
        })
    if policy["spec"] != {
        "podSelector": spec["selector"], "policyTypes": ["Ingress", "Egress"],
        "ingress": [], "egress": expected,
    }:
        raise ValueError("Unexpected runner network peers")


def check_eks_runner(rows, runtime):
    """A single managed policy must close HTTPS again even with Argo prune disabled."""
    flag = runtime[RUNNER]["env"].get("LLMOPS_LIVE_ENABLED")
    ops = runtime[OPS]["env"]
    live = flag == "true"
    if (flag not in ("true", "false") or ops.get("LLMOPS_LIVE_ENABLED") != flag
            or ops.get("LLMOPS_LIVE_FORCE_DISABLED") != ("false" if live else "true")):
        raise ValueError("Inconsistent EKS live evaluation flags")
    refs = [item["valueFrom"]["secretKeyRef"] for item in runtime[RUNNER]["references"]
            if item["name"] == "OPENAI_API_KEY"]
    if refs != ([{"name": "llmops-openai", "key": "OPENAI_API_KEY"}] if live else []):
        raise ValueError("Unexpected EKS live evaluation Secret reference")
    policies = [r for r in rows if r["kind"] == "NetworkPolicy"]
    if len(policies) != 1 or policies[0]["metadata"]["name"] != RUNNER or (
            policies[0]["metadata"]["namespace"] != namespace(RUNNER)):
        raise ValueError("Expected one EKS runner network policy")
    deployment = next(r for r in rows if r["kind"] == "Deployment" and r["metadata"]["name"] == RUNNER)
    check_runner(deployment, policies[0], live=live)


def valid_resource_name(name):
    return isinstance(name, str) and 0 < len(name) <= 253 and all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", part) for part in name.split(".")
    )


def git_references(runtime):
    """Only references from the rendered Git overlay may reach a new release."""
    return {name: {"env": config["references"], **(
        {"existingClaim": config["existingClaim"]} if name == RUNNER else {}
    )} for name, config in runtime.items()}


def runtime_settings(rows, profile):
    """Check the working tree during CI, local release and bootstrap planning."""
    settings = deployment_settings(rows, profile)
    if profile == "eks":
        check_eks_runner(rows, settings["runtime"])
    return settings


def eks_release_settings(read):
    """Read only rollout gates from a single checkout. CI checks the rendered equivalents."""
    services = {}
    for name in ("core-service", "ai-service"):
        unit = yaml.safe_load(read(f"{name}/kustomization.yaml"))
        if "hpa.yaml" in unit["resources"]:
            spec = yaml.safe_load(read(f"{name}/hpa.yaml"))["spec"]
            services[name] = {"autoscaling": {
                "enabled": True, "minReplicas": spec["minReplicas"], "maxReplicas": spec["maxReplicas"],
            }}
    runtime = {name: {"env": {}} for name in (*SERVICES, RUNNER)}
    runtime["core-service"]["env"]["APPLICATION_DOCUMENT_JOBS_ENABLED"] = "true"
    for name in (OPS, RUNNER):
        unit = yaml.safe_load(read(f"{name}/kustomization.yaml"))
        live = "live" in unit.get("components", [])
        runtime[name]["env"]["LLMOPS_LIVE_ENABLED"] = str(live).lower()
        if name == OPS:
            runtime[name]["env"]["LLMOPS_LIVE_FORCE_DISABLED"] = str(not live).lower()
    return {"services": services, "runtime": runtime}


def deployment_settings(rows, profile, *, expected_services=(*SERVICES, RUNNER)):
    """Extract deployment inputs and HPA bounds for comparison with installed workloads."""
    runtime, services = {}, {}
    for row in rows:
        name = row["metadata"]["name"]
        if row["kind"] == "HorizontalPodAutoscaler":
            if profile != "eks" or name not in ("core-service", "ai-service"):
                raise ValueError("Unexpected autoscaling target")
            spec = row["spec"]
            metric, = spec["metrics"]
            services.setdefault(name, {})["autoscaling"] = {
                "enabled": True,
                "minReplicas": spec["minReplicas"],
                "maxReplicas": spec["maxReplicas"],
                "targetCPUUtilizationPercentage": metric["containerResource"]["target"]["averageUtilization"],
            }
        if row["kind"] != "Deployment":
            continue
        pod = row["spec"]["template"]["spec"]
        container = pod["containers"][0]
        if name in runtime or container["name"] != name or not isinstance(pod.get("nodeSelector", {}), dict):
            raise ValueError("Unexpected workload or placement in overlay")
        if name not in (RUNNER, "web"):
            services.setdefault(name, {})
        env = {}
        refs = []
        seen = set()
        for entry in container.get("env", []):
            key = entry["name"]
            if key in seen:
                raise ValueError("Duplicate environment variable")
            seen.add(key)
            if set(entry) == {"name", "valueFrom"}:
                source = entry["valueFrom"]
                if not isinstance(source, dict) or not isinstance(source.get("secretKeyRef"), dict):
                    raise ValueError("Expected secretKeyRef")
                ref = source["secretKeyRef"]
                if (set(source) != {"secretKeyRef"} or set(ref) != {"name", "key"}
                        or not valid_resource_name(ref["name"])
                        or not isinstance(ref["key"], str) or not re.fullmatch(r"[A-Za-z0-9._-]+", ref["key"])):
                    raise ValueError("Expected a named Secret and key in deployment-patch.yaml")
                refs.append(entry)
                continue
            if (set(entry) != {"name", "value"} or not isinstance(entry["value"], str)
                    or key.endswith(("_API_KEY", "_PASSWORD", "_SECRET", "_SECRET_KEY", "_PUBLIC_KEY", "_SERVICE_KEY", "_TOKEN"))):
                raise ValueError("Expected public string settings or references")
            env[key] = entry["value"]
        if name != "web" and not refs:
            raise ValueError(f"Missing Secret references for {name}")
        runtime[name] = {"env": env, "nodeSelector": pod.get("nodeSelector", {}), "references": refs}
        if name == RUNNER:
            data = [v for v in pod.get("volumes", []) if v["name"] == "data"]
            claim = data[0].get("persistentVolumeClaim", {}).get("claimName") if len(data) == 1 else None
            if not valid_resource_name(claim) or claim == "results-claim-required":
                raise ValueError("Missing or invalid results PVC in evaluation-runner/deployment-patch.yaml")
            runtime[name]["existingClaim"] = claim
    if profile == "eks" and set(runtime) != set(expected_services):
        raise ValueError("Missing or unexpected EKS workload")
    return {"runtime": runtime, "services": services}


def check_eks_budgets(budgets):
    """Keep the EKS disruption budgets scoped to their original workloads."""
    targets = {*SERVICES, RUNNER}
    for row in budgets:
        spec = row["spec"]
        name = spec.get("selector", {}).get("matchLabels", {}).get("app.kubernetes.io/name")
        if name not in targets:
            raise ValueError("Unexpected or duplicate EKS disruption budget")
        targets.remove(name)
        labels = {"app.kubernetes.io/name": name}
        if name in SERVICES:
            labels["app.kubernetes.io/instance"] = name
        suffix = "-available" if name in ("core-service", "ai-service") else "-singleton"
        ns = namespace(name)
        if (row["apiVersion"] != "policy/v1" or row["metadata"] != {"name": name + suffix, "namespace": ns}
                or spec != {"minAvailable": 1, "selector": {"matchLabels": labels}}):
            raise ValueError("Unexpected EKS disruption budget for " + name)
    if targets:
        raise ValueError("Missing EKS disruption budgets: " + ", ".join(sorted(targets)))


def image_transform(name, image):
    repository, separator, digest = image.partition("@")
    if not separator or not repository or not re.fullmatch("sha256:[0-9a-f]{64}", digest):
        raise ValueError("Every app needs a verified image digest")
    return {"name": "govbiz/" + name, "newName": repository, "digest": digest}


def render_apps(checkout, profile, images, kubectl="kubectl"):
    """Render the tested Git tree with Secret references and the existing results claim."""
    overlay = checkout / APP_PATH / "overlays" / profile
    transforms = {}
    for name, image in images.items():
        path = (overlay / name if profile == "eks" else overlay) / "kustomization.yaml"
        transforms.setdefault(path, []).append(image_transform(name, image))

    for path, entries in transforms.items():
        config = yaml.safe_load(path.read_text())
        config["images"] = entries
        path.write_text(yaml.safe_dump(config, sort_keys=False))
    files = {name: [] for name in images}
    rendered = build(overlay, kubectl)
    settings = runtime_settings(rendered, profile)
    if profile == "eks":
        budgets = [row for row in rendered if row["kind"] == "PodDisruptionBudget"]
        check_eks_budgets(budgets)
        rendered = [row for row in rendered if row["kind"] != "PodDisruptionBudget"]
    for row in rendered:
        kind = row["kind"]
        name = row["metadata"]["name"]
        if kind == "Job" and name == "ops-service-migrate":
            name = OPS
        if name not in files or row["metadata"]["namespace"] != namespace(name):
            raise ValueError("Resource outside the app release")
        if kind in ("Deployment", "Job"):
            pod = row["spec"]["template"]["spec"]
            for container in pod["containers"]:
                if any(not {"cpu", "memory"} <= container.get("resources", {}).get(key, {}).keys()
                       for key in ("requests", "limits")):
                    raise ValueError("Overlay must define CPU and memory requests and limits")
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
            if name == RUNNER and profile != "eks":
                check_runner(deployment, next(r for r in rows if r["kind"] == "NetworkPolicy"))
        else:
            errors = policy_errors(
                name, rows, ops_sync_enabled=name == OPS,
                autoscaling=settings["services"].get(name, {}).get("autoscaling"), eks=profile == "eks",
            )
            if errors:
                raise ValueError("Application policy failed: " + "; ".join(errors))
    if profile == "eks":
        files["disruption-budgets"] = budgets
    return files, settings


def namespace(name):
    return "govbiz-evaluation" if name == RUNNER else "govbiz-msa"


def release_files(workloads):
    """Ship complete manifests. Argo CD does not inject environment or storage patches."""
    files = {}
    config = {"apiVersion": API, "kind": "Kustomization", "resources": []}
    for name, rows in workloads.items():
        config["resources"].append(name + ".yaml")
        files["release/" + name + ".yaml"] = yaml.safe_dump_all(rows, sort_keys=False).encode()
    files["release/kustomization.yaml"] = yaml.safe_dump(config, sort_keys=False).encode()
    return files


def render_release(files, *, kubectl="kubectl"):
    with tempfile.TemporaryDirectory(prefix="govbiz-kustomize-") as directory:
        root = Path(directory).resolve()
        write_files(root, files)
        return build(root / "release", kubectl)
