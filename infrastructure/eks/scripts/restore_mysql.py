"""List notice deletions or restore an isolated MySQL instance on Sydney EKS."""
import argparse
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import secrets
import tempfile

import bootstrap as b

GTID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}:[1-9][0-9]*"
KST = timezone(timedelta(hours=9))


def configure_cluster(account, tmp):
    if b.gitops.release.aws("sts", "get-caller-identity")["Account"] != account:
        raise ValueError("Wrong AWS account")
    os.environ["KUBECONFIG"] = str(Path(tmp) / "config")
    b.command("aws", "eks", "update-kubeconfig", "--name", "govbiz-eks", "--region", "ap-southeast-2",
              "--kubeconfig", os.environ["KUBECONFIG"])


def check_source(account, service, day, scan):
    if (not re.fullmatch(r"[0-9]{12}", account) or date.fromisoformat(day).isoformat() != day
            or service not in ("core", "catalog", "ops") or (scan and service == "ops")):
        raise ValueError("Expected a valid account, UTC archive date and supported service")


def download_pod(account, service, day, archive, scan=False):
    check_source(account, service, day, scan)
    cron, = [obj for obj in archive if obj["kind"] == "CronJob"
             and obj["metadata"]["name"] == service + "-mysql-archive"]
    pod = deepcopy(cron["spec"]["jobTemplate"]["spec"]["template"]["spec"])
    pod["serviceAccountName"] = "mysql-restore"
    scripts, = [volume for volume in pod["volumes"] if volume["name"] == "scripts" and "configMap" in volume]
    pod["volumes"] = [{"name": "archive", "emptyDir": {"sizeLimit": "50Gi"}}, scripts]
    download, = pod["containers"]
    load, = pod["initContainers"]
    download["name"] = "download"
    download["env"] = [e for e in download["env"] if e["name"] != "SERVICE"]
    download["env"].append({"name": "DEST", "value": f"s3://govbiz-eks-mysql-{account}-ap-southeast-2/mysql/{service}"})
    filters = (" --exclude '*' --include 'logs/*' --include 'uploaded' "
               "--include 'full/@.json' --include 'full/@.done.json'") if scan else ""
    download["args"] = [f'aws s3 sync "$DEST/{day}" /archive/{day}{filters} --only-show-errors\ntest -s /archive/{day}/uploaded']
    pod.update(initContainers=[download], containers=[load])
    return pod


def read_deletions(logs, service, day):
    lines = logs.splitlines()
    if not lines or lines[-1] != f"DELETIONS {len(lines) - 1} govbiz_{service} {day}":
        raise ValueError("Incomplete deletion scan. Discard partial results and retry.")
    result = []
    for line in lines[:-1]:
        if not line.startswith("DELETION "):
            raise ValueError("Unexpected scan output")
        row = json.loads(line.removeprefix("DELETION "))
        validate_deletion(row)
        result.append(row)
    return result


def validate_deletion(row):
    fields = {"previous", "gtid", "rows", "committed_us"}
    if not isinstance(row, dict) or set(row) not in (fields, fields | {"keys_sha256"}):
        raise ValueError("Unexpected deletion metadata")
    if "keys_sha256" in row and (not isinstance(row["keys_sha256"], str)
                                 or not re.fullmatch("[0-9a-f]{64}", row["keys_sha256"])):
        raise ValueError("Invalid deletion identity digest")
    if (not isinstance(row["previous"], str) or not re.fullmatch(GTID, row["previous"])
            or type(row["rows"]) is not int or row["rows"] <= 0
            or type(row["committed_us"]) is not int or row["committed_us"] <= 0):
        raise ValueError("Invalid deletion record")
    source, number = row["previous"].split(":")
    if row["gtid"] != f"{source}:{int(number) + 1}":
        raise ValueError("Non-contiguous recovery boundary")


