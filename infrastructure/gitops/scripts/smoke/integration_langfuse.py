"""Disposable Langfuse for the evaluation-owned kind cluster. No personal cluster CLI."""

import json
import re
import secrets
import subprocess

from infrastructure.gitops.scripts.helm import official_charts
from infrastructure.gitops.scripts.smoke.smoke_ops_bridge import execute

NAMESPACE = "govbiz-observability"
STORES = {"postgres", "clickhouse", "minio", "redis"}


def render(namespace, helm="helm"):
    if not re.fullmatch("govbiz-evaluation-test-[0-9a-f]{12}", namespace):
        raise ValueError("Expected a disposable evaluation namespace")
    rows = official_charts.render_kind("langfuse", NAMESPACE, "integration-test", helm)
    groups = {
        kind: {}
        for kind in ("NetworkPolicy", "Secret", "ConfigMap", "Service", "StatefulSet", "Job", "Deployment")
    }
    for row in rows:
        kind, name = row["kind"], row["metadata"]["name"]
        if kind not in groups or name in groups[kind]:
            raise ValueError("Unexpected Langfuse resource")
        groups[kind][name] = row
    if (
        groups["StatefulSet"].keys() != STORES
        or groups["Deployment"].keys() != {"langfuse-web", "langfuse-worker"}
        or groups["Job"].keys() != {"create-langfuse-bucket"}
        or groups["Service"].keys() != STORES | {"langfuse-web"}
        or "deny-all" not in groups["NetworkPolicy"]
    ):
        raise ValueError("Incomplete Langfuse fixture")
    for row in groups["StatefulSet"].values():
        spec = row["spec"]
        pod = spec["template"]["spec"]
        if (
            spec.get("volumeClaimTemplates")
            or pod.get("nodeSelector")
            or any("persistentVolumeClaim" in v or "hostPath" in v for v in pod["volumes"])
            or not any("emptyDir" in v for v in pod["volumes"])
        ):
            raise ValueError("Langfuse test storage must be ephemeral")
    (rule,) = groups["NetworkPolicy"]["langfuse-web-ingress"]["spec"]["ingress"]
    (peer,) = rule["from"]
    peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"] = namespace
    return groups


def install(kube, namespace, runner, helm):
    if kube[-2] != "--context" or not re.fullmatch("kind-govbiz-evaluation-smoke-[a-f0-9]{10}", kube[-1]):
        raise ValueError("Expected an owned evaluation cluster")
    groups = render(namespace, helm)
    # Create only. A pre-existing namespace must never receive test credentials.
    execute(kube + ["create", "namespace", NAMESPACE])
    nk = kube + ["-n", NAMESPACE]

    def create(row):
        execute(nk + ["create", "-f", "-"], data=json.dumps(row))

    for policy in groups["NetworkPolicy"].values():
        create(policy)
    storage = {
        key: secrets.token_hex(24)
        for key in ("POSTGRES_PASSWORD", "REDIS_PASSWORD", "MINIO_PASSWORD", "CLICKHOUSE_PASSWORD")
    }
    runtime = {
        "ADMIN_PASSWORD": secrets.token_hex(32),
        "SALT": secrets.token_hex(32),
        "ENCRYPTION_KEY": secrets.token_hex(32),
        "NEXTAUTH_SECRET": secrets.token_hex(32),
        "REDIS_AUTH": storage["REDIS_PASSWORD"],
        "CLICKHOUSE_PASSWORD": storage["CLICKHOUSE_PASSWORD"],
        "LANGFUSE_S3_EVENT_UPLOAD_SECRET_ACCESS_KEY": storage["MINIO_PASSWORD"],
        "LANGFUSE_S3_MEDIA_UPLOAD_SECRET_ACCESS_KEY": storage["MINIO_PASSWORD"],
        "LANGFUSE_PUBLIC_KEY": runner["LANGFUSE_PUBLIC_KEY"],
        "LANGFUSE_SECRET_KEY": runner["LANGFUSE_SECRET_KEY"],
    }
    for name, data in (("langfuse-runtime", runtime), ("langfuse-storage", storage)):
        create({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name}, "stringData": data})
    for kind in ("Secret", "ConfigMap", "Service", "StatefulSet"):
        for row in groups[kind].values():
            create(row)

    def ready(resource):
        # Cold image pulls and the first schema migrations share the rollout deadline.
        seconds = 600 if resource.startswith("deployment/") else 300
        try:
            execute(nk + ["rollout", "status", resource, f"--timeout={seconds}s"], timeout=seconds + 30)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            # Only emit status codes from the disposable namespace. Never log credentials.
            for args in (
                ["pods", "-o", "custom-columns=POD:.metadata.name,PHASE:.status.phase,"
                 "WAITING:.status.containerStatuses[*].state.waiting.reason,"
                 "LAST:.status.containerStatuses[*].lastState.terminated.reason,"
                 "RESTARTS:.status.containerStatuses[*].restartCount"],
                ["events", "--field-selector=type=Warning", "-o",
                 "custom-columns=RESOURCE:.involvedObject.name,REASON:.reason,COUNT:.count"],
            ):
                try:
                    print(execute(nk + ["get", *args], timeout=10), flush=True)
                except subprocess.SubprocessError:
                    print("Langfuse status unavailable", flush=True)
            raise

    for name in sorted(STORES):
        ready("statefulset/" + name)
    create(groups["Job"]["create-langfuse-bucket"])
    execute(
        nk + ["wait", "--for=condition=complete", "job/create-langfuse-bucket", "--timeout=300s"], timeout=330
    )
    for name in ("langfuse-web", "langfuse-worker"):
        create(groups["Deployment"][name])
        ready("deployment/" + name)


# Exercise the runner's actual DNS, network policy and Secret without printing credentials.
PROBE = """
import base64, http.client, json, os
host = "langfuse-web.govbiz-observability.svc.cluster.local"
if os.environ.get("LANGFUSE_BASE_URL") != "http://" + host + ":3000":
    raise SystemExit(1)
def projects(headers):
    conn = http.client.HTTPConnection(host, 3000, timeout=10)
    conn.request("GET", "/api/public/projects", headers=headers)
    response = conn.getresponse()
    body = response.read(65536)
    conn.close()
    return response.status, body
if projects({})[0] not in (401, 403):
    raise SystemExit(1)
pair = os.environ["LANGFUSE_PUBLIC_KEY"] + ":" + os.environ["LANGFUSE_SECRET_KEY"]
status, body = projects({"Authorization": "Basic " + base64.b64encode(pair.encode()).decode()})
if status != 200 or [p["id"] for p in json.loads(body)["data"]] != ["govbiz-test"]:
    raise SystemExit(1)
print("VERIFIED")
"""


def verify(ek):
    result = execute(ek + ["exec", "deployment/evaluation-runner", "--", "python", "-c", PROBE], timeout=40)
    if result.strip() != "VERIFIED":
        raise ValueError("Langfuse project verification failed")
    return {"status": "VERIFIED", "scope": "kind_runner", "projectMatched": True, "anonymousRejected": True}
