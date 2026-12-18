"""The empty-volume proof executes against production MySQL semantics."""

import hashlib
import importlib.util
import json
import sys
import types
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.db import connection
from django.test import TestCase

from .models import EvaluationArtifact, EvaluationArtifactImportProof, EvaluationArtifactWriter

SCRIPTS = settings.BASE_DIR.parent.parent / "infrastructure/backup/scripts"
database_stub = types.ModuleType("ops_db_snapshot")
database_stub.TABLES = (
    "SELECT TABLE_NAME FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE' ORDER BY TABLE_NAME;"
)
spec = importlib.util.spec_from_file_location("empty_proof_links", SCRIPTS / "ops_state_links.py")
links = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"ops_db_snapshot": database_stub}):
    spec.loader.exec_module(links)


class EmptyVolumeDatabaseProofTests(TestCase):
    def setUp(self):
        self.run = uuid4()
        self.raw = b'{"answer":"synthetic"}'
        self.sha = hashlib.sha256(self.raw).hexdigest()
        self.artifact = EvaluationArtifact.objects.create(
            run_id=self.run,
            name="입력/질문 🧪.json",
            content=self.raw,
            sha256=self.sha,
            byte_size=len(self.raw),
        )
        self.inventory = [
            {
                "run_id": self.run.hex,
                "name": "입력/질문 🧪.json",
                "sha256": self.sha,
                "byte_size": len(self.raw),
            }
        ]
        canonical = json.dumps(
            self.inventory, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        self.proof = EvaluationArtifactImportProof.objects.create(
            complete=True,
            inventory=self.inventory,
            inventory_sha256=hashlib.sha256(canonical).hexdigest(),
        )

    @staticmethod
    def query(_command, sql):
        with connection.cursor() as cursor:
            cursor.execute(sql)
            rows = cursor.fetchall()
        return "\n".join(str(row[0]) for row in rows)

    def test_real_mysql_requires_intact_inventory_and_completed_journals(self):
        with patch.object(links.database, "query", side_effect=self.query, create=True):
            self.assertTrue(links.check_database_artifacts(["isolated"]))
            links.check_empty_results_proof(["isolated"])
            writer = EvaluationArtifactWriter.objects.create(
                run_id=uuid4(),
                worker_id=uuid4(),
                flow_id=uuid4(),
                spec_hash="",
            )
            with self.assertRaisesRegex(ValueError, "journal"):
                links.check_empty_results_proof(["isolated"])
            writer.journal_synced = True
            writer.save(update_fields=["journal_synced"])
            links.check_empty_results_proof(["isolated"])
            self.artifact.delete()
            with self.assertRaisesRegex(ValueError, "missing or differs"):
                links.check_empty_results_proof(["isolated"])

    def test_missing_imported_row_is_rejected_even_with_another_database_artifact(self):
        with patch.object(links.database, "query", side_effect=self.query, create=True):
            self.assertTrue(links.check_database_artifacts(["isolated"]))
            self.artifact.delete()
            raw = b"{}"
            EvaluationArtifact.objects.create(
                run_id=uuid4(),
                name="request.json",
                content=raw,
                sha256=hashlib.sha256(raw).hexdigest(),
                byte_size=len(raw),
            )
            with self.assertRaisesRegex(ValueError, "missing"):
                links.check_database_artifacts(["isolated"])

    def test_real_mysql_rejects_corrupt_proof_and_blob(self):
        with patch.object(links.database, "query", side_effect=self.query, create=True):
            self.proof.inventory_sha256 = "0" * 64
            self.proof.save(update_fields=["inventory_sha256"])
            with self.assertRaisesRegex(ValueError, "proof differs"):
                links.check_empty_results_proof(["isolated"])
            self.artifact.content = b"tampered"
            self.artifact.save(update_fields=["content"])
            with self.assertRaisesRegex(ValueError, "integrity"):
                links.check_database_artifacts(["isolated"])
