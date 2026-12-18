"""Synthetic Compose capture using tmpfs and the host's backup filesystem.

Volume Options and global evidence-writer scanning are not production-guard tests.
"""

import io
import json
import os
import re
import secrets
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from infrastructure.compose.scripts import ops_compose_maintenance_capture as capture
from infrastructure.compose.scripts import ops_compose_maintenance_operation as operation
from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_maintenance_restore as restore
from infrastructure.compose.scripts import ops_compose_maintenance_volume as volume
import test_ops_compose_maintenance_integration as integration
from test_ops_compose_maintenance_integration import HELPER, IMAGE, run


def check_host_space():
    if os.environ.get("WSL_DISTRO_NAME"):
        volume_info = os.statvfs("/mnt/c")
        amount = volume_info.f_bavail * volume_info.f_frsize
        if amount < 256 * 1024 * 1024:
            raise RuntimeError("Synthetic test stopped: insufficient host disk space")


def local_backup_free_bytes():
    directory = os.environ.get("GOVBIZ_SYNTHETIC_PRIVATE_DIR", Path.home())
    disk = os.statvfs(directory)
    return disk.f_bavail * disk.f_frsize


@unittest.skipUnless(IMAGE, "Explicit isolated MySQL image is required")
class MaintenanceComposeCaptureTests(integration.MaintenanceRealMySQLTests):
    test_real_mysql_restore_with_legacy_and_database_artifacts_preserves_wal_and_defects = None

    def setUp(self):
        if not HELPER:
            self.fail("Explicit isolated Python helper image is required")
        check_host_space()
        # Native Linux CI stores the archive on its own disk. WSL still verifies
        # the Windows drive through the production DrvFs check.
        if not os.environ.get("WSL_DISTRO_NAME") and not Path("/mnt/c").exists():
            self.enterContext(
                patch.object(capture, "host_c_free_bytes", side_effect=local_backup_free_bytes)
            )
        self.project = "synthetic" + uuid4().hex[:14]
        self.volumes = []
        self.containers = []
        self.password = secrets.token_hex(32)
        self.env = {**os.environ, "MYSQL_ROOT_PASSWORD": self.password}
        self.ids = [str(uuid4()) for _ in range(6)]
        self.flows = [str(uuid4()) for _ in range(5)]
        self.deployment, self.schedule, self.occurrence = (str(uuid4()) for _ in range(3))
        self.temp = tempfile.TemporaryDirectory(
            prefix="govbiz-maintenance-synthetic-", dir="/dev/shm"
        )
        self.addCleanup(self.temp.cleanup)
        evidence_parent = os.environ.get("GOVBIZ_SYNTHETIC_EVIDENCE_ROOT") or (
            "/mnt/c/Users/playdata2/GovBiz/.tmp-codex"
            if os.environ.get("WSL_DISTRO_NAME")
            else "/tmp"
        )
        self.evidence_temp = tempfile.TemporaryDirectory(
            prefix="govbiz-synthetic-evidence-", dir=evidence_parent
        )
        self.addCleanup(self.evidence_temp.cleanup)
        self.evidence_root = (
            Path(self.evidence_temp.name) / "evaluation/answer-history"
        )
        self.evidence_root.mkdir(parents=True)
        if os.environ.get("WSL_DISTRO_NAME"):
            self.docker_project_root = (
                run(["wslpath", "-w", self.evidence_temp.name]).decode().strip().replace("\\", "/")
            )
        else:
            self.docker_project_root = self.evidence_temp.name
        self.docker_evidence = (
            self.docker_project_root + "/evaluation/answer-history"
        )
        self.addCleanup(self.remove_volumes)
        self.addCleanup(self.remove_containers)
        for suffix in ("ops-mysql-data", "ops-results", "prefect-data"):
            name = self.project + "_" + suffix
            result = (
                run(
                    [
                        "docker",
                        "volume",
                        "create",
                        "--label",
                        "com.docker.compose.project=" + self.project,
                        "--label",
                        "com.docker.compose.volume=" + suffix,
                        "--opt",
                        "type=tmpfs",
                        "--opt",
                        "device=tmpfs",
                        "--opt",
                        "o=mode=0755,size=" + ("384m" if suffix == "ops-mysql-data" else "16m"),
                        "--label",
                        "ai.govbiz.synthetic=" + self.project,
                        name,
                    ]
                )
                .decode()
                .strip()
            )
            if result != name:
                raise RuntimeError("Unexpected synthetic volume name")
            self.volumes.append(name)
        self.source = self.create_container(
            "ops-mysql",
            IMAGE,
            [
                "--mount",
                "type=volume,src=" + self.project + "_ops-mysql-data,dst=/var/lib/mysql",
                "--env",
                "MYSQL_ROOT_PASSWORD",
                "--env",
                "MYSQL_DATABASE=govbiz_ops_llmops",
            ],
            [
                "--mysqlx=0",
                "--performance-schema=OFF",
                "--innodb-buffer-pool-size=64M",
                "--skip-log-bin",
                "--innodb-data-file-path=ibdata1:12M:autoextend:max:128M",
                "--innodb-redo-log-capacity=16M",
            ],
        )
        deadline = time.monotonic() + 90
        while True:
            check_host_space()
            try:
                self.query(self.source, "SELECT VERSION()")
                break
            except RuntimeError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(1)
        self.identities = {"ops-mysql": self.source}
        for service, suffix, target in (
            ("evaluation-runner", "ops-results", "/results"),
            ("ops-service", None, None),
            ("prefect", "prefect-data", "/var/lib/prefect"),
            ("ops-sync", None, None),
        ):
            args = ["--user", "0:0", "--entrypoint", "python"]
            if suffix:
                args += [
                    "--mount",
                    "type=volume,src=" + self.project + "_" + suffix + ",dst=" + target,
                ]
            if service in {"ops-service", "ops-sync"}:
                args += [
                    "--mount",
                    "type=bind,src=" + self.docker_evidence + ",dst=/evaluation-data,readonly",
                    "--env",
                    "LLMOPS_EVIDENCE_DIR=/evaluation-data",
                ]
            if service == "ops-service":
                args += [
                    "--env",
                    "DB_HOST=ops-mysql",
                    "--env",
                    "DB_NAME=govbiz_ops_llmops",
                ]
            self.identities[service] = self.create_container(
                service,
                HELPER,
                args,
                [
                    "-c",
                    "import signal,sys,time; "
                    "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0)); time.sleep(86400)",
                ],
                start=service != "ops-sync",
            )
        # Named tmpfs contents disappear when their last container unmounts.
        # Read-only synthetic keepers preserve the fixture while writers stop.
        for suffix in ("ops-results", "prefect-data"):
            self.create_container(
                "fixture-keeper-" + suffix,
                HELPER,
                [
                    "--user",
                    "0:0",
                    "--entrypoint",
                    "python",
                    "--mount",
                    "type=volume,src=" + self.project + "_" + suffix + ",dst=/keep,readonly",
                ],
                [
                    "-c",
                    "import signal,sys,time; "
                    "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0)); time.sleep(86400)",
                ],
            )

    def create_container(self, service, image, options, command, *, start=True):
        identity = (
            run(
                [
                    "docker",
                    "create",
                    "--pull=never",
                    "--network=none",
                    "--log-driver=none",
                    "--memory=512m",
                    "--pids-limit=128",
                    "--label",
                    "com.docker.compose.project=" + self.project,
                    "--label",
                    "com.docker.compose.service=" + service,
                    "--label",
                    "com.docker.compose.project.working_dir="
                    + self.docker_project_root
                    + "/infrastructure/llmops",
                    "--label",
                    "ai.govbiz.synthetic=" + self.project,
                    *options,
                    image,
                    *command,
                ],
                env=self.env,
            )
            .decode()
            .strip()
        )
        if not re.fullmatch(r"[a-f0-9]{64}", identity):
            raise RuntimeError("Unexpected synthetic container ID")
        self.containers.append(identity)
        if start:
            run(["docker", "start", identity])
        return identity

    def remove_containers(self):
        for identity in reversed(self.containers):
            if not re.fullmatch(r"[a-f0-9]{64}", identity):
                raise RuntimeError("Refusing unowned test container")
            marker = (
                run(
                    [
                        "docker",
                        "inspect",
                        "--format",
                        '{{index .Config.Labels "ai.govbiz.synthetic"}}',
                        identity,
                    ]
                )
                .decode()
                .strip()
            )
            if marker != self.project:
                raise RuntimeError("Synthetic container ownership changed")
            run(["docker", "rm", "--force", "--volumes", identity])

    def remove_volumes(self):
        for name in reversed(self.volumes):
            if not name.startswith(self.project + "_"):
                raise RuntimeError("Refusing unowned test volume")
            details = json.loads(run(["docker", "volume", "inspect", name]))[0]
            if details.get("Labels", {}).get("ai.govbiz.synthetic") != self.project:
                raise RuntimeError("Synthetic volume ownership changed")
            run(["docker", "volume", "rm", name])

    def test_tmpfs_with_volume_options_and_global_writer_guards_substituted(self):
        self.enterContext(patch.object(operation, "SYNC_RECOVERY_VERIFIED", True))
        real_read_json = quiet.database.read_json

        def synthetic_volume_options_only(args):
            if (
                len(args) != 4
                or args[:3] != ["docker", "volume", "inspect"]
                or args[3] not in self.volumes
            ):
                raise AssertionError("Unexpected Docker volume inspection")
            details = real_read_json(args)
            if (
                len(details) != 1
                or details[0].get("Labels", {}).get("ai.govbiz.synthetic") != self.project
            ):
                raise AssertionError("Unexpected volume ownership")
            details[0]["Options"] = None
            return details

        self.enterContext(
            patch.object(quiet.database, "read_json", side_effect=synthetic_volume_options_only)
        )
        # Avoid reading unrelated containers on the shared local engine.
        self.enterContext(patch.object(quiet, "_check_evidence_writers"))
        original_storage_run = quiet.storage.run

        def classify_owned_inspect(args, **kwargs):
            if len(args) == 3 and args[:2] == ["docker", "inspect"] and args[2] in self.containers:
                try:
                    for attempt in range(3):
                        result = subprocess.run(
                            args,
                            capture_output=True,
                            check=False,
                            timeout=kwargs.get("timeout", 180),
                        )
                        # This test alone crosses WSL -> docker.exe. Retrying an owned,
                        # read-only inspection is safe; all other failures remain fatal.
                        is_wsl_error = (
                            os.environ.get("WSL_DISTRO_NAME")
                            and result.returncode
                            and b"wsl" in result.stderr.lower()
                            and b"error" in result.stderr.lower()
                        )
                        if not is_wsl_error or attempt == 2:
                            break
                        time.sleep(1)
                except subprocess.TimeoutExpired:
                    raise RuntimeError("Owned inspect failed: timeout") from None
                except OSError as error:
                    raise RuntimeError(
                        "Owned inspect failed: operating-system error " + str(error.errno)
                    ) from None
                if result.returncode:
                    lowered = result.stderr.lower()
                    reasons = (
                        (b"no such", "missing"),
                        (b"connect", "connection"),
                        (b"permission", "permission"),
                        (b"deadline", "deadline"),
                        (b"eof", "unexpected EOF"),
                        (b"wsl", "WSL"),
                    )
                    category = next(
                        (label for token, label in reasons if token in lowered), "other"
                    )
                    raise RuntimeError(
                        f"Owned inspect failed: {category}; exit={result.returncode}"
                    )
                return result.stdout
            return original_storage_run(args, **kwargs)

        self.enterContext(patch.object(quiet.storage, "run", side_effect=classify_owned_inspect))
        self.schema_and_data()
        self.query(
            self.source,
            "CREATE TABLE django_migrations(id int primary key); "
            "CREATE TABLE evaluations_evaluationadmission(id int primary key, "
            "version int, accepting boolean); "
            "INSERT INTO evaluations_evaluationadmission VALUES (1,3,false)",
        )
        original, _ = self.prefect_copies()
        # The stopped-source backup path rejects active Prefect schedules.
        with sqlite3.connect(original / "prefect.db") as db:
            db.execute("UPDATE deployment_schedule SET active=0")
        buffer = io.BytesIO()
        volume.capture(original, buffer)
        helper = Path(volume.__file__).read_text(encoding="utf-8")
        code = (
            "import sys,pathlib; env={'__name__':'synthetic'}; exec(" + repr(helper) + ",env); "
            "env['restore'](pathlib.Path('/var/lib/prefect'),sys.stdin.buffer)"
        )
        run(
            ["docker", "exec", "-i", self.identities["prefect"], "python", "-c", code],
            data=buffer.getvalue(),
        )
        with tempfile.TemporaryDirectory(
            prefix="govbiz-synthetic-key-",
            dir=os.environ.get("GOVBIZ_SYNTHETIC_PRIVATE_DIR", Path.home()),
        ) as private:
            directory = Path(private)
            key = directory / "key"
            key.write_bytes(secrets.token_hex(32).encode())
            key.chmod(0o600)
            output = directory / "synthetic.snapshot"
            kwargs = {
                "project": self.project,
                "identities": self.identities,
                "results_volume": self.project + "_ops-results",
                "prefect_volume": self.project + "_prefect-data",
                "key_file": key,
                "host_free_bytes": 200 * 1024 * 1024,
                "stop_writers": True,
            }
            check_host_space()
            report = capture.create_snapshot(output=output, **kwargs)
            check_host_space()
            self.assertEqual(report["status"], "VERIFIED")
            self.assertEqual(report["verification"]["original_defects"]["result_missing"], 4)
            self.assertTrue(output.is_file())
            for service in ("ops-service", "evaluation-runner", "prefect"):
                self.assertEqual(
                    run(
                        [
                            "docker",
                            "inspect",
                            "--format",
                            "{{.State.Running}}",
                            self.identities[service],
                        ]
                    ).strip(),
                    b"true",
                )
            failed = directory / "must-not-publish.snapshot"
            check_host_space()
            with (
                patch.object(
                    restore,
                    "verify_archive",
                    side_effect=ValueError("synthetic failure"),
                ),
                self.assertRaises(ValueError),
            ):
                capture.create_snapshot(output=failed, **kwargs)
            self.assertFalse(failed.exists())
            for service in ("ops-service", "evaluation-runner", "prefect"):
                self.assertEqual(
                    run(
                        [
                            "docker",
                            "inspect",
                            "--format",
                            "{{.State.Running}}",
                            self.identities[service],
                        ]
                    ).strip(),
                    b"true",
                )
