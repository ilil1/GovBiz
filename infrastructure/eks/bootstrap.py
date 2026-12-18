"""Install GovBiz into a new Sydney EKS cluster. Default mode is entirely offline."""

import argparse
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import gitops
import platform_argo as platform
import yaml
from platform_release import verify_baseline

ROOT = gitops.ROOT
EKS = ROOT / "infrastructure/eks"
CHARTS = ROOT / "infrastructure/gitops/bootstrap-charts"
REPO = gitops.Fork(gitops.release.SOURCE).url
MSA, OBS, EVAL = "govbiz-msa", "govbiz-observability", "govbiz-evaluation"
STORES = ("postgres", "redis", "clickhouse", "minio")
ARGO_HASH = "1a87025d8eb2eae621653fd312fb9ca51df1b4b3b6992a030e3a9ef38e45c448"
IMAGES = ("mysql", "redis", "elasticsearch", "rabbitmq", "mc")
EXTERNAL = ("OPENAI_API_KEY", "DATA_GO_KR_SERVICE_KEY", "KSTARTUP_API_KEY", "MSIT_API_KEY",
            "CNTRADE_NOTICE_API_KEY", "ADMIN_EMAIL", "ADMIN_PASSWORD")


def template():
    # Generate once, outside Git. Retries use the same credentials.
    keys = ("GOVBIZ_PROXY_SECRET", "ACCOUNT_JWT_SECRET", "CATALOG_INTERNAL_TOKEN", "DOCUMENT_INTERNAL_TOKEN",
            "ASSISTANT_TOOLS_TOKEN", "DJANGO_SECRET_KEY", "LLMOPS_BUDGET_TOKEN", "RABBITMQ_PASSWORD",
            "RABBITMQ_ERLANG_COOKIE", "SALT", "NEXTAUTH_SECRET", "ENCRYPTION_KEY", "POSTGRES_PASSWORD",
            "CLICKHOUSE_PASSWORD", "REDIS_PASSWORD", "MINIO_PASSWORD")
    values = {k: secrets.token_hex(32) for k in keys}
    for service in ("core", "catalog", "ops"):
        for key in ("MYSQL_PASSWORD", "MYSQL_ROOT_PASSWORD"):
            values[service + "_" + key] = secrets.token_hex(24)
    values.update(LANGFUSE_PUBLIC_KEY="pk-lf-" + secrets.token_hex(16),
                  LANGFUSE_SECRET_KEY="sk-lf-" + secrets.token_hex(32))
    return {"images": dict.fromkeys(IMAGES, ""), "external": dict.fromkeys(EXTERNAL, ""),
            "generated": values, "repositoryToken": ""}


