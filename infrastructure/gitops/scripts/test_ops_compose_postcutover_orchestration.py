"""Stopped-writer cleanup orchestration with synthetic Docker and proof data."""

import copy
import unittest
from contextlib import ExitStack, nullcontext
from unittest.mock import patch

import ops_compose_cleanup_runner as cleanup
import ops_compose_cutover_proof as cutover
import ops_compose_html_cleanup as html
import ops_compose_maintenance_operation as operation
import ops_compose_maintenance_quiesce as quiet
import ops_compose_release_commit as commit
import ops_compose_release_runtime as runtime


class PostCutoverOrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.ids = {name: str(i) * 64 for i, name in enumerate(quiet.ALL_SERVICES, 1)}
        self.images = {
            name: {
                "Id": identity,
                "State": {"Running": True},
                "_maintenance_volume_fingerprint": {"volume": name},
            }
            for name, identity in self.ids.items()
        }
        self.events = []
        self.gate = {"accepting": True, "version": 7}
        self.plan = {
            "eligible": [{"synthetic": True}],
            "excluded": 0,
            "deletion_supported": False,
        }
        self.args = {
            "project": "synthetic",
            "identities": self.ids,
            "results_volume": "synthetic_ops-results",
            "prefect_volume": "synthetic_prefect-data",
            "output": "synthetic-cleanup",
            "key_file": "synthetic-key",
            "host_free_bytes": 10**9,
            "stop_and_pause": True,
            "cleanup_image": "sha256:" + "a" * 64,
            "cleanup_archive": "synthetic-archive",
            "cutover_proof": "synthetic-proof",
        }

    def run_scenario(self, *, invalid_proof=False, uncertain_helper=False):
        def inspect_source(*_args):
            return copy.deepcopy(self.images)

        def inspect(identity):
            return copy.deepcopy(
                next(item for item in self.images.values() if item["Id"] == identity)
            )

        def docker(args, **_kwargs):
            action, identity = args[1], args[-1]
            name = next(name for name, item in self.ids.items() if item == identity)
            self.events.append(action + ":" + name)
            self.images[name]["State"]["Running"] = action == "start"
            return b""

        def change(_api, _query, *, accepting, expected_version, request_id):
            self.assertEqual(expected_version, self.gate["version"])
            self.events.append("resume-gate" if accepting else "pause-gate")
            self.gate = {"accepting": accepting, "version": expected_version + 1}
            return self.gate

        def verify(*_args, **_kwargs):
            self.assertTrue(
                all(
                    not self.images[name]["State"]["Running"]
                    for name in quiet.WRITER_SERVICES
                )
            )
            self.assertFalse(self.gate["accepting"])
            self.events.append("verify-proof")
            if invalid_proof:
                raise ValueError("synthetic stale proof")

        def preview(**_kwargs):
            self.events.append("preview")
            return self.plan

        def remove(**kwargs):
            self.assertEqual(kwargs["reviewed_plan"], self.plan)
            self.assertEqual(kwargs["cutover_proof"], "synthetic-proof")
            self.events.append("remove")
            return {"status": "VERIFIED", "deleted": 1}

        def settled(output, *_args):
            if uncertain_helper and str(output).endswith(".cleanup-apply"):
                raise ValueError("synthetic helper uncertain")

        def restore(record, _query):
            self.events.append("restore")
            for name in quiet.WRITER_SERVICES:
                self.images[name]["State"]["Running"] = record["running"][name]
            self.gate = {
                "accepting": record["accepting"],
                "version": self.gate["version"] + 1,
            }

        patches = (
            patch.object(operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(cleanup, "CLEANUP_HELPER_VERIFIED", True),
            patch.object(html, "HTML_CLEANUP_VERIFIED", True),
            patch.object(cutover, "CUTOVER_PROOF_VERIFIED", True),
            patch.object(commit, "COMMITTED_CUTOVER_VERIFIED", True),
            patch.object(runtime, "RUNTIME_EVIDENCE_VERIFIED", True),
            patch.object(
                runtime,
                "_record_stopped_locked",
                side_effect=lambda *_a, **_k: self.events.append("record-stop"),
            ),
            patch("ops_compose_maintenance_recovery.require_journal_lock"),
            patch.object(cutover, "verify_cutover", side_effect=verify),
            patch.object(cleanup, "preview_in_helper", side_effect=preview),
            patch.object(cleanup, "cleanup_in_helper", side_effect=remove),
            patch(
                "ops_compose_maintenance_recovery.journal_lock",
                return_value=nullcontext(),
            ),
            patch(
                "ops_compose_maintenance_key.read_private_key",
                return_value=b"synthetic",
            ),
            patch("ops_compose_maintenance_space.check_destination"),
            patch.object(
                operation,
                "preview",
                return_value={
                    "admission_accepting": True,
                    "admission_version": 7,
                    "sync_running": True,
                },
            ),
            patch.object(quiet, "inspect_source", side_effect=inspect_source),
            patch("ops_compose_maintenance_recovery.fingerprints", return_value={}),
            patch("ops_compose_maintenance_api_last._code_matches", return_value=True),
            patch(
                "ops_compose_maintenance_recovery.write_journal", return_value=(1, 2)
            ),
            patch(
                "ops_compose_maintenance_capture.mysql_query",
                return_value=lambda _: "0",
            ),
            patch.object(operation.storage, "inspect", side_effect=inspect),
            patch.object(operation.storage, "run", side_effect=docker),
            patch.object(
                operation, "admission_status", side_effect=lambda _: self.gate
            ),
            patch.object(operation, "change_admission", side_effect=change),
            patch.object(quiet, "check_quiet", return_value=8),
            patch.object(operation.schedule, "guard_window"),
            patch("ops_compose_upgrade_helper.require_settled", side_effect=settled),
            patch("ops_compose_release_journal.guard_original_recovery"),
        )
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            removed = stack.enter_context(
                patch("ops_compose_maintenance_recovery.remove_journal")
            )
            restored = stack.enter_context(
                patch(
                    "ops_compose_maintenance_api_last.restore_api_last",
                    side_effect=restore,
                )
            )
            try:
                return operation.apply(**self.args)
            finally:
                self.removed, self.restored = removed, restored

    def test_stops_writers_verifies_proof_removes_and_restores(self):
        result = self.run_scenario()
        self.assertEqual(result["deleted"], 1)
        self.assertLess(
            self.events.index("pause-gate"), self.events.index("verify-proof")
        )
        self.assertLess(
            self.events.index("record-stop"), self.events.index("verify-proof")
        )
        self.assertLess(self.events.index("verify-proof"), self.events.index("preview"))
        self.assertLess(self.events.index("preview"), self.events.index("remove"))
        self.assertLess(self.events.index("remove"), self.events.index("restore"))
        self.removed.assert_called_once()
        self.assertTrue(self.gate["accepting"])

    def test_stale_proof_never_previews_or_removes_and_restores(self):
        with self.assertRaisesRegex(ValueError, "stale proof"):
            self.run_scenario(invalid_proof=True)
        self.assertNotIn("preview", self.events)
        self.assertNotIn("remove", self.events)
        self.restored.assert_called_once()

    def test_uncertain_helper_preserves_journal_and_never_restores(self):
        with self.assertRaisesRegex(ValueError, "helper uncertain"):
            self.run_scenario(uncertain_helper=True)
        self.assertIn("remove", self.events)
        self.restored.assert_not_called()
        self.removed.assert_not_called()
        self.assertFalse(self.gate["accepting"])


if __name__ == "__main__":
    unittest.main()
