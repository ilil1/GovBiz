"""Verify EKS platform releases and roll back allowlisted Helm changes."""

import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

import gitops as argo
from gitops import ROOT, git_bytes, platform_release as platform, release

AUTOSCALER = "cluster-autoscaler"
APPS = {**{p: "govbiz-data-" + p for p in platform.DATA_CHARTS},
        **platform.OFFICIAL_APPS, AUTOSCALER: "govbiz-cluster-autoscaler"}


def application(profile):
    name = APPS[profile]
    path = argo.DECLARATIONS.parent / "platform"
    if profile in platform.official.EKS_CHARTS:
        path /= profile
    return yaml.safe_load((path / (name + ".yaml")).read_bytes())["spec"]


def observe(profile, expected):
    name = APPS[profile]
    if profile == AUTOSCALER:
        output = release.run("kubectl", "--request-timeout=10s", "-n", "govbiz-gitops", "get", "application",
                             name, "--ignore-not-found", "-o", "json", capture_output=True, timeout=15).stdout
        if not output.strip():
            return None
        app = json.loads(output)
        # Argo may omit the empty Kustomize options on the RBAC source.
        sources = app["spec"]["sources"]
        if len(sources) == 2:
            sources[1].setdefault("kustomize", {})
    else:
        app = argo.read_application(name, "platform-rollout")
    argo.check_platform_application(name, expected, app)
    policy = app["spec"]["syncPolicy"]
    release.require(policy.get("automated") == expected["syncPolicy"]["automated"]
                    and policy.get("syncOptions") == expected["syncPolicy"]["syncOptions"]
                    and not app["spec"].get("ignoreDifferences"), "Unexpected platform sync policy")
    return app


def deploy(profile, sha, baseline, version, receipt, checks, *, timeout=None):
    if timeout is None:
        timeout = argo.LANGFUSE_SYNC_TIMEOUT if profile == "langfuse" else argo.PLATFORM_SYNC_TIMEOUT
    name = APPS[profile]
    spec = application(profile)
    url = argo.Fork(release.SOURCE).url
    prefix = platform.tag_prefix(profile, "eks")
    old_version, previous = baseline
    run, patch = version
    release.require(old_version < version and run > 0 and patch > 0, "Newer release exists")
    sources = spec.get("sources")
    branch = None
    if sources:
        lock = yaml.safe_load((ROOT / platform.official.UPSTREAM / profile / "chart.lock.yaml").read_bytes())
        branch = platform.official.branch(profile, "eks", lock["version"])
        release.require(sources[0]["targetRevision"] == lock["version"]
                        and sources[1]["targetRevision"] == branch
                        and sources[0]["helm"]["valueFiles"] == ["$values/" + platform.values_key(profile)],
                        "Unexpected official chart version or branch")
    else:
        source = spec["source"]
        release.require(source["path"] == platform.DATA_CHARTS[profile] and source["tagPrefix"] == prefix
                        and source["helm"]["valueFiles"] == [platform.data_values_file(profile, "eks")],
                        "Unexpected chart or release source")

    def revision(commit):
        return [sources[0]["targetRevision"], commit] if sources else commit

    def verify_refs(expected):
        release.require(argo.latest_tags_by_prefix({profile: prefix})[profile] == expected,
                        "Platform tag superseded")
        if branch:
            remote = git_bytes(ROOT, "ls-remote", "--refs", url, "refs/heads/" + branch).decode().split()
            release.require(remote == [expected[1], "refs/heads/" + branch], "Values branch changed")

    report = {"application": name, "source": sha, "baseline": previous}

    def log(state):
        report["state"] = state
        receipt.write_bytes(argo.encoded(report))
        print(json.dumps(report, sort_keys=True), flush=True)

    def push(current, target, *, recovery=False):
        tag = prefix + f"v1.{run}.{target[0][1]}"
        refs = [target[1] + ":refs/tags/" + tag]
        if branch:
            refs.append(target[1] + ":refs/heads/" + branch)
        argo.confirm_ci(sha, checks)
        verify_refs(current)
        app = observe(profile, spec)
        if recovery:
            release.require(app and argo.operation_failed(app, revision(current[1]),
                                                         timed_out=report["cause"] == "timeout"),
                            "Failure no longer confirmed")
        elif app is not None:
            release.require(argo.revision_synced(app, revision(previous)), "Missing healthy baseline")
        else:
            release.require(profile == AUTOSCALER, "Missing required Application")
        git_bytes(ROOT, "push", "--atomic", url, *refs)
        report["recovery" if recovery else "deployment"] = {"tag": tag, "revision": target[1]}
        log("recovering" if recovery else "published")
        return app is not None

    def wait(target):
        expected = revision(target[1])
        deadline = time.monotonic() + timeout
        while True:
            app = observe(profile, spec)
            release.require(app is not None, "Application disappeared")
            remaining = deadline - time.monotonic()
            if argo.operation_failed(app, expected, timed_out=remaining <= 0):
                return "timeout" if remaining <= 0 else "failure"
            if not app.get("operation") and argo.revision_synced(app, expected):
                verify_refs(target)
                return None
            release.require(remaining > 0, "Unconfirmed platform operation")
            time.sleep(min(15, remaining))

    log("checking")
    forward = (version, platform.forward_commit(ROOT, profile, sha, previous) if branch else sha)
    if not push(baseline, forward):
        log("not-installed")
        return
    report["cause"] = wait(forward)
    if not report["cause"]:
        log("verified")
        return
    log("failed")
    # Preserve the values branch history and point the tag at the same full Git tree.
    restored = platform.values_commit(ROOT, previous, forward[1], profile) if branch else previous
    recovery = ((run, patch + 1), restored)
    push(forward, recovery, recovery=True)
    release.require(not wait(recovery), "Platform recovery failed")
    log("restored")
    raise ValueError("Restored previous settings; block promotion")


