"""로컬 DB의 스키마를 확인하고 선택한 경우에만 공유 검토 이력을 적재한다."""

import hashlib
import json
from pathlib import Path, PurePosixPath
from uuid import UUID

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import serializers
from django.core.management import BaseCommand, CommandError, call_command
from django.db import connection, transaction

from apps.evaluations.execution_spec import digest
from apps.evaluations.models import (
    EvaluationArtifact,
    EvaluationArtifactImportProof,
    EvaluationBaseline,
    EvaluationLegacyReportVerification,
    EvaluationRun,
)
from apps.evaluations.quality import _PREVIOUS_POLICY, assessment_inputs, quality_pass
from apps.evaluations.quality_policy import POLICY, judge
from apps.evaluations.review_eligibility import current_approval
from apps.evaluations.reviews import review_material
from apps.evaluations.services import read_result
from apps.health.schema import schema_is_ready

SEED_DIR = Path(__file__).resolve().parents[2] / "seed" / "official-v3"
MODELS = {
    "evaluations.evaluationrun",
    "evaluations.evaluationcasereview",
    "evaluations.evaluationreview",
    "evaluations.fixturereview",
    "evaluations.qualityassessment",
    "evaluations.evaluationbaseline",
    "evaluations.evaluationbaselinechange",
}
ACTORS = {
    "requested_by",
    "cancel_requested_by",
    "reviewed_by",
    "assessed_by",
    "selected_by",
    "changed_by",
}
ARTIFACTS = {
    "request.json",
    "evaluation/evidently.json",
    "evaluation/manifest.json",
    "evaluation/comparison.json",
    "evaluation/results.json",
}


def load_seed(directory=SEED_DIR):
    seed = json.loads((directory / "seed.json").read_text())
    if seed["schema_version"] != 3 or str(UUID(seed["source_run_id"])) != seed["source_run_id"]:
        raise CommandError("Unsupported local review seed")
    if not seed["reviewer"].startswith("공유 검토 기록 · "):
        raise CommandError("Shared reviewer provenance is required")
    for record in seed["records"]:
        if record["model"] not in MODELS:
            raise CommandError("Seed may contain review records only, not accounts or budgets")
        for field in ACTORS & record["fields"].keys():
            if record["fields"][field] not in (None, [seed["reviewer"]]):
                raise CommandError("Seed must not reassign history to a local account")
    runs = [record for record in seed["records"] if record["model"] == "evaluations.evaluationrun"]
    run_ids = {record["pk"] for record in runs}
    if len(run_ids) != len(runs) or seed["source_run_id"] not in run_ids:
        raise CommandError("Shared seed must contain its baseline run without duplicates")
    expected_paths = set()
    for record in runs:
        run_id, fields = record["pk"], record["fields"]
        mode, calls = fields["execution_mode"], fields["model_api_calls"]
        if (
            str(UUID(run_id)) != run_id
            or fields["status"] != "COMPLETED"
            or fields["execution_spec"].get("evaluation_scope", "fixed-answer-context-only")
            != "fixed-answer-context-only"
            or mode not in {"replay", "live"}
            or type(calls) is not int
            or (mode == "replay" and calls != 0)
            or (mode == "live" and calls <= 0)
        ):
            raise CommandError("Shared seed requires completed fixed-context replay/live history")
        paths = set(ARTIFACTS)
        if mode == "live":
            paths.add("capture/capture.json")
        if fields["reference_config"]:
            if fields["reference_config"]["run_id"] not in run_ids:
                raise CommandError("Shared seed must preserve the referenced baseline run")
            paths.add("reference-capture.json")
        expected_paths.update(f"{run_id}/{name}" for name in paths)
    if {item["path"] for item in seed["artifacts"]} != expected_paths or len(
        seed["artifacts"]
    ) != len(expected_paths):
        raise CommandError("Missing or unexpected review artifacts")
    files = {}
    for item in seed["artifacts"]:
        if item["file"] != item["path"]:
            raise CommandError("Invalid seed artifact path")
        path = directory / item["file"]
        with path.open("rb") as source:
            raw = source.read(8 * 1024 * 1024 + 1)
        if (
            len(raw) > 8 * 1024 * 1024
            or len(raw) != item["size"]
            or hashlib.sha256(raw).hexdigest() != item["sha256"]
        ):
            raise CommandError("Local review artifact integrity check failed")
        files[item["path"]] = raw
    proofs = seed.get("legacy_reports")
    if not isinstance(proofs, list) or len(proofs) != len(run_ids):
        raise CommandError("Missing legacy report verification")
    seen = set()
    for proof in proofs:
        if not isinstance(proof, dict) or set(proof) != {
            "run_id",
            "manifest_sha256",
            "report_sha256",
        }:
            raise CommandError("Invalid legacy report verification")
        run_id = proof["run_id"]
        if run_id not in run_ids or run_id in seen:
            raise CommandError("Invalid legacy report verification")
        manifest_raw = files[f"{run_id}/evaluation/manifest.json"]
        try:
            manifest = json.loads(manifest_raw)
            if (
                manifest["status"] != "completed"
                or proof["manifest_sha256"] != hashlib.sha256(manifest_raw).hexdigest()
                or proof["report_sha256"] != manifest["artifact_sha256"]["report.html"]
                or not isinstance(proof["report_sha256"], str)
                or len(proof["report_sha256"]) != 64
                or any(c not in "0123456789abcdef" for c in proof["report_sha256"])
            ):
                raise ValueError("report verification differs")
        except (KeyError, TypeError, ValueError, UnicodeDecodeError) as exc:
            raise CommandError("Invalid legacy report verification") from exc
        seen.add(run_id)
    return seed, files


