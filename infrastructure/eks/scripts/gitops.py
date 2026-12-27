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
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from functools import lru_cache
from graphlib import TopologicalSorter
from pathlib import Path
from threading import Event, Lock

import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "infrastructure/eks/scripts"))
import release
import rollback_watch

sys.path.insert(0, str(ROOT))
from infrastructure.release import schema_compatibility
from infrastructure.gitops.scripts.release import platform_release
from infrastructure.gitops.scripts.release.app_manifests import (
    APP_PATH, build, deployment_settings, eks_release_settings, git_references, image_transform, runtime_settings,
)
from infrastructure.gitops.scripts.release.deployment import commit_tree
from infrastructure.gitops.scripts.release.publication_inputs import (
    encoded,
    git_bytes,
    tracked_files,
    write_files,
)
from infrastructure.gitops.scripts.release.local_release import (
    deployment_hooks,
    has_extra_settings,
    publish_tag,
    results_claim,
    runtime_environment,
)
from repository import Fork

OPS = "ops-service"
RUNNER = "evaluation-runner"
RECOVERY_TAG = "govbiz.io/runner-recovery-tag"
EVALUATION_PEER = {OPS: RUNNER, RUNNER: OPS}
HTTP_SERVICES = (OPS, "catalog-service", "ai-service", "core-service")
ORDER = (*HTTP_SERVICES, RUNNER)
CANARY_SERVICES = ("core-service", "ai-service")
ROLLBACK_SERVICES = {"core-service", "catalog-service", "ai-service", OPS, RUNNER}
APPS = {service: "govbiz-" + service.removesuffix("-service") for service in ORDER}
DECLARATIONS = ROOT / "infrastructure/gitops/argocd/applications/eks/services"
TAG_PREFIX = "govbiz-eks/"
EKS_OVERLAYS = APP_PATH + "/overlays/eks"
SOURCE_PATHS = (EKS_OVERLAYS, *(f"{APP_PATH}/base/{name}" for name in ORDER))
DOCUMENT_JOBS_FLAG = "APPLICATION_DOCUMENT_JOBS_ENABLED"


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
            "Missing GitOps revision": "INVALID_RECEIPT_REVISION",
            "Source superseded while waiting for Argo CD": "SOURCE_SUPERSEDED",
            "Source superseded; deploy the latest tested main": "SOURCE_SUPERSEDED",
            "Main changed during CI verification": "SOURCE_SUPERSEDED",
            "Argo sync failed; inspect hooks before retrying": "ARGO_SYNC_FAILED",
            "Required platform is Degraded": "PLATFORM_DEGRADED",
            "Required platform is Progressing": "PLATFORM_PROGRESSING",
            "Required platform is Missing": "PLATFORM_MISSING",
            "Required platform is Suspended": "PLATFORM_SUSPENDED",
            "Required platform is Unknown": "PLATFORM_UNKNOWN",
            "Argo sync timed out; Vercel promotion is blocked": "ARGO_SYNC_TIMEOUT",
            "Joint rollback verified; deployment remains failed": "JOINT_ROLLBACK_VERIFIED",
            "Joint rollback checkpoint changed": "JOINT_ROLLBACK_CONFLICT",
            "Rollback verified; deployment remains failed": "ROLLBACK_VERIFIED",
            "Gateway restored; web promotion blocked": "ROLLBACK_VERIFIED",
            "Rollback checkpoint changed": "ROLLBACK_CONFLICT",
            "Rollback timed out": "ROLLBACK_TIMEOUT",
            "Previous ECR image is unavailable": "ROLLBACK_IMAGE_UNAVAILABLE",
            "Rollback settings differ from the installed release": "ROLLBACK_CONFIG_MISMATCH",
            "Deployment changed during rollback": "ROLLBACK_SUPERSEDED",
            "Recovery tag superseded": "ROLLBACK_SUPERSEDED",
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
    return {name: service["env"] for name, service in settings["runtime"].items()}


def bindings_match(pod, config):
    """Check that tag generation preserved the CI-approved Git bindings."""
    runner = "existingClaim" in config
    if has_extra_settings(pod, runner):
        return False
    if runner and results_claim(pod) != config["existingClaim"]:
        return False
    for container in pod["containers"]:
        env = runtime_environment(container.get("env", []), ())
        if [entry for entry in env if "valueFrom" in entry] != config["env"]:
            return False
    return True


@lru_cache(maxsize=8)
def source_files(root, sha):
    return tracked_files(root, sha, SOURCE_PATHS)


def release_settings(root=None, sha=None):
    root = root or ROOT
    if sha:
        files = source_files(root, sha)
        return eks_release_settings(lambda path: files[f"{EKS_OVERLAYS}/{path}"])
    return eks_release_settings(lambda path: (root / EKS_OVERLAYS / path).read_bytes())


def service_files(source, name):
    prefixes = (f"{APP_PATH}/base/{name}/", f"{EKS_OVERLAYS}/{name}/")
    return {key: value for key, value in source.items() if key.startswith(prefixes)}


@lru_cache(maxsize=16)
def render_source(name, files, kubectl):
    """Cache an immutable service input across tags, independent of unrelated changes."""
    with tempfile.TemporaryDirectory(prefix="govbiz-eks-source-") as directory:
        checkout = Path(directory).resolve()
        write_files(checkout, dict(files))
        return build(checkout / EKS_OVERLAYS / name, kubectl)


def source_inputs(root, sha, selected, kubectl, *, hook_sha=None):
    source = source_files(root, sha)
    required = list(selected)
    if RUNNER in selected and OPS not in selected:
        # Both Runner hooks inherit the Ops migration Job, never the Runner environment.
        required.append(OPS)
    grouped = {}
    for name in required:
        inputs = source_files(root, hook_sha) if name == OPS and hook_sha else source
        files = tuple(sorted(service_files(inputs, name).items()))
        grouped[name] = render_source(name, files, kubectl)
    rows = [row for resources in grouped.values() for row in resources]
    return source, grouped, deployment_settings(rows, "eks", expected_services=required)


def read_settings():
    """Initial bootstrap needs the complete settings to provision Secrets and storage."""
    return runtime_settings(build(ROOT / EKS_OVERLAYS), "eks")


def node_selector(settings, name):
    return settings["runtime"][name]["nodeSelector"]


def validate_record(record, sha, env=os.environ):
    release.validate_receipt(record, env)
    release.require(record["sourceSha"] == sha, "Receipt source does not match the tested checkout")


def release_tag(run_id, attempt):
    release.require(
        all(type(n) is int and n > 0 for n in (run_id, attempt)), "Invalid run identity"
    )
    return f"{TAG_PREFIX}v1.{run_id}.{attempt}"


def hook_owners(selected, *, paired_recovery=False):
    if paired_recovery:
        # Each recovery tag retains its own source SHA even when the hooks span two apps.
        return {(OPS,): {"prepare": OPS}, (RUNNER,): {"resume": RUNNER}}[tuple(selected)]
    if OPS not in selected and RUNNER not in selected:
        return {}
    return {"prepare": OPS if OPS in selected else RUNNER,
            "resume": RUNNER if RUNNER in selected else OPS}


def service_overlay(source, image, name, stamp, hooks):
    """Keep the tested Base and Overlay paths. Only the tag receives release-specific inputs."""
    path = f"{EKS_OVERLAYS}/{name}"
    files = service_files(source, name)
    key = path + "/kustomization.yaml"
    config = yaml.safe_load(source[key])
    config["images"] = [image_transform(name, image)]
    # Stamp the Deployment before the Canary JSON patch changes its GVK.
    config["patches"].insert(1 if name in CANARY_SERVICES else len(config["patches"]),
                             {"patch": yaml.safe_dump(stamp, sort_keys=False)})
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
    """Render only the selected tag directories and compare them to the pinned source."""
    sha = record["sourceSha"]
    selected = record["selection"]["deploy"]
    images = record["images"]
    recovery = record.get("rollback", {}) if selected in ([OPS], [RUNNER]) else {}
    source, grouped, settings = source_inputs(root, sha, selected, kubectl,
                                              hook_sha=recovery.get("opsSource", recovery.get("failedSource")) if selected == [RUNNER] else None)
    workloads = {
        name: deepcopy([row for row in grouped[name] if row["kind"] != "Job"])
        for name in selected
    }
    paired = recovery.get("paired", False)
    owners = hook_owners(selected, paired_recovery=paired)
    if owners:
        # Runner-only releases use the installed Ops image, even without an Ops overlay in the tag.
        migration = next(row for row in grouped[OPS] if row["kind"] == "Job")
        for hook in deployment_hooks(migration, recovery.get("admissionTag", tag), "argo_release"):
            phase = hook["metadata"]["name"].removeprefix(OPS + "-release-")
            if phase not in owners:
                continue
            owner = owners[phase]
            hook["metadata"]["name"] = owner + "-release-" + phase
            container = hook["spec"]["template"]["spec"]["containers"][0]
            container["image"] = images[OPS]
            # The installed Ops image already supports this drain-only mode. Never run
            # bootstrap_ops or migrate the DB using an older release during recovery.
            if phase == "prepare" and (owner == RUNNER or recovery):
                container["command"].append("--runner-only")
            workloads[owner].append(hook)

    result = {"release-record.json": encoded({**record, "tag": tag})}
    for name, rows in workloads.items():
        deployment = next(row for row in rows if row["kind"] == workload_kind(name))
        for container in deployment["spec"]["template"]["spec"]["containers"]:
            container["image"] = images[name]
        jobs = [row for row in rows if row["kind"] == "Job"]
        annotations = {"govbiz.io/source-sha": sha}
        for row in [deployment, *jobs]:
            template = row["spec"]["template"]
            template.setdefault("metadata", {}).setdefault("annotations", {}).update(annotations)
        metadata = {"name": name, "namespace": deployment["metadata"]["namespace"]}
        env = settings["runtime"][name]["env"]
        if "LANGFUSE_ENVIRONMENT" in env:
            metadata["annotations"] = {"govbiz.io/langfuse-environment": env["LANGFUSE_ENVIRONMENT"]}
        if recovery:
            # PreSync can fail before the workload changes. Force a sync without restarting the Pod.
            metadata.setdefault("annotations", {})[recovery_marker(name)] = tag
        if "annotations" in metadata:
            deployment["metadata"].setdefault("annotations", {}).update(metadata["annotations"])
        stamp = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": metadata,
                 "spec": {"template": {"metadata": {"annotations": annotations}}}}
        result.update(service_overlay(source, images[name], name, stamp, jobs))

    resources = []
    # No other checkout files may be needed to resolve relative Kustomize references.
    with tempfile.TemporaryDirectory(prefix="govbiz-eks-tag-") as directory:
        checkout = Path(directory).resolve()
        write_files(checkout, result)
        for name in selected:
            rendered = build(checkout / EKS_OVERLAYS / name, kubectl)
            release.require(sorted(map(encoded, rendered)) == sorted(map(encoded, workloads[name])),
                            "Service overlay differs from validated resources: " + name)
            resources.extend(rendered)
    validate_rendered_runtime(resources, git_references(settings["runtime"]), settings, selected, paired_recovery=paired)
    return result


