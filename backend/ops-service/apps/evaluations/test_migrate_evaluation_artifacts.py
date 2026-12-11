import io
import json
import shutil
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from .management.commands.migrate_evaluation_artifacts import _previous_inventory, inventory
from .models import (
    EvaluationAdmission,
    EvaluationArtifact,
    EvaluationArtifactImportProof,
    EvaluationArtifactWriter,
    EvaluationLegacyReportVerification,
    EvaluationRun,
)


class InventoryWithoutDatabaseTests(SimpleTestCase):
    def test_previous_inventory_requires_its_exact_hashed_structure(self):
        data = [
            {"run_id": uuid4().hex, "name": "원본/고아.json", "sha256": "a" * 64, "byte_size": 4}
        ]
        raw = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        proof = SimpleNamespace(inventory=data, inventory_sha256=sha256(raw).hexdigest())
        self.assertEqual(_previous_inventory(proof), data)
        proof.inventory_sha256 = "0" * 64
        with self.assertRaises(CommandError):
            _previous_inventory(proof)
        proof.inventory_sha256 = ""
        with self.assertRaises(CommandError):
            _previous_inventory(proof)

    def test_inventory_preserves_orphan_json_and_only_certifies_matching_completed_html(self):
        completed = uuid4()
        orphan = uuid4()
        with TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / str(completed) / "evaluation"
            target.mkdir(parents=True)
            (root / str(completed) / "request.json").write_bytes(b"request")
            (target / "comparison.json").write_bytes(b"comparison")
            html = b"original report"
            (target / "report.html").write_bytes(html)
            (target / "manifest.json").write_text(
                json.dumps(
                    {
                        "status": "completed",
                        "artifact_sha256": {"report.html": sha256(html).hexdigest()},
                    }
                )
            )
            (target / "evidently.json").write_bytes(b"chart")
            (root / str(orphan)).mkdir()
            (root / str(orphan) / "usage-0.json").write_bytes(b"signed receipt")
            with (
                patch.object(
                    EvaluationRun.objects, "values_list", return_value=[(completed, "COMPLETED")]
                ),
                patch.object(EvaluationArtifactWriter.objects, "values_list", return_value=[]),
            ):
                _, files, proofs, report = inventory(root)
                self.assertEqual(report["orphan_run_directories"], 1)
                self.assertEqual(report["html_verified"], 1)
                self.assertEqual(proofs[0].report_sha256, sha256(html).hexdigest())
                self.assertIn(
                    (orphan, "usage-0.json"), {(item.run_id, item.name) for item in files}
                )
                self.assertNotIn("evaluation/report.html", {item.name for item in files})
                (target / "report.html").write_bytes(b"changed")
                _, _, proofs, report = inventory(root)
                self.assertFalse(proofs)
                self.assertEqual(report["html_unverified"]["invalid"], 1)


class MigrateEvaluationArtifactsTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.user = get_user_model().objects.create_user(username="import-test")
        self.run = EvaluationRun.objects.create(
            requested_by=self.user, dataset_id="fixture", status="COMPLETED"
        )
        self.folder = self.root / str(self.run.pk)
        (self.folder / "evaluation").mkdir(parents=True)
        self.html = b"<html>legacy</html>"
        self.write("request.json", b'{"request_id":"original"}')
        self.write("evaluation/comparison.json", b'{"answer":"original"}')
        self.write("evaluation/report.html", self.html)
        self.write("evaluation/evidently.json", b'{"chart":true}')
        self.manifest = json.dumps(
            {
                "status": "completed",
                "artifact_sha256": {"report.html": sha256(self.html).hexdigest()},
            }
        ).encode()
        self.write("evaluation/manifest.json", self.manifest)
        EvaluationAdmission.objects.update_or_create(pk=1, defaults={"accepting": False})

    def write(self, name, content):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def command(self, *args):
        out = io.StringIO()
        call_command(
            "migrate_evaluation_artifacts", "--source-dir", str(self.root), *args, stdout=out
        )
        return json.loads(out.getvalue())

    def test_preview_apply_and_retry_preserve_orphans_receipts_and_proof(self):
        orphan = self.root / str(uuid4())
        (orphan / "inputs/managed/id").mkdir(parents=True)
        (orphan / "inputs/managed/id/fixture.json").write_bytes(b'{"a":1}')
        (orphan / "usage-0.json").write_bytes(b'{"signed":"receipt"}')
        report = self.command()
        self.assertEqual(report["orphan_run_directories"], 1)
        self.assertEqual(report["html_verified"], 1)
        self.assertEqual(EvaluationArtifact.objects.count(), 0)
        report = self.command("--apply")
        self.assertEqual(report["copied_files"], 6)
        self.assertEqual(report["created_html_proofs"], 1)
        self.assertTrue(report["migration_proof_complete"])
        inventory = EvaluationArtifactImportProof.objects.get(pk=1)
        self.assertTrue(inventory.complete)
        self.assertEqual(len(inventory.inventory), 6)
        proof = EvaluationLegacyReportVerification.objects.get(pk=self.run.pk)
        self.assertEqual(proof.manifest_sha256, sha256(self.manifest).hexdigest())
        self.assertEqual(proof.report_sha256, sha256(self.html).hexdigest())
        self.assertEqual((self.folder / "evaluation/report.html").read_bytes(), self.html)
        self.assertFalse(EvaluationArtifact.objects.filter(name="evaluation/report.html").exists())
        self.assertEqual(
            bytes(EvaluationArtifact.objects.get(name="evaluation/evidently.json").content),
            b'{"chart":true}',
        )
        self.assertEqual(
            bytes(EvaluationArtifact.objects.get(name="usage-0.json").content),
            b'{"signed":"receipt"}',
        )
        with self.assertRaisesRegex(CommandError, "이미 이관 증명"):
            self.command("--apply")
        self.assertTrue(EvaluationArtifactImportProof.objects.get(pk=1).complete)

    def test_reimport_is_blocked_and_preserves_the_orphan_census(self):
        orphan_id = uuid4()
        orphan = self.root / str(orphan_id)
        orphan.mkdir()
        result = orphan / "orphan.json"
        result.write_bytes(b'{"legacy":"answer"}')
        self.assertTrue(self.command("--apply")["migration_proof_complete"])
        result.unlink()
        with self.assertRaisesRegex(CommandError, "이미 이관 증명"):
            self.command("--apply")
        proof = EvaluationArtifactImportProof.objects.get(pk=1)
        self.assertTrue(proof.complete)
        self.assertIn(
            (orphan_id.hex, "orphan.json"),
            {(item["run_id"], item["name"]) for item in proof.inventory},
        )
        EvaluationArtifact.objects.filter(run_id=orphan_id, name="orphan.json").delete()
        with self.assertRaises(CommandError):
            self.command("--apply")
        self.assertTrue(EvaluationArtifactImportProof.objects.get(pk=1).complete)

    def test_unknown_root_entry_prevents_migration_completion_proof(self):
        (self.root / "unknown-data").write_bytes(b"preserve")
        report = self.command("--apply")
        self.assertFalse(report["migration_proof_complete"])
        self.assertFalse(EvaluationArtifactImportProof.objects.get(pk=1).complete)
        self.assertEqual((self.root / "unknown-data").read_bytes(), b"preserve")

    def test_rerun_cannot_invalidate_completed_proof_even_if_source_changes(self):
        self.assertTrue(self.command("--apply")["migration_proof_complete"])
        self.write("request.json", b"changed")
        with self.assertRaises(CommandError):
            self.command("--apply")
        self.assertTrue(EvaluationArtifactImportProof.objects.get(pk=1).complete)

    def test_reapply_after_source_html_and_directory_are_removed_preserves_proof(self):
        self.assertTrue(self.command("--apply")["migration_proof_complete"])
        before = list(EvaluationArtifactImportProof.objects.get(pk=1).inventory)
        shutil.rmtree(self.folder)
        with self.assertRaisesRegex(CommandError, "이미 이관 증명"):
            self.command("--apply")
        proof = EvaluationArtifactImportProof.objects.get(pk=1)
        self.assertTrue(proof.complete)
        self.assertEqual(proof.inventory, before)
        self.assertTrue(EvaluationLegacyReportVerification.objects.filter(pk=self.run.pk).exists())

    def test_only_empty_canonical_journal_locks_are_ignored(self):
        lock = self.root / ".journal" / ".locks" / (str(uuid4()) + ".lock")
        lock.parent.mkdir(parents=True)
        lock.write_bytes(b"not a lock")
        self.assertFalse(self.command("--apply")["migration_proof_complete"])
        lock.write_bytes(b"")
        self.assertTrue(self.command("--apply")["migration_proof_complete"])

    def test_database_owned_completed_run_needs_no_old_html_files(self):
        run = EvaluationRun.objects.create(
            requested_by=self.user,
            dataset_id="fixture",
            status="COMPLETED",
            prefect_flow_run_id=uuid4(),
        )
        writer = EvaluationArtifactWriter.objects.create(
            run_id=run.id, worker_id=uuid4(), flow_id=run.prefect_flow_run_id, journal_synced=True
        )
        report = self.command("--apply")
        self.assertEqual(report["completed_runs_missing_required_files"], 0)
        self.assertTrue(report["migration_proof_complete"])
        self.assertTrue(writer.journal_synced)

    def test_html_mismatch_is_never_certified(self):
        self.write("evaluation/report.html", b"modified")
        report = self.command("--apply")
        self.assertEqual(report["html_unverified"]["invalid"], 1)
        self.assertFalse(EvaluationLegacyReportVerification.objects.exists())
        self.assertEqual((self.folder / "evaluation/report.html").read_bytes(), b"modified")

    def test_db_content_conflict_prevents_any_copy(self):
        EvaluationArtifact.objects.create(
            run_id=self.run.pk,
            name="request.json",
            content=b"different",
            sha256=sha256(b"different").hexdigest(),
            byte_size=9,
        )
        with self.assertRaises(CommandError):
            self.command("--apply")
        self.assertEqual(EvaluationArtifact.objects.count(), 1)

    def test_apply_requires_admission_paused(self):
        EvaluationAdmission.objects.filter(pk=1).update(accepting=True)
        with self.assertRaises(CommandError):
            self.command("--apply")
        self.assertFalse(EvaluationArtifact.objects.exists())


