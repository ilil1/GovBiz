"""Verify published images for local startup and plan manual Argo CD sync."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

import yaml

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from infrastructure.gitops.scripts.release.chart_paths import publication_file
from infrastructure.gitops.scripts.release.overlays import patches
from infrastructure.gitops.scripts.release.publication_inputs import (
    PREFIX,
    SERVICES,
    argo_resources,
    digest,
    encoded,
    git_bytes,
    release_files,
)
from gate import (
    WORKFLOWS,
    api,
    blocked_reason,
    ci_blocked_reason,
    upstream_merged,
    valid_sha,
)
from repository import from_origin
from infrastructure.gitops.scripts.release.sync_images import api as release_api
from infrastructure.gitops.scripts.release.sync_images import checked_receipts, select_release


def head(fork, branch, get=api):
    sha = get(f"repos/{fork.repository}/git/ref/heads/{quote(branch, safe='')}")[
        "object"
    ]["sha"]
    if not valid_sha(sha):
        raise ValueError("Invalid remote branch revision")
    return sha


def ensure_revision(root, revision):
    if not valid_sha(revision):
        raise ValueError("Invalid revision")
    exists = subprocess.run(
        ["git", "-C", str(root), "cat-file", "-e", revision + "^{commit}"],
        capture_output=True,
        check=False,
        timeout=30,
    )
    if exists.returncode:
        git_bytes(root, "fetch", "--no-tags", "origin", revision)


def source_checks(fork, sha, get=api, *, pinned=False):
    current = head(fork, fork.branch, get)
    if current != sha:
        if not pinned:
            raise ValueError("Source advanced: generate a new candidate")
        # An explicitly selected publication may remain on a tested main ancestor.
        # Do not infer ancestry from an empty or truncated file comparison.
        comparison = get(f"repos/{fork.repository}/compare/{current}...{sha}")
        if not (
            valid_sha(sha)
            and comparison.get("status") == "behind"
            and comparison.get("base_commit", {}).get("sha") == current
            and comparison.get("merge_base_commit", {}).get("sha") == sha
            and type(comparison.get("ahead_by")) is int
            and comparison["ahead_by"] == 0
            and type(comparison.get("behind_by")) is int
            and comparison["behind_by"] > 0
            and comparison.get("total_commits") == 0
            and comparison.get("commits") == []
            and comparison.get("files") == []
        ):
            raise ValueError("Pinned publication is not an ancestor of the fork branch")
    checks = []
    if pinned:
        reason = (
            ci_blocked_reason(sha, fork, get, evidence=checks)
            if upstream_merged(sha, fork, get, ancestor_only=True)
            else "upstream_not_merged"
        )
    else:
        reason = blocked_reason(sha, fork, get, evidence=checks)
    if reason:
        raise ValueError("Deployment source blocked: " + reason)
    return checks


def commit_tree(root, files, base=None):
    """Use a temporary index: preserve the user's checkout, index and branch."""
    with tempfile.TemporaryDirectory(prefix="govbiz-deployment-index-") as directory:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(directory) / "index")}

        def git(*args, data=None):
            return (
                subprocess.check_output(
                    ["git", "-C", str(root), *args], input=data, env=env, timeout=60
                )
                .decode()
                .strip()
            )

        git("read-tree", "--empty")
        for path, payload in sorted(files.items()):
            blob = git("hash-object", "-w", "--stdin", data=payload)
            git("update-index", "--add", "--cacheinfo", "100644", blob, path)
        tree = git("write-tree")
        return git(
            "-c",
            "user.name=github-actions[bot]",
            "-c",
            "user.email=41898282+github-actions[bot]@users.noreply.github.com",
            "-c",
            "commit.gpgsign=false",
            "commit-tree",
            tree,
            *(["-p", base] if base else []),
            data="검증된 배포 설정 발행\n".encode(),
        )


