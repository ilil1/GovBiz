"""Publish pinned EKS overlays to Git; observe Argo CD without changing workloads."""

# CLI entry point imports the existing deployment tools from their source directories.

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from graphlib import TopologicalSorter
from pathlib import Path
from threading import Event, Lock

import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "infrastructure/eks/scripts"))
import release

sys.path.insert(0, str(ROOT))
from infrastructure.gitops.scripts.release.app_manifests import (
    APP_PATH, HOOKS, build, render_apps,
    check_eks_runner, git_references, runtime_settings,
)
from infrastructure.gitops.scripts.release.deployment import commit_tree
from infrastructure.gitops.scripts.release.publication_inputs import (
    encoded,
    git_bytes,
    tracked_files,
    write_files,
)
from infrastructure.gitops.scripts.release.local_release import (
    PROMPT_ENV,
    deployment_hooks,
    has_extra_settings,
    publish_tag,
    references,
    results_claim,
    runtime_environment,
)
from repository import Fork

OPS = "ops-service"
RUNNER = "evaluation-runner"
ORDER = (OPS, "catalog-service", "ai-service", "core-service", RUNNER)
APPS = {service: "govbiz-" + service.removesuffix("-service") for service in ORDER}
DECLARATIONS = ROOT / "infrastructure/gitops/argocd/applications/eks/services"
TAG_PREFIX = "govbiz-eks/"
LANGFUSE_ORIGIN = "http://langfuse-web.govbiz-observability.svc.cluster.local:3000"
TRACE_KEYS = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")
TRACE_ENV = [
    {"name": "LANGFUSE_BASE_URL", "value": LANGFUSE_ORIGIN},
    *[
        {
            "name": key,
            "valueFrom": {"secretKeyRef": {"name": "ops-langfuse", "key": key}},
        }
        for key in TRACE_KEYS
    ],
]

WORKLOADS = tuple(name for _, name, _ in release.TARGETS)
EKS_OVERLAYS = APP_PATH + "/overlays/eks"
SOURCE_PATHS = (EKS_OVERLAYS, *(f"{APP_PATH}/base/{name}" for name in ORDER))
DOCUMENT_JOBS_FLAG = "APPLICATION_DOCUMENT_JOBS_ENABLED"
OPS_TRACES_RUNTIME_ERROR = (
    "Ops trace runtime configuration is missing or invalid; prepare LANGFUSE_BASE_URL "
    "and ops-langfuse key references in the API, sync and both release hooks"
)


def failure_diagnostic(stage, error, resource=None):
    """Report only fixed codes and numeric metadata, never exception/command text."""
    details = {
        "event": "eks_gitops_error",
        "stage": stage,
        "error_type": type(error).__name__,
        "code": "UNEXPECTED_ERROR",
    }
    if resource is not None:
        details["resource"] = resource
    if isinstance(error, subprocess.TimeoutExpired):
        details["code"] = "COMMAND_TIMEOUT"
    elif isinstance(error, subprocess.CalledProcessError):
        details["code"] = "COMMAND_FAILED"
        if type(error.returncode) is int:
            details["exit_code"] = error.returncode
    elif isinstance(error, json.JSONDecodeError):
        details["code"] = "INVALID_JSON"
    elif isinstance(error, yaml.YAMLError):
        details["code"] = "INVALID_YAML"
    elif isinstance(error, KeyError):
        details["code"] = "MISSING_FIELD"
    elif isinstance(error, TypeError):
        details["code"] = "INVALID_TYPE"
    elif isinstance(error, OSError):
        details["code"] = "OS_ERROR"
        if type(error.errno) is int:
            details["errno"] = error.errno
    elif isinstance(error, ValueError):
        details["code"] = {
            OPS_TRACES_RUNTIME_ERROR: "OPS_TRACES_RUNTIME_CONFIG_MISSING",
            "Missing GitOps revision": "INVALID_RECEIPT_REVISION",
            "Source superseded while waiting for Argo CD": "SOURCE_SUPERSEDED",
            "Source superseded; deploy the latest tested main": "SOURCE_SUPERSEDED",
            "Main changed during CI verification": "SOURCE_SUPERSEDED",
            "Argo sync failed; inspect hooks before retrying": "ARGO_SYNC_FAILED",
            "Argo sync timed out; Vercel promotion is blocked": "ARGO_SYNC_TIMEOUT",
            "Unobserved service tag": "SERVICE_TAG_PENDING",
            "Incomplete evaluation release": "EVALUATION_RELEASE_INCOMPLETE",
        }.get(str(error), "VALIDATION_REJECTED")
        prefix = "Required CI is not ready: "
        if str(error).startswith(prefix):
            details["code"] = "REQUIRED_CI_NOT_READY"
            reason, _, workflow = str(error)[len(prefix):].partition(":")
            if reason in {
                "ci_run_missing", "ci_run_not_successful_or_untrusted",
                "ci_jobs_not_successful_or_incomplete", "ci_run_changed",
            } and workflow in release.gate.WORKFLOWS:
                details.update(reason=reason, workflow=workflow)
    if isinstance(error, (subprocess.CalledProcessError, subprocess.TimeoutExpired)):
        # Select an executable name, not its arguments (which may contain tokens).
        command = error.cmd
        tool = None
        if isinstance(command, (list, tuple)) and command and isinstance(command[0], str):
            tool = Path(command[0]).name
        if tool in {"gh", "kubectl", "aws", "git", "helm"}:
            details["tool"] = tool
        if isinstance(error, subprocess.CalledProcessError):
            stderr = error.stderr or ""
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", errors="replace")
            status = None
            if tool == "gh":
                match = re.search(r"\(HTTP ([45][0-9]{2})\)", stderr)
                status = int(match[1]) if match else None
            elif tool == "kubectl":
                match = re.search(
                    r"Error from server \((Unauthorized|Forbidden|NotFound|TooManyRequests|ServiceUnavailable)\)",
                    stderr,
                )
                if match:
                    status = {
                        "Unauthorized": 401, "Forbidden": 403, "NotFound": 404,
                        "TooManyRequests": 429, "ServiceUnavailable": 503,
                    }[match[1]]
            if status is not None:
                details["http_status"] = status
                details["code"] = "HTTP_ERROR"
                if status == 429:
                    details["code"] = "RATE_LIMITED"
                elif status in (401, 403):
                    details["code"] = "ACCESS_DENIED"
                elif status >= 500:
                    details["code"] = "REMOTE_SERVER_ERROR"
            if tool == "gh" and "api rate limit exceeded" in stderr.lower():
                details["code"] = "RATE_LIMITED"
    return details


