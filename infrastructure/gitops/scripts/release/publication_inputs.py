"""Read pinned Git inputs and render verified service images for local use."""

import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "release"))

from infrastructure.gitops.scripts.release.chart_paths import PREFIX, SERVICE_BASES, previous_path, split_path
from infrastructure.gitops.scripts.release import overlays
from infrastructure.gitops.scripts.local.bootstrap_apps import from_settings
from infrastructure.gitops.scripts.validation.check_msa import NAMESPACE, SERVICES, policy_errors
from infrastructure.gitops.scripts.validation.check_portfolio import free_runtime_errors
from gate import valid_sha
from infrastructure.gitops.scripts.release.promote_image import validate_receipt, validate_source
from publish import SERVICE_PATHS
from infrastructure.gitops.scripts.release.sync_images import prepare, validate_record

HELM_VERSION = "v4.3.0"
KUBE_VERSION = "1.36.4"
TEST_CONFIG = PREFIX + "scripts/smoke/config"
SETTINGS_PATHS = (
    TEST_CONFIG,
    PREFIX + "applications/overlays/integration-test",
    PREFIX + "applications/overlays/local",
    PREFIX + "applications/base/web",
    PREFIX + "applications/base/evaluation-runner",
)


def encoded(value):
    return (
        json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
    ).encode()


def digest(payload):
    return hashlib.sha256(payload).hexdigest()


def git_bytes(root, *args, data=None):
    return subprocess.check_output(
        ["git", "-C", str(root), *args], input=data, timeout=60
    )


def tracked_files(root, revision, paths=()):
    if not valid_sha(revision):
        raise ValueError("A full Git revision is required")
    entries = git_bytes(root, "ls-tree", "-r", "-z", revision, "--", *paths).split(
        b"\0"
    )
    result = {}
    for entry in filter(None, entries):
        metadata, raw_path = entry.split(b"\t", 1)
        mode, kind, blob = metadata.split()
        path = raw_path.decode("utf-8")
        if (
            mode != b"100644"
            or kind != b"blob"
            or "\\" in path
            or any(part in {"", ".", ".."} for part in path.split("/"))
        ):
            raise ValueError("Deployment inputs must be regular tracked files")
        size = int(git_bytes(root, "cat-file", "-s", blob.decode()))
        if size > 1024 * 1024:
            raise ValueError("Deployment input exceeds 1 MiB")
        result[path] = git_bytes(root, "cat-file", "blob", blob.decode())
        if len(result) > 100 or sum(map(len, result.values())) > 4 * 1024 * 1024:
            raise ValueError("Deployment snapshot exceeds its bounded file budget")
    return result


def bootstrap_inputs(root, sha, paths):
    """Read one complete layout from the pinned commit, never mix two revisions."""
    for convert in (None, split_path, previous_path):
        directories = {(convert(path) if convert else path): path for path in paths}
        # Older pinned revisions keep their original Git paths. Normalize only the temporary checkout.
        integration = PREFIX + "applications/overlays/integration-test"
        archived = PREFIX + "applications/overlays/smoke"
        if integration in directories:
            directories[archived] = integration
        files = tracked_files(root, sha, tuple(directories))
        if integration in directories and any(path.startswith(integration + "/") for path in files):
            files = {path: data for path, data in files.items() if not path.startswith(archived + "/")}
        if not any(name.startswith(PREFIX) for name in files):
            continue
        normalized = {}
        for name, payload in files.items():
            directory = next(path for path in directories if name == path or name.startswith(path + "/"))
            normalized[directories[directory] + name[len(directory):]] = payload
        # Older commits stored the runner configuration beside the Kustomize patches.
        if TEST_CONFIG in directories and not any(key.startswith(TEST_CONFIG + "/") for key in normalized):
            for key in tuple(normalized):
                if key.startswith(integration + "/") and key.endswith(("/settings.yaml", "/registry.yaml")):
                    normalized[TEST_CONFIG + key[len(integration):]] = normalized.pop(key)
        return normalized, convert
    raise ValueError("Missing bootstrap inputs at the pinned revision")


def write_files(root, files):
    root = Path(root)
    for name, payload in files.items():
        path = root / name
        if (
            not path.resolve().is_relative_to(root.resolve())
            or path.resolve() != path.absolute()
        ):
            raise ValueError(
                "Deployment file escapes its directory or contains a symlink"
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)


def argo_project(fork):
    destination = {"server": "https://kubernetes.default.svc", "namespace": NAMESPACE}
    return {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "AppProject",
        "metadata": {"name": "govbiz-fork", "namespace": "argocd"},
        "spec": {
            "sourceRepos": [fork.url],
            "destinations": [destination],
            "clusterResourceWhitelist": [],
            "namespaceResourceWhitelist": [
                {"group": "apps", "kind": "Deployment"},
                {"group": "", "kind": "Service"},
                {"group": "batch", "kind": "Job"},
            ],
        },
    }


