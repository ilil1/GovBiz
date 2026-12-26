"""Preview individual notices or one selected deletion on Sydney EKS. Only --apply PLAN permits inserts."""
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


def selected_deletion(job):
    restore, = job["spec"]["template"]["spec"]["containers"]
    env = {item["name"]: item.get("value") for item in restore["env"]}
    if not env.get("SELECTED_DELETION"):
        raise ValueError("일괄 복구에는 --select-deletion으로 복원한 Job이 필요합니다.")
    record = json.loads(env["SELECTED_DELETION"])
    restore_mysql.validate_deletion(record)
    if record["previous"] != env["STOP_AFTER"] or not record.get("keys_sha256"):
        raise ValueError("복원 시점과 삭제 공고를 확인할 수 없습니다. 개별 공고를 선택하세요.")
    return record


def recovery_pod(service, name, job, selection, approval, list_after=None, transaction=False):
    selective_restore.request_keys(selection, approval, list_after, transaction)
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
            or not re.fullmatch(restore_mysql.GTID, stop)):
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
    elif transaction:
        shell["env"].extend([
            {"name": "SELECTED_DELETION", "value": json.dumps(selected_deletion(job))},
            {"name": "APPLY_PLAN", "value": approval or ""},
        ])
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


def confirm_batch(logs, deletion, schema, approval):
    lines = logs.split("\n")
    header = f"BATCH {deletion['gtid']} total={deletion['rows']}"
    summaries = [line for line in lines if line.startswith("BATCH ")]
    results = [line for line in lines if line.startswith(("PLAN ", "NO_CHANGES ", "RESTORED "))]
    pattern = re.escape(header) + r" missing=(\d+) existing=(\d+)"
    summary = re.fullmatch(pattern, summaries[0]) if len(summaries) == 1 else None
    if not summary or len(results) != 1:
        raise RuntimeError("삭제 트랜잭션과 일치하는 복구 결과를 확인할 수 없습니다.")
    missing, existing = map(int, summary.groups())
    if missing + existing != deletion["rows"]:
        raise RuntimeError("삭제 건수와 복구 대상 건수가 다릅니다.")
    if approval:
        confirmed = missing and results[0] == f"RESTORED {missing} {schema} {approval}"
    else:
        expected = r"PLAN [0-9a-f]{64}" if missing else "NO_CHANGES " + schema
        confirmed = (sum(line.startswith("Missing ") for line in lines) == missing
                     and sum(line.startswith("Existing ") for line in lines) == existing
                     and re.fullmatch(expected, results[0]))
    if not confirmed:
        raise RuntimeError("일괄 복구 결과가 불완전합니다. 운영 DB를 확인한 뒤 다시 조회하세요.")
    print(logs)
    print(f"선택한 삭제 {deletion['rows']}건 중 운영 DB에 이미 있는 {existing}건은 제외했습니다.")
    if approval:
        print(f"승인한 공고 {missing}건을 복구했습니다.")
    elif missing:
        print(f"복구 대상 {missing}건을 검토한 뒤 같은 명령에 --apply <PLAN 값>을 추가해 승인하세요.")
    else:
        print("복구할 공고가 없습니다.")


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
    mode.add_argument("--transaction", action="store_true",
                      help="Preview all missing notices from the restore Job's selected deletion only.")
    parser.add_argument("--apply", metavar="PLAN", help="Reviewed preview digest for this exact selection")
    args = parser.parse_args()
    if not re.fullmatch("restore-[a-f0-9]{12}", args.restore):
        parser.error("Invalid restore Job name")
    try:
        selective_restore.request_keys(args.program, args.apply, args.list_candidates, args.transaction)
    except ValueError as exc:
        parser.error(str(exc))
    with tempfile.TemporaryDirectory() as tmp:
        restore_mysql.configure_cluster(args.account, tmp)
        job = json.loads(b.kube("-n", b.MSA, "get", "job/" + args.restore, "-o", "json"))
        pod = recovery_pod(args.service, args.restore, job, args.program, args.apply, args.list_candidates, args.transaction)
        resource = "pod/" + pod["metadata"]["name"]
        b.kube("create", "-f", "-", data=json.dumps(pod))
        print(resource, flush=True)
        try:
            def finished():
                return b.kube("-n", b.MSA, "get", resource, "-o", "jsonpath={.status.phase}") in ("Succeeded", "Failed")

            b.wait_for(finished, "Check " + resource, timeout=360)
            logs = b.kube("-n", b.MSA, "logs", resource)
            succeeded = b.kube("-n", b.MSA, "get", resource, "-o", "jsonpath={.status.phase}") == "Succeeded"
            if args.transaction:
                if not succeeded:
                    for line in logs.split("\n"):
                        if not line.startswith(("PLAN ", "RESTORED ")):
                            print(line, file=sys.stderr)
                    raise RuntimeError("일괄 복구 검증 실패. 운영 DB 상태를 확인한 뒤 다시 조회하세요.")
                confirm_batch(logs, selected_deletion(job), "govbiz_" + args.service, args.apply)
                return
            if args.list_candidates is not None:
                count = sum(line.startswith("CANDIDATE ") for line in logs.split("\n"))
                expected = f"CANDIDATES {count} govbiz_{args.service}"
            elif args.apply:
                expected = f"RESTORED {len(args.program)} govbiz_{args.service} {args.apply}"
            else:
                expected = r"PLAN [0-9a-f]{64}"
            if not succeeded or not re.search("^" + expected + "$", logs, re.MULTILINE):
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
