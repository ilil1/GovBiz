"""Guarded comparison of actual target containers to authenticated originals."""

import copy
import json
import re

from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_maintenance_recovery as recovery
from infrastructure.compose.scripts import ops_compose_release_journal as journal
from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper

ALLOWED = {"/app/apps", "/app/config", "/app/manage.py"}


def _projection(
    item,
    service,
    *,
    networks=None,
    original_oom=None,
    stopped_runtime=False,
    drop_original_code=False,
):
    identity = item["Id"]
    config = copy.deepcopy(item["Config"])
    journal._normalize_environment(config)
    host = copy.deepcopy(item["HostConfig"])
    mounts = copy.deepcopy(item["Mounts"])
    labels = config.get("Labels") or {}
    for name in (
        "com.docker.compose.config-hash",
        "com.docker.compose.replace",
        "com.docker.compose.image",
        "com.docker.compose.project.config_files",
    ):
        labels.pop(name, None)
    config["Labels"] = labels
    config.pop("Image", None)
    if config.get("Hostname") == identity[:12]:
        config["Hostname"] = "<container-id>"
    # Docker reports source, access mode and propagation for every bind in Mounts.
    host.pop("Binds", None)
    if networks is not None:
        state = item.get("State") or {}
        status = state.get("Status")
        if state.get("Running") is not False or state.get("Restarting") is not False:
            raise ValueError("Target container must remain stopped")
        if status == "exited":
            finished = state.get("FinishedAt")
            policy = host.get("RestartPolicy", {}).get("Name")
            clean_precommit_api = service == "ops-service" and policy in ("", "no")
            clean_recorded_stop = stopped_runtime and policy in ("", "no", "unless-stopped")
            if (
                not (clean_precommit_api or clean_recorded_stop)
                or type(state.get("ExitCode")) is not int
                or state["ExitCode"] not in ((0, 143) if clean_recorded_stop else (0,))
                or state.get("OOMKilled") is True
                or not isinstance(finished, str)
                or not finished
                or finished.startswith("0001-")
            ):
                raise ValueError("Target readiness shutdown is not confirmed")
        elif status != "created":
            raise ValueError("Target container has an unsupported stopped state")
        if original_oom is None and host.get("OomKillDisable") is False:
            host["OomKillDisable"] = None
    if drop_original_code and service in {"ops-service", "ops-sync"}:
        code = [mount for mount in mounts if mount.get("Destination") in ALLOWED]
        if (
            len(code) != len(ALLOWED)
            or {mount.get("Destination") for mount in code} != ALLOWED
            or any(mount.get("Type") != "bind" for mount in code)
        ):
            raise ValueError("Original code bind set differs")
        mounts = [mount for mount in mounts if mount.get("Destination") not in ALLOWED]
    elif service in journal.SERVICES:
        if any(
            isinstance(mount.get("Destination"), str)
            and (mount["Destination"] == "/app" or mount["Destination"].startswith("/app/"))
            for mount in mounts
        ):
            raise ValueError("Target contains an application code mount")
    # Docker Desktop may describe the same Windows bind as a drive path or
    # /run/desktop/mnt/host/c/... after recreation. Normalize only bind sources;
    # volume identities, destination, access and all other fields remain exact.
    for mount in mounts:
        if mount.get("Type") == "bind":
            mount["Source"] = quiet._host_path(mount.get("Source"))
    mounts.sort(key=lambda value: value.get("Destination", ""))
    network = (item.get("NetworkSettings") or {}).get("Networks") or {}
    if not network or (networks is not None and set(network) != set(networks)):
        raise ValueError("Target network set differs")
    normalized = {}
    for name, value in network.items():
        actual = value.get("NetworkID")
        if networks is not None and actual == "":
            actual = networks[name]
        normalized[name] = {
            "NetworkID": actual,
            "Aliases": sorted(
                x for x in (value.get("Aliases") or []) if x not in (identity, identity[:12])
            ),
            "IPAMConfig": value.get("IPAMConfig"),
            "DriverOpts": value.get("DriverOpts"),
        }
    return journal._digest(
        {"config": config, "host": host, "mounts": mounts, "networks": normalized}
    )


