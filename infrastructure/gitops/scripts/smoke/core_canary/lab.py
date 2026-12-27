"""Run only in a disposable cluster created by run.sh. No remote credentials."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[4]
sys.path.insert(0, str(ROOT / "infrastructure/eks/scripts"))
import gitops

if __package__:
    from . import ai_lab
else:
    import ai_lab

NS = "govbiz-msa"
CORE = "core-service"
AI_MODE = os.environ.get("LAB_MODE") == "ai-canary"
SERVICE = "ai-service" if AI_MODE else CORE
APP = gitops.APPS[SERVICE]
URL = "git://source.govbiz-msa.svc:9418/proof.git"
IMAGE = os.environ.get("LAB_IMAGE", "")
WORK = Path(os.environ.get("LAB_ROOT", "/nonexistent"))
REPO = WORK / "repo"
REMOTE = WORK / "remote.git"


def run(*args, data=None, cwd=None):
    return subprocess.check_output(args, input=data, cwd=cwd, timeout=350).decode().strip()


def kube(*args, ns=NS, data=None):
    return run("kubectl", "--context", "kind-" + os.environ["LAB_NAME"], "-n", ns, *args, data=data)


def apply(obj, ns=NS):
    kube("apply", "-f", "-", ns=ns, data=json.dumps(obj).encode())


def wait(check, timeout=300):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if value := check():
            return value
        time.sleep(3)
    raise RuntimeError(f"Timeout waiting for {check}")


def pod(name, image, port, **options):
    apply({"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "labels": {"lab": name}},
           "spec": {"automountServiceAccountToken": False, "containers": [
               {"name": name, "image": image, "imagePullPolicy": "IfNotPresent", **options}]}})
    apply({"apiVersion": "v1", "kind": "Service", "metadata": {"name": name},
           "spec": {"selector": {"lab": name}, "ports": [{"port": port}]}})


def mount(name):
    return {"name": name, "mountPath": "/lab", "readOnly": True}


def source():
    pod("source", "alpine/git:v2.47.2", 9418,
        readinessProbe={"tcpSocket": {"port": 9418}, "periodSeconds": 2}, command=["sh", "-ec",
        "apk add --no-cache git-daemon && git init --bare /tmp/proof.git && "
        "exec git daemon --verbose --export-all --base-path=/tmp /tmp/proof.git"])


def runtime_secret():
    password = secrets.token_hex(20)
    data = {key: secrets.token_hex(32) for key in
            ("ACCOUNT_JWT_SECRET", "CATALOG_INTERNAL_TOKEN", "DOCUMENT_INTERNAL_TOKEN", "ASSISTANT_TOOLS_TOKEN")}
    data["SPRING_DATASOURCE_PASSWORD"] = password
    kube("create", "-f", "-", data=json.dumps({"apiVersion": "v1", "kind": "Secret",
         "metadata": {"name": "core-runtime"}, "stringData": data}).encode())


def setup():
    runtime_secret()
    pod("core-mysql", "mysql:8.4", 3306, env=[
        {"name": "MYSQL_RANDOM_ROOT_PASSWORD", "value": "yes"},
        {"name": "MYSQL_DATABASE", "value": "govbiz_core"}, {"name": "MYSQL_USER", "value": "govbiz_core"},
        {"name": "MYSQL_PASSWORD", "valueFrom": {"secretKeyRef": {"name": "core-runtime",
         "key": "SPRING_DATASOURCE_PASSWORD"}}}])
    pod("redis", "redis:7.4", 6379)
    source()
    apply({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "probe"},
           "data": {"probe.py": (HERE / "probe.py").read_text()}})
    config = {"global": {"scrape_interval": "2s", "scrape_timeout": "1s"},
              "scrape_configs": [
                  {"job_name": "core-canary", "static_configs": [{"targets": ["preview:9091"]}]},
                  {"job_name": "core", "metrics_path": "/internal/core-metrics",
                   "static_configs": [{"targets": ["preview:8080"]}]},
              ]}
    apply({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "metrics"},
           "data": {"prometheus.yml": yaml.safe_dump(config)}})
    apply({"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "prometheus", "labels": {"lab": "prometheus"}},
           "spec": {"automountServiceAccountToken": False, "volumes": [
               {"name": "metrics", "configMap": {"name": "metrics"}}],
               "containers": [{"name": "prometheus", "image": "prom/prometheus:v3.5.0",
                               "args": ["--config.file=/lab/prometheus.yml", "--storage.tsdb.path=/tmp/data"],
                               "volumeMounts": [mount("metrics")]}]}})
    apply({"apiVersion": "v1", "kind": "Service", "metadata": {"name": "prometheus"},
           "spec": {"selector": {"lab": "prometheus"}, "ports": [{"port": 9090}]}})
    init_repo()


def init_repo():
    kube("wait", "--for=condition=Ready", "pod/source", *([] if AI_MODE else ["pod/prometheus"]), "--timeout=300s")
    run("git", "init", "-q", "-b", "main", str(REPO))
    run("git", "init", "-q", "--bare", str(REMOTE))
    (REPO / "app").mkdir()
    print("Test dependencies installed", flush=True)


def configure_core(deployment, image):
    pod_spec = deployment["spec"]["template"]["spec"]
    pod_spec["enableServiceLinks"] = False
    core = pod_spec["containers"][0]
    core.update(image=image, imagePullPolicy="Never", envFrom=[{"secretRef": {"name": "core-runtime"}}])
    for env in core["env"]:
        if env["name"] in ("LANGFUSE_ENABLED", "CATALOG_PROJECTION_ENABLED"):
            env["value"] = "false"
    return pod_spec


def manifests(case, image):
    if AI_MODE:
        return ai_lab.manifests(case, image)
    base = ROOT / "infrastructure/gitops/applications/base/core-service"
    rollout = yaml.safe_load((base / "deployment.yaml").read_text())
    rollout.update(apiVersion="argoproj.io/v1alpha1", kind="Rollout")
    spec = rollout["spec"]
    spec["replicas"] = 2
    spec["strategy"] = {"canary": {
        "canaryService": "preview", "maxSurge": 1, "maxUnavailable": 0,
        "steps": [{"setWeight": 50}, {"pause": {"duration": "45s"}},
                  {"analysis": {"templates": [{"templateName": "core-quality"}],
                                "args": [{"name": "scenario", "value": case}]}},
                  {"setWeight": 100}]}}
    pod_spec = configure_core(rollout, image)
    pod_spec["containers"][0]["env"].append({"name": "GOVBIZ_CANARY_METRICS", "value": "true"})
    pod_spec["volumes"].append({"name": "probe", "configMap": {"name": "probe"}})
    pod_spec["containers"].append({
        "name": "probe", "image": "python:3.12-alpine", "command": ["python", "-B", "/lab/probe.py"],
        "volumeMounts": [mount("probe")], "env": [{"name": "CASE", "value": case}],
        "readinessProbe": {"tcpSocket": {"port": 9091}, "periodSeconds": 2}})
    service = yaml.safe_load((base / "service.yaml").read_text())
    service["spec"]["ports"][0]["targetPort"] = 9091
    preview = yaml.safe_load((base / "service.yaml").read_text())
    preview["metadata"]["name"] = "preview"
    preview["spec"]["ports"].append({"name": "probe", "port": 9091, "targetPort": 9091})
    return [service, preview, yaml.safe_load((HERE / "analysis.yaml").read_text()), rollout]


def app():
    return json.loads(kube("get", "application", APP, "-ojson", ns="govbiz-gitops"))


def register():
    apply({"apiVersion": "argoproj.io/v1alpha1", "kind": "AppProject", "metadata": {"name": APP},
           "spec": {"sourceRepos": [URL], "destinations": [{"server": "https://kubernetes.default.svc",
                                                             "namespace": NS}]}}, ns="govbiz-gitops")
    apply({"apiVersion": "argoproj.io/v1alpha1", "kind": "Application",
           "metadata": {"name": APP, "namespace": "govbiz-gitops"},
           "spec": {"project": APP, "destination": {"server": "https://kubernetes.default.svc", "namespace": NS},
                    "source": {"repoURL": URL, "path": "app", "tagPrefix": APP + "/",
                               "targetRevision": ">=1.0.0 <2.0.0"},
                    "ignoreDifferences": [{"group": "", "kind": "Service", "name": "preview",
                                           "jsonPointers": ["/spec/selector/rollouts-pod-template-hash"]}],
                    "syncPolicy": {"automated": {"enabled": True, "prune": False, "selfHeal": False}}}},
          ns="govbiz-gitops")


def git(*args):
    return run("git", *args, cwd=REPO)


def commit(case, run_id, base="", previous=None):
    tag = gitops.release_tag(run_id, 2 if previous else 1)
    image = IMAGE if case == "baseline" else os.environ["LAB_NAME"] + ":candidate"
    if previous:
        git("restore", "--source", previous, "--", "app")
    else:
        (REPO / f"app/{SERVICE}.yaml").write_text(yaml.safe_dump_all(manifests(case, image)))
    record = {"tag": tag, "sourceSha": run("git", "-C", str(ROOT), "rev-parse", "HEAD"),
              "selection": {"deploy": [SERVICE], "baselines": {SERVICE: base}}, "images": {SERVICE: image}, "case": case}
    (REPO / "release-record.json").write_text(json.dumps(record))
    git("add", "app", "release-record.json")
    git("-c", "user.name=kind", "-c", "user.email=kind@localhost", "commit", "-qm", tag)
    return dict(record, gitopsRevision=git("rev-parse", "HEAD"))


# Capture the real tag publisher before installing the lab mirror.
point_services = gitops.point_services


def publish(record, services=(SERVICE,), before_push=None):
    def verify_local(names):
        gitops.release.require(list(names) == [SERVICE] and git("rev-parse", "HEAD") == record["gitopsRevision"],
                               "Unexpected test revision")
    point_services(record, services, before_push=before_push or verify_local)
    git("tag", APP + "/" + record["tag"].removeprefix(gitops.TAG_PREFIX), record["gitopsRevision"])
    bundle = WORK / "release.bundle"
    git("bundle", "create", str(bundle), "--all")
    # Only the disposable Git daemon can see this bundle. No push to GitHub.
    kube("exec", "-i", "source", "--", "sh", "-ec",
         "cat > /tmp/release.bundle; git --git-dir=/tmp/proof.git fetch /tmp/release.bundle 'refs/tags/*:refs/tags/*' "
         "refs/heads/main:refs/heads/main; git --git-dir=/tmp/proof.git symbolic-ref HEAD refs/heads/main",
         data=bundle.read_bytes())
    if record["selection"]["baselines"][SERVICE]:
        kube("annotate", "application", APP, "argocd.argoproj.io/refresh=hard", "--overwrite", ns="govbiz-gitops")
    else:
        register()
    print(record["case"], record["tag"], record["gitopsRevision"], flush=True)


def isolated():
    name = os.environ["LAB_NAME"]
    if (not name.startswith("govbiz-proof-") or not WORK.is_absolute() or IMAGE != name + (":ai" if AI_MODE else ":core")
            or os.environ["KUBECONFIG"] != str(WORK / "kubeconfig")
            or run("kubectl", "config", "current-context") != "kind-" + name
            or kube("get", "nodes", "-oname") != "node/" + name + "-control-plane"):
        raise RuntimeError("Expected disposable kind cluster")
    return patch.multiple(gitops, ROOT=REPO, Fork=lambda _: SimpleNamespace(url=str(REMOTE)))


def rollout():
    return json.loads(kube("get", "rollout", SERVICE, "-ojson")).get("status") or {}


def healthy(revision):
    current = app()
    status = current.get("status") or {}
    sync = status.get("sync", {})
    operation = status.get("operationState") or {}
    return (sync.get("revision") == revision and sync.get("status") == "Synced"
            and operation.get("phase") == "Succeeded"
            and operation.get("syncResult", {}).get("revision") == revision
            and gitops.application_health(current) == "Healthy"
            and rollout().get("phase") == "Healthy")


def check_failed(name, revision, *, timed_out):
    current = app()
    return (name == SERVICE and current["spec"]["source"]["repoURL"] == URL
            and (gitops.operation_failed(current, revision, timed_out=timed_out)
                 or (AI_MODE and gitops.aborted_canary(current, revision, {"status": rollout()}))))


def check_source(sha, checks):
    gitops.release.require(sha == run("git", "-C", str(ROOT), "rev-parse", "HEAD"), "Source changed")


def recover(record, number):
    base = record["selection"]["baselines"][SERVICE]

    def baseline(name, revision):
        previous = gitops.read_release_record(revision)
        gitops.release.require(name == SERVICE and revision == base and previous["images"][name] == IMAGE,
                               "Wrong baseline")
        run("docker", "exec", os.environ["LAB_NAME"] + "-control-plane", "crictl", "inspecti", IMAGE)
        return previous

    def restore(name, failed, previous, tag, images, recovery, *, existing=None):
        gitops.release.require(existing is None, "Unexpected joint recovery checkpoint in a single-service drill")
        gitops.release.require(images == previous["images"], "Incorrect recovery image")
        restored = commit(previous["case"], number, failed["gitopsRevision"], previous=base)
        gitops.release.require(restored["tag"] == tag and not git("diff", base, "HEAD", "--", "app"),
                               "Recovery must restore the exact application tree")
        return restored

    def check_owner(names, snapshot):
        current = app()
        gitops.release.require(names == [SERVICE] and current["spec"]["project"] == APP
                               and current["spec"]["source"]["repoURL"] == URL, "Wrong application owner")

    # Keep the EKS rollback decision, immutable tag publication and supersession guards.
    # Substitute the lab's Git URL, Rollout readiness and local image/source checks.
    with patch.dict(os.environ, GITHUB_RUN_ID=str(number), GITHUB_RUN_ATTEMPT="1"), patch.multiple(
        gitops, failed_revision=check_failed, recovery_baseline=baseline, recovery_record=restore,
        point_services=publish, check_installation=check_owner, confirm_ci=check_source,
        service_ready=lambda name, restored, settings: healthy(restored["gitopsRevision"]),
    ):
        gitops.rollback_service(SERVICE, record, [], {}, WORK / "release.json",
                                "ARGO_SYNC_FAILED" if AI_MODE else "ARGO_SYNC_TIMEOUT")
    report = json.loads((WORK / f"rollback-{SERVICE}.json").read_text())
    gitops.release.require(report["state"] == "verified" and report["baseline"] == base, "Rollback not verified")
    return report


def request(service, count):
    code = """
