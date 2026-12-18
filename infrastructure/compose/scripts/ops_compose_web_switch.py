"""Prepare a verified development-web bind switch; no operation runs on import."""

import argparse
import copy
import json
import os
import re
import tempfile
from pathlib import Path
import sys

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_release_journal as journal
from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper

WEB_SWITCH_VERIFIED = True
WEB_ROOT = "/app/frontend/web"
OPS_APP = WEB_ROOT + "/src/presentation/features/ops/OpsApp.tsx"
SCHEDULE = WEB_ROOT + "/src/presentation/features/ops/ScheduleSettingsPanel.tsx"
TARGETS = {WEB_ROOT, OPS_APP, SCHEDULE}
REQUIRED_VOLUMES = {
    "/app/node_modules",
    WEB_ROOT + "/node_modules",
    "/app/frontend/packages/shared/node_modules",
}


def _command(project, directory, files, envs):
    command = [
        "docker",
        "compose",
        "--project-name",
        project,
        "--project-directory",
        journal._translated_path(directory, windows=True),
    ]
    for path in envs:
        command += ["--env-file", journal._translated_path(path, windows=True)]
    for path in files:
        command += ["--file", journal._translated_path(path, windows=True)]
    return command + ["--profile", "*"]


def _render(command):
    raw = helper.storage.run(command + ["config", "--format", "json"], timeout=120)
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError("Compose rendering is too large")
    return json.loads(raw)


def _targets(checkout):
    root = Path(journal._translated_path(checkout, windows=False)).resolve(strict=True)
    web = root / "frontend" / "web"
    values = {
        WEB_ROOT: web,
        OPS_APP: web / "src/presentation/features/ops/OpsApp.tsx",
        SCHEDULE: web / "src/presentation/features/ops/ScheduleSettingsPanel.tsx",
    }
    if not web.is_dir() or any(
        not path.is_file() for name, path in values.items() if name != WEB_ROOT
    ):
        raise ValueError("Target web checkout is incomplete")
    return {
        name: journal._translated_path(str(path.resolve(strict=True)), windows=True)
        for name, path in values.items()
    }


def _check_manifest(identity, checkout):
    path = Path(journal._translated_path(checkout, windows=False)) / "frontend/web/package.json"
    expected = journal._file(str(path))["sha256"]
    raw = helper.storage.run(
        ["docker", "exec", identity, "sha256sum", "/app/frontend/web/package.json"], timeout=30
    )
    fields = raw.decode("ascii").split()
    if len(fields) != 2 or not re.fullmatch(r"[a-f0-9]{64}", fields[0]) or fields[0] != expected:
        raise ValueError("New web dependencies differ from the installed workspace")


def _web_volumes(rendered):
    items = rendered["services"]["web"]["volumes"]
    if not isinstance(items, list) or len({item.get("target") for item in items}) != len(items):
        raise ValueError("Web volume targets are not unique")
    values = {item["target"]: item for item in items}
    if not TARGETS <= values.keys() or any(values[name].get("type") != "bind" for name in TARGETS):
        raise ValueError("Web bind targets differ")
    if not REQUIRED_VOLUMES <= values.keys() or any(
        values[name].get("type") != "volume" for name in REQUIRED_VOLUMES
    ):
        raise ValueError("Web dependency volumes differ")
    shared = values.get("/app/frontend/packages/shared", {})
    if shared.get("type") != "bind":
        raise ValueError("Shared package bind is missing")
    return values


def _check_render(original, target, replacements):
    old = _web_volumes(original)
    new = _web_volumes(target)
    if set(old) != set(new):
        raise ValueError("Web volumes changed")
    normalized = copy.deepcopy(target)
    for item in normalized["services"]["web"]["volumes"]:
        name = item["target"]
        if name in TARGETS:
            if quiet._host_path(item.get("source")) != quiet._host_path(replacements[name]):
                raise ValueError("Target web bind differs")
            item["source"] = old[name]["source"]
    if normalized != original:
        raise ValueError("Compose changed outside the requested web binds")


def _override(original, replacements):
    volumes = _web_volumes(original)
    entries = []
    for name, source in replacements.items():
        item = copy.deepcopy(volumes[name])
        item["source"] = source
        entries.append(item)
    return {"services": {"web": {"volumes": entries}}}


def _inspect(project):
    raw = helper.storage.run(
        [
            "docker",
            "ps",
            "-aq",
            "--no-trunc",
            "--filter",
            "label=com.docker.compose.project=" + project,
            "--filter",
            "label=com.docker.compose.service=web",
        ],
        timeout=30,
    )
    ids = raw.decode("ascii").split()
    if len(ids) != 1 or not journal.ID.fullmatch(ids[0]):
        raise ValueError("Web container identity is uncertain")
    return helper.storage.inspect(ids[0])


def _verify_runtime(current, original, replacements):
    if (
        current.get("Image") != original.get("Image")
        or current.get("State", {}).get("Running") is not True
    ):
        raise ValueError("Web image or running state differs")
    old = {item["Destination"]: item for item in original["Mounts"]}
    new = {item["Destination"]: item for item in current["Mounts"]}
    if set(old) != set(new) or not TARGETS <= old.keys():
        raise ValueError("Web runtime mounts differ")
    fields = ("Type", "Name", "Source", "Destination", "RW", "Propagation")
    for name, prior in old.items():
        expected = dict(prior)
        if name in TARGETS:
            expected["Source"] = replacements[name]
        for field in fields:
            left, right = expected.get(field), new[name].get(field)
            if field == "Source":
                left, right = quiet._host_path(left), quiet._host_path(right)
            if left != right:
                raise ValueError("Web runtime mount changed unexpectedly")