def record_baseline(output, key):
    saved = helper._read(recovery.private_path(str(output) + ".compose-cutover"), key)
    rows = {}
    for service in journal.SERVICES:
        expected = saved["original_services"][service]
        item = helper.storage.inspect(expected["id"])
        checked = journal._service_config(item, saved["project"], service)
        if (
            checked["id"] != expected["id"]
            or checked["inspection_sha256"] != expected["inspection_sha256"]
        ):
            raise ValueError("Original service changed before target baseline")
        rows[service] = _projection(item, service, drop_original_code=True)
    helper._write(
        recovery.private_path(str(output) + ".compose-cutover-baseline"),
        key,
        {
            "version": 1,
            "project": saved["project"],
            "backup": saved["backup_sha256"],
            "projections": rows,
        },
    )


def _verify_rendered_mounts(saved):
    rendered = journal._render(
        saved["project"],
        saved["target_compose_files"],
        saved["target_env_files"],
        project_directory=saved["project_directory"],
    )
    if rendered != saved["target_render"]:
        raise ValueError("Target Compose input changed")
    command = [
        "docker",
        "compose",
        "--project-name",
        saved["project"],
        "--project-directory",
        journal._translated_path(saved["project_directory"], windows=True),
    ]
    for file in saved["target_env_files"]:
        command += ["--env-file", journal._translated_path(file, windows=True)]
    for file in saved["target_compose_files"]:
        command += ["--file", journal._translated_path(file, windows=True)]
    raw = helper.storage.run(
        [*command, "--profile", "*", "config", "--format", "json"], timeout=120
    )
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("Target Compose configuration is too large")
    config = json.loads(raw)
    if journal._digest(config) != saved["target_render"]["render_sha256"]:
        raise ValueError("Target Compose rendering changed")
    for service in journal.SERVICES:
        volumes = config["services"][service].get("volumes", [])
        if any(
            isinstance(entry.get("target"), str)
            and (entry["target"] == "/app" or entry["target"].startswith("/app/"))
            for entry in volumes
        ):
            raise ValueError("Rendered target contains an application code mount")


def _verify_stopped_context(output, key, identities, stopped_context):
    if not isinstance(stopped_context, dict) or set(stopped_context) != {
        "identities",
        "source",
        "stop_output",
    }:
        raise ValueError("Authenticated stopped-runtime context is required")
    full = stopped_context["identities"]
    if not isinstance(full, dict) or any(
        full.get(name) != identities[name] for name in journal.SERVICES
    ):
        raise ValueError("Stopped-runtime identities differ from target")
    try:
        from infrastructure.compose.scripts.ops_compose_release_runtime import verify_stopped_runtime
    except ImportError:
        raise ValueError("Stopped-runtime verification is unavailable") from None
    if verify_stopped_runtime(output, key, **stopped_context) is not None:
        raise ValueError("Stopped-runtime verification returned an unexpected result")


def _verify_committed_resume(output, key, saved, identities):
    """Authenticate a committed marker before accepting previously stopped targets."""
    from infrastructure.compose.scripts.ops_compose_upgrade_handoff import _archive_fingerprint

    marker = helper._read(recovery.private_path(str(output) + ".compose-cutover-commit"), key)
    if (
        not isinstance(marker, dict)
        or set(marker) != {"version", "project", "backup", "identities", "fingerprints", "image", "precommit_sha256", "origin_sha256"}
        or marker["version"] != 1
        or marker["project"] != saved["project"]
        or marker["backup"] != saved["backup_sha256"]
        or marker["image"] != saved["target_images"]["ops-service"]
        or not isinstance(marker["identities"], dict)
        or any(marker["identities"].get(name) != identities[name] for name in journal.SERVICES)
        or _archive_fingerprint(output)[1] != marker["backup"]
        or _archive_fingerprint(recovery.private_path(str(output) + ".precommit-proof"))[1] != marker["precommit_sha256"]
        or _archive_fingerprint(recovery.private_path(str(output) + ".compose-cutover-origin"))[1] != marker["origin_sha256"]
    ):
        raise ValueError("Committed resume evidence differs")