class GitOpsDiagnosticError(ValueError):
    def __init__(self, stage, error, resource=None):
        self.details = failure_diagnostic(stage, error, resource)
        super().__init__(json.dumps(self.details, sort_keys=True))


@contextmanager
def diagnostic_stage(stage, resource=None):
    try:
        yield
    except GitOpsDiagnosticError:
        raise
    except Exception as error:
        raise GitOpsDiagnosticError(stage, error, resource) from None


def public_environment(settings):
    """Only explicit EKS values supersede installed settings, never portfolio defaults."""
    managed = {name: service["env"] for name, service in settings["runtime"].items()}
    release.require(
        all(
            isinstance(env, dict) and all(isinstance(v, str) for v in env.values())
            for env in managed.values()
        ),
        "Public environment values must be strings",
    )
    for name in ("core-service", "ai-service", "ops-service"):
        required = {"LANGFUSE_ENVIRONMENT", *PROMPT_ENV.get(name, ())}
        release.require(required <= managed[name].keys(), "Missing EKS trace or prompt settings")
    release.require(
        managed["core-service"].get(DOCUMENT_JOBS_FLAG) == "true",
        "Enable document jobs in EKS settings before publishing",
    )
    release.require(managed["ops-service"].get("LANGFUSE_BASE_URL") == LANGFUSE_ORIGIN, OPS_TRACES_RUNTIME_ERROR)
    return managed


def check_runtime_values(values, settings):
    """Validate Secret references and the results PVC from the EKS overlay."""
    managed = public_environment(settings)
    release.require(
        isinstance(values, dict) and set(WORKLOADS) <= values.keys() <= set(WORKLOADS + HOOKS),
        "Missing service environment or unknown workload",
    )
    for name, config in values.items():
        service = "ops-service" if name in HOOKS else name
        fields = {"env"}
        if name == "evaluation-runner":
            fields.add("existingClaim")
        release.require(
            isinstance(config, dict) and config.keys() <= fields,
            "Argo values must not override release images or commands",
        )
        if name == "evaluation-runner":
            claim = config.get("existingClaim")
            release.require(
                isinstance(claim, str) and 0 < len(claim) <= 253
                and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", part)
                        for part in claim.split(".")),
                "Missing or invalid results PVC",
            )
        env = config.get("env")
        error = OPS_TRACES_RUNTIME_ERROR if service == "ops-service" else "Missing service environment"
        release.require(isinstance(env, list) and env and all(isinstance(i, dict) for i in env), error)
        if service == "ops-service":
            for entry in TRACE_ENV[1:]:
                release.require(
                    [item for item in env if item.get("name") == entry["name"]] == [entry],
                    OPS_TRACES_RUNTIME_ERROR,
                )
            release.require(not any(i.get("name") == "LANGFUSE_BASE_URL" for i in env), OPS_TRACES_RUNTIME_ERROR)
        references(env, managed[service])
        release.require(all("valueFrom" in item for item in env), "Move literals to deployment-patch.yaml")


def private_env(env, managed):
    # Kubernetes omits empty literal values on export. Keep list order for variable expansion.
    return [(item["name"], item.get("valueFrom", item.get("value", "")))
            for item in runtime_environment(env, managed)]


def runtime_matches(pod, config, managed, selector):
    runner = "existingClaim" in config
    if pod.get("nodeSelector") != selector or has_extra_settings(pod, runner):
        return False
    if runner and results_claim(pod) != config["existingClaim"]:
        return False
    expected = private_env(config["env"], managed)
    return all(private_env(c.get("env", []), managed) == expected for c in pod["containers"])


def read_settings(root=None, sha=None):
    root = root or ROOT
    if sha:
        with tempfile.TemporaryDirectory(prefix="govbiz-eks-settings-") as directory:
            checkout = Path(directory).resolve()
            write_files(checkout, tracked_files(root, sha, SOURCE_PATHS))
            return read_settings(checkout)
    settings = runtime_settings(build(root / EKS_OVERLAYS), "eks")
    release.require(set(settings["runtime"]) == set(WORKLOADS), "Missing EKS workload")
    return settings


def replica_bounds(settings):
    """Only opted-in stateless services delegate replica ownership to HPA."""
    bounds = {}
    for name, value in settings["services"].items():
        scaling = value.get("autoscaling", {})
        enabled = scaling.get("enabled", False)
        release.require(type(enabled) is bool, "Autoscaling enabled must be a boolean")
        if not enabled:
            continue
        minimum = scaling.get("minReplicas", 1)
        maximum = scaling.get("maxReplicas", 3)
        target = scaling.get("targetCPUUtilizationPercentage", 70)
        release.require(
            name in ("core-service", "ai-service")
            and all(type(n) is int for n in (minimum, maximum, target))
            and 1 <= minimum <= maximum <= 10
            and 1 <= target <= 100,
            "Autoscaling requires a supported stateless service and bounded replicas/CPU target",
        )
        bounds[name] = (minimum, maximum)
    return bounds


