"""Cross-check the lab evidence from the host after GitHub finishes the retry."""
import json
import subprocess

from prepare import guard, kubectl


def verify(result, attempts, applications):
    def require(value, message):
        if not value:
            raise ValueError(message)

    first, last = attempts
    run = result["run"]
    for n, attempt, outcome in [(1, first, "failure"), (result["attempt"], last, "success")]:
        require(attempt["id"] == run and attempt["run_attempt"] == n
                and attempt["conclusion"] == outcome and attempt["head_branch"] == "main",
                "Unexpected GitHub attempt")
    require(last["triggering_actor"]["login"] == "github-actions[bot]"
            and first["head_sha"] == last["head_sha"] and result["attempt"] in (2, 3),
            "Expected automatic rerun on the same commit")
    require(result["initial"] + 1 == result["blocked"] == result["admissionVersion"] - 1,
            "Unexpected admission changes")
    require(result["failed"] <= result["interrupted"] <= result["resumed"] <= result["verified"],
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


def main():
    name = guard()
    repo = "ilil1/govbiz-joint-lab-" + name.removeprefix("joint-proof-")
    result = json.loads(subprocess.check_output(["docker", "exec", name + "-git", "cat", "/mirror/proof.json"]))
    run, attempt = int(result["run"]), int(result["attempt"])
    attempts = [json.loads(subprocess.check_output([
        "gh", "api", f"repos/{repo}/actions/runs/{run}/attempts/{n}"
    ])) for n in (1, attempt)]
    apps = {key: json.loads(kubectl("-n", "argocd", "get", "application", app, "-o", "json"))
            for key, app in [("ops-service", "govbiz-ops"), ("evaluation-runner", "govbiz-evaluation-runner")]}
    verify(result, attempts, apps)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