def verify_targets(output, key, identities, *, stopped_context=None, committed_resume=False):
    """Validate actual target configuration against the pinned Compose rendering."""
    saved = helper._read(recovery.private_path(str(output) + ".compose-cutover"), key)
    baseline = helper._read(recovery.private_path(str(output) + ".compose-cutover-baseline"), key)
    if (
        set(baseline) != {"version", "project", "backup", "projections"}
        or baseline["version"] != 1
        or baseline["project"] != saved["project"]
        or baseline["backup"] != saved["backup_sha256"]
        or set(baseline["projections"]) != set(journal.SERVICES)
        or set(identities) != set(journal.SERVICES)
    ):
        raise ValueError("Target baseline differs")
    if stopped_context is not None:
        _verify_stopped_context(output, key, identities, stopped_context)
    if committed_resume:
        _verify_committed_resume(output, key, saved, identities)
    from infrastructure.compose.scripts.ops_compose_upgrade_handoff import _archive_fingerprint

    archive = _archive_fingerprint(output)
    target = helper._read(recovery.private_path(str(output) + ".compose-cutover-target"), key)
    names = {
        service: saved["original_services"][service]["compose_name"] for service in journal.SERVICES
    }
    if (
        archive[1] != saved["backup_sha256"]
        or not isinstance(target, dict)
        or set(target) != {"version", "backup_sha256", "project", "identities", "compose_names"}
        or target["version"] != 1
        or target["backup_sha256"] != saved["backup_sha256"]
        or target["project"] != saved["project"]
        or target["identities"] != identities
        or target["compose_names"] != names
    ):
        raise ValueError("Target identity record differs")
    _verify_rendered_mounts(saved)
    for service in journal.SERVICES:
        expected = saved["original_services"][service]
        item = helper.storage.inspect(identities[service])
        labels = item["Config"].get("Labels") or {}
        if (
            item.get("Id") != identities[service]
            or item.get("Image") != saved["target_images"][service]
            or labels.get("com.docker.compose.config-hash")
            != saved["target_render"]["service_hashes"][service]
            or not journal._matches_replacement(labels, expected["id"], expected["compose_name"])
            or journal._compose_name(item, saved["project"], service) != expected["compose_name"]
        ):
            raise ValueError("Target ownership differs")
        networks = expected["networks"]
        for name, original_id in networks.items():
            actual_id = (
                helper.storage.run(
                    ["docker", "network", "inspect", "--format", "{{.Id}}", name], timeout=30
                )
                .decode("ascii")
                .strip()
            )
            if not re.fullmatch(r"[0-9a-f]{64}", actual_id) or actual_id != original_id:
                raise ValueError("Target network identity differs")
        if committed_resume and (item.get("State") or {}).get("Status") == "exited":
            if item.get("RestartCount") != 0 or (item.get("State") or {}).get("OOMKilled") is not False:
                raise ValueError("Committed target restart or OOM state is unsafe")
        if (
            _projection(
                item,
                service,
                networks=networks,
                original_oom=expected["oom_kill_disable"],
                stopped_runtime=stopped_context is not None or committed_resume,
            )
            != baseline["projections"][service]
        ):
            raise ValueError("Target runtime configuration differs")

    if _archive_fingerprint(output) != archive:
        raise ValueError("Backup changed during target inspection")
    if stopped_context is not None:
        _verify_stopped_context(output, key, identities, stopped_context)
