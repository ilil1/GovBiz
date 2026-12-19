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
from infrastructure.gitops.scripts.argocd.registration_checks import ARGO, identity
from infrastructure.gitops.scripts.helm import official_charts as official
import yaml
from infrastructure.gitops.scripts.release.platform_release import DATA_CHARTS, verify_profiles

ROOT = gitops.ROOT
EKS = ROOT / "infrastructure/eks"
REPO = gitops.Fork(gitops.release.SOURCE).url
MSA, OBS, EVAL = "govbiz-msa", "govbiz-observability", "govbiz-evaluation"
STORES = official.LANGFUSE_STORES
OFFICIAL_APPS = {
    "qdrant": "govbiz-data-qdrant",
    "prefect": "govbiz-evaluation-prefect",
    "langfuse": "govbiz-observability",
}
ARGO_HASH = "1a87025d8eb2eae621653fd312fb9ca51df1b4b3b6992a030e3a9ef38e45c448"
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


def claim(ns, name, size=10):
    return {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"name": name, "namespace": ns},
            "spec": {"accessModes": ["ReadWriteOnce"], "storageClassName": "govbiz-ebs-gp3",
                     "resources": {"requests": {"storage": f"{size}Gi"}}}}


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
    claims = [claim(MSA, n) for n in DATA_CHARTS] + [claim(OBS, n) for n in STORES]
    claims.append(claim(EVAL, settings["runtime"]["evaluation-runner"]["existingClaim"]))
    names = ["govbiz-data-" + profile for profile in DATA_CHARTS]
    inventory = index_inventory(claims)
    secret_names = {row["metadata"]["name"] for row in secrets_rows}
    for profile, namespace in (("qdrant", MSA), ("prefect", EVAL), ("langfuse", OBS)):
        official.check_inventory(profile, namespace, inventory, secret_names, "eks")
        names.append(OFFICIAL_APPS[profile])
    return {"secrets": secrets_rows, "claims": claims,
            "platform": registration_names(names), "gateway": registration_names(["govbiz-api-gateway"]),
            "apps": registration_names([gitops.NAME])}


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
REGISTRATION_PATHS = {"platform": "platform", "gateway": "gateway", "apps": "services",
                      "autoscaler": "platform/cluster-autoscaler"}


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


def ready(rows, revision=None):
    for row in rows:
        if row["kind"] != "Application":
            continue
        name = row["metadata"]["name"]
        status = json.loads(kube("-n", "argocd", "get", "application", name, "-o", "json")).get("status", {})
        if status.get("operationState", {}).get("phase") in ("Failed", "Error"):
            raise ValueError("Argo CD sync failed for " + name)
        if revision and status.get("sync", {}).get("revision") != revision:
            return False
        if status.get("sync", {}).get("status") != "Synced" or status.get("health", {}).get("status") != "Healthy":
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


def wait_for_platform(sha, run_id):
    print("Checking approved platform tags and values branches", flush=True)
    if run_id is not None:
        # Old tags may already match. Require this run's platform job, not the entire workflow.
        def published():
            path = check_bootstrap_run(run_id, sha)
            jobs = json.loads(command("gh", "api", path + "/jobs"))["jobs"]
            for job in jobs:
                if job["name"] == "platform" and job["status"] == "completed":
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
    return revision