def workload_kind(name):
    return "Rollout" if name in CANARY_SERVICES else "Deployment"


def workload_resource(name):
    return "rollouts.argoproj.io" if name in CANARY_SERVICES else "deployment"


def kube(namespace, *args):
    optional = args[0] in ("deployment", "rollouts.argoproj.io") or (args[0] == "application" and bootstrap_release())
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
    account, region, cluster = release.settings()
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
    return account, region, cluster


def check_application(app):
    service = next((k for k, v in APPS.items() if v == app["metadata"]["name"]), None)
    release.require(service is not None, "Unexpected Argo application target")
    name = APPS[service]
    spec = app["spec"]
    source = spec.get("source", {})
    release.require(
        not spec.get("sources")
        and isinstance(source, dict)
        and set(source) == {"repoURL", "path", "tagPrefix", "targetRevision"},
        "Argo source overrides must not replace the tested Git inputs",
    )
    release.require(
        app["metadata"]["name"] == name and app["metadata"].get("namespace") == "govbiz-gitops"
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
        and spec.get("syncPolicy", {}).get("syncOptions") == ["FailOnSharedResource=true"]
        and not spec.get("ignoreDifferences"),
        "Unexpected Argo sync policy",
    )


def bootstrap_release():
    if os.environ.get("EKS_RELEASE_TARGET") != "bootstrap":
        return False
    release.require(os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch",
                    "First release requires explicit dispatch")
    return True


def check_installation(services=ORDER, *, snapshot=None):
    """Check registration, stopped workloads and release gates. Argo CD owns live drift."""
    initial = bootstrap_release()
    for service in services:
        name = APPS[service]
        app = kube("govbiz-gitops", "application", name)
        if initial:
            release.require(app is None, "First release requires an absent Application")
            app = yaml.safe_load((DECLARATIONS / service / f"{name}.yaml").read_text())
        if snapshot is not None:
            snapshot[name] = app
        check_application(app)
        release.require(app["metadata"]["name"] == name, "Unexpected Argo application target")
        release.require(not app.get("operation") and
                        app.get("status", {}).get("operationState", {}).get("phase") != "Running",
                        "Finish the existing Argo operation before publishing another release")
    targets = [target for target in release.TARGETS if target[1] in services]
    rows = [kube(ns, workload_resource(name), name) for ns, name, _ in targets]
    if initial:
        release.require(not any(rows), "First release requires all five workloads absent")
        return
    release.require(all(rows), "Incomplete installation; inspect Argo CD before publishing")
    for (_, name, _), row in zip(targets, rows, strict=True):
        if snapshot is not None:
            snapshot[name] = row
        desired = row["spec"].get("replicas")
        release.require(type(desired) is int and desired > 0, f"{name} is stopped or has no valid replica count")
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


def preflight(*, permissions_only=False):
    target = connect()
    snapshot = None if permissions_only else {}
    if not permissions_only:
        check_installation(snapshot=snapshot)
    forbidden = []
    for namespace, name, _ in release.TARGETS:
        for verb in ("patch", "update", "delete"):
            forbidden.extend(
                (namespace, verb, workload_resource(name) + "/" + name, subresource)
                for subresource in (None, "scale")
            )
    for namespace in ("govbiz-msa", "govbiz-evaluation"):
        forbidden.extend(
            [(namespace, "create", "jobs", None), (namespace, "create", "pods", "exec")]
        )
    forbidden.extend(
        ("govbiz-gitops", verb, "applications.argoproj.io/" + app_name, None)
        for app_name in APPS.values() for verb in ("patch", "update", "delete")
    )

    def require_denied(item):
        namespace, verb, resource, subresource = item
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

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(require_denied, forbidden))
    return snapshot, target


def public_matches(container, managed):
    return all(
        [item for item in container.get("env", []) if item.get("name") == key]
        == [{"name": key, "value": value}]
        for key, value in managed.items()
    )


def validate_rendered_runtime(resources, values, settings, selected=ORDER, *, paired_recovery=False):
    """Check the exact manifests that Argo CD reads from the tag."""
    managed = public_environment(settings)
    hooks = {owner + "-release-" + phase for phase, owner in hook_owners(selected, paired_recovery=paired_recovery).items()}
    expected = {(workload_kind(name), name) for name in selected} | {("Job", name) for name in hooks}
    for row in resources:
        kind, name = row["kind"], row["metadata"]["name"]
        if kind not in ("Deployment", "Rollout", "Job"):
            continue
        release.require((kind, name) in expected, "Unexpected workload in the rendered release")
        expected.remove((kind, name))
        service = OPS if kind == "Job" else name
        config = {**values[service], **values.get(name, {})}
        public = managed.get(service, {})
        pod = row["spec"]["template"]["spec"]
        release.require(
            pod.get("nodeSelector") == node_selector(settings, service)
            and bindings_match(pod, config)
            and all(public_matches(container, public)
                    and runtime_environment(container.get("env", []), public) == config["env"]
                    for container in pod["containers"]),
            "The release must preserve env, placement and results PVC for all apps and hooks",
        )
    release.require(not expected, "Missing workload or hook in the rendered release")


_record_lock = Lock()


@lru_cache(maxsize=32)
def _release_record_bytes(root, revision):
    return git_bytes(root, "show", revision + ":release-record.json")


def read_release_record(revision):
    """Share immutable Git bytes, never a mutable record or a validation result."""
    release.require(release.gate.valid_sha(revision), "Expected an immutable release commit")
    # Parallel service checks can share the same initial or paired release.
    with _record_lock:
        data = _release_record_bytes(ROOT, revision)
    return json.loads(data)


def service_record(name, revision):
    previous = read_release_record(revision)
    release.validate_receipt(previous)
    release.require(name in previous["selection"]["deploy"], "Unexpected service release")
    return previous


def live_baseline(ns, name, mapping, *, for_rollback=False, snapshot=None):
    app = snapshot[APPS[name]] if snapshot is not None else kube("govbiz-gitops", "application", APPS[name])
    status = app["status"]
    sync = status["sync"]
    revision = sync["revision"]
    release.require(sync["status"] == "Synced" and status["health"]["status"] == "Healthy"
                    and re.fullmatch("[0-9a-f]{40}", revision)
                    and status["operationState"]["phase"] == "Succeeded",
                    "Recover the previous release before deploying " + name)
    if for_rollback:
        release.require(revision_synced(app, revision), "Previous release has no matching successful sync")
    previous = service_record(name, revision)
    deployment = snapshot[name] if snapshot is not None else kube(ns, workload_resource(name), name)
    template = deployment["spec"]["template"]
    live = {c["name"]: c["image"] for c in template["spec"]["containers"]}
    release.require(template["metadata"]["annotations"]["govbiz.io/source-sha"] == previous["sourceSha"]
                    and all(live.get(c) == previous["images"][image] for c, image in mapping.items()),
                    "Live Deployment differs from the published revision: " + name)
    return revision, previous


def selection(sha, latest=None, *, snapshot=None):
    if bootstrap_release():
        return dict(sourceSha=sha, build=list(ORDER), deploy=list(ORDER), reuse={})
    builds, deploy, reuse, baselines, installed = [], [], {}, {}, {}
    # Services can be at different source commits after independent releases or a retry.
    changes = {sha: ()}
    for ns, name, mapping in release.TARGETS:
        if latest is None:
            revision, previous = live_baseline(ns, name, mapping, snapshot=snapshot)
        else:
            revision = latest[name][1]
            previous = service_record(name, revision)
        base = previous["sourceSha"]
        baselines[name] = revision
        installed[name] = previous["images"][name]
        if base not in changes:
            # Keep both sides of moves and preserve filenames containing whitespace.
            diff = git_bytes(ROOT, "diff", "--name-only", "--no-renames", "-z", base, sha, "--")
            changes[base] = tuple(os.fsdecode(path) for path in diff.split(b"\0") if path)
        paths = changes[base]
        if name in schema_compatibility.SERVICES:
            # An application rollback leaves any already-applied migrations in the DB.
            schema_base = previous.get("rollback", {}).get("failedSource", base)
            schema_paths = paths
            if schema_base != base:
                schema_paths = git_bytes(ROOT, "diff", "--name-only", "--no-renames", "-z",
                                         schema_base, sha, "--").decode().split("\0")
            schema_compatibility.verify(ROOT, name, schema_base, sha, schema_paths)
        if any(path == root or path.startswith(root + "/")
               for root in release.build_paths(name) for path in paths):
            builds.append(name)
            deploy.append(name)
        else:
            reuse[name] = previous["images"][name]
            config = (f"{APP_PATH}/base/{name}/", f"{EKS_OVERLAYS}/{name}/")
            if any(path.startswith(config) for path in paths):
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
    stored = read_release_record(revision)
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
        check_installation()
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


# Six 5-minute bucket Jobs and 12m30s of Argo backoff, plus scheduling time.
LANGFUSE_SYNC_TIMEOUT = 50 * 60
PLATFORM_SYNC_TIMEOUT = 30 * 60


