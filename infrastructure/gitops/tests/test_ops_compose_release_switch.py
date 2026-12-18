import unittest
from contextlib import ExitStack
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_release_switch as switch


class SwitchTests(unittest.TestCase):
    def setUp(self):
        self.ids = {name: str(i) * 64 for i, name in enumerate(switch.quiet.ALL_SERVICES, 1)}
        self.source = {
            name: {
                "State": {"Running": False},
                "Config": {"Labels": {"com.docker.compose.project.working_dir": "/work"}},
            }
            for name in switch.quiet.ALL_SERVICES
        }
        image = "sha256:" + "a" * 64
        self.plan = {
            "project_directory": "/work",
            "compose_files": ["/a"],
            "env_files": [],
            "target_compose_files": ["/a", "/b"],
            "target_env_files": [],
            "target_images": {name: image for name in switch.journal.SERVICES},
        }
        self.kwargs = dict(
            project="synthetic",
            identities=self.ids,
            source=self.source,
            query=lambda _: "0",
            key_file="/key",
            results_volume="results",
            prefect_volume="prefect",
            plan=self.plan,
        )

    @patch.object(switch, "SWITCH_VERIFIED", False)
    def test_default_guard_refuses_before_docker(self):
        with (
            patch.object(switch.recovery, "require_journal_lock"),
            patch.object(switch.helper.storage, "run") as run,
            self.assertRaisesRegex(ValueError, "disabled"),
        ):
            switch.switch_locked("/archive", b"key", **self.kwargs)
        run.assert_not_called()

    def run_switch(self, failed=False, interrupted=False):
        actions = []
        current = {"synthetic": True}
        record = {"running": {name: True for name in switch.quiet.WRITER_SERVICES}}
        newids = {name: str(i + 6) * 64 for i, name in enumerate(switch.journal.SERVICES)}

        def run(command, **kwargs):
            service = command[-1]
            actions.append("create:" + service)
            if interrupted and service == "ops-sync":
                raise KeyboardInterrupt()
            if failed and service == "ops-sync":
                raise ValueError("synthetic create failure")
            return b""

        with ExitStack() as stack:
            for obj, name in (
                (switch, "SWITCH_VERIFIED"),
                (switch.partial, "PARTIAL_ROLLBACK_VERIFIED"),
                (switch.commit, "COMMITTED_CUTOVER_VERIFIED"),
                (switch.resume, "RESUME_NEW_VERIFIED"),
            ):
                stack.enter_context(patch.object(obj, name, True))
            stack.enter_context(patch("infrastructure.compose.scripts.ops_compose_cutover_proof.CUTOVER_PROOF_VERIFIED", True))
            stack.enter_context(
                patch("infrastructure.compose.scripts.ops_compose_release_runtime.RUNTIME_EVIDENCE_VERIFIED", True)
            )
            stack.enter_context(patch.object(switch.recovery, "require_journal_lock"))
            stack.enter_context(
                patch.object(switch.recovery, "read_journal", return_value=(record, (1, 2)))
            )
            stack.enter_context(patch.object(switch.quiet, "check_quiet"))
            stack.enter_context(patch.object(switch.quiet, "inspect_source", return_value=current))
            for obj, name in (
                (switch.journal, "create_journal"),
                (switch.target, "record_baseline"),
                (switch.journal, "record_replacement_intent"),
                (switch.partial, "_record_partial_target_locked"),
                (switch.journal, "record_replacement_targets"),
                (switch.target, "verify_targets"),
            ):
                stack.enter_context(patch.object(obj, name))
            stack.enter_context(patch.object(switch.helper.storage, "run", side_effect=run))
            stack.enter_context(
                patch.object(
                    switch, "_service_id", side_effect=lambda project, service: newids[service]
                )
            )
            pre = stack.enter_context(
                patch(
                    "infrastructure.compose.scripts.ops_compose_cutover_proof.inspect_precommit",
                    side_effect=lambda **k: actions.append("precommit"),
                )
            )
            marker = stack.enter_context(
                patch.object(
                    switch.commit,
                    "_commit_locked",
                    side_effect=lambda *a, **k: actions.append("marker"),
                )
            )
            issued = stack.enter_context(
                patch(
                    "infrastructure.compose.scripts.ops_compose_cutover_proof.issue_cutover",
                    side_effect=lambda **k: actions.append("proof"),
                )
            )
            start = stack.enter_context(
                patch.object(
                    switch.resume,
                    "_resume_locked",
                    side_effect=lambda *a, **k: (
                        actions.append("resume") or {"status": "RESTORED_NEW"}
                    ),
                )
            )
            if failed or interrupted:
                stack.enter_context(patch.object(switch.journal, "guard_original_recovery"))
                rollback = stack.enter_context(
                    patch.object(
                        switch,
                        "_rollback_locked",
                        return_value={"status": "RESTORED_ORIGINAL", "identities": self.ids},
                    )
                )
                result = switch.switch_locked("/archive", b"key", **self.kwargs)
                self.assertEqual(result["status"], "RESTORED_ORIGINAL")
                rollback.assert_called_once()
                pre.assert_not_called()
                marker.assert_not_called()
                issued.assert_not_called()
                start.assert_not_called()
            else:
                result = switch.switch_locked("/archive", b"key", **self.kwargs)
                self.assertEqual(result["status"], "RESTORED_NEW")
                self.assertEqual(actions[-4:], ["precommit", "marker", "proof", "resume"])

    def test_success_sequence(self):
        self.run_switch()

    def test_create_failure_never_commits_or_resumes(self):
        self.run_switch(failed=True)

    def test_interrupt_restores_confirmed_originals(self):
        self.run_switch(interrupted=True)


if __name__ == "__main__":
    unittest.main()
