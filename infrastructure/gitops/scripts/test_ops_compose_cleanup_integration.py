"""Synthetic MySQL and named-volume preview with two source guard substitutes."""

import io
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import ops_compose_cleanup_runner as runner
import ops_compose_html_cleanup as cleanup
import ops_compose_maintenance_capture as capture
import ops_compose_maintenance_links as links
import ops_compose_maintenance_operation as operation
import ops_compose_maintenance_restore as restore
import ops_compose_maintenance_sections as sections
import ops_compose_maintenance_stream as stream
import ops_compose_maintenance_volume as volume
import ops_compose_upgrade_helper as helper
from test_ops_compose_maintenance_integration import run

MYSQL = os.environ.get("OPS_COMPOSE_MAINTENANCE_MYSQL_IMAGE")
OPS = os.environ.get("OPS_COMPOSE_CLEANUP_OPS_IMAGE")


def diagnostic_results_stream(image, owner):
    """Classify disposable source creation failures without printing private output."""
    original = capture.storage.run

    def checked_run(args, **kwargs):
        is_source_create = args[:2] == ["docker", "create"] and any(
            part.startswith("--label=ai.govbiz.maintenance-source=") for part in args
        )
        if not is_source_create:
            return original(args, **kwargs)
        try:
            result = subprocess.run(args, capture_output=True, timeout=180, check=False)
        except subprocess.TimeoutExpired:
            raise RuntimeError("Synthetic source create failed: timeout") from None
        except OSError:
            raise RuntimeError("Synthetic source create failed: OS error") from None
        if result.returncode:
            detail = result.stderr.lower()
            categories = (
                (b"no such container", "missing container"),
                (b"permission denied", "permission denied"),
                (b"argument list too long", "argument too long"),
                (b"no space left", "disk space"),
                (b"out of memory", "memory"),
                (b"cannot connect", "daemon unavailable"),
            )
            category = next((name for token, name in categories if token in detail), "other")
            raise RuntimeError(f"Synthetic source create failed: {category}")
        return result.stdout

    with patch.object(capture.storage, "run", side_effect=checked_run):
        yield from capture.container_stream(image, owner, "capture-results")


