"""Offline workload policies for Kustomize and archived deployment snapshots. Not a cluster or GitOps sync test."""

import copy
from pathlib import Path
import re
from urllib.parse import urlsplit

import sys

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

ROOT = Path(__file__).resolve().parents[2]
REPOSITORY_ROOT = ROOT.parents[1]
SERVICES = ("core-service", "catalog-service", "ai-service", "ops-service")
NAMESPACE = "govbiz-msa"


def policy_errors(service, resources, *, require_ops_migration=True, ops_sync_enabled=None,
                  autoscaling=None, eks=False):
    errors = []

    def require(condition, message):
        if not condition:
            errors.append(f"{service}: {message}")

    jobs = [r for r in resources if r["kind"] == "Job"]
    resources = [r for r in resources if r["kind"] != "Job"]
    autoscaling = autoscaling or {}
    require(type(autoscaling.get("enabled", False)) is bool, "autoscaling enabled must be a boolean")
    scaled = autoscaling.get("enabled") is True
    hpas = [r for r in resources if r["kind"] == "HorizontalPodAutoscaler"]
    resources = [r for r in resources if r["kind"] != "HorizontalPodAutoscaler"]
    require(len(hpas) == (1 if scaled else 0), "HPA must match explicit autoscaling opt-in")
    require(not jobs or service == "ops-service", "only Ops may own a migration Job")
    require(len(jobs) == (1 if service == "ops-service" and require_ops_migration else 0),
            "expected one required Ops migration Job and no other Jobs")
    canary = eks and service in ("core-service", "ai-service")
    if canary:
        templates = [r for r in resources if r["kind"] == "AnalysisTemplate"]
        require(len(templates) == 1 and templates[0]["metadata"]["name"] == service
                and templates[0]["metadata"]["namespace"] == NAMESPACE, f"missing {service} analysis")
        resources = [r for r in resources if r["kind"] != "AnalysisTemplate"]
    workload = "Rollout" if canary else "Deployment"
    by_kind = {r["kind"]: r for r in resources}
    require(len(resources) == 2 and set(by_kind) == {workload, "Service"},
            "expected one service and its workload")
    if set(by_kind) != {workload, "Service"}:
        return errors
    for item in resources + hpas:
        require(item["metadata"]["name"] == service, "wrong resource name")
        require(item["metadata"]["namespace"] == NAMESPACE, "wrong namespace")
    spec = by_kind[workload]["spec"]
    pod = spec["template"]["spec"]
    if scaled:
        require(service in {"core-service", "ai-service", "web"},
                "only reviewed HTTP services may autoscale")
        if eks:
            strategy = {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1}}
            if canary:
                strategy = {"canary": {"maxSurge": 0, "maxUnavailable": 1, "steps": [
                    {"setWeight": 33}, {"pause": {"duration": "180s"}},
                    {"analysis": {"templates": [{"templateName": service}],
                                  "args": [{"name": "hash", "valueFrom": {"podTemplateHashValue": "Latest"}}]}},
                    {"setWeight": 100}]}}
            require("replicas" not in spec and spec["strategy"] == strategy,
                "EKS must roll one replica at a time without requiring a spare node")
            require(pod.get("affinity") == {"podAntiAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": [{
                    "labelSelector": spec["selector"], "namespaces": [NAMESPACE],
                    "topologyKey": "kubernetes.io/hostname",
                }]}}, "EKS HTTP replicas must run on separate nodes")
        else:
            require("replicas" not in spec and spec["strategy"] == {
                "type": "RollingUpdate", "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0}},
                "HPA must own replicas and rolling updates must retain ready capacity")
            require(pod.get("topologySpreadConstraints") == [{
                "maxSkew": 1, "topologyKey": "kubernetes.io/hostname",
                "whenUnsatisfiable": "ScheduleAnyway",
                "labelSelector": {"matchLabels": spec["selector"]["matchLabels"]},
            }], "autoscaled HTTP Pods must prefer spreading without blocking single-node use")
        lower, upper = autoscaling.get("minReplicas", 1), autoscaling.get("maxReplicas", 3)
        target = autoscaling.get("targetCPUUtilizationPercentage", 70)
        require(all(type(value) is int for value in (lower, upper, target))
                and 1 <= lower <= upper <= 10 and 1 <= target <= 100,
                "autoscaling bounds and CPU target must be valid")
        if eks:
            require(type(lower) is int and lower >= 2, "EKS rolling updates require at least two replicas")
            require(pod.get("nodeSelector") == {"govbiz.io/http-pool": "shared"},
                    "autoscaled HTTP services require the shared HTTP node label")
        if hpas:
            require(hpas[0].get("apiVersion") == "autoscaling/v2" and hpas[0]["spec"] == {
                "scaleTargetRef": {"apiVersion": by_kind[workload]["apiVersion"], "kind": workload, "name": service},
                "minReplicas": lower, "maxReplicas": upper,
                "metrics": [{"type": "ContainerResource", "containerResource": {
                    "name": "cpu", "container": service,
                    "target": {"type": "Utilization", "averageUtilization": target},
                }}],
                "behavior": {
                    "scaleUp": {"stabilizationWindowSeconds": 0,
                                "policies": [{"type": "Pods", "value": 2, "periodSeconds": 60}]},
                    "scaleDown": {"stabilizationWindowSeconds": 300,
                                  "policies": [{"type": "Pods", "value": 1, "periodSeconds": 60}]},
                },
            }, "HPA target, bounds, metric or scaling behavior differs from reviewed settings")
    else:
        require(type(spec.get("replicas")) is int and spec["replicas"] == 1
                and spec["strategy"] == {"type": "Recreate"},
                "single writer must not overlap during rollout")
    require(pod["automountServiceAccountToken"] is False, "API token must not be mounted")
    require(pod["securityContext"]["runAsNonRoot"] is True, "non-root required")
    require(not any(k in pod for k in ("hostNetwork", "hostPID", "hostIPC")), "host isolation required")
    require(not any("hostPath" in v for v in pod["volumes"]), "no host data mounts")
    container = pod["containers"][0]
    if scaled:
        cpu = str(container.get("resources", {}).get("requests", {}).get("cpu", ""))
        require(bool(re.fullmatch(r"([0-9]+([.][0-9]+)?|[.][0-9]+)m?", cpu))
                and float(cpu.removesuffix("m")) > 0,
                "HPA requires a positive CPU request for its target container")
    containers = pod["containers"]
    sync_enabled = len(containers) == 2 and service == "ops-service"
    if ops_sync_enabled is not None:
        require(type(ops_sync_enabled) is bool and sync_enabled == ops_sync_enabled,
                "Ops sync container does not match the selected values")
    require(container["name"] == service and (len(containers) == 1 or sync_enabled), "wrong container")
    if sync_enabled:
        expected_sync = copy.deepcopy(container)
        for name in ("ports", "startupProbe", "readinessProbe", "livenessProbe"):
            expected_sync.pop(name, None)
        expected_sync.update(name="ops-sync", command=["python", "manage.py", "sync_evaluations", "--watch"])
        require(containers[1] == expected_sync,
                "Ops sync must use the API image, environment, secrets and security without HTTP probes")
        sync_env = {item["name"]: item.get("value", "") for item in container["env"]}
        try:
            url = urlsplit(sync_env.get("PREFECT_API_URL", ""))
            valid = (url.scheme in {"http", "https"} and bool(url.hostname)
                     and not (url.username or url.password or url.query or url.fragment)
                     and not url.hostname.endswith(".invalid")
                     and url.hostname not in {"localhost", "::1"}
                     and not url.hostname.startswith("127.")
                     and not any(char.isspace() or char == "\\" for char in url.geturl()))
            _ = url.port
        except ValueError:
            valid = False
        require(valid, "Ops sync requires a configured remote PREFECT_API_URL")
    require(container["securityContext"]["readOnlyRootFilesystem"] is True, "read-only image required")
    require(not container["securityContext"]["allowPrivilegeEscalation"], "privilege escalation forbidden")
    require(not container["image"].endswith(":latest"), "mutable latest tag forbidden")
    for probe in ("startupProbe", "readinessProbe", "livenessProbe"):
        require(bool(container.get(probe)), f"missing {probe}")
    for budget in ("requests", "limits"):
        require(set(container["resources"][budget]) >= {"cpu", "memory"}, f"missing {budget}")
    entries = container["env"]
    env = {e["name"]: e.get("value") for e in entries}
    require(len(env) == len(entries), "duplicate environment keys forbidden")
    runtime_secret = service.removesuffix("-service") + "-runtime"
    trace_keys = {"LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"}
    ops_traces = service == "ops-service" and bool(trace_keys & set(env))
    if ops_traces:
        require(trace_keys <= set(env), "Ops traces require both dedicated credentials")
    secret_names = set()
    for entry in entries:
        expected_secret = "ops-langfuse" if ops_traces and entry["name"] in trace_keys else runtime_secret
        if "valueFrom" in entry:
            reference = entry["valueFrom"].get("secretKeyRef", {})
            secret_names.add(reference.get("name"))
            require(entry["valueFrom"] == {"secretKeyRef": {
                "name": expected_secret, "key": entry["name"]}} and "value" not in entry,
                "service-scoped secret required")
        elif ops_traces and entry["name"] in trace_keys:
            require(False, "Ops traces require dedicated Secret references")
    expected_secrets = {runtime_secret} | ({"ops-langfuse"} if ops_traces else set())
    require(secret_names == expected_secrets, "service-scoped secret required")
    if service == "core-service":
        require(env.get("CATALOG_PROJECTION_ENABLED") == "true", "Core must use Catalog")
        require(env.get("CATALOG_SERVICE_URL") in {
            "http://catalog-service:8081",
            "http://catalog-service.govbiz-msa.svc.cluster.local:8081",
        }, "wrong Catalog endpoint")
        for source in ("BIZINFO", "KSTARTUP", "MSIT", "CNTRADE_NOTICE"):
            require(env.get(source + "_SYNC_ENABLED") == "false", "Core source writer enabled")
        require(env.get("SUPPORT_PROGRAM_INDEX_ENABLED") == "false", "Core index writer enabled")
        require("catalog-mysql" not in str(env), "Core must not access Catalog DB")
    if service == "catalog-service":
        require("core-mysql" not in str(env), "Catalog must not access Core DB")
    if service == "ai-service":
        require(not any("DATASOURCE" in key or key.startswith("DB_") for key in env), "AI must not get SQL credentials")
    if jobs and service == "ops-service":
        expected_pod = copy.deepcopy(pod)
        if eks:
            expected_pod.pop("affinity", None)  # Only the long-running Ops Pod follows its DB.
        expected_pod["restartPolicy"] = "Never"
        expected_pod["containers"] = [copy.deepcopy(container)]
        migration = expected_pod["containers"][0]
        for name in ("ports", "startupProbe", "readinessProbe", "livenessProbe"):
            migration.pop(name, None)
        initialize_prompts = env.get("LLMOPS_PROMPT_RELEASES_ENABLED") == "true"
        if initialize_prompts:
            require(ops_traces and env.get("LANGFUSE_BASE_URL"),
                    "Ops prompt bootstrap requires Langfuse credentials and endpoint")
        command = ["bootstrap_ops", "--migrate"] if initialize_prompts else ["migrate_deployment"]
        migration.update(name="ops-migrate", command=["python", "manage.py", *command])
        label = "ops-service" if initialize_prompts else "ops-service-migrate"
        expected = {"backoffLimit": 0, "activeDeadlineSeconds": 300,
                    "template": {"metadata": {"labels": {"app.kubernetes.io/name": label}},
                                 "spec": expected_pod}}
        job = jobs[0]
        require(job.get("apiVersion") == "batch/v1" and job.get("spec") == expected,
                "migration must use the same image, configuration and security with no automatic retry")
        require(job.get("metadata") == {"name": "ops-service-migrate", "namespace": NAMESPACE,
                "annotations": {"argocd.argoproj.io/hook": "PreSync",
                "argocd.argoproj.io/hook-delete-policy": "BeforeHookCreation,HookSucceeded"}},
                "migration must be a bounded PreSync hook retaining failed Jobs")
    network = by_kind["Service"]["spec"]
    require(network["type"] == "ClusterIP", "internal service required")
    require(network["selector"] == spec["template"]["metadata"]["labels"], "Service must select its own pods")
    return errors


def main():
    from infrastructure.gitops.scripts.local.bootstrap_apps import render_service

    for service in (*SERVICES, "web"):
        render_service(service)
    print("PASS: isolated services use the application Kustomize bases")


if __name__ == "__main__":
    main()
