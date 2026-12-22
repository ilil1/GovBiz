"""Observe a completed EKS attempt. Never publish tags or access the cluster here."""
import json
import os
from pathlib import Path
import re
import subprocess

REPO = "ilil1/GovBiz"
WORKFLOW = ".github/workflows/eks-release.yml"
OPS, RUNNER = "ops-service", "evaluation-runner"
APPS = {OPS: "govbiz-ops", RUNNER: "govbiz-evaluation-runner"}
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


def pointers(run_id):
    raw = subprocess.check_output(
        ["git", "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
         "ls-remote", "--refs", f"https://github.com/{REPO}.git", "refs/heads/main",
         f"refs/tags/govbiz-joint/{run_id}/*",
         *(f"refs/tags/{app}/v1.*" for app in APPS.values())], timeout=45, stderr=subprocess.PIPE,
    )
    return {ref: sha for sha, ref in (line.split() for line in raw.decode().splitlines())}


def matches(run, report, refs):
    """Require both original tags and a valid prefix of the two recovery publications."""
    if (report.get("sourceSha") != run["head_sha"] or report.get("run") != run["id"]
            or report.get("attempt") != run["run_attempt"]):
        return False
    failed = report.get("failedRevision", "")
    if refs.get("refs/heads/main") != run["head_sha"] or not re.fullmatch("[0-9a-f]{40}", failed):
        return False
    tags = {}
    for name, app in APPS.items():
        prefix = f"refs/tags/{app}/v1."
        tags[name] = {}
        for ref, sha in refs.items():
            if ref.startswith(prefix):
                suffix = ref[len(prefix):]
                if not re.fullmatch(r"[1-9]\d*\.[1-9]\d*", suffix):
                    return False
                tags[name][tuple(map(int, suffix.split(".")))] = sha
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
    if any(step["name"] == "Check deployment baselines and deploy planned services and Gateway"
           and step["conclusion"] in ("success", "skipped") for step in job.get("steps", [])):
        return False
    try:
        log = api(f"actions/jobs/{job['id']}/logs")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        log = b""
    missing = object()
    report = interrupted(log, missing=missing)
    if report is None:
        return False  # Explicit rejection or completion always takes precedence.
    refs = pointers(run["id"])
    prefix = f"refs/tags/govbiz-joint/{run['id']}/{run['run_attempt']}/"
    if report is missing or any(ref.startswith(prefix) for ref in refs):
        stored = checkpoint(run, refs)
        if not stored:
            return False
        if report is missing:
            print("Joint rollback checkpoint found in Git without a log event")
        else:
            # A worker may have flushed only the earlier "preparing" event.
            if any(report.get(k) != stored[k] for k in ("sourceSha", "run", "attempt", "failedRevision")):
                return False
            if any(k in report and report[k] != stored[k] for k in ("tag", "recoveryRevisions")):
                return False
        report = stored
    if not matches(run, report, refs):
        return False
    current = get(path)
    if not eligible(current) or any(current[k] != run[k] for k in ("id", "run_attempt", "head_sha")):
        return False
    # Never retry an ambiguous POST. GitHub owns the attempt counter for this run.
    api(f"actions/jobs/{job['id']}/rerun", method="POST")
    return True


if __name__ == "__main__":
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    print("Joint rollback rerun requested" if watch(event) else "No eligible interrupted joint rollback")
