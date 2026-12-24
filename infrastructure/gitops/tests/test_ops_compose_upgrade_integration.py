"""Optional integration for the migration helper against a disposable MySQL 8.4.

Only synthetic labelled containers/volumes are created; production is never inspected.
"""

import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

from infrastructure.compose.scripts import ops_compose_cleanup_runner as cleanup
from infrastructure.compose.scripts import ops_compose_cutover_proof as cutover
from infrastructure.compose.scripts import ops_compose_external_backup_handoff as external
from infrastructure.compose.scripts import ops_compose_maintenance_operation as operation
from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_maintenance_volume as volume
from infrastructure.compose.scripts import ops_compose_upgrade_handoff as handoff
from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper
from infrastructure.compose.scripts import ops_compose_upgrade_runner as runner
from test_ops_compose_maintenance_integration import run

MYSQL_IMAGE = os.environ.get("OPS_COMPOSE_MAINTENANCE_MYSQL_IMAGE")
OPS_IMAGE = os.environ.get("OPS_COMPOSE_UPGRADE_TEST_IMAGE")
SEED = r"""
import hashlib,json,os
from pathlib import Path
from uuid import UUID
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()
from django.contrib.auth import get_user_model
from apps.evaluations.catalog import get_dataset, selection
from apps.evaluations.execution_spec import read_release
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
state = MigrationExecutor(connection).loader.project_state([("evaluations", "0039_schedule_live_permission")])
EvaluationBudget = state.apps.get_model("evaluations", "EvaluationBudget")
EvaluationRun = state.apps.get_model("evaluations", "EvaluationRun")

dataset_id="fixed-context-e01-v1"
capture_id="fixed-context-20260907-index-v1"
dataset,candidate,_ = selection(dataset_id,capture_id,capture_id)
evidence=Path("/evaluation-data")
raw=(evidence/candidate["path"]).read_bytes()
capture_hash=hashlib.sha256(raw).hexdigest()
user=get_user_model().objects.create_user(username="synthetic-reviewer")
EvaluationBudget.objects.create(call_limit=100,allocated_calls=3,output_token_limit=1000,allocated_output_tokens=100)
for n,status in (("1","COMPLETED"),("2","FAILED")):
    identifier=UUID(n*32)
    flow=UUID(("3" if n=="1" else "4")*32)
    run=EvaluationRun.objects.create(id=identifier,requested_by_id=user.pk,dataset_id=dataset_id,
        candidate_capture_id=capture_id,reference_capture_id=capture_id,
        status=status,error_code="EVALUATION_FAILED" if status=="FAILED" else "",
        prefect_flow_run_id=flow,execution_mode="replay",
        evaluation_run_id="a"*32 if status=="COMPLETED" else "",
        summary={"completed":True} if status=="COMPLETED" else {})
    root=Path("/results")/str(identifier)
    (root/"evaluation").mkdir(parents=True)
    marker={"request_id":str(identifier),"dataset_id":dataset_id,"prefect_flow_run_id":str(flow),
        "candidate_capture_id":capture_id,"reference_capture_id":capture_id,
        "execution_mode":"replay","live_config":{},"reference_config":{},"recovery_config":{},
        "execution_spec":{},"execution_spec_sha256":""}
    (root/"request.json").write_text(json.dumps(marker))
    manifest={"status":"failed","stage":"publish","evaluator_version":read_release()["evaluation"]["version"],
        "execution_spec_sha256":"", "model_api_calls":0,"fixture_sha256":dataset["fixture_sha256"],
        "capture_sha256":capture_hash,
        "reference_capture_sha256":capture_hash}
    if status=="COMPLETED":
        comparison={"schema_version":2,"scope":"fixed-answer-context-only","retrieval_evaluated":False,
            "evaluation_run_id":"a"*32,"reference_run_id":"b"*32,"fixture_sha256":dataset["fixture_sha256"],
            "case_ids":dataset["case_ids"],"current":{"completed":True},"reference":{"completed":True},
            "candidate_execution":{"run_id":"a"*32,"capture_sha256":capture_hash},
            "reference_execution":{"run_id":"b"*32,"capture_sha256":capture_hash}}
        comparison_raw=json.dumps(comparison).encode()
        html=b"<html>synthetic legacy report</html>"
        (root/"evaluation/comparison.json").write_bytes(comparison_raw)
        (root/"evaluation/report.html").write_bytes(html)
        manifest.update(status="completed",stage="completed",scope="fixed-answer-context-only",
            evaluation_run_id="a"*32,reference_run_id="b"*32,
            artifact_sha256={"report.html":hashlib.sha256(html).hexdigest(),
                             "comparison.json":hashlib.sha256(comparison_raw).hexdigest()})
    (root/"evaluation/manifest.json").write_text(json.dumps(manifest))
"""
VERIFY = r"""
import os
from pathlib import Path
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()
from apps.evaluations.models import EvaluationArtifact, EvaluationBudget, EvaluationRun
from apps.evaluations.reviews import review_material
from apps.evaluations.services import read_result
completed=EvaluationRun.objects.get(status="COMPLETED")
failed=EvaluationRun.objects.get(status="FAILED")
assert (Path('/results')/str(completed.id)/'evaluation'/'report.html').is_file()
assert read_result(completed)[1]["completed"] is True
assert review_material(completed)["cases"]
assert failed.status == "FAILED"
assert EvaluationArtifact.objects.count() >= 5
budget=EvaluationBudget.objects.get(pk=1)
assert budget.allocated_calls == 3 and budget.allocated_output_tokens == 100
"""


