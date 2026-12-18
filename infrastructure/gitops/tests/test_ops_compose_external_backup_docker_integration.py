"""Optional synthetic Docker reader -> external authenticated MySQL restore."""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from infrastructure.compose.scripts import ops_compose_external_backup as external
from infrastructure.compose.scripts import ops_compose_external_backup_docker as reader
from infrastructure.compose.scripts import ops_compose_maintenance_key as keys
from infrastructure.compose.scripts import ops_compose_maintenance_restore as restore
from infrastructure.compose.scripts import ops_compose_maintenance_stream as stream
from test_ops_compose_maintenance_integration import run
from test_ops_compose_upgrade_integration import UpgradeMySQLIntegrationTests


class ExternalDockerIntegrationTests(UpgradeMySQLIntegrationTests):
    def test_external_copy_from_labelled_volume_restores_mysql(self):
        # The inherited synthetic handoff creates and verifies an encrypted archive.
        self.test_verified_backup_and_migration_share_synthetic_frozen_boundary()
        private = Path(self.private.name)
        archive = private / "backup"
        key = private / "key"
        encrypted = archive.read_bytes()
        secret = key.read_bytes()
        source = "synthetic-external-" + self.owner
        run(
            [
                "docker",
                "volume",
                "create",
                "--label",
                "ai.govbiz.synthetic=" + self.owner,
                "--label",
                "ai.govbiz.backup-owner=" + self.owner,
                source,
            ]
        )
        self.extra_volumes.append(source)
        program = (
            "import os,sys; os.chmod('/private',0o700); os.chown('/private',10001,10001); "
            "f=os.open('/private/'+sys.argv[1],os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600); "
            "os.fchown(f,10001,10001); data=sys.stdin.buffer.read(); "
            "os.write(f,data); os.fsync(f); os.close(f)"
        )
        for name, data in (("source.snapshot", encrypted), ("source.key", secret)):
            run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "-i",
                    "--network",
                    "none",
                    "--label",
                    "ai.govbiz.synthetic=" + self.owner,
                    "--mount",
                    "type=volume,src=" + source + ",dst=/private",
                    "--user",
                    "0:0",
                    "--entrypoint",
                    "python",
                    self.image,
                    "-B",
                    "-c",
                    program,
                    name,
                ],
                data=data,
            )
        external_dir, key_dir = private / "outside-archive", private / "outside-keys"
        external_dir.mkdir(mode=0o700)
        key_dir.mkdir(mode=0o700)
        disk = os.statvfs(private)
        free = disk.f_bavail * disk.f_frsize
        with (
            patch.object(reader, "DOCKER_EXTERNAL_COPY_VERIFIED", True),
            patch.object(external, "EXTERNAL_COPY_VERIFIED", True),
        ):
            result = reader.copy_from_volume(
                image=self.image,
                volume=source,
                owner=self.owner,
                archive_dir=external_dir,
                key_dir=key_dir,
                archive_name="backup.enc",
                key_name="key",
                archive_size=len(encrypted),
                archive_sha256=hashlib.sha256(encrypted).hexdigest(),
                key_sha256=hashlib.sha256(secret).hexdigest(),
                host_free_bytes=free,
                docker_free_bytes=free,
                authenticated_source=True,
            )
        self.assertEqual(result["status"], "COPIED")
        run(["docker", "volume", "rm", source])
        self.extra_volumes.remove(source)
        archive.unlink()
        key.unlink()
        mysql_image = json.loads(run(["docker", "inspect", self.mysql]))[0]["Image"]
        secret = None
        copied_key = keys.read_private_key(key_dir / "key")
        result = restore.verify_archive(
            external_dir / "backup.enc", copied_key, mysql_image, self.image
        )
        self.assertEqual(result["status"], "VERIFIED")
        self.assertTrue((key_dir / "key").is_file())


@unittest.skipUnless(
    os.environ.get("OPS_COMPOSE_UPGRADE_TEST_IMAGE"), "Synthetic test image is required"
)
class ExternalDockerReaderSmokeTests(unittest.TestCase):
    def test_source_reader_without_mysql(self):
        owner = os.environ.get("GOVBIZ_SYNTHETIC_OWNER") or uuid4().hex
        volume = "synthetic-external-smoke-" + owner
        image_ref = os.environ["OPS_COMPOSE_UPGRADE_TEST_IMAGE"]
        image = (
            run(["docker", "image", "inspect", "--format", "{{.Id}}", image_ref]).decode().strip()
        )
        run(["docker", "volume", "create", "--label", "ai.govbiz.backup-owner=" + owner, volume])
        self.addCleanup(run, ["docker", "volume", "rm", volume])
        with tempfile.TemporaryDirectory(dir=os.environ["GOVBIZ_SYNTHETIC_PRIVATE_DIR"]) as temp:
            root = Path(temp)
            key = b"a" * 64
            plain = b"synthetic only" * 100
            original = root / "original"
            stream.seal_stream([plain], key, original, 100_000)
            encrypted = original.read_bytes()
            program = (
                "import os,sys; os.chmod('/private',0o700); os.chown('/private',10001,10001); "
                "f=os.open('/private/'+sys.argv[1],os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600); "
                "os.fchown(f,10001,10001); data=sys.stdin.buffer.read(); "
                "os.write(f,data); os.fsync(f); os.close(f)"
            )
            for name, data in (("source.snapshot", encrypted), ("source.key", key)):
                run(
                    [
                        "docker",
                        "run",
                        "--rm",
                        "-i",
                        "--network",
                        "none",
                        "--mount",
                        "type=volume,src=" + volume + ",dst=/private",
                        "--user",
                        "0:0",
                        "--entrypoint",
                        "python",
                        image,
                        "-B",
                        "-c",
                        program,
                        name,
                    ],
                    data=data,
                )
            archives, keys_dir = root / "archives", root / "keys"
            archives.mkdir(mode=0o700)
            keys_dir.mkdir(mode=0o700)
            disk = os.statvfs(root)
            free = disk.f_bavail * disk.f_frsize
            with (
                patch.object(reader, "DOCKER_EXTERNAL_COPY_VERIFIED", True),
                patch.object(external, "EXTERNAL_COPY_VERIFIED", True),
            ):
                result = reader.copy_from_volume(
                    image=image,
                    volume=volume,
                    owner=owner,
                    archive_dir=archives,
                    key_dir=keys_dir,
                    archive_name="backup.enc",
                    key_name="key",
                    archive_size=len(encrypted),
                    archive_sha256=hashlib.sha256(encrypted).hexdigest(),
                    key_sha256=hashlib.sha256(key).hexdigest(),
                    host_free_bytes=free,
                    docker_free_bytes=free,
                    authenticated_source=True,
                )
            self.assertEqual(result["status"], "COPIED")
            original.unlink()
            self.assertEqual(
                b"".join(
                    stream.open_stream(
                        archives / "backup.enc", keys.read_private_key(keys_dir / "key"), 100_000
                    )
                ),
                plain,
            )
