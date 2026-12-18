"""Disabled verified external copy within a stopped-writer upgrade boundary."""

import hashlib
import io
import os
from pathlib import Path

from infrastructure.compose.scripts import ops_compose_cleanup_runner as cleanup
from infrastructure.compose.scripts import ops_compose_external_backup as external
from infrastructure.compose.scripts import ops_compose_external_backup_docker as reader
from infrastructure.compose.scripts import ops_compose_maintenance_key as keys
from infrastructure.compose.scripts import ops_compose_maintenance_restore as restore

EXTERNAL_HANDOFF_VERIFIED = True


def _wsl_external_directories(archive_dir, key_dir, archive, key_file):
    """Accept only private directories under the native WSL user's ext4 home."""
    if not os.environ.get("WSL_DISTRO_NAME"):
        raise ValueError("External backup requires native WSL storage")
    home = Path.home().resolve(strict=True)
    paths = []
    for name in (archive_dir, key_dir):
        path = Path(name)
        if not path.is_absolute() or path.is_symlink():
            raise ValueError("External backup directory is invalid")
        resolved = path.resolve(strict=True)
        if resolved == home or not resolved.is_relative_to(home):
            raise ValueError("External backup must be outside Docker under WSL home")
        fd = external._private_directory(resolved)
        os.close(fd)
        paths.append(resolved)
    if paths[0] == paths[1] or paths[0] in paths[1].parents or paths[1] in paths[0].parents:
        raise ValueError("External backup and key need distinct recovery directories")
    source_dirs = (archive.parent.resolve(strict=True), key_file.parent.resolve(strict=True))
    if any(
        target == source or target in source.parents or source in target.parents
        for target in paths
        for source in source_dirs
    ):
        raise ValueError("External recovery directories overlap original files")


def copy_and_verify(
    *, archive, key_file, mysql_image, reader_image, restore_image, host_free_bytes, config
):
    """Preserve and restore-check a copy before allowing the migration helper.

    The caller must independently prove that the destination is outside the
    Docker engine and that writers remain stopped. Failures preserve all files.
    """
    if (
        not EXTERNAL_HANDOFF_VERIFIED
        or not external.EXTERNAL_COPY_VERIFIED
        or not reader.DOCKER_EXTERNAL_COPY_VERIFIED
    ):
        raise ValueError("External backup handoff remains disabled")
    local_fields = {"archive_dir", "key_dir"}
    docker_fields = local_fields | {"source_volume", "source_owner"}
    if not isinstance(config, dict) or set(config) not in (local_fields, docker_fields):
        raise ValueError("Invalid external backup handoff configuration")
    archive = Path(archive)
    key_file = Path(key_file)
    local = set(config) == local_fields
    if local:
        _wsl_external_directories(config["archive_dir"], config["key_dir"], archive, key_file)
    key = keys.read_private_key(key_file)
    with cleanup._pinned_archive(archive) as check_archive:
        check_archive()
        digest = hashlib.sha256()
        with archive.open("rb") as source:
            size = 0
            while chunk := source.read(65536):
                size += len(chunk)
                digest.update(chunk)
        check_archive()
        archive_sha256 = digest.hexdigest()
        if os.environ.get("WSL_DISTRO_NAME"):
            from infrastructure.compose.scripts.ops_compose_maintenance_capture import host_c_free_bytes

            host_free_bytes = min(host_free_bytes, host_c_free_bytes())
        if local:
            with archive.open("rb") as source:
                copied = external.publish(
                    config["archive_dir"],
                    config["key_dir"],
                    archive_name="external.snapshot",
                    key_name="external.key",
                    archive_stream=source,
                    key_stream=io.BytesIO(key),
                    archive_size=size,
                    archive_sha256=archive_sha256,
                    key_sha256=hashlib.sha256(key).hexdigest(),
                    host_free_bytes=host_free_bytes,
                    docker_free_bytes=reader.engine_free_bytes(reader_image),
                    authenticated_source=True,
                )
        else:
            copied = reader.copy_from_volume(
                image=reader_image,
                volume=config["source_volume"],
                owner=config["source_owner"],
                archive_dir=config["archive_dir"],
                key_dir=config["key_dir"],
                archive_name="external.snapshot",
                key_name="external.key",
                archive_size=size,
                archive_sha256=archive_sha256,
                key_sha256=hashlib.sha256(key).hexdigest(),
                host_free_bytes=host_free_bytes,
                docker_free_bytes=reader.volume_free_bytes(
                    reader_image, config["source_volume"], config["source_owner"]
                ),
                authenticated_source=True,
            )
        if copied != {"status": "COPIED", "archive_bytes": size}:
            raise ValueError("External copy did not complete")
        external_key = keys.read_private_key(Path(config["key_dir"]) / "external.key")
        if external_key != key or keys.read_private_key(key_file) != key:
            raise ValueError("External key differs")
        external_archive = Path(config["archive_dir"]) / "external.snapshot"
        with cleanup._pinned_archive(external_archive) as check_external:
            check_external()
            verification = restore.verify_archive(
                external_archive, external_key, mysql_image, restore_image
            )
            check_external()
        check_archive()
        if not isinstance(verification, dict) or verification.get("status") != "VERIFIED":
            raise ValueError("External backup restore was not verified")
        return {"status": "VERIFIED", "archive_bytes": size}
