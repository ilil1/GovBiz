"""Synthetic sparse-file boundaries for the existing maintenance snapshot helpers."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "llmops/backup"))
import ops_snapshot_files as compose_files  # noqa: E402
from infrastructure.backup.scripts import ops_volume_restore_probe as volume_probe  # noqa: E402

MIB = 1024 * 1024


def sparse(path, size):
    with path.open("wb") as stream:
        stream.truncate(size)


class SnapshotSizeBoundaries(unittest.TestCase):
    def test_existing_single_volume_limit_rejects_124_mib(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sparse(root / "synthetic-result", 124 * MIB)
            with self.assertRaisesRegex(ValueError, "size limit"):
                volume_probe.tree(root)

    def test_existing_compose_limit_counts_results_and_evidence_together(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = root / "results"
            evidence = root / "evidence"
            result.mkdir()
            evidence.mkdir()
            sparse(result / "synthetic-result", 124 * MIB)
            sparse(evidence / "synthetic-evidence", 5 * MIB)
            with patch.object(compose_files, "ROOTS", {"results": result, "evidence": evidence}):
                with patch.object(Path, "read_bytes", return_value=b""):
                    with self.assertRaisesRegex(ValueError, "supported size"):
                        compose_files.collect()


if __name__ == "__main__":
    unittest.main()
