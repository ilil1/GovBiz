"""Disabled Compose upgrade switch within an owned maintenance lock."""

import copy
import os
import re

from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_maintenance_recovery as recovery
from infrastructure.compose.scripts import ops_compose_release_commit as commit
from infrastructure.compose.scripts import ops_compose_release_journal as journal
from infrastructure.compose.scripts import ops_compose_release_recovery as partial
from infrastructure.compose.scripts import ops_compose_release_resume as resume
from infrastructure.compose.scripts import ops_compose_release_target as target
from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper

SWITCH_VERIFIED = True


def _service_id(project, service):
    raw = helper.storage.run(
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
    ids = raw.decode("ascii").split()
    if len(ids) != 1 or not journal.ID.fullmatch(ids[0]):
        raise ValueError("Compose service identity is uncertain")
    return ids[0]


def _target_command(plan, project, service):
    command = [
        "docker",
        "compose",
        "--project-name",
        project,
        "--project-directory",
        journal._translated_path(plan["project_directory"], windows=True),
    ]
    for file in plan["target_env_files"]:
        command += ["--env-file", journal._translated_path(file, windows=True)]
    for file in plan["target_compose_files"]:
        command += ["--file", journal._translated_path(file, windows=True)]
    return command + [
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


def require_enabled():
    from infrastructure.compose.scripts.ops_compose_cutover_proof import CUTOVER_PROOF_VERIFIED
    from infrastructure.compose.scripts.ops_compose_release_runtime import RUNTIME_EVIDENCE_VERIFIED

    if not all(
        (
            SWITCH_VERIFIED,
            partial.PARTIAL_ROLLBACK_VERIFIED,
            commit.COMMITTED_CUTOVER_VERIFIED,
            resume.RESUME_NEW_VERIFIED,
            RUNTIME_EVIDENCE_VERIFIED,
            CUTOVER_PROOF_VERIFIED,
        )
    ):
        raise ValueError("Compose switch remains disabled until independently verified")


def preflight(project, identities, source, plan, upgrade_image):
    """Validate release inputs and guards before suspending any service."""
    require_enabled()
    if not isinstance(plan, dict) or set(plan) != {
        "project_directory",
        "compose_files",
        "env_files",
        "target_compose_files",
        "target_env_files",
        "target_images",
    }:
        raise ValueError("Invalid Compose release plan")
    if set(identities) != set(quiet.ALL_SERVICES) or set(plan["target_images"]) != set(
        journal.SERVICES
    ):
        raise ValueError("Invalid release identities")
    if any(
        not isinstance(value, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", value)
        for value in plan["target_images"].values()
    ):
        raise ValueError("Target images must be pinned")
    if any(source[name]["State"].get("Running") is not True for name in quiet.WRITER_SERVICES):
        raise ValueError("All original writers must be running")
    labels = source["ops-service"]["Config"].get("Labels") or {}
    files = (labels.get("com.docker.compose.project.config_files") or "").split(",")
    envs = (labels.get("com.docker.compose.project.environment_file") or "").split(",")
    if envs == [""]:
        envs = []
    if (
        labels.get("com.docker.compose.project") != project
        or plan["project_directory"] != labels.get("com.docker.compose.project.working_dir")
        or plan["compose_files"] != files
        or plan["env_files"] != envs
        or plan["target_compose_files"][:-1] != files
        or len(plan["target_compose_files"]) != len(files) + 1
        or plan["target_env_files"] != envs
        or plan["target_images"]["ops-service"] != upgrade_image
        or plan["target_images"]["ops-sync"] != upgrade_image
    ):
        raise ValueError("Original Compose inputs or target Ops image differ")
    original = journal._render(project, files, envs, project_directory=plan["project_directory"])
    wanted = journal._render(
        project, plan["target_compose_files"], envs, project_directory=plan["project_directory"]
    )
    if wanted["images"] != plan["target_images"]:
        raise ValueError("Target rendered images differ")
    for service in journal.SERVICES:
        item = source[service]
        svc_labels = item["Config"].get("Labels") or {}
        if (
            item["Id"] != identities[service]
            or svc_labels.get("com.docker.compose.project") != project
            or svc_labels.get("com.docker.compose.service") != service
            or svc_labels.get("com.docker.compose.config-hash")
            != original["service_hashes"][service]
        ):
            raise ValueError("Current Compose service differs from its rendering")


def _rollback_locked(output, key, *, project, identities, query, results_volume, prefect_volume):
    """Restore only independently identified replacements; keep gate closed on uncertainty."""
    from infrastructure.compose.scripts.ops_compose_maintenance_api_last import restore_api_last

    recovery.require_journal_lock(str(output) + ".recovery")
    journal.guard_original_recovery(output)
    saved = helper._read(recovery.private_path(str(output) + ".compose-cutover"), key)
    record, journal_id = recovery.read_journal(str(output) + ".recovery", key)
    current_ids = dict(identities)
    changed = []
    for service in journal.SERVICES:
        original = saved["original_services"][service]
        identity = _service_id(project, service)
        if identity == original["id"]:
            item = helper.storage.inspect(identity)
            actual = journal._service_config(item, project, service)
            if (
                actual["inspection_sha256"] != original["inspection_sha256"]
                or item.get("State", {}).get("Running") is not False
            ):
                raise ValueError("Unchanged original service differs")
        else:
            path = recovery.private_path(str(output) + ".compose-cutover-target-" + service)
            if not os.path.lexists(path):
                partial._record_partial_target_locked(output, key, service, identity)
            changed.append(service)
        current_ids[service] = identity
    if not changed:
        return None
    for service in reversed(changed):
        current_ids[service] = partial._rollback_service_locked(
            output, key, service, query=query, mysql_identity=identities["ops-mysql"]
        )
    restored = quiet.inspect_source(project, current_ids, results_volume, prefect_volume)
    actual = recovery.fingerprints(restored)
    for name in ("evaluation-runner", "prefect", "ops-mysql"):
        original = dict(record["fingerprints"][name])
        current = dict(actual[name])
        if name == "evaluation-runner":
            if (
                original.pop("owner", None) != identities[name]
                or current.pop("owner", None) != current_ids[name]
            ):
                raise ValueError("Restored volume owner differs")
        if original != current:
            raise ValueError("Restored volume fingerprint differs")
    restored_record = copy.deepcopy(record)
    restored_record["identities"] = current_ids
    restored_record["fingerprints"] = actual

    def complete():
        for service in changed:
            partial.verify_started_service(output, key, service, query=query)
        helper._write(
            recovery.private_path(str(output) + ".compose-cutover-rollback-success"),
            key,
            {
                "version": 1,
                "project": project,
                "backup": saved["backup_sha256"],
                "identities": current_ids,
            },
        )

    restore_api_last(restored_record, query, after_complete=complete)
    recovery.remove_journal(str(output) + ".recovery", journal_id)
    return {"status": "RESTORED_ORIGINAL", "identities": current_ids}


def switch_locked(
    output,
    key,
    *,
    project,
    identities,
    source,
    query,
    key_file,
    results_volume,
    prefect_volume,
    plan,
):
    """Replace stopped writers and resume only the committed, verified target."""
    recovery.require_journal_lock(str(output) + ".recovery")
    require_enabled()
    if not isinstance(plan, dict) or set(plan) != {
        "project_directory",
        "compose_files",
        "env_files",
        "target_compose_files",
        "target_env_files",
        "target_images",
    }:
        raise ValueError("Invalid Compose release plan")
    if set(identities) != set(quiet.ALL_SERVICES) or set(plan["target_images"]) != set(
        journal.SERVICES
    ):
        raise ValueError("Invalid release identities")
    if any(
        not isinstance(value, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", value)
        for value in plan["target_images"].values()
    ):
        raise ValueError("Target images must be pinned")
    record, _ = recovery.read_journal(str(output) + ".recovery", key)
    if any(record["running"].get(name) is not True for name in quiet.WRITER_SERVICES):
        raise ValueError("All original writers must have been running")
    labels = source["ops-service"]["Config"].get("Labels") or {}
    if plan["project_directory"] != labels.get("com.docker.compose.project.working_dir"):
        raise ValueError("Compose working directory differs")
    if any(source[name]["State"]["Running"] is not False for name in quiet.WRITER_SERVICES):
        raise ValueError("Original writers must remain stopped")
    quiet.check_quiet(query)
    original = {name: identities[name] for name in journal.SERVICES}
    journal.create_journal(
        output,
        key,
        project=project,
        compose_files=plan["compose_files"],
        env_files=plan["env_files"],
        source=original,
        target_compose_files=plan["target_compose_files"],
        target_env_files=plan["target_env_files"],
        target_images=plan["target_images"],
    )
    target.record_baseline(output, key)
    journal.record_replacement_intent(output, key)
    try:
        replaced = {}
        for service in journal.SERVICES:
            quiet.check_quiet(query)
            helper.storage.run(_target_command(plan, project, service), timeout=180)
            identity = _service_id(project, service)
            partial._record_partial_target_locked(output, key, service, identity)
            replaced[service] = identity
        journal.record_replacement_targets(output, key, replaced)
        new_ids = {**identities, **replaced}
        current = quiet.inspect_source(project, new_ids, results_volume, prefect_volume)
        target.verify_targets(output, key, replaced)
        from infrastructure.compose.scripts.ops_compose_cutover_proof import inspect_precommit

        image = plan["target_images"]["ops-service"]
        if plan["target_images"]["ops-sync"] != image:
            raise ValueError("Target Ops images differ")
        inspect_precommit(
            image=image,
            project=project,
            identities=new_ids,
            results_volume=results_volume,
            prefect_volume=prefect_volume,
            source=current,
            query=query,
            archive=output,
            key_file=key_file,
        )
        commit._commit_locked(
            output,
            key,
            image=image,
            project=project,
            identities=new_ids,
            source=current,
            query=query,
            key_file=key_file,
        )
        from infrastructure.compose.scripts.ops_compose_cutover_proof import issue_cutover

        issue_cutover(
            image=image,
            project=project,
            identities=new_ids,
            results_volume=results_volume,
            prefect_volume=prefect_volume,
            source=current,
            query=query,
            archive=output,
            key_file=key_file,
        )
        result = resume._resume_locked(
            output, key, project=project, identities=new_ids, source=current, query=query
        )
        return {"status": result["status"], "identities": new_ids}
    except (Exception, KeyboardInterrupt):
        # A marker, even damaged, irrevocably forbids old-writer restoration.
        journal.guard_original_recovery(output)
        restored = _rollback_locked(
            output,
            key,
            project=project,
            identities=identities,
            query=query,
            results_volume=results_volume,
            prefect_volume=prefect_volume,
        )
        if restored is None:
            raise
        return restored
