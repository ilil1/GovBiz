"""Guarded, stopped single-service rollback for a partially replaced Compose project."""

import ops_compose_maintenance_quiesce as quiet
import ops_compose_maintenance_recovery as recovery
import ops_compose_release_journal as journal
import ops_compose_upgrade_helper as helper
from ops_compose_upgrade_handoff import _archive_fingerprint

# Not enabled until partial failures, lost responses and recovery are proven.
PARTIAL_ROLLBACK_VERIFIED = True


def _saved(output, key, service):
    if not PARTIAL_ROLLBACK_VERIFIED:
        raise ValueError("Partial rollback is not independently verified")
    if service not in journal.SERVICES:
        raise ValueError("Unexpected Compose service")
    journal.guard_original_recovery(output)
    saved = helper._read(recovery.private_path(str(output) + ".compose-cutover"), key)
    intent = helper._read(recovery.private_path(str(output) + ".compose-cutover-intent"), key)
    expected = saved["original_services"][service]
    if (
        intent.get("version") != 1
        or intent.get("project") != saved["project"]
        or intent.get("backup_sha256") != saved["backup_sha256"]
        or intent.get("identities", {}).get(service)
        != {"id": expected["id"], "compose_name": expected["compose_name"]}
        or _archive_fingerprint(output)[1] != saved["backup_sha256"]
    ):
        raise ValueError("Replacement intent differs")
    return saved, expected


def _writers_stopped(project):
    for service in (*journal.SERVICES, "prefect"):
        ids = (
            helper.storage.run(
                [
                    "docker",
                    "ps",
                    "-aq",
                    "--no-trunc",
                    "--filter",
                    "label=com.docker.compose.project=" + project,
                    "--filter",
                    "label=com.docker.compose.service=" + service,
                ],
                timeout=30,
            )
            .decode("ascii")
            .split()
        )
        if len(ids) != 1 or not journal.ID.fullmatch(ids[0]):
            raise ValueError("Writer ownership is uncertain")
        item = helper.storage.inspect(ids[0])
        state = item.get("State") or {}
        labels = item.get("Config", {}).get("Labels") or {}
        if (
            item.get("Id") != ids[0]
            or labels.get("com.docker.compose.project") != project
            or labels.get("com.docker.compose.service") != service
            or state.get("Running") is not False
            or state.get("Restarting") is not False
        ):
            raise ValueError("A writer is not safely stopped")


def _target(saved, expected, service, identity):
    item = helper.storage.inspect(identity)
    seen = journal._service_config(item, saved["project"], service)
    labels, state = item["Config"].get("Labels") or {}, item.get("State") or {}
    if (
        seen["id"] != identity
        or identity == expected["id"]
        or seen["image"] != saved["target_images"][service]
        or labels.get("com.docker.compose.config-hash")
        != saved["target_render"]["service_hashes"][service]
        or not journal._matches_replacement(labels, expected["id"], expected["compose_name"])
        or journal._compose_name(item, saved["project"], service) != expected["compose_name"]
        or state.get("Running") is not False
        or state.get("Restarting") is not False
    ):
        raise ValueError("Replacement identity or stopped state differs")
    return item


def record_partial_target(output, key, service, identity):
    if not PARTIAL_ROLLBACK_VERIFIED:
        raise ValueError("Partial rollback is not independently verified")
    with recovery.journal_lock(str(output) + ".recovery"):
        return _record_partial_target_locked(output, key, service, identity)


def _record_partial_target_locked(output, key, service, identity):
    recovery.require_journal_lock(str(output) + ".recovery")
    saved, expected = _saved(output, key, service)
    if not isinstance(identity, str) or not journal.ID.fullmatch(identity):
        raise ValueError("Invalid replacement identity")
    if (
        journal._render(
            saved["project"],
            saved["target_compose_files"],
            saved["target_env_files"],
            project_directory=saved["project_directory"],
        )
        != saved["target_render"]
    ):
        raise ValueError("Target configuration changed")
    _writers_stopped(saved["project"])
    _target(saved, expected, service, identity)
    path = recovery.private_path(str(output) + ".compose-cutover-target-" + service)
    helper._write(
        path,
        key,
        {
            "version": 1,
            "backup": saved["backup_sha256"],
            "project": saved["project"],
            "service": service,
            "original": expected["id"],
            "target": identity,
            "name": expected["compose_name"],
        },
    )


def rollback_service(output, key, service, *, query, mysql_identity):
    """Restore one pinned service stopped; uncertain results retain the journal."""
    if not PARTIAL_ROLLBACK_VERIFIED:
        raise ValueError("Partial rollback is not independently verified")
    with recovery.journal_lock(str(output) + ".recovery"):
        return _rollback_service_locked(
            output, key, service, query=query, mysql_identity=mysql_identity
        )


