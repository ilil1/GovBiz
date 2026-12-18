"""Fail closed on portfolio bootstrap image and environment checks."""
import argparse
import json
import re
import subprocess

import yaml
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from infrastructure.gitops.scripts.release.chart_paths import service_chart_dir

from infrastructure.gitops.scripts.validation.check_msa import ROOT, SERVICES, NAMESPACE, policy_errors


def free_runtime_errors(service, values):
    """The shared bootstrap does not authorize paid APIs or external side effects.

    Check these invariants independently of the template so editing both a
    template and its copied fork values cannot accidentally enable paid calls.
    """
    env = values.get("env", {})
    problems = []
    disabled = []
    if service == "ai-service" and env.get("OPENAI_BASE_URL") != "http://disabled-openai.invalid/v1":
        problems.append(service + ": paid OpenAI endpoint is not allowed in the shared local bootstrap")
    if service in {"core-service", "catalog-service"}:
        disabled += [source + "_SYNC_ENABLED" for source in ("BIZINFO", "KSTARTUP", "MSIT", "CNTRADE_NOTICE")]
        disabled += ["SUPPORT_PROGRAM_INDEX_ENABLED"]
    if service == "ops-service" and (
        env.get("LLMOPS_LIVE_ENABLED", "false") != "false"
        or env.get("LLMOPS_LIVE_FORCE_DISABLED") != "true"
    ):
        problems.append(service + ": paid evaluation must stay disabled in the shared bootstrap")
    if service == "core-service":
        disabled += ["ACCOUNT_DEV_LOGIN_ENABLED", "ACCOUNT_PASSWORD_RESET_MAIL_ENABLED", "APPLICATION_FORM_ANALYSIS_ENABLED",
                     "DAILY_REPORT_ENABLED", "DAILY_REPORT_MAIL_ENABLED", "ASSISTANT_AGENT_ENABLED"]
        disabled += [name for name in env if name.endswith("_QUEUE_ENABLED")]
    if any(env.get(name) != "false" for name in disabled):
        problems.append(service + ": external collection, privileged dev login, mail, queues and paid jobs must stay disabled")
    if any(name.startswith("SMTP_") for name in env):
        problems.append(service + ": SMTP is not configured by the shared local bootstrap")
    return problems


def errors(root=ROOT, helm="helm"):
    problems = []
    record = json.loads((root / "bootstrap/environments/portfolio/release.json").read_text())
    for service in SERVICES:
        path = root / f"bootstrap/environments/portfolio/{service}.yaml"
        values = yaml.safe_load(path.read_text())
        problems.extend(free_runtime_errors(service, values))
        image = values["image"]
        if (values["localMode"] is not False or values["serviceName"] != service
                or image["repository"] != "ghcr.io/govbiz-team/govbiz-" + service
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", image["digest"])
                or image.get("tag") or image["pullPolicy"] != "IfNotPresent"
                or values["imagePullSecrets"] != [{"name": "ghcr-pull"}]
                or record["images"][service] != image["repository"] + "@" + image["digest"]):
            problems.append(service + ": unverified registry/digest/pull credential reference")
        result = subprocess.check_output([helm, "template", service, str(service_chart_dir(root, service)),
                                         "-n", NAMESPACE, "-f", str(path)], text=True, timeout=30)
        problems.extend(policy_errors(service, list(yaml.safe_load_all(result))))
    return problems


def fork_errors(fork, root=ROOT, helm="helm"):
    """Check personal release identities and the safe local-runtime Helm contract.

    The checked-in historical portfolio is a settings template only: its image
    digests are never accepted for another account's bootstrap.
    """
    from infrastructure.gitops.scripts.release.sync_images import validate_record

    directory = root / "bootstrap/environments/fork"
    record_path = directory / "release.json"
    if not record_path.is_file():
        return ["No verified personal release exists. Enable image CI in your fork, wait for promotion, then pull the resulting commit."]
    problems = []
    try:
        record = json.loads(record_path.read_text())
        validate_record(record, fork)
        for service in SERVICES:
            path = directory / (service + ".yaml")
            values = yaml.safe_load(path.read_text())
            problems.extend(free_runtime_errors(service, values))
            expected = yaml.safe_load((root / f"bootstrap/environments/portfolio/{service}.yaml").read_text())
            reference = record["images"][service]
            repository, digest = reference.split("@")
            expected["image"] = {"repository": repository, "digest": digest, "tag": "", "pullPolicy": "IfNotPresent"}
            expected["imagePullSecrets"] = [] if record.get("visibility", "private") == "public" else [{"name": "ghcr-pull"}]
            if values != expected:
                problems.append(service + ": personal values differ from the safe local-runtime contract or verified digest")
                continue
            rendered = subprocess.check_output([helm, "template", service, str(service_chart_dir(root, service)),
                                                "-n", NAMESPACE, "-f", str(path)], text=True, timeout=30)
            problems.extend(policy_errors(service, list(yaml.safe_load_all(rendered))))
    except (ValueError, KeyError, TypeError, FileNotFoundError) as error:
        problems.append("Invalid personal release: " + str(error))
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--helm", default="helm")
    args = parser.parse_args()
    problems = errors(helm=args.helm)
    if problems:
        raise SystemExit("\n".join(problems))
    print("PASS: bootstrap image digests and isolated service settings")
    print("Personal release verification uses fork_cluster.py separately.")


if __name__ == "__main__":
    main()
