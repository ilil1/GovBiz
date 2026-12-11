import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import ops_compose_html_cleanup as subject
import ops_compose_maintenance_operation as operation


@unittest.skipUnless(os.name == "posix", "POSIX non-symlink file handles required")
class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.run_id = str(uuid4())
        self.run_hex = self.run_id.replace("-", "")
        self.data = b"<html>legacy</html>"
        self.html = self.root / self.run_id / "evaluation" / "report.html"
        self.html.parent.mkdir(parents=True)
        self.html.write_bytes(self.data)
        self.html_hash = hashlib.sha256(self.data).hexdigest()
        self.manifest = json.dumps(
            {"status": "completed", "artifact_sha256": {"report.html": self.html_hash}}
        ).encode()
        self.manifest_hash = hashlib.sha256(self.manifest).hexdigest()
        self.items = [
            {
                "run_id": self.run_hex,
                "name": "evaluation/manifest.json",
                "sha256": self.manifest_hash,
                "byte_size": len(self.manifest),
            }
        ]
        self.proof = {"complete": True, "inventory": self.items}
        self.rehash()
        self.artifacts = {
            (self.run_hex, "evaluation/manifest.json"): {
                "content": self.manifest,
                "sha256": self.manifest_hash,
                "byte_size": len(self.manifest),
            }
        }
        self.runs = {self.run_id: "COMPLETED"}
        self.certificates = {
            self.run_id: {
                "manifest_sha256": self.manifest_hash,
                "report_sha256": self.html_hash,
            }
        }
        self.archived = {
            f"{self.run_id}/evaluation/report.html": {
                "kind": "file",
                "sha256": self.html_hash,
                "size": len(self.data),
                "stream_verified": True,
            }
        }

    def rehash(self):
        canonical = json.dumps(
            self.items, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        self.proof["inventory_sha256"] = hashlib.sha256(canonical.encode()).hexdigest()

    def preview(self):
        return subject.preview(
            self.root,
            proof=self.proof,
            artifacts=self.artifacts,
            runs=self.runs,
            certificates=self.certificates,
            verified_archive_entries=self.archived,
        )

    def test_all_evidence_matches_and_file_is_preserved(self):
        result = self.preview()
        self.assertEqual(
            result["eligible"],
            [
                {
                    "run_id": self.run_id,
                    "sha256": self.html_hash,
                    "size": len(self.data),
                    "category": "completed_verified",
                }
            ],
        )
        self.assertFalse(result["deletion_supported"])
        self.assertEqual(self.html.read_bytes(), self.data)

    def test_incomplete_and_orphan_reports_need_backup_hash(self):
        self.runs[self.run_id] = "FAILED"
        self.certificates.clear()
        self.assertEqual(self.preview()["eligible"][0]["category"], "incomplete")
        self.runs.clear()
        self.assertEqual(self.preview()["eligible"][0]["category"], "orphan")
        self.archived.clear()
        self.assertEqual(self.preview()["excluded"], 1)
        self.assertTrue(self.html.exists())

    def test_active_and_unknown_status_reports_are_excluded(self):
        for status in ("RUNNING", "QUEUED", None, "UNKNOWN"):
            with self.subTest(status=status):
                self.runs[self.run_id] = status
                self.assertEqual(self.preview()["excluded"], 1)
        self.assertTrue(self.html.exists())

    def test_missing_or_invalid_archive_and_certificate_are_excluded(self):
        self.archived.clear()
        self.assertEqual(self.preview()["excluded"], 1)
        self.setUp()
        self.archived[f"{self.run_id}/evaluation/report.html"]["stream_verified"] = False
        self.assertEqual(self.preview()["excluded"], 1)
        self.setUp()
        self.certificates[self.run_id]["report_sha256"] = "0" * 64
        self.assertEqual(self.preview()["excluded"], 1)
        self.assertTrue(self.html.exists())

    def test_modified_source_and_symlink_are_not_eligible(self):
        self.html.write_bytes(b"changed")
        self.assertEqual(self.preview()["excluded"], 1)
        self.html.unlink()
        self.html.symlink_to(self.root / "unrelated")
        self.assertEqual(self.preview()["excluded"], 1)

    def test_incomplete_proof_and_tampered_db_block_preview(self):
        self.proof["complete"] = False
        with self.assertRaisesRegex(ValueError, "complete"):
            self.preview()
        self.proof["complete"] = True
        self.artifacts[(self.run_hex, "evaluation/manifest.json")]["content"] = b"changed"
        with self.assertRaisesRegex(ValueError, "differs"):
            self.preview()
        self.assertEqual(self.html.read_bytes(), self.data)

    def test_import_proof_must_cover_manifest(self):
        self.items.clear()
        self.rehash()
        self.assertEqual(self.preview()["excluded"], 1)

    def test_archive_verifier_is_required_before_preview(self):
        options = dict(
            archive="backup",
            key_file="key",
            mysql_image="mysql",
            helper_image="helper",
            host_free_bytes=100,
            proof=self.proof,
            artifacts=self.artifacts,
            runs=self.runs,
            certificates=self.certificates,
        )
        with (
            patch("ops_compose_maintenance_key.read_private_key", return_value=b"key"),
            patch(
                "ops_compose_maintenance_restore._private_archive",
                return_value=Path("backup"),
            ),
            patch(
                "ops_compose_maintenance_restore.verify_archive",
                side_effect=ValueError("bad"),
            ),
            patch.object(subject, "preview") as preview,
        ):
            with self.assertRaisesRegex(ValueError, "bad"):
                subject.preview_archive(self.root, **options)
            preview.assert_not_called()
        with (
            patch("ops_compose_maintenance_key.read_private_key", return_value=b"key"),
            patch(
                "ops_compose_maintenance_restore._private_archive",
                return_value=Path("backup"),
            ),
            patch(
                "ops_compose_maintenance_restore.verify_archive",
                return_value={"status": "VERIFIED", "html_evidence": self.archived},
            ) as verify,
        ):
            self.assertEqual(len(subject.preview_archive(self.root, **options)["eligible"]), 1)
            self.assertIs(verify.call_args.kwargs["include_html_evidence"], True)

    def test_cleanup_is_disabled_before_accessing_files(self):
        with patch.object(subject.os, "open") as opened:
            with self.assertRaisesRegex(ValueError, "disabled"):
                subject._quarantine_and_remove(self.root, {}, recheck=lambda _: True)
            opened.assert_not_called()
        self.assertEqual(self.html.read_bytes(), self.data)

    def test_quarantine_rechecks_evidence_before_deleting(self):
        candidate = self.preview()["eligible"][0]
        states = iter((True, False))
        with (
            patch.object(subject, "HTML_CLEANUP_VERIFIED", True),
            patch.object(subject._files, "IMAGE_CLEANUP_VERIFIED", True),
            patch.object(operation, "SYNC_RECOVERY_VERIFIED", True),
        ):
            with self.assertRaisesRegex(ValueError, "evidence changed"):
                subject._quarantine_and_remove(self.root, candidate, recheck=lambda _: next(states))
        self.assertFalse(self.html.exists())
        quarantines = list(self.html.parent.glob(".html-quarantine-*/report.html"))
        self.assertEqual(len(quarantines), 1)
        self.assertEqual(quarantines[0].read_bytes(), self.data)
        with self.assertRaisesRegex(ValueError, "quarantine"):
            self.preview()

    def test_verified_quarantine_deletes_only_the_candidate(self):
        candidate = self.preview()["eligible"][0]
        neighbor = self.html.parent / "manifest.json"
        neighbor.write_bytes(self.manifest)
        with (
            patch.object(subject, "HTML_CLEANUP_VERIFIED", True),
            patch.object(subject._files, "IMAGE_CLEANUP_VERIFIED", True),
            patch.object(operation, "SYNC_RECOVERY_VERIFIED", True),
        ):
            subject._quarantine_and_remove(self.root, candidate, recheck=lambda _: True)
        self.assertFalse(self.html.exists())
        self.assertEqual(neighbor.read_bytes(), self.manifest)
        self.assertEqual(list(self.html.parent.glob(".html-quarantine-*")), [])

    def test_database_recheck_requires_matching_status_and_certificate(self):
        candidate = self.preview()["eligible"][0]
        snapshot = {
            "proof": self.proof,
            "artifacts": self.artifacts,
            "runs": self.runs,
            "certificates": self.certificates,
        }
        archived = self.archived[f"{self.run_id}/evaluation/report.html"]
        self.assertTrue(subject._db_allows(snapshot, candidate, archived))
        self.runs[self.run_id] = "RUNNING"
        self.assertFalse(subject._db_allows(snapshot, candidate, archived))
        self.runs[self.run_id] = "COMPLETED"
        self.certificates[self.run_id]["report_sha256"] = "0" * 64
        self.assertFalse(subject._db_allows(snapshot, candidate, archived))

    def test_guarded_batch_requeries_database_and_removes_only_reviewed_candidate(self):
        archive = self.root / "synthetic.enc"
        archive.write_bytes(b"encrypted synthetic backup")
        plan = self.preview()
        snapshot = {
            "admission_version": 4,
            "proof": self.proof,
            "artifacts": self.artifacts,
            "runs": self.runs,
            "certificates": self.certificates,
        }
        options = dict(
            archive=archive,
            key_file="unused",
            mysql_image="unused",
            helper_image="unused",
            host_free_bytes=100,
            api_id="a" * 64,
            expected_plan_sha256=subject.plan_digest(plan),
        )
        with (
            patch.object(subject, "HOST_DIRECT_CLEANUP_VERIFIED", True),
            patch.object(subject, "HTML_CLEANUP_VERIFIED", True),
            patch.object(subject._files, "IMAGE_CLEANUP_VERIFIED", True),
            patch.object(operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(subject, "_archive_evidence", return_value=(archive, self.archived)),
            patch.object(subject, "load_db_snapshot", return_value=snapshot) as load,
        ):
            result = subject.execute_archive(self.root, **options)
        self.assertEqual(result, {"deleted": 1})
        self.assertEqual(load.call_count, 3)
        self.assertFalse(self.html.exists())
        self.assertTrue(archive.exists())

    def test_direct_host_cleanup_remains_disabled_even_if_other_guards_open(self):
        with (
            patch.object(subject, "HTML_CLEANUP_VERIFIED", True),
            patch.object(operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(subject.os, "open") as opened,
        ):
            with self.assertRaisesRegex(ValueError, "disabled"):
                subject.execute_archive(
                    self.root,
                    archive="unused",
                    key_file="unused",
                    mysql_image="unused",
                    helper_image="unused",
                    host_free_bytes=100,
                    api_id="unused",
                    expected_plan_sha256="a" * 64,
                )
        opened.assert_not_called()

    def test_changed_backup_leaves_quarantined_report(self):
        archive = self.root / "synthetic.enc"
        archive.write_bytes(b"encrypted synthetic backup")
        plan = self.preview()
        snapshot = {
            "admission_version": 4,
            "proof": self.proof,
            "artifacts": self.artifacts,
            "runs": self.runs,
            "certificates": self.certificates,
        }
        calls = 0

        def reload(_):
            nonlocal calls
            calls += 1
            if calls == 2:
                archive.write_bytes(b"changed")
            return snapshot

        with (
            patch.object(subject, "HOST_DIRECT_CLEANUP_VERIFIED", True),
            patch.object(subject, "HTML_CLEANUP_VERIFIED", True),
            patch.object(subject._files, "IMAGE_CLEANUP_VERIFIED", True),
            patch.object(operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(subject, "_archive_evidence", return_value=(archive, self.archived)),
            patch.object(subject, "load_db_snapshot", side_effect=reload),
        ):
            with self.assertRaisesRegex(ValueError, "evidence changed"):
                subject.execute_archive(
                    self.root,
                    archive=archive,
                    key_file="unused",
                    mysql_image="unused",
                    helper_image="unused",
                    host_free_bytes=100,
                    api_id="a" * 64,
                    expected_plan_sha256=subject.plan_digest(plan),
                )
        quarantines = list(self.html.parent.glob(".html-quarantine-*/report.html"))
        self.assertEqual(len(quarantines), 1)
        self.assertEqual(quarantines[0].read_bytes(), self.data)


if __name__ == "__main__":
    unittest.main()