def revision_synced(app, revision):
    if app.get("operation"):
        return False
    key = "revisions" if isinstance(revision, list) else "revision"
    status = app.get("status", {})
    operation = status.get("operationState", {})
    if operation.get("syncResult", {}).get(key) == revision and operation.get("phase") in {
        "Failed",
        "Error",
    }:
        raise ValueError("Argo sync failed; inspect hooks before retrying")
    if (
        status.get("sync", {}).get("status") != "Synced"
        or status.get("sync", {}).get(key) != revision
        or status.get("health", {}).get("status") != "Healthy"
        or operation.get("phase") != "Succeeded"
        or operation.get("syncResult", {}).get(key) != revision
    ):
        return False
    return True


def read_application(name, stage):
    with diagnostic_stage(stage, name):
        app = kube("govbiz-gitops", "application", name)
        release.require(app and app["metadata"]["name"] == name, "Missing Argo CD Application")
        return app


def application_health(app):
    # Emit only known health codes in workflow annotations and diagnostics.
    health = app.get("status", {}).get("health")
    state = health.get("status") if isinstance(health, dict) else None
    return state if state in ("Healthy", "Progressing", "Degraded", "Missing", "Suspended") else "Unknown"


def warn_if_autoscaler_unhealthy():
    """An absent Application is expected until AWS prerequisites are ready."""
    name = "govbiz-cluster-autoscaler"
    try:
        output = release.run(
            "kubectl", "--request-timeout=5s", "-n", "govbiz-gitops", "get", "application", name,
            "--ignore-not-found", "-o", "json", capture_output=True, timeout=10,
        ).stdout
        if not output.strip():
            return
        app = json.loads(output)
        release.require(app["metadata"]["name"] == name, "Unexpected Application")
        health = application_health(app)
        status = app.get("status", {})
        sync = status.get("sync", {}).get("status")
        if sync not in ("Synced", "OutOfSync"):
            sync = "Unknown"
        failed = status.get("operationState", {}).get("phase") in ("Failed", "Error")
        if health == "Healthy" and sync == "Synced" and not failed:
            return
        reason = f"health={health}, sync={sync}" + (", last sync failed" if failed else "")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        # Never copy raw kubectl output or arbitrary server text into workflow commands.
        reason = "Application status unavailable"
    print(f"::warning title=Cluster Autoscaler::{name}: {reason}", flush=True)


def required_applications(stage, *, check_autoscaler=True, excluded=()):
    names = ["govbiz-api-gateway", *("govbiz-data-" + p for p in platform_release.DATA_CHARTS),
             *platform_release.OFFICIAL_APPS.values(), *APPS.values()]
    names = [name for name in names if name not in excluded]
    if not names:
        return {}
    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        reads = {name: pool.submit(read_application, name, stage) for name in names}
        if check_autoscaler:
            warn_if_autoscaler_unhealthy()
        return {name: read.result() for name, read in reads.items()}


def final_health_check(sha):
    """One fresh read per required Application after the staged Vercel build."""
    check_checkout(sha)
    connect()
    apps = required_applications("final-health-check")
    health = {name: application_health(app) for name, app in apps.items()}
    print(json.dumps({"event": "final_platform_health", "sourceSha": sha, "health": health}), flush=True)
    for name, state in health.items():
        if state != "Healthy":
            raise GitOpsDiagnosticError("final-health-check", ValueError("Required platform is " + state), name)


def platform_targets(snapshots, latest):
    directory = ROOT / "infrastructure/gitops/argocd/applications/eks"
    paths = {"api-gateway": directory / "gateway/govbiz-api-gateway.yaml"}
    for profile in platform_release.DATA_CHARTS:
        paths[profile] = directory / f"platform/govbiz-data-{profile}.yaml"
    for profile, name in platform_release.OFFICIAL_APPS.items():
        paths[profile] = directory / f"platform/{profile}/{name}.yaml"
    initial = bootstrap_release()
    run_id = int(os.environ["GITHUB_RUN_ID"])
    targets = {}
    branches = {}
    selected = set()
    syncing = set()
    for profile, path in paths.items():
        if path.stem not in snapshots:
            continue
        app = snapshots[path.stem]
        (published_run, _), commit = latest[profile]
        expected = yaml.safe_load(path.read_text())
        name = expected["metadata"]["name"]
        release.require(name == path.stem, "Unexpected platform Application name")
        spec = expected["spec"]
        multi = profile in platform_release.OFFICIAL_APPS
        revision = [spec["sources"][0]["targetRevision"], commit] if multi else commit
        key = "revisions" if multi else "revision"
        status = app.get("status", {})
        last = status.get("operationState", {})
        # A rerun keeps its run ID. Also cover releases interrupted before Argo saw the tag.
        if (not initial and published_run != run_id and not app.get("operation")
                and last.get("phase") == "Succeeded"
                and last.get("syncResult", {}).get(key) == revision
                and status.get("sync", {}).get(key) == revision):
            if application_health(app) != "Progressing":
                continue
        else:
            # New or incomplete releases retain their existing sync and revision checks.
            syncing.add(name)
        selected.add(profile)
        if multi:
            branches[profile] = spec["sources"][1]["targetRevision"]
        targets[name] = (spec, revision)
    return targets, syncing, selected, branches


def check_platform_application(name, expected, app):
    spec = app["spec"]
    # Argo CD may omit the empty Gateway kustomize object.
    source = dict(spec.get("source") or {})
    if name == "govbiz-api-gateway":
        source.setdefault("kustomize", {})
    release.require(
        app["metadata"]["name"] == name
        and spec["project"] == expected["project"]
        and spec["destination"] == expected["destination"]
        and source == expected.get("source", {})
        and spec.get("sources", []) == expected.get("sources", []),
        "Unexpected platform Application",
    )


def platform_synced(name, expected, revision, app):
    with diagnostic_stage("platform-rollout", name):
        check_platform_application(name, expected, app)
        return revision_synced(app, revision)


GATEWAY_APP = "govbiz-api-gateway"
GATEWAY_PREFIX = platform_release.tracking("eks", "api-gateway")["tagPrefix"]


def gateway_contract(rows, upstreams):
    """Validate the rendered ingress -> nginx -> Core/Ops Service and pod ports."""
    def resource(objects, kind, name):
        row, = [r for r in objects if r["kind"] == kind and r["metadata"]["name"] == name
                and r["metadata"]["namespace"] == "govbiz-msa"]
        return row

    def endpoint(objects, name, container):
        service = resource(objects, "Service", name)["spec"]
        template = resource(objects, workload_kind(name), name)["spec"]["template"]
        port, = [p for p in service["ports"] if p["name"] == "http"]
        pod = template["spec"]
        app, = [c for c in pod["containers"] if c["name"] == container]
        target, = [p for p in app["ports"] if p["name"] == "http"]
        release.require(service["selector"] and service["selector"].items() <= template["metadata"]["labels"].items()
                        and port["targetPort"] in ("http", target["containerPort"])
                        and port.get("protocol", "TCP") == target.get("protocol", "TCP") == "TCP",
                        "Incompatible Gateway Service selector or target port")
        return port["port"], target["containerPort"], pod, app

    port, target, pod, nginx = endpoint(rows, "api-gateway", "nginx")
    image = nginx["image"]
    release.require(port == target == 8080 and re.fullmatch(r"[^@ ]+@sha256:[a-f0-9]{64}", image),
                    "Expected a pinned Gateway image and HTTP port")
    paths = [p for rule in resource(rows, "Ingress", "api-gateway")["spec"]["rules"]
             for p in rule["http"]["paths"] if p["path"].startswith("/api")]
    release.require(paths == [{"path": "/api", "pathType": "Prefix",
                               "backend": {"service": {"name": "api-gateway", "port": {"name": "http"}}}}],
                    "Unexpected Gateway API ingress")
    config, = [v["configMap"]["name"] for v in pod["volumes"] if v["name"] == "config"]
    template = resource(rows, "ConfigMap", config)["data"]["nginx.conf.template"]
    routes, = re.findall(r"map\s+\$uri\s+\$govbiz_upstream\s*\{([^{}]*)\}", template)
    expected = []
    rules = resource(rows, "NetworkPolicy", "api-gateway")["spec"]["egress"]
    for name, pattern in (("core-service", "default"), (OPS, r"~^/api/v1/ops(?:/|$)")):
        port, target, _, _ = endpoint(upstreams[name], name, name)
        expected.append(f"{pattern} {name}.govbiz-msa.svc.cluster.local:{port};")
        selector = {"podSelector": {"matchLabels": {"app.kubernetes.io/name": name}}}
        release.require(any(selector in rule["to"] and {"protocol": "TCP", "port": target} in rule["ports"]
                            for rule in rules), "Gateway egress does not match upstream")
    release.require(" ".join(routes.split()) == " ".join(expected)
                    and "location /api/ {" in template
                    and re.findall(r"(?m)^\s*proxy_pass\s+([^;]+);", template)
                    == ["http://$govbiz_upstream$request_uri"] * 2,
                    "Unexpected Gateway upstream or URI forwarding")
    return image


def gateway_manifest(name, revision):
    paths = (f"{APP_PATH}/base/{name}", f"{EKS_OVERLAYS}/{name}")
    files = tracked_files(ROOT, revision, paths)
    return render_source(name, tuple(sorted(files.items())), "kubectl")


def gateway_upstreams():
    services = {}
    for name in ("core-service", OPS):
        app = read_application(APPS[name], "gateway.upstream")
        check_application(app)
        revision = app["status"]["sync"]["revision"]
        release.require(revision_synced(app, revision), "Unverified Gateway upstream")
        services[name] = revision
    return services


