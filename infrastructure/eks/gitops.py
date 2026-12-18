"""Publish tested EKS manifests to Git; observe Argo CD without changing workloads."""

# CLI entry point imports the existing deployment tools from their source directories.

import argparse
import copy
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "infrastructure/eks"))
import deploy
import release
from ops_traces import TRACE_ENV, LANGFUSE_ORIGIN

sys.path.insert(0, str(ROOT))
from infrastructure.gitops.scripts.release.app_manifests import (
    APP_PATH, HOOKS, build, overlay_values, release_files, render_apps, render_release,
    git_references, runtime_settings, synced_version,
)
from infrastructure.gitops.scripts.release.deployment_candidate import (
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
    runtime_values,
)
from repository import Fork

NAME = "govbiz-eks"
TAG_PREFIX = "govbiz-eks/"
WORKLOADS = tuple(name for _, name, _ in deploy.TARGETS)
SOURCE_PATHS = (APP_PATH,)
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


def check_runtime_values(values, settings, *, legacy=False):
    """Validate the Git overlay or the previous Helm installation during migration."""
    managed = public_environment(settings)
    release.require(
        isinstance(values, dict) and set(WORKLOADS) <= values.keys() <= set(WORKLOADS + HOOKS),
        "Missing service environment or unknown workload",
    )
    for name, config in values.items():
        service = "ops-service" if name in HOOKS else name
        fields = {"env", "nodeSelector"} if legacy else {"env"}
        if name == "evaluation-runner":
            fields.add("existingClaim")
        release.require(
            isinstance(config, dict) and config.keys() <= fields,
            "Argo values must not override release images or commands",
        )
        permitted = [None, node_selector(settings, service)]
        if legacy and name in HOOKS:
            permitted.append({"govbiz.io/workload-pool": "observability"})
        release.require(
            config.get("nodeSelector") in permitted,
            "Argo node selector must preserve the configured workload boundary",
        )
        if name == "evaluation-runner":
            claim = config.get("existingClaim")
            release.require(
                isinstance(claim, str) and 0 < len(claim) <= 253
                and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", part)
                        for part in claim.split(".")),
                "Missing or invalid results PVC",
            )
        if name in HOOKS and "env" not in config:
            continue  # Pre-migration Helm hooks could inherit the Ops environment.
        env = config.get("env")
        error = OPS_TRACES_RUNTIME_ERROR if service == "ops-service" else "Missing service environment"
        release.require(isinstance(env, list) and env and all(isinstance(i, dict) for i in env), error)
        if service == "ops-service":
            for entry in TRACE_ENV[1:]:
                release.require(
                    [item for item in env if item.get("name") == entry["name"]] == [entry],
                    OPS_TRACES_RUNTIME_ERROR,
                )
            if not legacy:
                release.require(not any(i.get("name") == "LANGFUSE_BASE_URL" for i in env), OPS_TRACES_RUNTIME_ERROR)
        if not legacy:
            references(env, managed[service])
            release.require(all("valueFrom" in item for item in env), "Move literals to deployment-patch.yaml")
        else:
            runtime_environment(env, managed[service])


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
    settings = runtime_settings(build(root / APP_PATH / "overlays/eks"), "eks")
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
    deploy.validate(record, env)
    release.require(record["sourceSha"] == sha, "Receipt source does not match the tested checkout")


def release_tag(run_id, attempt):
    release.require(
        all(type(n) is int and n > 0 for n in (run_id, attempt)), "Invalid run identity"
    )
    return f"{TAG_PREFIX}v1.{run_id}.{attempt}"


