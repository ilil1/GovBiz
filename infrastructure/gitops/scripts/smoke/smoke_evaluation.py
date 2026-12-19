"""Free evaluation on a fresh kind cluster, without a Compose project or backup."""

import argparse
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
from uuid import uuid4

import yaml

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from infrastructure.gitops.scripts.local import bootstrap_apps, bootstrap_data, fork_cluster
from infrastructure.gitops.scripts.local.cluster_bootstrap import runtime_secrets
from infrastructure.gitops.scripts.local.ops_migration import run_migration
from infrastructure.gitops.scripts.smoke import integration_langfuse, smoke_evaluation_runtime as runtime
from infrastructure.gitops.scripts.smoke.smoke_ops_bridge import execute
from infrastructure.gitops.scripts.validation.check_msa import NAMESPACE, REPOSITORY_ROOT, ROOT


def services(images, namespace):
    result = {}
    for name in ("core-service", "ops-service"):
        settings = bootstrap_apps.service_settings(name, profile="local-msa")
        if name == "core-service":
            settings["env"].update(
                ACCOUNT_DEV_LOGIN_ENABLED="true",
                ACCOUNT_DEV_LOGIN_EMAIL="admin@govbiz.local",
                APP_CORS_ALLOWED_ORIGIN="http://localhost:5173",
            )
            settings["secretKeys"].append("ACCOUNT_DEV_LOGIN_PASSWORD")
        else:
            settings["opsSync"] = {"enabled": True}
            settings["env"].update(
                LLMOPS_EXECUTION_WEBHOOK_ENABLED="true",
                PREFECT_API_URL=f"http://prefect.{namespace}.svc.cluster.local:4200/api",
                DJANGO_ALLOWED_HOSTS="localhost,127.0.0.1,ops-service,ops-service.govbiz-msa.svc.cluster.local",
            )
            settings["secretKeys"].append("LLMOPS_BUDGET_TOKEN")
        result[name] = bootstrap_apps.from_settings(name, settings, ROOT, local_image=images[name])
    return result