def deploy_gateway(sha, receipt, timeout=1800, *, expected_upstreams=None, baseline=None, resume=None):
    """Publish only from a known good Gateway. Recovery retags that exact Git tree."""
    # The combined path already checked HEAD in checked_receipt() and connected in preflight.
    standalone = expected_upstreams is None and resume is None
    if standalone:
        check_checkout(sha)
        if os.environ.get("GITHUB_RUN_ATTEMPT", "1") != "1":
            pending, _ = rerun_checkpoints(sha)
            resume = pending.get(rollback_watch.GATEWAY)
            release.require(resume or os.environ.get("GITHUB_TRIGGERING_ACTOR") != "github-actions[bot]",
                            "Rollback checkpoint changed")
    release.check(sha)
    if standalone:
        connect()
    if resume:
        expected_upstreams = resume["upstreams"]
    if expected_upstreams is not None and gateway_upstreams() != expected_upstreams:
        raise ValueError("Gateway upstream changed after service verification")
    expected = yaml.safe_load((DECLARATIONS.parent / "gateway/govbiz-api-gateway.yaml").read_text())["spec"]
    run, attempt = int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"])
    if resume:
        version = (run, resume["patch"])
        previous = resume["baseline"]
    else:
        version = (run, 2 * attempt - 1)
        latest = baseline if baseline is not None else platform_release.latest_tags(ROOT, "eks")["api-gateway"]
        previous = latest[1]
        if previous == sha:
            # A rerun may find the tag from an interrupted job. Do not claim an unverified success.
            app = read_application(GATEWAY_APP, "gateway")
            release.require(platform_synced(GATEWAY_APP, expected, previous, app), "Gateway not verified")
            return
        release.require(latest[0] < version and attempt > 0, "Gateway tag superseded")
    services = expected_upstreams if expected_upstreams is not None else gateway_upstreams()
    upstreams = {name: gateway_manifest(name, revision) for name, revision in services.items()}
    evidence = {"baseline": previous, "revision": sha, "upstreams": services,
                "previousImage": gateway_contract(gateway_manifest("api-gateway", previous), upstreams),
                "image": gateway_contract(gateway_manifest("api-gateway", sha), upstreams)}

    def log(state):
        evidence["state"] = state
        receipt.write_bytes(encoded(evidence))
        print(json.dumps(evidence, sort_keys=True), flush=True)

    def inspect():
        app = read_application(GATEWAY_APP, "gateway")
        check_platform_application(GATEWAY_APP, expected, app)
        policy = app["spec"]["syncPolicy"]
        release.require(policy.get("automated") == expected["syncPolicy"]["automated"]
                        and policy.get("syncOptions") == expected["syncPolicy"]["syncOptions"]
                        and not app["spec"].get("ignoreDifferences"), "Unexpected Gateway policy")
        return app

    def current():
        prefixes = {"api-gateway": GATEWAY_PREFIX}
        if resume:
            # Argo may not have observed a newer routing dependency yet.
            prefixes.update({name: APPS[name] + "/" for name in services})
        current_tags = latest_tags_by_prefix(prefixes)
        if resume:
            release.require(all(current_tags[n][1] == services[n] for n in services), "Gateway upstream changed")
        return current_tags["api-gateway"]

    def publish(base, target, *, recovery=False, timed_out=False):
        release.check(sha)
        release.require(gateway_upstreams() == services, "Gateway upstream changed")
        app = inspect()
        if recovery:
            release.require(operation_failed(app, sha, timed_out=timed_out), "Gateway failure no longer confirmed")
        else:
            release.require(revision_synced(app, previous), "No healthy Gateway baseline")
        release.require(current() == base, "Gateway changed before publication")
        (run_id, patch), revision = target
        ref = f"{GATEWAY_PREFIX}v1.{run_id}.{patch}"
        git_bytes(ROOT, "push", "--atomic", Fork(release.SOURCE).url, f"{revision}:refs/tags/{ref}")
        evidence["recoveryTag" if recovery else "tag"] = ref
        log("recovering" if recovery else "published")

    def wait(target):
        deadline = time.monotonic() + timeout
        revision = target[1]
        while True:
            app = inspect()
            remaining = deadline - time.monotonic()
            if operation_failed(app, revision, timed_out=remaining <= 0):
                return "timeout" if remaining <= 0 else "failure"
            if not app.get("operation") and revision_synced(app, revision):
                release.require(current() == target and gateway_upstreams() == services,
                                "Gateway or upstream superseded")
                return None
            release.require(remaining > 0, "Gateway operation incomplete or unconfirmed")
            time.sleep(min(15, remaining))

    forward = (version, sha)
    recovery = ((run, version[1] + 1), previous)
    if resume:
        cause = resume["cause"]
        evidence.update(tag=f"{GATEWAY_PREFIX}v1.{run}.{version[1]}",
                        cause="timeout" if cause == "ARGO_SYNC_TIMEOUT" else "failure")
    else:
        publish(latest, forward)
        evidence["cause"] = wait(forward)
        if not evidence["cause"]:
            log("verified")
            return
        cause = "ARGO_SYNC_TIMEOUT" if evidence["cause"] == "timeout" else "ARGO_SYNC_FAILED"
    with single_checkpoint("api-gateway", sha, version[1], cause, previous, upstreams=services):
        if resume and resume["published"]:
            release.require(current() == recovery, "Recovery tag superseded")
            evidence["recoveryTag"] = f"{GATEWAY_PREFIX}v1.{run}.{recovery[0][1]}"
            log("rechecking")
        else:
            log("failed")
            publish(forward, recovery, recovery=True, timed_out=evidence["cause"] == "timeout")
        release.require(not wait(recovery), "Gateway rollback failed")
        if resume:
            release.check(sha)
        log("restored")
    raise ValueError("Gateway restored; web promotion blocked")


def verify_platform(sha, timeout=None, *, connected=False, excluded=()):
    # During an incremental rollout the service Applications may still be deploying.
    if bootstrap_release():
        release.require(not excluded, "Initial rollout must verify every Application")
    else:
        excluded = {*excluded, *APPS.values()}
    verify_applications(sha, "platform-rollout", timeout, connected, excluded)


def pre_build_check(sha, timeout=None, *, connected=False):
    verify_applications(sha, "pre-build-check", timeout, connected, ())


def verify_applications(sha, stage, timeout, connected, excluded):
    if not connected:
        check_checkout(sha)
        release.check(sha)
        connect()
    waited = False
    started = time.monotonic()
    snapshots = required_applications(stage, excluded=excluded)
    targets, syncing, selected = {}, set(), None
    if stage == "platform-rollout":
        latest = platform_release.latest_tags(ROOT, "eks")
        targets, syncing, selected, branches = platform_targets(snapshots, latest)
    while True:
        # A previously healthy app may fail while another release is syncing.
        health = {name: application_health(app) for name, app in snapshots.items()}
        blocked = {name: state for name, state in health.items()
                   if name not in syncing and state not in ("Healthy", "Progressing")}
        if blocked:
            print(json.dumps({"event": "platform_blocked", "health": blocked}), flush=True)
            name, state = next(iter(blocked.items()))
            raise GitOpsDiagnosticError(stage, ValueError("Required platform is " + state), name)
        if selected:
            platform_release.verify_profiles(ROOT, sha, "eks", selected, branches, latest=latest)
            selected = None
        pending = [name for name, (spec, revision) in targets.items()
                   if not platform_synced(name, spec, revision, snapshots[name])]
        pending.extend(name for name, state in health.items() if name not in targets and state != "Healthy")
        if not pending:
            break
        print(json.dumps({"event": "platform_pending", "applications": pending}), flush=True)
        # Only the Langfuse bucket hook may extend the normal platform deadline.
        budget = timeout
        if budget is None:
            langfuse = platform_release.OFFICIAL_APPS["langfuse"]
            budget = LANGFUSE_SYNC_TIMEOUT if pending == [langfuse] and langfuse in syncing else PLATFORM_SYNC_TIMEOUT
        deadline = started + budget
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(15, remaining))
        if remaining <= 0 or time.monotonic() >= deadline:
            raise ValueError("Argo sync timed out; Vercel promotion is blocked")
        waited = True
        snapshots = required_applications(stage, check_autoscaler=False, excluded=excluded)
        if time.monotonic() >= deadline:
            raise ValueError("Argo sync timed out; Vercel promotion is blocked")
    # Immediate web checks already have fresh CI evidence from entry or verify_unchanged.
    if stage == "platform-rollout" or waited:
        release.check(sha)
    event = "platform_verified" if stage == "platform-rollout" else "web_build_ready"
    print(json.dumps({"event": event, "sourceSha": sha, "health": health,
                      "revisions": {name: target[1] for name, target in targets.items()}}))


def synced(app, record, deployments, settings=None):
    settings = release_settings() if settings is None else settings
    check_application(app)
    if not revision_synced(app, record["gitopsRevision"]):
        return False
    operation = app["status"]["operationState"]
    # Argo owns rollout health and hook outcomes. Check that this sync included the required hooks.
    hooks = {
        (resource.get("name"), resource.get("hookType"))
        for resource in operation["syncResult"].get("resources", [])
        if resource.get("kind") == "Job"
    }
    paired = record.get("rollback", {}).get("paired", False)
    for phase, owner in hook_owners(record["selection"]["deploy"], paired_recovery=paired).items():
        hook_type = "PreSync" if phase == "prepare" else "PostSync"
        if owner in deployments and (f"{owner}-release-{phase}", hook_type) not in hooks:
            return False
    for _, name, mapping in release.TARGETS:
        if name not in deployments:
            continue
        row = deployments[name]
        if not row:
            return False
        pod = row["spec"]["template"]
        if (
            pod.get("metadata", {}).get("annotations", {}).get("govbiz.io/source-sha")
            != record["sourceSha"]
        ):
            return False
        images = {c["name"]: c["image"] for c in pod["spec"]["containers"]}
        # Keep operational gates for document processing and paid evaluations.
        flags = {key: value for key, value in settings["runtime"][name]["env"].items()
                 if key in (DOCUMENT_JOBS_FLAG, "LLMOPS_LIVE_ENABLED", "LLMOPS_LIVE_FORCE_DISABLED")}
        if any(c["name"] in mapping and not public_matches(c, flags) for c in pod["spec"]["containers"]):
            return False
        if any(images.get(c) != record["images"][image] for c, image in mapping.items()):
            return False
    return True


def deployment_graph(selected, initial):
    """A new runner waits for every HTTP service. Updates only share hooks with Ops."""
    graph = TopologicalSorter({name: () for name in selected})
    if RUNNER in selected:
        dependencies = HTTP_SERVICES if initial else (OPS,)
        graph.add(RUNNER, *(name for name in dependencies if name in selected))
    graph.prepare()
    return graph


