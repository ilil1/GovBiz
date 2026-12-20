"""Publish a tested source tag only for each changed Argo CD platform Application."""

import argparse
import os
import re
import sys
from functools import cache
from pathlib import Path

import yaml

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from infrastructure.gitops.scripts.release.deployment import source_checks
from infrastructure.gitops.scripts.release.publication_inputs import PREFIX, git_bytes, tracked_files
from infrastructure.gitops.scripts.helm import official_charts as official
from infrastructure.gitops.scripts.release.promote_image import UniqueLoader
from repository import from_ci

ROOT = Path(__file__).resolve().parents[4]
LEGACY_CHART = PREFIX + "charts/govbiz-platform"
DATA_CHARTS = {
    **{name + "-mysql": PREFIX + "charts/govbiz-mysql" for name in ("core", "catalog", "ops")},
    **{name: PREFIX + "charts/govbiz-" + name for name in ("redis", "elasticsearch", "rabbitmq")},
}
OFFICIAL_APPS = {
    "qdrant": "govbiz-data-qdrant",
    "prefect": "govbiz-evaluation-prefect",
    "langfuse": "govbiz-observability",
}
DATA_PATHS = tuple(sorted(set(DATA_CHARTS.values())))
GATEWAY = "infrastructure/gitops/applications/overlays/eks/api-gateway"
GATEWAY_BASE = "infrastructure/gitops/applications/base/api-gateway"
GATEWAY_PATHS = (GATEWAY, GATEWAY_BASE)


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
        if chart + "/values.yaml" not in files:
            raise ValueError("Missing data chart defaults")
        for name in sorted(expected):
            profiles[name] = data_layout(name)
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


def release_inputs(root, sha, environment, *, previous=False):
    """Compare the inputs used by each Application, including its own profile section."""
    paths = (*DATA_PATHS, official.UPSTREAM, LEGACY_CHART + "/profiles.yaml")
    files = tracked_files(root, sha, paths + (GATEWAY_PATHS if environment == "eks" else ()))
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
            inputs[profile] = (chart_files, layout)
    if environment == "eks":
        inputs["cluster-autoscaler"] = (official.inputs(files, "cluster-autoscaler", environment), {})
        inputs["api-gateway"] = gateway_inputs(files, previous=previous)
    return inputs


def gateway_inputs(files, *, previous=False):
    prefixes = tuple(path + "/" for path in GATEWAY_PATHS)
    gateway = {k: v for k, v in files.items() if k.startswith(prefixes) and not k.endswith(".md")}
    if not previous and any(path + "/kustomization.yaml" not in gateway for path in GATEWAY_PATHS):
        raise ValueError("Missing Gateway Kustomization")
    return gateway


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
        if (profile in official.release_charts(environment)) != ref.startswith(values):
            if ref.startswith(prefix):
                continue  # Freeze the old path-based Applications on their last compatible tag.
            raise ValueError("Unexpected values release")
        version = (int(run_id), int(attempt))
        if profile not in latest or version > latest[profile][0]:
            latest[profile] = (version, sha)
    return latest


WEB_PROFILES = frozenset({"api-gateway", *DATA_CHARTS, *OFFICIAL_APPS})


def pending_checks(root, *, initial=False):
    """A successful check belongs to one installation and one exact release tag."""
    latest = latest_tags(root, "eks")
    installation = git_bytes(root, "for-each-ref", "--sort=-version:refname", "--count=1",
                             "--format=%(refname:strip=3)", "refs/tags/govbiz-eks/").decode().strip()
    if installation and not re.fullmatch(r"v1\.[1-9]\d*\.[1-9]\d*", installation):
        raise ValueError("Invalid initial EKS release")
    if initial and not installation:
        raise ValueError("Missing initial EKS release")
    prefix = f"refs/tags/govbiz-verified-eks/{installation or 'existing'}/"
    rows = git_bytes(root, "for-each-ref", "--format=%(refname) %(objectname)", prefix)
    recorded = dict(row.split() for row in rows.decode().splitlines())
    pending = {}
    for profile in sorted(WEB_PROFILES):
        if profile not in latest:
            raise ValueError("Missing platform release: " + profile)
        (run, attempt), sha = latest[profile]
        ref = f"{prefix}{profile}/v1.{run}.{attempt}"
        if ref in recorded and recorded[ref] != sha:
            raise ValueError("Conflicting platform verification: " + profile)
        if initial or ref not in recorded:
            pending[profile] = ref
    return pending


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
        if environment == "eks":
            if values.get("pdb") != {"minAvailable": 1} or chart + "/templates/pdb.yaml" not in current[profile][0]:
                raise ValueError("Missing EKS data disruption budget: " + profile)
        elif "pdb" in values:
            raise ValueError("Unexpected local disruption budget: " + profile)
        image = values.get("image")
        if (not isinstance(image, dict) or set(image) != {"repository", "digest"}
                or not isinstance(image["repository"], str) or not isinstance(image["digest"], str)
                or not re.fullmatch(r"([a-z0-9][a-z0-9.-]*:[0-9]+/)?[a-z0-9]+([._-]+[a-z0-9]+)*(/[a-z0-9]+([._-]+[a-z0-9]+)*)*", image["repository"])
                or not re.fullmatch(r"sha256:[a-f0-9]{64}", image["digest"])):
            raise ValueError("Invalid repository or image digest: " + path)
    latest = latest_tags(root, environment)
    if latest.keys() - current.keys():
        raise ValueError("Review retired platform Applications before removing a profile")
    for profile in official.release_charts(environment):
        lock = f"{official.UPSTREAM}/{profile}/chart.lock.yaml"
        if profile not in current or not {official.values_path(profile, environment), lock} <= current[profile][0].keys():
            raise ValueError("Incomplete official platform chart inputs")
        if profile == "cluster-autoscaler" and any(
            f"{official.UPSTREAM}/{profile}/eks/{name}" not in current[profile][0]
            for name in ("rbac.yaml", "kustomization.yaml")
        ):
            raise ValueError("Missing Autoscaler RBAC inputs")
        pdb = official.pdb_chart(profile, environment)
        if pdb and any(pdb + "/" + part not in current[profile][0]
                       for part in ("Chart.yaml", "values.yaml", "templates/pdb.yaml")):
            raise ValueError("Missing EKS supplemental disruption budget: " + profile)
    for profile in sorted(current if selected is None else selected):
        version, previous = latest.get(profile, ((0, 0), None))
        if previous is None or inputs(previous)[profile] != current[profile]:
            yield profile, version


