"""Disabled Docker reader for a pinned synthetic/maintenance backup volume.

The caller owns the frozen writer boundary and the independently authenticated
source digest. These helpers only read a labelled volume; no values are logged.
"""

import io
import json
import re
import subprocess
import threading
from uuid import uuid4

from infrastructure.compose.scripts import ops_compose_external_backup as external

DOCKER_EXTERNAL_COPY_VERIFIED = True
_IDENT = re.compile(r"^sha256:[a-f0-9]{64}$")
_OWNER = re.compile(r"^[a-f0-9]{32}$")
_VOLUME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
_READ = r"""
import os, stat, sys
if sys.argv[1] == 'capacity':
    disk = os.statvfs('/private')
    print(disk.f_bavail * disk.f_frsize)
    raise SystemExit(0)
fd = os.open('/private/' + sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
try:
    before = os.fstat(fd)
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_mode & 0o077:
        raise SystemExit(2)
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        sys.stdout.buffer.write(chunk)
    sys.stdout.buffer.flush()
    after = os.fstat(fd)
    first = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
    last = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
    if first != last:
        raise SystemExit(3)
finally:
    os.close(fd)
"""


def _run(args):
    try:
        result = subprocess.run(
            args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("Docker source inspection failed") from None
    if result.returncode or len(result.stdout) > 65536:
        raise ValueError("Docker source inspection failed")
    return result.stdout


def _check_source(image, volume, owner):
    if not _IDENT.fullmatch(image) or not _VOLUME.fullmatch(volume) or not _OWNER.fullmatch(owner):
        raise ValueError("Invalid source identity")
    actual = _run(["docker", "image", "inspect", "--format", "{{.Id}}", image]).decode().strip()
    labels = json.loads(
        _run(["docker", "volume", "inspect", "--format", "{{json .Labels}}", volume])
    )
    if (
        actual != image
        or not isinstance(labels, dict)
        or labels.get("ai.govbiz.backup-owner") != owner
    ):
        raise ValueError("Docker source identity differs")
    if _run(["docker", "ps", "-q", "--filter", "volume=" + volume]).strip():
        raise ValueError("Backup volume has a running holder")


def _reader(image, volume, owner, filename):
    if filename not in {"source.snapshot", "source.key", "capacity"}:
        raise ValueError("Invalid fixed source file")
    name = "govbiz-external-reader-" + uuid4().hex
    args = [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        "--label",
        "ai.govbiz.external-copy-owner=" + owner,
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--mount",
        "type=volume,src=" + volume + ",dst=/private,readonly",
        "--entrypoint",
        "python",
        image,
        "-B",
        "-c",
        _READ,
        filename,
    ]
    try:
        process = subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL
        )
    except OSError:
        raise ValueError("Docker source reader failed") from None
    timer = threading.Timer(180, process.kill)
    timer.daemon = True
    timer.start()
    return process, timer, name


def _finish(process, timer, name, owner):
    try:
        if process.stdout is not None:
            process.stdout.close()
        if process.poll() is None:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if process.returncode:
            raise ValueError("Docker source reader failed")
    finally:
        timer.cancel()
        # A lost CLI reply can leave only this labelled, read-only helper behind.
        remaining = (
            _run(["docker", "ps", "-aq", "--filter", "name=^/" + name + "$"])
            .decode()
            .strip()
            .splitlines()
        )
        for identity in remaining:
            label = (
                _run(
                    [
                        "docker",
                        "inspect",
                        "--format",
                        '{{index .Config.Labels "ai.govbiz.external-copy-owner"}}',
                        identity,
                    ]
                )
                .decode()
                .strip()
            )
            if label != owner:
                raise ValueError("Docker reader ownership changed")
            _run(["docker", "rm", "--force", identity])


def engine_free_bytes(image):
    """Measure the pinned Docker image filesystem without mounting user data."""
    if not DOCKER_EXTERNAL_COPY_VERIFIED or not _IDENT.fullmatch(image):
        raise ValueError("Docker space measurement remains disabled")
    if _run(["docker", "image", "inspect", "--format", "{{.Id}}", image]).decode().strip() != image:
        raise ValueError("Docker space probe image differs")
    code = "import os; s=os.statvfs('/'); print(s.f_bavail*s.f_frsize)"
    raw = _run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--entrypoint",
            "python",
            image,
            "-B",
            "-c",
            code,
        ]
    ).strip()
    if not raw.isdigit() or len(raw) > 20:
        raise ValueError("Docker free-space measurement is invalid")
    return int(raw)


def volume_free_bytes(image, volume, owner):
    """Measure free bytes inside the exact labelled source volume."""
    if not DOCKER_EXTERNAL_COPY_VERIFIED:
        raise ValueError("Docker external copy remains disabled")
    _check_source(image, volume, owner)
    process, timer, name = _reader(image, volume, owner, "capacity")
    try:
        raw = process.stdout.read(65)
    finally:
        _finish(process, timer, name, owner)
    _check_source(image, volume, owner)
    raw = raw.strip()
    if not raw.isdigit() or len(raw) > 20:
        raise ValueError("Docker free-space measurement is invalid")
    return int(raw)


def copy_from_volume(
    *,
    image,
    volume,
    owner,
    archive_dir,
    key_dir,
    archive_name,
    key_name,
    archive_size,
    archive_sha256,
    key_sha256,
    host_free_bytes,
    docker_free_bytes,
    authenticated_source=False,
):
    if (
        not DOCKER_EXTERNAL_COPY_VERIFIED
        or not external.EXTERNAL_COPY_VERIFIED
        or authenticated_source is not True
    ):
        raise ValueError("Docker external copy remains disabled")
    _check_source(image, volume, owner)
    process, timer, name = _reader(image, volume, owner, "source.key")
    try:
        key = process.stdout.read(258)
    finally:
        _finish(process, timer, name, owner)
    _check_source(image, volume, owner)
    process, timer, name = _reader(image, volume, owner, "source.snapshot")
    try:
        report = external.publish(
            archive_dir,
            key_dir,
            archive_name=archive_name,
            key_name=key_name,
            archive_stream=process.stdout,
            key_stream=io.BytesIO(key),
            archive_size=archive_size,
            archive_sha256=archive_sha256,
            key_sha256=key_sha256,
            host_free_bytes=host_free_bytes,
            docker_free_bytes=docker_free_bytes,
            authenticated_source=True,
        )
    finally:
        _finish(process, timer, name, owner)
    _check_source(image, volume, owner)
    return report
