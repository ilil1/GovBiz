"""Render independent Kubernetes evaluation releases; never read or alter a cluster."""

import argparse
import ipaddress
import json
import re
import socket
from pathlib import Path

import yaml
import sys

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from infrastructure.gitops.scripts.release.chart_paths import EVALUATION_OVERLAYS

ROOT = Path(__file__).resolve().parents[4]
COMPONENTS = ("prefect", "evaluation-runner")
OPS_ORIGIN = "http://ops-service.govbiz-msa.svc.cluster.local:8000"
LANGFUSE_ORIGIN = "http://langfuse-web.govbiz-observability.svc.cluster.local:3000"


def prefect_egress():
    """Prefect may resolve the Ops service and post evaluation notifications only."""
    return [
        {
            "to": [
                {
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
                    "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
                }
            ],
            "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}],
        },
        {
            "to": [
                {
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "govbiz-msa"}},
                    "podSelector": {"matchLabels": {"app.kubernetes.io/name": "ops-service"}},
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
            raise ValueError("Use the Langfuse Kubernetes origin or an RFC1918 IPv4 origin on port 3000")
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
            "to": [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "prefect"}}}],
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
    if any(values[name].get("allowLocalImages") for name in COMPONENTS):
        raise ValueError("Live evaluation requires published images")
    for name in COMPONENTS:
        values[name].update(allowLocalImages=False, liveEvaluation=True)
    values["evaluation-runner"]["runner"] = {"opsApiUrl": OPS_ORIGIN, "langfuseUrl": LANGFUSE_ORIGIN}
    records = socket.getaddrinfo("api.openai.com", 443, socket.AF_INET, socket.SOCK_STREAM)
    addresses = sorted({record[4][0] for record in records})
    if not addresses:
        raise ValueError("No OpenAI API addresses found")
    values["evaluation-runner"]["runner"]["openaiIPv4"] = addresses
    validate_bundle(values)


def validate_bundle(values):
    """Check relationships that a single workload cannot check."""
    if set(values) != set(COMPONENTS):
        raise ValueError("Both independent evaluation releases are required")
    for component, value in values.items():
        if value.get("component") != component:
            raise ValueError("Evaluation component differs from its release")
    prefect, runner = (values[name] for name in COMPONENTS)
    live = runner.get("liveEvaluation", False)
    if prefect.get("liveEvaluation", False) != live or live != bool(runner["runner"].get("openaiIPv4")):
        raise ValueError("Prefect scheduling and live runner settings must match")
    runner_egress(runner["runner"])
    if prefect["storage"]["existingClaim"] == runner["storage"]["existingClaim"]:
        raise ValueError("Prefect and evaluation results need separate claims")
    if len({value.get("allowLocalImages", False) for value in values.values()}) != 1:
        raise ValueError("Local image mode must be consistent across releases")
    if runner.get("replicas", 0) == 1 and prefect.get("replicas", 0) != 1:
        raise ValueError("A runner requires a Prefect replica")


def local_templates(root=ROOT):
    """Read the Helm values and runner overlay before binding a published release."""
    from infrastructure.gitops.scripts.release.app_manifests import build

    from infrastructure.gitops.scripts.local import prefect_chart

    profile = yaml.safe_load((root / prefect_chart.EXISTING).read_text())
    common = yaml.safe_load((root / prefect_chart.VALUES).read_text())
    data, = profile["server"]["extraVolumes"]
    values = {"prefect": {
        "component": "prefect", "replicas": profile["server"]["replicaCount"],
        "image": prefect_chart.image_name(common["global"]["prefect"]["image"]),
        "storage": {"existingClaim": data["persistentVolumeClaim"]["claimName"], "node": ""},
    }}
    for name, directory in EVALUATION_OVERLAYS.items():
        rows = build(root / directory)
        deployment, = [r for r in rows if r["kind"] == "Deployment"]
        spec = deployment["spec"]
        pod = spec["template"]["spec"]
        container, = pod["containers"]
        claim, = [v["persistentVolumeClaim"]["claimName"] for v in pod["volumes"] if v["name"] == "data"]
        if spec["replicas"] != 0 or container["name"] != name:
            raise ValueError("Expected a stopped evaluation component")
        values[name] = {
            "component": name, "replicas": 0,
            "image": "",
            "storage": {"existingClaim": claim, "node": ""},
        }
        if name == "evaluation-runner":
            values[name]["resources"] = container["resources"]
            values[name]["runner"] = {"opsApiUrl": OPS_ORIGIN, "langfuseUrl": ""}
    return values


