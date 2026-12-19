"""Publish verified local release tags and prepare automatic Argo configuration."""

import argparse
import copy
import io
import json
import os
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path

import yaml
import sys

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from infrastructure.gitops.scripts.argocd.registration import ARGO, argo_units, git_source
from infrastructure.gitops.scripts.release.app_manifests import (
    APP_PATH, build, overlay_values, release_files, render_apps, render_release,
    git_references, runtime_settings, synced_version,
)
from infrastructure.gitops.scripts.validation.check_evaluation import LANGFUSE_ORIGIN
from infrastructure.gitops.scripts.release.deployment import commit_tree, source_checks
from infrastructure.gitops.scripts.release.publication_inputs import (
    SERVICES,
    digest,
    encoded,
    git_bytes,
    tracked_files,
    write_files,
)
from publish import (
    RUNNER,
    RUNNER_PATHS,
    RUNNER_RELEASE,
    SERVICE_PATHS,
    WEB,
    WEB_MODE,
    WEB_PATHS,
    input_key,
    workspace_input_key,
)
from repository import from_ci, from_origin
from infrastructure.gitops.scripts.release.sync_images import api

ROOT = Path(__file__).resolve().parents[4]
COMPONENTS = (*SERVICES, WEB, RUNNER)
WORKLOADS = (*SERVICES, WEB, RUNNER)
PROMPT_ENV = {
    "ai-service": ("LLMOPS_PROMPT_RELEASES_ENABLED", "LANGFUSE_ENABLED"),
    "ops-service": ("LLMOPS_PROMPT_RELEASES_ENABLED",),
}
TAG_PREFIX = "govbiz-local/"
WORKFLOW = ".github/workflows/local-release.yml"
SOURCE_PATHS = (APP_PATH,)


def release_tag(run_id, attempt):
    if any(type(value) is not int or value <= 0 for value in (run_id, attempt)):
        raise ValueError("Positive run and attempt identities are required")
    return f"{TAG_PREFIX}v1.{run_id}.{attempt}"


def validate_receipt(root, fork, sha, service, receipt):
    """Recompute provenance from Git blobs, never trust uploaded input identities."""
    publisher = (
        git_bytes(root, "rev-parse", sha + ":infrastructure/release").decode().strip()
    )
    shared = service in SERVICE_PATHS and any(
        git_bytes(root, "ls-tree", sha, "--", path).strip()
        for path in SERVICE_PATHS[service][1:]
    )
    if service in SERVICES and not shared:
        tree = (
            git_bytes(root, "rev-parse", sha + ":backend/" + service).decode().strip()
        )
        key = input_key(tree, publisher)
        source = {"schemaVersion": 2, "sourceTree": tree}
    else:
        paths = (SERVICE_PATHS[service] if shared else RUNNER_PATHS
                 if service == RUNNER else WEB_PATHS)
        hashes = (
            git_bytes(root, "rev-parse", *(sha + ":" + path for path in paths))
            .decode()
            .splitlines()
        )
        inputs = dict(zip(paths, hashes, strict=True))
        key = workspace_input_key(service, inputs, publisher)
        source = {
            "schemaVersion": 5 if shared else 3 if service == RUNNER else 4,
            "sourceInputs": inputs,
            "publisherTree": publisher,
        }
        if service == RUNNER:
            source["executionReleaseSha256"] = digest(
                git_bytes(root, "show", sha + ":" + RUNNER_RELEASE)
            )
        elif service == WEB:
            source["webMode"] = WEB_MODE
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", str(receipt.get("digest", ""))):
        raise ValueError("An immutable image digest is required")
    expected = {
        **source,
        "service": service,
        "repository": fork.image(service),
        "digest": receipt["digest"],
        "tag": "src-" + key,
        "inputKey": key,
        "platform": "linux/amd64",
        "verifiedRevision": sha,
        "visibility": "public",
    }
    if receipt != expected:
        raise ValueError(
            "Receipt differs from the tested source, policy or public package"
        )
    return expected


