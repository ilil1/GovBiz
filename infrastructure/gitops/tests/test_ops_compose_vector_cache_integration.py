"""Optional MySQL/Compose integration for the guarded vector-cache handoff."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from infrastructure.compose.scripts import ops_compose_cleanup_runner as cleanup
from infrastructure.compose.scripts import ops_compose_external_backup as external_store
from infrastructure.compose.scripts import ops_compose_external_backup_docker as external_reader
from infrastructure.compose.scripts import ops_compose_external_backup_handoff as external
from infrastructure.compose.scripts import ops_compose_maintenance_operation as operation
from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_upgrade_handoff as handoff
from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper
from infrastructure.compose.scripts import ops_compose_upgrade_runner as runner
from infrastructure.compose.scripts import ops_compose_vector_cache_journal as journal
from infrastructure.compose.scripts import ops_compose_vector_cache_runner as vector
from infrastructure.compose.scripts import ops_compose_vector_cache_volume as cache_volume
from test_ops_compose_maintenance_integration import run
from test_ops_compose_upgrade_integration import VERIFY, UpgradeMySQLIntegrationTests


class VectorCacheHandoffIntegrationTests(UpgradeMySQLIntegrationTests):
    def cleanup_resources(self):
        for suffix in (".vector-stage", ".vector-restore"):
            intent = Path(self.private.name) / ("backup" + suffix + ".migration-intent")
            if not intent.is_file():
                continue
            record = helper._read(intent, b"a" * 64)
            name = record.get("name")
            if name != "govbiz-upgrade-" + record.get("owner", ""):
                raise ValueError("Synthetic vector helper identity differs")
            item = subprocess.run(
                [
                    "docker",
                    "inspect",
                    "--format",
                    '{{index .Config.Labels "ai.govbiz.migration-owner"}}',
                    name,
                ],
                capture_output=True,
                check=False,
            )
            if item.returncode == 0 and item.stdout.decode().strip() == record["owner"]:
                run(["docker", "rm", "--force", name])
        intent = Path(self.private.name) / "volume-proof.cache-volume-intent"
        if intent.is_file():
            record = helper._read(intent, b"a" * 64)
            if (
                record.get("owner") != self.owner
                or record.get("volume") != "govbiz-cache-" + self.owner
            ):
                raise ValueError("Synthetic volume intent differs")
            name = "govbiz-cache-init-" + self.owner
            item = subprocess.run(
                [
                    "docker",
                    "inspect",
                    "--format",
                    '{{index .Config.Labels "ai.govbiz.cache-init-owner"}}',
                    name,
                ],
                capture_output=True,
                check=False,
            )
            if item.returncode == 0 and item.stdout.decode().strip() == self.owner:
                run(["docker", "rm", "--force", name])
            item = subprocess.run(
                ["docker", "volume", "inspect", "--format", "{{json .Labels}}", record["volume"]],
                capture_output=True,
                check=False,
            )
            if (
                item.returncode == 0
                and json.loads(item.stdout).get("ai.govbiz.cache-owner") == self.owner
            ):
                run(["docker", "volume", "rm", record["volume"]])
        super().cleanup_resources()

    def exercise_handoff(self, *, interrupt_stage, native_external=False):
        key = Path(self.private.name) / "key"
        key.write_bytes(b"a" * 64)
        key.chmod(0o600)
        volume_proof = Path(self.private.name) / "volume-proof"
        with (
            patch.object(cache_volume, "VOLUME_PREPARATION_VERIFIED", True),
            patch.object(cache_volume, "uuid4", return_value=UUID(self.owner)),
        ):
            prepared = cache_volume.prepare(volume_proof, key, self.image)
        recovery_volume = prepared["volume"]
        # Source data is synthetic; permissions emulate a writable results volume.
        self.run_app(
            """
