"""Shared change scope and result policy for merge checks and publication."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

WORKFLOW_JOBS = {
    "ci.yml": {
        "frontend": ("Web and shared",),
        "mobile": ("Mobile",),
        "core-service": ("Core API",),
        "ai-service": ("AI Service",),
        "container-integration": ("Container integration",),
        "codeql": ("CodeQL",),
        "trivy": ("Trivy",),
    },
    "catalog-ci.yml": {
        "catalog-service": ("Catalog clean build and boundaries",),
        "catalog-integration": (
            "Catalog to Core HTTP projection with offline fixtures",
        ),
    },
    "ops-ci.yml": {
        "checks": ("Ops checks and MySQL tests",),
        "docker": ("Ops container integration",),
    },
    "infra-ci.yml": {
        "fork-identity": (
            "Fork identity (ubuntu-24.04)",
            "Fork identity (macos-15-intel)",
            "Fork identity (windows-2025)",
        ),
        "repository": ("repository",),
        "kubernetes-manifests": ("kubernetes-manifests",),
        "helm-gitops": ("helm-gitops",),
    },
    "llmops-ci.yml": {
        "integration": ("Answer evaluation pipeline with local servers",),
        "cancellation": ("Offline cancellation and budget recovery",),
        "kubernetes": ("Kubernetes backup and restore",),
        "evaluation": ("Fresh Kubernetes evaluation",),
    },
}
SUMMARY_NAMES = dict(
    zip(
        WORKFLOW_JOBS,
        (
            "Required CI / GovBiz",
            "Required CI / Catalog",
            "Required CI / Ops",
            "Required CI / Infra",
            "Required CI / LLMOps",
        ),
    )
)
WORKFLOWS = {
    filename: tuple(name for names in jobs.values() for name in names)
    + (SUMMARY_NAMES[filename],)
    for filename, jobs in WORKFLOW_JOBS.items()
}
SCOPE_NAMES = {name: summary.replace("Required CI", "CI scope") for name, summary in SUMMARY_NAMES.items()}

# Path-filtered kind drills are independent of the mandatory release checks.
CANARY_MODES = {"core-canary.yml": ("canary", "recovery"), "ai-canary.yml": ("ai-canary",)}


def affected_jobs(paths):
    """Keep unknown/shared inputs conservative; exclude only known independent work."""
    selected = {name: set() for name in WORKFLOW_JOBS}
    # Cheap repository/identity checks keep their stable three-OS check names.
    selected["infra-ci.yml"].update(("repository", "fork-identity"))

    def add(filename, *jobs):
        selected[filename].update(jobs or WORKFLOW_JOBS[filename])

    for path in paths:
        if (path in {"README.md", "AGENTS.md", "llm-evaluation-pipelines/README.md", "evaluation/support-program-search/README.md"}
                or path.startswith("evaluation/answer-history/") and path.endswith(".md")
                or path.startswith(("docs/", "infrastructure/gitops/docs/", "backend/ai-service/docs/"))
                and path.endswith((".md", ".png", ".jpg", ".svg"))
                or re.fullmatch(r"(?:backend/[^/]+|frontend/[^/]+|infrastructure/[^/]+|evaluation/[^/]+)/README\.md", path)):
            continue
        add("ci.yml", "codeql", "trivy")
        if path in {"backend/core-service/Dockerfile", "backend/catalog-service/Dockerfile"}:
            # Check that the two Gradle builds still use independent BuildKit caches.
            add("infra-ci.yml", "kubernetes-manifests")
        if path.startswith(("backend/core-service/src/main/resources/db/migration/",
                            "backend/catalog-service/src/main/resources/db/migration/")):
            # The selective recovery drill loads both services' Flyway migrations.
            add("infra-ci.yml", "kubernetes-manifests")
        if path.startswith("backend/ai-service/tests/"):
            add("ci.yml", "ai-service")
        elif path.startswith("backend/ai-service/app/gov_agent/"):
            add("ci.yml", "ai-service")
            if Path(path).name not in {"agent.py", "service.py", "errors.py", "__init__.py"}:
                add("ci.yml", "container-integration")
        elif path.startswith("backend/ai-service/"):
            add("ci.yml", "container-integration")
            add("catalog-ci.yml")
            add("ops-ci.yml")
            add("llmops-ci.yml")
        elif path.startswith("backend/core-service/src/test/kotlin/"):
            add("ci.yml", "core-service")
        elif path.startswith("backend/core-service/"):
            add("ci.yml", "container-integration")
            add("catalog-ci.yml")
            add("ops-ci.yml")
            add("llmops-ci.yml")
        elif path.startswith("backend/catalog-service/"):
            add("catalog-ci.yml")
            if not path.startswith("backend/catalog-service/src/test/"):
                add("llmops-ci.yml")
        elif path.startswith("backend/ops-service/"):
            if path in {
                "backend/ops-service/apps/health/management/commands/argo_release.py",
                "backend/ops-service/apps/health/views.py",
                "backend/ops-service/apps/health/schema.py",
            }:
                # Runner-only PreSync relies on Ops readiness and the Argo health gate.
                add("infra-ci.yml", "kubernetes-manifests")
            add("ops-ci.yml")
            add("llmops-ci.yml")
        elif path.startswith("packages/govbiz-ai-runtime/"):
            add("ci.yml", "container-integration")
            add("catalog-ci.yml")
            add("ops-ci.yml")
            add("llmops-ci.yml")
        elif path.startswith("packages/govbiz-evaluation-contracts/"):
            add("ci.yml", "ai-service")
            add("ops-ci.yml")
            add("llmops-ci.yml")
        elif path.startswith("frontend/web/"):
            add("ci.yml", "frontend")
            test_only = ("/__tests__/" in path or re.search(r"\.(test|spec)\.[cm]?[jt]sx?$", path))
            if not test_only:
                add("ci.yml", "container-integration")
                # Global styles/wiring also affect the actual Ops browser checks.
                if not re.match(r"frontend/web/src/presentation/features/(chat|search|pricing)/", path):
                    add("llmops-ci.yml")
        elif path.startswith("frontend/mobile/") and path != "frontend/mobile/package.json":
            add("ci.yml", "mobile")
        elif path.startswith("frontend/packages/shared/"):
            add("ci.yml", "frontend", "mobile", "container-integration")
            add("llmops-ci.yml")
        elif path.startswith(("infrastructure/backup/", "infrastructure/compose/",
                              "infrastructure/gitops/scripts/local/ops_", "infrastructure/gitops/tests/test_ops_",
                              "infrastructure/gitops/tests/ops_compose_")):
            add("infra-ci.yml")
            add("llmops-ci.yml")
            add("ops-ci.yml")
        elif path.startswith("infrastructure/gitops/"):
            if path == "infrastructure/gitops/tests/test_web_browser.mjs":
                add("ci.yml", "frontend")
            add("infra-ci.yml")
            add("llmops-ci.yml")
        elif path.startswith(("evaluation/support-program-search/", "pipelines/evals/support_program_search/")):
            add("ci.yml", "ai-service")
        elif path.startswith(("infrastructure/llmops/", "evaluation/support-program-evidence/", "evaluation/answer-history/", "llm-evaluation-pipelines/", "pipelines/")):
            add("ci.yml", "ai-service")
            add("ops-ci.yml")
            add("llmops-ci.yml")
        else:
            # Includes workflow/policy changes, root lock files and unknown new inputs.
            return {name: set(jobs) for name, jobs in WORKFLOW_JOBS.items()}

    if "container-integration" in selected["ci.yml"]:
        selected["ci.yml"].update(("frontend", "core-service", "ai-service"))
    if "catalog-integration" in selected["catalog-ci.yml"]:
        selected["catalog-ci.yml"].add("catalog-service")
    if "docker" in selected["ops-ci.yml"]:
        selected["ops-ci.yml"].add("checks")
    return selected


def api(path):
    return json.loads(subprocess.check_output(
        ["gh", "api", path], text=True, timeout=60, stderr=subprocess.PIPE))


def changed_paths(comparison, base, head):
    """GitHub returns at most 300 files; never accept a possibly truncated diff."""
    files = comparison.get("files")
    if (comparison.get("status") not in {"ahead", "identical"}
            or comparison.get("base_commit", {}).get("sha") != base
            or comparison.get("merge_base_commit", {}).get("sha") != base
            or not isinstance(files, list) or len(files) >= 300
            or (comparison.get("status") == "identical") != (base == head)):
        raise ValueError("comparison_unproven_or_truncated")
    paths = []
    for item in files:
        if not isinstance(item, dict) or item.get("status") not in {"added", "removed", "modified", "renamed", "copied", "changed"}:
            raise ValueError("unknown_change")
        names = [item.get("filename")]
        if item["status"] == "renamed":
            names.append(item.get("previous_filename"))
        if any(not isinstance(name, str) or not name or name.startswith("/") or ".." in name.split("/") for name in names):
            raise ValueError("invalid_change_path")
        paths.extend(names)
    return paths


def plan(filename, repository, branch, sha, run_id, get=api, *, default_branch=None, force=False):
    """Compare with the last successful ancestor, never just the latest push's before."""
    full = {"selected": list(WORKFLOW_JOBS[filename]), "baseline": None, "reason": "no_verified_baseline"}
    if force:
        return {**full, "reason": "manual_full_run"}
    try:
        if not re.fullmatch(r"[0-9a-f]{40}", sha) or type(run_id) is not int or run_id <= 0:
            raise ValueError("invalid_run_identity")
        for source_branch in dict.fromkeys((branch, default_branch or branch)):
            response = get(f"repos/{repository}/actions/workflows/{filename}/runs"
                           f"?branch={quote(source_branch, safe='')}&event=push&per_page=100")
            runs = response["workflow_runs"]
            if not isinstance(runs, list):
                raise ValueError("invalid_run_history")
            for run in sorted(runs, key=lambda row: row["id"], reverse=True):
                if run["id"] >= run_id:
                    continue
                base = run.get("head_sha", "")
                if (not re.fullmatch(r"[0-9a-f]{40}", base)
                        or run.get("event") != "push" or run.get("head_branch") != source_branch
                        or run.get("path") != f".github/workflows/{filename}"
                        or run.get("head_repository", {}).get("full_name") != repository):
                    raise ValueError("untrusted_baseline")
                comparison = get(f"repos/{repository}/compare/{base}...{sha}")
                # A different branch can have successes outside this candidate's history.
                if comparison.get("status") in {"behind", "diverged"}:
                    continue
                paths = changed_paths(comparison, base, sha)
                if run.get("status") != "completed" or run.get("conclusion") != "success":
                    return {**full, "reason": "previous_run_not_successful"}
                jobs_response = get(f"repos/{repository}/actions/runs/{run['id']}/jobs?filter=latest&per_page=100")
                if not successful_baseline(filename, run, jobs_response):
                    return {**full, "reason": "baseline_jobs_unproven"}
                confirmed = get(f"repos/{repository}/actions/runs/{run['id']}")
                if any(confirmed.get(field) != run.get(field) for field in (
                        "id", "run_attempt", "head_sha", "head_branch", "event", "status", "conclusion", "path")):
                    return {**full, "reason": "baseline_run_changed"}
                selected = affected_jobs(paths)[filename]
                return {"selected": [name for name in WORKFLOW_JOBS[filename] if name in selected],
                        "baseline": base, "reason": "cumulative_changes"}
        return full
    except (KeyError, TypeError, ValueError, AttributeError, OSError, subprocess.SubprocessError):
        # An API/permission problem can cost time, but cannot remove a required test.
        return {**full, "reason": "scope_unavailable_full_run"}


