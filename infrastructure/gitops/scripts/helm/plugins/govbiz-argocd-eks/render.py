"""Helm 4 post-renderer for the EKS Argo CD release."""
from pathlib import Path
import sys

import yaml


def release_resources(resources):
    config = Path(__file__).resolve().parents[4] / "argocd/argocd-config.yaml"
    for row in resources:
        if not row:
            continue
        kind, name = row["kind"], row["metadata"]["name"]
        if kind in ("Role", "RoleBinding") and name == "argocd-repo-server":
            continue  # Empty chart RBAC unused by Core.
        if kind == "ConfigMap":
            if name == "argocd-cm":
                # Keep upstream Core defaults, including authenticated access and Git tracking.
                row["data"] = yaml.safe_load(config.read_text())["data"]
            elif name in ("argocd-cmd-params-cm", "argocd-rbac-cm"):
                row.pop("data", None)
        if kind == "Role" and name == "argocd-applicationset-controller":
            # Core reads ConfigMaps and Secrets and has no Deployment permissions.
            row["rules"] = [rule for rule in row["rules"] if "deployments" not in rule["resources"]]
            for rule in row["rules"]:
                if "configmaps" in rule["resources"]:
                    rule["verbs"] = ["get", "list", "watch"]
        if kind in ("Deployment", "StatefulSet"):
            # The built-in Redis Secret hook is disabled. Never start clients without its auth key.
            for container in row["spec"]["template"]["spec"]["containers"]:
                for var in container.get("env", []):
                    if var["name"] == "REDIS_PASSWORD":
                        var["valueFrom"]["secretKeyRef"]["optional"] = False
        if kind == "Service":
            if name == "argocd-server":
                # Chart 10.9.6 always adds HTTP. EKS VPC CNI needs one Service port per target.
                https, = [port for port in row["spec"]["ports"] if port["name"] == "https"]
                row["spec"]["ports"] = [https]
                yield row
                continue
            port_names = {"argocd-application-controller-metrics": "metrics", "argocd-redis": "tcp-redis",
                          "argocd-applicationset-controller": "webhook", "argocd-repo-server": "server"}
            row["spec"]["ports"][0]["name"] = port_names[name]
            if name == "argocd-application-controller-metrics":
                row["metadata"]["name"] = "argocd-metrics"
            elif name in ("argocd-applicationset-controller", "argocd-repo-server"):
                port = 8080 if name == "argocd-applicationset-controller" else 8084
                row["spec"]["ports"].append({"name": "metrics", "port": port, "targetPort": "metrics"})
        yield row


if __name__ == "__main__":
    resources = yaml.load_all(sys.stdin, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    yaml.dump_all(release_resources(resources), sys.stdout, Dumper=getattr(yaml, "CSafeDumper", yaml.SafeDumper),
                  explicit_start=True, sort_keys=False)
