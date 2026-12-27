"""Publish a tested source tag only for each changed Argo CD platform Application."""

import argparse
import json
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


def release_inputs(root, sha, environment, *, previous=False, include_gateway=True):
    """Compare the inputs used by each Application, including its own profile section."""
    paths = (*DATA_PATHS, official.UPSTREAM, LEGACY_CHART + "/profiles.yaml")
    if environment == "eks" and include_gateway:
        paths += GATEWAY_PATHS
    files = tracked_files(root, sha, paths)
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
        if include_gateway:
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


def values_key(profile):
    if profile in DATA_CHARTS:
        return DATA_CHARTS[profile] + "/" + data_values_file(profile, "eks")
    return official.values_path(profile, "eks")


def protected_values(profile, payload):
    """Remove only known non-data fields. Keep all other fields, types and list ordering."""
    values = yaml.load(payload, Loader=UniqueLoader)
    # A shared YAML anchor could also change a protected field.
    if any(isinstance(t, (yaml.tokens.AnchorToken, yaml.tokens.AliasToken)) for t in yaml.scan(payload)):
        raise ValueError("Review YAML anchors before recovery")

    def tune(obj, *, placement=True, probes=True, resources=True):
        if placement:
            selector = obj.get("nodeSelector", {})
            if isinstance(selector, dict) and all(
                isinstance(k, str) and isinstance(v, str) and re.fullmatch(r"[a-zA-Z0-9./_-]+", k)
                and re.fullmatch(r"[a-zA-Z0-9._-]+", v) for k, v in selector.items()
            ):
                obj.pop("nodeSelector", None)
        if resources:
            limits = obj.get("resources", {})
            if isinstance(limits, dict) and all(
                key in ("requests", "limits") and isinstance(quanta, dict)
                and all(k in ("cpu", "memory") and type(v) in (str, int, float)
                        and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:m|[KMGTP]i?)?", str(v))
                        for k, v in quanta.items()) for key, quanta in limits.items()
            ):
                obj.pop("resources", None)
        if probes:
            for name in ("livenessProbe", "readinessProbe", "startupProbe"):
                probe = obj.get(name)
                if isinstance(probe, dict):
                    for key in ("initialDelaySeconds", "periodSeconds", "timeoutSeconds",
                                "failureThreshold", "successThreshold"):
                        if type(probe.get(key)) is int and probe[key] >= 0:
                            del probe[key]
                    if not probe:
                        del obj[name]

    if profile in DATA_CHARTS:
        tune(values, probes=False, resources=False)
        tune(values["container"], placement=False, probes=False)
    elif profile == "langfuse":
        app = values["langfuse"]
        tune(app, probes=False)
        for component in ("web", "worker"):
            tune(app[component], placement=False)
            tune(app[component].get("pod", {}), probes=False, resources=False)
        for row in values.get("extraManifests", []):
            if row["kind"] == "StatefulSet":
                pod = row["spec"]["template"]["spec"]
                tune(pod, probes=False, resources=False)
                for container in pod["containers"]:
                    tune(container, placement=False)
    elif profile == "prefect":
        tune(values["server"])
    elif profile in ("qdrant", "cluster-autoscaler"):
        tune(values, probes=profile == "qdrant")
    else:
        raise ValueError("Unknown platform chart")
    return yaml.safe_dump(values, sort_keys=True)


def recoverable(profile, before, after):
    """A single EKS values file may differ. Never revert chart, PVC, Secret or image changes."""
    if profile not in DATA_CHARTS and profile not in official.EKS_CHARTS:
        return False
    old, layout = before
    new, expected = after
    key = values_key(profile)
    if layout != expected or old.keys() != new.keys() or key not in old:
        return False
    if any(old[path] != new[path] for path in old if path != key):
        return False
    try:
        a, b = old[key], new[key]
        return (yaml.safe_dump(yaml.load(a, Loader=UniqueLoader)) != yaml.safe_dump(yaml.load(b, Loader=UniqueLoader))
                and protected_values(profile, a) == protected_values(profile, b))
    except (KeyError, TypeError, AttributeError, ValueError, yaml.YAMLError):
        return False