def expected_names(filename, run, jobs):
    names = set(WORKFLOWS[filename])
    if filename == "infra-ci.yml" and run.get("event") == "push" and run.get("head_branch") == "main":
        # A job skipped before matrix expansion can have a single placeholder.
        # Never substitute it for the three actual PR checks or a successful job.
        for job in jobs:
            if (job.get("conclusion") == "skipped"
                    and job.get("name") in ("fork-identity", "Fork identity ()", "Fork identity")):
                names.difference_update(WORKFLOW_JOBS[filename]["fork-identity"])
                names.add(job["name"])
                break
    return names


def successful_baseline(filename, run, response):
    if not isinstance(response, dict):
        return False
    jobs = response.get("jobs")
    if (not isinstance(jobs, list) or type(response.get("total_count")) is not int
            or response["total_count"] != len(jobs) or any(not isinstance(job, dict) for job in jobs)):
        return False
    scoped = any(job.get("name") == SCOPE_NAMES[filename] for job in jobs)
    expected = expected_names(filename, run, jobs) | ({SCOPE_NAMES[filename]} if scoped else set())
    if len(jobs) != len(expected) or {job.get("name") for job in jobs} != expected:
        return False
    required = {SUMMARY_NAMES[filename], SCOPE_NAMES[filename]}
    return all(job.get("status") == "completed" and job.get("run_id") == run["id"]
               and job.get("head_sha") == run["head_sha"]
               and (job.get("conclusion") == "success"
                    or scoped and job.get("name") not in required and job.get("conclusion") == "skipped")
               for job in jobs)