def bundle(root, record, tag, kubectl="kubectl"):
    """Use only tested Git blobs and pinned ECR images; never include live environment values."""
    sha = record["sourceSha"]
    source = tracked_files(root, sha, SOURCE_PATHS)
    files = {}
    with tempfile.TemporaryDirectory(prefix="govbiz-eks-render-") as directory:
        checkout = Path(directory).resolve()
        write_files(checkout, source)
        files, settings = render_apps(checkout, "eks", record["images"], kubectl)
        managed = public_environment(settings)
        bounds = replica_bounds(settings)
        release.require(
            all(minimum >= 2 for minimum, _ in bounds.values()),
            "EKS distributed HTTP services require at least two replicas for rolling updates",
        )
        ops = files["ops-service"]
        migration = next(r for r in ops if r["kind"] == "Job")
        ops.remove(migration)
        ops.extend(deployment_hooks(migration, tag, "argo_release"))
        for name, rows in files.items():
            for row in rows:
                if row["kind"] in ("Deployment", "Job"):
                    release.require(row["spec"]["template"]["spec"].get("nodeSelector") == node_selector(settings, name),
                                    "Rendered placement differs from deployment-patch.yaml")
                    row["spec"]["template"].setdefault("metadata", {}).setdefault(
                        "annotations", {}
                    )["govbiz.io/source-sha"] = sha
                    env = managed.get(name, {})
                    if row["kind"] == "Deployment" and "LANGFUSE_ENVIRONMENT" in env:
                        row["metadata"].setdefault("annotations", {})[
                            "govbiz.io/langfuse-environment"
                        ] = env["LANGFUSE_ENVIRONMENT"]
    result = release_files(files)
    result["release-record.json"] = encoded({**record, "tag": tag})
    return result


def installed_values(runtime, settings, *, migrating=False):
    """Check installed references against Git before handing workloads to Argo CD."""
    release.require(
        runtime.get("cluster") == "govbiz-eks.ap-southeast-2.eksctl.io",
        "Export the selected Sydney cluster, not a local cluster",
    )
    bounds = replica_bounds(settings)
    rows = runtime["items"]
    release.require(len(rows) == len(WORKLOADS), "Export only the five application Deployments")
    for row in rows:
        name = row["metadata"]["name"]
        release.require(name in WORKLOADS, "Unexpected workload")
        annotations = row["metadata"].get("annotations", {})
        release.require(
            not any(k.startswith("argocd.argoproj.io/") for k in annotations)
            or migrating and annotations.get("argocd.argoproj.io/tracking-id", "").startswith(NAME + ":"),
            "Existing Argo ownership requires an explicit handoff",
        )
        release.require(
            not annotations.get("govbiz.io/release-in-progress"),
            "Recover the unfinished direct deployment before adoption",
        )
        labels = {"app.kubernetes.io/name": name}
        if name in release.COMPONENTS[:-1]:
            labels["app.kubernetes.io/instance"] = name
        release.require(
            row["spec"]["selector"] == {"matchLabels": labels},
            "Immutable selector differs from the deployment contract",
        )
        release.require(
            row["spec"]["template"]["spec"].get("nodeSelector")
            == node_selector(settings, name),
            "Unexpected EKS workload placement",
        )
    managed = public_environment(settings)
    values = runtime_values(
        runtime, WORKLOADS, replica_bounds=bounds,
        managed_env=managed, require_free=not migrating,
    )
    for config in values.values():
        config.pop("nodeSelector", None)
    check_runtime_values(values, settings)
    if migrating:
        for row in rows:
            name = row["metadata"]["name"]
            for container in row["spec"]["template"]["spec"]["containers"]:
                for entry in container["env"]:
                    key = entry["name"]
                    if key in managed[name] and entry.get("value", "") != managed[name][key]:
                        raise ValueError(f"Installed {name} differs from deployment-patch.yaml: {key}")
    release.require(values == git_references(settings["runtime"]),
                    "Installed Secret references or results PVC differ from the EKS overlay")
    return values