def receipts_for_run(root, fork, sha, run_id, attempt, get=api):
    run = get(f"repos/{fork.repository}/actions/runs/{run_id}")
    if (
        run.get("id") != run_id
        or run.get("run_attempt") != attempt
        or run.get("path") != WORKFLOW
        or run.get("head_sha") != sha
        or run.get("head_branch") != fork.branch
        or run.get("event") not in {"workflow_run", "workflow_dispatch"}
        or run.get("repository", {}).get("full_name") != fork.repository
        or run.get("head_repository", {}).get("full_name") != fork.repository
    ):
        raise ValueError("Untrusted local publisher run")
    response = get(
        f"repos/{fork.repository}/actions/runs/{run_id}/artifacts?per_page=100"
    )
    artifacts = response["artifacts"]
    names = {f"local-receipt-{attempt}-{name}" for name in COMPONENTS}
    selected = [item for item in artifacts if item.get("name") in names]
    if (
        response.get("total_count") != len(artifacts)
        or len(selected) != len(names)
        or {a["name"] for a in selected} != names
    ):
        raise ValueError("All six current-attempt receipts are required")
    receipts = {}
    for artifact in selected:
        origin = artifact.get("workflow_run", {})
        if (
            artifact.get("expired") is not False
            or origin.get("id") != run_id
            or origin.get("head_sha") != sha
            or origin.get("head_branch") != fork.branch
            or origin.get("repository_id") != run["repository"]["id"]
            or origin.get("head_repository_id") != run["repository"]["id"]
            or not 0 < artifact.get("size_in_bytes", 0) < 16384
        ):
            raise ValueError("Invalid receipt origin, expiry or size")
        payload = get(
            f"repos/{fork.repository}/actions/artifacts/{artifact['id']}/zip",
            binary=True,
        )
        if len(payload) != artifact["size_in_bytes"] or "sha256:" + digest(
            payload
        ) != artifact.get("digest"):
            raise ValueError("Receipt archive checksum mismatch")
        service = artifact["name"].removeprefix(f"local-receipt-{attempt}-")
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            entries = archive.infolist()
            if (
                len(entries) != 1
                or entries[0].filename != service + ".json"
                or entries[0].file_size > 8192
            ):
                raise ValueError("Unexpected receipt archive contents")
            receipts[service] = validate_receipt(
                root, fork, sha, service, json.loads(archive.read(entries[0]))
            )
    return receipts


def deployment_hooks(migration, tag, command="local_release"):
    hooks = []
    for phase, hook in (("prepare", "PreSync"), ("resume", "PostSync")):
        job = copy.deepcopy(migration)
        job["metadata"]["name"] = "ops-service-release-" + phase
        job["metadata"]["annotations"]["argocd.argoproj.io/hook"] = hook
        job["spec"]["activeDeadlineSeconds"] = 600
        if phase == "resume":
            # Evaluation ingress permits Ops; omit instance labels to avoid API traffic.
            job["spec"]["template"]["metadata"]["labels"] = {
                "app.kubernetes.io/name": "ops-service"
            }
        job["spec"]["template"]["spec"]["containers"][0]["command"] = [
            "python",
            "manage.py",
            command,
            phase,
            "--release",
            tag,
        ]
        hooks.append(job)
    return hooks


def bundle(root, fork, sha, tag, receipts, kubectl="kubectl"):
    """One atomic Kustomize release containing only the verified apps."""
    if set(receipts) != set(COMPONENTS):
        raise ValueError("Incomplete local release")
    for name, receipt in receipts.items():
        validate_receipt(root, fork, sha, name, receipt)
    images = {name: r["repository"] + "@" + r["digest"] for name, r in receipts.items()}
    with tempfile.TemporaryDirectory(prefix="govbiz-local-release-") as directory:
        checkout = Path(directory).resolve()
        write_files(checkout, tracked_files(root, sha, SOURCE_PATHS))
        apps, _ = render_apps(checkout, "local", images, kubectl=kubectl)
    ops = apps["ops-service"]
    migration = next(row for row in ops if row["kind"] == "Job")
    ops.remove(migration)
    ops.extend(deployment_hooks(migration, tag))
    files = release_files(apps)
    render_release(files, kubectl=kubectl)
    files["release-record.json"] = encoded(
        {
            "schema": "govbiz-local-release-v1",
            "repository": fork.repository,
            "sourceSha": sha,
            "tag": tag,
            "receipts": receipts,
            "files": {path: digest(data) for path, data in files.items()},
        }
    )
    return files


