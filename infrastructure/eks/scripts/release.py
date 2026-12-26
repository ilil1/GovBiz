"""CI-gated ECR publication on the private CodeBuild Actions runner."""

import argparse
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from threading import Event
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "infrastructure/release"))
import gate
from publish import RUNNER_PATHS, SERVICE_PATHS, WEB_PATHS
from repository import from_ci

SOURCE = "ilil1/GovBiz"
MAX_PARALLEL_BUILDS = 2
MAX_PARALLEL_PUSHES = 2
COMPONENTS = (
    "core-service",
    "catalog-service",
    "ai-service",
    "ops-service",
    "evaluation-runner",
)


TARGETS = (
    ("govbiz-msa", "ai-service", {"ai-service": "ai-service"}),
    ("govbiz-msa", "catalog-service", {"catalog-service": "catalog-service"}),
    ("govbiz-msa", "core-service", {"core-service": "core-service"}),
    (
        "govbiz-msa",
        "ops-service",
        {"ops-service": "ops-service", "ops-sync": "ops-service"},
    ),
    (
        "govbiz-evaluation",
        "evaluation-runner",
        {"evaluation-runner": "evaluation-runner"},
    ),
)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def validate_receipt(record, env=os.environ):
    require(
        record.get("schema") == 1 and record.get("repository") == SOURCE,
        "Untrusted release source",
    )
    require(
        re.fullmatch(r"[a-f0-9]{40}", record.get("sourceSha", "")),
        "Invalid release SHA",
    )
    for key, name in (
        ("account", "AWS_ACCOUNT_ID"),
        ("region", "AWS_REGION"),
        ("cluster", "EKS_CLUSTER_NAME"),
    ):
        require(
            record.get(key) == env.get(name) and bool(record.get(key)),
            "Release target mismatch: " + key,
        )
    require(
        re.fullmatch(r"[0-9]{12}", record["account"])
        and record["region"] == "ap-southeast-2",
        "Invalid AWS target",
    )
    require(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", record["cluster"]),
        "Invalid cluster",
    )
    require(
        set(record.get("images", {})) == set(COMPONENTS), "Incomplete application images"
    )
    for component, image in record["images"].items():
        prefix = f"{record['account']}.dkr.ecr.{record['region']}.amazonaws.com/govbiz-demo/{component}@sha256:"
        require(
            isinstance(image, str)
            and image.startswith(prefix)
            and re.fullmatch(r"[a-f0-9]{64}", image[len(prefix) :]),
            "Only the expected ECR digest is allowed",
        )


def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def aws(*args):
    return json.loads(
        run(
            "aws", *args, "--output", "json", "--no-cli-pager", capture_output=True
        ).stdout
    )


def authority():
    fork = from_ci()
    require(
        fork.repository == SOURCE and fork.branch == "main",
        "Only the selected repository main can deploy",
    )
    require(os.environ.get("EKS_RELEASE_ENABLED") == "true", "EKS release is disabled")
    return fork


def check_head(sha):
    """Planning and build preparation consume the gate's SHA. Writes still require check()."""
    require(gate.current_source(sha, authority(), get=gate.api),
            "Source superseded; deploy the latest tested main")


def check(sha, get=gate.api, *, evidence=None):
    fork = authority()
    require(gate.valid_sha(sha), "A full source SHA is required")
    head = get(f"repos/{fork.repository}/git/ref/heads/{quote(fork.branch, safe='')}")[
        "object"
    ]["sha"]
    require(head == sha, "Source superseded; deploy the latest tested main")
    reason = gate.ci_blocked_reason(sha, fork, get, evidence=evidence)
    require(reason is None, "Required CI is not ready: " + str(reason))
    require(
        get(f"repos/{fork.repository}/git/ref/heads/main")["object"]["sha"] == sha,
        "Main changed during CI verification",
    )