import concurrent.futures, sys, urllib.request, urllib.error, collections, json
def call(_):
    try:
        with urllib.request.urlopen('http://' + sys.argv[1] + '/api/v1/health', timeout=7) as r:
            return r.status if json.load(r)['status']=='up' else 0
    except urllib.error.HTTPError as e:
        return e.code
with concurrent.futures.ThreadPoolExecutor(12) as pool:
    print(json.dumps(collections.Counter(pool.map(call, range(int(sys.argv[2]))))))
"""
    pods = json.loads(kube("get", "pods", "-l", "app.kubernetes.io/name=" + SERVICE, "-ojson"))["items"]
    name = next(p["metadata"]["name"] for p in pods if "deletionTimestamp" not in p["metadata"]
                and any(c["type"] == "Ready" and c["status"] == "True" for c in p["status"]["conditions"]))
    return json.loads(kube("exec", name, "-c", "probe", "--", "python", "-c", code, service, str(count)))


def analysis(case):
    runs = json.loads(kube("get", "analysisruns", "-ojson"))["items"]
    for item in runs:
        if item["spec"]["args"][0]["value"] == case:
            status = item.get("status", {})
            if status.get("phase") in ("Successful", "Failed", "Error", "Inconclusive"):
                return status


def image_ids():
    pods = json.loads(kube("get", "pods", "-l", "app.kubernetes.io/name=" + SERVICE, "-ojson"))["items"]
    return {c["imageID"] for p in pods if "deletionTimestamp" not in p["metadata"]
            for c in p["status"].get("containerStatuses", []) if c["name"] == SERVICE and c["ready"]}


def scenario(case, number):
    _, base = gitops.latest_services([SERVICE])[SERVICE]
    wait(lambda: healthy(base), 480)
    previous = rollout()["stableRS"]
    original, = image_ids()
    record = commit(case, number, base)
    publish(record)
    revision = record["gitopsRevision"]
    wait(lambda: rollout().get("pauseConditions") and app()["status"]["sync"]["revision"] == revision)
    candidate, = wait(lambda: image_ids() - {original})
    if AI_MODE:
        # Wait for a baseline scrape before the burst. Only this candidate hash is analyzed.
        candidate_hash = rollout()["currentPodHash"]
        gitops.release.require(candidate_hash != previous, "Expected a distinct candidate ReplicaSet")
        def initial_sample():
            values = ai_lab.counters(kube, candidate_hash)
            return values and all(value == 0 for value in values.values())
        wait(initial_sample, 30)
    started = time.monotonic()
    count = 30 if AI_MODE else 100
    responses = ai_lab.request(kube, "preview", count) if AI_MODE else request("preview:9091", count)
    print(case, responses, flush=True)
    if AI_MODE:
        def sample():
            values = ai_lab.counters(kube, candidate_hash)
            if values.get("govbiz_ai_requests_total") == count:
                return values
        counters = wait(sample, 20)
    status = wait(lambda: analysis(candidate_hash if AI_MODE else case), 120)
    detected = time.monotonic()
    print(status["phase"], status["metricResults"], flush=True)
    measurement = status["metricResults"][0]["measurements"][-1]
    value, = json.loads(measurement["value"])
    gitops.release.require(responses == {"503" if case == "error" else "200": count}, f"Unexpected {SERVICE} responses")
    result = {"service": SERVICE, "scenario": case, "revision": revision, "responses": responses,
              "quality": value, "analysis": status["phase"], "detectionSeconds": round(detected-started, 2)}
    if AI_MODE:
        result.update(candidateHash=candidate_hash, counters=counters)
        gitops.release.require(counters["govbiz_ai_duration_seconds_total"] > 0,
                               "Expected cumulative AI response time after requests")
        gitops.release.require(counters["govbiz_ai_errors_total"] == (count if case == "error" else 0)
                               and counters["govbiz_ai_slow_total"] == (count if case == "slow" else 0),
                               "Unexpected error or latency counters")
        gitops.release.require(abs(value - (0 if case == "good" else 1)) < 0.001,
                               "Analysis did not match the injected AI scenario")
    if case == "good":
        gitops.release.require(status["phase"] == "Successful" and 0 <= value <= 0.05, "Promotion failed")
        wait(lambda: healthy(revision))
        gitops.release.require(rollout()["stableRS"] != previous, "Candidate not promoted")
    else:
        gitops.release.require(status["phase"] == "Failed" and value > 0.05, "Expected quality failure")
        # Core exercises the timeout branch. AI requires the controller's abort.
        if not AI_MODE:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                gitops.release.require(not healthy(revision), "Failed candidate unexpectedly healthy")
                time.sleep(2)
        wait(lambda: rollout()["phase"] == "Degraded" and check_failed(SERVICE, revision, timed_out=not AI_MODE), 90)
        result["rollback"] = recover(record, number)
        gitops.release.require(rollout()["stableRS"] == previous, "Stable revision changed")
    result["postCheck"] = (ai_lab.request(kube, SERVICE, 10) if AI_MODE
                           else request("core-service:8080", 10))
    gitops.release.require(result["postCheck"] == {"200": 10}, f"{SERVICE} failed after rollout")
    expected = candidate if case == "good" else original
    wait(lambda: image_ids() == {expected}, 120)
    result.update(original=original, candidate=candidate, final=expected)
    result["totalSeconds"] = round(time.monotonic()-started, 2)
    print(json.dumps(result), flush=True)
    (WORK / f"{case}.json").write_text(json.dumps(result, indent=2))



if __name__ == "__main__":
    with isolated():
        if AI_MODE:
            source()
            ai_lab.setup(apply, kube)
            init_repo()
        else:
            setup()
        publish(commit("baseline", 1))
        for number, case in enumerate(("error", "slow", "good"), 2):
            scenario(case, number)
