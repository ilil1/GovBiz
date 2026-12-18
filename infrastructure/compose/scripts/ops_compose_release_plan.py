"""Prepare an immutable-image Compose plan while preserving data mounts."""

import copy
import hashlib
import json
import os
import re
from pathlib import Path

from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_maintenance_recovery as recovery
from infrastructure.compose.scripts import ops_compose_release_journal as journal
from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper

ROOT = Path(__file__).resolve().parents[3]
RUNNER_DRIVER = """import hashlib,json,sys
from govbiz_evaluation_contracts.execution_spec import RELEASE_PATH,build_release
raw=RELEASE_PATH.read_bytes()
assert hashlib.sha256(raw).hexdigest()==sys.argv[1]
assert build_release()==json.loads(raw)
print('runner execution release verified')
"""


def verify_runner(image):
    if not isinstance(image, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise ValueError("Runner image must be immutable")
    source = (
        ROOT
        / "packages/govbiz-evaluation-contracts/src/govbiz_evaluation_contracts"
        / "execution_release.json"
    )
    if source.is_symlink() or not source.is_file():
        raise ValueError("Approved execution release is unavailable")
    expected = hashlib.sha256(source.read_bytes()).hexdigest()
    helper.storage.run(
        [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--pids-limit=128",
            "--memory=512m",
            "--entrypoint",
            "/app/pipelines/.venv/bin/python",
            image,
            "-B",
            "-c",
            RUNNER_DRIVER,
            expected,
        ],
        timeout=180,
    )


def _render(project, directory, files, envs):
    command = [
        "docker",
        "compose",
        "--project-name",
        project,
        "--project-directory",
        journal._translated_path(directory, windows=True),
    ]
    for file in envs:
        command += ["--env-file", journal._translated_path(file, windows=True)]
    for file in files:
        command += ["--file", journal._translated_path(file, windows=True)]
    raw = helper.storage.run(
        [*command, "--profile", "*", "config", "--format", "json"], timeout=120
    )
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("Rendered Compose configuration is too large")
    config = json.loads(raw)
    if (
        not isinstance(config, dict)
        or config.get("name") != project
        or not isinstance(config.get("services"), dict)
    ):
        raise ValueError("Invalid Compose configuration")
    return config


def _data_volumes(config, service):
    volumes = config["services"][service].get("volumes", [])
    if not isinstance(volumes, list):
        raise ValueError("Invalid service volume configuration")
    code = [
        entry
        for entry in volumes
        if entry.get("target") in {"/app/apps", "/app/config", "/app/manage.py"}
    ]
    if (
        len(code) != 3
        or len({entry.get("target") for entry in code}) != 3
        or any(entry.get("type") != "bind" for entry in code)
    ):
        raise ValueError("Original Ops code bind set differs")
    others = [entry for entry in volumes if entry not in code]
    if any(
        isinstance(entry.get("target"), str)
        and (entry["target"] == "/app" or entry["target"].startswith("/app/"))
        for entry in others
    ):
        raise ValueError("Unexpected original application mount")
    return others


def prepare(project, identities, source, output, ops_image, runner_image):
    """Write a private override after verifying exact original and target renders."""
    if not isinstance(ops_image, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", ops_image):
        raise ValueError("Ops image must be immutable")
    if set(identities) != set(quiet.ALL_SERVICES):
        raise ValueError("All service identities are required")
    verify_runner(runner_image)
    labels = source["ops-service"]["Config"].get("Labels") or {}
    if labels.get("com.docker.compose.project") != project:
        raise ValueError("Compose project differs")
    directory = labels.get("com.docker.compose.project.working_dir")
    files = (labels.get("com.docker.compose.project.config_files") or "").split(",")
    envs = (labels.get("com.docker.compose.project.environment_file") or "").split(",")
    if envs == [""]:
        envs = []
    if not directory or not all(files):
        raise ValueError("Compose input list is incomplete")
    pinned = journal._render(project, files, envs, project_directory=directory)
    original = _render(project, directory, files, envs)
    if journal._digest(original) != pinned["render_sha256"]:
        raise ValueError("Original Compose rendering changed")
    for service in journal.SERVICES:
        item = source[service]
        meta = item["Config"].get("Labels") or {}
        if (
            item.get("Id") != identities[service]
            or meta.get("com.docker.compose.project") != project
            or meta.get("com.docker.compose.service") != service
            or meta.get("com.docker.compose.config-hash") != pinned["service_hashes"][service]
        ):
            raise ValueError("Original Compose service differs")
    volumes = {service: _data_volumes(original, service) for service in ("ops-service", "ops-sync")}
    runner_volumes = original["services"]["evaluation-runner"].get("volumes", [])
    if any(
        isinstance(item.get("target"), str)
        and (item["target"] == "/app" or item["target"].startswith("/app/"))
        for item in runner_volumes
    ):
        raise ValueError("Original runner has an application mount")
    lines = ["services:"]
    for service in ("ops-service", "ops-sync"):
        lines.extend(
            [
                "  " + service + ":",
                "    image: " + json.dumps(ops_image),
                "    volumes: !override " + json.dumps(volumes[service], ensure_ascii=False),
            ]
        )
    lines.extend(["  evaluation-runner:", "    image: " + json.dumps(runner_image)])
    override = recovery.private_path(str(output) + ".compose-release-override.yaml")
    helper.storage.exclusive(override, ("\n".join(lines) + "\n").encode("utf-8"))
    fd = os.open(override.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    target_files = [*files, str(override)]
    target = _render(project, directory, target_files, envs)
    normalized = copy.deepcopy(target)
    for service in journal.SERVICES:
        normalized["services"][service]["image"] = original["services"][service]["image"]
    for service in ("ops-service", "ops-sync"):
        actual = target["services"][service].get("volumes", [])
        if sorted(actual, key=lambda x: x.get("target", "")) != sorted(
            volumes[service], key=lambda x: x.get("target", "")
        ):
            raise ValueError("Target data volumes differ")
        normalized["services"][service]["volumes"] = original["services"][service]["volumes"]
    if normalized != original:
        raise ValueError("Target changed configuration outside the approved image and code binds")
    expected_images = {
        "ops-service": ops_image,
        "ops-sync": ops_image,
        "evaluation-runner": runner_image,
    }
    if any(target["services"][name]["image"] != image for name, image in expected_images.items()):
        raise ValueError("Target image differs")
    return {
        "project_directory": directory,
        "compose_files": files,
        "env_files": envs,
        "target_compose_files": target_files,
        "target_env_files": envs,
        "target_images": expected_images,
    }