def release_history(get, prefix):
    """Bound the gate's API work even when many CI completions only ran gate."""
    for page in range(1, 4):
        runs = get(f"{prefix}/workflows/eks-release.yml/runs?branch=main&per_page=15&page={page}")["workflow_runs"]
        yield from runs
        if len(runs) < 15:
            break


def verified_runs(sha, get=gate.api):
    """Find the most recent real checks independently, never crossing a failed release."""
    empty = (None, None, False)
    if os.environ["GITHUB_EVENT_NAME"] != "workflow_run" or os.environ.get("GITHUB_RUN_ATTEMPT") != "1":
        return empty
    current = int(os.environ["GITHUB_RUN_ID"])
    prefix = f"repos/{SOURCE}/actions"
    backend = platform = None
    seen_release = False
    try:
        for run in release_history(get, prefix):
            if run["id"] == current or run["status"] != "completed":
                continue
            if (run["event"] != "workflow_run" or run["conclusion"] != "success"
                    or run["head_repository"]["full_name"] != SOURCE or run["head_branch"] != "main"
                    or not gate.valid_sha(run["head_sha"]) or not 0 < run["id"] < current):
                break
            result = get(f"{prefix}/runs/{run['id']}/jobs?filter=latest&per_page=100")
            jobs = {j["name"]: j for j in result["jobs"]}
            if len(jobs) != result["total_count"]:
                break
            if jobs["platform-publish"]["conclusion"] == "skipped":
                continue
            # Completed runs before the job merge still carry the original job names.
            merged = "release-plan" in jobs
            planning = ("release-plan",) if merged else ("backend-plan", "web-plan")
            if any(jobs[name]["conclusion"] != "success" for name in ("gate", "platform-publish", *planning)):
                break
            rollout = jobs["platform-rollout"]["conclusion"]
            if rollout not in ("success", "skipped"):
                break
            unchanged = any(step["name"] == "Web inputs unchanged" and step["conclusion"] == "success"
                            for step in jobs[planning[-1]]["steps"])
            if unchanged:
                checked = any(jobs.get(name, {}).get("conclusion") == "success"
                              for name in ("backend-deploy", "release-check" if merged else "backend-verify"))
                if not checked and jobs.get("backend-reuse", {}).get("conclusion") != "success":
                    break
            else:
                if (jobs["web-promote"]["conclusion"] != "success"
                        or jobs["release-check" if merged else "pre-build-check"]["conclusion"] != "success"):
                    break
                checked = True
            # Reused evidence can deduplicate this SHA, but cannot advance the backend baseline.
            if not seen_release and run["head_sha"] == sha:
                return None, None, True
            seen_release = True
            if checked and backend is None:
                backend = run
            if rollout == "success" and platform is None:
                platform = run["id"]
            if backend and platform:
                break
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        print("Prior deployment could not be confirmed. Keep full verification.")
        return empty
    return backend, platform, False


def select():
    fork = authority()
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    sha = gate.candidate(
        os.environ["GITHUB_EVENT_NAME"],
        event,
        os.environ["GITHUB_REF"],
        os.environ["GITHUB_SHA"],
        fork,
    )
    ready, reason = False, "event_not_eligible"
    if sha:
        try:
            check(sha)
            ready, reason = True, "eligible"
        except ValueError as error:
            reason = str(error)
    previous, platform, duplicate = verified_runs(sha) if ready else (None, None, False)
    if duplicate:
        ready, reason = False, "already_released"
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        if previous and ready:
            print("verified_sha=" + previous["head_sha"], file=out)
            print("backend_verified_run=" + str(previous["id"]), file=out)
        if platform and ready:
            print("platform_verified_run=" + str(platform), file=out)
        out.write(f"ready={str(ready).lower()}\nsha={sha if ready else ''}\n")
    print(reason)