def replica_ignores(settings):
    return [
        {
            "group": "apps",
            "kind": "Deployment",
            "namespace": "govbiz-msa",
            "name": name,
            "jsonPointers": ["/spec/replicas"],
        }
        for name in sorted(replica_bounds(settings))
    ]


def node_selector(settings, name):
    selector = settings["runtime"][name]["nodeSelector"]
    release.require(bool(selector), "Missing EKS placement")
    if name in replica_bounds(settings):
        release.require(selector == {"govbiz.io/http-pool": "shared"},
                        "Autoscaled HTTP services require the shared HTTP node label")
    return selector


def running_replicas(row, bounds):
    desired = row["spec"].get("replicas")
    minimum, maximum = bounds.get(row["metadata"]["name"], (1, 1))
    return type(desired) is int and minimum <= desired <= maximum


def deployment_ready(row, bounds):
    status = row.get("status", {})
    return (
        running_replicas(row, bounds)
        and status.get("observedGeneration", 0) >= row["metadata"]["generation"]
        and all(
            status.get(key) == row["spec"]["replicas"]
            for key in ("replicas", "readyReplicas", "updatedReplicas", "availableReplicas")
        )
    )


def validate_record(record, sha, env=os.environ):
    release.validate_receipt(record, env)
    release.require(record["sourceSha"] == sha, "Receipt source does not match the tested checkout")


def release_tag(run_id, attempt):
    release.require(
        all(type(n) is int and n > 0 for n in (run_id, attempt)), "Invalid run identity"
    )
    return f"{TAG_PREFIX}v1.{run_id}.{attempt}"


def hook_owners(selected):
    if OPS not in selected and RUNNER not in selected:
        return {}
    return {"prepare": OPS if OPS in selected else RUNNER,
            "resume": RUNNER if RUNNER in selected else OPS}


def service_overlay(source, checkout, name, stamp, hooks):
    """Keep the tested Base and Overlay paths. Only the tag receives release-specific inputs."""
    path = f"{EKS_OVERLAYS}/{name}"
    files = {key: value for key, value in source.items()
             if key.startswith((f"{APP_PATH}/base/{name}/", path + "/"))}
    key = path + "/kustomization.yaml"
    config = yaml.safe_load((checkout / key).read_text())  # Includes the verified image digest.
    config["patches"].append({"patch": yaml.safe_dump(stamp, sort_keys=False)})
    if name == OPS:
        # The prepare hook runs the migration. Never run the standalone migration as well.
        config["patches"].append({"patch": yaml.safe_dump({
            "apiVersion": "batch/v1", "kind": "Job", "$patch": "delete",
            "metadata": {"name": "ops-service-migrate", "namespace": "govbiz-msa"},
        })})
    if hooks:
        config["resources"].append("hooks.yaml")
        files[path + "/hooks.yaml"] = yaml.safe_dump_all(hooks, sort_keys=False).encode()
    files[key] = yaml.safe_dump(config, sort_keys=False).encode()
    return files


def bundle(root, record, tag, kubectl="kubectl"):
    """Validate cross-service constraints, then check exactly what each Application will render."""
    sha = record["sourceSha"]
    selected = record["selection"]["deploy"]
    source = tracked_files(root, sha, SOURCE_PATHS)
    with tempfile.TemporaryDirectory(prefix="govbiz-eks-render-") as directory:
        checkout = Path(directory).resolve()
        write_files(checkout, source)
        workloads, settings = render_apps(checkout, "eks", record["images"], kubectl)
        managed = public_environment(settings)
        release.require(
            all(minimum >= 2 for minimum, _ in replica_bounds(settings).values()),
            "EKS distributed HTTP services require at least two replicas for rolling updates",
        )
        budgets = workloads.pop("disruption-budgets")
        for budget in budgets:
            owner = budget["spec"]["selector"]["matchLabels"]["app.kubernetes.io/name"]
            workloads[owner].append(budget)
        ops = workloads[OPS]
        migration = next(r for r in ops if r["kind"] == "Job")
        ops.remove(migration)
        owners = hook_owners(selected)
        if owners:
            for hook in deployment_hooks(migration, tag, "argo_release"):
                phase = hook["metadata"]["name"].removeprefix(OPS + "-release-")
                owner = owners[phase]
                hook["metadata"]["name"] = owner + "-release-" + phase
                workloads[owner].append(hook)

        result = {"release-record.json": encoded({**record, "tag": tag})}
        for name in selected:
            rows = workloads[name]
            deployment = next(row for row in rows if row["kind"] == "Deployment")
            jobs = [row for row in rows if row["kind"] == "Job"]
            annotations = {"govbiz.io/source-sha": sha}
            for row in [deployment, *jobs]:
                template = row["spec"]["template"]
                template.setdefault("metadata", {}).setdefault("annotations", {}).update(annotations)
            metadata = {"name": name, "namespace": deployment["metadata"]["namespace"]}
            if "LANGFUSE_ENVIRONMENT" in managed[name]:
                metadata["annotations"] = {"govbiz.io/langfuse-environment": managed[name]["LANGFUSE_ENVIRONMENT"]}
                deployment["metadata"].setdefault("annotations", {}).update(metadata["annotations"])
            stamp = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": metadata,
                     "spec": {"template": {"metadata": {"annotations": annotations}}}}
            result.update(service_overlay(source, checkout, name, stamp, jobs))
        resources = [row for rows in workloads.values() for row in rows]
        validate_rendered_runtime(resources, git_references(settings["runtime"]), settings, selected)

    # No other checkout files may be needed to resolve relative Kustomize references.
    with tempfile.TemporaryDirectory(prefix="govbiz-eks-tag-") as directory:
        checkout = Path(directory).resolve()
        write_files(checkout, result)
        for name in selected:
            rendered = build(checkout / EKS_OVERLAYS / name, kubectl)
            release.require(sorted(map(encoded, rendered)) == sorted(map(encoded, workloads[name])),
                            "Service overlay differs from validated resources: " + name)
    return result


