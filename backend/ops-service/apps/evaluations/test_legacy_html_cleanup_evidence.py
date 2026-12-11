import base64
import io
import json
from hashlib import sha256
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from .models import (
    EvaluationAdmission,
    EvaluationArtifact,
    EvaluationArtifactImportProof,
    EvaluationLegacyReportVerification,
    EvaluationRun,
)


class LegacyHtmlEvidenceTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("cleanup-test")
        self.run = EvaluationRun.objects.create(
            requested_by=user, dataset_id="fixture", status="COMPLETED"
        )
        self.orphan = uuid4()
        self.raw = b'{"synthetic":"result"}'
        self.name = "evaluation/manifest.json"
        self.digest = sha256(self.raw).hexdigest()
        self.row = EvaluationArtifact.objects.create(
            run_id=self.run.pk,
            name=self.name,
            content=self.raw,
            sha256=self.digest,
            byte_size=len(self.raw),
        )
        self.items = [
            {
                "run_id": self.run.pk.hex,
                "name": self.name,
                "sha256": self.digest,
                "byte_size": len(self.raw),
            }
        ]
        canonical = json.dumps(
            self.items, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        self.proof = EvaluationArtifactImportProof.objects.create(
            pk=1,
            complete=True,
            inventory=self.items,
            inventory_sha256=sha256(canonical).hexdigest(),
        )
        EvaluationLegacyReportVerification.objects.create(
            run_id=self.run.pk, manifest_sha256=self.digest, report_sha256="a" * 64
        )
        EvaluationAdmission.objects.update_or_create(pk=1, defaults={"accepting": False})

    def collect(self):
        output = io.StringIO()
        call_command("inspect_legacy_html_cleanup", stdout=output)
        return json.loads(output.getvalue())

    def test_collects_all_runs_and_validates_inventory_bytes(self):
        result = self.collect()
        self.assertEqual(result["runs"], {str(self.run.pk): "COMPLETED"})
        self.assertNotIn(str(self.orphan), result["runs"])
        self.assertEqual(result["certificates"][str(self.run.pk)]["report_sha256"], "a" * 64)
        self.assertEqual(base64.b64decode(result["artifacts"][0]["content_base64"]), self.raw)

    def test_missing_or_changed_db_artifact_is_rejected(self):
        self.row.content = b"changed"
        self.row.save(update_fields=["content"])
        with self.assertRaisesMessage(CommandError, "무결성"):
            self.collect()
        self.row.delete()
        with self.assertRaisesMessage(CommandError, "누락"):
            self.collect()

    def test_incomplete_proof_and_open_admission_are_rejected(self):
        self.proof.complete = False
        self.proof.save(update_fields=["complete"])
        with self.assertRaisesMessage(CommandError, "이관 증명"):
            self.collect()
        EvaluationAdmission.objects.filter(pk=1).update(accepting=True)
        with self.assertRaisesMessage(CommandError, "접수"):
            self.collect()

    def test_active_run_prevents_collection(self):
        self.run.status = "RUNNING"
        self.run.save(update_fields=["status"])
        with self.assertRaisesMessage(CommandError, "진행 중"):
            self.collect()