def verify_profiles(root, sha, environment, profiles, branches):
    latest = latest_tags(root, environment)
    for profile, branch in branches.items():
        tip = git_bytes(root, "rev-parse", "refs/remotes/origin/" + branch).decode().strip()
        if tip != latest.get(profile, (None, None))[1]:
            raise ValueError("Fetch and review the published values branch and tag")
    if not profiles or any(changed_profiles(root, sha, environment, profiles)):
        raise ValueError("Fetch release tags and review the latest released inputs before adoption")
    return {profile: latest[profile][1] for profile in profiles}


def publish(root, url, sha, environment, run_id, attempt, recheck):
    if git_bytes(root, "rev-parse", "HEAD").decode().strip() != sha:
        raise ValueError("Checkout must match the tested commit")
    if min(run_id, attempt) < 1:
        raise ValueError("Expected positive Actions run and attempt numbers")
    tags = {}
    for profile, previous in changed_profiles(root, sha, environment):
        if (run_id, attempt) <= previous:
            raise ValueError("Refusing to supersede a newer platform release")
        prefix = (f"govbiz-values-{environment}/{profile}/" if profile in official.release_charts(environment)
                  else tracking(environment, profile)["tagPrefix"])
        tags[profile] = prefix + f"v1.{run_id}.{attempt}"
    if tags:
        refs = [f"{sha}:refs/tags/{tag}" for tag in tags.values()]
        if tags.keys() & official.release_charts(environment).keys():
            current = release_inputs(root, sha, environment)
            for profile in sorted(tags.keys() & official.release_charts(environment).keys()):
                files, _ = current[profile]
                lock, _ = official.package(files, profile)
                branch = official.branch(profile, environment, lock["version"])
                refs.append(f"{sha}:refs/heads/{branch}")
        recheck()
        git_bytes(root, "push", "--atomic", url, *refs)
    return list(tags.values())


RELEASE_RBAC_BRANCH = "deploy/eks/release-rbac"
RELEASE_RBAC_PATH = PREFIX + "argocd/release-rbac"
FOUNDATION_BRANCH = "deploy/eks/foundation"
FOUNDATION_PATH = PREFIX + "cluster/eks"


def publish_eks_source(root, url, sha, recheck, branch, path):
    """Publish only changed EKS prerequisites from a CI-approved checkout."""
    ref = "refs/heads/" + branch
    if git_bytes(root, "rev-parse", "HEAD").decode().strip() != sha:
        raise ValueError("Checkout must match the tested commit")
    remote = git_bytes(root, "ls-remote", "--refs", url, ref).decode().split()
    if remote:
        previous = remote[0]
        if previous == sha:
            return sha
        git_bytes(root, "fetch", "--no-tags", url, ref)
        git_bytes(root, "merge-base", "--is-ancestor", previous, sha)
        if not git_bytes(root, "diff", "--name-only", previous, sha, "--", path):
            return previous
    recheck()
    git_bytes(root, "push", url, f"{sha}:{ref}")
    return sha


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", choices=("eks", "local"), required=True)
    parser.add_argument("--sha", required=True)
    args = parser.parse_args()
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise ValueError("Platform releases run only in GitHub Actions")
    fork = from_ci().require_personal_publish()
    if args.environment == "eks":
        sys.path.insert(0, str(ROOT / "infrastructure/eks/scripts"))
        import release as eks_release

        def recheck():
            eks_release.check(args.sha)

        publish_eks_source(ROOT, fork.url, args.sha, recheck, FOUNDATION_BRANCH, FOUNDATION_PATH)
        publish_eks_source(ROOT, fork.url, args.sha, recheck, RELEASE_RBAC_BRANCH, RELEASE_RBAC_PATH)
    else:
        if any(os.environ.get(key) != "true" for key in ("MSA_RELEASE_ENABLED", "LOCAL_ARGO_RELEASE_ENABLED")):
            raise ValueError("Local Argo release is disabled")

        def recheck():
            source_checks(fork, args.sha)

    tags = publish(ROOT, fork.url, args.sha, args.environment, int(os.environ["GITHUB_RUN_ID"]),
                   int(os.environ["GITHUB_RUN_ATTEMPT"]), recheck)
    if args.environment == "eks" and "GITHUB_OUTPUT" in os.environ:
        # A push by SHA does not create the new tag in this checkout.
        changed = any(tag.split("/")[1] in WEB_PROFILES for tag in tags)
        required = changed or bool(pending_checks(ROOT))
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print("check_required=" + str(required).lower(), file=output)
    print("Published " + ", ".join(tags) if tags else "No platform inputs changed.")


if __name__ == "__main__":
    main()
