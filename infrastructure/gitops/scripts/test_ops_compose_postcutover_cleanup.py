"""Checks the stopped-writer cleanup sequence without live infrastructure."""

import unittest
from types import ModuleType
from unittest.mock import patch

import ops_compose_html_cleanup as html
import ops_compose_maintenance_operation as operation
import ops_compose_postcutover_cleanup as subject
import ops_compose_release_commit as commit
import ops_compose_release_runtime as runtime


class PostCutoverCleanupTests(unittest.TestCase):
    def setUp(self):
        self.lock = self.enterContext(
            patch.object(subject.recovery, "require_journal_lock")
        )
        self.stop = self.enterContext(patch.object(runtime, "_record_stopped_locked"))
        self.source = {
            name: {"State": {"Running": False}}
            for name in subject.quiet.WRITER_SERVICES
        }
        self.args = {
            "output": "synthetic-output",
            "key": b"synthetic",
            "image": "sha256:" + "a" * 64,
            "project": "synthetic",
            "identities": {},
            "results_volume": "synthetic_ops-results",
            "prefect_volume": "synthetic_prefect-data",
            "source": self.source,
            "query": lambda _: "0",
            "archive": "synthetic-backup",
            "key_file": "synthetic-key",
            "host_free_bytes": 10**9,
            "cutover_proof": "synthetic-proof",
            "window_minutes": 30,
        }
        self.plan = {
            "eligible": [{"synthetic": True}],
            "excluded": 0,
            "deletion_supported": False,
        }

    def test_verified_cutover_precedes_preview_and_deletion(self):
        events = []
        with (
            patch.object(subject.quiet, "inspect_source", return_value=self.source),
            patch.object(subject.quiet, "_check_volume_fingerprints"),
            patch.object(
                subject.cleanup,
                "_require_cutover",
                side_effect=lambda *_a, **_k: events.append("cutover"),
            ),
            patch.object(
                subject.cleanup,
                "preview_in_helper",
                side_effect=lambda **_k: events.append("preview") or self.plan,
            ),
            patch.object(
                subject.cleanup,
                "cleanup_in_helper",
                side_effect=lambda **_k: events.append("cleanup") or {"deleted": 1},
            ),
        ):
            result = subject.run_frozen(**self.args)
        self.assertEqual(events, ["cutover", "preview", "cleanup"])
        self.assertEqual(result, {"status": "VERIFIED", "eligible": 1, "deleted": 1})
        self.lock.assert_called_once_with("synthetic-output.recovery")
        self.stop.assert_called_once()

    def test_unheld_journal_lock_prevents_stopped_proof_and_deletion(self):
        self.lock.side_effect = ValueError("lock is not held")
        with (
            patch.object(subject.cleanup, "cleanup_in_helper") as remove,
            self.assertRaisesRegex(ValueError, "lock is not held"),
        ):
            subject.run_frozen(**self.args)
        self.stop.assert_not_called()
        remove.assert_not_called()

    def test_failed_cutover_never_previews_or_deletes(self):
        with (
            patch.object(subject.quiet, "inspect_source", return_value=self.source),
            patch.object(subject.quiet, "_check_volume_fingerprints"),
            patch.object(
                subject.cleanup, "_require_cutover", side_effect=ValueError("cutover")
            ),
            patch.object(subject.cleanup, "preview_in_helper") as preview,
            patch.object(subject.cleanup, "cleanup_in_helper") as remove,
            self.assertRaisesRegex(ValueError, "cutover"),
        ):
            subject.run_frozen(**self.args)
        preview.assert_not_called()
        remove.assert_not_called()

    def test_running_writer_prevents_cutover_and_cleanup(self):
        self.source["ops-service"]["State"]["Running"] = True
        with (
            patch.object(subject.quiet, "inspect_source", return_value=self.source),
            patch.object(subject.quiet, "_check_volume_fingerprints"),
            patch.object(subject.cleanup, "_require_cutover") as cutover,
            self.assertRaisesRegex(ValueError, "writers"),
        ):
            subject.run_frozen(**self.args)
        cutover.assert_not_called()

    def test_options_fail_before_stopping_if_verifier_is_unavailable(self):
        with (
            patch.object(subject.cleanup, "CLEANUP_HELPER_VERIFIED", True),
            patch.object(html, "HTML_CLEANUP_VERIFIED", True),
            patch.dict("sys.modules", {"ops_compose_cutover_proof": None}),
            self.assertRaisesRegex(ValueError, "verification is not available"),
        ):
            operation._check_cleanup_options(
                self.args["image"], "archive", "proof", None
            )

    def test_verified_options_accept_only_separate_upgrade_and_cleanup(self):
        verifier = ModuleType("ops_compose_cutover_proof")
        verifier.CUTOVER_PROOF_VERIFIED = True
        verifier.verify_cutover = lambda *_a, **_k: None
        with (
            patch.object(subject.cleanup, "CLEANUP_HELPER_VERIFIED", True),
            patch.object(html, "HTML_CLEANUP_VERIFIED", True),
            patch.object(commit, "COMMITTED_CUTOVER_VERIFIED", True),
            patch.object(runtime, "RUNTIME_EVIDENCE_VERIFIED", True),
            patch.dict("sys.modules", {"ops_compose_cutover_proof": verifier}),
        ):
            operation._check_cleanup_options(
                self.args["image"], "archive", "proof", None
            )
            with self.assertRaisesRegex(ValueError, "requires"):
                operation._check_cleanup_options(
                    self.args["image"], "archive", "proof", "image"
                )

    def test_disabled_proof_guard_blocks_cleanup_before_writers_stop(self):
        verifier = ModuleType("ops_compose_cutover_proof")
        verifier.CUTOVER_PROOF_VERIFIED = False
        verifier.verify_cutover = lambda *_a, **_k: None
        with (
            patch.object(subject.cleanup, "CLEANUP_HELPER_VERIFIED", True),
            patch.object(html, "HTML_CLEANUP_VERIFIED", True),
            patch.dict("sys.modules", {"ops_compose_cutover_proof": verifier}),
            self.assertRaisesRegex(ValueError, "verification is not available"),
        ):
            operation._check_cleanup_options(
                self.args["image"], "archive", "proof", None
            )


if __name__ == "__main__":
    unittest.main()
