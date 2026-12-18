"""Authenticated source configuration for a future guarded Compose cutover.

This module does not start, stop, recreate, or remove services. A cutover must
remain disabled until its complete restore lifecycle is independently verified.
"""

import hashlib
import json
import os
import posixpath
import re
import stat
import subprocess
from pathlib import Path

from infrastructure.compose.scripts import ops_compose_maintenance_recovery as recovery
from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper

SERVICES = ("ops-service", "ops-sync", "evaluation-runner")
ID = re.compile(r"^[0-9a-f]{64}$")
IMAGE = re.compile(r"^sha256:[0-9a-f]{64}$")


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def _translated_path(path, *, windows):
    try:
        path = os.fspath(path)
    except TypeError:
        raise ValueError("Invalid Compose input path") from None
    if not isinstance(path, str) or not path or "\x00" in path:
        raise ValueError("Invalid Compose input path")
    if not os.environ.get("WSL_DISTRO_NAME"):
        return path
    is_windows = bool(re.match(r"^[a-zA-Z]:[\\/]", path) or path.startswith("\\\\"))
    if is_windows == windows:
        return path
    if not is_windows and not path.startswith("/"):
        raise ValueError("Compose path must be absolute")
    result = subprocess.run(
        ["wslpath", "-w" if windows else "-u", path],
        capture_output=True,
        timeout=10,
        check=False,
    )
    if result.returncode or len(result.stdout) > 32768:
        raise ValueError("Compose path translation failed")
    translated = result.stdout.decode("utf-8").rstrip("\r\n")
    if not translated or "\x00" in translated or "\n" in translated:
        raise ValueError("Invalid translated Compose path")
    return translated


def _file(path):
    """Read a regular input file without accepting changes during the read."""
    original = path
    path = Path(_translated_path(path, windows=False))
    if not path.is_absolute():
        raise ValueError("Compose input paths must be absolute")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > 16 * 1024 * 1024:
            raise ValueError("Invalid Compose input file")
        digest = hashlib.sha256()
        while chunk := source.read(65536):
            digest.update(chunk)
        after = os.fstat(source.fileno())
    final = path.lstat()

    def fingerprint(item):
        return (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns)

    if fingerprint(before) != fingerprint(after) or fingerprint(after) != fingerprint(final):
        raise ValueError("Compose input changed during inspection")
    return {"path": original, "sha256": digest.hexdigest()}


def _inputs(files):
    if not isinstance(files, list) or not files or len(files) > 128:
        raise ValueError("Compose input files are required")
    result = [_file(file) for file in files]
    return result


