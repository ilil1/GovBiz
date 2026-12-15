"""Restore only the disposable bridge smoke's stopped result and Prefect volumes."""

import json
import re
import subprocess
from pathlib import Path
from uuid import uuid4

import fork_cluster
import ops_http_restore_probe
import ops_volume_restore_probe as probe
from smoke_ops_artifacts import require_disposable
from smoke_ops_bridge import execute

INSPECT = (
    '{"Id":{{json .Id}},"Image":{{json .Image}},"Labels":{{json .Config.Labels}},'
    '"State":{{json .State}},"Mounts":{{json .Mounts}}}'
)
SERVICES = {
    "evaluation-runner": ("/results", "ops-results", True),
    "ops-artifacts": ("/results", "ops-results", False),
    "prefect": ("/var/lib/prefect", "prefect-data", True),
}


def container(identity, project, service):
    value = json.loads(execute(["docker", "inspect", "--format", INSPECT, identity]))
    labels = value["Labels"]
    destination, suffix, writable = SERVICES[service]
    mounts = [item for item in value["Mounts"] if item["Destination"] == destination]
    if (
        value["Id"] != identity
        or labels.get("com.docker.compose.project") != project
        or labels.get("com.docker.compose.service") != service
        or str(labels.get("com.docker.compose.oneoff", "false")).lower() != "false"
        or len(mounts) != 1
        or mounts[0].get("Type") != "volume"
        or mounts[0].get("Name") != project + "_" + suffix
        or mounts[0].get("RW") is not writable
        or not re.fullmatch(r"sha256:[a-f0-9]{64}", value["Image"])
    ):
        raise ValueError("Unexpected source container or volume ownership")
    return value


def unused_volumes(sources, containers):
    for volume, owners in sources.items():
        actual = set(
            execute(
                [
                    "docker",
                    "ps",
                    "--all",
                    "--no-trunc",
                    "--filter",
                    "volume=" + volume,
                    "--format",
                    "{{.ID}}",
                ]
            ).split()
        )
        if actual != {containers[name]["Id"] for name in owners}:
            raise ValueError("Unexpected container uses the source volume")


def export_result_files(nk, compose, env, project, expected):
    """Exercise the file restore contract with a verified copy of each DB result."""
    require_disposable(nk, compose, env, project)
    reader = """
import os,sys,json,base64,hashlib,django
os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings')
django.setup()
from apps.evaluations.artifact_store import read_artifact
records = {}
for request, row in json.load(sys.stdin).items():
    records[request] = {}
    for name in ('comparison', 'manifest'):
        raw = read_artifact(request, 'evaluation/' + name + '.json')
        assert hashlib.sha256(raw).hexdigest() == row[name + '_sha256']
        records[request][name] = base64.b64encode(raw).decode()
print(json.dumps(records))
"""
    writer = """
import os,sys,json,base64
from pathlib import Path
from uuid import UUID
for request, records in json.load(sys.stdin).items():
    folder = Path(os.environ['LLMOPS_RESULTS_DIR']) / str(UUID(request))
    folder.mkdir()
    (folder / 'evaluation').mkdir()
    for name in ('comparison', 'manifest'):
        with (folder / 'evaluation' / (name + '.json')).open('xb') as target:
            target.write(base64.b64decode(records[name], validate=True))
"""
    data = execute(nk + ["exec", "-i", "deployment/ops-service", "-c", "ops-service", "--", "python", "-c", reader],
                   data=json.dumps(expected))
    execute(compose + ["exec", "-T", "evaluation-runner", "python", "-c", writer], env=env, data=data)


def volume_evidence(expected):
    """Verify the exported JSON files independently from the restored DB."""
    return {key: {**row, "result_store": "filesystem-json"} if row.get("result_store") == "database" else row
            for key, row in expected.items()}


