"""Record publication facts without granting deployment approval."""

import argparse
import json
import os
from pathlib import Path

from gate import valid_sha
from repository import SERVICES, from_ci

# Informational artifacts are never receipts or authorization evidence.
PUBLICATION_REPORTS = {"msa-publication-result", "msa-package-preflight"} | {
    "msa-publication-" + s for s in (*SERVICES, "web")
}


def write_report(path, report):
    report = {**report, "schema": "msa-release-outcome-v1"}
    for field, key in (
        ("runId", "GITHUB_RUN_ID"),
        ("runAttempt", "GITHUB_RUN_ATTEMPT"),
    ):
        if os.environ.get(key):
            report.setdefault(field, int(os.environ[key]))
    payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    path.write_text(payload, encoding="utf-8")
    print(payload, end="")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            summary.write("### Release outcome\n\n```json\n" + payload + "```\n\n")
            summary.write(
                "This record does not confirm Argo CD sync or cluster readiness.\n"
            )
    return report


def workflow_report(stage, needs, event, env):
    if stage != "publication":
        raise ValueError("Only publication reports are supported")
    fork = from_ci(env)
    trigger = (
        event.get("workflow_run", {}).get("head_sha")
        if env.get("GITHUB_EVENT_NAME") == "workflow_run"
        else env.get("GITHUB_SHA")
    )
    job = needs.get("gate", {})
    outputs = job.get("outputs", {})
    source = outputs.get("source_sha")
    report = {
        "stage": stage,
        "repository": fork.repository,
        "branch": fork.branch,
        "runId": int(env["GITHUB_RUN_ID"]),
        "runAttempt": int(env["GITHUB_RUN_ATTEMPT"]),
        "triggerSha": trigger if valid_sha(trigger) else None,
        "sourceSha": source if valid_sha(source) else None,
        "clusterVerified": False,
    }
    metadata = event.get("repository", {})
    personal = (
        metadata.get("full_name") == fork.repository
        and metadata.get("fork") is True
        and metadata.get("owner", {}).get("type") == "User"
        and fork.owner.lower() != "sknetworks-family-aicamp"
    )
    enabled = env.get("MSA_RELEASE_ENABLED") == "true"
    result = job.get("result", "unknown")
    if not personal:
        reason = "not_personal_fork"
    elif not enabled:
        reason = "disabled"
    else:
        reason = outputs.get("reason") or "job_" + result
    published = needs.get("publish", {}).get("result", "unknown")
    preflight = needs.get("package-preflight")
    preflight_result = (
        preflight.get("result", "unknown")
        if preflight is not None
        else "not_recorded"
    )
    # Historical runs had no separate preflight job; current workflow always
    # supplies this dependency. A present but failed/missing result blocks.
    packages_ready = preflight is None or preflight_result == "success"
    ready = (
        result == "success" and outputs.get("ready") == "true" and valid_sha(source)
    )
    verified = bool(
        personal and enabled and ready and packages_ready and published == "success"
    )
    state = "blocked"
    if verified:
        state, reason = "verified", "verified_receipts"
    elif personal and enabled and not packages_ready:
        state = (
            preflight_result
            if preflight_result in {"failure", "cancelled", "unknown"}
            else "blocked"
        )
        reason = "package_preflight_" + preflight_result
    elif published in {"failure", "cancelled", "unknown"}:
        state = published
        if ready:
            reason = "publication_" + published
    elif published == "success" and personal and enabled:
        state, reason = "unverified", "missing_gate_evidence"
    report.update(
        gateResult=result,
        packagePreflightResult=preflight_result,
        publicationResult=published,
        imagesVerified=verified,
        state=state,
        reason=reason,
    )
    # Matrix failures may occur after some pushes; upload/reuse facts live in
    # each service report and must not be inferred from the aggregate result.
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("publication",), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    event = json.loads(
        Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8")
    )
    report = workflow_report(
        args.stage, json.loads(os.environ["RELEASE_NEEDS"]), event, os.environ
    )
    write_report(args.output, report)


if __name__ == "__main__":
    main()
