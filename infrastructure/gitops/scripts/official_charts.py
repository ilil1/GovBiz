"""Pin upstream Helm inputs and prepare a native Helm source for each Argo release."""

import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

import yaml

from chart_paths import PREFIX
from deployment_candidate import git_bytes, write_files
from promote_image import UniqueLoader

UPSTREAM = PREFIX + "official-charts"
BUILDER = PREFIX + "scripts/official_charts.py"
RELEASE = "release/official"
CHARTS = {
    "qdrant": ("qdrant", "https://qdrant.github.io/qdrant-helm"),
    "prefect": ("prefect-server", "https://prefecthq.github.io/prefect-helm"),
    "langfuse": ("langfuse", "https://langfuse.github.io/langfuse-k8s"),
}
# Preserve the installed identities. Only these resources come from the upstream workload templates.
MANAGED = {
    "qdrant": {"statefulset": "StatefulSet/qdrant", "service": "Service/qdrant"},
    "prefect": {"deployment": "Deployment/prefect", "service": "Service/prefect"},
    "langfuse": {"web/deployment": "Deployment/langfuse-web", "worker/deployment": "Deployment/langfuse-worker",
                 "web/service": "Service/langfuse-web"},
}
# These unconditional upstream objects would introduce another Service, bootstrap script,
# ServiceAccount or generated Secret. Do not give the Application ownership of them.
EXCLUDED = {
    "qdrant": ("configmap", "service-headless", "serviceaccount"),
    "prefect": (),
    "langfuse": ("langfuse-app-secret",),
}


def inputs(files, profile):
    directory = f"{UPSTREAM}/{profile}/"
    return {k: v for k, v in files.items() if k in (BUILDER, f"{UPSTREAM}/_govbiz.tpl")
            or (k.startswith(directory) and not k.endswith(".md"))}


