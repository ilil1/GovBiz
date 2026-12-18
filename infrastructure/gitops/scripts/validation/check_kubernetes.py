"""Check the actual local and EKS Kustomize inputs without touching a cluster."""

import shutil
import tempfile
from pathlib import Path
import sys

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from infrastructure.gitops.scripts.release.app_manifests import APP_PATH, OPS, RUNNER, render_apps
from infrastructure.gitops.scripts.validation.check_msa import REPOSITORY_ROOT, SERVICES


def check_policy(workloads, profile):
    for rows in workloads.values():
        for row in rows:
            if row["kind"] == "Service":
                spec = row["spec"]
                if (spec.get("type", "ClusterIP") != "ClusterIP" or spec.get("externalIPs")
                        or spec.get("loadBalancerIP") or any("nodePort" in port for port in spec["ports"])):
                    raise ValueError("Application services must stay internal")

    scaled = {name for name, rows in workloads.items()
              if any(row["kind"] == "HorizontalPodAutoscaler" for row in rows)}
    if scaled != ({"core-service", "ai-service"} if profile == "eks" else set()):
        raise ValueError("Unexpected HPA targets")

    deployment = next(row for row in workloads[OPS] if row["kind"] == "Deployment")
    pod = deployment["spec"]["template"]["spec"]
    api = pod["containers"][0]
    env = {entry["name"]: entry.get("value") for entry in api["env"]}
    refs = {entry["name"]: entry.get("valueFrom", {}).get("secretKeyRef") for entry in api["env"]}
    for key in ("DB_PASSWORD", "DJANGO_SECRET_KEY", "LLMOPS_BUDGET_TOKEN"):
        if refs.get(key) != {"name": "ops-runtime", "key": key}:
            raise ValueError(f"Missing Ops Secret reference for {key}")
    if (env.get("DB_HOST") != "ops-mysql" or env.get("DJANGO_DEBUG") != "false"
            or "*" in env.get("DJANGO_ALLOWED_HOSTS", "*")):
        raise ValueError("Unexpected Ops database, debug mode or allowed hosts")
    if (api["livenessProbe"]["httpGet"]["path"] != "/api/v1/health"
            or api["readinessProbe"]["httpGet"]["path"] != "/api/v1/health/ready"
            or api["readinessProbe"].get("timeoutSeconds", 1) <= 5):
        raise ValueError("Ops readiness must allow the DB timeout and stay separate from liveness")
    security = pod["securityContext"]
    if (any(security.get(key) != 10001 for key in ("runAsUser", "runAsGroup", "fsGroup"))
            or api["securityContext"].get("capabilities") != {"drop": ["ALL"]}
            or api["securityContext"].get("privileged", False)
            or security.get("seccompProfile", {}).get("type") != "RuntimeDefault"
            or pod.get("terminationGracePeriodSeconds", 0) < 40
            or pod["volumes"] != [{"name": "tmp", "emptyDir": {"sizeLimit": "256Mi"}}]
            or api["volumeMounts"] != [{"name": "tmp", "mountPath": "/tmp"}]):
        raise ValueError("Unexpected Ops isolation, temporary storage or shutdown policy")


def check_overlay(profile, root=REPOSITORY_ROOT):
    # render_apps writes the release digest substitutions into a disposable checkout.
    names = [*SERVICES, RUNNER]
    if profile == "local":
        names.append("web")
    images = {name: f"registry.invalid/{name}@sha256:{i:064x}" for i, name in enumerate(names, 1)}
    with tempfile.TemporaryDirectory() as directory:
        checkout = Path(directory)
        shutil.copytree(root / APP_PATH, checkout / APP_PATH)
        workloads, _ = render_apps(checkout, profile, images)
    check_policy(workloads, profile)
    return workloads


if __name__ == "__main__":
    for profile in ("local", "eks"):
        workloads = check_overlay(profile)
        print(f"PASS: {profile} Kustomize release policies ({len(workloads)} Deployments)")
