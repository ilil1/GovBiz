"""AI-only resources for the disposable GitOps drill."""
from copy import deepcopy
import json
from pathlib import Path
from urllib.parse import quote

import yaml

from infrastructure.gitops.scripts.helm import prometheus_chart

HERE = Path(__file__).resolve().parent
GITOPS = HERE.parents[2]


def setup(apply, kube):
    apply({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "ai-proof"},
               "data": {"ai_server.py": (HERE / "ai_server.py").read_text()}})
    for obj in prometheus_chart.render():
        if obj["kind"] == "ConfigMap":
            config = yaml.safe_load(obj["data"]["prometheus.yml"])
            config["global"] = {"scrape_interval": "2s", "scrape_timeout": "1s"}
            obj["data"]["prometheus.yml"] = yaml.safe_dump(config)
        if obj["kind"] == "NetworkPolicy":
            # The isolated kind cluster has a single IPv4 API endpoint outside the EKS VPC.
            slices = json.loads(kube("get", "endpointslices", "-l", "kubernetes.io/service-name=kubernetes",
                                    "-o", "json", ns="default"))
            endpoint, = slices["items"]
            address, = endpoint["endpoints"][0]["addresses"]
            port, = [p["port"] for p in endpoint["ports"] if p["name"] == "https"]
            api, = [rule for rule in obj["spec"]["egress"] if "ipBlock" in rule["to"][0]]
            api["to"][0]["ipBlock"]["cidr"] = address + "/32"
            api["ports"][0]["port"] = port
        apply(obj, ns=obj["metadata"]["namespace"])
    kube("rollout", "status", "deployment/govbiz-prometheus", "--timeout=300s", ns="govbiz-observability")


def manifests(case, image):
    base = GITOPS / "applications/base/ai-service"
    eks = GITOPS / "applications/overlays/eks/ai-service"
    rollout = yaml.safe_load((base / "deployment.yaml").read_text())
    rollout.update(apiVersion="argoproj.io/v1alpha1", kind="Rollout")
    strategy, = [item["value"] for item in yaml.safe_load((eks / "rollout.yaml").read_text())
                 if item["path"] == "/spec/strategy"]
    canary = strategy["canary"]
    canary["canaryService"] = "preview"
    canary["steps"][1]["pause"]["duration"] = "75s"
    rollout["spec"].update(replicas=2, strategy=strategy)
    pod = rollout["spec"]["template"]["spec"]
    pod["enableServiceLinks"] = False
    pod["volumes"].append({"name": "lab", "configMap": {"name": "ai-proof"}})
    container, = pod["containers"]
    container["volumeMounts"].append({"name": "lab", "mountPath": "/lab", "readOnly": True})
    container.update(image=image, imagePullPolicy="Never",
                     command=["python", "-m", "uvicorn", "ai_server:app", "--app-dir", "/lab",
                              "--host", "0.0.0.0", "--port", "8000", "--no-access-log"])
    env = {"HOME": "/tmp", "LAB_CASE": case, "GOVBIZ_CANARY_METRICS": "true",
           "OPENAI_API_KEY": "unused-kind-test", "OPENAI_BASE_URL": "http://127.0.0.1:1/v1",
           "LANGFUSE_ENABLED": "false", "LLMOPS_PROMPT_RELEASES_ENABLED": "false"}
    container["env"] = [{"name": k, "value": v} for k, v in env.items()]
    service = yaml.safe_load((base / "service.yaml").read_text())
    preview = deepcopy(service)
    preview["metadata"]["name"] = "preview"
    return [service, preview, yaml.safe_load((eks / "analysis.yaml").read_text()), rollout]


def counters(kube, revision):
    expected = {"govbiz_ai_requests_total", "govbiz_ai_errors_total", "govbiz_ai_slow_total",
                "govbiz_ai_duration_seconds_total"}
    selector = '{__name__=~"govbiz_ai_.*_total",job="ai",revision="' + revision + '"}'
    proxy = "/api/v1/namespaces/govbiz-observability/services/core-prometheus:9090/proxy/api/v1/query?query="
    rows = json.loads(kube("get", "--raw", proxy + quote(selector, safe="")))["data"]["result"]
    if len(rows) != len(expected) or {row["metric"]["__name__"] for row in rows} != expected:
        return {}
    return {row["metric"]["__name__"]: float(row["value"][1]) for row in rows}


def request(kube, service, count):
    # This client runs inside the disposable cluster. HTTP 200 must contain a valid decision.
    code = """
import collections, concurrent.futures, json, sys, urllib.request, urllib.error
def call(_):
    req = urllib.request.Request("http://" + sys.argv[1] + ":8000/internal/v1/gov-agent/decide",
        data=b'{"message":"Find support programs","hasSelectedProgram":false}',
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=55) as r:
            return r.status if json.load(r).get("action") == "SEARCH" else 0
    except urllib.error.HTTPError as e:
        return e.code if json.load(e).get("detail") == "Gov agent decision is unavailable." else 0
with concurrent.futures.ThreadPoolExecutor(32) as pool:
    print(json.dumps(collections.Counter(pool.map(call, range(int(sys.argv[2]))))))
"""
    return json.loads(kube("exec", "service/" + service,
                               "-c", "ai-service", "--", "python", "-c", code, service, str(count)))