def diagnose_restore_method(method, stage):
    def wrapped(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except Exception as error:
            print(f"Synthetic restore {stage}: {type(error).__name__}", file=sys.stderr)
            raise

    return wrapped


@unittest.skipUnless(MYSQL and OPS, "Explicit isolated MySQL and Ops images are required")
class CleanupPreviewIntegrationTests(unittest.TestCase):
    def test_real_mysql_named_volume_and_authenticated_backup_preview(self):
        project = "cleanupsynthetic" + uuid4().hex[:12]
        volume_name = project + "_ops-results"
        secret = secrets.token_hex(32)
        env = {**os.environ, "MYSQL_ROOT_PASSWORD": secret, "DB_PASSWORD": secret}
        env["WSLENV"] = "MYSQL_ROOT_PASSWORD/w:DB_PASSWORD/w"
        containers = []
        created_volume = False
        private = tempfile.TemporaryDirectory(prefix="govbiz-cleanup-synthetic-")
        self.addCleanup(private.cleanup)
        root = Path(private.name)
        backup_dir = tempfile.TemporaryDirectory(prefix="govbiz-cleanup-private-", dir=Path.home())
        self.addCleanup(backup_dir.cleanup)
        directory = Path(backup_dir.name)
        key_file = directory / "key"
        key = secrets.token_hex(32).encode()
        key_file.write_bytes(key)
        key_file.chmod(0o600)
        archive = directory / "backup.enc"
        mysql_id = None
        try:
            result = (
                run(
                    [
                        "docker",
                        "volume",
                        "create",
                        "--label",
                        "ai.govbiz.synthetic=" + project,
                        "--opt",
                        "type=tmpfs",
                        "--opt",
                        "device=tmpfs",
                        "--opt",
                        "o=mode=0777,size=16m",
                        volume_name,
                    ]
                )
                .decode()
                .strip()
            )
            self.assertEqual(result, volume_name)
            created_volume = True
            mysql_id = (
                run(
                    [
                        "docker",
                        "create",
                        "--pull=never",
                        "--network=none",
                        "--memory=512m",
                        "--tmpfs=/var/lib/mysql:rw,nosuid,size=384m",
                        "--env",
                        "MYSQL_ROOT_PASSWORD",
                        "--env",
                        "MYSQL_DATABASE=govbiz_ops_llmops",
                        "--label",
                        "ai.govbiz.synthetic=" + project,
                        MYSQL,
                        "--mysqlx=0",
                        "--performance-schema=OFF",
                        "--innodb-buffer-pool-size=32M",
                        "--innodb-redo-log-capacity=16M",
                        "--skip-log-bin",
                    ],
                    env=env,
                )
                .decode()
                .strip()
            )
            containers.append(mysql_id)
            run(["docker", "start", mysql_id])
            query = capture.mysql_query(mysql_id, "govbiz_ops_llmops")
            deadline = time.monotonic() + 90
            while True:
                try:
                    query("SELECT 1;")
                    break
                except ValueError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(1)
            keeper = (
                run(
                    [
                        "docker",
                        "create",
                        "--pull=never",
                        "--network=none",
                        "--label",
                        "ai.govbiz.synthetic=" + project,
                        "--mount",
                        "type=volume,src=" + volume_name + ",dst=/keep,readonly",
                        "--entrypoint",
                        "python",
                        OPS,
                        "-c",
                        "import time;time.sleep(600)",
                    ]
                )
                .decode()
                .strip()
            )
            containers.append(keeper)
            run(["docker", "start", keeper])
            owner = (
                run(
                    [
                        "docker",
                        "create",
                        "--pull=never",
                        "--network=none",
                        "--label",
                        "ai.govbiz.synthetic=" + project,
                        "--mount",
                        "type=volume,src=" + volume_name + ",dst=/results",
                        "--entrypoint",
                        "python",
                        OPS,
                        "-c",
                        "pass",
                    ]
                )
                .decode()
                .strip()
            )
            containers.append(owner)
            app_env = [
                "--env",
                "DJANGO_SECRET_KEY=synthetic",
                "--env",
                "DB_NAME=govbiz_ops_llmops",
                "--env",
                "DB_USER=root",
                "--env",
                "DB_PASSWORD",
                "--env",
                "DB_HOST=127.0.0.1",
                "--env",
                "DB_PORT=3306",
                "--env",
                "LLMOPS_RESULTS_DIR=/results",
            ]
            seed = r"""
import hashlib,json,os
from pathlib import Path
from uuid import uuid4
os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings')
import django; django.setup()
from django.core.management import call_command
from django.contrib.auth import get_user_model
from apps.evaluations.models import (EvaluationAdmission, EvaluationArtifact,
    EvaluationArtifactImportProof, EvaluationLegacyReportVerification, EvaluationRun)
call_command('migrate',interactive=False,verbosity=0)
u=get_user_model().objects.create_user('synthetic')
r=EvaluationRun.objects.create(requested_by=u,dataset_id='fixture',status='COMPLETED')
h=b'<html>synthetic</html>'; dh=hashlib.sha256(h).hexdigest()
p=Path('/results')/str(r.pk)/'evaluation'; p.mkdir(parents=True); (p/'report.html').write_bytes(h)
m=json.dumps({'status':'completed','artifact_sha256':{'report.html':dh}}).encode()
dm=hashlib.sha256(m).hexdigest()
EvaluationArtifact.objects.create(run_id=r.pk,name='evaluation/manifest.json',content=m,sha256=dm,byte_size=len(m))
i=[{'run_id':r.pk.hex,'name':'evaluation/manifest.json','sha256':dm,'byte_size':len(m)}]
c=json.dumps(i,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()
EvaluationArtifactImportProof.objects.create(pk=1,complete=True,inventory=i,inventory_sha256=hashlib.sha256(c).hexdigest())
EvaluationLegacyReportVerification.objects.create(run_id=r.pk,manifest_sha256=dm,report_sha256=dh)
EvaluationAdmission.objects.create(pk=1,accepting=False,version=1)
"""
            run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "container:" + mysql_id,
                    "--mount",
                    "type=volume,src=" + volume_name + ",dst=/results",
                    *app_env,
                    "--entrypoint",
                    "python",
                    OPS,
                    "-B",
                    "-c",
                    seed,
                ],
                env=env,
                timeout=180,
            )
            mysql_image = (
                run(["docker", "image", "inspect", "--format", "{{.Id}}", MYSQL]).decode().strip()
            )
            ops_image = (
                run(["docker", "image", "inspect", "--format", "{{.Id}}", OPS]).decode().strip()
            )
            info, dump = capture.mysql_snapshot(mysql_id, mysql_image, "govbiz_ops_llmops")
            source_stream = diagnostic_results_stream(ops_image, owner)
            result_info, entries = capture.inspect_stream(source_stream, extract=True)
            evidence = root / "evidence"
            evidence.mkdir()
            prefect = root / "prefect"
            prefect.mkdir()
            with sqlite3.connect(prefect / "prefect.db") as db:
                db.executescript(
                    "CREATE TABLE deployment(id TEXT); "
                    "CREATE TABLE flow_run(id TEXT, state_type TEXT, "
                    "parameters TEXT, deployment_id TEXT); "
                    "CREATE TABLE flow_run_state(flow_run_id TEXT, type TEXT); "
                    "CREATE TABLE deployment_schedule(active INTEGER);"
                )
            pref = links.prefect_metadata(prefect)
            baseline = links.capture_links(query, pref, entries)
            streams = {}
            for name, path in (("evidence", evidence), ("prefect", prefect)):
                out = io.BytesIO()
                volume.capture(path, out)
                streams[name] = out.getvalue()
            source_stream = diagnostic_results_stream(ops_image, owner)
            streams["results"] = b"".join(source_stream)
            stores = {
                name: {
                    "stream_sha256": __import__("hashlib").sha256(raw).hexdigest(),
                    "stream_bytes": len(raw),
                }
                for name, raw in streams.items()
            }
            self.assertEqual(stores["results"]["stream_sha256"], result_info["stream_sha256"])
            metadata = {"schema_version": 1, "database": info, "stores": stores, "links": baseline}
            streams["metadata"] = json.dumps(metadata, sort_keys=True).encode()
            streams["mysql"] = dump

            def chunks(value):
                for offset in range(0, len(value), sections.CHUNK):
                    yield value[offset : offset + sections.CHUNK]

            def rechunk(source):
                for frame in source:
                    yield from chunks(frame)

            packed = sections.pack_sections(
                [(name, chunks(streams[name])) for name in sections.NAMES]
            )
            stream.seal_stream(rechunk(packed), key, archive, 16 * 1024 * 1024)
            ids = {name: "a" * 64 for name in runner.quiet.WRITER_SERVICES}
            ids["ops-mysql"] = mysql_id
            source = {name: {"State": {"Running": False}, "Image": ops_image} for name in ids}
            source["ops-mysql"]["Image"] = mysql_image
            source["ops-service"]["Config"] = {
                "Env": [
                    "DJANGO_SECRET_KEY=synthetic",
                    "DB_NAME=govbiz_ops_llmops",
                    "DB_USER=root",
                    "DB_PASSWORD=" + secret,
                ]
            }
            options = dict(
                output=archive,
                key=key,
                image=ops_image,
                project=project,
                identities=ids,
                results_volume=volume_name,
                prefect_volume=project + "_prefect-data",
                source=source,
                query=query,
                archive=archive,
                key_file=key_file,
                host_free_bytes=1024 * 1024 * 1024,
            )
            with (
                patch.object(runner, "CLEANUP_HELPER_VERIFIED", True),
                patch.object(operation, "SYNC_RECOVERY_VERIFIED", True),
                patch.object(runner.quiet, "inspect_source", return_value=source),
                patch.object(runner.quiet, "_check_volume_fingerprints"),
                patch.object(
                    restore._Targets,
                    "open_section",
                    diagnose_restore_method(restore._Targets.open_section, "open"),
                ),
                patch.object(
                    restore._Targets,
                    "write",
                    diagnose_restore_method(restore._Targets.write, "write"),
                ),
                patch.object(
                    restore._Targets,
                    "finish_section",
                    diagnose_restore_method(restore._Targets.finish_section, "finish"),
                ),
            ):
                plan = runner.preview_in_helper(**options)
            self.assertEqual(len(plan["eligible"]), 1)
            self.assertEqual(plan["eligible"][0]["category"], "completed_verified")
            self.assertEqual(plan["excluded"], 0)
            run_id = plan["eligible"][0]["run_id"]

            def report_command(action):
                code = (
                    "from pathlib import Path; p=Path('/results')/"
                    + repr(run_id)
                    + "/'evaluation'/'report.html'; "
                    + action
                )
                return run(
                    [
                        "docker",
                        "run",
                        "--rm",
                        "--network=none",
                        "--mount",
                        "type=volume,src=" + volume_name + ",dst=/results",
                        "--entrypoint",
                        "python",
                        OPS,
                        "-B",
                        "-c",
                        code,
                    ]
                ).strip()

            # The production image guard remains false; only this synthetic
            # process overrides it in memory after checking unchanged file hashes.
            synthetic_driver = runner.DRIVER.replace(
                "from django.core.management import call_command",
                "from apps.evaluations import legacy_html_cleanup_files as test_files\n"
                "test_files.IMAGE_CLEANUP_VERIFIED=True\n"
                "from django.core.management import call_command",
            )
            report_command("p.write_bytes(b'tampered synthetic')")
            failed_options = {**options, "output": directory / "tampered"}
            with (
                patch.object(runner, "CLEANUP_HELPER_VERIFIED", True),
                patch.object(operation, "SYNC_RECOVERY_VERIFIED", True),
                patch.object(cleanup, "HTML_CLEANUP_VERIFIED", True),
                patch.object(runner, "_require_cutover"),
                patch.object(runner, "DRIVER", synthetic_driver),
                patch.object(runner.quiet, "inspect_source", return_value=source),
                patch.object(runner.quiet, "_check_volume_fingerprints"),
                patch.object(
                    runner.helper, "require_stopped", wraps=runner.helper.require_stopped
                ) as stopped,
                self.assertRaises(ValueError),
            ):
                runner.cleanup_in_helper(
                    reviewed_plan=plan, cutover_proof="synthetic", **failed_options
                )
            stopped.assert_called_once()
            self.assertEqual(
                report_command("print(p.read_bytes().decode())"), b"tampered synthetic"
            )
            report_command("p.write_bytes(b'<html>synthetic</html>')")
            success_options = {**options, "output": directory / "removed"}
            with (
                patch.object(runner, "CLEANUP_HELPER_VERIFIED", True),
                patch.object(operation, "SYNC_RECOVERY_VERIFIED", True),
                patch.object(cleanup, "HTML_CLEANUP_VERIFIED", True),
                patch.object(runner, "_require_cutover"),
                patch.object(runner, "DRIVER", synthetic_driver),
                patch.object(runner.quiet, "inspect_source", return_value=source),
                patch.object(runner.quiet, "_check_volume_fingerprints"),
            ):
                result = runner.cleanup_in_helper(
                    reviewed_plan=plan, cutover_proof="synthetic", **success_options
                )
            self.assertEqual(result, {"status": "VERIFIED", "deleted": 1})
            self.assertEqual(report_command("print(p.exists())"), b"False")
        finally:
            for prefix in (archive, directory / "tampered", directory / "removed"):
                suffix = ".cleanup-preview" if prefix == archive else ".cleanup-apply"
                identity_file = Path(str(prefix) + suffix + ".migration-helper")
                if identity_file.exists():
                    evidence = helper._read(identity_file, key)
                    containers.append(evidence["id"])
            for identity in reversed(containers):
                if not identity or len(identity) != 64:
                    raise RuntimeError("Invalid synthetic container identity")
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
                if marker != project:
                    # The cleanup helper uses its own authenticated unique owner label.
                    item = json.loads(run(["docker", "inspect", identity]))[0]
                    owner_label = (item["Config"].get("Labels") or {}).get(
                        "ai.govbiz.migration-owner"
                    )
                    if not owner_label or item["Name"] != "/govbiz-upgrade-" + owner_label:
                        raise RuntimeError("Synthetic helper ownership changed")
                run(["docker", "rm", "--force", identity])
            if created_volume:
                marker = (
                    run(
                        [
                            "docker",
                            "volume",
                            "inspect",
                            "--format",
                            '{{index .Labels "ai.govbiz.synthetic"}}',
                            volume_name,
                        ]
                    )
                    .decode()
                    .strip()
                )
                if marker != project:
                    raise RuntimeError("Synthetic volume ownership changed")
                run(["docker", "volume", "rm", volume_name])