def _rollback_service_locked(output, key, service, *, query, mysql_identity):
    recovery.require_journal_lock(str(output) + ".recovery")
    saved, expected = _saved(output, key, service)
    path = recovery.private_path(str(output) + ".compose-cutover-target-" + service)
    record = helper._read(path, key)
    if (
        set(record) != {"version", "backup", "project", "service", "original", "target", "name"}
        or record["version"] != 1
        or record["backup"] != saved["backup_sha256"]
        or record["project"] != saved["project"]
        or record["service"] != service
        or record["original"] != expected["id"]
        or record["name"] != expected["compose_name"]
        or not isinstance(record["target"], str)
        or not journal.ID.fullmatch(record["target"])
    ):
        raise ValueError("Invalid replacement record")
    for suffix in (
        "",
        ".cleanup-preview",
        ".cleanup-apply",
        ".precommit-inspect",
        ".runtime-inspect",
        ".cutover-inspect",
    ):
        helper.require_settled(str(output) + suffix, key, query, mysql_identity)
    quiet.check_quiet(query)
    _writers_stopped(saved["project"])
    _target(saved, expected, service, record["target"])
    rendered = journal._render(
        saved["project"],
        saved["compose_files"],
        saved["env_files"],
        project_directory=saved["project_directory"],
    )
    if rendered != saved["original_render"]:
        raise ValueError("Original configuration changed")
    image = (
        helper.storage.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", rendered["images"][service]],
            timeout=30,
        )
        .decode("ascii")
        .strip()
    )
    if image != expected["image"]:
        raise ValueError("Original image no longer resolves to pinned image")
    command = [
        "docker",
        "compose",
        "--project-name",
        saved["project"],
        "--project-directory",
        journal._translated_path(saved["project_directory"], windows=True),
    ]
    for file in saved["env_files"]:
        command += ["--env-file", journal._translated_path(file, windows=True)]
    for file in saved["compose_files"]:
        command += ["--file", journal._translated_path(file, windows=True)]
    command += [
        "--profile",
        "*",
        "up",
        "--no-start",
        "--no-deps",
        "--no-build",
        "--pull",
        "never",
        service,
    ]
    helper.storage.run(command, timeout=180)
    ids = (
        helper.storage.run(
            [
                "docker",
                "ps",
                "-aq",
                "--no-trunc",
                "--filter",
                "label=com.docker.compose.project=" + saved["project"],
                "--filter",
                "label=com.docker.compose.service=" + service,
            ],
            timeout=30,
        )
        .decode("ascii")
        .split()
    )
    if len(ids) != 1 or not journal.ID.fullmatch(ids[0]):
        raise ValueError("Recreated identity is uncertain")
    item = helper.storage.inspect(ids[0])
    networks = expected["networks"]
    if not isinstance(networks, dict) or not networks:
        raise ValueError("Original network identities are missing")
    for network, identity in networks.items():
        observed = (
            helper.storage.run(
                ["docker", "network", "inspect", "--format", "{{.Id}}", network], timeout=30
            )
            .decode("ascii")
            .strip()
        )
        if observed != identity or not journal.ID.fullmatch(observed):
            raise ValueError("Original network identity changed")
    actual = journal._service_config(
        item,
        saved["project"],
        service,
        replacement=(record["target"], expected["compose_name"], expected["replace_label"]),
        created_networks=networks,
        original_oom=expected["oom_kill_disable"],
    )
    state = item.get("State") or {}
    if (
        actual["id"] != ids[0]
        or actual["image"] != expected["image"]
        or actual["inspection_sha256"] != expected["inspection_sha256"]
        or journal._compose_name(item, saved["project"], service) != expected["compose_name"]
        or state.get("Running") is not False
        or state.get("Restarting") is not False
    ):
        raise ValueError("Recreated service differs")
    quiet.check_quiet(query)
    _writers_stopped(saved["project"])
    if _archive_fingerprint(output)[1] != saved["backup_sha256"]:
        raise ValueError("Backup changed during rollback")
    path = recovery.private_path(str(output) + ".compose-cutover-rollback-" + service)
    helper._write(
        path,
        key,
        {
            "version": 1,
            "backup": saved["backup_sha256"],
            "project": saved["project"],
            "service": service,
            "target": record["target"],
            "restored": ids[0],
        },
    )
    return ids[0]


def verify_started_service(output, key, service, *, query):
    """Recheck exact original runtime configuration after an authorized start."""
    saved, expected = _saved(output, key, service)
    target = helper._read(
        recovery.private_path(str(output) + ".compose-cutover-target-" + service), key
    )
    receipt = helper._read(
        recovery.private_path(str(output) + ".compose-cutover-rollback-" + service), key
    )
    if (
        not isinstance(receipt, dict)
        or set(receipt) != {"version", "backup", "project", "service", "target", "restored"}
        or receipt["version"] != 1
        or receipt["backup"] != saved["backup_sha256"]
        or receipt["project"] != saved["project"]
        or receipt["service"] != service
        or receipt["target"] != target.get("target")
        or not isinstance(receipt["restored"], str)
        or not journal.ID.fullmatch(receipt["restored"])
    ):
        raise ValueError("Invalid stopped rollback record")
    item = helper.storage.inspect(receipt["restored"])
    actual = journal._service_config(
        item,
        saved["project"],
        service,
        replacement=(receipt["target"], expected["compose_name"], expected["replace_label"]),
    )
    state = item.get("State") or {}
    if (
        actual["id"] != receipt["restored"]
        or actual["image"] != expected["image"]
        or actual["inspection_sha256"] != expected["inspection_sha256"]
        or journal._compose_name(item, saved["project"], service) != expected["compose_name"]
        or state.get("Running") is not True
        or state.get("Restarting") is not False
    ):
        raise ValueError("Started original service differs")
    if _archive_fingerprint(output)[1] != saved["backup_sha256"]:
        raise ValueError("Backup changed during started-service inspection")
