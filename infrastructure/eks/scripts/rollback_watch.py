"""Observe a completed EKS attempt. Never publish tags or access the cluster here."""
import json
import os
from pathlib import Path
import re
import subprocess

REPO = "ilil1/GovBiz"
WORKFLOW = ".github/workflows/eks-release.yml"
OPS, RUNNER = "ops-service", "evaluation-runner"
GATEWAY = "api-gateway"
APPS = {
    "core-service": "govbiz-core", "catalog-service": "govbiz-catalog", "ai-service": "govbiz-ai",
    OPS: "govbiz-ops", RUNNER: "govbiz-evaluation-runner", GATEWAY: "govbiz-platform-eks/api-gateway",
}
DEPLOY_STEP = "Check deployment baselines and deploy planned services and Gateway"
GATEWAY_STEP = "Verify live routes and deploy Gateway for platform-only releases"
MAX_RETRIES = 2
FAILED = {"failure", "timed_out"}


def api(path, *, method="GET"):
    return subprocess.check_output(
        ["gh", "api", "--method", method, f"repos/{REPO}/{path}"], timeout=45,
        stderr=subprocess.PIPE,
    )


def get(path):
    return json.loads(api(path))


def eligible(run):
    return (
        run.get("path") == WORKFLOW and run.get("event") in ("workflow_run", "workflow_dispatch")
        and run.get("head_branch") == "main" and run.get("head_repository", {}).get("full_name") == REPO
        and run.get("status") == "completed" and run.get("conclusion") in FAILED
        and re.fullmatch("[0-9a-f]{40}", run.get("head_sha", ""))
        and type(run.get("id")) is int and run["id"] > 0
        and type(run.get("run_attempt")) is int and 1 <= run["run_attempt"] <= MAX_RETRIES
    )


def transient(event):
    return (event.get("code") in ("COMMAND_TIMEOUT", "ROLLBACK_TIMEOUT", "RATE_LIMITED")
            or (event.get("code") == "REMOTE_SERVER_ERROR" and event.get("http_status") in (429, 500, 502, 503, 504)))


def interrupted(log, *, missing=None):
    """Read only our fixed JSON events. Never print, evaluate or persist job output."""
    pending = missing
    for line in log.decode("utf-8", errors="replace").splitlines():
        # The job log API prefixes lines with an ISO timestamp.
        line = re.sub(r"^\d{4}-\d\d-\d\dT[\d:.]+Z\s+", "", line.lstrip("\ufeff"))
        if not line.startswith("{") or '"event"' not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("event") == "service_rollback" and "restore" in event:
            if (event.get("restore") != [OPS, RUNNER] or event.get("service") != RUNNER
                    or event.get("cause") not in ("ARGO_SYNC_FAILED", "ARGO_SYNC_TIMEOUT")
                    or event.get("state") not in ("preparing", "prepared", "published", "restored", "rechecking")):
                return None
            pending = event
        if event.get("event") == "eks_gitops_error":
            if not transient(event):
                return None
    return pending


def ref_patterns(run_id):
    return ("refs/heads/main", f"refs/tags/govbiz-joint/{run_id}/*", f"refs/tags/govbiz-rollback/{run_id}/*",
            *(f"refs/tags/{app}/v1.*" for app in APPS.values()))


def pointers(run_id):
    raw = subprocess.check_output(
        ["git", "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
         "ls-remote", "--refs", f"https://github.com/{REPO}.git", *ref_patterns(run_id)],
        timeout=45, stderr=subprocess.PIPE,
    )
    return {ref: sha for sha, ref in (line.split() for line in raw.decode().splitlines())}


def versions(name, refs):
    prefix = f"refs/tags/{APPS[name]}/v1."
    tags = {}
    for ref, sha in refs.items():
        if ref.startswith(prefix):
            suffix = ref[len(prefix):]
            if not re.fullmatch(r"[1-9]\d*\.[1-9]\d*", suffix) or not re.fullmatch("[0-9a-f]{40}", sha):
                return {}
            tags[tuple(map(int, suffix.split(".")))] = sha
    return tags