def _render(project, compose_files, env_files, *, project_directory):
    """Hash the complete rendered config in memory; never expose its secrets."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", project):
        raise ValueError("Invalid Compose project")
    if not isinstance(env_files, list):
        raise ValueError("Invalid Compose environment inputs")
    first = _inputs(compose_files + env_files)
    local_directory = Path(_translated_path(project_directory, windows=False))
    if not local_directory.is_absolute() or not local_directory.is_dir():
        raise ValueError("Compose project directory is unavailable")
    command = [
        "docker",
        "compose",
        "--project-name",
        project,
        "--project-directory",
        _translated_path(project_directory, windows=True),
    ]
    for file in env_files:
        command.extend(["--env-file", _translated_path(file, windows=True)])
    for file in compose_files:
        command.extend(["--file", _translated_path(file, windows=True)])
    command.extend(["--profile", "*"])
    render_command = [*command, "config", "--format", "json"]
    raw = helper.storage.run(render_command, timeout=120)
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("Rendered Compose configuration is too large")
    value = json.loads(raw)
    if (
        not isinstance(value, dict)
        or value.get("name") != project
        or not isinstance(value.get("services"), dict)
    ):
        raise ValueError("Invalid rendered Compose configuration")
    hashes = {}
    lines = (
        helper.storage.run([*command, "config", "--hash", "*"], timeout=120)
        .decode("utf-8")
        .splitlines()
    )
    for line in lines:
        fields = line.split()
        if len(fields) != 2 or not re.fullmatch(r"[0-9a-f]{64}", fields[1]) or fields[0] in hashes:
            raise ValueError("Invalid Compose configuration hash")
        hashes[fields[0]] = fields[1]
    repeated = helper.storage.run(render_command, timeout=120)
    if len(repeated) > 16 * 1024 * 1024 or _digest(json.loads(repeated)) != _digest(value):
        raise ValueError("Compose rendering changed during inspection")
    if _inputs(compose_files + env_files) != first:
        raise ValueError("Compose input changed while rendering")
    images = {}
    for service in SERVICES:
        entry = value["services"].get(service)
        if not isinstance(entry, dict) or not isinstance(entry.get("image"), str):
            raise ValueError("Compose service image is missing")
        images[service] = entry["image"]
    if not set(SERVICES).issubset(hashes):
        raise ValueError("Compose service hash is missing")
    return {
        "inputs": first,
        "render_sha256": _digest(value),
        "images": images,
        "service_hashes": {service: hashes[service] for service in SERVICES},
    }


def _normalize_environment(config):
    """Compare unordered Docker environment values without exposing secrets."""
    values = config.get("Env")
    if values is None:
        return
    if not isinstance(values, list):
        raise ValueError("Invalid container environment")
    names = set()
    for value in values:
        if not isinstance(value, str) or "=" not in value:
            raise ValueError("Invalid container environment entry")
        name = value.split("=", 1)[0]
        if not name or name in names:
            raise ValueError("Duplicate or empty container environment name")
        names.add(name)
    config["Env"] = sorted(values, key=lambda value: value.split("=", 1)[0])


def _normalize_mount_order(host, mounts):
    """Canonicalize bind order only when all actual mount targets are independent."""
    binds = host.get("Binds")
    if not isinstance(binds, list) or any(not isinstance(item, str) for item in binds):
        return host, mounts
    destinations = []
    for mount in mounts:
        if not isinstance(mount, dict):
            return host, mounts
        destination = mount.get("Destination")
        if (
            not isinstance(destination, str)
            or not destination.startswith("/")
            or ":" in destination
            or "\x00" in destination
            or destination != posixpath.normpath(destination)
        ):
            return host, mounts
        destinations.append(destination)
    if len(set(destinations)) != len(destinations) or any(
        left != right and (right.startswith(left.rstrip("/") + "/") or left == "/")
        for left in destinations
        for right in destinations
    ):
        return host, mounts
    matched = []
    for binding in binds:
        targets = [
            destination
            for destination in destinations
            if re.search(re.escape(":" + destination) + r"(?::[^:]*)?$", binding)
        ]
        if len(targets) != 1:
            return host, mounts
        matched.append(targets[0])
    if len(set(matched)) != len(matched):
        return host, mounts
    host["Binds"] = sorted(binds)
    return host, sorted(mounts, key=lambda item: item["Destination"])

def _matches_replacement(labels, replaced_id, compose_name):
    # Compose 2.38 records the previous container ID, while newer releases
    # record the service name and replica number. Both come from the journal.
    return (
        isinstance(replaced_id, str)
        and ID.fullmatch(replaced_id) is not None
        and isinstance(compose_name, str)
        and bool(compose_name)
        and labels.get("com.docker.compose.replace") in (replaced_id, compose_name)
    )


def _service_config(
    item, project, service, *, replacement=None, created_networks=None, original_oom=None
):
    """Derive a secret-safe equality digest from actual Docker inspection."""
    if not isinstance(item, dict):
        raise ValueError("Missing container inspection")
    identity, image = item.get("Id"), item.get("Image")
    if not isinstance(identity, str) or not ID.fullmatch(identity):
        raise ValueError("Invalid container identity")
    if not isinstance(image, str) or not IMAGE.fullmatch(image):
        raise ValueError("Invalid image identity")
    config = dict(item.get("Config") or {})
    _normalize_environment(config)
    labels = dict(config.get("Labels") or {})
    if replacement is not None:
        replaced_id, compose_name, original_label = replacement
        if not _matches_replacement(labels, replaced_id, compose_name):
            raise ValueError("Recreated service replacement identity differs")
        if original_label is None:
            labels.pop("com.docker.compose.replace", None)
        else:
            labels["com.docker.compose.replace"] = original_label
    config["Labels"] = labels
    if (
        labels.get("com.docker.compose.project") != project
        or labels.get("com.docker.compose.service") != service
    ):
        raise ValueError("Unexpected Compose container ownership")
    if config.get("Hostname") == identity[:12]:
        config["Hostname"] = "<container-id>"
    mounts = item.get("Mounts")
    host = item.get("HostConfig")
    network = (item.get("NetworkSettings") or {}).get("Networks")
    if (
        not isinstance(mounts, list)
        or not isinstance(host, dict)
        or not isinstance(network, dict)
        or not network
    ):
        raise ValueError("Incomplete container inspection")
    host, mounts = _normalize_mount_order(dict(host), mounts)
    if created_networks is not None:
        if (item.get("State") or {}).get("Status") != "created" or set(created_networks) != set(
            network
        ):
            raise ValueError("Created service network state differs")
        if original_oom is None and host.get("OomKillDisable") is False:
            host["OomKillDisable"] = None
    normalized = {}
    for name, details in network.items():
        if not isinstance(details, dict):
            raise ValueError("Invalid container network")
        aliases = details.get("Aliases") or []
        if not isinstance(aliases, list):
            raise ValueError("Invalid network aliases")
        network_id = details.get("NetworkID")
        if created_networks is not None and network_id == "":
            network_id = created_networks[name]
        normalized[name] = {
            "NetworkID": network_id,
            "Aliases": sorted(alias for alias in aliases if alias not in (identity, identity[:12])),
            "IPAMConfig": details.get("IPAMConfig"),
            "DriverOpts": details.get("DriverOpts"),
        }
    # Preserve every Config/HostConfig field, including environment and mounts,
    # in the hash, while emitting none of their values into the journal.
    value = {
        "image": image,
        "config": config,
        "host": host,
        "mounts": mounts,
        "networks": normalized,
    }
    return {"id": identity, "image": image, "inspection_sha256": _digest(value)}


def _compose_name(item, project, service):
    labels = item["Config"].get("Labels") or {}
    number = labels.get("com.docker.compose.container-number")
    if not isinstance(number, str) or not re.fullmatch(r"[1-9][0-9]*", number):
        raise ValueError("Invalid Compose container number")
    name = service + "-" + number
    if item.get("Name") != "/" + project + "-" + name:
        raise ValueError("Compose container name differs")
    return name


def create_journal(
    output,
    key,
    *,
    project,
    compose_files,
    env_files,
    source,
    target_compose_files,
    target_env_files,
    target_images,
):
    """Seal original settings before any recreation. No service is changed."""
    if set(source) != set(SERVICES) or set(target_images) != set(SERVICES):
        raise ValueError("All cutover services must be pinned")
    if any(
        not isinstance(image, str) or not IMAGE.fullmatch(image) for image in target_images.values()
    ):
        raise ValueError("Target images must be immutable")
    from infrastructure.compose.scripts.ops_compose_upgrade_handoff import _archive_fingerprint

    archive_identity = _archive_fingerprint(output)
    original_items = {service: helper.storage.inspect(source[service]) for service in SERVICES}
    original = {
        service: _service_config(original_items[service], project, service) for service in SERVICES
    }
    for service in SERVICES:
        original[service]["networks"] = {
            name: value.get("NetworkID")
            for name, value in original_items[service]["NetworkSettings"]["Networks"].items()
        }
        original[service]["oom_kill_disable"] = original_items[service]["HostConfig"].get(
            "OomKillDisable"
        )
        original[service]["compose_name"] = _compose_name(original_items[service], project, service)
        original[service]["replace_label"] = (
            original_items[service]["Config"].get("Labels") or {}
        ).get("com.docker.compose.replace")
    working_dirs = {
        (original_items[service]["Config"].get("Labels") or {}).get(
            "com.docker.compose.project.working_dir"
        )
        for service in SERVICES
    }
    if len(working_dirs) != 1 or not isinstance(next(iter(working_dirs)), str):
        raise ValueError("Compose project working directory differs")
    project_directory = next(iter(working_dirs))
    rendered = _render(project, compose_files, env_files, project_directory=project_directory)
    target_rendered = _render(
        project, target_compose_files, target_env_files, project_directory=project_directory
    )
    for service in SERVICES:
        labels = original_items[service]["Config"].get("Labels") or {}
        if labels.get("com.docker.compose.config-hash") != rendered["service_hashes"][service]:
            raise ValueError("Original container does not match rendered Compose configuration")
    if target_rendered["images"] != target_images:
        raise ValueError("Target Compose images are not the pinned image IDs")
    if any(original[service]["id"] != source[service] for service in SERVICES):
        raise ValueError("Original container inspection identity changed")
    if len(set(source.values())) != len(SERVICES):
        raise ValueError("Original services share an identity")
    if _archive_fingerprint(output) != archive_identity:
        raise ValueError("Backup changed while creating cutover journal")
    payload = {
        "version": 1,
        "project": project,
        "project_directory": project_directory,
        "compose_files": compose_files,
        "env_files": env_files,
        "original_render": rendered,
        "original_services": original,
        "backup_sha256": archive_identity[1],
        "target_compose_files": target_compose_files,
        "target_env_files": target_env_files,
        "target_render": target_rendered,
        "target_images": target_images,
    }
    path = recovery.private_path(str(output) + ".compose-cutover")
    helper._write(path, key, payload)
    return payload


def record_replacement_intent(output, key):
    """Authenticate original IDs and Compose names immediately before replacement."""
    from infrastructure.compose.scripts.ops_compose_upgrade_handoff import _archive_fingerprint

    path = recovery.private_path(str(output) + ".compose-cutover")
    saved = helper._read(path, key)
    if _archive_fingerprint(output)[1] != saved["backup_sha256"]:
        raise ValueError("Verified backup changed")
    rendered = _render(
        saved["project"],
        saved["compose_files"],
        saved["env_files"],
        project_directory=saved["project_directory"],
    )
    if rendered != saved["original_render"]:
        raise ValueError("Original Compose configuration changed")
    identities = {}
    for service in SERVICES:
        expected = saved["original_services"][service]
        item = helper.storage.inspect(expected["id"])
        actual = _service_config(item, saved["project"], service)
        if (
            actual["id"] != expected["id"]
            or actual["image"] != expected["image"]
            or actual["inspection_sha256"] != expected["inspection_sha256"]
            or _compose_name(item, saved["project"], service) != expected["compose_name"]
        ):
            raise ValueError("Original service changed before replacement")
        identities[service] = {"id": expected["id"], "compose_name": expected["compose_name"]}
    intent_path = recovery.private_path(str(output) + ".compose-cutover-intent")
    helper._write(
        intent_path,
        key,
        {
            "version": 1,
            "backup_sha256": saved["backup_sha256"],
            "project": saved["project"],
            "identities": identities,
        },
    )


def record_replacement_targets(output, key, identities):
    """Seal actual target IDs before rollback; this does not authorize cutover."""
    from infrastructure.compose.scripts.ops_compose_upgrade_handoff import _archive_fingerprint

    path = recovery.private_path(str(output) + ".compose-cutover")
    saved = helper._read(path, key)
    intent_path = recovery.private_path(str(output) + ".compose-cutover-intent")
    intent = helper._read(intent_path, key)
    expected_intent = {
        "version": 1,
        "backup_sha256": saved["backup_sha256"],
        "project": saved["project"],
        "identities": {
            service: {
                "id": saved["original_services"][service]["id"],
                "compose_name": saved["original_services"][service]["compose_name"],
            }
            for service in SERVICES
        },
    }
    if intent != expected_intent:
        raise ValueError("Replacement intent differs")
    if set(identities) != set(SERVICES) or len(set(identities.values())) != len(SERVICES):
        raise ValueError("Replacement service identities differ")
    if _archive_fingerprint(output)[1] != saved["backup_sha256"]:
        raise ValueError("Verified backup changed")
    rendered = _render(
        saved["project"],
        saved["target_compose_files"],
        saved["target_env_files"],
        project_directory=saved["project_directory"],
    )
    if rendered != saved["target_render"]:
        raise ValueError("Target Compose configuration changed")
    for service in SERVICES:
        item = helper.storage.inspect(identities[service])
        inspected = _service_config(item, saved["project"], service)
        labels = item["Config"].get("Labels") or {}
        original = saved["original_services"][service]
        if (
            inspected["id"] != identities[service]
            or inspected["image"] != saved["target_images"][service]
            or not _matches_replacement(labels, original["id"], original["compose_name"])
            or _compose_name(item, saved["project"], service) != original["compose_name"]
            or labels.get("com.docker.compose.config-hash") != rendered["service_hashes"][service]
        ):
            raise ValueError("Target service identity or configuration differs")
    target_path = recovery.private_path(str(output) + ".compose-cutover-target")
    target_names = {
        service: saved["original_services"][service]["compose_name"] for service in SERVICES
    }
    helper._write(
        target_path,
        key,
        {
            "version": 1,
            "backup_sha256": saved["backup_sha256"],
            "project": saved["project"],
            "identities": identities,
            "compose_names": target_names,
        },
    )


def verify_recreated_original(output, key, source):
    """Re-authenticate all original inputs and recreated services before resuming."""
    path = recovery.private_path(str(output) + ".compose-cutover")
    saved = helper._read(path, key)
    if (
        not isinstance(saved, dict)
        or set(saved)
        != {
            "version",
            "project",
            "project_directory",
            "compose_files",
            "env_files",
            "original_render",
            "original_services",
            "backup_sha256",
            "target_compose_files",
            "target_env_files",
            "target_render",
            "target_images",
        }
        or saved["version"] != 1
    ):
        raise ValueError("Invalid Compose cutover journal")
    if set(source) != set(SERVICES) or set(saved["original_services"]) != set(SERVICES):
        raise ValueError("Original Compose services differ")
    if (
        _render(
            saved["project"],
            saved["compose_files"],
            saved["env_files"],
            project_directory=saved["project_directory"],
        )
        != saved["original_render"]
    ):
        raise ValueError("Original Compose configuration changed")
    from infrastructure.compose.scripts.ops_compose_upgrade_handoff import _archive_fingerprint

    archive_identity = _archive_fingerprint(output)
    if archive_identity[1] != saved["backup_sha256"]:
        raise ValueError("Verified backup changed")
    target_path = recovery.private_path(str(output) + ".compose-cutover-target")
    target = helper._read(target_path, key)
    if (
        not isinstance(target, dict)
        or set(target) != {"version", "backup_sha256", "project", "identities", "compose_names"}
        or target["version"] != 1
        or target["backup_sha256"] != saved["backup_sha256"]
        or target["project"] != saved["project"]
        or set(target["identities"]) != set(SERVICES)
        or target["compose_names"]
        != {service: saved["original_services"][service]["compose_name"] for service in SERVICES}
    ):
        raise ValueError("Invalid replacement identity record")
    identities = {}
    for service in SERVICES:
        expected = saved["original_services"][service]
        item = helper.storage.inspect(source[service])
        actual = _service_config(
            item,
            saved["project"],
            service,
            replacement=(
                target["identities"][service],
                target["compose_names"][service],
                expected["replace_label"],
            ),
        )
        if (
            actual["id"] != source[service]
            or _compose_name(item, saved["project"], service) != expected["compose_name"]
            or set(expected)
            != {
                "id",
                "image",
                "inspection_sha256",
                "replace_label",
                "compose_name",
                "networks",
                "oom_kill_disable",
            }
            or actual["image"] != expected["image"]
            or actual["inspection_sha256"] != expected["inspection_sha256"]
        ):
            raise ValueError("Recreated original service does not match")
        identities[service] = actual["id"]
    if len(set(identities.values())) != len(SERVICES):
        raise ValueError("Recreated services share an identity")
    if _archive_fingerprint(output) != archive_identity:
        raise ValueError("Verified backup changed during service inspection")
    return identities


def guard_original_recovery(output):
    """Never restart old writers once any commit marker exists, even if damaged."""
    if os.path.lexists(str(output) + ".compose-cutover-commit"):
        raise ValueError("A cutover commit marker exists; old-writer recovery is forbidden")


def verify_committed_cutover(output, key, *, project, identities, source, stop_output=None):
    """Delegate to guarded cutover marker verification."""
    from infrastructure.compose.scripts.ops_compose_release_commit import verify

    return verify(
        output, key, project=project, identities=identities, source=source, stop_output=stop_output
    )