class LegacyVectorCacheInventoryTests(SimpleTestCase):
    def test_valid_legacy_cache_is_preserved_and_excluded_from_import(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            cache = root / "vector-cache"
            cache.mkdir()
            key = "a" * 64
            source = cache / f"{key}.json"
            raw = json.dumps(
                {
                    "schema_version": 1,
                    "key": key,
                    "dimensions": 2,
                    "points": [{"id": str(uuid4()), "vector": [1.0, 0.5], "payload": {}}],
                }
            ).encode()
            source.write_bytes(raw)
            with (
                patch.object(EvaluationRun.objects, "values_list", return_value=[]),
                patch.object(EvaluationArtifactWriter.objects, "values_list", return_value=[]),
            ):
                _, files, _, report = inventory(root)
            self.assertEqual(report["unmanaged_root_entries"], 0)
            self.assertEqual(report["excluded_files"]["legacy_vector_cache"], 1)
            self.assertEqual(files, [])
            self.assertEqual(source.read_bytes(), raw)

    def test_invalid_cache_remains_unmanaged_and_preserved(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            cache = root / "vector-cache"
            cache.mkdir()
            source = cache / ("a" * 64 + ".json")
            source.write_bytes(b"broken")
            with (
                patch.object(EvaluationRun.objects, "values_list", return_value=[]),
                patch.object(EvaluationArtifactWriter.objects, "values_list", return_value=[]),
            ):
                _, _, _, report = inventory(root)
            self.assertEqual(report["unmanaged_root_entries"], 1)
            self.assertEqual(source.read_bytes(), b"broken")