def single_prefix(run_id, attempt, name):
    return f"refs/tags/govbiz-rollback/{run_id}/{attempt}/{name}/"


def single_markers(run_id, attempt, name, refs):
    prefix = single_prefix(run_id, attempt, name)
    return {key[len(prefix):]: sha for key, sha in refs.items() if key.startswith(prefix)}


def single_checkpoints(run, refs):
    """Each independent recovery must agree with the failed tag and the current remote tip."""
    if refs.get("refs/heads/main") != run["head_sha"]:
        return {}
    pending = {}
    for name in APPS:
        rows = single_markers(run["id"], run["run_attempt"], name, refs)
        prepared = rows.pop("prepared", None)
        if len(rows) != 1:  # Missing, closed (verified / blocked), or ambiguous.
            continue
        (key, revision), = rows.items()
        pattern = r"pending/([a-f0-9]{40})/([1-9]\d{0,2})/(ARGO_SYNC_FAILED|ARGO_SYNC_TIMEOUT)"
        if name == GATEWAY:
            pattern += r"/([a-f0-9]{40})/([a-f0-9]{40})"
        match = re.fullmatch(pattern, key)
        if not match or match[1] != run["head_sha"]:
            continue
        patch = int(match[2])
        if patch % 2 != 1 or patch >= 2 * run["run_attempt"]:
            continue
        if patch < 2 * run["run_attempt"] - 1:
            # A resumed attempt can finish preparation, never change an earlier decision.
            prior = single_markers(run["id"], run["run_attempt"] - 1, name, refs)
            if prior.pop("prepared", prepared) != prepared or prior != rows:
                continue
        tags = versions(name, refs)
        original = (run["id"], patch)
        recovery = (run["id"], patch + 1)
        previous = max((v for v in tags if v < original), default=None)
        if previous is None or original not in tags or max(tags) not in (original, recovery):
            continue
        failed, baseline = tags[original], tags[previous]
        if failed == baseline:
            continue
        item = dict(patch=patch, cause=match[3], failed=failed, baseline=baseline, published=recovery in tags)
        if name == GATEWAY:
            if prepared or revision != baseline or failed != run["head_sha"]:
                continue
            item["upstreams"] = {"core-service": match[4], OPS: match[5]}
            upstreams = {n: versions(n, refs) for n in item["upstreams"]}
            if any(not tips or tips[max(tips)] != item["upstreams"][n] for n, tips in upstreams.items()):
                continue
            expected = baseline
        else:
            if revision != failed or prepared in (failed, baseline):
                continue
            if prepared is not None and not re.fullmatch("[0-9a-f]{40}", prepared):
                continue
            expected = item["prepared"] = prepared
        if recovery in tags and tags[recovery] != expected:
            continue
        pending[name] = item
    return pending


def matches(run, report, refs):
    """Require both original tags and a valid prefix of the two recovery publications."""
    if (report.get("sourceSha") != run["head_sha"] or report.get("run") != run["id"]
            or report.get("attempt") != run["run_attempt"]):
        return False
    failed = report.get("failedRevision", "")
    if refs.get("refs/heads/main") != run["head_sha"] or not re.fullmatch("[0-9a-f]{40}", failed):
        return False
    tags = {name: versions(name, refs) for name in (OPS, RUNNER)}
    originals = [v for v, rev in tags[OPS].items() if v[0] == run["id"] and v[1] % 2
                 and rev == failed and tags[RUNNER].get(v) == failed]
    if len(originals) != 1 or originals[0][1] >= 2 * run["run_attempt"]:
        return False
    original, = originals
    ops, runner = max(tags[OPS]), max(tags[RUNNER])
    if ops == runner == original:
        return report.get("state") in ("preparing", "prepared") and not report.get("restored")
    if not (ops[0] == run["id"] and original < ops and ops[1] % 2 == 0
            and ops[1] <= 2 * run["run_attempt"] and runner in (original, ops)):
        return False
    if report.get("tag") and report["tag"] != f"{APPS[RUNNER]}/v1.{ops[0]}.{ops[1]}":
        return False
    revisions = report.get("recoveryRevisions", {})
    return (tags[OPS][ops] == revisions.get(OPS)
            and (runner == original or tags[RUNNER][runner] == revisions.get(RUNNER)))


