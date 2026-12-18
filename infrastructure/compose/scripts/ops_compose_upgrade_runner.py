"""Guarded, one-shot migration helper for a stopped Compose installation.

No CLI enables this path. The operational guard stays closed until image provenance,
full lifecycle and real-MySQL recovery have passed independent verification.
"""

import hashlib
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from infrastructure.compose.scripts import ops_compose_maintenance_operation as operation
from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper
from infrastructure.compose.scripts.ops_compose_cutover_state import STATE_CODE

storage = helper.storage
UPGRADE_EXECUTION_VERIFIED = True
ROOT = Path(__file__).resolve().parents[3]
OPS_FILES = (
    "apps/evaluations/artifact_store.py",
    "apps/evaluations/artifact_views.py",
    "apps/evaluations/budget.py",
    "apps/evaluations/budget_admin_views.py",
    "apps/evaluations/budget_cleanup.py",
    "apps/evaluations/budget_reporting.py",
    "apps/evaluations/dashboard.py",
    "apps/evaluations/management/commands/bootstrap_local_reviews.py",
    "apps/evaluations/management/commands/migrate_evaluation_artifacts.py",
    "apps/evaluations/migrations/0040_evaluation_artifacts.py",
    "apps/evaluations/migrations/0041_artifact_backup_proof.py",
    "apps/evaluations/migrations/0042_evaluation_judge_resume.py",
    "apps/evaluations/migrations/0043_artifact_result_verified.py",
    "apps/evaluations/migrations/0044_remove_daily_budget.py",
    "apps/evaluations/migrations/0045_remove_incremental_tokens.py",
    "apps/evaluations/migrations/0046_remove_judge_resume.py",
    "apps/evaluations/migrations/0047_prompt_experiments.py",
    "apps/evaluations/models.py",
    "apps/evaluations/reviews.py",
    "apps/evaluations/services.py",
    "apps/evaluations/urls.py",
    "apps/evaluations/usage_correction.py",
    "apps/evaluations/views.py",
)
ENV_NAMES = ("DJANGO_SECRET_KEY", "DB_NAME", "DB_USER", "DB_PASSWORD")

# Injected into the image-side driver. Completed proof is never modified.
RESUME_CODE = r"""
def verify_completed_import(importer, proof):
    previous = importer._previous_inventory(proof)
    root, files, html_proofs, report = importer.inventory("/results")
    invalid = report.get("html_unverified", {})
    current = sorted(
        ({"run_id": item.run_id.hex, "name": item.name, "sha256": item.sha256,
          "byte_size": item.byte_size} for item in files),
        key=lambda item: (item["run_id"], item["name"]),
    )
    if (current != previous or report.get("unmanaged_root_entries") != 0
        or report.get("completed_runs_missing_required_files") != 0
        or invalid.get("missing") != 0 or invalid.get("invalid") != 0
        or importer._check_collisions(root, files) != len(files)
        or importer._check_proofs(html_proofs) != len(html_proofs)):
        raise SystemExit(10)
    _, after_files, after_proofs, after_report = importer.inventory(root)
    if (after_files != files or after_proofs != html_proofs or after_report != report
        or importer._check_collisions(root, after_files) != len(after_files)
        or importer._check_proofs(after_proofs) != len(after_proofs)):
        raise SystemExit(11)
    return {"migration_proof_complete": True, "copied_files": 0}
"""