def copy_artifacts(files, proofs):
    """Import seed results and historical report verification without HTML files."""
    root = settings.LLMOPS_RESULTS_DIR
    for name, raw in files.items():
        target = root / PurePosixPath(name)
        if target.is_symlink() or not target.resolve().is_relative_to(root.resolve()):
            raise CommandError("Invalid local review artifact destination")
        if target.exists() and (not target.is_file() or target.read_bytes() != raw):
            raise CommandError("Existing result file differs; nothing was overwritten")
    for name, raw in files.items():
        run_id, relative = name.split("/", 1)
        EvaluationArtifact.objects.create(
            run_id=run_id,
            name=relative,
            content=raw,
            sha256=hashlib.sha256(raw).hexdigest(),
            byte_size=len(raw),
        )
    for proof in proofs:
        EvaluationLegacyReportVerification.objects.create(**proof)


def has_outdated_assessment(run):
    """과거 정책·코드의 합격을 보존하되 현재 합격으로 인정하지 않는다."""
    inputs = assessment_inputs(run, review_material(run))
    # 현재 입력의 불합격·보류를 과거 합격으로 덮거나, 현재 정책이 실패한 자료를 허용하지 않는다.
    if run.assessments.filter(input_sha256=digest(inputs)).exists() or judge(inputs) != (
        "PASS",
        [],
    ):
        return False
    for assessment in run.assessments.filter(status="PASS"):
        previous = assessment.inputs
        code_hash = previous.get("assessment_code_sha256")
        old_policy = assessment.policy
        if (
            isinstance(code_hash, str)
            and len(code_hash) == 64
            and all(char in "0123456789abcdef" for char in code_hash)
            and (code_hash != inputs["assessment_code_sha256"] or old_policy != inputs["policy"])
            and (
                old_policy == inputs["policy"]
                or (
                    old_policy == _PREVIOUS_POLICY
                    and inputs["policy"]["definition"] == POLICY
                    and POLICY["version"] == "fixed-evidence-quality-v2"
                )
            )
            and (old_policy != _PREVIOUS_POLICY or previous.get("fixture_approved") is True)
            and previous == {**inputs, "policy": old_policy, "assessment_code_sha256": code_hash}
            and assessment.input_sha256 == digest(previous)
            and assessment.policy_sha256 == digest(assessment.policy)
            and assessment.reasons == []
        ):
            return True
    return False