def service_ready(name, record, settings):
    ns = next(ns for ns, service, _ in release.TARGETS if service == name)
    with diagnostic_stage("wait.application", APPS[name]):
        app = kube("govbiz-gitops", "application", APPS[name])
        if app is None and bootstrap_release():
            return False
    with diagnostic_stage("wait.deployment", name):
        row = kube(ns, workload_resource(name), name)
    with diagnostic_stage("wait.verify", APPS[name]):
        if (name in CANARY_SERVICES and aborted_canary(app, record["gitopsRevision"], row)
                and row["spec"]["template"]["metadata"]["annotations"]["govbiz.io/source-sha"] == record["sourceSha"]):
            raise ValueError("Argo sync failed; inspect hooks before retrying")
        return app["metadata"]["name"] == APPS[name] and synced(app, record, {name: row}, settings)


def wait(sha, receipt, timeout=None, *, connected=False):
    initial = bootstrap_release()
    if timeout is None:
        # Initial publication can precede platform readiness and both sync stages.
        timeout = LANGFUSE_SYNC_TIMEOUT + PLATFORM_SYNC_TIMEOUT + 1200 if initial else 1200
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
    if not connected:
        with diagnostic_stage("wait.connect"):
            connect()
    with diagnostic_stage("wait.initial_ci"):
        release.check(sha)
    with diagnostic_stage("wait.settings"):
        settings = release_settings(ROOT, sha)
    rollout(record, settings, selected, initial, timeout)
    print(json.dumps({"event": "eks_gitops_checkpoint", "stage": "wait.argo_verified"}), flush=True)
    with diagnostic_stage("wait.final_ci"):
        release.check(sha)
    print("Argo CD verified the selected workloads and their release hooks.")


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
    return latest_tags_by_prefix({name: APPS[name] + "/" for name in names})


def latest_tags_by_prefix(names):
    prefixes = {"refs/tags/" + prefix: name for name, prefix in names.items()}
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


def check_baselines(plan, names, version=None, *, latest=None):
    if latest is None:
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
    previous = read_release_record(revision)
    selected = previous["selection"]
    if (selected["deploy"] != [OPS, RUNNER]
            or selected["baselines"][RUNNER] != plan["baselines"][RUNNER]):
        return None
    release.require(previous["sourceSha"] == sha and RUNNER in plan["deploy"] and OPS not in plan["deploy"]
                    and previous["images"][OPS] == plan["installed"][OPS],
                    "Incomplete evaluation release")
    validate_record(previous, sha)
    return {**previous, "gitopsRevision": revision}


def verify_deployed(sha, plan, records, settings, *, just_verified=None):
    """Recheck previously successful services too when completing a partial release."""
    if not records and not plan["gateway"]["changed"]:
        latest = backend_tags()
        check_gateway_tag(plan["gateway"], latest["api-gateway"])
    else:
        latest = latest_services(ORDER)
    for name in ORDER:
        revision = latest[name][1]
        if name in records:
            record = records[name]
            release.require(revision == record["gitopsRevision"], "Service tag changed during rollout")
            if name == just_verified:
                continue
        else:
            release.require(revision == plan["baselines"][name], "Previous service tag changed")
            record = read_release_record(revision)
            if record["sourceSha"] != sha:
                continue
            record["gitopsRevision"] = revision
        release.require(service_ready(name, record, settings), "Service changed before web promotion")


def aborted_canary(app, revision, row):
    # A degraded application alone may still recover. Require the controller's abort decision.
    status = (row or {}).get("status") or {}
    return (status.get("abort") is True and status.get("phase") == "Degraded"
            and application_health(app) == "Degraded"
            and operation_failed(app, revision, timed_out=True))


def failed_revision(name, revision, *, timed_out):
    """Only a finished Argo operation for our own revision can authorize recovery."""
    app = read_application(APPS[name], "rollback.application")
    check_application(app)
    if operation_failed(app, revision, timed_out=timed_out):
        return True
    return (name in CANARY_SERVICES and application_health(app) == "Degraded"
            and aborted_canary(app, revision, kube("govbiz-msa", workload_resource(name), name)))


def operation_failed(app, revision, *, timed_out):
    status = app["status"]
    operation = status.get("operationState", {})
    key = "revisions" if isinstance(revision, list) else "revision"
    if app.get("operation") or operation.get("syncResult", {}).get(key) != revision:
        return False
    if operation.get("phase") in ("Failed", "Error"):
        return True
    return (timed_out and operation.get("phase") == "Succeeded"
            and status.get("sync", {}).get(key) == revision
            and application_health(app) in ("Degraded", "Progressing", "Missing"))


def recovery_marker(name):
    return RECOVERY_TAG if name == RUNNER else "govbiz.io/ops-recovery-tag"


def evaluation_admission_tag(name, record, recovery_tag):
    if name == OPS and record["selection"]["deploy"] == [OPS, RUNNER]:
        # Ops never owns PostSync in a joint release, even if its sync completed.
        return record["tag"]
    # A completed PostSync already restored admission. A new drain then needs a fresh ID.
    app = read_application(APPS[name], "rollback.application")
    operation = app["status"]["operationState"]
    result = operation["syncResult"]
    release.require(result["revision"] == record["gitopsRevision"], "Evaluation operation changed")
    if operation["phase"] == "Succeeded" or any(
        row.get("kind") == "Job" and row.get("name") == name + "-release-resume"
        and row.get("hookType") == "PostSync" and row.get("hookPhase") == "Succeeded"
        for row in result.get("resources", [])
    ):
        return recovery_tag
    # Both hooks must use the original pause owner, including its previous_accepting value.
    return record["tag"]


def evaluation_workload(name, files, record):
    """Compare every service file except the regenerated hooks and known recovery marker."""
    path = f"{EKS_OVERLAYS}/{name}"
    workload = dict(files)
    workload.pop(path + "/hooks.yaml")
    key = path + "/kustomization.yaml"
    config = yaml.safe_load(workload[key])
    # Ops also has a trailing patch removing the standalone migration Job.
    patch, = [entry for entry in config["patches"] if "patch" in entry
              and yaml.safe_load(entry["patch"]).get("kind") == "Deployment"]
    stamp = yaml.safe_load(patch["patch"])
    release.require(stamp["metadata"]["name"] == name, "Wrong recovery Deployment")
    annotations = stamp["metadata"].get("annotations", {})
    if record.get("rollback"):
        release.require(annotations.pop(recovery_marker(name)) == record["tag"], "Wrong recovery marker")
        if not annotations:
            del stamp["metadata"]["annotations"]
    patch["patch"] = stamp
    workload[key] = config
    return workload


def recovery_baseline(name, baseline):
    previous = read_release_record(baseline)
    release.validate_receipt(previous)
    release.require(name in previous["selection"]["deploy"], "Unexpected rollback baseline")
    digest = previous["images"][name].split("@")[1]
    result = release.aws("ecr", "batch-get-image", "--repository-name", "govbiz-demo/" + name,
                         "--image-ids", "imageDigest=" + digest)
    release.require([row["imageId"]["imageDigest"] for row in result["images"]] == [digest],
                    "Previous ECR image is unavailable")
    return previous


def recovery_record(name, record, previous, tag, images, recovery, *, existing=None):
    revision = record["gitopsRevision"]
    baseline = record["selection"]["baselines"][name]
    restored = {
        **previous, "tag": tag, "images": images,
        "selection": {"deploy": [name], "build": [], "baselines": {name: revision}},
        "rollback": {"restoredFrom": baseline, "failedRevision": revision,
                     "failedSource": record["sourceSha"], **recovery},
    }
    files = bundle(ROOT, restored, restored["tag"])
    old = tracked_files(ROOT, baseline, (f"{APP_PATH}/base/{name}", f"{EKS_OVERLAYS}/{name}"))
    candidate = service_files(files, name)
    if name in EVALUATION_PEER:
        # Compare workload settings independently of the recovery hooks.
        candidate = evaluation_workload(name, candidate, restored)
        old = evaluation_workload(name, old, previous)
    release.require(candidate == old, "Rollback settings differ from the installed release")
    files["source-checks.json"] = git_bytes(ROOT, "show", baseline + ":source-checks.json")
    if existing:
        release.require(tracked_files(ROOT, existing) == files, "Joint rollback checkpoint changed")
    restored["gitopsRevision"] = existing or commit_tree(ROOT, files, base=baseline)
    return restored


@contextmanager
def rollback_progress(prefix, key, revision, prepared=None):
    """A killed worker leaves an open Git checkpoint. Never move a tag or deploy from this prefix."""
    url = Fork(release.SOURCE).url

    def mark(suffix, commit=revision):
        git_bytes(ROOT, "push", url, f"{commit}:{prefix}{suffix}")

    refs = [f"{revision}:{prefix}{key}"]
    if prepared:
        refs.append(f"{prepared}:{prefix}prepared")
    git_bytes(ROOT, "push", "--atomic", url, *refs)
    try:
        yield mark
    except Exception as error:
        details = error.details if isinstance(error, GitOpsDiagnosticError) else failure_diagnostic("rollback", error)
        if not rollback_watch.transient(details):
            mark("blocked")
        raise
    else:
        mark("verified")


def joint_checkpoint(report, patch):
    prefix = f"refs/tags/govbiz-joint/{report['run']}/{report['attempt']}/"
    revisions = report["recoveryRevisions"]
    key = f"{report['sourceSha']}/{patch}/{revisions[OPS]}/{revisions[RUNNER]}"
    return rollback_progress(prefix, key, report["failedRevision"])


def single_checkpoint(name, sha, patch, cause, revision, *, prepared=None, upstreams=None):
    run, attempt = int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"])
    prefix = rollback_watch.single_prefix(run, attempt, name)
    key = f"pending/{sha}/{patch}/{cause}"
    if upstreams:
        key += f"/{upstreams['core-service']}/{upstreams[OPS]}"
    return rollback_progress(prefix, key, revision, prepared)