def application(runtime=None, settings=None, *, first_run=0):
    settings = read_settings() if settings is None else settings
    ignores = replica_ignores(settings)
    if runtime is not None:
        installed_values(runtime, settings)  # Optional offline audit of an older installation.
    check_runtime_values(git_references(settings["runtime"]), settings)
    return [
        {
            "apiVersion": "argoproj.io/v1alpha1",
            "kind": "AppProject",
            "metadata": {"name": NAME, "namespace": "argocd"},
            "spec": {
                "sourceRepos": [Fork(release.SOURCE).url],
                "destinations": [
                    {"server": "https://kubernetes.default.svc", "namespace": n}
                    for n in ("govbiz-msa", "govbiz-evaluation")
                ],
                "clusterResourceWhitelist": [],
                "namespaceResourceWhitelist": [
                    {"group": g, "kind": k}
                    for g, k in (
                        ("apps", "Deployment"),
                        ("", "Service"),
                        ("batch", "Job"),
                        ("networking.k8s.io", "NetworkPolicy"),
                        ("autoscaling", "HorizontalPodAutoscaler"),
                    )
                ],
            },
        },
        {
            "apiVersion": "argoproj.io/v1alpha1",
            "kind": "Application",
            "metadata": {"name": NAME, "namespace": "argocd"},
            "spec": {
                "project": NAME,
                **({"ignoreDifferences": ignores} if ignores else {}),
                "destination": {
                    "server": "https://kubernetes.default.svc",
                    "namespace": "govbiz-msa",
                },
                "source": {
                    "repoURL": Fork(release.SOURCE).url,
                    "path": "release",
                    "tagPrefix": TAG_PREFIX,
                    "targetRevision": f">=1.{first_run}.0 <2.0.0",
                },
                "syncPolicy": {
                    "automated": {"enabled": True, "prune": False, "selfHeal": False},
                    "syncOptions": ["FailOnSharedResource=true"]
                    + (["RespectIgnoreDifferences=true"] if ignores else []),
                    "retry": {
                        "limit": 5,
                        "backoff": {"duration": "30s", "factor": 2, "maxDuration": "5m"},
                    },
                },
            },
        },
    ]