def restore_volume(image, source, kind, expected, *, database=None):
    file_evidence = volume_evidence(expected) if kind == "results" else expected
    name = "govbiz-volume-restore-" + uuid4().hex
    label = "govbiz.restore=" + name
    helpers = []
    created = False
    result = None
    if execute(
        ["docker", "volume", "ls", "--filter", "name=" + name, "--format", "{{.Name}}"]
    ).strip():
        raise ValueError("Restore volume name already exists")
    try:
        returned = execute(
            ["docker", "volume", "create", "--label", label, name]
        ).strip()
        if returned != name:
            raise ValueError("Unexpected created volume identity")
        info = json.loads(execute(["docker", "volume", "inspect", name]))[0]
        if info["Name"] != name or info.get("Labels", {}).get("govbiz.restore") != name:
            raise ValueError("Restore volume ownership was not established")
        created = True
        identity = execute(
            [
                "docker",
                "create",
                "--interactive",
                "--network",
                "none",
                "--read-only",
                "--user",
                "0:0",
                "--cap-drop",
                "ALL",
                "--cap-add",
                "CHOWN",
                "--cap-add",
                "DAC_OVERRIDE",
                "--security-opt",
                "no-new-privileges:true",
                "--memory",
                "768m" if kind == "prefect" else "256m",
                "--pids-limit",
                "64" if kind == "prefect" else "32",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,size=128m,mode=1777",
                "--mount",
                "type=volume,source=" + source + ",target=/source,readonly",
                "--mount",
                "type=volume,source=" + name + ",target=/restore",
                "--entrypoint",
                "python",
                image,
                "-B",
                "-",
                json.dumps({"kind": kind, "expected": file_evidence}),
            ]
        ).strip()
        if not re.fullmatch(r"[a-f0-9]{64}", identity):
            raise ValueError("Invalid restore helper identity")
        helpers.append(identity)
        raw = execute(
            ["docker", "start", "--attach", "--interactive", identity],
            data=Path(probe.__file__).read_text(encoding="utf-8"),
            timeout=180,
        )
        state = json.loads(
            execute(["docker", "inspect", "--format", "{{json .State}}", identity])
        )
        if state["Running"] or state["ExitCode"] != 0 or state["OOMKilled"]:
            raise ValueError("Volume restore helper did not exit successfully")
        result = json.loads(raw)
        if (
            not isinstance(result, dict)
            or result.get("status") != "PASS"
            or result.get("source_preserved") is not True
            or result.get("permissions_preserved") is not True
            or any(
                type(result.get(key)) is not int or result[key] < 1
                for key in ("file_count", "total_bytes")
            )
            or not re.fullmatch(r"[a-f0-9]{64}", str(result.get("tree_sha256", "")))
        ):
            raise ValueError("Incomplete volume restore evidence")
        required = "matched_reports" if kind == "results" else "matched_executions"
        if (
            type(result.get(required)) is not int
            or result[required] != len(expected)
            or (kind == "prefect" and result.get("sqlite_integrity") is not True)
        ):
            raise ValueError("Incomplete restored execution evidence")
        if kind == "prefect":
            api = result.get("api", {})
            if (
                not isinstance(api, dict)
                or api.get("status") != "PASS"
                or type(api.get("matched_executions")) is not int
                or api["matched_executions"] != len(expected)
                or api.get("database_unchanged") is not True
                or api.get("server_stopped") is not True
                or api.get("scheduling_disabled") is not True
                or api.get("automatic_migrations") is not False
            ):
                raise ValueError("Incomplete restored Prefect API evidence")
        else:
            # The copy helper needs ownership privileges; the HTTP reader does not.
            # It sees only the restored copy, mounted read-only, as the runtime user.
            reader = execute(
                [
                    "docker",
                    "create",
                    "--interactive",
                    "--network",
                    "none",
                    "--read-only",
                    "--user",
                    "10001:10001",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges:true",
                    "--memory",
                    "256m",
                    "--pids-limit",
                    "64",
                    "--tmpfs",
                    "/tmp:rw,noexec,nosuid,size=32m,mode=1777",
                    "--mount",
                    "type=volume,source=" + name + ",target=/restore,readonly",
                    "--entrypoint",
                    "python",
                    image,
                    "-B",
                    "-",
                    json.dumps(
                        {"kind": kind, "expected": file_evidence, "phase": "results-api"}
                    ),
                ]
            ).strip()
            if not re.fullmatch(r"[a-f0-9]{64}", reader):
                raise ValueError("Invalid restored results reader identity")
            helpers.append(reader)
            raw = execute(
                ["docker", "start", "--attach", "--interactive", reader],
                data=Path(probe.__file__).read_text(encoding="utf-8"),
                timeout=90,
            )
            state = json.loads(
                execute(["docker", "inspect", "--format", "{{json .State}}", reader])
            )
            if state["Running"] or state["ExitCode"] != 0 or state["OOMKilled"]:
                raise ValueError("Restored results reader did not exit successfully")
            api = json.loads(raw)
            required_api = {
                "status": "PASS",
                "matched_reports": len(expected),
                "unauthenticated_rejected": True,
                "invalid_token_rejected": True,
                "writes_rejected": True,
                "files_unchanged": True,
                "server_stopped": True,
                "runtime_uid": 10001,
            }
            if not isinstance(api, dict) or any(
                type(api.get(key)) is not type(value) or api[key] != value
                for key, value in required_api.items()
            ):
                raise ValueError("Incomplete restored results API evidence")
            result["api"] = api
            if database is not None:
                result["ops_http"] = ops_http_restore_probe.verify(
                    image, name, expected, database
                )
    finally:
        # Attempt both removals even if one fails; never target a source volume.
        try:
            errors = []
            for identity in reversed(helpers):
                try:
                    execute(["docker", "rm", "--force", identity], timeout=30)
                except (OSError, subprocess.SubprocessError) as error:
                    errors.append(error)
            if errors:
                raise errors[0]
        finally:
            if created:
                info = json.loads(execute(["docker", "volume", "inspect", name]))[0]
                if (
                    info["Name"] != name
                    or info.get("Labels", {}).get("govbiz.restore") != name
                ):
                    raise ValueError("Restore volume ownership changed before cleanup")
                execute(["docker", "volume", "rm", name], timeout=30)
    return {**result, "cleanup_complete": True}


