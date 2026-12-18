import copy
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_release_runtime as runtime


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.ids = {
            name: str(i) * 64
            for i, name in enumerate(
                ("ops-service", "ops-sync", "evaluation-runner", "prefect", "ops-mysql"), 1
            )
        }
        self.marker = {"project": "synthetic", "backup": "a" * 64, "identities": self.ids}
        self.prior = {
            name: {
                "image": "sha256:" + "b" * 64,
                "started_at": "2026-01-01T00:00:00Z",
                "restart_count": 0,
            }
            for name in runtime.journal.SERVICES
        }
        self.saved = {
            "version": 1,
            **self.marker,
            "snapshots": self.prior,
            "state_sha256": "c" * 64,
            "runs": 1,
        }
        self.record = {
            "project": "synthetic",
            "identities": self.ids,
            "running": {name: True for name in runtime.journal.SERVICES},
            "results_volume": "results",
            "prefect_volume": "prefect",
        }
        self.current = {
            name: {
                "Id": self.ids[name],
                "Image": self.prior[name]["image"],
                "RestartCount": 0,
                "State": {
                    "Status": "exited",
                    "Running": False,
                    "Restarting": False,
                    "StartedAt": "2026-01-01T00:00:00Z",
                    "FinishedAt": "2026-01-01T01:00:00Z",
                    "ExitCode": 0,
                },
            }
            for name in runtime.journal.SERVICES
        }

    @patch.object(runtime, "RUNTIME_EVIDENCE_VERIFIED", False)
    def test_guard_is_closed(self):
        with self.assertRaisesRegex(ValueError, "disabled"):
            runtime.record_stopped_runtime(
                "/archive", b"key", identities=self.ids, source=self.current, stop_output="/stop"
            )

    def test_stopped_identity_restart_and_signed_proof_are_checked(self):
        records = {}
        completion = {
            "version": 1,
            "project": "synthetic",
            "backup": "a" * 64,
            "identities": self.ids,
            "runtime_sha256": "a" * 64,
            "gate_version": 2,
        }

        def read(path, key):
            if str(path).endswith(".compose-cutover-commit"):
                return self.marker
            if str(path).endswith(".compose-cutover-resume-success"):
                return completion
            if str(path).endswith(".compose-cutover-runtime"):
                return self.saved
            return records[str(path)]

        def write(path, key, value):
            records[str(path)] = copy.deepcopy(value)

        with (
            patch.object(runtime, "RUNTIME_EVIDENCE_VERIFIED", True),
            patch.object(runtime.recovery, "journal_lock", return_value=nullcontext()),
            patch.object(runtime.recovery, "require_journal_lock"),
            patch.object(runtime.recovery, "private_path", side_effect=lambda p: p),
            patch.object(runtime.recovery, "read_journal", return_value=(self.record, (1, 2))),
            patch.object(runtime.recovery, "fingerprints", return_value={"synthetic": 1}),
            patch.object(runtime.helper, "_read", side_effect=read),
            patch.object(runtime.helper, "_write", side_effect=write),
            patch.object(runtime.quiet, "inspect_source", return_value=self.current),
            patch.object(runtime.quiet, "_check_volume_fingerprints"),
            patch.object(runtime, "_archive_fingerprint", return_value=((1,), "a" * 64)),
        ):
            runtime.record_stopped_runtime(
                "/archive", b"key", identities=self.ids, source=self.current, stop_output="/stop"
            )
            runtime.verify_stopped_runtime(
                "/archive", b"key", identities=self.ids, source=self.current, stop_output="/stop"
            )
            self.current["ops-sync"]["RestartCount"] = 1
            with self.assertRaises(ValueError):
                runtime.verify_stopped_runtime(
                    "/archive",
                    b"key",
                    identities=self.ids,
                    source=self.current,
                    stop_output="/stop",
                )


if __name__ == "__main__":
    unittest.main()