def run(state, cluster, images, helm, report):
    kube, nk, _ = fork_cluster.commands(state, {"cluster": cluster})
    node = cluster + "-control-plane"
    namespace = "govbiz-evaluation-test-" + uuid4().hex[:12]
    ek = kube + ["-n", namespace]
    runtime.check_network(kube, node, helm, report)
    for ns in (NAMESPACE, namespace):
        execute(kube + ["create", "namespace", ns])
    execute(
        ek + ["create", "-f", "-"],
        data=json.dumps(
            {
                "apiVersion": "networking.k8s.io/v1",
                "kind": "NetworkPolicy",
                "metadata": {"name": "deny-all"},
                "spec": {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]},
            }
        ),
    )
    for claim in ("prefect", "results"):
        execute(
            ek + ["create", "-f", "-"],
            data=json.dumps(
                {
                    "apiVersion": "v1",
                    "kind": "PersistentVolumeClaim",
                    "metadata": {"name": claim},
                    "spec": {"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": "1Gi"}}},
                }
            ),
        )
    password = secrets.token_urlsafe(32)
    keys = {
        "LLMOPS_BUDGET_TOKEN": secrets.token_hex(32),
        "LANGFUSE_PUBLIC_KEY": "pk-lf-" + secrets.token_hex(16),
        "LANGFUSE_SECRET_KEY": "sk-lf-" + secrets.token_hex(32),
    }
    execute(
        ek + ["create", "-f", "-"],
        data=json.dumps(
            {
                "apiVersion": "v1",
                "kind": "Secret",
                "metadata": {"name": "llmops-runner"},
                "stringData": keys,
            }
        ),
    )
    for row in runtime_secrets():
        name = row["metadata"]["name"]
        if name == "core-runtime":
            row["stringData"]["ACCOUNT_DEV_LOGIN_PASSWORD"] = password
        elif name == "ops-runtime":
            row["stringData"]["LLMOPS_BUDGET_TOKEN"] = keys["LLMOPS_BUDGET_TOKEN"]
        elif name not in ("core-mysql-runtime", "ops-mysql-runtime"):
            continue
        execute(kube + ["create", "-f", "-"], data=json.dumps(row))
    stores = bootstrap_data.render_data(bootstrap_data.disposable(), helm, only={"core-mysql", "ops-mysql"})
    execute(kube + ["create", "-f", "-"], data=yaml.safe_dump_all(stores))
    for name in ("core-mysql", "ops-mysql"):
        execute(nk + ["rollout", "status", "statefulset/" + name, "--timeout=450s"])

    integration_langfuse.install(kube, namespace, keys, helm)
    spec = yaml.safe_load((ROOT / "official-charts/prefect/integration-test/values.yaml").read_text())
    image = spec["global"]["prefect"]["image"]
    rendered = runtime.render_integration(
        runtime.bundle(
            {
                "evaluation-runner": images["evaluation-runner"],
                "prefect": image["repository"] + ":" + image["prefectTag"],
            },
            node,
        ),
        namespace,
        helm,
    )
    for row in rendered["prefect"]:
        execute(ek + ["create", "-f", "-"], data=json.dumps(row))
    runtime.rollout(ek, "prefect", report)
    for name, rows in services(images, namespace).items():
        for row in rows:
            if row["kind"] == "Job":
                run_migration(row, kube, nk, fork_cluster.run)
        for row in rows:
            if row["kind"] != "Job":
                execute(kube + ["create", "-f", "-"], data=json.dumps(row))
        execute(nk + ["rollout", "status", "deployment/" + name, "--timeout=600s"], timeout=630)
    for row in rendered["evaluation-runner"]:
        if row["kind"] == "Deployment":
            runtime.mount_replay_inputs(ek, row)
        execute(ek + ["create", "-f", "-"], data=json.dumps(row))
    runtime.rollout(ek, "evaluation-runner", report)
    report["pods"] = {name: runtime.pod_identity(ek, name) for name in rendered}
    report["langfuse_authentication"] = integration_langfuse.verify(ek)
    web_env = {k: v for k, v in os.environ.items() if not k.startswith("VITE_")}
    web_env.update(K8S_CORE_PORT="18080", K8S_OPS_PORT="18001", K8S_DEV_LOGIN="false")
    with runtime.web_session(nk, web_env):
        runtime.evaluate(state, nk, ek, password, web_env, report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--kind", default="kind")
    parser.add_argument("--helm", default="helm")
    args = parser.parse_args()
    cluster = "govbiz-evaluation-smoke-" + uuid4().hex[:10]
    if (
        "v0.33.0" not in execute([args.kind, "version"])
        or cluster in execute([args.kind, "get", "clusters"]).split()
    ):
        parser.error("Expected kind v0.33.0 and a new cluster")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    evidence = {
        "status": "FAIL",
        "cluster": cluster,
        "cleanup_complete": False,
        "observability_runtime": "kind_helm",
        "storage": "empty_claims",
    }
    images = {}
    created = False
    with args.report.open("x") as output, tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp)
        try:
            try:
                for name, path in (
                    ("core-service", "backend/core-service/Dockerfile"),
                    ("ops-service", "backend/ops-service/Dockerfile"),
                    ("evaluation-runner", "infrastructure/llmops/Dockerfile.runner"),
                ):
                    dockerfile = REPOSITORY_ROOT / path
                    context = dockerfile.parent if name == "core-service" else REPOSITORY_ROOT
                    image = "govbiz/" + name + ":" + cluster
                    execute(["docker", "build", "-t", image, "-f", dockerfile, context], timeout=1200)
                    images[name] = image
                created = True
                execute(
                    [
                        args.kind,
                        "create",
                        "cluster",
                        "--name",
                        cluster,
                        "--config",
                        ROOT / "kind/local.yaml",
                        "--kubeconfig",
                        state / "kubeconfig",
                        "--wait",
                        "180s",
                    ],
                    timeout=300,
                )
                execute([args.kind, "load", "docker-image", *images.values(), "--name", cluster])
                run(state, cluster, images, args.helm, evidence)
            finally:
                try:
                    if created:
                        execute(
                            [
                                args.kind,
                                "delete",
                                "cluster",
                                "--name",
                                cluster,
                                "--kubeconfig",
                                state / "kubeconfig",
                            ]
                        )
                finally:
                    if images:
                        execute(["docker", "image", "rm", *images.values()])
                evidence["cleanup_complete"] = True
            evidence.update(status="PASS", model_api_calls=0)
        finally:
            json.dump(evidence, output, indent=2)


if __name__ == "__main__":
    main()
