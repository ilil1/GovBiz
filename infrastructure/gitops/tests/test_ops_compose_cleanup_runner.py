import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ops_compose_cleanup_runner as runner


class CleanupRunnerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.archive = Path(directory.name) / "backup.enc"
        self.archive.write_bytes(b"synthetic backup")
        self.ids = {
            name: str(index) * 64 for index, name in enumerate(quiet_names(), 1)
        }
        self.image = "sha256:" + "f" * 64
        self.source = {
            name: {"State": {"Running": False}, "Image": self.image}
            for name in self.ids
        }
        self.source["ops-service"]["Config"] = {
            "Env": [
                "DJANGO_SECRET_KEY=synthetic",
                "DB_NAME=govbiz_ops_llmops",
                "DB_USER=synthetic",
                "DB_PASSWORD=synthetic",
            ]
        }
        self.plan = {"eligible": [], "excluded": 0, "deletion_supported": False}
        self.response = self.plan
        self.options = {
            "output": "unused",
            "key": b"x",
            "image": self.image,
            "project": "synthetic",
            "identities": self.ids,
            "results_volume": "synthetic_ops-results",
            "prefect_volume": "synthetic_prefect-data",
            "source": self.source,
            "query": lambda _: "0",
            "archive": self.archive,
            "key_file": "unused",
            "host_free_bytes": 10**9,
        }
        self.calls = []
        self.mutate_on_start = False
        self.success = None

    def run_docker(self, args, **kwargs):
        self.calls.append((args, kwargs))
        if args[1:3] == ["image", "inspect"]:
            return self.image.encode()
        if args[1] == "create":
            return ("a" * 64).encode()
        if args[1] == "start":
            if self.mutate_on_start:
                self.archive.write_bytes(b"changed backup")
            return json.dumps(self.response).encode()
        raise AssertionError("Unexpected Docker command")

    def invoke(self, reviewed_plan=None):
        with (
            patch.object(runner, "CLEANUP_HELPER_VERIFIED", True),
            patch.object(runner.operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(runner.quiet, "inspect_source", return_value=self.source),
            patch.object(runner.quiet, "_check_volume_fingerprints"),
            patch.object(runner.quiet, "check_quiet"),
            patch.object(runner.schedule, "guard_window"),
            patch.object(runner.storage, "run", side_effect=self.run_docker),
            patch(
                "ops_compose_html_cleanup._archive_evidence",
                return_value=("unused", {}),
            ),
            patch("ops_compose_html_cleanup.HTML_CLEANUP_VERIFIED", True),
            patch.object(runner, "_require_cutover") as cutover,
            patch.object(runner, "_hashes", return_value={"synthetic": "a" * 64}),
            patch.object(runner.helper, "write_intent"),
            patch.object(runner.helper, "write_identity"),
            patch.object(runner.helper, "require_stopped") as stopped,
            patch.object(runner.helper, "write_success") as success,
        ):
            self.success = success
            result = (
                runner.preview_in_helper(**self.options)
                if reviewed_plan is None
                else runner.cleanup_in_helper(
                    reviewed_plan=reviewed_plan,
                    cutover_proof="synthetic",
                    **self.options,
                )
            )
            if reviewed_plan is not None:
                self.assertEqual(cutover.call_count, 2)
            return result, stopped, success

    @patch.object(runner, "CLEANUP_HELPER_VERIFIED", False)
    def test_disabled_before_io(self):
        with (
            patch.object(runner.storage, "run") as docker,
            self.assertRaisesRegex(ValueError, "disabled"),
        ):
            runner.preview_in_helper(**self.options)
        docker.assert_not_called()

    def test_pinned_preview_uses_read_only_exact_volume_and_no_logs(self):
        plan, stopped, success = self.invoke()
        self.assertEqual(plan, self.plan)
        created = next(args for args, _ in self.calls if args[1] == "create")
        self.assertIn(
            "type=volume,src=synthetic_ops-results,dst=/results,readonly", created
        )
        self.assertIn("container:" + self.ids["ops-mysql"], created)
        self.assertIn("--log-driver=none", created)
        stopped.assert_called_once()
        success.assert_called_once()

    def test_unverified_candidate_blocks_success(self):
        self.plan["excluded"] = 1
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.invoke()

    def test_apply_uses_pinned_writable_volume_only_with_both_guards(self):
        self.response = {"status": "VERIFIED", "deleted": 0}
        result, stopped, success = self.invoke(reviewed_plan=self.plan)
        self.assertEqual(result, self.response)
        created = next(args for args, _ in self.calls if args[1] == "create")
        self.assertIn("type=volume,src=synthetic_ops-results,dst=/results", created)
        self.assertNotIn(
            "type=volume,src=synthetic_ops-results,dst=/results,readonly", created
        )
        stopped.assert_called_once()
        success.assert_called_once()

    def test_apply_stays_disabled_before_io_when_html_guard_is_closed(self):
        with (
            patch.object(runner, "CLEANUP_HELPER_VERIFIED", True),
            patch.object(runner.operation, "SYNC_RECOVERY_VERIFIED", True),
            patch.object(runner.storage, "run") as docker,
            self.assertRaisesRegex(ValueError, "disabled"),
        ):
            runner.cleanup_in_helper(reviewed_plan=self.plan, **self.options)
        docker.assert_not_called()

    def test_apply_requires_cutover_evidence_before_archive_or_docker_io(self):
        with (
            patch.object(runner, "CLEANUP_HELPER_VERIFIED", True),
            patch.object(runner.operation, "SYNC_RECOVERY_VERIFIED", True),
            patch("ops_compose_html_cleanup.HTML_CLEANUP_VERIFIED", True),
            patch.object(runner, "_pinned_archive") as archive,
            patch.object(runner.storage, "run") as docker,
            self.assertRaisesRegex(ValueError, "cutover evidence"),
        ):
            runner.cleanup_in_helper(reviewed_plan=self.plan, **self.options)
        archive.assert_not_called()
        docker.assert_not_called()

    def test_archive_pin_rejects_replacement_and_mutation(self):
        with runner._pinned_archive(self.archive) as check:
            replacement = self.archive.with_name("replacement")
            replacement.write_bytes(b"synthetic backup")
            replacement.replace(self.archive)
            with self.assertRaisesRegex(ValueError, "changed"):
                check()
        with runner._pinned_archive(self.archive) as check:
            self.archive.write_bytes(b"modified backup!")
            with self.assertRaisesRegex(ValueError, "changed"):
                check()

    def test_apply_does_not_record_success_if_backup_changes_during_helper(self):
        self.response = {"status": "VERIFIED", "deleted": 0}
        self.mutate_on_start = True
        with self.assertRaisesRegex(ValueError, "changed"):
            self.invoke(reviewed_plan=self.plan)
        self.success.assert_not_called()


def quiet_names():
    return (*runner.quiet.WRITER_SERVICES, "ops-mysql")