def publication_blocker(fork, get=release_api):
    """Explain a missing publication from current source checks; never authorize it."""
    unknown = {
        "status": "UNKNOWN",
        "stage": "unknown",
        "reason": "diagnostic_unavailable",
        "advisoryOnly": True,
    }
    try:
        sha = head(fork, fork.branch, get)
        reason = blocked_reason(sha, fork, get)
        if head(fork, fork.branch, get) != sha or reason == "source_not_current":
            return {**unknown, "stage": "source", "reason": "source_changed"}
        details = {}
        if reason is None:
            stage, code = "publication", "verified_publication_missing"
        elif reason == "upstream_not_merged":
            stage, code = "upstream", "upstream_not_merged"
        else:
            code, separator, workflow = reason.partition(":")
            if (
                separator != ":"
                or workflow not in WORKFLOWS
                or code
                not in {
                    "ci_run_missing",
                    "ci_run_not_successful_or_untrusted",
                    "ci_jobs_not_successful_or_incomplete",
                    "ci_run_changed",
                }
            ):
                return unknown
            stage = "required_ci"
            details["workflow"] = workflow
        return {
            "status": "BLOCKED",
            "stage": stage,
            "reason": code,
            "observedSourceSha": sha,
            "advisoryOnly": True,
            **details,
        }
    except Exception:  # noqa: BLE001 - diagnostics must not expose API/subprocess data
        return unknown


def verified_release(
    root,
    fork,
    helm="helm",
    get=release_api,
    *,
    verify_public_manifests=False,
    run_id=None,
):
    """Resolve a tested publication without branches, PRs or checkout writes."""
    fork.require_personal_publish()
    selection = (run_id,) if run_id is not None else ()
    source_options = {"pinned": True} if selection else {}
    release = select_release(fork, get, *selection)
    if release is None:
        raise ValueError(
            "No complete verified publication; wait for source CI and image publication"
        )
    run, artifacts = release
    if type(run.get("run_attempt")) is not int or run["run_attempt"] <= 0:
        raise ValueError("Publisher attempt is missing or invalid")
    sha = run["head_sha"]
    checks = source_checks(fork, sha, get, **source_options)
    receipts = checked_receipts(sha, release, fork, get)
    ensure_revision(root, sha)
    files = release_files(root, fork, sha, run["id"], receipts)
    record = json.loads(publication_file(files, "release.json"))
    if verify_public_manifests:
        if record.get("visibility") != "public":
            raise ValueError(
                "Public receipts are required for anonymous manifest verification"
            )
        from infrastructure.gitops.scripts.local.fork_cluster import verify_pull_rights

        verify_pull_rights(None, None, record)
    # Recheck after registry access as well: new runs/receipts/CI must not inherit
    # the earlier verification even when the old registry digests still exist.
    confirmed = select_release(fork, get, *selection)
    if (
        confirmed is None
        or any(
            confirmed[0].get(key) != run.get(key)
            for key in (
                "id",
                "run_attempt",
                "head_sha",
                "head_branch",
                "event",
                "path",
                "status",
                "conclusion",
            )
        )
        or sorted((a["name"], a["id"], a["digest"]) for a in confirmed[1])
        != sorted((a["name"], a["id"], a["digest"]) for a in artifacts)
    ):
        raise ValueError("Publisher or image receipts changed during validation; retry")
    if source_checks(fork, sha, get, **source_options) != checks:
        raise ValueError("Required CI evidence changed during validation; retry")
    return record, files, sha