SHA = r"[0-9a-f]{40}"
PR_PROOF = re.compile(rf"PR #([1-9][0-9]*) ({SHA}) run ([1-9][0-9]*)\.([1-9][0-9]*)")
LOOKUP_ERRORS = (KeyError, TypeError, ValueError, AttributeError, OSError, subprocess.SubprocessError)


def successful_step(job, pattern):
    """Only the successful step metadata from the expected Actions job is evidence."""
    matches = [re.fullmatch(pattern, step["name"]) for step in job["steps"]
               if step["status"] == "completed" and step["conclusion"] == "success"]
    match, = [item for item in matches if item]
    return match


def latest_pr_runs(repository, head, get, *, workflows=WORKFLOWS):
    # The Actions head SHA is the topic commit, not the merge commit checked out by CI.
    response = get(f"repos/{repository}/actions/runs?event=pull_request&head_sha={head}&per_page=100")
    runs = response["workflow_runs"]
    if not isinstance(runs, list) or response["total_count"] != len(runs):
        raise ValueError("incomplete_pr_history")
    latest = {}
    for filename in workflows:
        path = f".github/workflows/{filename}"
        run = max((row for row in runs if row["path"] == path), key=lambda row: row["id"])
        if (run["event"] != "pull_request" or run["head_sha"] != head
                or run["repository"]["full_name"] != repository
                or run["head_repository"]["full_name"] != repository
                or run["status"] != "completed" or run["conclusion"] != "success"
                or type(run["id"]) is not int or run["id"] <= 0
                or type(run["run_attempt"]) is not int or run["run_attempt"] <= 0):
            raise ValueError("unverified_pr_run")
        latest[filename] = run
    return latest