def package(files, profile):
    prefix = f"{UPSTREAM}/{profile}/"
    lock = yaml.load(files[prefix + "chart.lock.yaml"], Loader=UniqueLoader)
    name, repo = CHARTS[profile]
    version = lock["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or (lock["name"], lock["repository"]) != (name, repo):
        raise ValueError("Unexpected upstream chart coordinates")
    archive = f"{name}-{version}.tgz"
    url = {
        "qdrant": f"https://github.com/qdrant/qdrant-helm/releases/download/qdrant-{version}/",
        "prefect": repo + "/charts/",
        "langfuse": f"https://github.com/langfuse/langfuse-k8s/releases/download/langfuse-{version}/",
    }[profile] + archive
    payload = files[prefix + archive]
    if lock["url"] != url or hashlib.sha256(payload).hexdigest() != lock["sha256"]:
        raise ValueError("Official chart URL or digest mismatch")
    return lock, payload


def chart_files(files, profile, layout):
    """Build entirely from tracked inputs. Never put an inventory or a private Helm value in Git."""
    workload_names = set(layout["resources"].get("StatefulSet", [])) | set(layout["resources"].get("Deployment", []))
    for name, digest in layout.get("imageDigests", {}).items():
        if name not in workload_names or not re.fullmatch("sha256:[0-9a-f]{64}", digest):
            raise ValueError("Invalid image update for the installed profile")
    lock, payload = package(files, profile)
    result = {}
    size = 0
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        for member in archive:
            parts = PurePosixPath(member.name).parts
            size += member.size
            if (not member.isfile() or len(parts) < 2 or parts[0] != lock["name"] or ".." in parts
                    or ".git" in parts or "\\" in member.name or size > 8 * 1024 * 1024 or len(result) >= 600):
                raise ValueError("Unsafe upstream chart entry")
            path = "/".join(parts[1:])
            if path in result:
                raise ValueError("Duplicate upstream chart entry")
            result[path] = archive.extractfile(member).read()
    meta = yaml.load(result["Chart.yaml"], Loader=UniqueLoader)
    if any(str(meta[key]) != lock[key] for key in ("name", "version", "appVersion")):
        raise ValueError("Official Chart.yaml does not match the lock")
    for path in EXCLUDED[profile]:
        old = result.pop(f"templates/{path}.yaml")
        if path == "configmap":
            # The StatefulSet includes this file to compute a checksum. Keep it available
            # as a named helper, without installing its cluster bootstrap script.
            result["templates/_configmap.tpl"] = (
                b'{{- define "qdrant/templates/configmap.yaml" -}}\n' + old + b'\n{{- end -}}\n'
            )
    for path in list(result):
        if path.startswith("templates/tests/"):
            del result[path]
    for path, key in MANAGED[profile].items():
        file = f"templates/{path}.yaml"
        template = json.dumps("govbiz.original." + key)
        original = result[file].decode()
        # Helm evaluates the pinned upstream template first. Only the audited differences
        # for this particular resource are then applied, using data rather than tpl.
        result[file] = (
            '{{- define ' + template + ' -}}\n' + original + '\n{{- end -}}\n'
            '{{- $obj := include ' + template + ' . | fromYaml -}}\n'
            '{{- include "govbiz.preserve" (list . $obj ' + json.dumps(key) + ') -}}\n'
        ).encode()
    result["templates/_govbiz.tpl"] = files[f"{UPSTREAM}/_govbiz.tpl"]
    result["templates/govbiz-retained.yaml"] = b'{{- include "govbiz.retained" . -}}\n'
    result["govbiz-values.yaml"] = files[f"{UPSTREAM}/{profile}/values.yaml"]
    result["govbiz-layout.json"] = json.dumps({"profile": profile, **layout}, sort_keys=True).encode()
    return result


def verify_tree(root, revision, profile, chart):
    """Check every tagged filename, mode and Git blob against the offline rendering inputs."""
    prefix = f"{RELEASE}/{profile}/"
    entries = git_bytes(root, "ls-tree", "-r", "-z", revision, "--", prefix).split(b"\0")
    # GitHub repositories use Git's SHA-1 object format. Chart authenticity uses SHA-256 above.
    expected = set()
    for path, contents in chart.items():
        blob = hashlib.sha1(b"blob %d\0" % len(contents) + contents, usedforsecurity=False).hexdigest()
        expected.add(f"100644 blob {blob}\t{prefix}{path}".encode())
    if set(filter(None, entries)) != expected:
        raise ValueError("Published Helm chart differs from the reviewed release")


def release_commit(root, sha, charts):
    """Append only the selected Helm charts to a temporary index based on the tested source."""
    if not charts:
        return sha
    with tempfile.TemporaryDirectory(prefix="govbiz-upstream-") as tmp:
        directory = Path(tmp).resolve()
        work = directory / "work"
        env = {**os.environ, "GIT_INDEX_FILE": str(directory / "index")}

        def git(*args):
            return subprocess.check_output(
                ["git", "-C", str(root), "--work-tree=" + str(work), *args], env=env, timeout=60
            ).decode().strip()

        if git_bytes(root, "ls-tree", sha, "--", RELEASE):
            raise ValueError("Reserved chart release directory is already tracked")
        for profile, chart in charts.items():
            write_files(work / RELEASE / profile, chart)
        git("read-tree", sha)
        git("-c", "core.autocrlf=false", "add", "--force", "--", RELEASE)
        tree = git("write-tree")
        for profile, chart in charts.items():
            verify_tree(root, tree, profile, chart)
        return git("-c", "user.name=github-actions[bot]", "-c",
                   "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                   "-c", "commit.gpgsign=false", "commit-tree", tree, "-p", sha,
                   "-m", "공식 Helm 차트 배포 구성 생성 · " + ", ".join(sorted(charts)))


def native_values(profile, values):
    """Pass image identity and resource limits through the chart's own settings."""
    def image(name, kind="Deployment"):
        pod = values["resources"][kind][name]["spec"]["template"]["spec"]
        if len(pod["containers"]) != 1:
            raise ValueError("Expected exactly one installed application container")
        container = pod["containers"][0]
        ref, digest = container["image"].split("@")
        if ":" in ref.split("/")[-1]:
            repo, tag = ref.rsplit(":", 1)
        else:
            repo, tag = ref, "latest"
        return ({"repository": repo, "tag": tag + "@" + digest,
                 "pullPolicy": container.get("imagePullPolicy", "IfNotPresent")}, container.get("resources", {}))

    if profile == "qdrant":
        ref, resources = image("qdrant", "StatefulSet")
        # Qdrant runs semverCompare on the tag. Restore the verified digest after rendering.
        tag = ref["tag"].split("@")[0]
        ref["tag"] = "" if tag == "latest" else tag
        return {"image": ref, "resources": resources}
    if profile == "prefect":
        ref, resources = image("prefect")
        ref["prefectTag"] = ref.pop("tag")
        return {"global": {"prefect": {"image": ref}}, "server": {"resources": resources}}
    result = {}
    for role in ("web", "worker"):
        ref, resources = image("langfuse-" + role)
        result[role] = {"image": ref, "resources": resources}
    return {"langfuse": result}


def differences(base, installed, path=()):
    """Keep the upstream manifest as the base. Pin differing fields, never replace a workload."""
    if base == installed:
        return
    if isinstance(base, dict) and isinstance(installed, dict):
        for key in sorted(base.keys() | installed.keys()):
            here = (*path, key)
            if key not in installed:
                yield {"path": here}
            elif key not in base:
                yield {"path": here, "value": installed[key]}
            else:
                yield from differences(base[key], installed[key], here)
    elif path == ("spec", "template", "spec", "containers"):
        if len(base) != 1 or len(installed) != 1:
            raise ValueError("Unexpected upstream sidecar")
        yield from differences(base[0], installed[0], (*path, 0))
    else:
        if path[-1] == "image":
            image = installed.split("@")[0]
            if base != image and base != installed.replace("@", ":latest@") and not (
                    path[-2] == 0 and ":" not in image.split("/")[-1] and base.startswith(image + ":")):
                raise ValueError("Unexpected upstream image")
        yield {"path": path, "value": installed}


def values_for_release(root, files, profile, namespace, name, values, wanted, helm):
    """Compare the stock release to the reviewed inventory before rendering the tagged chart."""
    lock, _ = package(files, profile)
    native = native_values(profile, values)
    folder = root / UPSTREAM / profile
    output = subprocess.check_output(
        [helm, "template", name, str(folder / (lock["name"] + "-" + lock["version"] + ".tgz")),
         "--namespace", namespace, "--skip-tests", "-f", str(folder / "values.yaml"), "-f", "-"],
        input=json.dumps(native).encode(), stderr=subprocess.PIPE, timeout=45,
    )
    original = {}
    for obj in yaml.safe_load_all(output):
        if not obj:
            continue
        key = obj["kind"] + "/" + obj["metadata"]["name"]
        if key in original:
            raise ValueError("Duplicate upstream object")
        original[key] = obj
    required = set(MANAGED[profile].values())
    excluded = {"qdrant": {"Service/qdrant-headless", "ServiceAccount/qdrant", "ConfigMap/qdrant"},
                "prefect": set(), "langfuse": {"Secret/langfuse-app"}}[profile]
    if any(item["kind"] == "Secret" and (item.get("data") or item.get("stringData")) for item in original.values()):
        raise ValueError("The official chart must use existing Secret references")
    if set(original) - excluded != required:
        raise ValueError("Review unexpected resources in the official Helm release")
    patches, retained = {}, []
    for (_, kind, resource), installed in wanted.items():
        key = kind + "/" + resource
        if key in required:
            patches[key] = list(differences(original[key], installed))
        else:
            retained.append(installed)
    if patches.keys() != required:
        raise ValueError("Missing upstream workload or service")
    native["govbiz"] = {"profile": profile, "existingClaims": values["existingClaims"],
                        "patches": patches, "retained": retained}
    return native