def gitops_plan(fork, record, files, sha):
    """Describe manual Argo inputs from an already verified public publication."""
    if (
        not valid_sha(sha)
        or record.get("verifiedRevision") != sha
        or record.get("repository") != fork.repository
        or record.get("branch") != fork.branch
        or record.get("visibility") != "public"
    ):
        raise ValueError("GitOps plan requires the matching public publication")
    resources = argo_resources(fork, sha)
    rendered_hashes = {}
    for service, application in zip(SERVICES, resources[1:], strict=True):
        values = yaml.safe_load(publication_file(files, service + ".yaml"))
        if values["image"]["repository"] + "@" + values["image"]["digest"] != record[
            "images"
        ][service] or values.get("imagePullSecrets"):
            raise ValueError("GitOps values differ from the public image receipt")
        source = application["spec"]["source"]
        source["kustomize"] = {"patches": patches(json.loads(files[f"infrastructure/gitops/rendered/{service}.json"]))}
        rendered_hashes[service] = digest(files[PREFIX + f"rendered/{service}.json"])
    return {
        "status": "PLANNED",
        "resources": resources,
        "resourcesSha256": digest(encoded(resources)),
        "renderedSha256": rendered_hashes,
        "automaticSyncEnabled": False,
        "existingRuntimeVerified": False,
        "deploymentAuthorized": False,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Verify public images or plan pinned Argo inputs; never apply to a cluster."
    )
    parser.add_argument(
        "action", choices=("verify-public", "plan-gitops", "review-published-runtime")
    )
    parser.add_argument("--branch", help="Origin's default branch when omitted")
    parser.add_argument("--helm", default="helm", help="Pinned Helm executable")
    parser.add_argument(
        "--state-dir",
        type=Path,
        help="Owned local state for plan-gitops or review-published-runtime",
    )
    parser.add_argument(
        "--review-preservation",
        action="store_true",
        help="With --state-dir, render existing environment/sync settings temporarily; never apply or export values",
    )
    args = parser.parse_args()
    published_review = args.action == "review-published-runtime"
    if args.state_dir is not None and args.action == "verify-public":
        parser.error("--state-dir is not supported by verify-public")
    if published_review and args.state_dir is None:
        parser.error("review-published-runtime requires --state-dir")
    if args.review_preservation and (
        args.state_dir is None or args.action != "plan-gitops"
    ):
        parser.error("--review-preservation requires plan-gitops --state-dir")
    report = {
        "schema": {
            "verify-public": "msa-publication-check-v1",
            "plan-gitops": "msa-gitops-plan-v1",
            "review-published-runtime": "msa-published-runtime-review-v1",
        }[args.action],
        "status": "BLOCKED",
        "clusterVerified": False,
        "layersDownloaded": False,
    }
    fork = None
    try:
        root = Path(__file__).resolve().parents[4]
        fork = from_origin(root, branch=args.branch).require_personal_publish()
        report.update(repository=fork.repository, branch=fork.branch)
        if published_review:
            report.update(
                referenceScope="verified_publication",
                publishedReferenceVerified=False,
                deploymentAuthorized=False,
            )
            publication = verified_release(
                root, fork, args.helm, verify_public_manifests=True
            )
            record, files, sha = publication
        if args.state_dir is not None:
            from infrastructure.gitops.scripts.argocd.gitops_runtime import SCOPE, preflight

            report["runtimePreflight"] = {
                "status": "UNKNOWN",
                "scope": SCOPE,
            }
            options = {"review_preservation": True} if args.review_preservation else {}
            if published_review:
                options = {"review_preservation": True, "published_files": files}
            observed = preflight(args.state_dir, fork, args.helm, **options)
            if published_review:
                if (
                    verified_release(
                        root, fork, args.helm, verify_public_manifests=True
                    )
                    != publication
                ):
                    raise ValueError(
                        "Publisher or image receipts changed during runtime review"
                    )
                report.update(
                    sourceSha=sha,
                    publisherRunId=record["runId"],
                    publishedReferenceVerified=True,
                )
            report["runtimePreflight"] = observed
            if report["runtimePreflight"]["status"] != "NO_LOCAL_OVERRIDES":
                raise ValueError("Local runtime requires an explicit transition")
        if not published_review:
            record, files, sha = verified_release(
                root, fork, args.helm, verify_public_manifests=True
            )
        plan = {}
        if args.action == "plan-gitops":
            plan = gitops_plan(fork, record, files, sha)
        elif published_review:
            plan = {"status": "REVIEWED", "existingRuntimeVerified": False}
        report.update(
            status="PASS",
            sourceSha=sha,
            publisherRunId=record["runId"],
            visibility=record["visibility"],
            images=record["images"],
            receiptsVerified=True,
            kustomizePolicyVerified=True,
            registryManifestsVerified=True,
        )
        report.update(plan)
    except Exception as error:  # noqa: BLE001 - do not print registry bearer or subprocess details
        reasons = {
            "Local runtime requires an explicit transition": "runtime_transition_required",
            "No complete verified publication": "publication_not_available",
            "Source advanced": "source_not_current",
            "Deployment source blocked": "required_source_checks_not_verified",
            "Public receipts are required": "public_receipts_required",
            "Publisher or image receipts changed": "publication_changed",
            "Required CI evidence changed": "ci_evidence_changed",
        }
        reason = next(
            (code for prefix, code in reasons.items() if str(error).startswith(prefix)),
            "verification_failed",
        )
        report.update(reason=reason, errorType=type(error).__name__)
        if fork is not None and reason in {
            "publication_not_available",
            "source_not_current",
            "required_source_checks_not_verified",
        }:
            report["publicationBlocker"] = publication_blocker(fork)
        print(json.dumps(report, sort_keys=True))
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
