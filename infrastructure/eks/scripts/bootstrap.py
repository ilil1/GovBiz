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
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gitops
from infrastructure.gitops.scripts.argocd.registration_checks import ARGO, identity
from infrastructure.gitops.scripts.helm import official_charts as official
import yaml
from infrastructure.gitops.scripts.release.publication_inputs import HELM_VERSION
from infrastructure.gitops.scripts.release.platform_release import (
    DATA_CHARTS, OFFICIAL_APPS, FOUNDATION_BRANCH, FOUNDATION_PATH, RELEASE_RBAC_BRANCH, RELEASE_RBAC_PATH,
    ROLLOUTS_BRANCH, ROLLOUTS_PATH,
    GRAFANA_BRANCH, GRAFANA_PATH, PROMETHEUS_BRANCH, PROMETHEUS_PATH, publish_eks_source, verify_profiles,
)

ROOT = gitops.ROOT
FOUNDATION = ROOT / FOUNDATION_PATH
FOUNDATION_APP = "govbiz-eks-foundation"
REPO = gitops.Fork(gitops.release.SOURCE).url
MSA, OBS, EVAL = "govbiz-msa", "govbiz-observability", "govbiz-evaluation"
STORES = official.LANGFUSE_STORES
ARGO_CHART = ROOT / "infrastructure/gitops/official-charts/argo-cd"
HELM_PLUGINS = ROOT / "infrastructure/gitops/scripts/helm/plugins"
ARGO_RENDERER = "govbiz-argocd-eks"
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
    return {"external": dict.fromkeys(EXTERNAL, ""),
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


def registration_names(names):
    return [{"kind": kind, "metadata": {"name": name, "namespace": "argocd"}}
            for name in names for kind in ("AppProject", "Application")]


def index_inventory(rows):
    inventory = {}
    for row in rows:
        if row["kind"] == "Secret":
            raise ValueError("Do not export Secrets")
        key = identity(row)
        if key in inventory:
            raise ValueError("Duplicate cluster object")
        inventory[key] = row
    return inventory


def plan(config):
    if config.get("images"):
        raise ValueError("Remove bootstrap images after checking the pinned images in the EKS values files")
    settings = gitops.read_settings()
    secrets_rows = list(secret_objects(config, settings))
    claims = list(yaml.safe_load_all((FOUNDATION / "claims.yaml").read_text()))
    expected = {(MSA, name) for name in DATA_CHARTS} | {(OBS, name) for name in STORES}
    expected.add((EVAL, settings["runtime"]["evaluation-runner"]["existingClaim"]))
    inventory = index_inventory(claims)
    if set(inventory) != {(ns, "PersistentVolumeClaim", name) for ns, name in expected}:
        raise ValueError("EKS claims do not match chart and runner references")
    names = ["govbiz-data-" + profile for profile in DATA_CHARTS]
    secret_names = {row["metadata"]["name"] for row in secrets_rows}
    for profile, namespace in (("qdrant", MSA), ("prefect", EVAL), ("langfuse", OBS)):
        official.check_inventory(profile, namespace, inventory, secret_names, "eks")
        names.append(OFFICIAL_APPS[profile])
    return {"secrets": secrets_rows, "claims": claims,
            "platform": registration_names(names), "gateway": registration_names(["govbiz-api-gateway"]),
            "apps": registration_names(gitops.APPS.values())}


def command(*args, data=None, timeout=90, env=None):
    # Avoid echoing manifests, environment or command stderr into logs.
    return subprocess.run(args, input=data, capture_output=True, check=True,
                          cwd=ROOT, text=True, timeout=timeout, env=env).stdout.strip()


def kube(*args, **kwargs):
    return command("kubectl", *args, **kwargs)


def wait_for(check, message, timeout=900):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(10)
    raise TimeoutError(message)


def needs_creation(row, installation):
    meta = row["metadata"]
    ns = ["-n", meta["namespace"]] if "namespace" in meta else []
    resource = row["kind"].lower() + "/" + meta["name"]
    existing = kube(*ns, "get", resource, "--ignore-not-found", "-o",
                    'go-template={{.metadata.uid}}:{{index .metadata.labels "govbiz.io/bootstrap"}}')
    if existing:
        if existing.partition(":")[2] != installation:
            raise ValueError("Unmanaged resource already exists: " + resource)
        return False
    return True


def create_once(row, installation):
    if not needs_creation(row, installation):
        return
    meta = row["metadata"]
    ns = ["-n", meta["namespace"]] if "namespace" in meta else []
    meta.setdefault("labels", {})["govbiz.io/bootstrap"] = installation
    kube(*ns, "create", "-f", "-", data=json.dumps(row))


AUTOSCALER = ROOT / official.UPSTREAM / "cluster-autoscaler"
REGISTRATION_PATHS = {"foundation": "foundation", "release-rbac": "release-rbac", "platform": "platform", "gateway": "gateway", **{n: "services/" + n for n in gitops.ORDER},
                      "autoscaler": "platform/cluster-autoscaler", "grafana": "platform/grafana",
                      "rollouts": "platform/argo-rollouts", "prometheus": "platform/prometheus"}


def registration_state(row, installation):
    """Only resume an interrupted create from this installation, never adopt by name."""
    resource = row["kind"].lower() + "/" + row["metadata"]["name"]
    raw = kube("-n", "argocd", "get", resource, "--ignore-not-found", "--show-managed-fields", "-o", "json")
    if not raw:
        return None
    current = json.loads(raw)
    meta = current["metadata"]
    owner = meta.get("labels", {}).get("govbiz.io/bootstrap")
    if meta.get("deletionTimestamp"):
        raise ValueError("Registration is being deleted: " + resource)
    if owner == installation:
        return "registered"
    # A timeout can happen after the API accepted create but before the label patch.
    if owner is not None or not any(
        entry.get("manager") == "govbiz-bootstrap-" + installation
        and entry.get("operation") == "Update" and not entry.get("subresource")
        and "f:spec" in entry.get("fieldsV1", {})
        for entry in meta.get("managedFields", [])
    ):
        raise ValueError("Unmanaged resource already exists: " + resource)
    return current


def finish_registration(row, current, installation):
    meta = current["metadata"]
    # Both preconditions must still hold if the object changed since the GET.
    update = {"metadata": {"uid": meta["uid"], "resourceVersion": meta["resourceVersion"],
                           "labels": {"govbiz.io/bootstrap": installation}}}
    resource = row["kind"].lower() + "/" + row["metadata"]["name"]
    kube("-n", "argocd", "patch", resource, "--type=merge", "-p", json.dumps(update))


def create_registrations(stage, rows, installation):
    # Read the entire stage before the first write. A concurrent create must fail.
    states = [registration_state(row, installation) for row in rows]
    path = ARGO / "applications" / "eks" / REGISTRATION_PATHS[stage]
    if all(state is None for state in states):
        kube("-n", "argocd", "create", "-k", str(path), "--field-manager=govbiz-bootstrap-" + installation)
        states = [registration_state(row, installation) for row in rows]
        if None in states:
            raise ValueError("Incomplete registration: " + stage)
    elif None in states:
        # Only interrupted stages need individual manifests for missing objects.
        documents = yaml.safe_load_all(kube("kustomize", str(path)))
        retry = {(doc["kind"], doc["metadata"]["namespace"], doc["metadata"]["name"]): doc
                 for doc in documents}
    for row, state in zip(rows, states, strict=True):
        if state is None:
            # A partial retry must not submit the whole directory again.
            create_once(retry[row["kind"], "argocd", row["metadata"]["name"]], installation)
        elif state != "registered":
            finish_registration(row, state, installation)


def ready(rows, revision=None, *, pending_claims=False):
    for row in rows:
        if row["kind"] != "Application":
            continue
        name = row["metadata"]["name"]
        app = json.loads(kube("-n", "argocd", "get", "application", name, "-o", "json"))
        if app.get("operation"):
            return False
        status = app.get("status", {})
        phase = status.get("operationState", {}).get("phase")
        if phase in ("Failed", "Error"):
            raise ValueError("Argo CD sync failed for " + name)
        if (name.startswith("govbiz-data-") or name in OFFICIAL_APPS.values()
                or name in gitops.APPS.values() or name in ("govbiz-api-gateway", "govbiz-cluster-autoscaler",
                                                            "govbiz-argo-rollouts", "govbiz-grafana",
                                                            "govbiz-prometheus")) and phase != "Succeeded":
            return False
        if isinstance(revision, list):
            if status.get("sync", {}).get("revisions") != revision:
                return False
        elif revision and status.get("sync", {}).get("revision") != revision:
            return False
        # WaitForFirstConsumer keeps claims Pending until the platform Pods are scheduled.
        health = status.get("health", {}).get("status")
        if status.get("sync", {}).get("status") != "Synced" or not (
            health == "Healthy" or (pending_claims and health == "Progressing")
        ):
            return False
    return True


def latest_release():
    refs = command("git", "ls-remote", "--refs", "--tags", "origin", "refs/tags/govbiz-eks/*")
    versions = {}
    for line in refs.splitlines():
        revision, ref = line.split()
        match = re.fullmatch(r"refs/tags/govbiz-eks/v1\.([1-9][0-9]*)\.([1-9][0-9]*)", ref)
        if not match or not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("Unexpected EKS release tag")
        versions[tuple(map(int, match.groups()))] = (ref, revision)
    return versions[max(versions)] if versions else None


def start_bootstrap():
    repo = gitops.release.SOURCE
    result = command("gh", "api", "--method", "POST", "-H", "X-GitHub-Api-Version: 2026-03-10",
                     f"repos/{repo}/actions/workflows/eks-release.yml/dispatches",
                     "-f", "ref=main", "-f", "inputs[target]=bootstrap")
    return json.loads(result)["workflow_run_id"]


def check_bootstrap_run(run_id, sha):
    path = f"repos/{gitops.release.SOURCE}/actions/runs/{run_id}"
    run = json.loads(command("gh", "api", path))
    if run["head_sha"] != sha or run["status"] == "completed" or run["run_attempt"] != 1:
        raise ValueError("Inspect the first EKS release run " + str(run_id))
    return path


def wait_for_initial_publication(sha, run_id):
    print("Checking approved platform tags and values branches", flush=True)
    if run_id is not None:
        # Old tags may already match. Require this run's platform-publish job, not the entire workflow.
        def published():
            path = check_bootstrap_run(run_id, sha)
            jobs = json.loads(command("gh", "api", path + "/jobs"))["jobs"]
            for job in jobs:
                if job["name"] == "platform-publish" and job["status"] == "completed":
                    if job["conclusion"] != "success":
                        raise ValueError("Platform publication failed")
                    return True
            return False

        wait_for(published, "Check first platform publication")

    branches = {}
    for profile in OFFICIAL_APPS:
        lock = ROOT / official.UPSTREAM / profile / "chart.lock.yaml"
        branches[profile] = official.branch(profile, "eks", yaml.safe_load(lock.read_text())["version"])

    def baseline():
        command("git", "fetch", "--tags", "origin", "refs/heads/deploy/values/*:refs/remotes/origin/deploy/values/*")
        try:
            verify_profiles(ROOT, sha, "eks", {*DATA_CHARTS, *branches, "api-gateway"}, branches)
        except (ValueError, subprocess.CalledProcessError):
            return False
        return True

    wait_for(baseline, "Check published platform references")
    check_source(sha)


def first_release(sha, account, run_id):
    tag = gitops.release_tag(run_id, 1)
    ref = "refs/tags/" + tag

    def published():
        check_bootstrap_run(run_id, sha)
        latest = latest_release()
        return latest if latest and latest[0] == ref else None

    wait_for(published, "Check the first EKS release " + str(run_id), timeout=7200)
    command("git", "fetch", "--no-tags", "origin", ref)
    revision = command("git", "rev-parse", "FETCH_HEAD")
    record = json.loads(command("git", "show", revision + ":release-record.json"))
    gitops.validate_record(record, sha, {"AWS_ACCOUNT_ID": account, "AWS_REGION": "ap-southeast-2",
                                         "EKS_CLUSTER_NAME": "govbiz-eks"})
    check_source(sha)
    if record["tag"] != tag or latest_release() != (ref, revision):
        raise ValueError("First EKS release changed before registration")
    if record["selection"]["deploy"] != list(gitops.ORDER):
        raise ValueError("First release must include all services")
    def pointers_ready():
        if check_service_tags(revision, tag):
            return True
        check_bootstrap_run(run_id, sha)
        return False

    wait_for(pointers_ready, "Check initial service tags")
    check_source(sha)
    return revision


def check_service_tags(revision, tag):
    version = tag.removeprefix(gitops.TAG_PREFIX)
    refs = [f"refs/tags/{name}/{version}" for name in gitops.APPS.values()]
    output = command("git", "ls-remote", "--refs", "origin", *refs)
    if not output:
        return False
    if sorted(line.split() for line in output.splitlines()) != sorted([[revision, ref] for ref in refs]):
        raise ValueError("Verify all five service tags before registration")
    return True


def check_release_roles(*, required):
    for row in yaml.safe_load_all((ARGO / "release-rbac/release-rbac.yaml").read_text()):
        ns, kind, name = identity(row)
        raw = kube("-n", ns, "get", kind.lower(), name, "--ignore-not-found", "-o", "json")
        if not raw and not required:
            continue
        if not raw:
            raise ValueError(f"Missing release {kind} in {ns}")
        live = json.loads(raw)
        meta = live["metadata"]
        owner = meta.get("annotations", {}).get("argocd.argoproj.io/tracking-id", "")
        if (meta.get("deletionTimestamp") or (owner and not owner.startswith("govbiz-eks-release:"))
                or any(live.get(k) != row.get(k) for k in ("rules", "roleRef", "subjects"))):
            raise ValueError(f"Conflicting release {kind} in {ns}")


def sync_release_rbac(installation, sha):
    rows = registration_names(["govbiz-eks-release"])
    states = [registration_state(row, installation) for row in rows]
    if states[1] is None:
        check_release_roles(required=False)
    check_source(sha)
    revision = publish_eks_source(ROOT, "origin", sha, lambda: check_source(sha),
                                  RELEASE_RBAC_BRANCH, RELEASE_RBAC_PATH)
    if states != ["registered", "registered"]:
        create_registrations("release-rbac", rows, installation)
    wait_for(lambda: ready(rows, revision), "Check CodeBuild read-only RBAC before release")
    check_release_roles(required=True)
    check_source(sha)


def check_foundation(claims, installation, *, registered, required=False):
    namespaces = list(yaml.safe_load_all((FOUNDATION / "namespaces.yaml").read_text()))
    storage = yaml.safe_load((FOUNDATION / "storage-class.yaml").read_text())
    for row in [*namespaces, storage, *claims]:
        meta = row["metadata"]
        ns = ["-n", meta["namespace"]] if "namespace" in meta else []
        resource = row["kind"].lower() + "/" + meta["name"]
        raw = kube(*ns, "get", resource, "--ignore-not-found", "-o", "json")
        if not raw:
            if required:
                raise ValueError("Missing foundation resource: " + resource)
            continue
        live = json.loads(raw)
        current = live["metadata"]
        owner = current.get("labels", {}).get("govbiz.io/bootstrap")
        tracking = current.get("annotations", {}).get("argocd.argoproj.io/tracking-id", "")
        group = row["apiVersion"].partition("/")[0] if "/" in row["apiVersion"] else ""
        # Cluster-scoped tracking IDs may use the Application destination namespace.
        scopes = [meta["namespace"]] if ns else ["", MSA]
        managed = registered and tracking in {
            f"{FOUNDATION_APP}:{group}/{row['kind']}:{scope}/{meta['name']}" for scope in scopes
        }
        if (current.get("deletionTimestamp") or owner not in (None, installation)
                or (tracking and not managed) or (owner != installation and not managed)
                or (required and not managed)):
            raise ValueError("Unmanaged or deleting foundation resource: " + resource)
        if row["kind"] == "StorageClass":
            if any(live.get(key) != row[key] for key in (
                "provisioner", "parameters", "reclaimPolicy", "volumeBindingMode", "allowVolumeExpansion"
            )):
                raise ValueError("Conflicting StorageClass configuration")
        elif row["kind"] == "PersistentVolumeClaim":
            spec = live["spec"]
            size = spec["resources"]["requests"]["storage"]
            desired = row["spec"]["resources"]["requests"]["storage"]
            if size != desired and (required or not re.fullmatch(r"[0-9]+Gi", size)
                                    or not re.fullmatch(r"[0-9]+Gi", desired)
                                    or int(size[:-2]) >= int(desired[:-2])):
                raise ValueError("Unexpected PVC capacity: " + resource)
            if (any(spec.get(key) != row["spec"][key] for key in ("storageClassName", "accessModes"))
                    or spec.get("volumeMode", "Filesystem") != "Filesystem"
                    or live.get("status", {}).get("phase") == "Lost"):
                raise ValueError("Conflicting PVC in " + meta["namespace"] + ": " + resource)


def sync_foundation(stages, installation, sha):
    rows = registration_names([FOUNDATION_APP])
    states = [registration_state(row, installation) for row in rows]
    check_foundation(stages["claims"], installation, registered=states[1] is not None)
    check_source(sha)
    revision = publish_eks_source(ROOT, "origin", sha, lambda: check_source(sha),
                                  FOUNDATION_BRANCH, FOUNDATION_PATH)
    if states != ["registered", "registered"]:
        create_registrations("foundation", rows, installation)
    wait_for(lambda: ready(rows, revision, pending_claims=True), "Check EKS namespaces, storage and PVCs")
    check_foundation(stages["claims"], installation, registered=True, required=True)


def register_platform(stages, installation, sha, account, run_id):
    groups = ("platform", "gateway")
    rows = [row for group in groups for row in stages[group]]
    apps = [row for row in rows if row["kind"] == "Application"]

    with ThreadPoolExecutor(max_workers=len(apps)) as pool:
        # Check both groups before either writes. Each create still checks for races.
        checks = [pool.submit(registration_state, row, installation) for row in rows]
        for check in checks:
            check.result()
        check_source(sha)
        registrations = [pool.submit(create_registrations, group, stages[group], installation)
                         for group in groups]
        for registration in registrations:
            registration.result()

        started = time.monotonic()
        gateway_deadline = started + gitops.PLATFORM_SYNC_TIMEOUT
        gateway_seen = False

        def all_ready():
            nonlocal gateway_seen
            pending = {app["metadata"]["name"]: pool.submit(ready, [app]) for app in apps}
            results = {name: task.result() for name, task in pending.items()}
            gateway_ready = results[gitops.GATEWAY_APP]
            if (not gateway_seen or not gateway_ready) and time.monotonic() >= gateway_deadline:
                raise TimeoutError("Check Argo CD gateway")
            gateway_seen = gateway_ready
            return all(results.values())

        wait_for(all_ready, "Check Argo CD platform and gateway", timeout=gitops.LANGFUSE_SYNC_TIMEOUT)
        check_source(sha)
        if run_id is None:
            return None
        # Publication and recovery can each take time. Recheck both before proceeding.
        while True:
            revision = first_release(sha, account, run_id)
            if all_ready():
                return revision
            remaining = started + gitops.LANGFUSE_SYNC_TIMEOUT - time.monotonic()
            wait_for(all_ready, "Recheck Argo CD platform and gateway", timeout=remaining)


def register_services(installation, revision):
    pairs = {service: registration_names([name]) for service, name in gitops.APPS.items()}

    def register(service):
        create_registrations(service, pairs[service], installation)

    def synced(service):
        return ready(pairs[service], revision)

    with ThreadPoolExecutor(max_workers=len(gitops.HTTP_SERVICES)) as pool:
        registrations = [pool.submit(register, service) for service in gitops.HTTP_SERVICES]
        for registration in registrations:
            registration.result()

        def all_ready():
            # Read all four again on every poll, including previously healthy services.
            results = list(pool.map(synced, gitops.HTTP_SERVICES))
            return all(results)

        wait_for(all_ready, "Check Argo CD HTTP services", timeout=7200)

    register(gitops.RUNNER)
    wait_for(lambda: synced(gitops.RUNNER), "Check Argo CD " + gitops.APPS[gitops.RUNNER], timeout=7200)


RELIABILITY = ROOT / "infrastructure/gitops/reliability/eks"


def archive_objects(account):
    if not re.fullmatch(r"[0-9]{12}", account):
        raise ValueError("Invalid archive account")
    script = (RELIABILITY / "mysql.py").read_text()
    key = "mysql-archive-" + hashlib.sha256(script.encode()).hexdigest()[:12]
    for name in ("mysql-archive", "mysql-restore"):
        yield {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": name, "namespace": MSA}}
    yield {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": key, "namespace": MSA},
           "immutable": True, "data": {"mysql.py": script}}
    for offset, service in enumerate(("core", "catalog", "ops")):
        host = service + "-mysql"
        name = host + "-archive"
        meta = {"name": name, "namespace": MSA}
        yield {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": dict(meta),
               "spec": {"storageClassName": "govbiz-ebs-gp3", "accessModes": ["ReadWriteOnce"],
                        "resources": {"requests": {"storage": "50Gi"}}}}
        cron = yaml.safe_load((RELIABILITY / "backup.yaml").read_text())
        cron["metadata"] = meta
        cron["spec"]["schedule"] = f"{offset * 3}-59/10 * * * *"
        pod = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        volumes = {item["name"]: item for item in pod["volumes"]}
        volumes["archive"]["persistentVolumeClaim"]["claimName"] = name
        volumes["scripts"]["configMap"]["name"] = key
        env = {e["name"]: e for e in pod["initContainers"][0]["env"]}
        env["SCHEMA"]["value"] = "govbiz_" + service
        env["MYSQL_HOST"]["value"] = host
        env["MYSQL_ROOT_PASSWORD"]["valueFrom"]["secretKeyRef"]["name"] = host + "-runtime"
        dest = next(e for e in pod["containers"][0]["env"] if e["name"] == "DEST")
        dest["value"] = f"s3://govbiz-eks-mysql-{account}-ap-southeast-2/mysql/{service}"
        yield cron


def check_reliability_prerequisites(account):
    for service in gitops.CANARY_SERVICES:
        if kube("-n", MSA, "get", "deployment/" + service, "--ignore-not-found", "-o", "name"):
            raise ValueError(f"Migrate the existing {service} Deployment before enabling Rollouts")
    region = "ap-southeast-2"
    command("aws", "s3api", "head-bucket", "--bucket", f"govbiz-eks-mysql-{account}-{region}",
            "--expected-bucket-owner", account, "--region", region)
    cluster = ("--cluster-name", "govbiz-eks", "--region", region)
    agent = json.loads(command("aws", "eks", "describe-addon", *cluster, "--addon-name",
                               "eks-pod-identity-agent", "--output", "json"))
    if agent["addon"]["status"] != "ACTIVE":
        raise ValueError("Wait for the Pod Identity agent")
    for service in ("mysql-archive", "mysql-restore"):
        associations = json.loads(command("aws", "eks", "list-pod-identity-associations", *cluster,
                                          "--namespace", MSA, "--service-account", service, "--output", "json"))
        if not associations["associations"]:
            raise ValueError("Install the Pod Identity for " + service)


ROLLOUTS_CRDS = tuple("crd/" + name + ".argoproj.io" for name in (
    "rollouts", "analysistemplates", "analysisruns", "clusteranalysistemplates", "experiments",
))


def install_rollouts(installation, sha):
    rows = registration_names(["govbiz-argo-rollouts"])
    states = [registration_state(row, installation) for row in rows]
    if states[1] is None:
        # The raw upstream Deployment uses a different immutable selector. Never replace it.
        for scope, resources in (
            (("-n", "argo-rollouts"), ("deployment/argo-rollouts", "serviceaccount/argo-rollouts",
                                      "service/argo-rollouts-metrics", "configmap/argo-rollouts-config",
                                      "secret/argo-rollouts-notification-secret")),
            ((), (*ROLLOUTS_CRDS, "clusterrolebinding/argo-rollouts", "clusterrole/argo-rollouts",
                  *("clusterrole/argo-rollouts-aggregate-to-" + role for role in ("admin", "edit", "view")))),
        ):
            for resource in resources:
                if kube(*scope, "get", resource, "--ignore-not-found", "-o", "name"):
                    raise ValueError("Unmanaged Argo Rollouts resource: " + resource)
    check_source(sha)
    create_once({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "argo-rollouts"}}, installation)
    revision = publish_eks_source(ROOT, "origin", sha, lambda: check_source(sha),
                                  ROLLOUTS_BRANCH, ROLLOUTS_PATH)
    if states != ["registered", "registered"]:
        create_registrations("rollouts", rows, installation)
    version = yaml.safe_load((ROOT / ROLLOUTS_PATH / "chart.lock.yaml").read_text())["version"]
    wait_for(lambda: ready(rows, [version, revision]), "Check Argo Rollouts sync")
    kube("wait", "--for=condition=Established", *ROLLOUTS_CRDS, "--timeout=120s", timeout=140)
    kube("-n", "argo-rollouts", "rollout", "status", "deployment/argo-rollouts", "--timeout=300s", timeout=320)


def install_prometheus(installation, sha):
    rows = registration_names(["govbiz-prometheus"])
    states = [registration_state(row, installation) for row in rows]
    if states[1] is None:
        # Only the existing Service and discovery permissions have names in common.
        for kind in ("service", "serviceaccount", "role", "rolebinding"):
            resource = kind + "/core-prometheus"
            raw = kube("-n", MSA, "get", resource, "--ignore-not-found", "-o", "json")
            if not raw:
                continue
            meta = json.loads(raw)["metadata"]
            if (meta.get("labels", {}).get("govbiz.io/bootstrap") != installation
                    or meta.get("deletionTimestamp")
                    or meta.get("annotations", {}).get("argocd.argoproj.io/tracking-id")):
                raise ValueError("Unmanaged Prometheus resource: " + resource)
        for resource in ("deployment/govbiz-prometheus", "configmap/govbiz-prometheus"):
            if kube("-n", MSA, "get", resource, "--ignore-not-found", "-o", "name"):
                raise ValueError("Unmanaged Prometheus resource: " + resource)
    check_source(sha)
    revision = publish_eks_source(ROOT, "origin", sha, lambda: check_source(sha),
                                  PROMETHEUS_BRANCH, PROMETHEUS_PATH)
    if states != ["registered", "registered"]:
        create_registrations("prometheus", rows, installation)
    version = yaml.safe_load((ROOT / PROMETHEUS_PATH / "chart.lock.yaml").read_text())["version"]
    wait_for(lambda: ready(rows, [version, revision]), "Check Prometheus chart and discovery sync")


def install_archive(installation, account):
    for row in archive_objects(account):
        if row["kind"] == "CronJob" and not needs_creation(row, installation):
            row["metadata"]["labels"] = {"govbiz.io/bootstrap": installation}
            kube("-n", MSA, "apply", "--server-side", "-f", "-", data=json.dumps(row))
        else:
            create_once(row, installation)


def argocd_chart_args():
    lock = yaml.safe_load((ARGO_CHART / "chart.lock.yaml").read_text())
    archive = ARGO_CHART / f"argo-cd-{lock['version']}.tgz"
    if hashlib.sha256(archive.read_bytes()).hexdigest() != lock["sha256"]:
        raise ValueError("Unexpected Argo CD chart checksum")
    return ("argocd", str(archive), "--namespace", "argocd",
            "--values", str(ARGO_CHART / "eks/values.yaml"),
            "--post-renderer", ARGO_RENDERER,
            "--post-renderer-args", str(HELM_PLUGINS / ARGO_RENDERER / "render.py"))


def argocd_helm_env():
    # Scope the post-renderer to this Helm invocation and reuse bootstrap's PyYAML interpreter.
    env = {k: v for k, v in os.environ.items() if not k.startswith("HELM_KUBE")}
    return {**env, "HELM_PLUGINS": str(HELM_PLUGINS), "HELM_DRIVER": "secret",
            "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]}


def install_argocd(installation):
    args = argocd_chart_args()
    env = argocd_helm_env()
    if command("helm", "version", "--template", "{{.Version}}", env=env) != HELM_VERSION:
        raise ValueError(f"Use Helm {HELM_VERSION} for the Argo CD post-renderer")
    create_once({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "argocd"}}, installation)
    owner = "govbiz.io/bootstrap=" + installation
    lookup = ("helm", "list", "-n", "argocd", "--filter", "^argocd$", "--short")
    if command(*lookup, env=env) and command(*lookup, "--selector", owner, env=env) != "argocd":
        raise ValueError("Refusing to replace a foreign Argo CD Helm release")
    # No --take-ownership or force replacement of a non-Helm Core installation.
    command("helm", "upgrade", "--install", *args, "--labels", owner,
            "--server-side=true", "--wait", "--timeout", "5m", env=env, timeout=360)
    kube("wait", "--for=condition=Established", "crd/applications.argoproj.io",
         "crd/applicationsets.argoproj.io", "crd/appprojects.argoproj.io", "--timeout=120s", timeout=140)
    for resource in ("statefulset/argocd-application-controller", "deployment/argocd-repo-server",
                     "deployment/argocd-server"):
        kube("-n", "argocd", "rollout", "status", resource, "--timeout=300s", timeout=320)


def install(stages, installation, sha, account):
    install_argocd(installation)
    # Private repositories must be accessible before the first Argo sync.
    for row in stages["secrets"]:
        if row["metadata"]["namespace"] == "argocd":
            create_once(row, installation)
    sync_foundation(stages, installation, sha)
    for row in stages["secrets"]:
        if row["metadata"]["namespace"] != "argocd":
            create_once(row, installation)
    check_source(sha)
    sync_release_rbac(installation, sha)
    # Check every owner before dispatch. Any application may have registered first.
    existing = False
    for row in stages["apps"]:
        state = registration_state(row, installation)
        if row["kind"] == "Application" and state is not None:
            existing = True
    install_rollouts(installation, sha)
    if existing:
        dispatch("platform")
        run_id = None
    else:
        run_id = start_bootstrap()
    wait_for_initial_publication(sha, run_id)
    revision = register_platform(stages, installation, sha, account, run_id)
    install_prometheus(installation, sha)
    register_services(installation, revision)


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
        enabled = command("gh", "variable", "get", "EKS_RELEASE_ENABLED", "--repo", gitops.release.SOURCE)
        if enabled != "true":
            raise ValueError("EKS_RELEASE_ENABLED is not true")
        stages = plan(config)
        installation = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()[:32]
        check_reliability_prerequisites(account)
        installed = core_installed(stages, installation)
        if not installed:
            install(stages, installation, sha, account)
        else:
            sync_foundation(stages, installation, sha)
            sync_release_rbac(installation, sha)
            install_rollouts(installation, sha)
            # Allow the new Pod label in Grafana before switching a running Service.
            install_grafana(installation, sha)
            install_prometheus(installation, sha)
        install_archive(installation, account)
        install_autoscaler(installation, sha, account)
        if not installed:
            install_grafana(installation, sha)


def install_grafana(installation, sha):
    rows = registration_names(["govbiz-grafana"])
    states = [registration_state(row, installation) for row in rows]
    if states[1] is None:
        for resource in ("deployment/govbiz-grafana", "service/govbiz-grafana", "configmap/govbiz-grafana",
                         "configmap/govbiz-canary-dashboard", "networkpolicy/govbiz-grafana"):
            if kube("-n", MSA, "get", resource, "--ignore-not-found", "-o", "name"):
                raise ValueError("Unmanaged Grafana resource: " + resource)
    check_source(sha)
    revision = publish_eks_source(ROOT, "origin", sha, lambda: check_source(sha), GRAFANA_BRANCH, GRAFANA_PATH)
    create_once({"apiVersion": "v1", "kind": "Secret",
                 "metadata": {"name": "govbiz-grafana-admin", "namespace": MSA},
                 "stringData": {"admin-user": "admin", "admin-password": secrets.token_urlsafe(32)}}, installation)
    if states != ["registered", "registered"]:
        create_registrations("grafana", rows, installation)
    version = yaml.safe_load((ROOT / GRAFANA_PATH / "chart.lock.yaml").read_text())["version"]
    wait_for(lambda: ready(rows, [version, revision]), "Check Grafana chart and dashboard sync")


def core_installed(stages, installation):
    # Resume without applying Argo Core again or dispatching another release.
    for row in stages["secrets"]:
        if needs_creation(row, installation):
            return False
    for stage in ("platform", "gateway", "apps"):
        rows = stages[stage]
        if any(registration_state(row, installation) != "registered" for row in rows):
            return False
        if not ready(rows):
            return False
    return True


def autoscaler_pending(account):
    def aws(service, operation, *args):
        return gitops.release.aws(service, operation, *args, "--region", "ap-southeast-2")

    cluster = ("--cluster-name", "govbiz-eks")
    if "eks-pod-identity-agent" not in aws("eks", "list-addons", *cluster)["addons"]:
        return "eks-pod-identity-agent missing"
    agent = aws("eks", "describe-addon", *cluster, "--addon-name", "eks-pod-identity-agent")
    if agent["addon"]["status"] != "ACTIVE":
        return "Pod Identity agent not active"
    links = aws("eks", "list-pod-identity-associations", *cluster, "--namespace", "kube-system",
                "--service-account", "cluster-autoscaler")["associations"]
    if not links:
        return "missing kube-system/cluster-autoscaler Pod Identity"
    if len(links) != 1:
        raise ValueError("Ambiguous Autoscaler Pod Identity")
    link = aws("eks", "describe-pod-identity-association", *cluster,
               "--association-id", links[0]["associationId"])["association"]
    if (link["namespace"] != "kube-system" or link["serviceAccount"] != "cluster-autoscaler"
            or not link["roleArn"].startswith(f"arn:aws:iam::{account}:role/")):
        raise ValueError("Unexpected Autoscaler Pod Identity")
    groups = aws("eks", "list-nodegroups", *cluster)["nodegroups"]
    if not {"application", "observability"} <= set(groups):
        return "missing expected managed node groups"
    tags = yaml.safe_load((AUTOSCALER / "eks/values.yaml").read_text())["autoDiscovery"]["tags"]
    required = dict(tag.split("=", 1) for tag in tags)
    for pool, maximum in (("application", 2), ("observability", 1)):
        group = aws("eks", "describe-nodegroup", *cluster, "--nodegroup-name", pool)["nodegroup"]
        size = group["scalingConfig"]
        if group["status"] != "ACTIVE" or (size["minSize"], size["maxSize"]) != (1, maximum):
            return f"{pool} must be ACTIVE with min=1 max={maximum}"
        names = {item["name"] for item in group["resources"]["autoScalingGroups"]}
        if not names:
            return f"missing {pool} ASG"
        live = aws("autoscaling", "describe-auto-scaling-groups",
                   "--auto-scaling-group-names", *sorted(names))["AutoScalingGroups"]
        if {item["AutoScalingGroupName"] for item in live} != names:
            return f"missing {pool} ASG metadata"
        for item in live:
            actual = {tag["Key"]: tag["Value"] for tag in item["Tags"]}
            if required.items() <= actual.items():
                if pool != "application":
                    raise ValueError("Autoscaler discovery tags on observability ASG")
            elif pool == "application":
                return "missing Autoscaler discovery tags on application ASG"
    return None


def check_autoscaler_conflicts():
    # Before Application creation none of its six resources should exist.
    for kind in ("Deployment", "ServiceAccount", "Role", "ClusterRole", "RoleBinding", "ClusterRoleBinding"):
        namespace = [] if kind.startswith("Cluster") else ["-n", "kube-system"]
        if kube(*namespace, "get", kind.lower(), "cluster-autoscaler", "--ignore-not-found", "-o", "name"):
            raise ValueError("Unmanaged Autoscaler resource: " + kind)


def install_autoscaler(installation, sha, account):
    rows = registration_names(["govbiz-cluster-autoscaler"])
    states = [registration_state(row, installation) for row in rows]
    if states[1] is None:
        try:
            reason = autoscaler_pending(account)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            raise ValueError("AWS Autoscaler checks failed; verify read permissions and connectivity") from error
        if reason:
            print(f"Cluster Autoscaler deferred: {reason}. Repeat --install after AWS setup.", file=sys.stderr)
            return
        version = yaml.safe_load((AUTOSCALER / "chart.lock.yaml").read_text())["version"]
        name = "cluster-autoscaler"
        branch = official.branch(name, "eks", version)
        command("git", "fetch", "--tags", "origin", f"refs/heads/{branch}:refs/remotes/origin/{branch}")
        verify_profiles(ROOT, sha, "eks", {name}, {name: branch})
        check_source(sha)
        check_autoscaler_conflicts()
        check_source(sha)
    if states != ["registered", "registered"]:
        create_registrations("autoscaler", rows, installation)
    wait_for(lambda: ready(rows), "Check Cluster Autoscaler synchronization",
             timeout=gitops.PLATFORM_SYNC_TIMEOUT)
    live = json.loads(kube("-n", "kube-system", "get", "deployment", "cluster-autoscaler", "-o", "json"))
    check_autoscaler_probe(live)
    print("Cluster Autoscaler synced and healthy.")


def check_autoscaler_probe(live):
    name = "cluster-autoscaler"
    metadata = live.get("metadata", {})
    pod = live.get("spec", {}).get("template", {}).get("spec", {})
    containers = pod.get("containers") or []
    container = containers[0] if len(containers) == 1 else {}
    port = (container.get("ports") or [{}])[0]
    probe = container.get("livenessProbe", {})
    http = probe.get("httpGet", {})
    timing = (probe.get("initialDelaySeconds", 0), probe.get("periodSeconds", 10))
    if (live.get("kind") != "Deployment" or metadata.get("namespace") != "kube-system"
            or metadata.get("name") != name or metadata.get("deletionTimestamp") is not None
            or pod.get("serviceAccountName") != name or container.get("name") != name
            or port.get("containerPort") != 8085 or http.get("path") != "/health-check"
            or port.get("name") or http.get("port") != 8085 or timing != (0, 10)):
        raise ValueError("Check the Autoscaler Deployment, ServiceAccount and health probe")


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
        print("Core EKS applications synced and healthy. Web promotion was excluded.")
    else:
        print("Offline plan:", {name: len(rows) for name, rows in plan(config).items()})


if __name__ == "__main__":
    try:
        main()
    except (subprocess.SubprocessError, OSError, KeyError, ValueError, yaml.YAMLError) as error:
        print(str(error) if type(error) in (TimeoutError, ValueError) else type(error).__name__,
              file=sys.stderr)
        sys.exit(1)