# Executed inside the pinned Ops image. Only aggregate status is returned; input,
# answers, tokens and SQL errors remain in the private container process.
DRIVER = (
    r"""
import hashlib, io, json, os
from pathlib import Path

expected = json.loads(os.environ["GOVBIZ_UPGRADE_FILE_HASHES"])
if not isinstance(expected, dict) or not expected:
    raise SystemExit(2)
for name, digest in expected.items():
    path = Path("/app") / name
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise SystemExit(3)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

allowed = {
    ("evaluations", "0040_evaluation_artifacts"),
    ("evaluations", "0041_artifact_backup_proof"),
    ("evaluations", "0042_evaluation_judge_resume"),
    ("evaluations", "0043_artifact_result_verified"),
    ("evaluations", "0044_remove_daily_budget"),
    ("evaluations", "0045_remove_incremental_tokens"),
    ("evaluations", "0046_remove_judge_resume"),
    ("evaluations", "0047_prompt_experiments"),
}
executor = MigrationExecutor(connection)
plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
if any(backwards or (migration.app_label, migration.name) not in allowed
       for migration, backwards in plan):
    raise SystemExit(4)
call_command("migrate", interactive=False, verbosity=0, stdout=io.StringIO())

"""
    + STATE_CODE
    + RESUME_CODE
    + r"""
before = cutover_state()
with connection.cursor() as cursor:
    cursor.execute("SHOW TABLES")
    tables = [row[0] for row in cursor.fetchall()]
    excluded = {"django_migrations", "django_content_type", "auth_permission",
                "evaluations_evaluationartifact", "evaluations_evaluationartifactwriter",
                "evaluations_evaluationartifactimportproof",
                "evaluations_evaluationlegacyreportverification",
                "evaluations_evaluationjudgeresume"}
    stable = [name for name in tables if name not in excluded]
    if any(not name.replace("_", "").isalnum() for name in stable):
        raise SystemExit(5)
    def checksums():
        result = {}
        for name in sorted(stable):
            cursor.execute("CHECKSUM TABLE `" + name + "`")
            row = cursor.fetchone()
            if not row or row[1] is None:
                raise SystemExit(6)
            result[name] = row[1]
        return result
    initial = checksums()
    out = io.StringIO()
    call_command("migrate_evaluation_artifacts", source_dir="/results", stdout=out)
    preview = json.loads(out.getvalue())
    invalid = preview.get("html_unverified", {})
    if (preview.get("completed_runs_missing_required_files") != 0
        or preview.get("unmanaged_root_entries") != 0
        or invalid.get("missing") != 0 or invalid.get("invalid") != 0):
        raise SystemExit(7)
    from django.db import transaction
    from apps.evaluations.management.commands import migrate_evaluation_artifacts as importer
    from apps.evaluations.models import EvaluationArtifactImportProof
    with transaction.atomic():
        importer._require_paused()
        proof = EvaluationArtifactImportProof.objects.select_for_update().filter(pk=1).first()
        report = verify_completed_import(importer, proof) if proof and proof.complete else None
    if report is None:
        out = io.StringIO()
        call_command("migrate_evaluation_artifacts", source_dir="/results", apply=True, stdout=out)
        report = json.loads(out.getvalue())
    if report.get("migration_proof_complete") is not True or checksums() != initial:
        raise SystemExit(8)
if cutover_state() != before:
    raise SystemExit(9)
print(json.dumps({"status":"VERIFIED", "completed":before["completed"],
                  "copied_files":report.get("copied_files",0),
                  "state_sha256":before["state_sha256"], "runs":before["runs"]}))
"""
)