def commit_tree(repository, sha, get):
    commit = get(f"repos/{repository}/git/commits/{sha}")
    tree = commit["tree"]["sha"]
    if commit["sha"] != sha or not re.fullmatch(SHA, tree):
        raise ValueError("invalid_git_tree")
    return tree, [parent["sha"] for parent in commit["parents"]]


def canary_tested_sha(filename, number, run, response):
    """Each matrix job must have run the drill on the same PR merge checkout."""
    prefix = "ai-canary / " if filename == "ai-canary.yml" else ""
    rows = response["jobs"]
    if not isinstance(rows, list) or response["total_count"] != len(rows):
        raise ValueError("incomplete_canary_jobs")
    jobs = {row["name"]: row for row in rows}
    if len(jobs) != len(rows):
        raise ValueError("duplicate_canary_job")
    # The main-only lookup can appear as a skipped check in the PR.
    lookup = jobs.pop(prefix + "Canary PR evidence", None)
    if lookup and lookup["conclusion"] != "skipped":
        raise ValueError("unexpected_pr_lookup")
    tested = set()
    for mode in CANARY_MODES[filename]:
        job = jobs.pop(f"{prefix}kind-canary ({mode})")
        if (job["run_id"] != run["id"] or job["run_attempt"] != run["run_attempt"]
                or job["head_sha"] != run["head_sha"] or job["status"] != "completed"
                or job["conclusion"] != "success"):
            raise ValueError("unverified_canary_job")
        step = successful_step(job, rf"Run isolated {mode} checks for refs/pull/{number}/merge @ ({SHA})")
        tested.add(step.group(1))
    if jobs or len(tested) != 1:
        raise ValueError("inconsistent_canary_jobs")
    return tested.pop()