def tag_prefix(profile, environment):
    if profile in official.release_charts(environment):
        return f"govbiz-values-{environment}/{profile}/"
    return tracking(environment, profile)["tagPrefix"]


def values_commit(root, source, parent, profile):
    """Keep the full tested tree for release_inputs and advance the existing values branch."""
    tree = git_bytes(root, "rev-parse", source + "^{tree}").decode().strip()
    return git_bytes(root, "-c", "user.name=github-actions[bot]", "-c",
                     "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                     "commit-tree", tree, "-p", parent, "-p", source,
                     "-m", "GovBiz EKS values " + profile).decode().strip()


def forward_commit(root, profile, sha, previous):
    # A restored values branch is ahead of main. Continue it without rewriting published refs.
    if previous and git_bytes(root, "merge-base", previous, sha).decode().strip() != previous:
        subject = git_bytes(root, "show", "-s", "--format=%s", previous).decode().strip()
        if subject != "GovBiz EKS values " + profile:
            raise ValueError("Unexpected divergent values history")
        return values_commit(root, sha, previous, profile)
    return sha


def changed_profiles(root, sha, environment, selected=None, *, guarded=None, latest=None, current=None):
    include_gateway = selected is None or "api-gateway" in selected

    @cache
    def inputs(commit):
        if commit == sha and current is not None:
            return current
        return release_inputs(root, commit, environment, previous=commit != sha, include_gateway=include_gateway)

    if current is None:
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
    if latest is None:
        latest = latest_tags(root, environment)
    retired = latest.keys() - current.keys()
    if environment == "eks" and not include_gateway:
        retired.discard("api-gateway")
    if retired:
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
            if (guarded is not None and previous and environment == "eks"
                    and recoverable(profile, inputs(previous)[profile], current[profile])):
                if profile in official.EKS_CHARTS:
                    official.package(current[profile][0], profile)
                guarded[profile] = {"version": version, "sha": previous}
            yield profile, version


def verify_profiles(root, sha, environment, profiles, branches, *, latest=None):
    if latest is None:
        latest = latest_tags(root, environment)
    for profile, branch in branches.items():
        tip = git_bytes(root, "rev-parse", "refs/remotes/origin/" + branch).decode().strip()
        if tip != latest.get(profile, (None, None))[1]:
            raise ValueError("Fetch and review the published values branch and tag")
    if not profiles or any(changed_profiles(root, sha, environment, profiles, latest=latest)):
        raise ValueError("Fetch release tags and review the latest released inputs before adoption")
    return {profile: latest[profile][1] for profile in profiles}


