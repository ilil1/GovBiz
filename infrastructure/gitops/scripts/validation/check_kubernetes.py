"""Check the actual integration-test, local and EKS Kustomize inputs without touching a cluster."""

import shutil
import tempfile
from pathlib import Path
import sys

import yaml

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from infrastructure.gitops.scripts.release import local_release
from infrastructure.release.repository import Fork
from infrastructure.gitops.scripts.release.app_manifests import APP_PATH, OPS, RUNNER, eks_release_settings, render_apps
from infrastructure.gitops.scripts.validation.check_evaluation import LANGFUSE_ORIGIN
from infrastructure.gitops.scripts.validation.check_msa import REPOSITORY_ROOT, SERVICES


# Approved EKS bindings, independent of the Overlay being checked. No Secret values.
TRACE_KEYS = {"LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"}
EKS_SECRET_KEYS = {
    "core-service": {"SPRING_DATASOURCE_PASSWORD", "RABBITMQ_PASSWORD", "ACCOUNT_JWT_SECRET",
                     "CATALOG_INTERNAL_TOKEN", "DOCUMENT_INTERNAL_TOKEN", "ASSISTANT_TOOLS_TOKEN", *TRACE_KEYS},
    "catalog-service": {"SPRING_DATASOURCE_PASSWORD", "CATALOG_INTERNAL_TOKEN", "DATA_GO_KR_SERVICE_KEY",
                        "KSTARTUP_API_KEY", "MSIT_API_KEY", "CNTRADE_NOTICE_API_KEY"},
    "ai-service": {"OPENAI_API_KEY", "DOCUMENT_INTERNAL_TOKEN", "ASSISTANT_TOOLS_TOKEN", *TRACE_KEYS},
    OPS: {"DJANGO_SECRET_KEY", "DB_PASSWORD", "LLMOPS_BUDGET_TOKEN", *TRACE_KEYS},
    RUNNER: {"LLMOPS_BUDGET_TOKEN", *TRACE_KEYS},
}


def check_eks_bindings(rows, live):
    for row in rows:
        if row["kind"] not in ("Deployment", "Rollout", "Job"):
            continue
        name = OPS if row["kind"] == "Job" else row["metadata"]["name"]
        pod = row["spec"]["template"]["spec"]
        runner = name == RUNNER
        if local_release.has_extra_settings(pod, runner) or (
                runner and local_release.results_claim(pod) != "restored-results"):
            raise ValueError(f"Unexpected EKS PVC or envFrom for {name}")
        secret = "llmops-runner" if runner else name.removesuffix("-service") + "-runtime"
        expected = {key: {"secretKeyRef": {
            "name": "ops-langfuse" if name == OPS and key in TRACE_KEYS else secret, "key": key,
        }} for key in EKS_SECRET_KEYS[name]}
        if runner and live:
            expected["OPENAI_API_KEY"] = {"secretKeyRef": {"name": "llmops-openai", "key": "OPENAI_API_KEY"}}
        for container in pod["containers"]:
            refs = [e for e in container["env"] if "valueFrom" in e]
            if len(refs) != len(expected) or {e["name"]: e["valueFrom"] for e in refs} != expected:
                raise ValueError(f"Unexpected EKS Secret references for {name}")


def check_release_settings(root, settings):
    overlay = root / APP_PATH / "overlays/eks"
    direct = eks_release_settings(lambda path: (overlay / path).read_bytes())
    for name in ("core-service", "ai-service"):
        scaling = settings["services"][name].get("autoscaling", {})
        unit = yaml.safe_load((overlay / name / "kustomization.yaml").read_bytes())
        if "hpa.yaml" not in unit["resources"] or not scaling.get("enabled"):
            raise ValueError(f"Missing HPA for {name}")
        spec = yaml.safe_load((overlay / name / "hpa.yaml").read_bytes())["spec"]
        if any(scaling.get(key) != spec[key] for key in ("minReplicas", "maxReplicas")):
            raise ValueError(f"Rendered HPA differs from hpa.yaml for {name}")
    for name, config in direct["runtime"].items():
        if not config["env"].items() <= settings["runtime"][name]["env"].items():
            raise ValueError(f"Rendered rollout flags differ from the EKS overlay for {name}")


def check_eks_settings(settings):
    """Check cross-service configuration once in CI, before any release can use it."""
    runtime = settings["runtime"]
    for name, config in runtime.items():
        if not config["nodeSelector"]:
            raise ValueError("Missing EKS placement for " + name)
    for name in ("core-service", "ai-service", OPS):
        required = {"LANGFUSE_ENVIRONMENT", *local_release.PROMPT_ENV.get(name, ())}
        if not required <= runtime[name]["env"].keys():
            raise ValueError("Missing EKS trace or prompt settings for " + name)
    if runtime["core-service"]["env"].get("APPLICATION_DOCUMENT_JOBS_ENABLED") != "true":
        raise ValueError("Enable document jobs in EKS settings before publishing")
    # policy_errors enforces the exact service-scoped Secret and matching Ops migration.
    trace_keys = {"LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"}
    if (runtime[OPS]["env"].get("LANGFUSE_BASE_URL") != LANGFUSE_ORIGIN
            or not trace_keys <= {entry["name"] for entry in runtime[OPS]["references"]}):
        raise ValueError("Ops trace runtime configuration is missing or invalid")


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


