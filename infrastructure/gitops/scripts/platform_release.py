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
import official_charts as official
from promote_image import UniqueLoader
from repository import from_ci

ROOT = Path(__file__).resolve().parents[3]
LEGACY_CHART = PREFIX + "charts/govbiz-platform"
DATA_CHARTS = {
    **{name + "-mysql": PREFIX + "charts/govbiz-mysql" for name in ("core", "catalog", "ops")},
    **{name: PREFIX + "charts/govbiz-" + name for name in ("redis", "elasticsearch", "rabbitmq")},
}
DATA_PATHS = tuple(sorted(set(DATA_CHARTS.values())))
GATEWAY = "infrastructure/eks/api-gateway"


def data_layout(name):
    return {"namespace": "govbiz-msa", "resources": {"StatefulSet": [name], "Service": [name]}}


def chart_profiles(files, *, previous=False):
    profiles = yaml.load(files[official.UPSTREAM + "/profiles.yaml"], Loader=UniqueLoader)
    if set(profiles) != official.CHARTS.keys():
        raise ValueError("Incomplete official profiles")
    for chart in DATA_PATHS:
        expected = {name for name, path in DATA_CHARTS.items() if path == chart}
        metadata = yaml.load(files[chart + "/Chart.yaml"], Loader=UniqueLoader)
        legacy = previous and chart + "/profiles.yaml" in files
        templates = ("resources.yaml",) if legacy else ("service.yaml", "statefulset.yaml")
        if (metadata["name"] != Path(chart).name or metadata.get("dependencies")
                or any(f"{chart}/templates/{file}" not in files for file in templates)
                or chart + "/values.schema.json" not in files):
            raise ValueError("Incomplete data chart or unexpected dependencies")
        if legacy:
            group = yaml.load(files[chart + "/profiles.yaml"], Loader=UniqueLoader)
            if set(group) != expected:
                raise ValueError("Review misplaced or retired data profiles")
            for name, layout in group.items():
                if any(layout[key] != value for key, value in data_layout(name).items()):
                    raise ValueError("Unexpected data profile layout")
            profiles.update(group)
            continue
        schema = yaml.load(files[chart + "/values.schema.json"], Loader=UniqueLoader)
        if set(schema["properties"]["profile"]["enum"]) != expected:
            raise ValueError("Review misplaced or retired data profiles")
        defaults = yaml.load(files[chart + "/values.yaml"], Loader=UniqueLoader)
        digests = defaults["imageDigests"]
        if not isinstance(digests, dict) or digests.keys() - expected:
            raise ValueError("Invalid platform workload or image digest")
        for name in sorted(expected):
            profiles[name] = data_layout(name)
            if name in digests:
                profiles[name]["imageDigests"] = {name: digests[name]}
    return profiles


def tag_root(environment):
    if environment not in ("eks", "local"):
        raise ValueError("Unknown platform environment")
    return f"govbiz-platform-{environment}/"


def tracking(environment, profile):
    if not re.fullmatch("[a-z][a-z0-9-]*", profile) or (profile == "api-gateway" and environment != "eks"):
        raise ValueError("Invalid platform profile")
    prefix = tag_root(environment)
    if profile in DATA_CHARTS:
        prefix = f"govbiz-data-{environment}/"
    return {"tagPrefix": prefix + profile + "/", "targetRevision": ">=1.0.0 <2.0.0"}


def data_values_file(profile, environment):
    return f"environments/{environment}/{profile}/values.yaml"


def data_source(repo, profile, environment, image):
    if not re.fullmatch(r"[a-z0-9][a-z0-9./:_-]*@sha256:[a-f0-9]{64}", image):
        raise ValueError("Expected a pinned data image")
    return {
        "repoURL": repo, "path": DATA_CHARTS[profile], **tracking(environment, profile),
        "helm": {
            "releaseName": "govbiz-data-" + profile,
            "valueFiles": [data_values_file(profile, environment)],
            "parameters": [{"name": "image", "value": image, "forceString": True}],
        },
    }