def secret_objects(config, settings):
    values = {**config["generated"], **{key: config["external"][key] for key in EXTERNAL}}
    if any(not isinstance(v, str) or not v.strip() for v in values.values()):
        raise ValueError("Fill all external inputs and retain generated credentials")
    if (not re.fullmatch(r"[a-f0-9]{64}", values["GOVBIZ_PROXY_SECRET"])
            or not re.fullmatch(r"[a-f0-9]{64}", values["ENCRYPTION_KEY"])
            or "@" not in values["ADMIN_EMAIL"] or len(values["ADMIN_PASSWORD"]) < 12):
        raise ValueError("Check the generated keys and Langfuse administrator inputs")
    grouped = {}
    for service, spec in settings["runtime"].items():
        ns = EVAL if service == "evaluation-runner" else MSA
        for entry in spec["references"]:
            ref = entry["valueFrom"]["secretKeyRef"]
            key = ref["key"]
            source = service.split("-")[0] + "_MYSQL_PASSWORD" if key in (
                "SPRING_DATASOURCE_PASSWORD", "DB_PASSWORD") else key
            grouped.setdefault((ns, ref["name"]), {})[key] = values[source]
    for service in ("core", "catalog", "ops"):
        grouped[MSA, service + "-mysql-runtime"] = {
            k: values[service + "_" + k] for k in ("MYSQL_PASSWORD", "MYSQL_ROOT_PASSWORD")
        }
    for ns, name, keys in (
        (MSA, "rabbitmq-runtime", ("RABBITMQ_PASSWORD", "RABBITMQ_ERLANG_COOKIE")),
        (MSA, "api-gateway-secret", ("GOVBIZ_PROXY_SECRET",)),
        (OBS, "langfuse-storage", ("POSTGRES_PASSWORD", "CLICKHOUSE_PASSWORD", "REDIS_PASSWORD", "MINIO_PASSWORD")),
        (OBS, "langfuse-runtime", ("SALT", "ENCRYPTION_KEY", "NEXTAUTH_SECRET", "CLICKHOUSE_PASSWORD",
                                   "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "ADMIN_EMAIL", "ADMIN_PASSWORD")),
    ):
        grouped[ns, name] = {key: values[key] for key in keys}
    grouped[OBS, "langfuse-runtime"].update(
        REDIS_AUTH=values["REDIS_PASSWORD"], LANGFUSE_S3_EVENT_UPLOAD_SECRET_ACCESS_KEY=values["MINIO_PASSWORD"],
        LANGFUSE_S3_MEDIA_UPLOAD_SECRET_ACCESS_KEY=values["MINIO_PASSWORD"])
    if config.get("repositoryToken"):
        grouped["argocd", "govbiz-repository"] = {
            "type": "git", "url": REPO, "username": "x-access-token", "password": config["repositoryToken"]}
    for (ns, name), fields in grouped.items():
        meta = {"name": name, "namespace": ns}
        if ns == "argocd":
            meta["labels"] = {"argocd.argoproj.io/secret-type": "repository"}
        yield {"apiVersion": "v1", "kind": "Secret", "metadata": meta, "stringData": fields}


def claim(ns, name, size=10):
    return {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"name": name, "namespace": ns},
            "spec": {"accessModes": ["ReadWriteOnce"], "storageClassName": "govbiz-ebs-gp3",
                     "resources": {"requests": {"storage": f"{size}Gi"}}}}


def render(path, ns, values):
    result = subprocess.run(["helm", "template", "govbiz", str(path), "-n", ns, "-f", "-"],
                            input=json.dumps(values), text=True, check=True, capture_output=True, timeout=60)
    return [row for row in yaml.safe_load_all(result.stdout) if row]


def databases(images):
    # Build chart inputs from the bootstrap templates, without a live cluster inventory.
    values = {"existingClaims": {name: name for name in platform.DATA_CHARTS},
              "mysqlImage": images["mysql"], "rabbitmq": {"enabled": True, "image": images["rabbitmq"]},
              "stores": {"qdrant": None, **{key: {"image": images[key], "pullPolicy": "IfNotPresent"}
                                            for key in ("redis", "elasticsearch")}}}
    rows = render(CHARTS / "govbiz-local-data", MSA, values)
    for profile, path in platform.DATA_CHARTS.items():
        name = "govbiz-data-" + profile
        resources = {}
        for row in rows:
            if row["metadata"]["name"] != profile:
                continue
            spec = row["spec"]
            if row["kind"] == "StatefulSet":
                pod = spec["template"]["spec"]
                pod["nodeSelector"] = {"govbiz.io/workload-pool": "application"}
                if profile.endswith("-mysql"):
                    # EBS ext4 roots contain lost+found; MySQL needs an empty data directory.
                    spec["template"]["spec"]["containers"][0]["args"].append("--datadir=/var/lib/mysql/db")
            resources[row["kind"]] = {profile: {"spec": spec}}
        params = {"profile": profile, "resources": resources, "existingClaims": {profile: profile}}
        if len(resources) != 2 or len(render(ROOT / path, MSA, params)) != 2:
            raise ValueError("Incomplete store " + profile)
        source = {"repoURL": REPO, **platform.tracking("eks", profile), "path": path,
                  "helm": {"releaseName": name, "valuesObject": params}}
        yield from platform.project_and_application(name, MSA, source, resources)


def bucket_job(image):
    return {"apiVersion": "batch/v1", "kind": "Job",
            "metadata": {"namespace": OBS, "name": "create-langfuse-bucket"},
            "spec": {"activeDeadlineSeconds": 300, "backoffLimit": 5, "template": {
                "metadata": {"labels": {"app.kubernetes.io/name": "langfuse-worker"}},
                "spec": {"automountServiceAccountToken": False, "restartPolicy": "Never", "containers": [{
                    "name": "mc", "image": image, "args": ["mb", "--ignore-existing", "local/langfuse"],
                    "env": [{"name": "PASSWORD", "valueFrom": {"secretKeyRef": {
                        "name": "langfuse-storage", "key": "MINIO_PASSWORD"}}},
                            {"name": "MC_HOST_local", "value": "http://langfuse:$(PASSWORD)@minio:9000"}],
                }]}}}}


def plan(config, first_run=0):
    images = config["images"]
    if not all(re.fullmatch(r"[a-z0-9][a-z0-9./:_-]*@sha256:[a-f0-9]{64}", images[k]) for k in IMAGES):
        raise ValueError("Supply pinned images for " + ", ".join(IMAGES))
    settings = gitops.read_settings()
    secrets_rows = list(secret_objects(config, settings))
    storage = render(CHARTS / "govbiz-observability", OBS,
                     {"freshStorage": True, "replicas": dict.fromkeys(STORES, 1)})
    storage = [r for r in storage if r["kind"] in {"StatefulSet", "ConfigMap", "NetworkPolicy"}
               or (r["kind"] == "Service" and r["metadata"]["name"] in STORES)]
    claims = [claim(MSA, n) for n in platform.DATA_CHARTS] + [claim(OBS, n) for n in STORES]
    claims.append(claim(EVAL, settings["runtime"]["evaluation-runner"]["existingClaim"]))
    files = {p.relative_to(ROOT).as_posix(): p.read_bytes()
             for p in (ROOT / platform.official.UPSTREAM).rglob("*") if p.is_file()}
    upstream = []
    for profile, ns, name in (("qdrant", MSA, "govbiz-data-qdrant"), ("prefect", EVAL, "govbiz-evaluation-prefect"),
                              ("langfuse", OBS, "govbiz-observability")):
        sources = platform.official.sources(files, profile, "eks", REPO, name)
        docs = platform.official.render(ROOT, sources, ns)
        platform.official.check_fresh(profile, ns, docs, platform.index_inventory(storage),
                                      {row["metadata"]["name"] for row in secrets_rows}, "eks")
        upstream.extend(platform.project_and_application(name, ns, sources, platform.official.FRESH[profile]))
    gateway = platform.gateway_application(REPO, {"Deployment", "Service", "Ingress", "ConfigMap",
                                                 "HorizontalPodAutoscaler", "NetworkPolicy"})
    return {"secrets": secrets_rows, "claims": claims, "storage": storage, "bucket": [bucket_job(images["mc"])],
            "platform": list(databases(images)) + upstream, "gateway": gateway,
            "apps": gitops.application(settings=settings, first_run=first_run)}


def command(*args, data=None, timeout=90):
    # Avoid echoing manifests, environment or command stderr into logs.
    return subprocess.run(args, input=data, capture_output=True, check=True,
                          cwd=ROOT, text=True, timeout=timeout).stdout.strip()


def kube(*args, **kwargs):
    return command("kubectl", *args, **kwargs)


def wait_for(check, message, timeout=900):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(10)
    raise TimeoutError(message)


def create_once(row, installation):
    meta = row["metadata"]
    ns = ["-n", meta["namespace"]] if "namespace" in meta else []
    resource = row["kind"].lower() + "/" + meta["name"]
    existing = kube(*ns, "get", resource, "--ignore-not-found", "-o",
                    'go-template={{.metadata.uid}}:{{index .metadata.labels "govbiz.io/bootstrap"}}')
    if existing:
        if existing.partition(":")[2] != installation:
            raise ValueError("Unmanaged resource already exists: " + resource)
        return
    meta.setdefault("labels", {})["govbiz.io/bootstrap"] = installation
    kube(*ns, "create", "-f", "-", data=json.dumps(row))


def ready(rows):
    for row in rows:
        if row["kind"] != "Application":
            continue
        name = row["metadata"]["name"]
        status = json.loads(kube("-n", "argocd", "get", "application", name, "-o", "json")).get("status", {})
        if status.get("operationState", {}).get("phase") in ("Failed", "Error"):
            raise ValueError("Argo CD sync failed for " + name)
        if status.get("sync", {}).get("status") != "Synced" or status.get("health", {}).get("status") != "Healthy":
            return False
    return True


def install(stages, installation, argo, sha):
    # Never take ownership of a different cluster installation, even if the names match.
    for ns in (MSA, EVAL, OBS, "argocd"):
        create_once({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": ns}}, installation)
    storage = yaml.safe_load((EKS / "storage-class.yaml").read_text())
    create_once(storage, installation)
    print("Installing Argo CD Core and read-only release roles", flush=True)
    kube("-n", "argocd", "apply", "--server-side", "-f", "-", data=argo, timeout=240)
    kube("wait", "--for=condition=Established", "crd/applications.argoproj.io",
         "crd/appprojects.argoproj.io", "--timeout=120s", timeout=140)
    kube("apply", "--server-side", "-f", str(EKS / "argocd-config.yaml"))
    kube("apply", "--server-side", "-f", str(EKS / "release-rbac.yaml"))
    for resource in ("statefulset/argocd-application-controller", "deployment/argocd-repo-server"):
        kube("-n", "argocd", "rollout", "status", resource, "--timeout=300s", timeout=320)
    for stage, rows in stages.items():
        print("Preparing " + stage, flush=True)
        if stage in ("platform", "gateway", "apps"):
            check_source(sha)
        for row in rows:
            create_once(row, installation)
        if stage == "storage":
            for name in STORES:
                kube("-n", OBS, "rollout", "status", "statefulset/" + name, "--timeout=600s", timeout=620)
        elif stage == "bucket":
            kube("-n", OBS, "wait", "--for=condition=complete", "job/create-langfuse-bucket",
                 "--timeout=330s", timeout=350)
        elif stage in ("platform", "gateway"):
            wait_for(lambda rows=rows: ready(rows), "Check Argo CD " + stage)
        elif stage == "apps" and not ready(rows):
            dispatch("eks")
            wait_for(lambda rows=rows: ready(rows), "Check the EKS release and Argo CD", timeout=7200)


def check_source(sha):
    gate = gitops.release.gate
    fork = gitops.Fork(gitops.release.SOURCE)
    head = gate.api(f"repos/{fork.repository}/git/ref/heads/main")["object"]["sha"]
    if (head != sha or gate.ci_blocked_reason(sha, fork)
            or gate.api(f"repos/{fork.repository}/git/ref/heads/main")["object"]["sha"] != sha):
        raise ValueError("Use the latest main commit with successful required CI")


def dispatch(target):
    command("gh", "workflow", "run", "eks-release.yml", "--repo", gitops.release.SOURCE, "--ref", "main",
            "-f", "target=" + target)


def provision(config, account):
    if not re.fullmatch(r"[0-9]{12}", account) or gitops.release.aws("sts", "get-caller-identity")["Account"] != account:
        raise ValueError("Check the Sydney AWS account")
    if command("git", "remote", "get-url", "origin") not in (REPO, REPO.removesuffix(".git"),
                                                             "git@github.com:" + gitops.release.SOURCE + ".git"):
        raise ValueError("Use the selected deployment repository")
    if command("git", "status", "--porcelain", "--", "infrastructure", ".github/workflows"):
        raise ValueError("Use clean, committed deployment files")
    sha = command("git", "rev-parse", "HEAD")
    check_source(sha)
    argo = subprocess.check_output(["curl", "-fsSL", "--max-time", "90",
                                    "https://raw.githubusercontent.com/argoproj/argo-cd/v3.5.3/manifests/core-install.yaml"])
    if hashlib.sha256(argo).hexdigest() != ARGO_HASH:
        raise ValueError("Unexpected Argo CD Core checksum")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["KUBECONFIG"] = str(Path(tmp) / "config")
        command("aws", "eks", "update-kubeconfig", "--name", "govbiz-eks", "--region", "ap-southeast-2",
                "--kubeconfig", os.environ["KUBECONFIG"])
        for pool in ("application", "observability"):
            if not kube("get", "nodes", "-l", "govbiz.io/workload-pool=" + pool + ",govbiz.io/http-pool=shared",
                        "-o", "name"):
                raise ValueError("Missing labelled EKS nodes for " + pool)
        for prerequisite in ("csidriver/ebs.csi.aws.com", "ingressclass/alb", "apiservice/v1beta1.metrics.k8s.io"):
            kube("get", prerequisite)
        if command("helm", "version", "--template", "{{.Version}}") != platform.HELM_VERSION:
            raise ValueError("Use Helm " + platform.HELM_VERSION)
        enabled = command("gh", "variable", "get", "EKS_RELEASE_ENABLED", "--repo", gitops.release.SOURCE)
        if enabled != "true":
            raise ValueError("EKS_RELEASE_ENABLED is not true")
        tags = command("git", "ls-remote", "--refs", "--tags", "origin", "refs/tags/govbiz-eks/*")
        previous = [int(n) for n in re.findall(r"refs/tags/govbiz-eks/v1\.(\d+)\.\d+", tags)]
        stages = plan(config, max(previous, default=0) + 1)
        print("Checking approved platform tags and values branches", flush=True)
        dispatch("platform")

        def baseline():
            command("git", "fetch", "--tags", "origin", "refs/heads/deploy/values/*:refs/remotes/origin/deploy/values/*")
            try:
                verify_baseline(ROOT, sha, "eks", stages["platform"] + stages["gateway"])
            except (ValueError, subprocess.CalledProcessError):
                return False
            return True

        wait_for(baseline, "Check the platform-only workflow and published references")
        check_source(sha)
        installation = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()[:32]
        install(stages, installation, argo.decode(), sha)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--init", action="store_true")
    action.add_argument("--install", metavar="AWS_ACCOUNT_ID")
    args = parser.parse_args()
    if args.config.resolve().is_relative_to(ROOT) or args.config.is_symlink():
        raise ValueError("Keep the private configuration outside this repository")
    if args.init:
        with os.fdopen(os.open(args.config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
            json.dump(template(), out, indent=2)
        return
    if args.config.stat().st_mode & 0o077:
        raise ValueError("Restrict the input file to its owner (0600)")
    config = json.loads(args.config.read_text())
    if args.install:
        provision(config, args.install)
        print("Argo applications are synced and healthy. Web promotion was excluded.")
    else:
        print("Offline plan:", {name: len(rows) for name, rows in plan(config).items()})


if __name__ == "__main__":
    try:
        main()
    except (subprocess.SubprocessError, OSError, KeyError, ValueError, yaml.YAMLError) as error:
        print(str(error) if type(error) in (TimeoutError, ValueError) else type(error).__name__,
              file=sys.stderr)
        sys.exit(1)