def runtime_environment(env, managed):
    """Keep installation-specific entries in order. Never silently drop a reference."""
    if not isinstance(env, list):
        raise ValueError("The installed environment must be an array")
    kept = []
    seen = set()
    for item in env:
        key = item.get("name") if isinstance(item, dict) else None
        if not isinstance(key, str) or not key:
            raise ValueError("Missing name in the installed environment")
        if key in seen:
            raise ValueError("Duplicate environment variable in the installed workload")
        seen.add(key)
        if (
            set(item) - {"name", "value", "valueFrom"}
            or not isinstance(item.get("value", ""), str)
            or ("valueFrom" in item and (
                "value" in item or not isinstance(item["valueFrom"], dict) or not item["valueFrom"]
            ))
        ):
            raise ValueError("Invalid environment variable or reference")
        if key.endswith(("_API_KEY", "_PASSWORD", "_SECRET", "_SECRET_KEY", "_TOKEN")) and item.get("value"):
            raise ValueError("Installed credentials must use Secret references")
        if key == "OPENAI_API_KEY" and "valueFrom" not in item and not item.get("value"):
            continue  # Old free runner used an empty placeholder.
        if key not in managed:
            kept.append(item)
        elif set(item) != {"name", "value"} or not isinstance(item["value"], str):
            raise ValueError("A public variable conflicts with a runtime reference")
    return kept


def results_claim(pod):
    data = [volume for volume in pod.get("volumes", []) if volume["name"] == "data"]
    claim = data[0].get("persistentVolumeClaim", {}).get("claimName") if len(data) == 1 else None
    if not isinstance(claim, str) or not claim.strip():
        raise ValueError("Expected a single data volume referencing the existing results PVC")
    return claim


def has_extra_settings(pod, runner):
    """Never silently discard a second claim or a bulk environment source."""
    return any(c.get("envFrom") for c in pod["containers"]) or any(
        "persistentVolumeClaim" in volume and (not runner or volume["name"] != "data")
        for volume in pod.get("volumes", [])
    )


def runtime_values(
    runtime,
    workloads=WORKLOADS,
    *,
    replica_bounds=None,
    managed_env=PROMPT_ENV,
    require_free=True,
):
    """Keep installed environment/Secret references and results PVC, never images."""
    deployments = [
        row
        for row in runtime["items"]
        if row.get("kind") == "Deployment"
        and row.get("metadata", {}).get("name") in workloads
    ]
    by_name = {row["metadata"]["name"]: row for row in deployments}
    if len(deployments) != len(workloads) or set(by_name) != set(workloads):
        raise ValueError("Export all installed application Deployments")
    values = {}
    for name in workloads:
        row = by_name[name]
        namespace = (
            "govbiz-evaluation" if name == RUNNER else "govbiz-msa"
        )
        minimum, maximum = (replica_bounds or {}).get(name, (1, 1))
        desired = row["spec"].get("replicas")
        if (
            row["metadata"]["namespace"] != namespace
            or type(desired) is not int
            or not minimum <= desired <= maximum
        ):
            raise ValueError("Only installed workloads within replica bounds can be adopted")
        pod = row["spec"]["template"]["spec"]
        containers = pod["containers"]
        expected = [name, "ops-sync"] if name == "ops-service" else [name]
        if [container["name"] for container in containers] != expected:
            raise ValueError("Unexpected container layout; review before adoption")
        if has_extra_settings(pod, name == RUNNER):
            raise ValueError("Review extra environment sources or volumes before adoption")
        if name in ("ops-service", RUNNER):
            environment = {
                item["name"]: item.get("value") for item in containers[0].get("env", [])
            }
            if require_free and any(
                environment.get(flag, "false") != "false"
                for flag in (
                    "LLMOPS_LIVE_ENABLED",
                    "LLMOPS_SCHEDULES_ENABLED",
                )
            ):
                raise ValueError(
                    "Initial adoption requires the free evaluation profile"
                )
            if require_free and name == "ops-service" and environment.get("LLMOPS_LIVE_FORCE_DISABLED") != "true":
                raise ValueError(
                    "Initial adoption requires the free evaluation profile"
                )
            if name == RUNNER and (
                environment.get("LLMOPS_OPS_API_URL")
                != "http://ops-service.govbiz-msa.svc.cluster.local:8000"
                or environment.get("LANGFUSE_BASE_URL") != LANGFUSE_ORIGIN
            ):
                raise ValueError(
                    "Complete the in-cluster evaluation migration before adoption"
                )
        environments = [
            runtime_environment(container.get("env", []), managed_env.get(name, ()))
            for container in containers
        ]
        if name == "ops-service" and environments[0] != environments[1]:
            raise ValueError("Ops API and sync environment must agree")
        values[name] = {"env": environments[0]}
        if pod.get("nodeSelector"):
            values[name]["nodeSelector"] = pod["nodeSelector"]
        if name == RUNNER:
            values[name]["existingClaim"] = results_claim(pod)
    return values