def _verify_ready(identity):
    code = """const fs = require('fs');
for (const path of ['/app/node_modules', '/app/frontend/web/node_modules',
 '/app/frontend/packages/shared/node_modules', '/app/frontend/packages/shared/package.json'])
  if (!fs.existsSync(path)) process.exit(2);
const http = require('http'), deadline = Date.now() + 45000;
function retry() {
 if (Date.now() > deadline) process.exit(3);
 const req = http.get('http://127.0.0.1:5173/', res => {
   res.resume(); if (res.statusCode === 200) process.exit(0); setTimeout(retry, 1000);
 });
 req.setTimeout(2000, () => req.destroy()); req.on('error', () => setTimeout(retry, 1000));
}
retry();"""
    helper.storage.run(["docker", "exec", identity, "node", "-e", code], timeout=55)


def preflight(project, checkout, override):
    """Compare current and target Compose configurations without changing web."""
    if not WEB_SWITCH_VERIFIED:
        raise ValueError("Web switch remains disabled until independently verified")
    if not isinstance(project, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", project):
        raise ValueError("Invalid Compose project")
    path = Path(journal._translated_path(override, windows=False))
    if not path.is_absolute() or not path.parent.is_dir() or os.path.lexists(path):
        raise ValueError("Web override must be a new absolute path")
    original = _inspect(project)
    labels = original["Config"]["Labels"]
    if (
        labels.get("com.docker.compose.project") != project
        or labels.get("com.docker.compose.service") != "web"
        or original["State"].get("Running") is not True
    ):
        raise ValueError("Original web identity differs")
    files = labels["com.docker.compose.project.config_files"].split(",")
    envs = [
        x for x in labels.get("com.docker.compose.project.environment_file", "").split(",") if x
    ]
    directory = labels["com.docker.compose.project.working_dir"]
    before = journal._inputs(files + envs)
    base = _command(project, directory, files, envs)
    original_render = _render(base)
    hashes = (
        helper.storage.run(base + ["config", "--hash", "web"], timeout=120).decode("ascii").split()
    )
    if len(hashes) != 2 or hashes != ["web", labels.get("com.docker.compose.config-hash")]:
        raise ValueError("Original web Compose configuration differs")
    replacements = _targets(checkout)
    _check_manifest(original["Id"], checkout)
    fd, temporary = tempfile.mkstemp(prefix=".web-preflight-", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(_override(original_render, replacements), stream)
        _check_render(
            original_render,
            _render(_command(project, directory, files + [temporary], envs)),
            replacements,
        )
    finally:
        Path(temporary).unlink(missing_ok=True)
    if journal._inputs(files + envs) != before or _inspect(project)["Id"] != original["Id"]:
        raise ValueError("Compose inputs changed")
    existing = {
        name: next(m["Source"] for m in original["Mounts"] if m["Destination"] == name)
        for name in TARGETS
    }
    _verify_runtime(original, original, existing)
    _verify_ready(original["Id"])
    return {"status": "VERIFIED"}


def switch(project, checkout, override):
    """Apply only a verified bind override, restoring original Compose on failure."""
    preflight(project, checkout, override)
    original = _inspect(project)
    labels = original["Config"]["Labels"]
    if (
        labels.get("com.docker.compose.project") != project
        or labels.get("com.docker.compose.service") != "web"
        or original["State"].get("Running") is not True
    ):
        raise ValueError("Original web identity differs")
    files = labels["com.docker.compose.project.config_files"].split(",")
    envs = [
        x for x in labels.get("com.docker.compose.project.environment_file", "").split(",") if x
    ]
    directory = labels["com.docker.compose.project.working_dir"]
    before = journal._inputs(files + envs)
    base = _command(project, directory, files, envs)
    original_render = _render(base)
    hashes = (
        helper.storage.run(base + ["config", "--hash", "web"], timeout=120).decode("ascii").split()
    )
    if (
        len(hashes) != 2
        or hashes[0] != "web"
        or hashes[1] != labels.get("com.docker.compose.config-hash")
    ):
        raise ValueError("Original web Compose configuration differs")
    replacements = _targets(checkout)
    _check_manifest(original["Id"], checkout)
    path = Path(journal._translated_path(override, windows=False))
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(_override(original_render, replacements), stream)
    target = _command(project, directory, files + [str(path)], envs)
    _check_render(original_render, _render(target), replacements)
    if journal._inputs(files + envs) != before or _inspect(project)["Id"] != original["Id"]:
        raise ValueError("Compose inputs changed")
    try:
        helper.storage.run(
            target + ["up", "-d", "--no-deps", "--no-build", "--pull", "never", "web"], timeout=180
        )
        current = _inspect(project)
        _verify_runtime(current, original, replacements)
        _check_manifest(current["Id"], checkout)
        _verify_ready(current["Id"])
    except BaseException:
        if journal._inputs(files + envs) != before:
            raise ValueError("Original Compose inputs changed; web rollback is uncertain") from None
        helper.storage.run(
            base + ["up", "-d", "--no-deps", "--no-build", "--pull", "never", "web"], timeout=180
        )
        restored = _inspect(project)
        _verify_runtime(
            restored,
            original,
            {
                name: next(m["Source"] for m in original["Mounts"] if m["Destination"] == name)
                for name in TARGETS
            },
        )
        _verify_ready(restored["Id"])
        raise
    return {"status": "RESTORED_NEW"}


def main():
    parser = argparse.ArgumentParser(description="Verify or switch development web bind mounts")
    parser.add_argument("--project", required=True)
    parser.add_argument("--checkout", required=True)
    parser.add_argument("--override", required=True)
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    action = preflight if args.preflight else switch
    print(json.dumps(action(args.project, args.checkout, args.override)))


if __name__ == "__main__":
    main()