def render_bundle(values, namespace="govbiz-evaluation", helm="helm", *, root=ROOT):
    validate_bundle(values)
    return {name: render_component(name, values[name], namespace, root, helm=helm) for name in COMPONENTS}


def render_runner(value, helm="helm", *, root=ROOT):
    return render_component("evaluation-runner", value, "govbiz-evaluation", root)


def validate_component(name, value, namespace):
    if not re.fullmatch("govbiz-evaluation(-[a-z0-9]+)*", namespace):
        raise ValueError("Expected a dedicated evaluation namespace")
    allowed = {
        "component",
        "replicas",
        "image",
        "storage",
        "resources",
        "allowLocalImages",
        "liveEvaluation",
        "imagePullSecrets",
    }
    if name == "evaluation-runner":
        allowed.add("runner")
        runner = value["runner"]
        addresses = runner.get("openaiIPv4", [])
        if (
            set(runner) - {"opsApiUrl", "langfuseUrl", "openaiIPv4"}
            or not isinstance(addresses, list)
            or len(addresses) > 32
            or len(set(addresses)) != len(addresses)
            or bool(addresses) != value.get("liveEvaluation", False)
        ):
            raise ValueError("Runner endpoints and live mode must match")
        runner_egress(runner)
    if name not in COMPONENTS or value.get("component") != name or set(value) - allowed:
        raise ValueError("Unexpected evaluation component or settings")
    replicas = value.get("replicas", 0)
    if type(replicas) is not int or replicas not in (0, 1):
        raise ValueError("Expected zero or one replica")
    local, live = value.get("allowLocalImages", False), value.get("liveEvaluation", False)
    if type(local) is not bool or type(live) is not bool or (live and local):
        raise ValueError("Live evaluation requires published images")
    image = value["image"]
    pattern = r"[a-z0-9][a-z0-9./:_-]*@sha256:[a-f0-9]{64}"
    if local and name == "evaluation-runner":
        pattern = r"govbiz/[a-z0-9-]+:[a-z0-9][a-z0-9.-]+"
    if not re.fullmatch(pattern, image) or image.endswith(":latest"):
        raise ValueError("Expected an immutable image or a tagged isolated runner")
    storage, secrets = value["storage"], value.get("imagePullSecrets", [])
    if (
        set(storage) != {"node", "existingClaim"}
        or not isinstance(secrets, list)
        or len(set(secrets)) != len(secrets)
        or any(
            not isinstance(v, str)
            or len(v) > 253
            or not re.fullmatch(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?", v)
            for v in [*storage.values(), *secrets]
        )
    ):
        raise ValueError("Invalid node, restored volume or pull secret")
    if "resources" in value:
        resources = value["resources"]
        if set(resources) != {"requests", "limits"} or any(
            set(pair) != {"cpu", "memory"}
            or not re.fullmatch(r"[0-9]+(\.[0-9]+)?m?", str(pair["cpu"]))
            or float(str(pair["cpu"]).removesuffix("m")) <= 0
            or not re.fullmatch("[1-9][0-9]*(Mi|Gi)", pair["memory"])
            for pair in resources.values()
        ):
            raise ValueError("Invalid evaluation resource limits")


def render_component(name, value, namespace, root, *, overlay=None, helm="helm"):
    from infrastructure.gitops.scripts.release.app_manifests import build

    validate_component(name, value, namespace)
    if name == "prefect":
        from infrastructure.gitops.scripts.local import prefect_chart
        return prefect_chart.render(value, namespace, root, helm)
    rows = build(overlay if overlay is not None else root / EVALUATION_OVERLAYS[name])
    for row in rows:
        row["metadata"]["namespace"] = namespace
    expected = ["Deployment", "NetworkPolicy"]
    if sorted(row["kind"] for row in rows) != expected or any(row["metadata"]["name"] != name for row in rows):
        raise ValueError("Unexpected resource in the evaluation base")
    rows.sort(key=lambda r: ("NetworkPolicy", "Service", "Deployment").index(r["kind"]))
    spec = next(r["spec"] for r in rows if r["kind"] == "Deployment")
    if overlay is not None and spec["replicas"] != value["replicas"]:
        raise ValueError("Unexpected integration runner replicas")
    spec["replicas"] = value.get("replicas", 0)
    pod = spec["template"]["spec"]
    pod["nodeSelector"] = {"kubernetes.io/hostname": value["storage"]["node"]}
    claims = [v for v in pod["volumes"] if "persistentVolumeClaim" in v]
    if len(claims) != 1 or claims[0]["name"] != "data" or claims[0]["persistentVolumeClaim"].get("readOnly"):
        raise ValueError("Expected a single writable data PVC")
    if overlay is not None and claims[0]["persistentVolumeClaim"]["claimName"] != value["storage"]["existingClaim"]:
        raise ValueError("Unexpected integration runner volume")
    claims[0]["persistentVolumeClaim"]["claimName"] = value["storage"]["existingClaim"]
    if value.get("imagePullSecrets"):
        pod["imagePullSecrets"] = [{"name": key} for key in value["imagePullSecrets"]]
    live = value.get("liveEvaluation", False)
    for container in pod.get("initContainers", []) + pod["containers"]:
        container.update(
            image=value["image"],
            imagePullPolicy="Never" if value.get("allowLocalImages") else "IfNotPresent",
        )
        container["resources"] = value.get(
            "resources",
            {"limits": {"cpu": "1", "memory": "1Gi"}, "requests": {"cpu": "100m", "memory": "256Mi"}},
        )
    env = pod["containers"][0]["env"]
    entries = {item["name"]: item for item in env}
    runner = value["runner"]
    rows[0]["spec"]["egress"] = runner_egress(runner)
    for flag in ("LLMOPS_LIVE_ENABLED", "LLMOPS_SCHEDULES_ENABLED"):
        entries[flag]["value"] = str(live).lower()
    entries["LANGFUSE_BASE_URL"]["value"] = runner["langfuseUrl"]
    key = "OPENAI_API_KEY"
    env.insert(
        env.index(entries["LLMOPS_OPS_API_URL"]),
        {
            "name": key,
            **(
                {"valueFrom": {"secretKeyRef": {"name": "llmops-openai", "key": key}}}
                if live
                else {"value": ""}
            ),
        },
    )
    for key in ("LLMOPS_BUDGET_TOKEN", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        ref = {"name": key, "valueFrom": {"secretKeyRef": {"name": "llmops-runner", "key": key}}}
        if overlay is None:
            if entries.get(key) != ref:
                raise ValueError("Unexpected evaluation Secret reference")
            # Keep the published environment order stable for existing plans.
            env.remove(entries[key])
        env.append(ref)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--values-dir", type=Path, required=True)
    parser.add_argument("--init-values", action="store_true", help="Write offline templates to a new values directory")
    parser.add_argument("--namespace", default="govbiz-evaluation")
    parser.add_argument("--helm", default="helm")
    parser.add_argument(
        "--in-cluster",
        type=Path,
        metavar="NEW_DIRECTORY",
        help="Resolve api.openai.com and write rendered, validated live recovery settings",
    )
    args = parser.parse_args()
    if args.init_values:
        if args.in_cluster:
            parser.error("--init-values cannot activate an evaluation")
        templates = local_templates()
        args.values_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
        for name, value in templates.items():
            (args.values_dir / (name + ".yaml")).write_text(yaml.safe_dump(value, sort_keys=False), encoding="utf-8")
        return 0
    try:
        values = {
            name: yaml.safe_load((args.values_dir / (name + ".yaml")).read_text(encoding="utf-8"))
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
    except Exception as error:  # noqa: BLE001 - Rendering output may contain private values.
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
