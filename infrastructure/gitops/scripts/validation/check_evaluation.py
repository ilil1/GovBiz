"""Render independent Kubernetes evaluation releases; never read or alter a cluster."""

import argparse
import ipaddress
import json
import re
import socket
import subprocess
import tempfile
from pathlib import Path

import yaml
import sys

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from infrastructure.gitops.scripts.release.chart_paths import EVALUATION_CHARTS
from infrastructure.gitops.scripts.release.deployment_candidate import HELM_VERSION, KUBE_VERSION

ROOT = Path(__file__).resolve().parents[4]
COMPONENTS = tuple(EVALUATION_CHARTS)
OPS_ORIGIN = "http://ops-service.govbiz-msa.svc.cluster.local:8000"
LANGFUSE_ORIGIN = "http://langfuse-web.govbiz-observability.svc.cluster.local:3000"


def prefect_egress():
    """Prefect may resolve the Ops service and post evaluation notifications only."""
    return [
        {
            "to": [
                {
                    "namespaceSelector": {
                        "matchLabels": {"kubernetes.io/metadata.name": "kube-system"}
                    },
                    "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
                }
            ],
            "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}],
        },
        {
            "to": [
                {
                    "namespaceSelector": {
                        "matchLabels": {"kubernetes.io/metadata.name": "govbiz-msa"}
                    },
                    "podSelector": {
                        "matchLabels": {"app.kubernetes.io/name": "ops-service"}
                    },
                }
            ],
            "ports": [{"protocol": "TCP", "port": 8000}],
        },
    ]


def runner_egress(runner):
    """Allow internal peers and individually validated OpenAI API addresses."""
    if runner.get("opsApiUrl") != OPS_ORIGIN:
        raise ValueError("Runner Ops URL must match its Kubernetes egress peer")
    origin = runner.get("langfuseUrl", "")
    if origin == LANGFUSE_ORIGIN:
        langfuse = {
            "namespaceSelector": {
                "matchLabels": {"kubernetes.io/metadata.name": "govbiz-observability"}
            },
            "podSelector": {"matchLabels": {"app.kubernetes.io/name": "langfuse-web"}},
        }
    else:
        match = re.fullmatch(r"http://([0-9.]+):3000", origin)
        if not match:
            raise ValueError(
                "Use the Langfuse Kubernetes origin or an RFC1918 IPv4 origin on port 3000"
            )
        address = ipaddress.IPv4Address(match[1])
        if not any(
            address in ipaddress.IPv4Network(cidr)
            for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        ):
            raise ValueError("Compose Langfuse requires an RFC1918 IPv4 address")
        langfuse = {"ipBlock": {"cidr": str(address) + "/32"}}
    dns, ops = prefect_egress()
    rules = [
        dns,
        {
            "to": [
                {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "prefect"}}}
            ],
            "ports": [{"protocol": "TCP", "port": 4200}],
        },
        ops,
        {"to": [langfuse], "ports": [{"protocol": "TCP", "port": 3000}]},
    ]
    addresses = runner.get("openaiIPv4", [])
    if addresses:
        for address in addresses:
            ip = ipaddress.IPv4Address(address)
            if not ip.is_global or ip.is_multicast or str(ip) != address:
                raise ValueError("OpenAI requires public IPv4 addresses")
        rules.append(
            {
                "to": [{"ipBlock": {"cidr": f"{ip}/32"}} for ip in addresses],
                "ports": [{"protocol": "TCP", "port": 443}],
            }
        )
    return rules


def enable_in_cluster_evaluation(values):
    """Prepare the live overlay using deployment DNS, without making a model request."""
    profile = ROOT / "infrastructure/gitops/bootstrap/environments/in-cluster"
    for name in ("prefect", "evaluation-runner"):
        if values[name].get("allowLocalImages"):
            raise ValueError("Live evaluation requires published images")
        overlay = yaml.safe_load((profile / (name + ".yaml")).read_text(encoding="utf-8"))
        values[name].update(overlay)
    records = socket.getaddrinfo("api.openai.com", 443, socket.AF_INET, socket.SOCK_STREAM)
    addresses = sorted({record[4][0] for record in records})
    if not addresses:
        raise ValueError("No OpenAI API addresses found")
    values["evaluation-runner"]["runner"]["openaiIPv4"] = addresses
    validate_bundle(values)