def rollback_service(name, record, checks, settings, evidence, cause, *, checkpoint=None, single=None):
    """Verify all recovery inputs before publishing. Only the last app may resume admission."""
    revision = record["gitopsRevision"]
    baselines = record["selection"]["baselines"]
    joint = record["selection"]["deploy"] == [OPS, RUNNER]
    run = int(os.environ["GITHUB_RUN_ID"])
    patch = 2 * int(os.environ["GITHUB_RUN_ATTEMPT"])
    # An interrupted release may have reused the previous attempt's Ops commit.
    version = tuple(map(int, record["tag"].removeprefix(TAG_PREFIX + "v1.").split(".")))
    expected = (version, revision)
    latest = latest_services([OPS, RUNNER] if joint else [name])
    existing = {}
    if single:
        release.require(not joint and version == (run, single["patch"]) and single["failed"] == revision
                        and baselines[name] == single["baseline"], "Rollback checkpoint changed")
        patch = version[1] + 1
        if single["published"]:
            existing[name] = single["prepared"]
            release.require(latest[name] == ((run, patch), existing[name]), "Rollback checkpoint changed")
    elif checkpoint:
        release.require(joint and latest == checkpoint, "Joint rollback checkpoint changed")
        if latest[OPS][1] != revision:
            # Reuse the version already accepted by Argo, including its pause owner.
            patch = latest[OPS][0][1]
            existing = {n: rev for n, (v, rev) in latest.items() if v == (run, patch)}
        release.require(all(n in existing or latest[n] == expected for n in latest),
                        "Joint rollback checkpoint changed")
    tag = release_tag(run, patch)
    both = joint and (bool(existing) or latest[RUNNER] == expected)
    failed_name = RUNNER if both else name
    targets = [OPS, RUNNER] if both else [name]
    path = evidence.with_name("rollback-evaluation.json" if joint else "rollback-" + name + ".json")
    report = {"service": failed_name, "failedRevision": revision, "baseline": baselines[failed_name],
              "cause": cause}
    if joint:
        report.update(baselines=baselines, restore=targets, restored=[], sourceSha=record["sourceSha"],
                      run=run, attempt=int(os.environ["GITHUB_RUN_ATTEMPT"]))
        if existing:
            report["recoveryRevisions"] = existing

    def log(state):
        report["state"] = state
        path.write_bytes(encoded(report))
        print(json.dumps({"event": "service_rollback", **report}), flush=True)

    def still_failed():
        return (latest_services([failed_name])[failed_name] == expected
                and failed_revision(failed_name, revision, timed_out=cause == "ARGO_SYNC_TIMEOUT"))

    if single:
        release.require(existing or still_failed(), "Rollback checkpoint changed")
    elif checkpoint:
        release.require(RUNNER in existing or still_failed(), "Joint rollback checkpoint changed")
    elif latest[name] != expected or not still_failed():
        log("skipped")
        return
    release.require(version < (run, patch), "Recovery tag superseded")
    prepared = (single or {}).get("prepared")
    progress = nullcontext() if joint else single_checkpoint(
        name, record["sourceSha"], version[1], cause, revision, prepared=prepared,
    )
    with progress as mark:
        log("preparing")
        previous = {n: recovery_baseline(n, baselines[n]) for n in targets}
        images = dict(record["images"])
        recovery = {}
        if name in EVALUATION_PEER:
            if existing:
                owner = read_release_record(existing[OPS if joint else name])["rollback"]["admissionTag"]
                release.require(owner in (tag, record["tag"]), "Joint rollback checkpoint changed")
                recovery["admissionTag"] = owner
            else:
                recovery["admissionTag"] = evaluation_admission_tag(failed_name, record, tag)
            report.update(recovery)
            if both:
                recovery.update(paired=True, opsSource=previous[OPS]["sourceSha"], cause=cause)
            elif joint:
                # No Runner tag was published. Retain the running Runner and its digest.
                images[RUNNER] = recovery_baseline(RUNNER, baselines[RUNNER])["images"][RUNNER]
        for n in targets:
            images[n] = previous[n]["images"][n]
        restored = {n: recovery_record(n, record, previous[n], tag, images, recovery, existing=existing.get(n, prepared))
                    for n in targets}
        gates = {n: release_settings(ROOT, previous[n]["sourceSha"]) if n in EVALUATION_PEER else settings
                 for n in targets}
        report.update(recoveryRevision=restored[failed_name]["gitopsRevision"],
                      tag=APPS[failed_name] + f"/v1.{run}.{patch}")
        if joint:
            report["recoveryRevisions"] = {n: restored[n]["gitopsRevision"] for n in targets}
            if both:
                # Flush the expected revisions before a push can outlive this worker.
                log("prepared")
        elif not prepared:
            # Retain the exact Git object even if this worker dies before the Argo tag push.
            mark("prepared", report["recoveryRevision"])
            log("prepared")

        def confirmed(n):
            return (latest_services([n])[n] == ((run, patch), restored[n]["gitopsRevision"])
                    and service_ready(n, restored[n], gates[n]))

        def check_peer(peer, snapshot):
            ns, _, mapping = next(row for row in release.TARGETS if row[1] == peer)
            peer_revision, installed = live_baseline(ns, peer, mapping, for_rollback=True, snapshot=snapshot)
            release.require(peer_revision == baselines[peer] and latest_services([peer])[peer][1] == peer_revision
                            and installed["images"][peer] == images[peer], "Evaluation peer changed during rollback")

        def before_restore(names):
            target, = names
            peer = EVALUATION_PEER.get(target)
            snapshot = {}
            check_installation([target, peer] if peer else names, snapshot=snapshot)
            if both:
                if target == OPS:
                    release.require(latest_services([OPS])[OPS] == expected and service_ready(OPS, record, settings),
                                    "Ops changed before joint rollback")
                else:
                    release.require(confirmed(OPS), "Verify restored Ops before Runner rollback")
            elif peer:
                check_peer(peer, snapshot)
            if peer:
                release.require(evaluation_admission_tag(failed_name, record, tag) == report["admissionTag"],
                                "Evaluation admission phase changed")
            confirm_ci(record["sourceSha"], checks)
            release.require(still_failed(), "Deployment changed during rollback")

        with joint_checkpoint(report, patch) if both else nullcontext():
            for n in targets:
                if n not in existing:
                    point_services(restored[n], [n], before_push=before_restore)
                    log("published")
                else:
                    log("rechecking")
                deadline = time.monotonic() + 1200
                while True:
                    ready = service_ready(n, restored[n], gates[n])
                    remaining = deadline - time.monotonic()
                    release.require(remaining > 0, "Rollback timed out")
                    if ready:
                        break
                    time.sleep(min(15, remaining))
                release.require(latest_services([n])[n] == ((run, patch), restored[n]["gitopsRevision"]),
                                "Recovery tag superseded")
                if joint:
                    report["restored"].append(n)
                    log("restored")
            if both:
                release.require(confirmed(OPS), "Ops changed during joint rollback")
                if checkpoint:
                    check_installation([OPS, RUNNER])
                    confirm_ci(record["sourceSha"], checks)
            elif single:
                peer = EVALUATION_PEER.get(name)
                snapshot = {}
                check_installation([name, peer] if peer else [name], snapshot=snapshot)
                if peer:
                    check_peer(peer, snapshot)
                confirm_ci(record["sourceSha"], checks)
    log("verified")


def joint_retry(sha, latest):
    """Only a rerun of the original Actions run may continue its joint recovery."""
    if os.environ.get("GITHUB_RUN_ATTEMPT", "1") == "1":
        return None
    (run, patch), revision = latest[OPS]
    if run != int(os.environ["GITHUB_RUN_ID"]):
        return None
    ops = service_record(OPS, revision)
    recovery = ops.get("rollback", {})
    if recovery.get("paired"):
        release.require(recovery["failedSource"] == sha and ops["tag"] == release_tag(run, patch)
                        and patch % 2 == 0 and patch < 2 * int(os.environ["GITHUB_RUN_ATTEMPT"]),
                        "Joint rollback checkpoint changed")
        return recovery["failedRevision"]
    if (latest[RUNNER] == latest[OPS] and ops["sourceSha"] == sha
            and ops["selection"]["deploy"] == [OPS, RUNNER]):
        return revision
    return None


def rerun_checkpoints(sha):
    """Read fresh remote tags, even when Actions reuses the original plan and build receipt."""
    run_id = int(os.environ["GITHUB_RUN_ID"])
    attempt = int(os.environ["GITHUB_RUN_ATTEMPT"]) - 1
    if os.environ.get("GITHUB_TRIGGERING_ACTOR") == "github-actions[bot]":
        release.require(1 <= attempt <= rollback_watch.MAX_RETRIES, "Rollback checkpoint changed")
    run = dict(id=run_id, run_attempt=attempt, head_sha=sha)
    remote = git_bytes(ROOT, "ls-remote", "--refs", Fork(release.SOURCE).url, *rollback_watch.ref_patterns(run_id))
    refs = {ref: revision for revision, ref in (line.split() for line in remote.decode().splitlines())}
    pending = rollback_watch.single_checkpoints(run, refs)
    joint = rollback_watch.checkpoint(run, refs)
    return pending, bool(joint and rollback_watch.matches(run, joint, refs))


def resume_single_rollbacks(sha, receipt, plan, pending, joint):
    """Resume independent recoveries in parallel. No planning, build or forward publication here."""
    release.require(plan.get("sourceSha") == sha, "Rollback checkpoint changed")
    if not plan.get("rollbackRetry"):
        # A failed-job rerun gets the original plan. Never expand its target set.
        for name, item in pending.items():
            if name == rollback_watch.GATEWAY:
                release.require(plan["gateway"]["changed"] and plan["gateway"]["sha"] == item["baseline"],
                                "Rollback checkpoint changed")
            else:
                release.require(name in plan["deploy"] and plan["baselines"][name] == item["baseline"]
                                and EVALUATION_PEER.get(name) not in plan["deploy"], "Rollback checkpoint changed")
    checks = []
    release.check(sha, evidence=checks)
    settings = release_settings(ROOT, sha) if pending.keys() & APPS.keys() else None

    def restore(name, item):
        with diagnostic_stage("rollback", rollback_watch.APPS[name]):
            if name == rollback_watch.GATEWAY:
                deploy_gateway(sha, receipt.with_name("gateway.json"), resume=item)
                return
            record = service_record(name, item["failed"])
            validate_record(record, sha)
            release.require(record["selection"]["deploy"] == [name] and not record.get("rollback")
                            and record["tag"] == release_tag(int(os.environ["GITHUB_RUN_ID"]), item["patch"]),
                            "Rollback checkpoint changed")
            rollback_service(name, {**record, "gitopsRevision": item["failed"]}, checks, settings,
                             receipt, item["cause"], single=item)

    with ThreadPoolExecutor(max_workers=len(pending) + int(joint)) as pool:
        tasks = [pool.submit(restore, name, item) for name, item in pending.items()]
        if joint:
            tasks.append(pool.submit(resume_joint_rollback, sha, receipt, plan))
        for task in tasks:
            task.result()
    raise ValueError("Rollback verified; deployment remains failed")