def local_settings(root):
    return runtime_settings(build(root / APP_PATH / "overlays/local"), "local")["runtime"]


def references(env, managed):
    retained = runtime_environment(env, managed)
    for entry in retained:
        if "valueFrom" not in entry:
            raise ValueError("Installed environment differs from deployment-patch.yaml, review variable " + entry["name"])
    return retained


def validate_local_references(runtime):
    settings = local_settings(ROOT)
    values = runtime_values(runtime, managed_env={k: v["env"] for k, v in settings.items()})
    for name, config in values.items():
        config["env"] = references(config["env"], ())
        if config.pop("nodeSelector", {}) != settings.get(name, {}).get("nodeSelector", {}):
            raise ValueError("Review installed node placement in the local deployment-patch.yaml")
    if values != git_references(settings):
        raise ValueError("Secret references or results PVC differ from the local overlay")


LOCAL_SERVICES = ARGO / "applications/local/services"


def register_local(fork, context):
    if not context.strip():
        raise ValueError("Specify the local kubectl context")
    kubectl = ["kubectl", "--context", context]
    runtime = subprocess.check_output([*kubectl, "get", "deployments", "-A", "-o", "json"])
    validate_local_references(json.loads(runtime))
    create = [*kubectl, "-n", "argocd", "create", "-k", str(LOCAL_SERVICES)]
    # Check the actual server preview, including name collisions, before writing either resource.
    preview = subprocess.check_output([*create, "--dry-run=server", "-o", "yaml"])
    project, app = yaml.safe_load_all(preview)
    for row, kind in ((project, "AppProject"), (app, "Application")):
        meta = row["metadata"]
        if (row["kind"], meta["namespace"], meta["name"]) != (kind, "argocd", "govbiz-local"):
            raise ValueError("Unexpected local Argo CD registration")
    if app["spec"]["project"] != "govbiz-local" or "FailOnSharedResource=true" not in app["spec"]["syncPolicy"]["syncOptions"]:
        raise ValueError("Check the local Argo project and shared resource protection")
    git_source(project, app, fork.url)
    subprocess.run(create, check=True)


def application(fork, runtime):
    validate_local_references(runtime)
    return list(argo_units("local", fork.url)["govbiz-local"])


def migrate_kustomize(fork, app, runtime):
    """Prepare a version-guarded merge patch for an installed local Helm Application."""
    version = synced_version(app)
    desired = application(fork, runtime)[1]
    source = desired["spec"]["source"]
    legacy = copy.deepcopy(app["spec"].get("source", {}))
    helm = legacy.pop("helm", {})
    patches = legacy.pop("kustomize", None)
    if (app.get("kind") != "Application" or app.get("operation") or app["spec"].get("sources")
            or any(app["metadata"].get(k) != v for k, v in desired["metadata"].items())
            or any(app["spec"].get(k) != desired["spec"][k] for k in ("project", "destination"))
            or legacy != source):
        raise ValueError("Unexpected local Argo CD target or source")
    if patches is not None and not helm:
        previous = overlay_values(patches, WORKLOADS, legacy=True)
        settings = local_settings(ROOT)
        expected = git_references(settings)
        for name, config in previous.items():
            service = "ops-service" if name.startswith("ops-service-release-") else name
            public = settings.get(service, {})
            if ("nodeSelector" in config and config["nodeSelector"] != public.get("nodeSelector", {})
                    or config.get("existingClaim") != expected[service].get("existingClaim")
                    or "env" in config and references(config["env"], public.get("env", {})) != expected[service]["env"]):
                raise ValueError("Installed environment, node placement or results PVC differs")
    elif patches is not None or helm != {"valuesObject": {"runtime": runtime_values(runtime)}}:
        raise ValueError("Installed environment, node placement or results PVC differs from Helm")
    return {
        "metadata": {"resourceVersion": version},
        "spec": {"source": {"helm": None, "kustomize": None}},
    }