def validate_bundle(values):
    """Check relationships that a single independent Helm release cannot check."""
    if set(values) != set(COMPONENTS):
        raise ValueError("Both independent evaluation releases are required")
    for component, value in values.items():
        if value.get("component") != component:
            raise ValueError("Evaluation component differs from its release")
    prefect, runner = (values[name] for name in COMPONENTS)
    live = runner.get("liveEvaluation", False)
    if (
        prefect.get("liveEvaluation", False) != live
        or live != bool(runner["runner"].get("openaiIPv4"))
    ):
        raise ValueError("Prefect scheduling and live runner settings must match")
    runner_egress(runner["runner"])
    if prefect["storage"]["existingClaim"] == runner["storage"]["existingClaim"]:
        raise ValueError("Prefect and evaluation results need separate claims")
    if len({value.get("allowLocalImages", False) for value in values.values()}) != 1:
        raise ValueError("Local image mode must be consistent across releases")
    if runner.get("replicas", 0) == 1 and prefect.get("replicas", 0) != 1:
        raise ValueError("A runner requires a Prefect replica")


def render_bundle(values, namespace="govbiz-evaluation", helm="helm", *, root=ROOT):
    """Storage setup and recovery require a matched Prefect server and runner."""
    validate_bundle(values)
    return _render(values, namespace, helm, root)


def render_runner(value, helm="helm", *, root=ROOT):
    """An application release only owns the runner, never the installed Prefect server."""
    runner_egress(value["runner"])
    return _render({"evaluation-runner": value}, "govbiz-evaluation", helm, root)["evaluation-runner"]


def _render(values, namespace, helm, root):
    version = subprocess.check_output(
        [helm, "version", "--template", "{{.Version}}"],
        text=True,
        stderr=subprocess.PIPE,
        timeout=15,
    ).strip()
    if version != HELM_VERSION:
        raise ValueError("Pinned Helm is required")
    resources = {}
    with tempfile.TemporaryDirectory(prefix="govbiz-evaluation-render-") as directory:
        for component, value in values.items():
            path = Path(directory) / (component + ".yaml")
            path.write_text(yaml.safe_dump(value), encoding="utf-8")
            output = subprocess.check_output(
                [
                    helm,
                    "template",
                    component,
                    str(root / EVALUATION_CHARTS[component]),
                    "--namespace",
                    namespace,
                    "--kube-version",
                    KUBE_VERSION,
                    "--values",
                    str(path),
                ],
                stderr=subprocess.PIPE,
                timeout=30,
            )
            resources[component] = [row for row in yaml.safe_load_all(output) if row]
    return resources


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--values-dir", type=Path, required=True)
    parser.add_argument("--namespace", default="govbiz-evaluation")
    parser.add_argument("--helm", default="helm")
    parser.add_argument(
        "--in-cluster",
        type=Path,
        metavar="NEW_DIRECTORY",
        help="Resolve api.openai.com and write rendered, validated live Helm values",
    )
    args = parser.parse_args()
    try:
        values = {
            name: yaml.safe_load(
                (args.values_dir / (name + ".yaml")).read_text(encoding="utf-8")
            )
            for name in COMPONENTS
        }
        if args.in_cluster:
            enable_in_cluster_evaluation(values)
        resources = render_bundle(values, args.namespace, args.helm)
        if args.in_cluster:
            args.in_cluster.mkdir(mode=0o700)
            for name, value in values.items():
                (args.in_cluster / (name + ".yaml")).write_text(
                    yaml.safe_dump(value, sort_keys=False), encoding="utf-8"
                )
    except Exception as error:  # noqa: BLE001 - Helm output may contain private values.
        print(
            json.dumps(
                {
                    "status": "BLOCKED",
                    "errorType": type(error).__name__,
                    "clusterChanged": False,
                    "databaseChanged": False,
                }
            )
        )
        return 1
    print(
        json.dumps(
            {
                "status": "RENDERED_NOT_APPLIED",
                "components": {name: len(rows) for name, rows in resources.items()},
                "clusterChanged": False,
                "databaseChanged": False,
                "storageRestored": False,
                "runtimeVerified": False,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
