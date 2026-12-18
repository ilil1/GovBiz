"""The restore rehearsal must cover all three actual completed executions."""

import unittest

from infrastructure.backup.scripts import ops_database_restore_probe
from infrastructure.backup.scripts import ops_volume_restore_probe
from infrastructure.gitops.scripts.smoke import smoke_ops_evaluation
from test_smoke_ops_backup import EXPECTED, RELEASE


class BackupEvidenceTests(unittest.TestCase):
    def test_captures_original_recovered_and_replacement_reports(self):
        rows = list(EXPECTED.items())
        original, recovered, fresh = (
            {
                "request_id": request,
                "prefect_flow_run_id": row["flow_id"],
                "execution_spec_sha256": row["execution_spec_sha256"],
            }
            for request, row in rows
        )
        recovered["id"] = recovered.pop("request_id")
        hashes = ("a" * 64, "b" * 64, "c" * 64)
        expected = smoke_ops_evaluation.backup_evidence(
            original, recovered, fresh, *hashes
        )

        self.assertEqual(set(expected), {request for request, _ in rows})
        for (request, row), report_hash in zip(rows, hashes):
            self.assertEqual(
                expected[request], {**row, "report_sha256": report_hash}
            )
        ops_database_restore_probe.validate_expected(expected, RELEASE)
        self.assertEqual(ops_volume_restore_probe.expected_runs(expected), expected)

    def test_duplicate_run_cannot_satisfy_restore_validation(self):
        request, row = next(iter(EXPECTED.items()))
        run = {
            "request_id": request,
            "id": request,
            "prefect_flow_run_id": row["flow_id"],
            "execution_spec_sha256": row["execution_spec_sha256"],
        }
        expected = smoke_ops_evaluation.backup_evidence(
            run, run, run, "a" * 64, "b" * 64, "c" * 64
        )
        with self.assertRaises(ValueError):
            ops_database_restore_probe.validate_expected(expected, RELEASE)
