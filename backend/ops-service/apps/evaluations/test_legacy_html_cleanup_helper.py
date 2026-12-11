import copy
import io
import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from . import legacy_html_cleanup_files as files
from .management.commands import cleanup_legacy_html as command
from .models import (
    EvaluationAdmission,
    EvaluationArtifact,
    EvaluationArtifactImportProof,
    EvaluationLegacyReportVerification,
    EvaluationRun,
)


class LegacyHtmlCleanupHelperTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        user = get_user_model().objects.create_user("cleanup-helper-test")
        self.run = EvaluationRun.objects.create(
            requested_by=user, dataset_id="fixture", status="COMPLETED"
        )
        self.html = b"<html>synthetic legacy report</html>"
        self.html_hash = sha256(self.html).hexdigest()
        self.report = self.root / str(self.run.pk) / "evaluation" / "report.html"
        self.report.parent.mkdir(parents=True)
        self.report.write_bytes(self.html)
        manifest = json.dumps(
            {"status": "completed", "artifact_sha256": {"report.html": self.html_hash}}
        ).encode()
        manifest_hash = sha256(manifest).hexdigest()
        EvaluationArtifact.objects.create(
            run_id=self.run.pk,
            name="evaluation/manifest.json",
            content=manifest,
            sha256=manifest_hash,
            byte_size=len(manifest),
        )
        inventory = [
            {
                "run_id": self.run.pk.hex,
                "name": "evaluation/manifest.json",
                "sha256": manifest_hash,
                "byte_size": len(manifest),
            }
        ]
        canonical = json.dumps(
            inventory, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        EvaluationArtifactImportProof.objects.create(
            pk=1, complete=True, inventory=inventory, inventory_sha256=sha256(canonical).hexdigest()
        )
        EvaluationLegacyReportVerification.objects.create(
            run_id=self.run.pk, manifest_sha256=manifest_hash, report_sha256=self.html_hash
        )
        EvaluationAdmission.objects.update_or_create(pk=1, defaults={"accepting": False})
        self.candidate = {
            "run_id": str(self.run.pk),
            "sha256": self.html_hash,
            "size": len(self.html),
            "category": "completed_verified",
        }
        self.plan = {"eligible": [self.candidate], "excluded": 0, "deletion_supported": False}
        self.archive = {
            str(self.run.pk) + "/evaluation/report.html": {
                "kind": "file",
                "sha256": self.html_hash,
                "size": len(self.html),
                "stream_verified": True,
            }
        }

    def payload(self):
        canonical = json.dumps(
            self.plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        return {
            "version": 1,
            "plan": self.plan,
            "plan_sha256": sha256(canonical).hexdigest(),
            "html_evidence": self.archive,
        }

    def test_disabled_helper_does_not_query_or_delete(self):
        with patch.object(command, "_snapshot") as snapshot:
            with self.assertRaisesRegex(ValueError, "disabled"):
                command.cleanup(self.root, self.payload())
        snapshot.assert_not_called()
        self.assertEqual(self.report.read_bytes(), self.html)

    def test_read_only_preview_works_while_deletion_is_disabled(self):
        payload = json.dumps({"version": 1, "html_evidence": self.archive}).encode()
        stdin = type("SyntheticInput", (), {"buffer": io.BytesIO(payload)})()
        output = io.StringIO()
        with (
            patch.object(command.sys, "stdin", stdin),
            patch.object(command, "_mounted_results", return_value=self.root),
        ):
            call_command("cleanup_legacy_html", "--preview", stdout=output)
        result = json.loads(output.getvalue())
        self.assertEqual(result, self.plan)
        self.assertEqual(self.report.read_bytes(), self.html)

    def test_verified_db_and_archive_remove_only_the_selected_file(self):
        other = self.report.parent / "manifest.json"
        other.write_text("preserve", encoding="utf-8")
        with patch.object(files, "IMAGE_CLEANUP_VERIFIED", True):
            result = command.cleanup(self.root, self.payload())
        self.assertEqual(result, {"status": "VERIFIED", "deleted": 1})
        self.assertFalse(self.report.exists())
        self.assertEqual(other.read_text(encoding="utf-8"), "preserve")

    def test_changed_gate_after_quarantine_preserves_report(self):
        original = command._snapshot()
        changed = copy.deepcopy(original)
        changed["admission_version"] += 1
        with (
            patch.object(files, "IMAGE_CLEANUP_VERIFIED", True),
            patch.object(command, "_snapshot", side_effect=[original, original, changed]),
        ):
            with self.assertRaisesRegex(ValueError, "evidence changed"):
                command.cleanup(self.root, self.payload())
        quarantines = list(self.report.parent.glob(".html-quarantine-*/report.html"))
        self.assertEqual(len(quarantines), 1)
        self.assertEqual(quarantines[0].read_bytes(), self.html)

    def test_unverified_backup_or_changed_source_never_deletes(self):
        self.archive[str(self.run.pk) + "/evaluation/report.html"]["stream_verified"] = False
        with patch.object(files, "IMAGE_CLEANUP_VERIFIED", True):
            with self.assertRaisesRegex(ValueError, "evidence"):
                command.cleanup(self.root, self.payload())
        self.assertEqual(self.report.read_bytes(), self.html)

    def test_unknown_source_report_invalidates_whole_plan(self):
        unexpected = self.root / str(uuid4()) / "evaluation" / "report.html"
        unexpected.parent.mkdir(parents=True)
        unexpected.write_bytes(b"unreviewed")
        with patch.object(files, "IMAGE_CLEANUP_VERIFIED", True):
            with self.assertRaisesRegex(ValueError, "differs"):
                command.cleanup(self.root, self.payload())
        self.assertTrue(self.report.exists() and unexpected.exists())

    def test_backed_up_failed_and_orphan_reports_are_separate_candidates(self):
        failed = EvaluationRun.objects.create(
            requested_by=self.run.requested_by, dataset_id="fixture", status="FAILED"
        )
        orphan = uuid4()
        for identity, category in ((failed.pk, "incomplete"), (orphan, "orphan")):
            report = self.root / str(identity) / "evaluation" / "report.html"
            report.parent.mkdir(parents=True)
            report.write_bytes(self.html)
            self.plan["eligible"].append(
                {
                    "run_id": str(identity),
                    "sha256": self.html_hash,
                    "size": len(self.html),
                    "category": category,
                }
            )
            self.archive[str(identity) + "/evaluation/report.html"] = {
                "kind": "file",
                "sha256": self.html_hash,
                "size": len(self.html),
                "stream_verified": True,
            }
        with patch.object(files, "IMAGE_CLEANUP_VERIFIED", True):
            result = command.cleanup(self.root, self.payload())
        self.assertEqual(result, {"status": "VERIFIED", "deleted": 3})