def scan_deletions(account, service, day, archive):
    pod = download_pod(account, service, day, archive, scan=True)
    scan, = pod["containers"]
    scan.update(name="scan", command=["python3", "/scripts/deletions.py"], args=[],
                env=[{"name": "SCHEMA", "value": "govbiz_" + service}, {"name": "ARCHIVE_DATE", "value": day}])
    name = "scan-deletions-" + secrets.token_hex(6)
    manifest = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "namespace": b.MSA},
                "spec": {**pod, "activeDeadlineSeconds": 3600}}
    resource = "pod/" + name
    b.kube("create", "-f", "-", data=json.dumps(manifest))
    try:
        print(f"S3 mysql/{service}/{day} (UTC) 백업에서 공고 삭제 기록을 조회합니다. {resource}", flush=True)

        def finished():
            phase = b.kube("-n", b.MSA, "get", resource, "-o", "jsonpath={.status.phase}")
            if phase == "Failed":
                raise RuntimeError("삭제 기록을 조회할 수 없습니다. 백업 날짜와 S3 업로드, 로그 연속성을 확인하세요.")
            return phase == "Succeeded"

        b.wait_for(finished, "Check " + resource, timeout=3660)
        return read_deletions(b.kube("-n", b.MSA, "logs", resource, "-c", "scan"), service, day)
    finally:
        b.kube("-n", b.MSA, "delete", resource, "--wait=false")


def choose_deletion(rows, interactive):
    print("번호  삭제 커밋 시각 (한국 시간)       공고 삭제 건수")
    for number, row in enumerate(rows, 1):
        seconds, micros = divmod(row["committed_us"], 1_000_000)
        stamp = datetime.fromtimestamp(seconds, KST)
        print(f"{number:4}  {stamp:%Y-%m-%d %H:%M:%S}.{micros:06}  {row['rows']}건")
    if not rows:
        print("해당 백업의 로그에서 공고 삭제 기록을 찾지 못했습니다.")
    if not rows or not interactive:
        return None
    selected = input("삭제 직전 상태를 별도 DB에 복원할 번호를 입력하세요 (Enter로 취소) ").strip()
    if not selected:
        return None
    if not selected.isdecimal() or not 1 <= int(selected) <= len(rows):
        raise ValueError("현재 목록에 있는 번호를 입력하세요. 복원을 시작하지 않았습니다.")
    return rows[int(selected) - 1]