def planned_baselines(plan, sha, run, attempt):
    release.require(isinstance(plan, dict) and plan.get("sourceSha") == sha and release.gate.valid_sha(sha)
                    and type(plan.get("runId")) is int and plan["runId"] == run and run > 0
                    and type(plan.get("attempt")) is int and 0 < plan["attempt"] <= attempt,
                    "Invalid platform rollout plan")
    targets = plan.get("baselines")
    release.require(isinstance(targets, dict) and targets and targets.keys() <= APPS.keys(),
                    "Invalid EKS platform selection")
    baselines = {}
    for name, target in targets.items():
        version = target.get("version") if isinstance(target, dict) else None
        release.require(isinstance(version, list) and len(version) == 2
                        and all(type(n) is int and n > 0 for n in version)
                        and tuple(version) < (run, 2 * plan["attempt"] - 1)
                        and release.gate.valid_sha(target.get("sha")) and target["sha"] != sha,
                        "Invalid platform baseline")
        baselines[name] = (tuple(version), target["sha"])
    return baselines


def retry_completed(profile, baseline, current, sha, run, first_patch, patch):
    """Accept only a previous attempt's exact forward or recovery tree."""
    (tag_run, tag_patch), commit = current
    release.require(tag_run == run and first_patch <= tag_patch < patch, "Platform tag superseded")
    forward = tag_patch % 2 == 1
    expected = sha if forward else baseline[1]
    if commit != expected:
        # Official values branches can carry a new commit with the same Git tree.
        release.require(profile in platform.official.EKS_CHARTS and
                        git_bytes(ROOT, "rev-parse", commit + "^{tree}") ==
                        git_bytes(ROOT, "rev-parse", expected + "^{tree}"), "Unexpected platform retry revision")
    if not forward:
        return False
    if profile == AUTOSCALER:
        argo.warn_if_autoscaler_unhealthy()
        return True
    spec = application(profile)
    revision = commit
    if "sources" in spec:
        branch = "refs/heads/" + spec["sources"][1]["targetRevision"]
        refs = git_bytes(ROOT, "ls-remote", "--refs", argo.Fork(release.SOURCE).url, branch).decode().split()
        release.require(refs == [commit, branch], "Values branch changed")
        revision = [spec["sources"][0]["targetRevision"], commit]
    release.require(argo.revision_synced(observe(profile, spec), revision), "Interrupted platform release")
    return True


def rollout(sha, plan, directory):
    argo.check_checkout(sha)
    release.require(not argo.bootstrap_release(), "Invalid EKS platform selection")
    run, attempt = int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"])
    baselines = planned_baselines(plan, sha, run, attempt)
    checks = []
    release.check(sha, evidence=checks)
    argo.connect()
    version = (run, 2 * attempt - 1)
    latest = argo.latest_tags_by_prefix({p: platform.tag_prefix(p, "eks") for p in baselines})
    pending = {}
    for profile, baseline in baselines.items():
        current = latest[profile]
        if current != baseline and retry_completed(profile, baseline, current, sha, run,
                                                    2 * plan["attempt"] - 1, version[1]):
            continue
        pending[profile] = current
    if not pending:
        return
    directory.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=len(pending)) as pool:
        jobs = {p: pool.submit(deploy, p, sha, baseline, version, directory / (p + ".json"), checks)
                for p, baseline in pending.items()}
        failed = []
        for profile, job in jobs.items():
            try:
                job.result()
            except Exception as error:
                level = "warning" if profile == AUTOSCALER else "error"
                print(f"::{level} title={APPS[profile]}::Check rollout evidence ({type(error).__name__})")
                if profile != AUTOSCALER:
                    failed.append(profile)
        release.require(not failed, "Platform release blocked: " + ", ".join(failed))


def publish_and_verify(sha, plan, directory):
    # The checkout already contains direct publications. Guarded pushes are verified
    # against remote refs by rollout(), never against the older local checkout.
    excluded = set()
    if os.environ.get("GATEWAY_CHANGED") == "true" and not argo.bootstrap_release():
        excluded.add(argo.GATEWAY_APP)
    if plan != {}:
        rollout(sha, plan, directory)
        excluded.update(APPS[p] for p in plan["baselines"])
    argo.verify_platform(sha, connected=plan != {}, excluded=excluded)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--receipts", type=Path, required=True)
    args = parser.parse_args()
    publish_and_verify(args.sha, json.loads(os.environ["PLATFORM_ROLLOUT_PLAN"]), args.receipts)