def verify(state, settings, compose, env, expected, report, *, database):
    evidence = report["volume_restore"] = {
        "status": "FAIL",
        "scope": "disposable_ops_report_http_and_prefect_api",
        "backup_verified": False,
        "personal_environment_verified": False,
        "prefect_server_started": None,
        "results_server_started": None,
        "model_api_calls": 0,
    }
    expected = probe.expected_runs(expected)
    if settings.get("repository") != "bridge-smoke/local" or report.get(
        "compose_project"
    ) != settings.get("cluster"):
        raise ValueError("Volume restore requires the disposable bridge smoke")
    fork_cluster.require_dev(state, settings)
    _, nk, _ = fork_cluster.commands(state, settings)
    project = report["compose_project"]
    require_disposable(nk, compose, env, project)
    db_evidence = report.get("database_restore", {})
    if (
        db_evidence.get("restored_database_ready") is not True
        or db_evidence.get("source_writers_stopped") is not True
        or db_evidence.get("application", {}).get("database_unchanged") is not True
        or db_evidence.get("cleanup_complete") is not False
    ):
        raise ValueError(
            "Keep the verified isolated DB rehearsal alive for volume restore"
        )
    if json.loads(
        execute(
            nk
            + ["get", "pods", "-l", "app.kubernetes.io/name=ops-service", "-o", "json"]
        )
    )["items"]:
        raise ValueError("Ops writers must remain stopped")
    containers = {}
    for service in SERVICES:
        identities = execute(compose + ["ps", "-q", service], env=env).split()
        if len(identities) != 1 or not re.fullmatch(r"[a-f0-9]{64}", identities[0]):
            raise ValueError("Expected one running disposable container per service")
        value = container(identities[0], project, service)
        if not value["State"]["Running"]:
            raise ValueError("Source fixture is not running")
        containers[service] = value
    sources = {
        project + "_ops-results": {"evaluation-runner", "ops-artifacts"},
        project + "_prefect-data": {"prefect"},
    }
    for volume in sources:
        info = json.loads(execute(["docker", "volume", "inspect", volume]))[0]
        if (
            info["Name"] != volume
            or info.get("Labels", {}).get("com.docker.compose.project") != project
        ):
            raise ValueError("Source volume does not belong to this smoke")
    unused_volumes(sources, containers)
    # Runner shutdown pauses deployments through the Prefect API. Keep that API
    # alive until the runner exits; a concurrent stop races its cleanup request.
    evidence["source_shutdown"] = {}
    for service, before in containers.items():
        execute(["docker", "stop", "--time", "30", before["Id"]], timeout=60)
        after = container(before["Id"], project, service)
        evidence["source_shutdown"][service] = {
            "running": after["State"]["Running"],
            "oom_killed": after["State"]["OOMKilled"],
            "exit_code": after["State"]["ExitCode"],
            "image_unchanged": after["Image"] == before["Image"],
        }
        if (
            after["Image"] != before["Image"]
            or after["State"]["Running"]
            or after["State"]["OOMKilled"]
            or after["State"]["ExitCode"] not in (0, 143)
        ):
            raise ValueError(f"Source writer did not stop cleanly: {service}")
    unused_volumes(sources, containers)
    evidence["writers_stopped"] = True
    image = containers["ops-artifacts"]["Image"]
    evidence["results"] = restore_volume(
        image, project + "_ops-results", "results", expected, database=database
    )
    evidence["prefect"] = restore_volume(
        containers["prefect"]["Image"], project + "_prefect-data", "prefect", expected
    )
    evidence.update(
        status="PASS",
        network_isolated=True,
        cleanup_complete=True,
        prefect_server_started=True,
        results_server_started=True,
    )
    # Preserve the already verified runner identity before the caller's cleanup.
    return containers["evaluation-runner"]["Image"]