def publish(root, url, sha, environment, run_id, attempt, recheck, *, target):
    if git_bytes(root, "rev-parse", "HEAD").decode().strip() != sha:
        raise ValueError("Checkout must match the tested commit")
    if min(run_id, attempt) < 1:
        raise ValueError("Expected positive Actions run and attempt numbers")
    tags = {}
    guarded = {} if environment == "eks" and target != "bootstrap" else None
    selected = None
    if guarded is not None and target != "platform":
        # release-plan selects Gateway and backend-deploy orders its upstreams.
        selected = DATA_CHARTS.keys() | official.EKS_CHARTS.keys()
    latest = latest_tags(root, environment)
    current = release_inputs(root, sha, environment, include_gateway=selected is None)
    changes = dict(changed_profiles(root, sha, environment, selected, guarded=guarded,
                                    latest=latest, current=current))
    if guarded is not None:
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            if target == "platform":
                changed = changes.pop("api-gateway", None) is not None
                print("gateway=" + str(changed).lower(), file=output)
            plan = {"sourceSha": sha, "runId": run_id, "attempt": attempt, "baselines": guarded} if guarded else {}
            print("rollout_plan=" + json.dumps(plan, separators=(",", ":"), sort_keys=True), file=output)
            # A failed or interrupted run can already have pushed tags even if the
            # next diff is empty. Skip only with a verified baseline covering them.
            verified = os.environ.get("PLATFORM_VERIFIED_RUN", "")
            backend = os.environ.get("BACKEND_VERIFIED_RUN", "")
            platform_run = int(verified) if verified.isdecimal() else 0
            # A changed Gateway is verified by backend-deploy, not by platform-rollout.
            gateway_run = max(platform_run, int(backend) if backend.isdecimal() else 0)
            verify = (bool(plan or changes) or attempt != 1 or not 0 < platform_run < run_id
                      or gateway_run >= run_id
                      or any(version[0] > (gateway_run if name == "api-gateway" else platform_run)
                             for name, (version, _) in latest.items()))
            print("verify_required=" + json.dumps(verify), file=output)
        for profile in guarded:
            del changes[profile]
        attempt = 2 * attempt - 1
    for profile, previous in changes.items():
        if (run_id, attempt) <= previous:
            raise ValueError("Refusing to supersede a newer platform release")
        tags[profile] = tag_prefix(profile, environment) + f"v1.{run_id}.{attempt}"
    if tags:
        refs = []
        upstream = tags.keys() & official.release_charts(environment).keys()
        for profile, tag in tags.items():
            commit = sha
            if profile in upstream:
                files, _ = current[profile]
                lock, _ = official.package(files, profile)
                branch = official.branch(profile, environment, lock["version"])
                if environment == "eks" and profile in latest:
                    previous = latest[profile][1]
                    commit = forward_commit(root, profile, sha, previous)
                refs.append(f"{commit}:refs/heads/{branch}")
            refs.append(f"{commit}:refs/tags/{tag}")
        recheck()
        git_bytes(root, "push", "--atomic", url, *refs)
    return list(tags.values())


RELEASE_RBAC_BRANCH = "deploy/eks/release-rbac"
RELEASE_RBAC_PATH = PREFIX + "argocd/release-rbac"
FOUNDATION_BRANCH = "deploy/eks/foundation"
FOUNDATION_PATH = PREFIX + "cluster/eks"
ARCHIVE_BRANCH = "deploy/eks/mysql-backup"
ARCHIVE_PATH = PREFIX + "reliability"
ROLLOUTS_PATH = PREFIX + "official-charts/argo-rollouts"
ROLLOUTS_BRANCH = "deploy/eks/argo-rollouts/2.40.5"
PROMETHEUS_PATH = PREFIX + "official-charts/prometheus"
PROMETHEUS_BRANCH = "deploy/eks/observability/prometheus/31.3.1"
GRAFANA_PATH = PREFIX + "official-charts/grafana"
GRAFANA_BRANCH = "deploy/eks/observability/grafana/15.5.0"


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
        publish_eks_source(ROOT, fork.url, args.sha, recheck, GRAFANA_BRANCH, GRAFANA_PATH)
        publish_eks_source(ROOT, fork.url, args.sha, recheck, ROLLOUTS_BRANCH, ROLLOUTS_PATH)
        publish_eks_source(ROOT, fork.url, args.sha, recheck, PROMETHEUS_BRANCH, PROMETHEUS_PATH)
        publish_eks_source(ROOT, fork.url, args.sha, recheck, ARCHIVE_BRANCH, ARCHIVE_PATH)
    else:
        if any(os.environ.get(key) != "true" for key in ("MSA_RELEASE_ENABLED", "LOCAL_ARGO_RELEASE_ENABLED")):
            raise ValueError("Local Argo release is disabled")

        def recheck():
            source_checks(fork, args.sha)

    tags = publish(ROOT, fork.url, args.sha, args.environment, int(os.environ["GITHUB_RUN_ID"]),
                   int(os.environ["GITHUB_RUN_ATTEMPT"]), recheck,
                   target=os.environ.get("EKS_RELEASE_TARGET", ""))
    print("Published " + ", ".join(tags) if tags else "No platform inputs changed.")


if __name__ == "__main__":
    main()