@unittest.skipUnless(MYSQL_IMAGE and OPS_IMAGE, "Explicit isolated test images are required")
class UpgradeMySQLIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.owner = os.environ.get("GOVBIZ_SYNTHETIC_OWNER") or uuid4().hex
        if not re.fullmatch(r"[a-f0-9]{32}", self.owner):
            raise ValueError("Invalid synthetic owner")
        self.name = "govbiz-synthetic-upgrade-" + self.owner
        self.volume = "synthetic" + self.owner[:12] + "_ops-results"
        self.ids = []
        self.extra_volumes = []
        self.password = secrets.token_hex(32)
        self.env = dict(os.environ)
        self.env["MYSQL_ROOT_PASSWORD"] = self.password
        self.env["WSLENV"] = "MYSQL_ROOT_PASSWORD/w"
        self.private = tempfile.TemporaryDirectory(
            prefix="govbiz-upgrade-test-",
            dir=os.environ.get("GOVBIZ_SYNTHETIC_PRIVATE_DIR", Path.home()),
        )
        self.addCleanup(self.private.cleanup)
        parent = os.environ.get("GOVBIZ_SYNTHETIC_EVIDENCE_ROOT") or (
            "/mnt/c/Users/playdata2/GovBiz/.tmp-codex"
            if os.environ.get("WSL_DISTRO_NAME")
            else "/tmp"
        )
        self.evidence = tempfile.TemporaryDirectory(prefix="govbiz-upgrade-evidence-", dir=parent)
        self.addCleanup(self.evidence.cleanup)
        self.addCleanup(self.cleanup_resources)
        run(
            [
                "docker",
                "volume",
                "create",
                "--label",
                "ai.govbiz.synthetic=" + self.owner,
                "--opt",
                "type=tmpfs",
                "--opt",
                "device=tmpfs",
                "--opt",
                "o=mode=0755,size=16m",
                self.volume,
            ]
        )
        mysql = (
            run(
                [
                    "docker",
                    "create",
                    "--pull=never",
                    "--network=none",
                    "--log-driver=none",
                    "--label",
                    "ai.govbiz.synthetic=" + self.owner,
                    "--memory=512m",
                    "--pids-limit=128",
                    "--tmpfs=/var/lib/mysql:rw,nosuid,size=384m",
                    "--env",
                    "MYSQL_ROOT_PASSWORD",
                    "--env",
                    "MYSQL_DATABASE=govbiz_ops_llmops",
                    MYSQL_IMAGE,
                    "--mysqlx=0",
                    "--performance-schema=OFF",
                    "--innodb-buffer-pool-size=64M",
                    "--skip-log-bin",
                ],
                env=self.env,
            )
            .decode()
            .strip()
        )
        if not re.fullmatch(r"[a-f0-9]{64}", mysql):
            raise ValueError("Invalid synthetic MySQL identity")
        self.mysql = mysql
        self.ids.append(mysql)
        run(["docker", "start", mysql])
        deadline = time.monotonic() + 90
        while True:
            try:
                self.query("SELECT VERSION();")
                break
            except (RuntimeError, OSError) as error:
                if "WSL transport" in str(error):
                    raise
                if time.monotonic() >= deadline:
                    raise
                time.sleep(1)
        self.image = (
            run(
                ["docker", "image", "inspect", OPS_IMAGE, "--format", "{{.Id}}"],
                timeout=60,
            )
            .decode()
            .strip()
        )
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", self.image):
            raise ValueError("Invalid synthetic Ops image identity")
        self.init_schema()
        self.query(
            "INSERT INTO evaluations_evaluationadmission (id, accepting, version, updated_at) "
            "VALUES (1, 0, 1, NOW());"
        )
        self.prepare_synthetic_evidence()
        keeper = (
            run(
                [
                    "docker",
                    "create",
                    "--pull=never",
                    "--network=none",
                    "--log-driver=none",
                    "--label",
                    "ai.govbiz.synthetic=" + self.owner,
                    "--user=0:0",
                    "--mount",
                    "type=volume,src=" + self.volume + ",dst=/keep,readonly",
                    "--entrypoint",
                    "python",
                    self.image,
                    "-c",
                    "import time;time.sleep(86400)",
                ]
            )
            .decode()
            .strip()
        )
        if not re.fullmatch(r"[a-f0-9]{64}", keeper):
            raise ValueError("Invalid synthetic volume keeper")
        self.ids.append(keeper)
        run(["docker", "start", keeper])
        self.run_app(SEED, writable=True)

    def prepare_synthetic_evidence(self):
        source = runner.ROOT / "evaluation/answer-history"
        names = ("fixture.json", "runs/fixed-context-20260907-index-v1/capture.json")
        fixture = json.loads((source / names[0]).read_text(encoding="utf-8"))
        if fixture.get("dataType") != "synthetic":
            raise ValueError("Only the repository synthetic fixture is allowed")
        for name in names:
            target = Path(self.evidence.name) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / name, target)
        self.docker_evidence = self.evidence.name
        if os.environ.get("WSL_DISTRO_NAME"):
            self.docker_evidence = (
                run(["wslpath", "-w", self.evidence.name]).decode().strip().replace("\\", "/")
            )

    def run_app(self, code, *, writable=False):
        env = dict(self.env)
        env.update(
            DJANGO_SECRET_KEY="synthetic-django",
            DB_NAME="govbiz_ops_llmops",
            DB_USER="root",
            DB_PASSWORD=self.password,
            DB_HOST="127.0.0.1",
            DB_PORT="3306",
            LLMOPS_RESULTS_DIR="/results",
            LLMOPS_EVIDENCE_DIR="/evaluation-data",
        )
        names = (
            "DJANGO_SECRET_KEY",
            "DB_NAME",
            "DB_USER",
            "DB_PASSWORD",
            "DB_HOST",
            "DB_PORT",
            "LLMOPS_RESULTS_DIR",
            "LLMOPS_EVIDENCE_DIR",
        )
        env["WSLENV"] = ":".join(name + "/w" for name in names)
        args = [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--network=container:" + self.mysql,
            "--log-driver=none",
            "--label",
            "ai.govbiz.synthetic=" + self.owner,
            "--user=0:0",
            "--mount",
            "type=volume,src=" + self.volume + ",dst=/results" + ("" if writable else ",readonly"),
            "--mount",
            "type=bind,src=" + self.docker_evidence + ",dst=/evaluation-data,readonly",
        ]
        for name in names:
            args += ["--env", name]
        args += ["--entrypoint", "python", self.image, "-B", "-c", code]
        run(args, env=env, timeout=180)

    def query(self, sql):
        return (
            run(
                [
                    "docker",
                    "exec",
                    "-i",
                    self.mysql,
                    "sh",
                    "-c",
                    (
                        'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql --protocol=TCP '
                        "--host=127.0.0.1 --user=root --default-character-set=utf8mb4 "
                        "--batch --raw --skip-column-names govbiz_ops_llmops"
                    ),
                ],
                data=sql.encode(),
                timeout=60,
            )
            .decode()
            .strip()
        )

    def init_schema(self):
        env = dict(self.env)
        env.update(
            DJANGO_SECRET_KEY="synthetic-django",
            DB_NAME="govbiz_ops_llmops",
            DB_USER="root",
            DB_PASSWORD=self.password,
            DB_HOST="127.0.0.1",
            DB_PORT="3306",
        )
        names = (
            "DJANGO_SECRET_KEY",
            "DB_NAME",
            "DB_USER",
            "DB_PASSWORD",
            "DB_HOST",
            "DB_PORT",
        )
        env["WSLENV"] = ":".join(name + "/w" for name in names)
        base = [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--network=container:" + self.mysql,
            "--log-driver=none",
            "--label",
            "ai.govbiz.synthetic=" + self.owner,
        ]
        for name in names:
            base += ["--env", name]
        base += ["--entrypoint", "python", self.image, "-B", "manage.py", "migrate"]
        run([*base, "--noinput"], env=env, timeout=180)
        run([*base, "evaluations", "0039", "--noinput"], env=env, timeout=180)

    def cleanup_resources(self):
        for suffix in ("", ".cleanup-preview", ".cutover-inspect"):
            intent = Path(self.private.name) / ("backup" + suffix + ".migration-intent")
            if not intent.is_file():
                continue
            record = helper._read(intent, b"a" * 64)
            name = record.get("name")
            if name == "govbiz-upgrade-" + record.get("owner", ""):
                result = subprocess.run(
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
                if result.returncode == 0 and result.stdout.decode().strip() == record["owner"]:
                    run(["docker", "rm", "--force", name])
        for item in reversed(self.ids):
            labels = json.loads(run(["docker", "inspect", item]))[0]["Config"]["Labels"]
            if labels.get("ai.govbiz.synthetic") != self.owner:
                raise ValueError("Synthetic container ownership changed")
            run(["docker", "rm", "--force", "--volumes", item])
        labels = json.loads(run(["docker", "volume", "inspect", self.volume]))[0]["Labels"]
        if labels.get("ai.govbiz.synthetic") != self.owner:
            raise ValueError("Synthetic volume ownership changed")
        run(["docker", "volume", "rm", self.volume])
        for name in reversed(self.extra_volumes):
            labels = json.loads(run(["docker", "volume", "inspect", name]))[0]["Labels"]
            if labels.get("ai.govbiz.synthetic") != self.owner:
                raise ValueError("Synthetic volume ownership changed")
            run(["docker", "volume", "rm", name])

    def prepare_handoff_sources(self):
        """Synthetic actual holders; global writer discovery remains a test substitute."""
        project = self.volume.removesuffix("_ops-results")
        prefect_volume = project + "_prefect-data"
        run(
            [
                "docker",
                "volume",
                "create",
                "--label",
                "ai.govbiz.synthetic=" + self.owner,
                "--opt",
                "type=tmpfs",
                "--opt",
                "device=tmpfs",
                "--opt",
                "o=mode=0755,size=16m",
                prefect_volume,
            ]
        )
        self.extra_volumes.append(prefect_volume)

        def create_holder(service, args, *, start=False):
            ident = (
                run(
                    [
                        "docker",
                        "create",
                        "--pull=never",
                        "--network=none",
                        "--log-driver=none",
                        "--label",
                        "ai.govbiz.synthetic=" + self.owner,
                        *args,
                        "--entrypoint",
                        "python",
                        self.image,
                        "-c",
                        "import time;time.sleep(86400)",
                    ]
                )
                .decode()
                .strip()
            )
            if not re.fullmatch(r"[a-f0-9]{64}", ident):
                raise ValueError("Invalid synthetic holder identity")
            self.ids.append(ident)
            if start:
                run(["docker", "start", ident])
            return ident

        create_holder(
            "prefect-keeper",
            [
                "--mount",
                "type=volume,src=" + prefect_volume + ",dst=/keep,readonly",
            ],
            start=True,
        )
        temp = tempfile.TemporaryDirectory(prefix="govbiz-prefect-test-")
        self.addCleanup(temp.cleanup)
        db = sqlite3.connect(Path(temp.name) / "prefect.db")
        self.addCleanup(db.close)
        db.executescript(
            "CREATE TABLE deployment(id TEXT); CREATE TABLE deployment_schedule(active INTEGER);"
            "CREATE TABLE flow_run(id TEXT, state_type TEXT, parameters TEXT, deployment_id TEXT);"
            "CREATE TABLE flow_run_state(flow_run_id TEXT, type TEXT);"
        )
        deploy = "55555555-5555-5555-5555-555555555555"
        db.execute("INSERT INTO deployment VALUES(?)", (deploy,))
        db.execute("INSERT INTO deployment_schedule VALUES(0)")
        for digit, flow, state in (("1", "3", "COMPLETED"), ("2", "4", "FAILED")):
            run_id = str(UUID(digit * 32))
            flow_id = str(UUID(flow * 32))
            db.execute(
                "INSERT INTO flow_run VALUES(?,?,?,?)",
                (flow_id, state, json.dumps({"request_id": run_id}), deploy),
            )
            db.execute("INSERT INTO flow_run_state VALUES(?,?)", (flow_id, state))
        db.commit()
        data = io.BytesIO()
        volume.capture(Path(temp.name), data)
        volume_code = Path(volume.__file__).read_text(encoding="utf-8")
        code = (
            "import pathlib,sys; v={'__name__':'fixture'};exec("
            + repr(volume_code)
            + ",v);v['restore'](pathlib.Path('/var/lib/prefect'),sys.stdin.buffer)"
        )
        run(
            [
                "docker",
                "run",
                "--rm",
                "-i",
                "--pull=never",
                "--network=none",
                "--log-driver=none",
                "--label",
                "ai.govbiz.synthetic=" + self.owner,
                "--user=0:0",
                "--mount",
                "type=volume,src=" + prefect_volume + ",dst=/var/lib/prefect",
                "--entrypoint",
                "python",
                self.image,
                "-B",
                "-c",
                code,
            ],
            data=data.getvalue(),
        )
        db.close()

        evidence = [
            "--mount",
            "type=bind,src=" + self.docker_evidence + ",dst=/evaluation-data,readonly",
        ]
        ops_service = create_holder(
            "ops-service",
            evidence
            + [
                "--env",
                "DJANGO_SECRET_KEY=synthetic-django",
                "--env",
                "DB_NAME=govbiz_ops_llmops",
                "--env",
                "DB_USER=root",
                "--env",
                "DB_PASSWORD=" + self.password,
                "--env",
                "DB_HOST=ops-mysql",
                "--env",
                "DB_PORT=3306",
                "--env",
                "LLMOPS_EVIDENCE_DIR=/evaluation-data",
            ],
        )
        sync = create_holder("ops-sync", evidence)
        source_runner = create_holder(
            "evaluation-runner",
            [
                "--mount",
                "type=volume,src=" + self.volume + ",dst=/results",
            ],
        )
        prefect = create_holder(
            "prefect",
            [
                "--mount",
                "type=volume,src=" + prefect_volume + ",dst=/var/lib/prefect",
            ],
        )
        ids = {
            "ops-service": ops_service,
            "ops-sync": sync,
            "evaluation-runner": source_runner,
            "prefect": prefect,
            "ops-mysql": self.mysql,
        }

        def inspect(_project, identities, _results, _prefect):
            if identities != ids:
                raise ValueError("Unexpected synthetic source identity")
            source = {}
            for name, ident in ids.items():
                source[name] = json.loads(run(["docker", "inspect", ident]))[0]
                if name in {"evaluation-runner", "prefect", "ops-mysql"}:
                    source[name]["_maintenance_volume_fingerprint"] = {"name": name}
            return source

        return project, prefect_volume, ids, inspect

    def test_verified_backup_and_migration_share_synthetic_frozen_boundary(self):
        project, prefect_volume, ids, inspect = self.prepare_handoff_sources()
        source = inspect(project, ids, self.volume, prefect_volume)
        key = Path(self.private.name) / "key"
        key.write_bytes(b"a" * 64)
        key.chmod(0o600)
        output = Path(self.private.name) / "backup"
        if os.environ.get("WSL_DISTRO_NAME"):
            fs = os.statvfs("/mnt/c")
            free = fs.f_bavail * fs.f_frsize
        else:
            fs = os.statvfs(self.private.name)
            free = fs.f_bavail * fs.f_frsize
        # Synthetic inspection replaces global-writer/volume-option guards; the
        # isolated container injects its own checked free space instead of WSL C:.
        # Actual Docker volumes, MySQL, encryption, restore and migration still run.
        with (
            # External Docker source is verified separately in the dedicated integration.
            patch.object(
                external, "copy_and_verify", return_value={"status": "VERIFIED", "archive_bytes": 1}
            ),
            patch.object(runner, "uuid4", return_value=UUID(self.owner)),
            patch.object(handoff.capture, "host_c_free_bytes", return_value=free),
            patch.object(handoff, "UPGRADE_HANDOFF_VERIFIED", True),
            patch.object(runner, "UPGRADE_EXECUTION_VERIFIED", True),
            patch.object(operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(cleanup, "CLEANUP_HELPER_VERIFIED", True),
            patch.object(quiet, "inspect_source", side_effect=inspect),
        ):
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
                external_copy={"synthetic": True},
            )
            # Compose commit proof is not implemented yet; only this boundary
            # is substituted. State inspection, signatures and MySQL are real.
            with (
                patch.object(cutover, "CUTOVER_PROOF_VERIFIED", True),
                patch.object(cutover, "_committed"),
                patch.object(cutover, "_context", return_value=source),
            ):
                proof_options = dict(
                    image=self.image,
                    project=project,
                    identities=ids,
                    results_volume=self.volume,
                    prefect_volume=prefect_volume,
                    source=source,
                    query=self.query,
                    archive=output,
                    key_file=key,
                )
                original_write = helper._write

                def lost_proof_reply(path, signing_key, payload):
                    if str(path).endswith(".cutover-proof"):
                        raise ValueError("synthetic proof publication failure")
                    return original_write(path, signing_key, payload)

                with patch.object(helper, "_write", side_effect=lost_proof_reply):
                    with self.assertRaisesRegex(ValueError, "publication failure"):
                        cutover.issue_cutover(**proof_options)
                inspection_path = Path(str(output) + ".cutover-inspect.migration-helper")
                inspection_id = helper._read(inspection_path, b"a" * 64)["id"]
                issued = cutover.issue_cutover(**proof_options)
                self.assertEqual(helper._read(inspection_path, b"a" * 64)["id"], inspection_id)
                self.assertEqual(issued["status"], "VERIFIED")
                proof = Path(str(output) + ".cutover-proof")
                cutover.verify_cutover(proof, **proof_options)
                self.query("UPDATE evaluations_evaluationbudget SET call_limit=call_limit+1;")
                # Legitimate later budget changes do not invalidate the signed cutover.
                cutover.verify_cutover(proof, **proof_options)
        self.assertEqual(report["status"], "VERIFIED")
        self.assertEqual(report["migration"]["completed"], 1)
        self.assertEqual(report["html_cleanup_preview"]["eligible"], 1)
        self.assertFalse(report["html_cleanup_preview"]["deletion_supported"])
        self.assertTrue(output.is_file())
        self.run_app(VERIFY)

    def test_fixed_helper_preserves_completed_review_and_recoverable_failure(self):
        evidence = self.docker_evidence
        source = {
            "Config": {
                "Env": [
                    "DJANGO_SECRET_KEY=synthetic-django",
                    "DB_NAME=govbiz_ops_llmops",
                    "DB_USER=root",
                    "DB_PASSWORD=" + self.password,
                ]
            },
            "Mounts": [
                {
                    "Destination": "/evaluation-data",
                    "Type": "bind",
                    "Source": evidence,
                    "RW": False,
                }
            ],
        }
        original_run = runner.storage.run
        diagnostic = []

        def classify_start(args, **kwargs):
            if args[:3] == ["docker", "start", "--attach"]:
                result = subprocess.run(
                    args,
                    capture_output=True,
                    timeout=kwargs.get("timeout", 900),
                    check=False,
                )
                if result.returncode:
                    errors = re.findall(
                        rb"(?m)^([A-Za-z]+(?:Error|Exception))(?::|$)", result.stderr
                    )
                    lines = re.findall(rb'File "<string>", line ([0-9]+)', result.stderr)
                    diagnostic.append(
                        (
                            result.returncode,
                            [x.decode() for x in errors[-2:]],
                            [int(x) for x in lines[-3:]],
                        )
                    )
                    raise ValueError("Synthetic helper exited unsuccessfully")
                return result.stdout
            return original_run(args, **kwargs)

        with (
            patch.object(runner, "UPGRADE_EXECUTION_VERIFIED", True),
            patch.object(operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(runner.storage, "run", side_effect=classify_start),
        ):
            try:
                report = runner.run_migration(
                    Path(self.private.name) / "backup",
                    b"a" * 64,
                    self.image,
                    self.mysql,
                    self.volume,
                    source,
                    self.query,
                    defer_success=False,
                )
            except ValueError:
                if diagnostic:
                    print("Synthetic migration failure (exit, types, lines):", diagnostic)
                raise
        self.assertEqual(report["status"], "VERIFIED")
        self.assertEqual(report["completed"], 1)
        self.assertGreaterEqual(report["copied_files"], 5)
        database_before = cutover._db_fingerprint(self.query)
        state = cutover._inspect_state(
            Path(self.private.name) / "backup",
            b"a" * 64,
            self.image,
            {"ops-mysql": self.mysql},
            self.volume,
            {"ops-service": source},
            self.query,
        )
        self.assertEqual(state["state_sha256"], report["state_sha256"])
        self.assertEqual(state["runs"], report["runs"])
        self.assertEqual(cutover._db_fingerprint(self.query), database_before)
        self.run_app(VERIFY)
        self.assertEqual(
            self.query(
                "SELECT COUNT(*) FROM evaluations_evaluationartifactimportproof WHERE complete=1;"
            ),
            "1",
        )