def resume_joint_rollback(sha, receipt, plan):
    # Failed-job reruns can reuse the original plan. Always read fresh remote pointers.
    latest = latest_services([OPS, RUNNER])
    revision = joint_retry(sha, latest)
    if plan.get("jointRetry"):
        # Another interrupted attempt may have advanced either tag since planning.
        release.require(plan["jointRetry"] == revision, "Joint rollback checkpoint changed")
    if not revision:
        return
    record = service_record(OPS, revision)
    validate_record(record, sha)
    run = int(os.environ["GITHUB_RUN_ID"])
    failed_patch = int(record["tag"].rsplit(".", 1)[1])
    release.require(record["selection"]["deploy"] == [OPS, RUNNER] and not record.get("rollback")
                    and record["tag"] == release_tag(run, failed_patch) and failed_patch % 2 == 1
                    and failed_patch < 2 * int(os.environ["GITHUB_RUN_ATTEMPT"]),
                    "Joint rollback checkpoint changed")
    if latest[OPS][1] != revision:
        cause = read_release_record(latest[OPS][1])["rollback"]["cause"]
        release.require(cause in ("ARGO_SYNC_FAILED", "ARGO_SYNC_TIMEOUT"), "Joint rollback checkpoint changed")
    else:
        # With no durable recovery tag we must establish the timeout again.
        deadline = time.monotonic() + 1200
        while True:
            app = read_application(APPS[RUNNER], "rollback.application")
            check_application(app)
            if operation_failed(app, revision, timed_out=False):
                cause = "ARGO_SYNC_FAILED"
                break
            if not operation_failed(app, revision, timed_out=True):
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                cause = "ARGO_SYNC_TIMEOUT"
                break
            time.sleep(min(15, remaining))
    refs = {f"refs/tags/{APPS[n]}/v1.{run}.{failed_patch}" for n in latest}
    remote = git_bytes(ROOT, "ls-remote", "--refs", Fork(release.SOURCE).url, *sorted(refs))
    release.require(set(remote.decode().splitlines()) == {f"{revision}\t{ref}" for ref in refs},
                    "Joint rollback checkpoint changed")
    checks = []
    release.check(sha, evidence=checks)
    rollback_service(OPS, {**record, "gitopsRevision": revision}, checks, release_settings(ROOT, sha),
                     receipt, cause, checkpoint=latest)
    # Never promote the failed source or publish a new release on a recovery attempt.
    raise ValueError("Joint rollback verified; deployment remains failed")