def _file_hashes():
    base = ROOT / "backend/ops-service"
    hashes = {}
    for name in OPS_FILES:
        path = base / name
        if not path.is_file() or path.is_symlink():
            raise ValueError("Required Ops release source is unavailable")
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def run_migration(
    output,
    key,
    image,
    mysql_identity,
    results_volume,
    source,
    query,
    *,
    defer_success=True,
):
    """Run only the fixed image-verified migration while callers keep all writers stopped."""
    if not UPGRADE_EXECUTION_VERIFIED or not operation.SYNC_RECOVERY_VERIFIED:
        raise ValueError("Migration handoff remains disabled until independently verified")
    if (
        not isinstance(image, str)
        or not re.fullmatch(r"sha256:[a-f0-9]{64}", image)
        or not isinstance(mysql_identity, str)
        or not re.fullmatch(r"[a-f0-9]{64}", mysql_identity)
        or not isinstance(results_volume, str)
        or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*_ops-results", results_volume)
    ):
        raise ValueError("Invalid immutable migration target")
    entries = source.get("Config", {}).get("Env", [])
    values = dict(item.split("=", 1) for item in entries if "=" in item)
    mounts = [
        item for item in source.get("Mounts", []) if item.get("Destination") == "/evaluation-data"
    ]
    if (
        len(mounts) != 1
        or mounts[0].get("Type") != "bind"
        or mounts[0].get("RW") is not False
        or any(
            isinstance(item.get("Destination"), str)
            and item["Destination"].startswith("/evaluation-data/")
            for item in source.get("Mounts", [])
        )
    ):
        raise ValueError("Expected read-only evaluation evidence mount is missing")
    evidence_source = helper.quiet._host_path(mounts[0].get("Source"))
    if "," in evidence_source or "\n" in evidence_source:
        raise ValueError("Unsupported evaluation evidence source")
    if any(not values.get(name) for name in ENV_NAMES):
        raise ValueError("Required source database configuration is unavailable")
    env = dict(os.environ)
    env.update({name: values[name] for name in ENV_NAMES})
    env.update(
        {
            "DB_HOST": "127.0.0.1",
            "DB_PORT": "3306",
            "LLMOPS_RESULTS_DIR": "/results",
            "LLMOPS_EVIDENCE_DIR": "/evaluation-data",
            "GOVBIZ_UPGRADE_FILE_HASHES": json.dumps(_file_hashes(), sort_keys=True),
        }
    )
    if env.get("WSL_DISTRO_NAME"):
        # docker.exe is a Windows process; pass only the intended values across WSL.
        names = (
            *ENV_NAMES,
            "DB_HOST",
            "DB_PORT",
            "LLMOPS_RESULTS_DIR",
            "LLMOPS_EVIDENCE_DIR",
            "GOVBIZ_UPGRADE_FILE_HASHES",
        )
        prior = [item for item in env.get("WSLENV", "").split(":") if item]
        prior = [item for item in prior if item.split("/", 1)[0] not in names]
        env["WSLENV"] = ":".join([*prior, *(name + "/w" for name in names)])
    owner = uuid4().hex
    helper.write_intent(output, key, owner, image)
    args = [
        "docker",
        "create",
        "--pull=never",
        "--name",
        "govbiz-upgrade-" + owner,
        "--label",
        "ai.govbiz.migration-owner=" + owner,
        "--network",
        "container:" + mysql_identity,
        "--log-driver=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--tmpfs=/tmp:rw,nosuid,nodev,size=32m",
        "--user=10001:10001",
        "--mount",
        "type=volume,src=" + results_volume + ",dst=/results,readonly",
        "--mount",
        "type=bind,src=" + evidence_source + ",dst=/evaluation-data,readonly",
    ]
    for name in (
        *ENV_NAMES,
        "DB_HOST",
        "DB_PORT",
        "LLMOPS_RESULTS_DIR",
        "LLMOPS_EVIDENCE_DIR",
        "GOVBIZ_UPGRADE_FILE_HASHES",
    ):
        args.extend(["--env", name])
    args.extend(["--entrypoint", "python", image, "-B", "-c", DRIVER])
    identity = storage.run(args, env=env, timeout=60).decode("ascii").strip()
    if not re.fullmatch(r"[a-f0-9]{64}", identity):
        raise ValueError("Migration helper identity is uncertain; writers remain stopped")
    helper.write_identity(output, key, owner, identity)
    try:
        raw = storage.run(["docker", "start", "--attach", identity], timeout=900)
    finally:
        # A lost start reply or a live DB session must prevent writer restoration.
        helper.require_stopped(output, key, query, mysql_identity)
    if len(raw) > 4096:
        raise ValueError("Migration report exceeds limit")
    report = json.loads(raw)
    if (
        not isinstance(report, dict)
        or set(report) != {"status", "completed", "copied_files", "state_sha256", "runs"}
        or report["status"] != "VERIFIED"
        or type(report["completed"]) is not int
        or type(report["copied_files"]) is not int
        or type(report["runs"]) is not int
        or not isinstance(report["state_sha256"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", report["state_sha256"])
        or min(report["completed"], report["copied_files"], report["runs"]) < 0
        or report["completed"] > report["runs"]
    ):
        raise ValueError("Migration verification did not complete")
    if not defer_success:
        helper.write_success(output, key, report)
        helper.require_settled(output, key, query, mysql_identity)
    return report
