"""Privately collect DB evidence for a legacy HTML cleanup preview."""

import base64
import hashlib
import json
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction

from apps.evaluations.management.commands.migrate_evaluation_artifacts import (
    _previous_inventory,
    _require_paused,
)
from apps.evaluations.models import (
    EvaluationAdmission,
    EvaluationArtifact,
    EvaluationArtifactImportProof,
    EvaluationLegacyReportVerification,
    EvaluationRun,
)

MAX_ROWS = 10000
MAX_BYTES = 64 * 1024 * 1024


def collect_evidence():
    """Read every run and verify all imported bytes while admission is locked."""
    with transaction.atomic():
        _require_paused()
        admission = EvaluationAdmission.objects.get(pk=1)
        proof = EvaluationArtifactImportProof.objects.select_for_update().filter(pk=1).first()
        if proof is None or not proof.complete:
            raise CommandError("완료된 평가 결과 DB 이관 증명이 필요합니다.")
        inventory = _previous_inventory(proof)
        artifacts = []
        total = 0
        for item in inventory:
            row = (
                EvaluationArtifact.objects.select_for_update()
                .filter(run_id=UUID(hex=item["run_id"]), name=item["name"])
                .first()
            )
            if row is None:
                raise CommandError("이관된 DB 산출물이 누락되었습니다.")
            raw = bytes(row.content)
            total += len(raw)
            if total > MAX_BYTES:
                raise CommandError("DB 산출물 확인 크기 한도를 초과했습니다.")
            if (
                len(raw) != item["byte_size"]
                or row.byte_size != item["byte_size"]
                or row.sha256 != item["sha256"]
                or hashlib.sha256(raw).hexdigest() != item["sha256"]
            ):
                raise CommandError("이관된 DB 산출물의 무결성이 다릅니다.")
            artifacts.append({**item, "content_base64": base64.b64encode(raw).decode("ascii")})
        runs = list(
            EvaluationRun.objects.select_for_update()
            .order_by("id")
            .values_list("id", "status")[: MAX_ROWS + 1]
        )
        certificates = list(
            EvaluationLegacyReportVerification.objects.select_for_update()
            .order_by("run_id")
            .values_list("run_id", "manifest_sha256", "report_sha256")[: MAX_ROWS + 1]
        )
        if len(runs) > MAX_ROWS or len(certificates) > MAX_ROWS:
            raise CommandError("이력 확인 건수 한도를 초과했습니다.")
        return {
            "admission_version": admission.version,
            "proof": {
                "complete": True,
                "inventory": inventory,
                "inventory_sha256": proof.inventory_sha256,
            },
            "artifacts": artifacts,
            "runs": {str(identity): status for identity, status in runs},
            "certificates": {
                str(identity): {"manifest_sha256": manifest, "report_sha256": report}
                for identity, manifest, report in certificates
            },
        }


class Command(BaseCommand):
    help = "Collect private, read-only DB evidence for legacy HTML cleanup"

    def handle(self, *args, **options):
        try:
            data = collect_evidence()
        except DatabaseError:
            raise CommandError("DB 확인에 실패했습니다. 기존 HTML은 유지됩니다.") from None
        self.stdout.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