def import_seed():
    # Presence of any Ops history/configuration makes this an existing environment.
    # In particular, never reinstate a baseline that a teammate has revoked.
    if any(
        model.objects.exists()
        for model in apps.get_app_config("evaluations").get_models()
        if model._meta.model_name != "evaluationadmission"
    ):
        return "EXISTING_DATA_PRESERVED"
    seed, files = load_seed()
    if settings.LLMOPS_ARTIFACT_URL:
        raise CommandError("Local seed requires local results storage")
    with transaction.atomic():
        if get_user_model().objects.filter(username=seed["reviewer"]).exists():
            raise CommandError("Shared reviewer identity already exists without its history")
        # An attribution record, not a login account. Teammates authenticate with their own Core.
        get_user_model().objects.create_user(
            username=seed["reviewer"],
            password=None,
            is_active=False,
            is_staff=False,
        )
        copy_artifacts(files, seed["legacy_reports"])
        for item in serializers.deserialize("json", json.dumps(seed["records"])):
            item.save()
        for imported in EvaluationRun.objects.all():
            read_result(imported)
        # A pristine local volume has no legacy files to import. Record the
        # empty census so backups can distinguish it from a missing volume.
        root = settings.LLMOPS_RESULTS_DIR
        if root.is_dir() and not root.is_symlink() and not any(root.iterdir()):
            EvaluationArtifactImportProof.objects.create(
                complete=True,
                inventory=[],
                inventory_sha256=hashlib.sha256(b"[]").hexdigest(),
            )
        run = EvaluationRun.objects.get(pk=seed["source_run_id"])
        baseline = EvaluationBaseline.objects.select_related("review").get(
            dataset_id=run.dataset_id
        )
        if (
            baseline.review is None
            or baseline.review.run_id != run.pk
            or not current_approval(baseline.review, run)
        ):
            raise CommandError("Shared approval is incompatible with current evidence or policy")
        if not quality_pass(run):
            if not has_outdated_assessment(run):
                raise CommandError(
                    "Shared approval is incompatible with current evidence or policy"
                )
            # 사람의 승인·판정·기준 지정 이력은 그대로 둔다. 현재 quality_pass는 계속 False여서
            # 기준 선택·접수·지정은 기존 검증에서 차단되고 화면에는 재판정 필요로 표시된다.
            return "SHARED_REVIEWS_IMPORTED_REVIEW_REQUIRED"
    return "SHARED_REVIEWS_IMPORTED"


class Command(BaseCommand):
    help = "Initialize an empty local Ops DB from Git; preserve every existing environment."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument(
            "--allow-schema-only",
            action="store_true",
            help="Initialize or check the local schema when shared review import is disabled.",
        )

    def handle(self, *args, **options):
        if not settings.LLMOPS_LOCAL_SEED_ENABLED and not options["allow_schema_only"]:
            raise CommandError("Local review bootstrap must be explicitly enabled in local Compose")
        if connection.vendor != "mysql":
            raise CommandError("Local review bootstrap requires MySQL")
        name = str(connection.settings_dict["NAME"])
        lock = "govbiz-ops-local-seed:" + hashlib.sha256(name.encode()).hexdigest()[:32]
        with connection.cursor() as cursor:
            cursor.execute("SELECT GET_LOCK(%s, 0)", [lock])
            if cursor.fetchone() != (1,):
                raise CommandError("Another local Ops bootstrap is running")
        try:
            if not connection.introspection.table_names():
                call_command(
                    "migrate_deployment", stdout=self.stdout, verbosity=options["verbosity"]
                )
            elif not schema_is_ready():
                raise CommandError("Existing Ops schema needs migrate_deployment before startup")
            result = import_seed() if settings.LLMOPS_LOCAL_SEED_ENABLED else "SCHEMA_READY"
        finally:
            with connection.cursor() as cursor:
                cursor.execute("SELECT RELEASE_LOCK(%s)", [lock])
                if cursor.fetchone() != (1,):
                    raise CommandError("Local Ops bootstrap lock release was not confirmed")
        self.stdout.write(self.style.SUCCESS(result))
