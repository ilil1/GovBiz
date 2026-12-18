import unittest
from contextlib import nullcontext
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_release_commit as commit


class CommitTests(unittest.TestCase):
    def setUp(self):
        self.image = "sha256:" + "a" * 64
        self.key = b"key"
        self.saved = {
            "backup_sha256": "b" * 64,
            "target_images": {"ops-service": self.image, "ops-sync": self.image},
        }
        self.record = {"results_volume": "results", "prefect_volume": "prefect"}
        self.current = {"synthetic": True}
        self.kwargs = dict(
            image=self.image,
            project="synthetic",
            identities={"x": "y"},
            source=self.current,
            query=lambda _: "0",
            key_file="/key",
        )

    @patch.object(commit, "COMMITTED_CUTOVER_VERIFIED", False)
    def test_guard_is_closed_by_default(self):
        with self.assertRaisesRegex(ValueError, "disabled"):
            commit.commit("/archive", self.key, **self.kwargs)

    def test_precommit_failure_cannot_write_marker(self):
        with (
            patch.object(commit, "COMMITTED_CUTOVER_VERIFIED", True),
            patch.object(commit.recovery, "journal_lock", return_value=nullcontext()),
            patch.object(commit.recovery, "require_journal_lock"),
            patch.object(commit, "_context", return_value=(self.saved, self.record, self.current)),
            patch.object(commit.keys, "read_private_key", return_value=self.key),
            patch.object(commit.recovery, "private_path", side_effect=lambda path: path),
            patch.object(commit.os.path, "lexists", return_value=False),
            patch.object(
                commit,
                "_archive_fingerprint",
                side_effect=lambda path: (
                    (1,),
                    "c" * 64
                    if str(path).endswith(".precommit-proof")
                    else self.saved["backup_sha256"],
                ),
            ),
            patch.object(commit, "_old_containers_absent"),
            patch.object(
                commit.recovery, "fingerprints", return_value={"synthetic": "fingerprint"}
            ),
            patch.object(commit.helper, "_write") as write,
            patch("infrastructure.compose.scripts.ops_compose_cutover_proof.verify_precommit") as precommit,
        ):
            marker = commit.commit("/archive", self.key, **self.kwargs)
            precommit.assert_called_once()
            self.assertEqual(write.call_count, 2)
            self.assertEqual(marker["precommit_sha256"], "c" * 64)
            write.reset_mock()
            precommit.side_effect = ValueError("precommit changed")
            with self.assertRaisesRegex(ValueError, "precommit changed"):
                commit.commit("/archive", self.key, **self.kwargs)
            write.assert_not_called()

    def test_nested_lock_rejected_without_waiting(self):
        import os
        import tempfile
        from pathlib import Path

        if os.name != "posix":
            self.skipTest("POSIX lock")
        with tempfile.TemporaryDirectory() as temporary:
            output = str(Path(temporary) / "archive")
            with (
                patch.object(commit, "COMMITTED_CUTOVER_VERIFIED", True),
                patch.object(commit.recovery.keys, "mount_type", return_value="ext4"),
                commit.recovery.journal_lock(output + ".recovery"),
            ):
                with self.assertRaisesRegex(ValueError, "already in use"):
                    commit.commit(output, self.key, **self.kwargs)


if __name__ == "__main__":
    unittest.main()