import json,os,uuid
from pathlib import Path
root=Path('/results'); os.chmod(root,0o777)
cache=root/'vector-cache'; cache.mkdir(mode=0o700); os.chown(cache,10001,10001)
k='a'*64
p=cache/(k+'.json')
p.write_text(json.dumps({'schema_version':1,'key':k,'dimensions':2,'points':[{'id':str(uuid.uuid4()),'vector':[0.1,0.2],'payload':{}}]}))
os.chown(p,10001,10001); os.chmod(p,0o600)
""",
            writable=True,
        )
        project, prefect_volume, ids, inspect = self.prepare_handoff_sources()
        source = inspect(project, ids, self.volume, prefect_volume)
        output = Path(self.private.name) / "backup"
        source_volume = "synthetic-vector-source-" + self.owner
        if native_external:
            external_temp = tempfile.TemporaryDirectory(
                dir=os.environ["GOVBIZ_SYNTHETIC_PRIVATE_DIR"]
            )
            self.addCleanup(external_temp.cleanup)
            external_root = Path(external_temp.name)
        else:
            run(
                [
                    "docker",
                    "volume",
                    "create",
                    "--label",
                    "ai.govbiz.synthetic=" + self.owner,
                    "--label",
                    "ai.govbiz.backup-owner=" + self.owner,
                    source_volume,
                ]
            )
            self.extra_volumes.append(source_volume)
            external_root = Path(self.private.name)
        archive_dir, key_dir = external_root / "external-archive", external_root / "external-keys"
        archive_dir.mkdir(mode=0o700)
        key_dir.mkdir(mode=0o700)
        actual_copy = external.copy_and_verify

        def fill_and_copy(**kwargs):
            program = (
                "import os,sys; os.chmod('/private',0o700); os.chown('/private',10001,10001); "
                "f=os.open('/private/'+sys.argv[1],os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600); "
                "os.fchown(f,10001,10001); data=sys.stdin.buffer.read(); "
                "os.write(f,data); os.fsync(f); os.close(f)"
            )
            for name, data in (
                ("source.snapshot", output.read_bytes()),
                ("source.key", key.read_bytes()),
            ):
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
                        "type=volume,src=" + source_volume + ",dst=/private",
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
            return actual_copy(**kwargs)

        original_driver = vector._driver

        def driver(action):
            code = original_driver(action)
            if interrupt_stage and action == "stage":
                code = code.replace(
                    "stage.CACHE_STAGING_VERIFIED=True\n",
                    "stage.CACHE_STAGING_VERIFIED=True\n"
                    "old_unlink=stage.os.unlink\n"
                    "def die_after_unlink(*args,**kwargs):\n"
                    " old_unlink(*args,**kwargs)\n stage.os._exit(137)\n"
                    "stage.os.unlink=die_after_unlink\n",
                )
            return code

        disk = os.statvfs("/mnt/c" if native_external else self.private.name)
        free = disk.f_bavail * disk.f_frsize
        copy_call = actual_copy if native_external else fill_and_copy
        external_config = {"archive_dir": archive_dir, "key_dir": key_dir}
        if not native_external:
            external_config.update(source_volume=source_volume, source_owner=self.owner)
        with (
            patch.object(external, "copy_and_verify", side_effect=copy_call),
            patch.object(external, "EXTERNAL_HANDOFF_VERIFIED", True),
            patch.object(external_store, "EXTERNAL_COPY_VERIFIED", True),
            patch.object(external_reader, "DOCKER_EXTERNAL_COPY_VERIFIED", True),
            patch.object(vector, "_driver", side_effect=driver),
            patch.object(runner, "uuid4", return_value=UUID(self.owner)),
            patch.object(handoff.capture, "host_c_free_bytes", return_value=free),
            patch.object(handoff, "UPGRADE_HANDOFF_VERIFIED", True),
            patch.object(runner, "UPGRADE_EXECUTION_VERIFIED", True),
            patch.object(operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(cleanup, "CLEANUP_HELPER_VERIFIED", True),
            patch.object(vector, "VECTOR_HELPER_VERIFIED", True),
            patch.object(journal, "VECTOR_JOURNAL_VERIFIED", True),
            patch.object(cache_volume, "VOLUME_PREPARATION_VERIFIED", True),
            patch.object(quiet, "inspect_source", side_effect=inspect),
        ):
            if native_external:
                operation._check_upgrade_storage(
                    self.image,
                    external_config,
                    {
                        "recovery_volume": recovery_volume,
                        "recovery_owner": self.owner,
                        "recovery_proof": volume_proof,
                    },
                    output,
                    key,
                    self.volume,
                )
            try:
                report = handoff.snapshot_and_migrate(
                    project=project,
                    identities=ids,
                    results_volume=self.volume,
                    prefect_volume=prefect_volume,
                    output=output,
                    key_file=key,
                    host_free_bytes=free,
                    image=self.image,
                    source=source,
                    external_copy=external_config,
                    vector_cache={
                        "recovery_volume": recovery_volume,
                        "recovery_owner": self.owner,
                        "recovery_proof": volume_proof,
                    },
                )
            except ValueError:
                if not interrupt_stage:
                    raise
                outcome = helper._read(Path(str(output) + ".vector-outcome"), b"a" * 64)
                self.assertEqual(outcome["outcome"], "restored")
            else:
                if interrupt_stage:
                    self.fail("Synthetic interrupted stage unexpectedly succeeded")
                self.assertEqual(report["vector_cache"]["completed"], 1)
                self.assertEqual(report["external_backup"]["status"], "VERIFIED")
        expected = (
            "assert Path('/results/vector-cache').is_dir()"
            if interrupt_stage
            else "assert not Path('/results/vector-cache').exists()"
        )
        self.run_app("from pathlib import Path; " + expected)
        if not interrupt_stage:
            self.run_app(VERIFY)

    def test_authenticated_vector_stage_and_migration(self):
        self.exercise_handoff(interrupt_stage=False)

    def test_interrupted_stage_restores_original_before_recovery(self):
        self.exercise_handoff(interrupt_stage=True)

    @unittest.skipUnless(os.environ.get("WSL_DISTRO_NAME"), "Native WSL is required")
    def test_wsl_external_backup_vector_and_history_migrate(self):
        self.exercise_handoff(interrupt_stage=False, native_external=True)

    @unittest.skipUnless(os.environ.get("WSL_DISTRO_NAME"), "Native WSL is required")
    def test_wsl_external_backup_and_interrupted_vector_restore(self):
        self.exercise_handoff(interrupt_stage=True, native_external=True)