def release_inputs(root, sha, environment, *, previous=False):
    """Compare the inputs used by each Application, including its own profile section."""
    paths = (*DATA_PATHS, official.UPSTREAM, LEGACY_CHART + "/profiles.yaml")
    files = tracked_files(root, sha, paths + ((GATEWAY,) if environment == "eks" else ()))
    # Previous tags for Gateway and upstream charts still refer to the old inventory.
    if LEGACY_CHART + "/profiles.yaml" in files:
        profiles = yaml.load(files[LEGACY_CHART + "/profiles.yaml"], Loader=UniqueLoader)
        profiles = {k: v for k, v in profiles.items() if k in official.CHARTS}
    else:
        profiles = chart_profiles(files, previous=previous)
    inputs = {}
    for profile, layout in profiles.items():
        tracking(environment, profile)
        resources = layout["resources"]
        workloads = set(resources.get("Deployment", [])) | set(resources.get("StatefulSet", []))
        for name, digest in layout.get("imageDigests", {}).items():
            if name not in workloads or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                raise ValueError("Invalid platform workload or image digest")
        if profile in official.CHARTS:
            if layout.get("imageDigests"):
                raise ValueError("Configure upstream images in the environment values file")
            inputs[profile] = (official.inputs(files, profile, environment), layout)
        else:
            chart = DATA_CHARTS[profile]
            chart_files = {k: v for k, v in files.items() if k.startswith(chart + "/")
                           and k != chart + "/profiles.yaml" and not k.endswith(".md")
                           and (not k.startswith(chart + "/environments/")
                                or k == chart + "/" + data_values_file(profile, environment))}
            # The shared MySQL chart must not release all three stores for one digest.
            defaults_path = chart + "/values.yaml"
            if chart + "/profiles.yaml" not in files:
                defaults = yaml.load(chart_files[defaults_path], Loader=UniqueLoader)
                del defaults["imageDigests"]
                chart_files[defaults_path] = defaults
            inputs[profile] = (chart_files, layout)
    if environment == "eks":
        gateway = {k: v for k, v in files.items() if k.startswith(GATEWAY + "/") and not k.endswith(".md")}
        if GATEWAY + "/kustomization.yaml" not in gateway:
            raise ValueError("Missing Gateway Kustomization")
        inputs["api-gateway"] = gateway
    return inputs


def latest_tags(root, environment):
    prefix = "refs/tags/" + tag_root(environment)
    values = f"refs/tags/govbiz-values-{environment}/"
    data = f"refs/tags/govbiz-data-{environment}/"
    rows = git_bytes(root, "for-each-ref", "--format=%(refname) %(objectname) %(objecttype)", prefix, values, data)
    latest = {}
    for row in rows.decode().splitlines():
        ref, sha, kind = row.split()
        match = re.fullmatch(r"([a-z][a-z0-9-]*)/v1\.([1-9]\d*)\.([1-9]\d*)", ref.removeprefix(prefix).removeprefix(values).removeprefix(data))
        if not match or kind != "commit":
            raise ValueError("Unexpected platform tag")
        profile, run_id, attempt = match.groups()
        if (profile in DATA_CHARTS) != ref.startswith(data):
            if ref.startswith(prefix):
                continue  # Legacy Applications must stay on the last tag containing govbiz-platform.
            raise ValueError("Unexpected data chart release")
        if (profile in official.CHARTS) != ref.startswith(values):
            if ref.startswith(prefix):
                continue  # Freeze the old path-based Applications on their last compatible tag.
            raise ValueError("Unexpected values release")
        version = (int(run_id), int(attempt))
        if profile not in latest or version > latest[profile][0]:
            latest[profile] = (version, sha)
    return latest