def kube(namespace, *args):
    optional = args[0] == "deployment" or (args[0] == "application" and bootstrap_release())
    output = release.run(
        "kubectl", "--request-timeout=20s", "-n", namespace, "get", *args,
        *(["--ignore-not-found"] if optional else []), "-o", "json", capture_output=True,
    ).stdout
    # kubectl only suppresses NotFound. Permission and transport errors still raise.
    if optional and not output.strip():
        return None
    return json.loads(output)


def connect():
    release.authority()
    _, region, cluster = release.settings()
    release.require(bool(os.environ.get("KUBECONFIG")), "Use a dedicated release kubeconfig")
    release.run(
        "aws",
        "eks",
        "update-kubeconfig",
        "--name",
        cluster,
        "--region",
        region,
        "--kubeconfig",
        os.environ["KUBECONFIG"],
        capture_output=True,
    )


def check_application(app, settings=None):
    settings = read_settings() if settings is None else settings
    service = next((k for k, v in APPS.items() if v == app["metadata"]["name"]), None)
    release.require(service is not None, "Unexpected Argo application target")
    name = APPS[service]
    ignores = [r for r in replica_ignores(settings) if r["name"] == service]
    spec = app["spec"]
    source = spec.get("source", {})
    release.require(
        not spec.get("sources")
        and isinstance(source, dict)
        and set(source) == {"repoURL", "path", "tagPrefix", "targetRevision"},
        "Argo source overrides must not replace the tested Git inputs",
    )
    release.require(
        app["metadata"]["name"] == name and app["metadata"].get("namespace") == "argocd"
        and spec.get("project") == name
        and spec.get("destination")
        == {"server": "https://kubernetes.default.svc", "namespace": "govbiz-evaluation" if service == RUNNER else "govbiz-msa"},
        "Unexpected Argo application target",
    )
    release.require(
        source.get("repoURL") == Fork(release.SOURCE).url
        and source.get("path") == f"{EKS_OVERLAYS}/{service}"
        and source.get("tagPrefix") == name + "/"
        and re.fullmatch(r">=1\.(?:0|[1-9][0-9]*)\.0 <2\.0\.0", source.get("targetRevision") or ""),
        "Unexpected Argo source",
    )
    release.require(
        spec.get("syncPolicy", {}).get("automated")
        == {"enabled": True, "prune": False, "selfHeal": False}
        and spec.get("syncPolicy", {}).get("syncOptions")
        == ["FailOnSharedResource=true"] + (["RespectIgnoreDifferences=true"] if ignores else [])
        and spec.get("ignoreDifferences", []) == ignores,
        "Unexpected Argo sync policy",
    )
    values = git_references(settings["runtime"])
    check_runtime_values(values, settings)
    return values


def bootstrap_release():
    if os.environ.get("EKS_RELEASE_TARGET") != "bootstrap":
        return False
    release.require(os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch",
                    "First release requires explicit dispatch")
    return True


def check_installation(settings, services=ORDER):
    """Compare the Application to live workloads before build and again before tag publication."""
    bounds = replica_bounds(settings)
    initial = bootstrap_release()
    for service in services:
        name = APPS[service]
        app = kube("argocd", "application", name)
        if initial:
            release.require(app is None, "First release requires an absent Application")
            app = yaml.safe_load((DECLARATIONS / service / f"{name}.yaml").read_text())
        values = check_application(app, settings)
        release.require(app["metadata"]["name"] == name, "Unexpected Argo application target")
        release.require(not app.get("operation") and
                        app.get("status", {}).get("operationState", {}).get("phase") != "Running",
                        "Finish the existing Argo operation before publishing another release")
    targets = [target for target in release.TARGETS if target[1] in services]
    rows = [kube(ns, "deployment", name) for ns, name, _ in targets]
    if initial:
        release.require(not any(rows), "First release requires all five Deployments absent")
        return values
    release.require(all(rows), "Incomplete installation; inspect Argo CD before publishing")
    managed = public_environment(settings)
    for (_, name, _), row in zip(targets, rows, strict=True):
        release.require(
            running_replicas(row, bounds),
            "A stopped or out-of-bounds workload must not be changed by a release",
        )
        template = row["spec"]["template"]
        pod = template["spec"]
        selector = node_selector(settings, name)
        config = values[name]
        switching = name == "evaluation-runner" and any(
            item.get("name") == "LLMOPS_LIVE_ENABLED" and item.get("value") != managed[name]["LLMOPS_LIVE_ENABLED"]
            for item in pod["containers"][0]["env"]
        )
        if pod.get("nodeSelector") != selector or switching:
            # Only the last deployed Git revision can authorize the old selector or OpenAI binding.
            revision = template.get("metadata", {}).get("annotations", {}).get("govbiz.io/source-sha", "")
            release.require(re.fullmatch(r"[a-f0-9]{40}", revision), "Installed placement differs")
            try:
                previous = read_settings(ROOT, revision)
            except (subprocess.CalledProcessError, ValueError, KeyError) as exc:
                raise ValueError("Installed placement differs; verify the previous source revision") from exc
            selector = node_selector(previous, name)
            if switching:
                old = previous["runtime"][name]
                old_flag = old["env"]["LLMOPS_LIVE_ENABLED"]
                release.require(
                    old_flag != managed[name]["LLMOPS_LIVE_ENABLED"] and
                    [item for item in pod["containers"][0]["env"] if item["name"] == "LLMOPS_LIVE_ENABLED"]
                    == [{"name": "LLMOPS_LIVE_ENABLED", "value": old_flag}],
                    "Installed live evaluation mode differs from its source revision",
                )
                # All other Secret references and the PVC must still match the target overlay.
                release.require(
                    [e for e in old["references"] if e["name"] != "OPENAI_API_KEY"]
                    == [e for e in config["env"] if e["name"] != "OPENAI_API_KEY"],
                    "Runner Secret references differ from the previous release",
                )
                config = {**config, "env": old["references"]}
        release.require(
            runtime_matches(pod, config, managed[name], selector),
            "Installed environment, placement or results PVC differs from the Git overlay",
        )
        if name == "core-service":
            release.require(
                [item for item in row["spec"]["template"]["spec"]["containers"][0].get("env", [])
                 if item.get("name") == DOCUMENT_JOBS_FLAG]
                == [{"name": DOCUMENT_JOBS_FLAG, "value": "true"}],
                "Wait for Core document jobs to be enabled before publishing",
            )
        release.require(
            not row["metadata"].get("annotations", {}).get("govbiz.io/release-in-progress"),
            "Recover the unfinished direct deployment before GitOps",
        )
    return values