def check_local_argo(project, app, repo, workloads):
    """Compare the generated local project scope with the actual release resources."""
    identity = {"name": "govbiz-local", "namespace": "govbiz-gitops"}
    if (project["kind"], app["kind"]) != ("AppProject", "Application") or any(
        row["metadata"] != identity for row in (project, app)
    ):
        raise ValueError("Expected one govbiz-local project and application")
    scope, spec = project["spec"], app["spec"]
    destination = {"server": "https://kubernetes.default.svc", "namespace": "govbiz-msa"}
    if (scope["sourceRepos"] != [repo] or spec["project"] != identity["name"]
            or spec["destination"] != destination
            or spec["source"] != {"repoURL": repo, "path": "release", "tagPrefix": "govbiz-local/",
                                  "targetRevision": ">=1.0.0 <2.0.0"}):
        raise ValueError("Unexpected local Kustomize release source or destination")
    sync = spec["syncPolicy"]
    if (sync["automated"] != {"enabled": True, "prune": False, "selfHeal": False}
            or sync["syncOptions"] != ["FailOnSharedResource=true"]):
        raise ValueError("Unsafe local auto-sync policy")
    rows = [row for resources in workloads.values() for row in resources]
    namespaces = {row["metadata"]["namespace"] for row in rows}
    kinds = {(row["apiVersion"].rpartition("/")[0], row["kind"]) for row in rows}
    allowed = {("apps", "Deployment"), ("", "Service"), ("batch", "Job"), ("networking.k8s.io", "NetworkPolicy")}
    if (scope["clusterResourceWhitelist"] or kinds != allowed or namespaces != {"govbiz-msa", "govbiz-evaluation"}
            or {(rule["server"], rule["namespace"]) for rule in scope["destinations"]}
            != {(destination["server"], namespace) for namespace in namespaces}
            or kinds != {(rule["group"], rule["kind"]) for rule in scope["namespaceResourceWhitelist"]}):
        raise ValueError("Local Argo project permissions differ from the Kustomize workloads")


def check_overlay(profile, root=REPOSITORY_ROOT):
    # render_apps writes the release digest substitutions into a disposable checkout.
    names = [*SERVICES, RUNNER]
    if profile == "local":
        names.append("web")
    if profile == "eks":
        # A parent patch would be invisible to service-specific Git diffs and Argo paths.
        aggregate = yaml.safe_load((root / APP_PATH / "overlays/eks/kustomization.yaml").read_text())
        if (set(aggregate) != {"apiVersion", "kind", "resources"}
                or sorted(aggregate["resources"]) != sorted(names)):
            raise ValueError("EKS aggregate must only list the five service overlays")
    images = {name: f"registry.invalid/{name}@sha256:{i:064x}" for i, name in enumerate(names, 1)}
    with tempfile.TemporaryDirectory() as directory:
        checkout = Path(directory)
        shutil.copytree(root / APP_PATH, checkout / APP_PATH)
        workloads, settings = render_apps(checkout, profile, images)
    if profile == "eks":
        check_eks_settings(settings)
        check_release_settings(root, settings)
        check_eks_bindings(
            (row for rows in workloads.values() for row in rows),
            settings["runtime"][RUNNER]["env"]["LLMOPS_LIVE_ENABLED"] == "true",
        )
    check_policy(workloads, profile)
    if profile == "local":
        fork = Fork("ilil1/GovBiz")
        runtime = {"items": [row for rows in workloads.values() for row in rows if row["kind"] == "Deployment"]}
        project, app = local_release.application(fork, runtime)
        check_local_argo(project, app, fork.url, workloads)
    return workloads


def application_profiles(root=REPOSITORY_ROOT):
    overlays = root / APP_PATH / "overlays"
    profiles = ("local", "eks", "integration-test")
    found = {path.name for path in overlays.iterdir() if path.is_dir()}
    if found != set(profiles):
        raise ValueError(f"Application overlays differ from CI profiles: {sorted(found)}")
    return profiles


def check_integration_test(root=REPOSITORY_ROOT):
    """Ensure the standalone overlay and isolated CLI agree, including all Secret references."""
    from infrastructure.gitops.scripts.local.bootstrap_apps import render_service
    from infrastructure.gitops.scripts.release.app_manifests import build

    def canonical(rows):
        result = {}
        for row in rows:
            key = (row["kind"], row["metadata"]["name"])
            if key in result:
                raise ValueError(f"Duplicate integration-test resource {key}")
            if row["kind"] in ("Deployment", "Rollout", "Job"):
                for container in row["spec"]["template"]["spec"]["containers"]:
                    if "env" in container:
                        container["env"].sort(key=lambda entry: entry["name"])
            result[key] = row
        return result

    gitops = root / "infrastructure/gitops"
    actual = canonical(build(gitops / "applications/overlays/integration-test"))
    expected = canonical(row for name in (*SERVICES, "web") for row in render_service(name, root=gitops))
    if actual != expected:
        raise ValueError("Integration-test overlay differs from the isolated service configuration")
    ai = actual["Deployment", "ai-service"]["spec"]["template"]["spec"]["containers"][0]
    if {"name": "OPENAI_BASE_URL", "value": "http://openai-stub:8002/v1"} not in ai["env"]:
        raise ValueError("Integration-test AI must use the local stub")


if __name__ == "__main__":
    for profile in application_profiles():
        if profile == "integration-test":
            check_integration_test()
            print("PASS: integration-test overlay and isolated service settings match")
            continue
        workloads = check_overlay(profile)
        deployments = sum(row["kind"] == "Deployment" for rows in workloads.values() for row in rows)
        rollouts = sum(row["kind"] == "Rollout" for rows in workloads.values() for row in rows)
        print(f"PASS: {profile} Kustomize release policies ({deployments} Deployments, {rollouts} Rollouts)")