def required_tested_sha(filename, repository, number, run, response, get):
    if not successful_baseline(filename, run, response):
        raise ValueError("pr_jobs_incomplete")
    jobs = {row["name"]: row for row in response["jobs"]}
    if any(row["run_attempt"] != run["run_attempt"] for row in jobs.values()):
        raise ValueError("mixed_pr_attempts")
    tested = successful_step(jobs[SCOPE_NAMES[filename]],
                             rf"Select CI scope for refs/pull/{number}/merge @ ({SHA})").group(1)
    if any(row["conclusion"] == "skipped" for row in jobs.values()):
        scope = plan(filename, repository, "main", tested, run["id"], get)
        for identity in scope["selected"]:
            if any(jobs[name]["conclusion"] != "success" for name in WORKFLOW_JOBS[filename][identity]):
                raise ValueError("required_pr_job_skipped")
    return tested


def verify_pr_jobs(filename, repository, number, run, tree, get, *, base=None):
    """Reconstruct what ran on refs/pull/N/merge and verify the exact tree and run."""
    url = f"repos/{repository}/actions/runs/{run['id']}"
    response = get(url + "/jobs?filter=latest&per_page=100")
    if filename in CANARY_MODES:
        tested = canary_tested_sha(filename, number, run, response)
    else:
        tested = required_tested_sha(filename, repository, number, run, response, get)
    tested_tree, parents = commit_tree(repository, tested, get)
    if (tested_tree != tree or len(parents) != 2 or parents[1] != run["head_sha"]
            or (base is not None and parents[0] != base)):
        raise ValueError("pr_tree_or_parent_mismatch")
    confirmed = get(url)
    if any(confirmed[key] != run[key] for key in (
            "id", "run_attempt", "head_sha", "head_branch", "event", "path", "status", "conclusion")):
        raise ValueError("pr_run_changed")
    return tested


def push_plan(filename, repository, sha, run_id, get=api):
    """A main push either proves the merged PR or runs every job, even for docs."""
    try:
        if not re.fullmatch(SHA, sha):
            raise ValueError("invalid_push_sha")
        pr, = get(f"repos/{repository}/commits/{sha}/pulls")
        number, head, base = pr["number"], pr["head"], pr["base"]
        if (type(number) is not int or number <= 0 or pr["state"] != "closed" or not pr["merged_at"]
                or pr["merge_commit_sha"] != sha or base["ref"] != "main"
                or base["repo"]["full_name"] != repository or head["repo"]["full_name"] != repository
                or not re.fullmatch(SHA, head["sha"]) or not re.fullmatch(SHA, base["sha"])):
            raise ValueError("unverified_merge")
        workflows = (filename,) if filename in CANARY_MODES else WORKFLOWS
        run = latest_pr_runs(repository, head["sha"], get, workflows=workflows)[filename]
        if run["id"] >= run_id or run["head_branch"] != head["ref"]:
            raise ValueError("unrelated_pr_run")
        tree, _ = commit_tree(repository, sha, get)
        tested = verify_pr_jobs(filename, repository, number, run, tree, get, base=base["sha"])
        return {"selected": [], "reason": "verified_pr_tree", "tested_sha": tested, "tree": tree,
                "validation": f"PR #{number} {head['sha']} run {run['id']}.{run['run_attempt']}"}
    except LOOKUP_ERRORS as error:
        # Never dump API responses or credentials into Actions outputs.
        return {"selected": list(CANARY_MODES.get(filename) or WORKFLOW_JOBS[filename]), "validation": "full",
                "reason": "pr_not_verified", "error": type(error).__name__}


