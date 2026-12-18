"""Optional synthetic MySQL admission and real Compose rollback integration."""

import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from infrastructure.compose.scripts import ops_compose_cutover_proof as proof
from infrastructure.compose.scripts import ops_compose_maintenance_api_last as api_last
from infrastructure.compose.scripts import ops_compose_maintenance_operation as operation
from infrastructure.compose.scripts import ops_compose_release_commit as commit
from infrastructure.compose.scripts import ops_compose_release_journal as journal
from infrastructure.compose.scripts import ops_compose_release_recovery as partial
from infrastructure.compose.scripts import ops_compose_release_resume as resume
from infrastructure.compose.scripts import ops_compose_release_runtime as runtime
from infrastructure.compose.scripts import ops_compose_release_switch as switch
import test_ops_compose_upgrade_integration as fixture
from infrastructure.compose.scripts.ops_compose_upgrade_runner import ROOT
from test_ops_compose_upgrade_integration import UpgradeMySQLIntegrationTests, run


class ComposeGateMySQLTests(UpgradeMySQLIntegrationTests):
    # The parent fixture's separate tests run in their own module.
    test_verified_backup_and_migration_share_synthetic_frozen_boundary = None
    test_fixed_helper_preserves_completed_review_and_recoverable_failure = None

    def setUp(self):
        owner = uuid4().hex
        self.fixture_network = "govbizswitchdb" + owner[:20]
        run(
            [
                "docker",
                "network",
                "create",
                "--internal",
                "--label",
                "ai.govbiz.synthetic=" + owner,
                self.fixture_network,
            ]
        )
        self.addCleanup(run, ["docker", "network", "rm", self.fixture_network])

        def create_on_network(command, **kwargs):
            if command[:2] == ["docker", "create"] and fixture.MYSQL_IMAGE in command:
                command = [
                    "--network=" + self.fixture_network if value == "--network=none" else value
                    for value in command
                ]
                command.insert(2, "--network-alias=ops-mysql")
            return run(command, **kwargs)

        with (
            patch.dict(os.environ, {"GOVBIZ_SYNTHETIC_OWNER": owner}),
            patch.object(fixture, "run", side_effect=create_on_network),
        ):
            super().setUp()

    @unittest.skipUnless(
        os.environ.get("OPS_COMPOSE_ROLLBACK_TEST_IMAGE"), "Synthetic rollback image required"
    )
    def test_marker_before_failure_restores_gate_and_original_compose(self):
        project = "govbizswitch" + self.owner[:20]
        compose_dir = Path(self.evidence.name)
        base, target = compose_dir / "switch-base.json", compose_dir / "switch-target.yaml"
        archive = Path(self.private.name) / "switch-backup"
        archive.write_bytes(b"synthetic backup")
        archive.chmod(0o600)
        key = b"a" * 64
        oldroot = ROOT / "backend/ops-service"

        def win(path):
            return journal._translated_path(str(path), windows=True)

        env = {
            "DJANGO_SECRET_KEY": "synthetic-django",
            "DB_NAME": "govbiz_ops_llmops",
            "DB_USER": "root",
            "DB_PASSWORD": self.password,
            "DB_HOST": "ops-mysql",
            "DB_PORT": "3306",
        }
        services = {
            name: {
                "image": self.image,
                "command": ["python", "-c", "import time;time.sleep(86400)"],
                "environment": env,
                "labels": {"ai.govbiz.synthetic": self.owner},
            }
            for name in (*journal.SERVICES, "prefect")
        }
        services["prefect"]["healthcheck"] = {
            "test": ["CMD", "python", "-c", "pass"],
            "interval": "1s",
            "timeout": "1s",
            "retries": 10,
        }
        binds = [
            {
                "type": "bind",
                "source": win(oldroot / name),
                "target": "/app/" + name,
                "read_only": True,
            }
            for name in ("apps", "config", "manage.py")
        ]
        for name in ("ops-service", "ops-sync"):
            services[name]["volumes"] = binds
        base.write_text(
            json.dumps(
                {
                    "services": services,
                    "networks": {"default": {"external": True, "name": self.fixture_network}},
                }
            ),
            encoding="utf-8",
        )
        other_image = (
            run(
                [
                    "docker",
                    "image",
                    "inspect",
                    os.environ["OPS_COMPOSE_ROLLBACK_TEST_IMAGE"],
                    "--format",
                    "{{.Id}}",
                ],
                timeout=30,
            )
            .decode()
            .strip()
        )
        self.assertNotEqual(other_image, self.image)
        target.write_text(
            "services:\n  ops-service:\n    volumes: !override []\n"
            "  ops-sync:\n    volumes: !override []\n  evaluation-runner:\n    image: "
            + other_image
            + "\n",
            encoding="utf-8",
        )

        def compose(*args, with_target=False):
            cmd = [
                "docker",
                "compose",
                "--project-name",
                project,
                "--project-directory",
                win(compose_dir),
                "--file",
                win(base),
            ]
            if with_target:
                cmd += ["--file", win(target)]
            proc = subprocess.run(
                cmd + ["--profile", "*", *args], capture_output=True, timeout=180, check=False
            )
            if proc.returncode:
                reason = proc.stderr.decode("utf-8", errors="replace").replace(
                    self.password, "<synthetic-password>"
                )[-1000:]
                raise RuntimeError("Synthetic Compose step failed: " + reason)
            return proc.stdout

        def cleanup_compose():
            compose("down", "--remove-orphans", with_target=True)

        self.addCleanup(cleanup_compose)
        compose("up", "-d", "--no-deps", "--no-build", "--pull", "never")
        ids = {name: switch._service_id(project, name) for name in (*journal.SERVICES, "prefect")}
        ids["ops-mysql"] = self.mysql
        pause, resume_id = str(uuid4()), str(uuid4())
        self.query(
            "DELETE FROM evaluations_evaluationadmissionchange; "
            "DELETE FROM evaluations_evaluationadmission;"
        )
        operation.change_admission(
            ids["ops-sync"], self.query, accepting=False, expected_version=0, request_id=pause
        )
        compose("stop")

        def inspect(_project, values, _results, _prefect):
            return {
                name: journal.helper.storage.inspect(identity) for name, identity in values.items()
            }

        source = inspect(project, ids, self.volume, "synthetic-prefect")

        def fingerprints(values):
            return {
                "evaluation-runner": {
                    "owner": values["evaluation-runner"]["Id"],
                    "volume": "synthetic",
                },
                "prefect": {"volume": "synthetic-prefect"},
                "ops-mysql": {"volume": "synthetic-db"},
            }

        record = {
            "version": 1,
            "project": project,
            "identities": ids,
            "results_volume": self.volume,
            "prefect_volume": "synthetic-prefect",
            "running": {name: True for name in switch.quiet.WRITER_SERVICES},
            "fingerprints": fingerprints(source),
            "accepting": True,
            "admission_version": 0,
            "pause_id": pause,
            "resume_id": resume_id,
            "window_minutes": 30,
        }
        plan = {
            "project_directory": win(compose_dir),
            "compose_files": [win(base)],
            "env_files": [],
            "target_compose_files": [win(base), win(target)],
            "target_env_files": [],
            "target_images": {
                "ops-service": self.image,
                "ops-sync": self.image,
                "evaluation-runner": other_image,
            },
        }
        with (
            patch.object(switch, "SWITCH_VERIFIED", True),
            patch.object(partial, "PARTIAL_ROLLBACK_VERIFIED", True),
            patch.object(commit, "COMMITTED_CUTOVER_VERIFIED", True),
            patch.object(resume, "RESUME_NEW_VERIFIED", True),
            patch.object(runtime, "RUNTIME_EVIDENCE_VERIFIED", True),
            patch.object(proof, "CUTOVER_PROOF_VERIFIED", True),
            patch.object(operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(switch.recovery, "read_journal", return_value=(record, (1, 2))),
            patch.object(switch.recovery, "remove_journal"),
            patch.object(switch.recovery, "fingerprints", side_effect=fingerprints),
            patch.object(switch.quiet, "inspect_source", side_effect=inspect),
            patch.object(partial.helper, "require_settled"),
            patch.object(
                switch.target, "verify_targets", side_effect=ValueError("synthetic target failure")
            ),
            patch("infrastructure.compose.scripts.ops_compose_maintenance_capture.prefect_snapshot", return_value={}),
            patch.object(api_last, "_api_ready"),
        ):
            with switch.recovery.journal_lock(str(archive) + ".recovery"):
                result = switch.switch_locked(
                    str(archive),
                    key,
                    project=project,
                    identities=ids,
                    source=source,
                    query=self.query,
                    key_file="unused",
                    results_volume=self.volume,
                    prefect_volume="synthetic-prefect",
                    plan=plan,
                )
        self.assertEqual(result["status"], "RESTORED_ORIGINAL")
        self.assertEqual(
            json.loads(
                self.query(
                    "SELECT JSON_OBJECT('version',version,'accepting',accepting) "
                    "FROM evaluations_evaluationadmission WHERE id=1;"
                )
            ),
            {"version": 2, "accepting": 1},
        )
        self.assertEqual(
            int(self.query("SELECT COUNT(*) FROM evaluations_evaluationadmissionchange;")), 2
        )


if __name__ == "__main__":
    unittest.main()