def settings():
    account, region, cluster = (
        os.environ.get(key, "")
        for key in ("AWS_ACCOUNT_ID", "AWS_REGION", "EKS_CLUSTER_NAME")
    )
    require(re.fullmatch(r"[0-9]{12}", account), "Missing AWS account ID")
    require(region == "ap-southeast-2", "This deployment is for Sydney")
    require(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", cluster),
        "Missing EKS cluster name",
    )
    require(
        aws("sts", "get-caller-identity")["Account"] == account,
        "Unexpected AWS account",
    )
    return account, region, cluster


def archive(sha, paths, destination):
    require(gate.valid_sha(sha), "Invalid archive SHA")
    data = subprocess.check_output(["git", "archive", sha, "--", *paths], cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(destination, filter="data")


def digest(repository, tag):
    response = aws(
        "ecr",
        "batch-get-image",
        "--repository-name",
        repository,
        "--image-ids",
        "imageTag=" + tag,
    )
    if response.get("images"):
        value = response["images"][0]["imageId"]["imageDigest"]
        require(re.fullmatch(r"sha256:[a-f0-9]{64}", value), "Invalid ECR digest")
        return value
    require(
        [f.get("failureCode") for f in response.get("failures", [])]
        == ["ImageNotFound"],
        "Cannot resolve the ECR image",
    )
    return None


def build_paths(service):
    if service == "evaluation-runner":
        return RUNNER_PATHS
    return SERVICE_PATHS.get(service, ("backend/" + service,))


def build_image(sha, service, ref, source, docker_env):
    source.mkdir()
    archive(sha, build_paths(service), source)
    runner = service == "evaluation-runner"
    context = source if runner or service in SERVICE_PATHS else source / "backend" / service
    dockerfile = (
        source / "infrastructure/llmops/Dockerfile.runner"
        if runner
        else source / "backend" / service / "Dockerfile"
    )
    run(
        "docker", "build", "--platform", "linux/amd64",
        "--file", str(dockerfile),
        "--label", "org.opencontainers.image.revision=" + sha,
        "--tag", ref, str(context), env=docker_env,
    )


def build_and_push_images(sha, refs, directory, registry, docker_env):
    """Start uploads as builds finish, keeping both concurrency limits independent."""
    failed = Event()

    def guarded(work, service):
        # Stop queued work in both pools as soon as a worker reports failure.
        if failed.is_set():
            return
        try:
            return work(service)
        except Exception:
            failed.set()
            raise

    def build(service):
        build_image(sha, service, refs[service], directory / service, docker_env)

    def push(service):
        check(sha)
        if failed.is_set():  # A peer may have failed during the CI check.
            return
        run("docker", "push", refs[service], env=docker_env)
        repository = "govbiz-demo/" + service
        value = digest(repository, "git-" + sha)
        require(value is not None, "Published image is missing")
        image = f"{registry}/{repository}@{value}"
        return image

    with (
        ThreadPoolExecutor(max_workers=MAX_PARALLEL_BUILDS) as builders,
        ThreadPoolExecutor(max_workers=MAX_PARALLEL_PUSHES) as uploaders,
    ):
        builds = {builders.submit(guarded, build, name): name for name in refs}
        pushes = {}
        for task in as_completed(builds):
            task.result()
            if not failed.is_set():
                name = builds[task]
                pushes[name] = uploaders.submit(guarded, push, name)
        images = {name: task.result() for name, task in pushes.items()}
    return {} if failed.is_set() else {name: images[name] for name in refs}


def validate_selection(plan, sha):
    require(isinstance(plan, dict) and plan.get("sourceSha") == sha
            and isinstance(plan.get("reuse"), dict)
            and all(isinstance(plan.get(key), list) and all(name in COMPONENTS for name in plan[key])
                    and len(plan[key]) == len(set(plan[key])) for key in ("build", "deploy")),
            "Invalid service selection")
    built = set(plan["build"])
    require(built <= set(plan["deploy"]) and set(plan["reuse"]) == set(COMPONENTS) - built,
            "Invalid service selection")


def publish(sha, output, plan=None, *, target=None):
    check(sha)
    require(
        run("git", "rev-parse", "HEAD", cwd=ROOT, capture_output=True).stdout.strip()
        == sha,
        "Checkout does not match the tested source",
    )
    if plan is None:
        plan = {"sourceSha": sha, "build": list(COMPONENTS), "deploy": list(COMPONENTS), "reuse": {}}
    validate_selection(plan, sha)
    publish_images(sha, output, plan, target=target)


def publish_images(sha, output, plan, *, target):
    """Both entry points validate checkout and selection before preparing images."""
    account, region, cluster = target or settings()
    registry = f"{account}.dkr.ecr.{region}.amazonaws.com"
    images = dict(plan["reuse"])
    tag = "git-" + sha
    refs = {}
    for service in COMPONENTS:
        if service not in plan["build"]:
            continue
        repository = "govbiz-demo/" + service
        info = aws("ecr", "describe-repositories", "--repository-names", repository)
        require(info["repositories"][0]["imageTagMutability"] == "IMMUTABLE", "ECR tags must be immutable")
        value = digest(repository, tag)
        if value is None:
            refs[service] = f"{registry}/{repository}:{tag}"
        else:
            images[service] = f"{registry}/{repository}@{value}"

    with tempfile.TemporaryDirectory() as temp:
        # Keep login credentials outside the checkout and remove them on exit.
        docker_env = {**os.environ, "DOCKER_CONFIG": temp + "/docker"}
        if refs:
            password = run("aws", "ecr", "get-login-password", capture_output=True).stdout
            run(
                "docker",
                "login",
                "--username",
                "AWS",
                "--password-stdin",
                registry,
                input=password,
                env=docker_env,
                capture_output=True,
            )
            images.update(build_and_push_images(
                sha, refs, Path(temp), registry, docker_env,
            ))
    write_receipt(output, sha, plan, images, account, region, cluster)


def write_receipt(output, sha, plan, images, account, region, cluster):
    record = {
        "schema": 1,
        "repository": SOURCE,
        "sourceSha": sha,
        "region": region,
        "account": account,
        "cluster": cluster,
        "images": images,
        "selection": plan,
    }
    output.write_text(json.dumps(record, indent=2) + "\n")


def web_source(sha, destination):
    check(sha)
    destination.mkdir()
    archive(sha, WEB_PATHS, destination)
    # A successful Vercel alias update alone does not identify the HTML served to a browser.
    index = destination / "frontend/web/index.html"
    html = index.read_text(encoding="utf-8")
    require(html.count("</head>") == 1 and 'name="govbiz-release"' not in html,
            "Cannot uniquely mark the production web revision")
    marker = f'<meta name="govbiz-release" content="{sha}">'
    index.write_text(html.replace("</head>", marker + "\n  </head>"), encoding="utf-8")


def vercel_api(path, team, token, method="GET"):
    # Project-scoped requests do not require the CLI's personal /v2/user lookup.
    separator = "&" if "?" in path else "?"
    request = Request(
        "https://api.vercel.com" + path + separator + "teamId=" + quote(team, safe=""),
        data=b"{}" if method == "POST" else None,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            body = response.read()
            return json.loads(body) if body else {}
    except HTTPError as error:
        # Response bodies may contain private project details. Do not print them.
        raise ValueError(
            f"Vercel {method} request failed (HTTP {error.code})"
        ) from None


def vercel_credentials():
    team = os.environ.get("VERCEL_ORG_ID", "")
    project_id = os.environ.get("VERCEL_PROJECT_ID", "")
    token = os.environ.get("VERCEL_TOKEN", "")
    require(re.fullmatch(r"team_[A-Za-z0-9]+", team), "Missing Vercel team ID")
    require(re.fullmatch(r"prj_[A-Za-z0-9]+", project_id), "Missing Vercel project ID")
    require(
        bool(token) and "\r" not in token and "\n" not in token, "Missing Vercel token"
    )
    return team, project_id, token


def verification_mode(action, web, target, event, attempt):
    """Only the first automatic run may reuse evidence without a cluster check."""
    require(action in ("deploy", "reuse", "verify"), "Missing backend action")
    if target == "eks":
        require(event == "workflow_dispatch" and not web, "Unexpected web plan for EKS")
    else:
        require((event == "workflow_run" or target == "all") and web in ("true", "false"),
                "Missing web decision")
        if web == "true":
            return "web"
    if action == "deploy":
        return "none"
    if action == "reuse" and event == "workflow_run" and attempt == "1":
        return "reuse"
    return "live"


def web_required(sha):
    require(gate.valid_sha(sha), "Invalid web source SHA")
    if os.environ.get("FORCE_WEB") == "true" and os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch":
        return True
    team, project_id, token = vercel_credentials()
    project = vercel_api("/v9/projects/" + project_id + "?rollbackInfo=true", team, token)
    require(project.get("id") == project_id and project.get("accountId") == team,
            "Vercel project does not belong to the configured team")
    production = (project.get("targets") or {}).get("production")
    if not production:
        return True
    deployment_id = production.get("id", "")
    require(re.fullmatch(r"dpl_[A-Za-z0-9]+", deployment_id), "Invalid production deployment ID")
    deployment = vercel_api("/v13/deployments/" + deployment_id, team, token)
    require(deployment.get("id") == deployment_id and deployment.get("projectId") == project_id,
            "Vercel production deployment mismatch")
    alias = project.get("lastAliasRequest") or {}
    if alias and (alias.get("jobStatus") != "succeeded" or alias.get("toDeploymentId") != deployment_id):
        return True
    base = (deployment.get("meta") or {}).get("githubCommitSha")
    if (deployment.get("readyState") != "READY" or deployment.get("target") != "production"
            or not gate.valid_sha(base)):
        return True
    if subprocess.run(["git", "cat-file", "-e", base + "^{commit}"], cwd=ROOT).returncode:
        return True
    return bool(subprocess.check_output(
        ["git", "diff", "--name-only", "--no-renames", "-z", base, sha, "--", *WEB_PATHS], cwd=ROOT
    ))


def staged_deployment_id(sha, deployment_url, team, project_id, token):
    """Only the project's unique production build URL may receive the browser check."""
    require(gate.valid_sha(sha), "Invalid web source SHA")
    require(
        re.fullmatch(r"https://[a-z0-9-]+\.vercel\.app/?", deployment_url)
        and deployment_url.rstrip("/") != "https://govbiz.vercel.app",
        "Expected one Vercel deployment URL",
    )
    url = urlsplit(deployment_url)
    deployment = vercel_api(
        "/v13/deployments/" + quote(url.netloc, safe=""), team, token
    )
    require(
        deployment.get("projectId") == project_id, "Vercel deployment project mismatch"
    )
    require(deployment.get("url") == url.netloc, "Vercel deployment URL mismatch")
    require(
        deployment.get("meta", {}).get("githubCommitSha") == sha,
        "Vercel deployment source SHA mismatch",
    )
    require(
        deployment.get("readyState") == "READY"
        and deployment.get("target") == "production",
        "Only a ready staged production deployment can be promoted",
    )
    deployment_id = deployment.get("id", "")
    require(
        re.fullmatch(r"dpl_[A-Za-z0-9]+", deployment_id), "Invalid Vercel deployment ID"
    )
    return deployment_id


def promote_web(sha, deployment_url):
    team, project_id, token = vercel_credentials()
    deployment_id = staged_deployment_id(sha, deployment_url, team, project_id, token)
    require(
        deployment_id == os.environ.get("VERIFIED_DEPLOYMENT_ID"),
        "Only the deployment verified by Playwright can be promoted",
    )
    # Vercel omits lastAliasRequest unless rollbackInfo is explicitly requested.
    project_path = "/v9/projects/" + project_id + "?rollbackInfo=true"
    project = vercel_api(project_path, team, token)
    require(
        project.get("id") == project_id and project.get("accountId") == team,
        "Vercel project does not belong to the configured team",
    )
    check(sha)  # Main or required CI may change during the Vercel reads.
    # A promotion-only rerun or a delayed runner must not reuse an old health check.
    attempt = os.environ.get("FINAL_HEALTH_ATTEMPT", "")
    checked_at = os.environ.get("FINAL_HEALTH_TIMESTAMP", "")
    require(
        bool(attempt) and attempt == os.environ.get("GITHUB_RUN_ATTEMPT")
        and re.fullmatch(r"[0-9]{1,12}", checked_at)
        and 0 <= int(time.time()) - int(checked_at) <= 300,
        "Missing or stale health check; rerun final-health-check before promotion",
    )
    vercel_api(
        f"/v10/projects/{project_id}/promote/{deployment_id}", team, token, "POST"
    )
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        project = vercel_api(project_path, team, token)
        require(
            project.get("id") == project_id and project.get("accountId") == team,
            "Vercel promotion project mismatch",
        )
        job = project.get("lastAliasRequest") or {}
        if job.get("toDeploymentId") == deployment_id:
            require(
                job.get("jobStatus") not in ("failed", "skipped"),
                "Vercel domain promotion failed",
            )
            production = project.get("targets", {}).get("production") or {}
            if (
                job.get("jobStatus") == "succeeded"
                and production.get("id") == deployment_id
            ):
                check(sha)
                return {
                    "sourceSha": sha,
                    "projectId": project_id,
                    "deploymentId": deployment_id,
                    "url": deployment_url,
                }
        time.sleep(5)
    raise ValueError("Vercel domain promotion did not complete within 180 seconds")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=("gate", "check", "publish", "web-plan", "verification-mode", "web-source", "web-candidate", "web-promote"),
    )
    parser.add_argument("--sha")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--deployment-url-file", type=Path)
    args = parser.parse_args()
    if args.command == "gate":
        select()
    elif args.command == "check":
        check(args.sha)
    elif args.command == "publish":
        require(args.plan is not None, "Preflight service selection required")
        publish(args.sha, args.output, json.loads(args.plan.read_text()))
    elif args.command == "web-plan":
        required = web_required(args.sha)
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print("web_required=" + json.dumps(required), file=output)
    elif args.command == "verification-mode":
        mode = verification_mode(os.environ["BACKEND_ACTION"], os.environ["WEB_REQUIRED"],
                                 os.environ["EKS_RELEASE_TARGET"], os.environ["GITHUB_EVENT_NAME"],
                                 os.environ["GITHUB_RUN_ATTEMPT"])
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print("verification_mode=" + mode, file=output)
    elif args.command == "web-source":
        web_source(args.sha, args.output)
    elif args.command == "web-candidate":
        require(args.deployment_url_file, "Deployment URL file is required")
        url = args.deployment_url_file.read_text().strip()
        deployment_id = staged_deployment_id(args.sha, url, *vercel_credentials())
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print("deployment_url=" + url.rstrip("/"), file=output)
            print("deployment_id=" + deployment_id, file=output)
    else:
        require(
            args.deployment_url_file and args.output,
            "Deployment URL file and output are required",
        )
        record = promote_web(args.sha, args.deployment_url_file.read_text().strip())
        args.output.write_text(json.dumps(record, indent=2) + "\n")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        # A subprocess command may contain authentication material: never dump it.
        print(
            str(error)
            if isinstance(error, ValueError)
            else "Release command failed; inspect the preceding step",
            file=sys.stderr,
        )
        sys.exit(1)
