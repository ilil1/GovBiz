"""List or preview missing notices on Sydney EKS. Only --program with --apply PLAN permits inserts."""
import argparse
import json
from pathlib import Path
import re
import secrets
import sys
import tempfile

import yaml

import bootstrap as b
import restore_mysql
import selective_restore


def recovery_pod(service, name, job, selection, approval, list_after=None):
    selective_restore.request_keys(selection, approval, list_after)
    status = job.get("status", {})
    spec = job["spec"]["template"]["spec"]
    if (service not in ("core", "catalog") or not re.fullmatch("restore-[a-f0-9]{12}", name)
            or job["metadata"]["name"] != name or job["metadata"]["namespace"] != b.MSA
            or status.get("succeeded") != 1 or status.get("failed") or status.get("active")
            or spec["serviceAccountName"] != "mysql-restore"):
        raise ValueError("Expected a completed restore_mysql.py Job")
    restore, = spec["containers"]
    env = {e["name"]: e for e in restore["env"]}
    stop = env["STOP_AFTER"]["value"]
    password = {"secretKeyRef": {"name": name, "key": "MYSQL_ROOT_PASSWORD"}}
    if (restore["name"] != "restore" or env["SCHEMA"]["value"] != "govbiz_" + service
            or env["MYSQL_HOST"]["value"] != name or env["MYSQL_ROOT_PASSWORD"]["valueFrom"] != password
            or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}:[1-9][0-9]*", stop)):
        raise ValueError("Restore instance, service or GTID mismatch")

    # Use the trusted local archive image and security settings, never a command from the Job.
    cron = yaml.safe_load((b.ROOT / "infrastructure/gitops/reliability/base/cronjob.yaml").read_text())
    template = cron["spec"]["jobTemplate"]["spec"]["template"]
    archive = template["spec"]
    shell, = archive["initContainers"]
    worker = Path(selective_restore.__file__).read_text()
    host = service + "-mysql"
    shell["name"] = "recover-programs"
    shell.pop("volumeMounts")
    shell["args"] = ["cat >/tmp/selective_restore.py <<'PY'\n" + worker + "\nPY\n"
                     "printf '%s\\n' \"$MYSQL_ROOT_PASSWORD\" | mysqlsh --mysql --ssl-mode=REQUIRED "
                     "-uroot -h \"$MYSQL_HOST\" --passwords-from-stdin --py -f /tmp/selective_restore.py"]
    shell["env"] = [
        {"name": "HOME", "value": "/tmp"},
        {"name": "MYSQL_HOST", "value": name},
        {"name": "MYSQL_ROOT_PASSWORD", "valueFrom": password},
        {"name": "TARGET_HOST", "value": host},
        {"name": "MYSQL_PASSWORD", "valueFrom": {"secretKeyRef": {
            "name": host + "-runtime", "key": "MYSQL_PASSWORD"}}},
        {"name": "SCHEMA", "value": "govbiz_" + service},
        {"name": "STOP_AFTER", "value": stop},
    ]
    if list_after is not None:
        shell["env"].append({"name": "LIST_AFTER_ID", "value": str(list_after)})
    else:
        # Kubernetes expands $(VAR) in environment values. Keep identifiers literal.
        shell["env"].extend([
            {"name": "PROGRAM_KEYS", "value": json.dumps(selection, ensure_ascii=False).replace("$", r"\u0024")},
            {"name": "APPLY_PLAN", "value": approval or ""},
        ])
    return {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": "recover-programs-" + secrets.token_hex(6), "namespace": b.MSA},
            "spec": {"restartPolicy": "Never", "activeDeadlineSeconds": 300,
                     "automountServiceAccountToken": False, "securityContext": archive["securityContext"],
                     "containers": [shell]}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("account")
    parser.add_argument("service", choices=("core", "catalog"))
    parser.add_argument("restore", help="Completed restore-xxxxxxxxxxxx Job")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list-candidates", nargs="?", type=int, const=0, metavar="AFTER_ID",
                      help="Compare read-only. Use the printed cursor for the next page.")
    mode.add_argument("--program", action="append", metavar="SOURCE_CODE:ID",
                      help="Preview an explicit selection. Repeat for up to 100 notices.")
    parser.add_argument("--apply", metavar="PLAN", help="Reviewed preview digest for this exact selection")
    args = parser.parse_args()
    if not re.fullmatch("restore-[a-f0-9]{12}", args.restore):
        parser.error("Invalid restore Job name")
    try:
        selective_restore.request_keys(args.program, args.apply, args.list_candidates)
    except ValueError as exc:
        parser.error(str(exc))
    with tempfile.TemporaryDirectory() as tmp:
        restore_mysql.configure_cluster(args.account, tmp)
        job = json.loads(b.kube("-n", b.MSA, "get", "job/" + args.restore, "-o", "json"))
        pod = recovery_pod(args.service, args.restore, job, args.program, args.apply, args.list_candidates)
        resource = "pod/" + pod["metadata"]["name"]
        b.kube("create", "-f", "-", data=json.dumps(pod))
        print(resource, flush=True)
        try:
            def finished():
                return b.kube("-n", b.MSA, "get", resource, "-o", "jsonpath={.status.phase}") in ("Succeeded", "Failed")

            b.wait_for(finished, "Check " + resource, timeout=360)
            logs = b.kube("-n", b.MSA, "logs", resource)
            if args.list_candidates is not None:
                count = sum(line.startswith("CANDIDATE ") for line in logs.split("\n"))
                expected = f"CANDIDATES {count} govbiz_{args.service}"
            elif args.apply:
                expected = f"RESTORED {len(args.program)} govbiz_{args.service} {args.apply}"
            else:
                expected = r"PLAN [0-9a-f]{64}"
            if (b.kube("-n", b.MSA, "get", resource, "-o", "jsonpath={.status.phase}") != "Succeeded"
                    or not re.search("^" + expected + "$", logs, re.MULTILINE)):
                if args.list_candidates is not None:
                    for line in logs.split("\n"):
                        if not line.startswith(("CANDIDATE ", "CANDIDATES ", "PLAN ", "RESTORED ")):
                            print(line, file=sys.stderr)
                    raise RuntimeError("Candidate listing not confirmed. Discard partial results and retry.")
                print(logs)
                raise RuntimeError("Recovery not confirmed. Inspect current rows before retrying.")
            print(logs)
        finally:
            b.kube("-n", b.MSA, "delete", resource, "--wait=false")


if __name__ == "__main__":
    main()