def check_results(filename, needs, *, main_push=False):
    expected = set(WORKFLOW_JOBS[filename])
    selected = expected
    if main_push and (not isinstance(needs, dict) or "changes" not in needs):
        raise ValueError("Missing main CI scope")
    if isinstance(needs, dict) and "changes" in needs:
        changes = needs["changes"]
        if not isinstance(changes, dict) or changes.get("result") != "success":
            raise ValueError("CI change scope did not succeed")
        selected = json.loads(changes.get("outputs", {}).get("selected", "null"))
        if (not isinstance(selected, list) or any(not isinstance(name, str) for name in selected)
                or len(selected) != len(set(selected)) or not set(selected) <= expected):
            raise ValueError("Invalid CI change scope")
        selected = set(selected)
        if main_push:
            validation = changes["outputs"].get("validation", "")
            if validation == "full":
                if selected != expected:
                    raise ValueError("Incomplete full validation")
            elif not PR_PROOF.fullmatch(validation) or selected:
                raise ValueError("Invalid main CI evidence")
        needs = {name: job for name, job in needs.items() if name != "changes"}
    if not isinstance(needs, dict) or set(needs) != expected:
        raise ValueError("Required CI dependencies are missing or unexpected")
    failed = sorted(
        name
        for name, job in needs.items()
        if not isinstance(job, dict) or job.get("result") != ("success" if name in selected else "skipped")
    )
    if failed:
        raise ValueError("Required CI did not succeed: " + ", ".join(failed))


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--plan":
            event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
            metadata = event["repository"]
            branch = event.get("pull_request", {}).get("base", {}).get("ref") or os.environ["GITHUB_REF_NAME"]
            repository = os.environ["GITHUB_REPOSITORY"]
            sha, run_id = os.environ["GITHUB_SHA"], int(os.environ["GITHUB_RUN_ID"])
            if subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != sha:
                raise ValueError("CI checkout does not match the event commit")
            if os.environ["GITHUB_EVENT_NAME"] == "push" and branch == "main":
                result = push_plan(sys.argv[2], repository, sha, run_id)
            elif sys.argv[2] in CANARY_MODES:
                result = {"selected": list(CANARY_MODES[sys.argv[2]]), "validation": "full",
                          "reason": "canary_requires_live_drill"}
            else:
                result = plan(sys.argv[2], repository, branch, sha, run_id,
                              default_branch=metadata["default_branch"],
                              force=os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch")
                result["validation"] = "scope"
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                output.write("selected=" + json.dumps(result["selected"]) + "\n")
                output.write("validation=" + result["validation"] + "\n")
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
                summary.write(f"### CI scope: {sys.argv[2]}\n\n```json\n{json.dumps(result, indent=2)}\n```\n")
            print(json.dumps(result))
        elif len(sys.argv) == 2:
            main_push = os.environ.get("GITHUB_EVENT_NAME") == "push" and os.environ["GITHUB_REF_NAME"] == "main"
            check_results(sys.argv[1], json.loads(os.environ["NEEDS_JSON"]), main_push=main_push)
            print("CI results match the validation plan.")
        else:
            raise ValueError("Specify one workflow filename or --plan <workflow>")
    except (ValueError, KeyError) as error:
        sys.exit(str(error))
