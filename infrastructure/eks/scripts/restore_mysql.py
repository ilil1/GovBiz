"""Create a fresh recovery instance in Sydney. Never target a production Service or PVC."""
import argparse
from copy import deepcopy
from datetime import date
import json
import os
from pathlib import Path
import re
import secrets
import tempfile

import bootstrap as b


def configure_cluster(account, tmp):
    if b.gitops.release.aws("sts", "get-caller-identity")["Account"] != account:
        raise ValueError("Wrong AWS account")
    os.environ["KUBECONFIG"] = str(Path(tmp) / "config")
    b.command("aws", "eks", "update-kubeconfig", "--name", "govbiz-eks", "--region", "ap-southeast-2",
              "--kubeconfig", os.environ["KUBECONFIG"])


def resources(account, service, day, stop, name, archive):
    if (not re.fullmatch(r"[0-9]{12}", account)
            or service not in ("core", "catalog", "ops") or not re.fullmatch("restore-[a-f0-9]{12}", name)
            or date.fromisoformat(day).isoformat() != day
            or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}:[1-9][0-9]*", stop)):
        raise ValueError("Invalid service, recovery date, instance name or GTID")
    cron, = [obj for obj in archive if obj["kind"] == "CronJob"
             and obj["metadata"]["name"] == service + "-mysql-archive"]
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
    job = deepcopy(cron["spec"]["jobTemplate"]["spec"])
    job.update(backoffLimit=0, activeDeadlineSeconds=14400)
    pod = job["template"]["spec"]
    pod["serviceAccountName"] = "mysql-restore"
    scripts, = [volume for volume in pod["volumes"] if volume["name"] == "scripts" and "configMap" in volume]
    pod["volumes"] = [{"name": "archive", "emptyDir": {"sizeLimit": "50Gi"}}, scripts]
    download, = pod["containers"]
    load, = pod["initContainers"]
    download["name"] = "download"
    download["env"] = [e for e in download["env"] if e["name"] != "SERVICE"]
    download["env"].append({"name": "DEST", "value": f"s3://govbiz-eks-mysql-{account}-ap-southeast-2/mysql/{service}"})
    download["args"] = [f'aws s3 sync "$DEST/{day}" /archive/{day} --only-show-errors\ntest -s /archive/{day}/uploaded']
    env = {e["name"]: e for e in load["env"]}
    env["MYSQL_HOST"]["value"] = name
    env["MYSQL_ROOT_PASSWORD"]["valueFrom"] = password
    load["name"] = "restore"
    load["env"].extend([{"name": "ARCHIVE_DATE", "value": day}, {"name": "STOP_AFTER", "value": stop}])
    pod.update(initContainers=[download], containers=[load])
    yield {"apiVersion": "batch/v1", "kind": "Job", "metadata": meta, "spec": job}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("account")
    parser.add_argument("service", choices=["core", "catalog", "ops"])
    parser.add_argument("day")
    parser.add_argument("gtid")
    args = parser.parse_args()
    name = "restore-" + secrets.token_hex(6)
    archive = b.gitops.build(b.ARCHIVE)
    script, = [obj for obj in archive if obj["kind"] == "ConfigMap"]
    with tempfile.TemporaryDirectory() as tmp:
        configure_cluster(args.account, tmp)
        # A local checkout can reference a script version that Argo CD has not synced.
        b.check_managed_resources([script], b.ARCHIVE_APP, None, registered=True, required=True)
        print("Isolated recovery resources in govbiz-msa:", name, flush=True)
        for row in resources(args.account, args.service, args.day, args.gtid, name, archive):
            b.kube("create", "-f", "-", data=json.dumps(row))
            if row["kind"] == "Pod":
                b.kube("-n", b.MSA, "wait", "--for=condition=Ready", "pod/" + name, "--timeout=600s", timeout=620)

        def completed():
            status = json.loads(b.kube("-n", b.MSA, "get", "job/" + name, "-o", "json")).get("status", {})
            if status.get("failed"):
                raise RuntimeError("Recovery failed, inspect job/" + name)
            return status.get("succeeded") == 1

        b.wait_for(completed, "Check restore Job", timeout=14400)
        print("GTID verified. Verify application data before any manual cutover.")


if __name__ == "__main__":
    main()