def publish_tag(root, fork, sha, tag, files, recheck, *, tag_prefix=TAG_PREFIX):
    """Create an immutable tag, never a deployment branch, PR or force push."""
    ref = "refs/tags/" + tag
    if tag_prefix not in (TAG_PREFIX, "govbiz-eks/") or not re.fullmatch(
        re.escape(tag_prefix) + r"v1\.[1-9][0-9]*\.[1-9][0-9]*", tag
    ):
        raise ValueError("Invalid local release tag")
    existing = git_bytes(root, "ls-remote", "--refs", fork.url, ref).decode().strip()
    if existing:
        revision, found_ref = existing.split()
        if found_ref != ref:
            raise ValueError("Unexpected remote tag")
        git_bytes(root, "fetch", "--no-tags", fork.url, revision)
        if tracked_files(root, revision) != files:
            raise ValueError("Immutable release tag already has different contents")
        recheck()
        return revision
    revision = commit_tree(root, files, base=sha)
    recheck()  # Check current source, CI and artifact evidence immediately before publication.
    git_bytes(root, "push", fork.url, revision + ":" + ref)
    return revision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    publish = sub.add_parser("publish")
    publish.add_argument("--sha", required=True)
    publish.add_argument("--kubectl", default="kubectl")
    register = sub.add_parser("register", help="Check live local references and register with kubectl create -k")
    register.add_argument("--context", required=True)
    migrate = sub.add_parser("migrate-kustomize")
    migrate.add_argument("--application", type=Path, required=True)
    for command in (sub.add_parser("application"), migrate):
        command.add_argument("--runtime", type=Path, required=True)
        output = command.add_mutually_exclusive_group(required=True)
        output.add_argument("--output", type=Path)
        if command is not migrate:
            output.add_argument("--print-path", action="store_true", help="Print the checked Git directory for kubectl create -k")
    args = parser.parse_args()
    if args.action != "publish":
        fork = from_origin(ROOT).require_personal_publish()
        if args.action == "register":
            register_local(fork, args.context)
            return
        runtime = json.loads(args.runtime.read_text())
        if args.action == "application":
            if args.print_path:
                validate_local_references(runtime)
                print(LOCAL_SERVICES)
                return
            payload = yaml.safe_dump_all(application(fork, runtime), sort_keys=False)
        else:
            patch = migrate_kustomize(fork, json.loads(args.application.read_text()), runtime)
            payload = json.dumps(patch) + "\n"
        # Env values may contain private configuration. Never print or publish them.
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as output:
            output.write(payload)
        print("Automatic Argo configuration prepared; cluster unchanged.")
        return
    fork = from_ci().require_personal_publish()
    if (
        os.environ.get("LOCAL_ARGO_RELEASE_ENABLED") != "true"
        or os.environ.get("GITHUB_ACTIONS") != "true"
        or git_bytes(ROOT, "rev-parse", "HEAD").decode().strip() != args.sha
    ):
        raise ValueError("Publication requires the opted-in, tested Actions checkout")
    run_id, attempt = (
        int(os.environ["GITHUB_RUN_ID"]),
        int(os.environ["GITHUB_RUN_ATTEMPT"]),
    )
    checks = source_checks(fork, args.sha)
    receipts = receipts_for_run(ROOT, fork, args.sha, run_id, attempt)
    tag = release_tag(run_id, attempt)
    files = bundle(ROOT, fork, args.sha, tag, receipts, args.kubectl)
    files["source-checks.json"] = encoded(checks)

    def recheck():
        if (
            source_checks(fork, args.sha) != checks
            or receipts_for_run(ROOT, fork, args.sha, run_id, attempt) != receipts
        ):
            raise ValueError("Source, CI or publication evidence changed")

    revision = publish_tag(ROOT, fork, args.sha, tag, files, recheck)
    print(
        json.dumps(
            {
                "tag": tag,
                "revision": revision,
                "sourceSha": args.sha,
                "clusterVerified": False,
            }
        )
    )


if __name__ == "__main__":
    main()
