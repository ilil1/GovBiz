"""Publish a tested source tag only for each changed Argo CD platform Application."""

import argparse
import os
import re
import sys
from functools import cache
from pathlib import Path

import yaml

from deployment import source_checks
from deployment_candidate import PREFIX, git_bytes, tracked_files
from promote_image import UniqueLoader
from repository import from_ci

ROOT = Path(__file__).resolve().parents[3]
CHART = PREFIX + "charts/govbiz-platform"
GATEWAY = "infrastructure/eks/api-gateway"
PROFILES = CHART + "/profiles.yaml"


def tag_root(environment):
    if environment not in ("eks", "local"):
        raise ValueError("Unknown platform environment")
    return f"govbiz-platform-{environment}/"


def tracking(environment, profile):
    if not re.fullmatch("[a-z][a-z0-9-]*", profile) or (profile == "api-gateway" and environment != "eks"):
        raise ValueError("Invalid platform profile")
    return {"tagPrefix": tag_root(environment) + profile + "/", "targetRevision": ">=1.0.0 <2.0.0"}


def release_inputs(root, sha, environment):
    """The shared template affects every Helm release. Each profile owns only its section."""
    paths = (CHART, GATEWAY) if environment == "eks" else (CHART,)
    files = tracked_files(root, sha, paths)
    profiles = yaml.load(files.pop(PROFILES), Loader=UniqueLoader)
    common = {k: v for k, v in files.items() if k.startswith(CHART + "/") and not k.endswith(".md")}
    if CHART + "/templates/resources.yaml" not in common or not profiles or "api-gateway" in profiles:
        raise ValueError("Incomplete platform chart")
    inputs = {}
    for profile, layout in profiles.items():
        tracking(environment, profile)
        resources = layout["resources"]
        workloads = set(resources.get("Deployment", [])) | set(resources.get("StatefulSet", []))
        for name, digest in layout.get("imageDigests", {}).items():
            if name not in workloads or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                raise ValueError("Invalid platform workload or image digest")
        inputs[profile] = (common, layout)
    if environment == "eks":
        gateway = {k: v for k, v in files.items() if k.startswith(GATEWAY + "/") and not k.endswith(".md")}
        if GATEWAY + "/kustomization.yaml" not in gateway:
            raise ValueError("Missing Gateway Kustomization")
        inputs["api-gateway"] = gateway
    return inputs


def latest_tags(root, environment):
    prefix = "refs/tags/" + tag_root(environment)
    rows = git_bytes(root, "for-each-ref", "--format=%(refname) %(objectname) %(objecttype)", prefix)
    latest = {}
    for row in rows.decode().splitlines():
        ref, sha, kind = row.split()
        match = re.fullmatch(r"([a-z][a-z0-9-]*)/v1\.([1-9]\d*)\.([1-9]\d*)", ref.removeprefix(prefix))
        if not match or kind != "commit":
            raise ValueError("Unexpected platform tag")
        profile, run_id, attempt = match.groups()
        version = (int(run_id), int(attempt))
        if profile not in latest or version > latest[profile][0]:
            latest[profile] = (version, sha)
    return latest


def changed_profiles(root, sha, environment, selected=None):
    @cache
    def inputs(commit):
        return release_inputs(root, commit, environment)

    current = inputs(sha)
    latest = latest_tags(root, environment)
    if latest.keys() - current.keys():
        raise ValueError("Review retired platform Applications before removing a profile")
    for profile in sorted(current if selected is None else selected):
        version, previous = latest.get(profile, ((0, 0), None))
        if previous is None or inputs(previous)[profile] != current[profile]:
            yield profile, version


def verify_baseline(root, sha, environment, docs):
    profiles = set()
    for doc in docs:
        if doc["kind"] == "Application":
            source = doc["spec"]["source"]
            profiles.add("api-gateway" if source["path"] == GATEWAY else source["helm"]["valuesObject"]["profile"])
    if not profiles or any(changed_profiles(root, sha, environment, profiles)):
        raise ValueError("Fetch release tags and review the latest released inputs before adoption")


def publish(root, url, sha, environment, run_id, attempt, recheck):
    if git_bytes(root, "rev-parse", "HEAD").decode().strip() != sha:
        raise ValueError("Checkout must match the tested commit")
    if min(run_id, attempt) < 1:
        raise ValueError("Expected positive Actions run and attempt numbers")
    tags = []
    for profile, previous in changed_profiles(root, sha, environment):
        if (run_id, attempt) <= previous:
            raise ValueError("Refusing to supersede a newer platform release")
        tags.append(tracking(environment, profile)["tagPrefix"] + f"v1.{run_id}.{attempt}")
    if tags:
        recheck()
        git_bytes(root, "push", "--atomic", url, *(f"{sha}:refs/tags/{tag}" for tag in tags))
    return tags


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", choices=("eks", "local"), required=True)
    parser.add_argument("--sha", required=True)
    args = parser.parse_args()
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise ValueError("Platform releases run only in GitHub Actions")
    fork = from_ci().require_personal_publish()
    if args.environment == "eks":
        sys.path.insert(0, str(ROOT / "infrastructure/eks"))
        import release as eks_release

        def recheck():
            eks_release.check(args.sha)
    else:
        if any(os.environ.get(key) != "true" for key in ("MSA_RELEASE_ENABLED", "LOCAL_ARGO_RELEASE_ENABLED")):
            raise ValueError("Local Argo release is disabled")

        def recheck():
            source_checks(fork, args.sha)

    tags = publish(ROOT, fork.url, args.sha, args.environment, int(os.environ["GITHUB_RUN_ID"]),
                   int(os.environ["GITHUB_RUN_ATTEMPT"]), recheck)
    print("Published " + ", ".join(tags) if tags else "No platform inputs changed.")


if __name__ == "__main__":
    main()
