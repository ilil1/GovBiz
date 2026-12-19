"""Apply kind or recovery settings to the same Kustomize bases as application releases."""

import argparse
from copy import deepcopy
import re
import sys
from pathlib import Path

import yaml

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from infrastructure.gitops.scripts.validation.check_msa import ROOT, SERVICES, policy_errors


def local_containers(root):
    """Use the rendered local overlay, without inheriting live integrations."""
    from infrastructure.gitops.scripts.release.app_manifests import build

    rows = build(root / "applications/overlays/local")
    return {
        row["metadata"]["name"]: container
        for row in rows if row["kind"] == "Deployment"
        for container in row["spec"]["template"]["spec"]["containers"]
        if container["name"] == row["metadata"]["name"]
    }


def service_settings(service, root=ROOT, *, profile="portfolio", containers=None):
    from infrastructure.gitops.scripts.release.promote_image import UniqueLoader

    if service not in (*SERVICES, "web") or profile not in ("local-msa", "portfolio", "in-cluster"):
        raise ValueError("Unknown service or bootstrap profile")
    smoke = root / "bootstrap/smoke"
    settings = yaml.load((smoke / f"{service}.yaml").read_text(), Loader=UniqueLoader)
    container = (local_containers(root) if containers is None else containers)[service]
    settings["resources"] = deepcopy(container["resources"])
    # Only selected literal values are shared. Secret references remain explicit.
    if "inheritEnv" in settings:
        env = {item["name"]: item["value"] for item in container["env"] if "value" in item}
        settings["env"] = {key: env[key] for key in settings.pop("inheritEnv")} | settings["env"]
    if profile == "portfolio":
        registry = yaml.load((smoke / "registry.yaml").read_text(), Loader=UniqueLoader)
        repository, digest = registry["images"][service].split("@")
        settings.update(localMode=False, imagePullSecrets=registry["imagePullSecrets"],
                        image={"repository": repository, "digest": digest, "tag": "", "pullPolicy": "IfNotPresent"})
        settings["env"].update(registry["env"].get(service, {}))
    return settings


def render_service(service, *, profile="local-msa", overrides=None, local_image=None, root=ROOT):
    settings = service_settings(service, root, profile=profile)
    layers = []
    if profile == "in-cluster":
        layers.append(yaml.safe_load((root / "bootstrap/restore" / f"{service}.yaml").read_text()))
    for layer in [*layers, overrides or {}]:
        for key, value in layer.items():
            if key in ("env", "image"):
                settings.setdefault(key, {}).update(value)
            else:
                settings[key] = value
    if profile == "in-cluster" and not (overrides or {}).get("image", {}).get("repository"):
        raise ValueError("Restoration requires a pinned image")
    return from_settings(service, settings, root, profile=profile, local_image=local_image)


def from_settings(service, settings, root, *, profile="portfolio", local_image=None):
    if (
        settings["serviceName"] != service
        or settings.get("replicas", 1) != 1
        or settings.get("autoscaling", {}).get("enabled", False) is not False
    ):
        raise ValueError("Expected one matching bootstrap workload")
    if profile == "in-cluster" and (
        local_image is not None
        or settings["localMode"] is not False
        or settings["image"].get("pullPolicy") not in ("IfNotPresent", "Always")
    ):
        raise ValueError("Restoration requires a pinned image")
    image = settings["image"]
    if not image.get("repository") or "@" in image["repository"]:
        raise ValueError("Invalid image repository")
    pull = settings.get("imagePullSecrets", [])
    if local_image is not None:
        if not re.fullmatch(r"[a-z0-9./_-]+:[A-Za-z0-9_.-]+", local_image) or local_image.endswith(
            ":latest"
        ):
            raise ValueError("Use a specific local image tag")
        reference, policy, pull = local_image, "Never", []
    else:
        if image.get("digest"):
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", image["digest"]):
                raise ValueError("Invalid image digest")
            reference = image["repository"] + "@" + image["digest"]
        elif settings["localMode"] is True and image.get("tag") not in (None, "", "latest"):
            reference = image["repository"] + ":" + image["tag"]
        else:
            raise ValueError("Expected a pinned image outside local mode")
        policy = image["pullPolicy"]
    if any(not entry.get("name") for entry in pull):
        raise ValueError("Missing image pull secret name")
    sync = settings.get("opsSync", {}).get("enabled", False)
    traces = settings.get("opsTraces", {}).get("enabled", False)
    if (
        type(sync) is not bool
        or type(traces) is not bool
        or ((sync or traces) and service != "ops-service")
    ):
        raise ValueError("Invalid Ops options")
    env = settings.get("env", {})
    if any(
        re.search(r"(PASSWORD|SECRET|TOKEN|API_KEY|SERVICE_KEY|PRIVATE_KEY)$", key, re.I) for key in env
    ):
        raise ValueError("Use Secret references for credentials")
    entries = [{"name": key, "value": str(value)} for key, value in sorted(env.items())]
    refs = [(key, settings["secretName"]) for key in settings.get("secretKeys", [])]
    if traces:
        refs.extend((key, "ops-langfuse") for key in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"))
    entries.extend(
        {"name": key, "valueFrom": {"secretKeyRef": {"name": name, "key": key}}} for key, name in refs
    )
    if len(entries) != len({item["name"] for item in entries}):
        raise ValueError("Duplicate bootstrap environment key")

    from infrastructure.gitops.scripts.release.app_manifests import build

    rows = build(root / "applications/base" / service)
    expected = (
        ["Deployment", "Service"] if service != "ops-service" else ["Deployment", "Job", "Service"]
    )
    if sorted(row["kind"] for row in rows) != expected:
        raise ValueError("Unexpected Kustomize bootstrap resource")
    for row in rows:
        if row["kind"] == "Service":
            continue
        template = row["spec"]["template"]
        pod = template["spec"]
        if pull:
            pod["imagePullSecrets"] = deepcopy(pull)
        if service == "ops-service" and not sync:
            pod["containers"] = [c for c in pod["containers"] if c["name"] != "ops-sync"]
        if row["kind"] == "Job" and env.get("LLMOPS_PROMPT_RELEASES_ENABLED") != "true":
            template["metadata"]["labels"]["app.kubernetes.io/name"] = "ops-service-migrate"
            pod["containers"][0]["command"] = ["python", "manage.py", "migrate_deployment"]
        for container in pod["containers"]:
            container.update(
                image=reference, imagePullPolicy=policy, resources=deepcopy(settings["resources"])
            )
            if entries:
                container["env"] = deepcopy(entries)
    if service != "web":
        errors = policy_errors(service, rows, ops_sync_enabled=sync)
        if errors:
            raise ValueError("\n".join(errors))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=(*SERVICES, "web"))
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--restore", type=Path)
    mode.add_argument("--local", action="store_true")
    args = parser.parse_args()
    if args.local:
        rows = render_service(args.service)
    else:
        values = yaml.safe_load(args.restore.read_text())
        rows = render_service(args.service, profile="in-cluster", overrides=values)
    print(yaml.safe_dump_all(rows, sort_keys=False))