def resources(account, service, day, stop, name, archive, deletion=None):
    if not re.fullmatch("restore-[a-f0-9]{12}", name) or not re.fullmatch(GTID, stop):
        raise ValueError("Invalid instance name or GTID")
    if deletion is not None:
        validate_deletion(deletion)
        if service == "ops" or deletion["previous"] != stop:
            raise ValueError("Wrong deletion target")
    pod = download_pod(account, service, day, archive)
    meta = {"name": name, "namespace": b.MSA}
    labels = {"govbiz.io/recovery": name}
    password = {"secretKeyRef": {"name": name, "key": "MYSQL_ROOT_PASSWORD"}}
    yield {"apiVersion": "v1", "kind": "Secret", "metadata": meta,
           "stringData": {"MYSQL_ROOT_PASSWORD": secrets.token_hex(24)}}
    yield {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": meta,
           "spec": {"accessModes": ["ReadWriteOnce"], "storageClassName": "govbiz-ebs-gp3",
                    "resources": {"requests": {"storage": "50Gi"}}}}
    yield {"apiVersion": "v1", "kind": "Service", "metadata": meta,
           "spec": {"selector": labels, "ports": [{"port": 3306}]}}
    yield {"apiVersion": "v1", "kind": "Pod", "metadata": {**meta, "labels": labels},
           "spec": {"automountServiceAccountToken": False,
                    "securityContext": {"fsGroup": 999, "runAsUser": 999, "runAsGroup": 999},
                    "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": name}}],
                    "containers": [{"name": "mysql",
                        "image": "mysql:8.4@sha256:b3b90af2a6552ae30c266fdb7d5dd55f3afb72404bb78d37fe8a23eb857fd3fb",
                        "args": ["--gtid-mode=ON", "--enforce-gtid-consistency=ON", "--datadir=/var/lib/mysql/db"],
                        "env": [{"name": "MYSQL_ROOT_PASSWORD", "valueFrom": password}],
                        "readinessProbe": {"tcpSocket": {"port": 3306}, "periodSeconds": 3},
                        "volumeMounts": [{"name": "data", "mountPath": "/var/lib/mysql"}]}]}}
    load, = pod["containers"]
    env = {e["name"]: e for e in load["env"]}
    env["MYSQL_HOST"]["value"] = name
    env["MYSQL_ROOT_PASSWORD"]["valueFrom"] = password
    load["name"] = "restore"
    load["env"].extend([{"name": "ARCHIVE_DATE", "value": day}, {"name": "STOP_AFTER", "value": stop}])
    if deletion is not None:
        load["env"].append({"name": "SELECTED_DELETION", "value": json.dumps(deletion)})
        # S3 may have changed since listing. Check the exact downloaded copy before loading any data.
        load["args"][0] = "python3 /scripts/deletions.py\n" + load["args"][0]
    job = {"backoffLimit": 0, "activeDeadlineSeconds": 14400, "template": {"spec": pod}}
    yield {"apiVersion": "batch/v1", "kind": "Job", "metadata": meta, "spec": job}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("account")
    parser.add_argument("service", choices=["core", "catalog", "ops"])
    parser.add_argument("day", help="UTC archive folder (YYYY-MM-DD)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("gtid", nargs="?", help="Manual restore through this exact GTID")
    mode.add_argument("--list-deletions", action="store_true", help="List committed notice deletes in Core or Catalog")
    mode.add_argument("--select-deletion", action="store_true", help="List, then select a deletion to restore just before it")
    args = parser.parse_args()
    try:
        check_source(args.account, args.service, args.day, args.gtid is None)
    except ValueError as exc:
        parser.error(str(exc))
    name = "restore-" + secrets.token_hex(6)
    archive = b.gitops.build(b.ARCHIVE)
    script, = [obj for obj in archive if obj["kind"] == "ConfigMap"]
    with tempfile.TemporaryDirectory() as tmp:
        configure_cluster(args.account, tmp)
        # A local checkout can reference a script version that Argo CD has not synced.
        b.check_managed_resources([script], b.ARCHIVE_APP, None, registered=True, required=True)
        selection = None
        stop = args.gtid
        if stop is None:
            rows = scan_deletions(args.account, args.service, args.day, archive)
            selection = choose_deletion(rows, args.select_deletion)
            if selection is None:
                return
            stop = selection["previous"]
            print(f"삭제 GTID {selection['gtid']} 직전인 {stop}까지 별도 DB에 복원합니다.")
        print("Isolated recovery resources in govbiz-msa:", name, flush=True)
        for row in resources(args.account, args.service, args.day, stop, name, archive, selection):
            b.kube("create", "-f", "-", data=json.dumps(row))
            if row["kind"] == "Pod":
                b.kube("-n", b.MSA, "wait", "--for=condition=Ready", "pod/" + name, "--timeout=600s", timeout=620)

        def completed():
            status = json.loads(b.kube("-n", b.MSA, "get", "job/" + name, "-o", "json")).get("status", {})
            if status.get("failed"):
                raise RuntimeError("Recovery failed, inspect job/" + name)
            return status.get("succeeded") == 1

        b.wait_for(completed, "Check restore Job", timeout=14400)
        if selection is not None:
            command = f"python3 infrastructure/eks/scripts/recover_programs.py {args.account} {args.service} {name}"
            print("삭제 직전 상태를 별도 DB에 복원했습니다. 운영 DB는 변경하지 않았습니다.")
            if "keys_sha256" in selection:
                print("선택한 삭제 건만 일괄 복구하려면 다음 명령으로 대상을 먼저 확인하세요.")
                print(command + " --transaction")
            else:
                print("삭제 로그에서 공고별 식별자를 확정할 수 없어 개별 선택만 가능합니다.")
            print("다른 시점의 누락도 포함해 개별 공고를 찾으려면 다음 명령을 사용하세요.")
            print(command + " --list-candidates")
        else:
            print("GTID verified. Verify application data before any manual cutover.")


if __name__ == "__main__":
    main()