def deploy_group(sha, plan, images, checks, settings, retry, failed, evidence):
    # Retain all installed digests in the receipt, but publish only this group.
    selected = [name for name in ORDER if name in images]
    rollback = selected == [OPS, RUNNER] or (len(selected) == 1 and selected[0] in ROLLBACK_SERVICES)
    if retry:
        record = retry
        release.require(selected == [RUNNER] and images[RUNNER] == record["images"][RUNNER],
                        "Runner image changed after Ops publication")
    else:
        attempt = int(os.environ["GITHUB_RUN_ATTEMPT"])
        # Reserve the next patch for recovery without colliding with a workflow rerun.
        patch = 2 * attempt - 1 if rollback else attempt
        record = {
            "schema": 1, "repository": release.SOURCE, "sourceSha": sha,
            "account": os.environ["AWS_ACCOUNT_ID"], "region": os.environ["AWS_REGION"],
            "cluster": os.environ["EKS_CLUSTER_NAME"],
            "tag": release_tag(int(os.environ["GITHUB_RUN_ID"]), patch),
            "images": {**plan["installed"], **images},
            "selection": {
                "deploy": selected,
                "build": [name for name in selected if name in plan["build"]],
                "baselines": {name: plan["baselines"][name] for name in
                              ([RUNNER, OPS] if selected in ([OPS], [RUNNER]) else selected)},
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
        if group in ([OPS], [RUNNER]):
            targets.append(EVALUATION_PEER[group[0]])
        snapshot = {}
        check_installation(targets, snapshot=snapshot)
        for ns, name, mapping in release.TARGETS:
            if name not in targets:
                continue
            revision, _ = live_baseline(ns, name, mapping, for_rollback=rollback, snapshot=snapshot)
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
    try:
        rollout(record, settings, selected, False, 1200, before_push=before_push)
    except GitOpsDiagnosticError as error:
        failed.set()
        cause = error.details["code"]
        if rollback and cause in ("ARGO_SYNC_FAILED", "ARGO_SYNC_TIMEOUT"):
            with diagnostic_stage("rollback", APPS[group[0]]):
                rollback_service(group[0], record, checks, settings, evidence, cause)
        # Even a verified recovery must not promote the failed source to the web.
        raise
    evidence.write_bytes(encoded({**record, "verified": selected}))
    return record


def backend_tags():
    # Read all six tag tips together. Recheck the affected subset just before each push.
    prefixes = {name: app + "/" for name, app in APPS.items()}
    return latest_tags_by_prefix({**prefixes, "api-gateway": GATEWAY_PREFIX})


def backend_baselines(plan):
    latest = backend_tags()
    check_baselines(plan, ORDER, latest=latest)
    return latest["api-gateway"]


def check_gateway_tag(gateway_plan, baseline):
    release.require(gateway_plan.get("version") == list(baseline[0]) and gateway_plan.get("sha") == baseline[1],
                    "Gateway tag changed since build. Rerun the workflow")


def gateway_changed(sha, previous):
    paths = platform_release.GATEWAY_PATHS
    return platform_release.gateway_inputs(tracked_files(ROOT, sha, paths)) != platform_release.gateway_inputs(
        tracked_files(ROOT, previous, paths), previous=True,
    )


def baseline_identity(latest):
    """Only an automatic first attempt may carry forward a completed release."""
    base = os.environ.get("VERIFIED_SHA", "")
    verified = os.environ.get("BACKEND_VERIFIED_RUN", "")
    if (os.environ.get("GITHUB_EVENT_NAME") != "workflow_run" or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"
            or not release.gate.valid_sha(base) or not verified.isdecimal()
            or not 0 < int(verified) < int(os.environ["GITHUB_RUN_ID"])
            or any(version[0] > int(verified) for version, _ in latest.values())):
        return None
    return {"sha": base, "run": int(verified),
            "versions": {name: list(version) for name, (version, _) in latest.items()}}


def verified_baseline(sha, latest):
    proof = baseline_identity(latest)
    if proof and not subprocess.run(
        ["git", "merge-base", "--is-ancestor", proof["sha"], sha], cwd=ROOT,
        stderr=subprocess.DEVNULL,
    ).returncode:
        return proof
    return None


def reuse_backend(sha, plan, receipt):
    check_checkout(sha)
    release.check(sha)
    release.validate_selection(plan, sha)
    latest = backend_tags()
    # Ancestry and unfinished Ops/Runner work were checked against these immutable commits in plan.
    proof = baseline_identity(latest)
    release.require(proof and plan.get("verifiedBaseline") == proof and not deploy_required(plan)
                    and not plan["build"] and plan["reuse"] == plan["installed"],
                    "Cannot reuse the previous deployment")
    check_baselines(plan, ORDER, latest=latest)
    check_gateway_tag(plan["gateway"], latest["api-gateway"])
    release.write_receipt(receipt, sha, plan, plan["reuse"], os.environ["AWS_ACCOUNT_ID"],
                          os.environ["AWS_REGION"], os.environ["EKS_CLUSTER_NAME"])
    record = json.loads(receipt.read_text())
    validate_record(record, sha)
    record["verifiedByRun"] = proof["run"]
    receipt.write_bytes(encoded(record))


def backend_plan(sha):
    """Plan from immutable Git records without AWS credentials or cluster access."""
    check_checkout(sha)
    release.check_head(sha)
    release.require(not bootstrap_release(), "Unexpected release target")
    latest = backend_tags()
    plan = selection(sha, latest)
    version, previous = latest["api-gateway"]
    plan["gateway"] = {"changed": gateway_changed(sha, previous),
                       "version": list(version), "sha": previous}
    retry = joint_retry(sha, latest)
    if retry:
        plan["jointRetry"] = retry
        if latest[OPS][1] != retry:
            # Git already records a rollback. No new images or deployment on this attempt.
            plan.update(build=[], deploy=[], reuse=plan["installed"].copy())
    if os.environ.get("GITHUB_RUN_ATTEMPT", "1") != "1":
        pending, _ = rerun_checkpoints(sha)
        if pending:
            # A manually rerun workflow may also restart planning after the odd tag was superseded.
            plan.update(rollbackRetry=sorted(pending), build=[], deploy=[], reuse=plan["installed"].copy())
            plan["gateway"]["changed"] = rollback_watch.GATEWAY in pending
    proof = verified_baseline(sha, latest)
    if proof:
        plan["verifiedBaseline"] = proof
        if not deploy_required(plan):
            pending_runner(sha, plan)
    return plan


def deploy_required(plan):
    return bool(plan.get("jointRetry") or plan.get("rollbackRetry") or plan["deploy"] or plan["gateway"]["changed"])


def backend_action(plan):
    if deploy_required(plan):
        return "deploy"
    return "reuse" if plan.get("verifiedBaseline") else "verify"


def check_live_plan(plan, snapshot=None):
    release.require(plan["deploy"] == [name for name in ORDER if name in plan["deploy"]]
                    and all(isinstance(plan.get(key), dict) and set(plan[key]) == set(ORDER)
                            for key in ("baselines", "installed")), "Invalid deployment baselines")
    for ns, name, mapping in release.TARGETS:
        revision, previous = live_baseline(ns, name, mapping, snapshot=snapshot)
        if revision != plan["baselines"][name]:
            raise GitOpsDiagnosticError("deploy.baseline", ValueError("Unobserved service tag"), APPS[name])
        release.require(previous["images"][name] == plan["installed"][name],
                        "Installation changed since planning. Rerun the workflow")
        if name in plan["reuse"]:
            release.require(plan["reuse"][name] == previous["images"][name],
                            "Reused image changed since planning")


def build_images(sha, receipt, plan, *, snapshot=None, target=None):
    check_checkout(sha)
    release.require(plan["build"], "No images selected for build")
    release.validate_selection(plan, sha)
    latest = backend_tags()
    if (snapshot is None and plan.get("verifiedBaseline")
            and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"):
        release.require(baseline_identity(latest) == plan["verifiedBaseline"],
                        "Build baseline changed since planning")
    else:
        check_live_plan(plan, snapshot)
    check_baselines(plan, ORDER, latest=latest)
    check_gateway_tag(plan["gateway"], latest["api-gateway"])
    release.check_head(sha)
    release.publish_images(sha, receipt, plan, target=target)


def checked_receipt(sha, receipt, plan, *, snapshot=None, target=None):
    check_checkout(sha)
    release.validate_selection(plan, sha)
    check_live_plan(plan, snapshot)
    if not plan["build"]:
        release.write_receipt(receipt, sha, plan, plan["reuse"], *(target or release.settings()))
    record = json.loads(receipt.read_text())
    validate_record(record, sha)
    release.require(record["selection"] == plan, "Build receipt differs from deployment plan")
    release.require(all(record["images"][name] == image for name, image in plan["reuse"].items()),
                    "Reused image changed since planning")
    return record["images"]


def verify_unchanged(sha, receipt, plan, *, snapshot=None, target=None):
    release.require(not plan["build"] and not deploy_required(plan), "Unexpected deployment skip")
    checks = []
    release.check(sha, evidence=checks)
    checked_receipt(sha, receipt, plan, snapshot=snapshot, target=target)
    pending_runner(sha, plan)
    verify_deployed(sha, plan, {}, release_settings(ROOT, sha))
    confirm_ci(sha, checks)


def deploy(sha, receipt, plan, *, snapshot=None, target=None):
    release.require(deploy_required(plan), "No deployment selected")
    if os.environ.get("GITHUB_RUN_ATTEMPT", "1") != "1":
        check_checkout(sha)
        if (plan.get("rollbackRetry") or plan["deploy"] != [OPS, RUNNER]
                or plan.get("gateway", {}).get("changed")):
            with diagnostic_stage("rollback"):
                pending, joint = rerun_checkpoints(sha)
                if plan.get("rollbackRetry"):
                    # A previous retry may have verified some of the originally pending targets.
                    release.require(pending and pending.keys() <= set(plan["rollbackRetry"]),
                                    "Rollback checkpoint changed")
                if pending:
                    resume_single_rollbacks(sha, receipt, plan, pending, joint)
        with diagnostic_stage("rollback", APPS[OPS]):
            resume_joint_rollback(sha, receipt, plan)
            # A watcher retry must never fall through to ordinary deployment if tags changed.
            release.require(os.environ.get("GITHUB_TRIGGERING_ACTOR") != "github-actions[bot]",
                            "Joint rollback checkpoint changed")
        if snapshot is None:
            snapshot = {}
            check_installation(snapshot=snapshot)
        if plan.get("jointRetry") and not plan["deploy"] and not plan["gateway"]["changed"]:
            unchanged = dict(plan)
            del unchanged["jointRetry"]
            return verify_unchanged(sha, receipt, unchanged, snapshot=snapshot, target=target)
    images = checked_receipt(sha, receipt, plan, snapshot=snapshot, target=target)
    deploy_services(sha, plan, images, receipt)


def deploy_services(sha, plan, images, receipt):
    checks = []
    with diagnostic_stage("wait.initial_ci"):
        release.check(sha, evidence=checks)
    with diagnostic_stage("wait.settings"):
        settings = release_settings(ROOT, sha)
    gateway_plan = plan.get("gateway")
    release.require(isinstance(gateway_plan, dict) and type(gateway_plan.get("changed")) is bool,
                    "Missing or invalid Gateway plan")
    baseline = backend_baselines(plan)
    check_gateway_tag(gateway_plan, baseline)
    gateway = gateway_plan["changed"]
    retry = pending_runner(sha, plan)
    selected = plan["deploy"]
    pair = [name for name in (OPS, RUNNER) if name in selected]
    groups = [[name] for name in selected if name not in pair]
    if pair:
        groups.append(pair)

    failed = Event()
    # A resumed Runner may still roll back Ops. Wait for the whole pair in that case.
    upstreams = ("core-service", OPS)
    dependencies = {name for name in upstreams if name in selected}
    if retry:
        dependencies.add(RUNNER)

    def run_gateway(required):
        # Wait on the exact deployment futures, never just the image upload or tag push.
        expected = {name: plan["baselines"][name] for name in upstreams}
        for name, task in required.items():
            record = task.result()
            if name in expected:
                expected[name] = record["gitopsRevision"]
        with diagnostic_stage("gateway"):
            deploy_gateway(sha, receipt.with_name("gateway.json"), expected_upstreams=expected, baseline=baseline)

    def run(group, images):
        try:
            with diagnostic_stage("deploy.group", APPS[group[0]]):
                return deploy_group(sha, plan, images, checks, settings,
                                    retry if group == [RUNNER] else None, failed,
                                    receipt.with_name("release-" + group[0] + ".json"))
        except Exception:
            failed.set()
            raise

    with ThreadPoolExecutor(max_workers=max(1, len(groups) + int(gateway))) as pool:
        tasks = {group[0]: pool.submit(run, group, {name: images[name] for name in group})
                 for group in groups}
        if gateway:
            gateway_task = pool.submit(run_gateway, {name: tasks[name] for name in dependencies})
        records = {key: task.result() for key, task in tasks.items()}
        if gateway:
            gateway_task.result()
    # Only a single independent service returns directly from a successful rollout.
    # A peer, a Gateway, or a retry can leave a gap that requires a fresh read.
    single = (len(selected) == 1 and not pair and not gateway and not retry
              and os.environ.get("GITHUB_RUN_ATTEMPT") == "1")
    verify_deployed(sha, plan, {name: records[g[0]] for g in groups for name in g}, settings,
                    just_verified=selected[0] if single else None)
    print(json.dumps({"event": "eks_gitops_checkpoint", "stage": "wait.argo_verified",
                      "services": selected}), flush=True)
    with diagnostic_stage("wait.final_ci"):
        confirm_ci(sha, checks)


def main():
    _release_record_bytes.cache_clear()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "backend-reuse", "verify-unchanged", "preflight", "build", "bootstrap",
                                            "deploy", "gateway", "pre-build-check", "final-health-check"))
    parser.add_argument("--sha", required=True)
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--check-web", action="store_true")
    args = parser.parse_args()
    if args.command in ("preflight", "build", "deploy", "backend-reuse", "verify-unchanged") and not args.plan:
        parser.error(args.command + " requires --plan")
    if args.command in ("build", "bootstrap", "deploy", "gateway", "backend-reuse", "verify-unchanged") and not args.receipt:
        parser.error(args.command + " requires --receipt")
    with diagnostic_stage(args.command):
        if args.command == "final-health-check":
            final_health_check(args.sha)
        elif args.command == "gateway":
            deploy_gateway(args.sha, args.receipt)
        elif args.command == "pre-build-check":
            pre_build_check(args.sha)
        elif args.command == "backend-reuse":
            reuse_backend(args.sha, json.loads(args.plan.read_text()), args.receipt)
        elif args.command == "plan":
            plan = backend_plan(args.sha)
            outputs = {
                "plan": plan,
                "gateway_changed": plan["gateway"]["changed"],
                "build_required": bool(plan["build"]),
            }
            print(json.dumps({key: plan[key] for key in ("build", "deploy", "gateway")}))
            with open(os.environ["GITHUB_OUTPUT"], "a") as output:
                print("backend_action=" + backend_action(plan), file=output)
                for key, value in outputs.items():
                    print(key + "=" + json.dumps(value), file=output)
        elif args.command == "preflight":
            snapshot, _ = preflight()
            plan = selection(args.sha, snapshot=snapshot)
            args.plan.write_bytes(encoded(plan))
            print(json.dumps({key: plan[key] for key in ("build", "deploy")}))
        else:
            plan = None if args.command == "bootstrap" else json.loads(args.plan.read_text())
            with diagnostic_stage("preflight"):
                if args.command == "deploy" and os.environ.get("GITHUB_RUN_ATTEMPT", "1") != "1":
                    # An already-published rollback may still be syncing. Wait before the idle check.
                    snapshot, target = preflight(permissions_only=True)
                elif (args.command == "build" and plan.get("verifiedBaseline")
                        and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"):
                    snapshot, target = preflight(permissions_only=True)
                else:
                    snapshot, target = preflight()
            release.require(bootstrap_release() == (args.command == "bootstrap"), "Unexpected release target")
            if args.command == "bootstrap":
                release.require(os.environ.get("GITHUB_ACTIONS") == "true", "Bootstrap requires Actions")
                release.publish(args.sha, args.receipt, selection(args.sha), target=target)
                publish(args.sha, args.receipt)
                wait(args.sha, args.receipt, connected=True)
                return
            release.require(type(plan["gateway"]["changed"]) is bool, "Invalid Gateway plan")
            if args.command == "deploy":
                deploy(args.sha, args.receipt, plan, snapshot=snapshot, target=target)
            elif args.command == "verify-unchanged":
                verify_unchanged(args.sha, args.receipt, plan, snapshot=snapshot, target=target)
                if args.check_web:
                    pre_build_check(args.sha, connected=True)
            else:
                build_images(args.sha, args.receipt, plan, snapshot=snapshot, target=target)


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