def argo_resources(fork, revision):
    if not valid_sha(revision):
        raise ValueError("A pinned source revision is required")
    project = argo_project(fork)
    destination = project["spec"]["destinations"][0]
    apps = [
        {
            "apiVersion": "argoproj.io/v1alpha1",
            "kind": "Application",
            "metadata": {"name": "govbiz-fork-" + service, "namespace": "argocd"},
            "spec": {
                "project": "govbiz-fork",
                "source": {
                    "repoURL": fork.url,
                    "targetRevision": revision,
                    "path": PREFIX + "applications/base/" + service,
                    "kustomize": {},
                },
                "destination": destination,
                "syncPolicy": {
                    "automated": {"enabled": False, "prune": False, "selfHeal": False},
                    "syncOptions": ["FailOnSharedResource=true"],
                    "retry": {
                        "limit": 0,
                        "backoff": {
                            "duration": "10s",
                            "factor": 2,
                            "maxDuration": "3m",
                        },
                    },
                },
            },
        }
        for service in SERVICES
    ]
    return [project, *apps]


def render(root, settings):
    result = {}
    for service in SERVICES:
        values = settings[service]
        problems = free_runtime_errors(service, values)
        objects = from_settings(service, values, root)
        problems.extend(
            policy_errors(
                service,
                objects,
                require_ops_migration=True,
                ops_sync_enabled=values.get("opsSync", {}).get("enabled", False),
            )
        )
        if problems:
            raise ValueError("\n".join(problems))
        deployment = next(item for item in objects if item["kind"] == "Deployment")
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        if (
            container["image"]
            != values["image"]["repository"] + "@" + values["image"]["digest"]
        ):
            raise ValueError("Rendered image differs from the verified receipt")
        env = {item["name"]: item.get("value") for item in container["env"]}
        problems = free_runtime_errors(service, {"env": env})
        if len(env) != len(container["env"]):
            problems.append("Duplicate rendered environment variables are forbidden")
        if any(
            re.search(
                r"(PASSWORD|SECRET|TOKEN|API_KEY|SERVICE_KEY|PRIVATE_KEY)$",
                key,
                re.IGNORECASE,
            )
            and value is not None
            for key, value in env.items()
        ):
            problems.append("Rendered credentials must use Secret references")
        if problems:
            raise ValueError("\n".join(problems))
        overlays.verify_overlay(root / "applications/base" / service, objects)
        result[service] = encoded(objects)
    return result


def release_files(
    root,
    fork,
    source_sha,
    publisher_id,
    receipts,
):
    """Render verified images using only the published commit's tracked inputs."""
    if not valid_sha(source_sha) or type(publisher_id) is not int or publisher_id <= 0:
        raise ValueError("Invalid published source or publisher identity")
    paths = SERVICE_BASES
    legacy = PREFIX + "bootstrap/environments/portfolio"
    source, previous = bootstrap_inputs(
        root, source_sha, (*paths, *SETTINGS_PATHS, PREFIX + "bootstrap/smoke", legacy)
    )
    if not all(path + "/kustomization.yaml" in source for path in SERVICE_BASES):
        raise ValueError("A new release requires all four Kustomize bases")
    if len(receipts) != 4 or {item["service"] for item in receipts} != set(SERVICES):
        raise ValueError("Four image receipts are required")
    for receipt in receipts:
        validate_receipt(receipt, fork)
        service = receipt["service"]
        service_tree = (
            git_bytes(root, "rev-parse", f"{source_sha}:backend/{service}")
            .decode()
            .strip()
        )
        release_tree = (
            git_bytes(root, "rev-parse", f"{source_sha}:infrastructure/release")
            .decode()
            .strip()
        )
        identities = {"backend/" + service: service_tree}
        for path in SERVICE_PATHS.get(service, ())[1:]:
            if git_bytes(root, "ls-tree", source_sha, "--", path).strip():
                identities[path] = git_bytes(root, "rev-parse", f"{source_sha}:{path}").decode().strip()
        try:
            validate_source(receipt, identities, release_tree)
        except ValueError as error:
            raise ValueError("Receipt does not match the exact tracked source") from error
        if receipt["verifiedRevision"] != source_sha:
            raise ValueError("Receipt does not match the exact tracked source")
    record = {
        "repository": fork.repository,
        "branch": fork.branch,
        "verifiedRevision": source_sha,
        "visibility": receipts[0].get("visibility", "private"),
        "runId": publisher_id,
        "runUrl": f"https://github.com/{fork.repository}/actions/runs/{publisher_id}",
        "images": {r["service"]: r["repository"] + "@" + r["digest"] for r in receipts},
    }
    validate_record(record, fork)
    with tempfile.TemporaryDirectory(prefix="govbiz-publication-") as directory:
        checkout = Path(directory).resolve()
        write_files(checkout, source)
        gitops = checkout / PREFIX
        settings = prepare(gitops, receipts, fork)
        rendered = render(gitops, settings)
        files = {
            name: value
            for name, value in source.items()
            if any(name.startswith(path + "/") for path in paths)
        }
        for service in SERVICES:
            name = PREFIX + f"published/{service}.yaml"
            files[name] = yaml.safe_dump(
                settings[service], sort_keys=True,
                allow_unicode=True,
            ).encode()
            receipt = next(item for item in receipts if item["service"] == service)
            files[PREFIX + f"receipts/{service}.json"] = encoded(receipt)
            files[PREFIX + f"rendered/{service}.json"] = rendered[service]
        files[PREFIX + "published/release.json"] = encoded(record)
    if previous:
        return {previous(path): value for path, value in files.items()}
    return files