def kube(namespace, *args):
    optional = args[0] == "deployment"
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
    ignores = replica_ignores(settings)
    spec = app["spec"]
    source = spec.get("source", {})
    release.require(
        not spec.get("sources")
        and isinstance(source, dict)
        and set(source) == {"repoURL", "path", "tagPrefix", "targetRevision"},
        "Argo source overrides must not replace the tested Git inputs",
    )
    release.require(
        app["metadata"]["name"] == NAME and app["metadata"].get("namespace") == "argocd"
        and spec.get("project") == NAME
        and spec.get("destination")
        == {"server": "https://kubernetes.default.svc", "namespace": "govbiz-msa"},
        "Unexpected Argo application target",
    )
    release.require(
        source.get("repoURL") == Fork(release.SOURCE).url
        and source.get("path") == "release"
        and source.get("tagPrefix") == TAG_PREFIX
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


def migrate_kustomize(app, runtime, settings=None):
    """Convert a healthy legacy Application offline. Never apply or publish this private patch."""
    settings = read_settings() if settings is None else settings
    version = synced_version(app)
    candidate = copy.deepcopy(app)
    source = candidate["spec"]["source"]
    values = installed_values(runtime, settings, migrating=True)
    managed = public_environment(settings)
    if "helm" in source:
        helm = source.pop("helm")
        release.require(
            "kustomize" not in source and isinstance(helm, dict) and set(helm) == {"valuesObject"}
            and set(helm["valuesObject"]) == {"runtime"}, "Unexpected Helm source overrides",
        )
        previous = helm["valuesObject"]["runtime"]
        check_runtime_values(previous, settings, legacy=True)
    else:
        previous = overlay_values(source.pop("kustomize", {}), WORKLOADS, legacy=True)
    for name, original in previous.items():
        if name in HOOKS:
            if "env" in original:
                release.require(references(original["env"], managed["ops-service"]) == values["ops-service"]["env"],
                                "Hook references differ from the Ops overlay")
            continue
        expected = values[name]
        if "nodeSelector" in original:
            release.require(original["nodeSelector"] == node_selector(settings, name), "Installed placement differs")
        if name == "evaluation-runner":
            release.require(original.get("existingClaim") == expected["existingClaim"],
                            "Installed results PVC differs from the Application")
        if "env" in original:
            keys = managed.get(name, ())
            release.require(private_env(original["env"], keys) == private_env(expected["env"], keys),
                            "Installed environment differs from the Application")
    check_application(candidate, settings)
    return {
        "metadata": {"resourceVersion": version},
        "spec": {"source": {"helm": None, "kustomize": None}},
    }


def check_installation(settings):
    """Compare the Application to live workloads before build and again before tag publication."""
    bounds = replica_bounds(settings)
    app = kube("argocd", "application", NAME)
    values = check_application(app, settings)
    managed = public_environment(settings)
    release.require(
        not app.get("operation")
        and app.get("status", {}).get("operationState", {}).get("phase") != "Running",
        "Finish the existing Argo operation before publishing another release",
    )
    rows = [kube(ns, "deployment", name) for ns, name, _ in deploy.TARGETS]
    if all(row is None for row in rows):
        status = app.get("status", {})
        release.require(not status.get("history") and not status.get("operationState")
                        and status.get("sync", {}).get("status") != "Synced",
                        "Missing workloads after a previous sync; inspect Argo CD")
        return values
    release.require(all(rows), "Incomplete installation; inspect Argo CD before publishing")
    for (_, name, _), row in zip(deploy.TARGETS, rows):
        release.require(
            running_replicas(row, bounds),
            "A stopped or out-of-bounds workload must not be changed by a release",
        )
        template = row["spec"]["template"]
        pod = template["spec"]
        selector = node_selector(settings, name)
        if pod.get("nodeSelector") != selector:
            # A placement change must start from the previously released selector.
            revision = template.get("metadata", {}).get("annotations", {}).get("govbiz.io/source-sha", "")
            release.require(re.fullmatch(r"[a-f0-9]{40}", revision), "Installed placement differs")
            try:
                previous = read_settings(ROOT, revision)
            except (subprocess.CalledProcessError, ValueError, KeyError) as exc:
                raise ValueError("Installed placement differs; verify the previous source revision") from exc
            selector = node_selector(previous, name)
        release.require(
            runtime_matches(pod, values[name], managed[name], selector),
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
    for namespace, name, _ in deploy.TARGETS:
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
        ("argocd", verb, "applications.argoproj.io/" + NAME, None)
        for verb in ("patch", "update", "delete")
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


def validate_rendered_runtime(resources, values, settings):
    """Check the exact manifests that Argo CD reads from the tag."""
    managed = public_environment(settings)
    expected = {("Deployment", name) for name in WORKLOADS} | {("Job", name) for name in HOOKS}
    for row in resources:
        kind, name = row["kind"], row["metadata"]["name"]
        if kind not in ("Deployment", "Job"):
            continue
        release.require((kind, name) in expected, "Unexpected workload in the rendered release")
        expected.remove((kind, name))
        service = "ops-service" if name in HOOKS else name
        config = {**values[service], **values.get(name, {})}
        public = managed.get(service, {})
        pod = row["spec"]["template"]["spec"]
        release.require(
            runtime_matches(pod, config, public, node_selector(settings, service))
            and all(public_matches(container, public) for container in pod["containers"]),
            "The release must preserve env, placement and results PVC for all apps and hooks",
        )
    release.require(not expected, "Missing workload or hook in the rendered release")


def publish(sha, receipt, kubectl="kubectl"):
    checks = []
    release.check(sha, evidence=checks)
    release.require(
        os.environ.get("GITHUB_ACTIONS") == "true"
        and git_bytes(ROOT, "rev-parse", "HEAD").decode().strip() == sha,
        "Publish from the tested Actions checkout",
    )
    record = json.loads(receipt.read_text())
    validate_record(record, sha)
    tag = release_tag(int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"]))
    files = bundle(ROOT, record, tag, kubectl)
    files["source-checks.json"] = encoded(checks)

    def recheck():
        for name in release.COMPONENTS:
            release.require(
                record["images"][name].endswith(
                    "@" + str(release.digest("govbiz-demo/" + name, "git-" + sha))
                ),
                "ECR receipt differs from the published immutable image",
            )
        settings = read_settings(ROOT, sha)
        values = check_installation(settings)
        resources = render_release(files, kubectl=kubectl)
        validate_rendered_runtime(resources, values, settings)
        confirmed = []
        release.check(sha, evidence=confirmed)
        release.require(confirmed == checks, "Required CI evidence changed before tag publication")

    revision = publish_tag(
        ROOT, Fork(release.SOURCE), sha, tag, files, recheck, tag_prefix=TAG_PREFIX
    )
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
    if any(
        hooks.get("ops-service-release-" + phase, {}).get("hookPhase") != "Succeeded"
        for phase in ("prepare", "resume")
    ):
        return False
    managed = public_environment(settings)
    for _, name, mapping in deploy.TARGETS:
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


def wait(sha, receipt, timeout=1200):
    with diagnostic_stage("wait.receipt"):
        record = json.loads(receipt.read_text())
        validate_record(record, sha)
        release.require(
            re.fullmatch(r"[a-f0-9]{40}", record.get("gitopsRevision", "")), "Missing GitOps revision"
        )
    with diagnostic_stage("wait.connect"):
        connect()
    with diagnostic_stage("wait.initial_ci"):
        release.check(sha)
    with diagnostic_stage("wait.settings"):
        settings = read_settings(ROOT, sha)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with diagnostic_stage("wait.source"):
            release.require(
                release.gate.api(f"repos/{release.SOURCE}/git/ref/heads/main")["object"]["sha"] == sha,
                "Source superseded while waiting for Argo CD",
            )
        with diagnostic_stage("wait.application", NAME):
            app = kube("argocd", "application", NAME)
        deployments = {}
        for ns, name, _ in deploy.TARGETS:
            with diagnostic_stage("wait.deployment", name):
                deployments[name] = kube(ns, "deployment", name)
        with diagnostic_stage("wait.verify"):
            ready = synced(app, record, deployments, settings)
        if ready:
            print(
                json.dumps({"event": "eks_gitops_checkpoint", "stage": "wait.argo_verified"}),
                flush=True,
            )
            with diagnostic_stage("wait.final_ci"):
                release.check(sha)
            print("Argo CD synced the exact release; both hooks and all five Deployments succeeded.")
            return
        time.sleep(15)
    with diagnostic_stage("wait.timeout"):
        raise ValueError("Argo sync timed out; Vercel promotion is blocked")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=(
        "application", "migrate-kustomize", "preflight", "publish", "wait"
    ))
    parser.add_argument("--sha")
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--application", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with diagnostic_stage(args.command):
        if args.command == "application":
            if not args.output:
                parser.error("application requires --output")
            resources = application(json.loads(args.runtime.read_text()) if args.runtime else None)
            fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as out:
                yaml.safe_dump_all(resources, out, sort_keys=False)
            print("Prepared Git-based Argo configuration; cluster unchanged.")
        elif args.command == "migrate-kustomize":
            if not args.application or not args.runtime or not args.output:
                parser.error("migrate-kustomize requires --application, --runtime and --output")
            patch = migrate_kustomize(
                json.loads(args.application.read_text(encoding="utf-8")),
                json.loads(args.runtime.read_text(encoding="utf-8")),
            )
            fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(patch, out)
            print("Prepared private Application patch; cluster unchanged.")
        elif args.command == "preflight":
            preflight()
        elif args.command == "publish":
            connect()
            publish(args.sha, args.receipt)
        else:
            wait(args.sha, args.receipt)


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