def install(stages, installation, argo, sha, account):
    # Never take ownership of a different cluster installation, even if the names match.
    for ns in (MSA, EVAL, OBS, "argocd"):
        create_once({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": ns}}, installation)
    storage = yaml.safe_load((EKS / "cluster/storage-class.yaml").read_text())
    create_once(storage, installation)
    print("Installing Argo CD Core and read-only release roles", flush=True)
    kube("-n", "argocd", "apply", "--server-side", "-f", "-", data=argo, timeout=240)
    kube("wait", "--for=condition=Established", "crd/applications.argoproj.io",
         "crd/appprojects.argoproj.io", "--timeout=120s", timeout=140)
    kube("apply", "--server-side", "-f", str(ROOT / "infrastructure/gitops/argocd/argocd-config.yaml"))
    kube("apply", "--server-side", "-f", str(EKS / "cluster/release-rbac.yaml"))
    for resource in ("statefulset/argocd-application-controller", "deployment/argocd-repo-server"):
        kube("-n", "argocd", "rollout", "status", resource, "--timeout=300s", timeout=320)
    run_id = None
    for stage, rows in stages.items():
        print("Preparing " + stage, flush=True)
        if stage in ("platform", "gateway", "apps"):
            check_source(sha)
            revision = None
            if stage == "platform":
                states = [registration_state(row, installation) for row in stages["apps"]]
                if states[1] is None:
                    run_id = start_bootstrap()
                else:
                    dispatch("platform")
                wait_for_platform(sha, run_id)
            elif stage == "apps" and run_id is not None:
                revision = first_release(sha, account, run_id)
            create_registrations(stage, rows, installation)
        else:
            for row in rows:
                create_once(row, installation)
        if stage in ("platform", "gateway"):
            wait_for(lambda rows=rows: ready(rows), "Check Argo CD " + stage)
        elif stage == "apps" and not ready(rows, revision):
            if not revision:
                dispatch("eks")
            wait_for(lambda rows=rows: ready(rows, revision), "Check the EKS release and Argo CD", timeout=7200)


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
        enabled = command("gh", "variable", "get", "EKS_RELEASE_ENABLED", "--repo", gitops.release.SOURCE)
        if enabled != "true":
            raise ValueError("EKS_RELEASE_ENABLED is not true")
        stages = plan(config)
        installation = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()[:32]
        if not core_installed(stages, installation):
            install(stages, installation, argo.decode(), sha, account)
        install_autoscaler(installation, sha, account)


def core_installed(stages, installation):
    # Resume without applying Argo Core again or dispatching another release.
    for row in stages["secrets"] + stages["claims"]:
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


def check_autoscaler_conflicts(installation):
    # An interrupted older installation may already own a patched Deployment.
    raw = kube("-n", "kube-system", "get", "deployment", "cluster-autoscaler",
               "--ignore-not-found", "-o", "json")
    if raw:
        live = json.loads(raw)
        if live["metadata"].get("labels", {}).get("govbiz.io/bootstrap") != installation:
            raise ValueError("Unmanaged Autoscaler Deployment")
        check_autoscaler_probe(live)
    check_autoscaler_rbac(installation)


def check_autoscaler_rbac(installation):
    rows = list(yaml.safe_load_all((AUTOSCALER / "eks/rbac.yaml").read_text()))
    kinds = {"ServiceAccount", "Role", "ClusterRole", "RoleBinding", "ClusterRoleBinding"}
    if len(rows) != len(kinds) or {row["kind"] for row in rows} != kinds:
        raise ValueError("Unexpected Autoscaler manifests")
    for row in rows:
        kind, meta = row["kind"], row["metadata"]
        namespace = None if kind.startswith("Cluster") else "kube-system"
        if meta["name"] != "cluster-autoscaler" or meta.get("namespace") != namespace:
            raise ValueError("Unexpected Autoscaler resource")
        args = ["-n", namespace] if namespace else []
        raw = kube(*args, "get", kind.lower(), meta["name"], "--ignore-not-found", "-o", "json")
        if not raw:
            continue
        current = json.loads(raw)
        labels = current["metadata"].get("labels", {})
        if (current["metadata"].get("deletionTimestamp") or labels.get("govbiz.io/bootstrap") != installation
                or current["metadata"].get("annotations", {}).get("argocd.argoproj.io/tracking-id")):
            raise ValueError("Unmanaged Autoscaler resource: " + kind)
        if any(current.get(key) != row.get(key) for key in ("rules", "roleRef", "subjects", "aggregationRule")):
            raise ValueError("Autoscaler RBAC changed: " + kind)


def install_autoscaler(installation, sha, account):
    rows = registration_names(["govbiz-cluster-autoscaler"])
    # A previously registered standalone Application remains under its original ownership.
    raw = kube("-n", "argocd", "get", "application", "govbiz-cluster-autoscaler",
               "--ignore-not-found", "-o", "json")
    if raw:
        app = json.loads(raw)
        meta = app["metadata"]
        if not meta.get("labels", {}).get("govbiz.io/bootstrap") and not any(
                entry.get("manager", "").startswith("govbiz-bootstrap-") for entry in meta.get("managedFields", [])):
            if (meta.get("deletionTimestamp") or app["spec"]["project"] != "govbiz-cluster-autoscaler"
                    or app["spec"]["destination"]["namespace"] != "kube-system"):
                raise ValueError("Unexpected existing Autoscaler Application")
            print("Existing standalone Autoscaler Application left unchanged.")
            return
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
        check_autoscaler_conflicts(installation)
        check_source(sha)
    if states != ["registered", "registered"]:
        create_registrations("autoscaler", rows, installation)
    wait_for(lambda: ready(rows), "Check Cluster Autoscaler synchronization")
    live = json.loads(kube("-n", "kube-system", "get", "deployment", "cluster-autoscaler", "-o", "json"))
    check_autoscaler_probe(live, managed=True)
    print("Cluster Autoscaler synced and healthy.")


def check_autoscaler_probe(live, *, managed=False):
    name = "cluster-autoscaler"
    metadata = live.get("metadata", {})
    pod = live.get("spec", {}).get("template", {}).get("spec", {})
    containers = pod.get("containers") or []
    container = containers[0] if len(containers) == 1 else {}
    port = (container.get("ports") or [{}])[0]
    probe = container.get("livenessProbe", {})
    http = probe.get("httpGet", {})
    timing = (probe.get("initialDelaySeconds", 0), probe.get("periodSeconds", 10))
    legacy = port.get("name") == http.get("port") == "health" and timing == (60, 20)
    default = not port.get("name") and http.get("port") == 8085 and timing == (0, 10)
    if (live.get("kind") != "Deployment" or metadata.get("namespace") != "kube-system"
            or metadata.get("name") != name or metadata.get("deletionTimestamp") is not None
            or (not managed and (metadata.get("annotations") or {}).get("argocd.argoproj.io/tracking-id"))
            or pod.get("serviceAccountName") != name or container.get("name") != name
            or port.get("containerPort") != 8085 or http.get("path") != "/health-check"
            or not (legacy or (managed and default))):
        raise ValueError("Check the Autoscaler owner, ServiceAccount and health probe")


def register_autoscaler():
    """Register separately in the current context after AWS and probe setup."""
    name = "cluster-autoscaler"
    live = json.loads(kube("-n", "kube-system", "get", "deployment", name, "-o", "json"))
    check_autoscaler_probe(live)
    # create -k can partially succeed. Check both names before any write.
    for kind in ("appprojects.argoproj.io", "applications.argoproj.io"):
        existing = kube("-n", "argocd", "get", kind, "govbiz-cluster-autoscaler", "--ignore-not-found", "-o", "name")
        if existing:
            raise ValueError("Already registered: " + existing)
    check_autoscaler_rbac(None)
    print(kube("create", "-k", str(ARGO / "applications/eks/platform/cluster-autoscaler")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, nargs="?")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--init", action="store_true")
    action.add_argument("--install", metavar="AWS_ACCOUNT_ID")
    action.add_argument("--register-autoscaler", action="store_true",
                        help="Register Cluster Autoscaler in the current kubectl context after AWS setup")
    args = parser.parse_args()
    if args.register_autoscaler:
        if args.config is not None:
            parser.error("--register-autoscaler does not take an installation config")
        register_autoscaler()
        return
    if args.config is None:
        parser.error("config is required for planning, --init and --install")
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
