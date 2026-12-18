import unittest
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_release_resume as resume


class ResumeBindPathTests(unittest.TestCase):
    def test_bind_source_normalization_keeps_other_fields_strict(self):
        import copy

        api = {
            "Config": {"Env": ["LLMOPS_RESULTS_DIR=/results", "LLMOPS_EVIDENCE_DIR=/evaluation-data"]},
            "Mounts": [
                {"Type": "volume", "Source": "/volume", "Destination": "/results", "RW": True, "Name": "results"},
                {"Type": "bind", "Source": "C:/Users/Test/GovBiz/data", "Destination": "/evaluation-data", "RW": False},
            ],
        }
        sync = copy.deepcopy(api)
        sync["Mounts"][1]["Source"] = "/run/desktop/mnt/host/c/Users/Test/GovBiz/data"
        resume._same_data_access(api, sync)
        sync["Mounts"][1]["Source"] = "/run/desktop/mnt/host/c/Users/Test/Other/data"
        with self.assertRaises(ValueError):
            resume._same_data_access(api, sync)
        sync = copy.deepcopy(api)
        sync["Mounts"][0]["Source"] = "/other-volume"
        with self.assertRaises(ValueError):
            resume._same_data_access(api, sync)


class ResumeTests(unittest.TestCase):
    def test_api_and_sync_require_same_readable_data(self):
        import copy

        item = {
            "Config": {
                "Env": ["LLMOPS_RESULTS_DIR=/results", "LLMOPS_EVIDENCE_DIR=/evaluation-data"]
            },
            "Mounts": [
                {
                    "Type": "volume",
                    "Source": "/a",
                    "Destination": "/results",
                    "RW": True,
                    "Name": "v",
                },
                {"Type": "bind", "Source": "/b", "Destination": "/evaluation-data", "RW": False},
            ],
        }
        other = copy.deepcopy(item)
        resume._same_data_access(item, other)
        other["Mounts"][0]["Source"] = "/different"
        with self.assertRaises(ValueError):
            resume._same_data_access(item, other)
        other = copy.deepcopy(item)
        other["Mounts"][1]["RW"] = True
        with self.assertRaises(ValueError):
            resume._same_data_access(item, other)

    def test_callbacks_run_in_order_before_journal_removal(self):
        old = {"identities": {}, "fingerprints": {}}
        source = {"synthetic": 1}
        ids = {"ops-service": "a", "ops-sync": "b", "evaluation-runner": "c"}
        calls = []

        def restore(record, query, *, before_resume, after_ready, after_complete):
            self.assertEqual(record["identities"], ids)
            before_resume()
            after_ready()
            after_complete()

        with (
            patch.object(resume, "RESUME_NEW_VERIFIED", True),
            patch.object(resume.runtime, "RUNTIME_EVIDENCE_VERIFIED", True),
            patch.object(resume.recovery, "require_journal_lock"),
            patch.object(resume.commit, "verify"),
            patch.object(resume.recovery, "private_path", side_effect=lambda p: p),
            patch.object(resume.helper, "_read", return_value=old),
            patch.object(resume.recovery, "_validate", side_effect=lambda x: x),
            patch.object(resume.recovery, "read_journal", return_value=(old, (1, 2))),
            patch.object(resume.recovery, "fingerprints", return_value={"new": 1}),
            patch.object(resume.recovery, "remove_journal") as removed,
            patch.object(resume.api_last, "restore_api_last", side_effect=restore),
            patch.object(
                resume, "_pre_resume", side_effect=lambda *a: calls.append("pre") or {"ok": True}
            ),
            patch.object(resume, "_post_ready", side_effect=lambda *a: calls.append("ready")),
            patch.object(resume, "_post_complete", side_effect=lambda *a: calls.append("complete")),
        ):
            result = resume._resume_locked(
                "/archive",
                b"key",
                project="synthetic",
                identities=ids,
                source=source,
                query=lambda _: "0",
            )
        self.assertEqual(result["status"], "RESTORED_NEW")
        self.assertEqual(calls, ["pre", "ready", "complete"])
        removed.assert_called_once()

    def test_lost_completion_reply_verifies_live_writers_before_journal_removal(self):
        from contextlib import ExitStack

        ids = {name: name for name in (*resume.journal.SERVICES, "prefect", "ops-mysql")}
        record = {"project": "synthetic", "results_volume": "results", "prefect_volume": "prefect"}
        marker = {
            "project": "synthetic",
            "identities": ids,
            "origin_sha256": "digest",
            "precommit_sha256": "digest",
            "backup": "digest",
            "fingerprints": {"ok": 1},
        }
        receipt = {
            "project": "synthetic",
            "identities": ids,
            "backup": "digest",
            "runtime_sha256": "digest",
        }
        runtime = {
            "project": "synthetic",
            "identities": ids,
            "backup": "digest",
            "snapshots": {name: name for name in resume.journal.SERVICES},
        }

        def read(path, _key):
            if path.endswith(".compose-cutover-commit"):
                return marker
            if path.endswith(".compose-cutover-resume-success"):
                return receipt
            if path.endswith(".compose-cutover-runtime"):
                return runtime
            if path.endswith(".compose-cutover-origin"):
                return record
            return {"project": "synthetic", "backup_sha256": "digest", "backup": "digest"}

        def run(changed=False, unhealthy=False, bad_hash=False):
            with ExitStack() as stack:
                stack.enter_context(
                    patch.object(resume.recovery, "private_path", side_effect=lambda p: p)
                )
                stack.enter_context(patch.object(resume.helper, "_read", side_effect=read))
                stack.enter_context(
                    patch.object(resume.recovery, "_validate", side_effect=lambda x: x)
                )
                stack.enter_context(
                    patch.object(resume, "_archive_fingerprint", return_value=(0, "digest"))
                )
                stack.enter_context(patch.object(resume.quiet, "inspect_source", return_value={}))
                stack.enter_context(patch.object(resume.quiet, "_check_volume_fingerprints"))
                stack.enter_context(
                    patch.object(resume.recovery, "fingerprints", return_value={"ok": 1})
                )
                stack.enter_context(
                    patch.object(
                        resume,
                        "_running_snapshot",
                        side_effect=lambda name, *_: "changed" if changed else name,
                    )
                )
                running = stack.enter_context(
                    patch.object(
                        resume.api_last,
                        "_running",
                        side_effect=ValueError("unhealthy") if unhealthy else None,
                    )
                )
                stack.enter_context(patch.object(resume.api_last, "_api_ready"))
                stack.enter_context(
                    patch.object(
                        resume.recovery, "recovery_plan", return_value={"needs_resume": False}
                    )
                )
                stack.enter_context(patch.object(resume.os.path, "lexists", return_value=True))
                stack.enter_context(
                    patch.object(resume.recovery, "read_journal", return_value=(record, (1, 2)))
                )
                removed = stack.enter_context(patch.object(resume.recovery, "remove_journal"))
                if bad_hash:
                    marker["precommit_sha256"] = "different"
                if changed or unhealthy or bad_hash:
                    expected = (
                        "runtime changed"
                        if changed
                        else ("unhealthy" if unhealthy else "evidence differs")
                    )
                    with self.assertRaisesRegex(ValueError, expected):
                        resume._completed_after_lost_reply(
                            "/archive", b"key", "synthetic", ids, {}, None
                        )
                    removed.assert_not_called()
                else:
                    result = resume._completed_after_lost_reply(
                        "/archive", b"key", "synthetic", ids, {}, None
                    )
                    self.assertEqual(result["status"], "RESTORED_NEW")
                    removed.assert_called_once()
                    running.assert_called_once_with("prefect", require_health=True)
                marker["precommit_sha256"] = "digest"

        run()
        run(changed=True)
        run(unhealthy=True)
        run(bad_hash=True)

    def test_resume_uses_existing_completion_receipt_without_restarting(self):
        with (
            patch.object(resume, "RESUME_NEW_VERIFIED", True),
            patch.object(resume.runtime, "RUNTIME_EVIDENCE_VERIFIED", True),
            patch.object(resume.recovery, "require_journal_lock"),
            patch.object(resume.os.path, "lexists", return_value=True),
            patch.object(
                resume, "_completed_after_lost_reply", return_value={"status": "RESTORED_NEW"}
            ) as completed,
            patch.object(resume.api_last, "restore_api_last") as restore,
        ):
            result = resume._resume_locked(
                "/archive", b"key", project="synthetic", identities={}, source={}, query=None
            )
        self.assertEqual(result["status"], "RESTORED_NEW")
        completed.assert_called_once()
        restore.assert_not_called()

    def test_retry_cli_fails_closed_before_reading_evidence_when_disabled(self):
        with (
            patch("sys.argv", ["resume", "--archive", "/synthetic", "--key-file", "/key"]),
            patch.object(resume, "RESUME_NEW_VERIFIED", False),
            patch.object(resume.helper, "_read") as read,
            self.assertRaises(SystemExit) as raised,
        ):
            resume.main()
        self.assertEqual(raised.exception.code, 1)
        read.assert_not_called()

    @patch.object(resume, "RESUME_NEW_VERIFIED", False)
    def test_guard_is_closed_by_default(self):
        with self.assertRaisesRegex(ValueError, "disabled"):
            resume.resume(
                "/archive",
                b"key",
                project="synthetic",
                identities={},
                source={},
                query=lambda _: "0",
            )


if __name__ == "__main__":
    unittest.main()