def preflight():
    connect()
    check_installation(read_settings())
    forbidden = []
    for namespace, name, _ in release.TARGETS:
        for verb in ("patch", "update", "delete"):
            forbidden.extend(
                (namespace, verb, "deployment/" + name, subresource)
                for subresource in (None, "scale")
            )
    for namespace in ("govbiz-msa", "govbiz-evaluation"):
        forbidden.extend(
            [(namespace, "create", "jobs", None), (namespace, "create", "pods", "exec")]
        )
    forbidden.extend(
        ("argocd", verb, "applications.argoproj.io/" + app_name, None)
        for app_name in APPS.values() for verb in ("patch", "update", "delete")
    )
    for namespace, verb, resource, subresource in forbidden:
        # kubectl exits 1 for a denied request, which is the required result here.
        result = subprocess.run(
            [
                "kubectl",
                "--request-timeout=20s",
                "-n",
                namespace,
                "auth",
                "can-i",
                verb,
                resource,
                *(["--subresource=" + subresource] if subresource else []),
            ],
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        release.require(
            result.returncode == 1 and result.stdout.strip() == "no",
            "Remove the CodeBuild workload write permissions before GitOps activation",
        )


def public_matches(container, managed):
    return all(
        [item for item in container.get("env", []) if item.get("name") == key]
        == [{"name": key, "value": value}]
        for key, value in managed.items()
    )


def validate_rendered_runtime(resources, values, settings, selected=ORDER):
    """Check the exact manifests that Argo CD reads from the tag."""
    managed = public_environment(settings)
    check_eks_runner(resources, settings["runtime"])
    hooks = {owner + "-release-" + phase for phase, owner in hook_owners(selected).items()}
    expected = {("Deployment", name) for name in WORKLOADS} | {("Job", name) for name in hooks}
    for row in resources:
        kind, name = row["kind"], row["metadata"]["name"]
        if kind not in ("Deployment", "Job"):
            continue
        release.require((kind, name) in expected, "Unexpected workload in the rendered release")
        expected.remove((kind, name))
        service = OPS if kind == "Job" else name
        config = {**values[service], **values.get(name, {})}
        public = managed.get(service, {})
        pod = row["spec"]["template"]["spec"]
        release.require(
            runtime_matches(pod, config, public, node_selector(settings, service))
            and all(public_matches(container, public) for container in pod["containers"]),
            "The release must preserve env, placement and results PVC for all apps and hooks",
        )
    release.require(not expected, "Missing workload or hook in the rendered release")


def rendered_inputs(sha):
    """Group overlay output by owner, including replacements and shared patches."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        write_files(root, tracked_files(ROOT, sha, SOURCE_PATHS))
        rows = build(root / EKS_OVERLAYS)
    result = {name: [] for name in ORDER}
    for row in rows:
        name = row["metadata"]["name"]
        if row["kind"] == "Job":
            name = OPS
        elif row["kind"] == "PodDisruptionBudget":
            name = row["spec"]["selector"]["matchLabels"]["app.kubernetes.io/name"]
        result[name].append(row)
    return result


def live_baseline(ns, name, mapping):
    status = kube("argocd", "application", APPS[name])["status"]
    sync = status["sync"]
    revision = sync["revision"]
    release.require(sync["status"] == "Synced" and status["health"]["status"] == "Healthy"
                    and re.fullmatch("[0-9a-f]{40}", revision)
                    and status["operationState"]["phase"] == "Succeeded",
                    "Recover the previous release before deploying " + name)
    previous = json.loads(git_bytes(ROOT, "show", revision + ":release-record.json"))
    release.validate_receipt(previous)
    release.require(name in previous["selection"]["deploy"], "Unexpected service release")
    template = kube(ns, "deployment", name)["spec"]["template"]
    live = {c["name"]: c["image"] for c in template["spec"]["containers"]}
    release.require(template["metadata"]["annotations"]["govbiz.io/source-sha"] == previous["sourceSha"]
                    and all(live.get(c) == previous["images"][image] for c, image in mapping.items()),
                    "Live Deployment differs from the published revision: " + name)
    return revision, previous


def selection(sha):
    if bootstrap_release():
        return dict(sourceSha=sha, build=list(ORDER), deploy=list(ORDER), reuse={})
    builds, deploy, reuse, baselines, installed = [], [], {}, {}, {}
    rendered = {sha: rendered_inputs(sha)}
    for ns, name, mapping in release.TARGETS:
        revision, previous = live_baseline(ns, name, mapping)
        base = previous["sourceSha"]
        baselines[name] = revision
        installed[name] = previous["images"][name]
        if git_bytes(ROOT, "diff", "--name-only", base, sha, "--", *release.build_paths(name)):
            builds.append(name)
            deploy.append(name)
        else:
            reuse[name] = previous["images"][name]
            if base not in rendered:
                rendered[base] = rendered_inputs(base)
            if rendered[base][name] != rendered[sha][name]:
                deploy.append(name)
    return dict(sourceSha=sha, build=builds, deploy=[n for n in ORDER if n in deploy],
                reuse=reuse, baselines=baselines, installed=installed)


def point_services(record, services, *, before_push=None):
    """Never move a published tag. Bootstrap publishes all pointers before registration."""
    version = record["tag"].removeprefix(TAG_PREFIX)
    revision = record["gitopsRevision"]
    release.require(re.fullmatch(r"v1\.[1-9][0-9]*\.[1-9][0-9]*", version)
                    and re.fullmatch("[0-9a-f]{40}", revision), "Invalid service release")
    url = Fork(release.SOURCE).url
    release.require(set(services) <= set(record["selection"]["deploy"]), "Unselected service tag")
    stored = json.loads(git_bytes(ROOT, "show", revision + ":release-record.json"))
    release.require(stored == {key: value for key, value in record.items() if key != "gitopsRevision"},
                    "Release receipt differs from the published commit")
    refs = [f"{revision}:refs/tags/{APPS[n]}/{version}" for n in services]
    if before_push:
        before_push(services)
    else:
        release.check(record["sourceSha"])
    git_bytes(ROOT, "push", "--atomic", url, *refs)


def check_checkout(sha):
    release.require(
        os.environ.get("GITHUB_ACTIONS") == "true"
        and git_bytes(ROOT, "rev-parse", "HEAD").decode().strip() == sha,
        "Publish from the tested Actions checkout",
    )


def check_images(record):
    for name in record["selection"]["build"]:
        release.require(
            record["images"][name].endswith(
                "@" + str(release.digest("govbiz-demo/" + name, "git-" + record["sourceSha"]))
            ),
            "ECR receipt differs from the published immutable image",
        )


def confirm_ci(sha, checks):
    confirmed = []
    release.check(sha, evidence=confirmed)
    release.require(confirmed == checks, "Required CI evidence changed before tag publication")


def publish(sha, receipt, kubectl="kubectl"):
    """Publish the complete first install before bootstrap registers any service."""
    checks = []
    release.check(sha, evidence=checks)
    check_checkout(sha)
    record = json.loads(receipt.read_text())
    validate_record(record, sha)
    tag = release_tag(int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"]))
    plan = record["selection"]
    release.require(plan == selection(sha), "Service selection changed during the build")
    release.require(all(record["images"][name] == image for name, image in plan["reuse"].items()),
                    "Reused digest differs from the live service release")
    if not plan["deploy"]:
        print("No EKS workload inputs changed.")
        return
    files = bundle(ROOT, record, tag, kubectl)
    files["source-checks.json"] = encoded(checks)

    def recheck():
        check_images(record)
        settings = read_settings(ROOT, sha)
        check_installation(settings)
        confirm_ci(sha, checks)

    revision = publish_tag(
        ROOT, Fork(release.SOURCE), sha, tag, files, recheck, tag_prefix=TAG_PREFIX
    )
    if bootstrap_release():
        point_services({**record, "tag": tag, "gitopsRevision": revision}, plan["deploy"])
    receipt.write_text(
        json.dumps({**record, "tag": tag, "gitopsRevision": revision}, indent=2) + "\n"
    )
    print("Published immutable EKS release: " + tag)


def synced(app, record, deployments, settings=None):
    settings = read_settings() if settings is None else settings
    bounds = replica_bounds(settings)
    values = check_application(app, settings)
    status = app.get("status", {})
    revision = record["gitopsRevision"]
    operation = status.get("operationState", {})
    if operation.get("syncResult", {}).get("revision") == revision and operation.get("phase") in {
        "Failed",
        "Error",
    }:
        raise ValueError("Argo sync failed; inspect hooks before retrying")
    if (
        status.get("sync", {}).get("status") != "Synced"
        or status.get("sync", {}).get("revision") != revision
        or status.get("health", {}).get("status") != "Healthy"
        or app.get("operation")
        or operation.get("phase") != "Succeeded"
        or operation.get("syncResult", {}).get("revision") != revision
    ):
        return False
    hooks = {
        r.get("name"): r
        for r in operation["syncResult"].get("resources", [])
        if r.get("kind") == "Job"
    }
    selected = record["selection"]["deploy"]
    phases = hook_owners(selected)
    if any(hooks.get(owner + "-release-" + phase, {}).get("hookPhase") != "Succeeded"
           for phase, owner in phases.items() if owner in deployments):
        return False
    managed = public_environment(settings)
    for _, name, mapping in release.TARGETS:
        if name not in deployments:
            continue
        row = deployments[name]
        if not row or not deployment_ready(row, bounds):
            return False
        pod = row["spec"]["template"]
        if (
            pod.get("metadata", {}).get("annotations", {}).get("govbiz.io/source-sha")
            != record["sourceSha"]
        ):
            return False
        if not runtime_matches(pod["spec"], values[name], managed[name], node_selector(settings, name)):
            return False
        images = {c["name"]: c["image"] for c in pod["spec"]["containers"]}
        if any(c["name"] in mapping and not public_matches(c, managed.get(name, {}))
               for c in pod["spec"]["containers"]):
            return False
        if any(images.get(c) != record["images"][image] for c, image in mapping.items()):
            return False
    return True


def deployment_graph(selected, initial):
    """Bootstrap follows registration order. Only the shared evaluation hooks order updates."""
    graph = TopologicalSorter({name: () for name in selected})
    if initial:
        for previous, name in zip(selected, selected[1:]):
            graph.add(name, previous)
    elif OPS in selected and RUNNER in selected:
        graph.add(RUNNER, OPS)
    graph.prepare()
    return graph


def service_ready(name, record, settings):
    ns = next(ns for ns, service, _ in release.TARGETS if service == name)
    with diagnostic_stage("wait.application", APPS[name]):
        app = kube("argocd", "application", APPS[name])
        if app is None and bootstrap_release():
            return False
    with diagnostic_stage("wait.deployment", name):
        row = kube(ns, "deployment", name)
    with diagnostic_stage("wait.verify", APPS[name]):
        return app["metadata"]["name"] == APPS[name] and synced(app, record, {name: row}, settings)


def wait(sha, receipt, timeout=None):
    initial = bootstrap_release()
    if timeout is None:
        # Initial publication can precede platform readiness and both sync stages.
        timeout = 3900 if initial else 1200
    with diagnostic_stage("wait.receipt"):
        record = json.loads(receipt.read_text())
        validate_record(record, sha)
        selected = record["selection"]["deploy"]
        release.require(
            isinstance(selected, list) and selected == [name for name in ORDER if name in selected],
            "Invalid service selection",
        )
        if not selected:
            release.check(sha)
            return
        release.require(
            re.fullmatch(r"[a-f0-9]{40}", record.get("gitopsRevision", "")), "Missing GitOps revision"
        )
    with diagnostic_stage("wait.connect"):
        connect()
    with diagnostic_stage("wait.initial_ci"):
        release.check(sha)
    with diagnostic_stage("wait.settings"):
        settings = read_settings(ROOT, sha)
    rollout(record, settings, selected, initial, timeout)
    print(json.dumps({"event": "eks_gitops_checkpoint", "stage": "wait.argo_verified"}), flush=True)
    with diagnostic_stage("wait.final_ci"):
        release.check(sha)
    print("Argo CD verified the selected Deployments and their release hooks.")


def rollout(record, settings, selected, initial, timeout, *, before_push=None):
    sha = record["sourceSha"]
    graph = deployment_graph(selected, initial)
    active = []
    deadline = time.monotonic() + timeout
    with ThreadPoolExecutor(max_workers=len(selected)) as pool:
        while graph.is_active():
            ready = list(graph.get_ready())
            if not ready:
                time.sleep(15)
            with diagnostic_stage("wait.timeout"):
                if time.monotonic() >= deadline:
                    raise ValueError("Argo sync timed out; Vercel promotion is blocked")
            with diagnostic_stage("wait.source"):
                release.require(
                    release.gate.api(f"repos/{release.SOURCE}/git/ref/heads/main")["object"]["sha"] == sha,
                    "Source superseded while waiting for Argo CD",
                )
            if ready and not initial:
                with diagnostic_stage("wait.publish", ",".join(APPS[name] for name in ready)):
                    if before_push:
                        point_services(record, ready, before_push=before_push)
                    else:
                        point_services(record, ready)
            active.extend(ready)
            # Only read Kubernetes concurrently. Wait for all checks before publishing more tags.
            checks = {name: pool.submit(service_ready, name, record, settings) for name in active}
            for name, check in checks.items():
                if check.result():
                    graph.done(name)
                    active.remove(name)


def latest_services(names):
    """Read published tags even when Argo has not yet observed a successful Git push."""
    prefixes = {"refs/tags/" + APPS[name] + "/": name for name in names}
    refs = git_bytes(ROOT, "ls-remote", "--refs", Fork(release.SOURCE).url,
                     *(prefix + "v1.*" for prefix in prefixes))
    latest = {}
    for row in refs.decode().splitlines():
        revision, ref = row.split()
        prefix, version = ref.rsplit("/", 1)
        name = prefixes[prefix + "/"]
        match = re.fullmatch(r"v1\.([1-9]\d*)\.([1-9]\d*)", version)
        release.require(match and release.gate.valid_sha(revision), "Unexpected service tag")
        key = tuple(map(int, match.groups()))
        if name not in latest or key > latest[name][0]:
            latest[name] = (key, revision)
    release.require(set(latest) == set(names), "Missing service tag")
    return latest


def check_baselines(plan, names, version=None):
    latest = latest_services(names)
    for name in names:
        current, revision = latest[name]
        if revision != plan["baselines"][name]:
            raise GitOpsDiagnosticError("deploy.baseline", ValueError("Unobserved service tag"), APPS[name])
        if version:
            release.require(current < version, "A newer service tag already exists")


def pending_runner(sha, plan):
    """Recover the exact Ops release if its matching Runner tag was never published."""
    revision = plan["baselines"][OPS]
    previous = json.loads(git_bytes(ROOT, "show", revision + ":release-record.json"))
    selected = previous["selection"]
    if (selected["deploy"] != [OPS, RUNNER]
            or selected["baselines"][RUNNER] != plan["baselines"][RUNNER]):
        return None
    release.require(previous["sourceSha"] == sha and RUNNER in plan["deploy"] and OPS not in plan["deploy"]
                    and previous["images"][OPS] == plan["installed"][OPS],
                    "Incomplete evaluation release")
    validate_record(previous, sha)
    return {**previous, "gitopsRevision": revision}


def verify_deployed(sha, plan, records, settings):
    """Recheck previously successful services too when completing a partial release."""
    latest = latest_services(ORDER)
    for name in ORDER:
        revision = latest[name][1]
        if name in records:
            record = records[name]
            release.require(revision == record["gitopsRevision"], "Service tag changed during rollout")
        else:
            release.require(revision == plan["baselines"][name], "Previous service tag changed")
            record = json.loads(git_bytes(ROOT, "show", revision + ":release-record.json"))
            if record["sourceSha"] != sha:
                continue
            record["gitopsRevision"] = revision
        release.require(service_ready(name, record, settings), "Service changed before web promotion")


def deploy_group(sha, plan, images, checks, settings, retry, failed, evidence):
    # Unrelated live digests let the full overlay pass the same validation as bootstrap.
    # Only this group's manifests are written to its Git commit.
    selected = [name for name in ORDER if name in images]
    if retry:
        record = retry
        release.require(selected == [RUNNER] and images[RUNNER] == record["images"][RUNNER],
                        "Runner image changed after Ops publication")
    else:
        record = {
            "schema": 1, "repository": release.SOURCE, "sourceSha": sha,
            "account": os.environ["AWS_ACCOUNT_ID"], "region": os.environ["AWS_REGION"],
            "cluster": os.environ["EKS_CLUSTER_NAME"],
            "tag": release_tag(int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"])),
            "images": {**plan["installed"], **images},
            "selection": {
                "deploy": selected,
                "build": [name for name in selected if name in plan["build"]],
                "baselines": {name: plan["baselines"][name] for name in selected},
            },
        }
    validate_record(record, sha)
    group = record["selection"]["deploy"]
    manifest = {key: value for key, value in record.items() if key != "gitopsRevision"}
    payload = bundle(ROOT, manifest, record["tag"])
    payload["source-checks.json"] = encoded(checks)
    if retry:
        stored = tracked_files(ROOT, record["gitopsRevision"])
        # The same source may have passed CI again since the original Ops tag.
        stored.pop("source-checks.json")
        payload.pop("source-checks.json")
        release.require(stored == payload, "Runner release differs from the verified Ops commit")
    else:
        record["gitopsRevision"] = commit_tree(ROOT, payload, base=sha)

    def before_push(names):
        # Never require unrelated applications to be idle while they roll out.
        targets = list(group)
        if RUNNER in group and OPS not in group:
            targets.append(OPS)  # Runner-only hooks use the installed Ops image.
        check_installation(settings, targets)
        for ns, name, mapping in release.TARGETS:
            if name not in targets:
                continue
            revision, _ = live_baseline(ns, name, mapping)
            if name == OPS and names == [RUNNER] and OPS in group:
                release.require(revision == record["gitopsRevision"] and service_ready(OPS, record, settings),
                                "Verify the matching Ops release before starting Runner")
            else:
                release.require(revision == plan["baselines"][name], "Service changed during image build")
        version = tuple(map(int, record["tag"].removeprefix(TAG_PREFIX + "v1.").split(".")))
        # Verify Runner is still on its previous revision before pausing admission.
        check_baselines(plan, group if names == [OPS] else names, version)
        check_images(record)
        confirm_ci(sha, checks)
        release.require(not failed.is_set(), "Another release task failed")

    evidence.write_bytes(encoded(record))
    rollout(record, settings, selected, False, 1200, before_push=before_push)
    evidence.write_bytes(encoded({**record, "verified": selected}))
    return record


def deploy(sha, plan, receipt):
    """Start independent deployments from digest notifications without occupying push slots."""
    connect()
    check_checkout(sha)
    release.require(plan == selection(sha), "Service selection changed after preflight")
    if bootstrap_release():
        release.publish(sha, receipt, plan)
        publish(sha, receipt)
        wait(sha, receipt)
        return

    checks = []
    with diagnostic_stage("wait.initial_ci"):
        release.check(sha, evidence=checks)
    with diagnostic_stage("wait.settings"):
        settings = read_settings(ROOT, sha)
    check_baselines(plan, ORDER)
    retry = pending_runner(sha, plan)
    selected = plan["deploy"]
    pair = [name for name in (OPS, RUNNER) if name in selected]
    groups = [[name] for name in selected if name not in pair]
    if pair:
        groups.append(pair)

    failed = Event()
    lock = Lock()
    ready, tasks = {}, {}

    def run(group, images):
        try:
            with diagnostic_stage("deploy.group", APPS[group[0]]):
                return deploy_group(sha, plan, images, checks, settings,
                                    retry if group == [RUNNER] else None, failed,
                                    receipt.with_name("release-" + group[0] + ".json"))
        except Exception:
            failed.set()
            raise

    def image_ready(name, image):
        with lock:
            ready[name] = image
            group = pair if name in pair else [name]
            if not failed.is_set() and all(n in ready for n in group):
                tasks[group[0]] = pool.submit(run, group, {n: ready[n] for n in group})

    with ThreadPoolExecutor(max_workers=max(1, len(groups))) as pool:
        try:
            release.publish(sha, receipt, plan, on_ready=image_ready, failed=failed)
        except Exception:
            failed.set()
            raise
        records = {key: task.result() for key, task in tasks.items()}
    release.require(set(records) == {g[0] for g in groups}, "Incomplete service publication")
    verify_deployed(sha, plan, {name: records[g[0]] for g in groups for name in g}, settings)
    print(json.dumps({"event": "eks_gitops_checkpoint", "stage": "wait.argo_verified",
                      "services": selected}), flush=True)
    with diagnostic_stage("wait.final_ci"):
        confirm_ci(sha, checks)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("preflight", "deploy"))
    parser.add_argument("--sha")
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--plan", type=Path)
    args = parser.parse_args()
    with diagnostic_stage(args.command):
        if args.command == "preflight":
            preflight()
            plan = selection(args.sha)
            args.plan.write_bytes(encoded(plan))
            print(json.dumps({key: plan[key] for key in ("build", "deploy")}))
        else:
            deploy(args.sha, json.loads(args.plan.read_text()), args.receipt)


def cli():
    try:
        main()
    except GitOpsDiagnosticError as error:
        print(str(error), file=sys.stderr, flush=True)
        return 1
    except Exception as error:
        print(json.dumps(failure_diagnostic("cli", error), sort_keys=True), file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(cli())