def changed_profiles(root, sha, environment, selected=None):
    @cache
    def inputs(commit):
        return release_inputs(root, commit, environment, previous=commit != sha)

    current = inputs(sha)
    if not DATA_CHARTS.keys() <= current.keys():
        raise ValueError("Missing data charts in release candidate")
    # Previous tags can predate Git-managed values. Require them only for new releases.
    for profile, chart in DATA_CHARTS.items():
        path = chart + "/" + data_values_file(profile, environment)
        content = current[profile][0].get(path)
        values = yaml.load(content, Loader=UniqueLoader) if content else None
        if not isinstance(values, dict) or values.get("profile") != profile:
            raise ValueError("Missing or mismatched data values: " + path)
    latest = latest_tags(root, environment)
    if latest.keys() - current.keys():
        raise ValueError("Review retired platform Applications before removing a profile")
    for profile in official.CHARTS:
        lock = f"{official.UPSTREAM}/{profile}/chart.lock.yaml"
        if profile not in current or not {official.values_path(profile, environment), lock} <= current[profile][0].keys():
            raise ValueError("Incomplete official platform chart inputs")
    for profile in sorted(current if selected is None else selected):
        version, previous = latest.get(profile, ((0, 0), None))
        if previous is None or inputs(previous)[profile] != current[profile]:
            yield profile, version


def verify_baseline(root, sha, environment, docs):
    profiles = set()
    for doc in docs:
        if doc["kind"] == "Application":
            spec = doc["spec"]
            if "sources" in spec:
                chart, ref = spec["sources"]
                profile = next((key for key, (name, _) in official.CHARTS.items() if name == chart["chart"]), None)
                if not profile or "source" in spec:
                    raise ValueError("Unexpected multiple sources")
                files, _ = release_inputs(root, sha, environment)[profile]
                expected = official.sources(files, profile, environment, ref["repoURL"], doc["metadata"]["name"])
                if spec["sources"] != expected:
                    raise ValueError("Unexpected chart or Git values reference")
                tip = git_bytes(root, "rev-parse", "refs/remotes/origin/" + ref["targetRevision"]).decode().strip()
                if tip != latest_tags(root, environment).get(profile, (None, None))[1]:
                    raise ValueError("Fetch and review the published values branch and tag")
            else:
                source = spec["source"]
                if source["path"] == GATEWAY:
                    profile = "api-gateway"
                else:
                    profile = doc["metadata"]["name"].removeprefix("govbiz-data-")
                    image = source["helm"]["parameters"][0]["value"]
                    if profile not in DATA_CHARTS or source != data_source(source["repoURL"], profile, environment, image):
                        raise ValueError("Unexpected data chart, values or release tracking")
            profiles.add(profile)
    if not profiles or any(changed_profiles(root, sha, environment, profiles)):
        raise ValueError("Fetch release tags and review the latest released inputs before adoption")


def publish(root, url, sha, environment, run_id, attempt, recheck):
    if git_bytes(root, "rev-parse", "HEAD").decode().strip() != sha:
        raise ValueError("Checkout must match the tested commit")
    if min(run_id, attempt) < 1:
        raise ValueError("Expected positive Actions run and attempt numbers")
    tags = {}
    for profile, previous in changed_profiles(root, sha, environment):
        if (run_id, attempt) <= previous:
            raise ValueError("Refusing to supersede a newer platform release")
        prefix = (f"govbiz-values-{environment}/{profile}/" if profile in official.CHARTS
                  else tracking(environment, profile)["tagPrefix"])
        tags[profile] = prefix + f"v1.{run_id}.{attempt}"
    if tags:
        refs = [f"{sha}:refs/tags/{tag}" for tag in tags.values()]
        if tags.keys() & official.CHARTS.keys():
            current = release_inputs(root, sha, environment)
            for profile in sorted(tags.keys() & official.CHARTS.keys()):
                files, _ = current[profile]
                lock, _ = official.package(files, profile)
                branch = official.branch(profile, environment, lock["version"])
                refs.append(f"{sha}:refs/heads/{branch}")
        recheck()
        git_bytes(root, "push", "--atomic", url, *refs)
    return list(tags.values())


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