def checkpoint(run, refs):
    """Only a single open attempt on the exact source may replace missing logs."""
    prefix = f"refs/tags/govbiz-joint/{run['id']}/{run['run_attempt']}/"
    rows = [(ref[len(prefix):], sha) for ref, sha in refs.items() if ref.startswith(prefix)]
    if len(rows) != 1:
        return None
    key, failed = rows[0]
    match = re.fullmatch(r"([0-9a-f]{40})/([1-9]\d{0,2})/([0-9a-f]{40})/([0-9a-f]{40})", key)
    if not match:
        return None
    source, patch, ops, runner = match.groups()
    if int(patch) % 2 or int(patch) > 2 * run["run_attempt"] or len({failed, ops, runner}) != 3:
        return None
    return dict(sourceSha=source, run=run["id"], attempt=run["run_attempt"], state="prepared",
                failedRevision=failed, tag=f"{APPS[RUNNER]}/v1.{run['id']}.{patch}",
                recoveryRevisions={OPS: ops, RUNNER: runner})


def joint_interrupted(run, job, refs):
    prefix = f"refs/tags/govbiz-joint/{run['id']}/{run['run_attempt']}/"
    try:
        log = api(f"actions/jobs/{job['id']}/logs")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        log = b""
    missing = object()
    report = interrupted(log, missing=missing)
    if report is None:
        return False  # Explicit rejection or completion always takes precedence.
    if report is missing or any(ref.startswith(prefix) for ref in refs):
        stored = checkpoint(run, refs)
        if not stored:
            return False
        if report is not missing:
            # A worker may have flushed only the earlier "preparing" event.
            if any(k in report and report[k] != stored[k] for k in ("tag", "recoveryRevisions")):
                return False
            if any(report.get(k) != stored[k] for k in ("sourceSha", "run", "attempt", "failedRevision")):
                return False
        report = stored
    return matches(run, report, refs)


def watch(event):
    run = event["workflow_run"]
    if event["repository"]["full_name"] != REPO or not eligible(run):
        return False
    path = f"actions/runs/{run['id']}"
    jobs = get(f"{path}/attempts/{run['run_attempt']}/jobs?per_page=100")["jobs"]
    targets = [j for j in jobs if j["name"] == "backend-deploy"]
    if len(targets) != 1:
        return False
    job, = targets
    if (job["status"] != "completed" or job["conclusion"] not in FAILED
            or job.get("run_attempt", run["run_attempt"]) != run["run_attempt"]
            or job["run_id"] != run["id"] or job["head_sha"] != run["head_sha"]
            or type(job["id"]) is not int):
        return False
    # Ignore a later upload/cleanup failure if the deployment step already completed.
    steps = {step["name"]: step.get("conclusion") for step in job.get("steps", [])
             if step["name"] in (DEPLOY_STEP, GATEWAY_STEP)}
    # A lost runner may leave the active step unfinished even though the job has failed.
    active = {name for name, result in steps.items() if result in FAILED or result is None}
    if steps and ("success" in steps.values() or not active):
        return False
    refs = pointers(run["id"])
    pending = single_checkpoints(run, refs)
    if active == {GATEWAY_STEP}:
        if GATEWAY not in pending:
            return False
    elif not pending and not joint_interrupted(run, job, refs):
        return False
    current = get(path)
    if not eligible(current) or any(current[k] != run[k] for k in ("id", "run_attempt", "head_sha")):
        return False
    # Never retry an ambiguous POST. GitHub owns the attempt counter for this run.
    api(f"actions/jobs/{job['id']}/rerun", method="POST")
    return True


if __name__ == "__main__":
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    print("Rollback rerun requested" if watch(event) else "No eligible interrupted rollback")
