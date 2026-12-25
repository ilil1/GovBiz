"""Cross-check the lab evidence from the host after GitHub finishes the retry."""
from datetime import datetime
import json
import subprocess

from prepare import guard, kubectl


def verify(result, attempts, applications):
    def require(value, message):
        if not value:
            raise ValueError(message)

    first, last = attempts
    run = result["run"]
    for n, attempt, outcomes in [(1, first, ("failure", "timed_out")), (result["attempt"], last, ("success",))]:
        require(attempt["id"] == run and attempt["run_attempt"] == n
                and attempt["conclusion"] in outcomes and attempt["head_branch"] == "main",
                "Unexpected GitHub attempt")
    require(last["triggering_actor"]["login"] == "github-actions[bot]"
            and first["head_sha"] == last["head_sha"] and result["attempt"] in (2, 3),
            "Expected automatic rerun on the same commit")
    require(result["initial"] + 1 == result["blocked"] == result["admissionVersion"] - 1,
            "Unexpected admission changes")
    require(result["container"] != result["recoveryContainer"], "Same worker was reused")
    require(result["failed"] <= result["ready"] <= result["interrupted"] <= result["resumed"] <= result["verified"],
            "Invalid host clock")
    for metric, start, end in [("interruptToVerified", "interrupted", "verified"),
                               ("interruptToResume", "interrupted", "resumed"),
                               ("failureToVerified", "failed", "verified")]:
        require(round(result[end] - result[start], 3) == result[metric], "Inconsistent duration")
    require(result["ops"] == result["recovery"]["ops-service"], "Ops was republished")
    for name in ("ops-service", "evaluation-runner"):
        status = applications[name]["status"]
        revision = result["recovery"][name]
        require(status["sync"]["status"] == "Synced" and status["health"]["status"] == "Healthy"
                and status["operationState"]["phase"] == "Succeeded"
                and status["sync"]["revision"] == revision == status["operationState"]["syncResult"]["revision"],
                "Recovery not confirmed for " + name)


def verify_tags(result, source, refs):
    prefix = f"refs/tags/govbiz-joint/{result['run']}/"
    for attempt in (1, result["attempt"]):
        base = prefix + str(attempt) + "/"
        rows = {key[len(base):]: rev for key, rev in refs.items() if key.startswith(base)}
        if attempt > 1 and rows.pop("verified", None) != result["failedRevision"]:
            raise ValueError("Missing verification marker")
        if len(rows) != 1:
            raise ValueError("Missing or ambiguous checkpoint")
        key, = rows
        sha, patch, ops, runner = key.split("/")
        if (sha != source or patch != "2" or rows[key] != result["failedRevision"]
                or ops != result["ops"] or (attempt > 1 and runner != result["recovery"]["evaluation-runner"])):
            raise ValueError("Checkpoint does not match recovery")


def main():
    name = guard()
    repo = "ilil1/govbiz-joint-lab-" + name.removeprefix("joint-proof-")
    result = json.loads(subprocess.check_output(["docker", "exec", name + "-git", "cat", "/mirror/proof.json"]))
    run, attempt = int(result["run"]), int(result["attempt"])
    attempts = [json.loads(subprocess.check_output([
        "gh", "api", f"repos/{repo}/actions/runs/{run}/attempts/{n}"
    ])) for n in (1, attempt)]
    jobs_by_attempt = {}
    for n, key in ((1, "container"), (attempt, "recoveryContainer")):
        jobs = json.loads(subprocess.check_output([
            "gh", "api", f"repos/{repo}/actions/runs/{run}/attempts/{n}/jobs"
        ]))["jobs"]
        job, = [j for j in jobs if j["name"] == "backend-deploy"]
        jobs_by_attempt[n] = job
        if job["runner_name"] != "joint-deploy-" + result[key]:
            raise ValueError("Unexpected runner assignment")
    refs = json.loads(subprocess.check_output([
        "gh", "api", f"repos/{repo}/git/matching-refs/tags/govbiz-joint/{run}/"
    ]))
    verify_tags(result, attempts[0]["head_sha"], {item["ref"]: item["object"]["sha"] for item in refs})
    apps = {key: json.loads(kubectl("-n", "govbiz-gitops", "get", "application", app, "-o", "json"))
            for key, app in [("ops-service", "govbiz-ops"), ("evaluation-runner", "govbiz-evaluation-runner")]}
    verify(result, attempts, apps)
    completed = datetime.fromisoformat(jobs_by_attempt[1]["completed_at"].replace("Z", "+00:00"))
    print(json.dumps(dict(result, firstJobCompletedAt=completed.isoformat(),
                          killToJobCompletion=round(completed.timestamp() - result["interrupted"], 3),
                          jobCompletionToResume=round(result["resumed"] - completed.timestamp(), 3),
                          resumeToVerified=round(result["verified"] - result["resumed"], 3)), indent=2))


if __name__ == "__main__":
    main()
