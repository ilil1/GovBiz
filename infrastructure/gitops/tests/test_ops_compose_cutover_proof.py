"""Free tests of cutover proof binding and failure behavior."""

import json
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_cutover_proof as subject


class CutoverProofTests(unittest.TestCase):
    def setUp(self):
        self.archive = Path("/tmp/synthetic-backup")
        self.proof = Path(str(self.archive) + ".cutover-proof")
        self.ids = {"ops-mysql": "a" * 64}
        self.source = {"synthetic": True}
        self.baseline = {"state_sha256": "b" * 64, "runs": 2}
        self.state = {"state_sha256": "b" * 64, "runs": 2, "completed": 1}
        self.fingerprints = {"synthetic": "volume"}
        self.args = {
            "image": "sha256:" + "c" * 64,
            "project": "synthetic",
            "identities": self.ids,
            "results_volume": "synthetic_ops-results",
            "prefect_volume": "synthetic_prefect-data",
            "source": self.source,
            "query": lambda _: "0",
            "archive": self.archive,
            "key_file": "/tmp/synthetic-key",
        }

    def patches(self, *, db=None, state=None, committed=None):
        return (
            patch.object(subject, "CUTOVER_PROOF_VERIFIED", True),
            patch.object(subject.keys, "read_private_key", return_value=b"synthetic"),
            patch.object(subject, "_context", return_value=self.source),
            patch.object(subject, "_committed", side_effect=committed),
            patch.object(subject.helper, "require_settled"),
            patch.object(subject.recovery, "private_path", side_effect=Path),
            patch.object(
                subject.recovery, "fingerprints", return_value=self.fingerprints
            ),
            patch.object(
                subject, "_archive_fingerprint", return_value=((1, 2), "d" * 64)
            ),
            patch.object(
                subject, "_db_fingerprint", side_effect=db or ["e" * 64, "e" * 64]
            ),
            patch.object(subject, "_inspect_state", return_value=state or self.state),
        )

    @contextmanager
    def environment(self, **kwargs):
        with ExitStack() as stack:
            for item in self.patches(**kwargs):
                stack.enter_context(item)
            yield

    @patch.object(subject, "CUTOVER_PROOF_VERIFIED", False)
    def test_disabled_before_external_access(self):
        with (
            patch.object(subject.keys, "read_private_key") as read,
            self.assertRaisesRegex(ValueError, "disabled"),
        ):
            subject.issue_cutover(**self.args)
        read.assert_not_called()

    def test_issue_requires_actual_matching_inspection_and_committed_cutover(self):
        with (
            self.environment(),
            patch.object(subject.helper, "_read", return_value=self.baseline),
            patch.object(subject.helper, "_write") as write,
        ):
            result = subject.issue_cutover(**self.args)
        self.assertEqual(result, {"status": "VERIFIED", "runs": 2})
        payload = write.call_args.args[2]
        self.assertEqual(payload["state_sha256"], self.baseline["state_sha256"])
        self.assertEqual(payload["backup_sha256"], "d" * 64)
        self.assertEqual(payload["database_sha256"], "e" * 64)

    def test_precommit_proof_binds_actual_state_and_detects_db_change(self):
        with (
            self.environment(),
            patch.object(subject, "_precommit_targets") as targets,
            patch.object(subject.helper, "_read", return_value=self.baseline),
            patch.object(subject.helper, "_write") as write,
        ):
            result = subject.inspect_precommit(**self.args)
        self.assertEqual(result, {"status": "VERIFIED", "runs": 2})
        self.assertEqual(targets.call_count, 2)
        payload = write.call_args.args[2]
        with (
            self.environment(db=["f" * 64]),
            patch.object(subject, "_precommit_targets"),
            patch.object(subject.helper, "_read", side_effect=[self.baseline, payload]),
            self.assertRaisesRegex(ValueError, "no longer matches"),
        ):
            subject.verify_precommit(**self.args)

    def test_precommit_target_failure_never_issues_proof(self):
        with (
            self.environment(),
            patch.object(
                subject, "_precommit_targets", side_effect=ValueError("target")
            ),
            patch.object(subject.helper, "_write") as write,
            self.assertRaisesRegex(ValueError, "target"),
        ):
            subject.inspect_precommit(**self.args)
        write.assert_not_called()

    def test_verified_precommit_rechecks_targets_and_context(self):
        payload = {
            "version": 1,
            "project": "synthetic",
            "identities": self.ids,
            "image": self.args["image"],
            "results_volume": self.args["results_volume"],
            "prefect_volume": self.args["prefect_volume"],
            "fingerprints": self.fingerprints,
            "backup_sha256": "d" * 64,
            "state_sha256": "b" * 64,
            "runs": 2,
            "database_sha256": "e" * 64,
        }
        with (
            self.environment(db=["e" * 64]),
            patch.object(subject, "_precommit_targets") as targets,
            patch.object(subject.helper, "_read", side_effect=[self.baseline, payload]),
        ):
            self.assertIsNone(subject.verify_precommit(**self.args))
        self.assertEqual(targets.call_count, 2)

    def test_failed_or_uncommitted_comparison_never_issues_proof(self):
        changed = {**self.state, "state_sha256": "f" * 64}
        for options in ({"state": changed}, {"committed": ValueError("uncommitted")}):
            with (
                self.environment(**options),
                patch.object(subject.helper, "_read", return_value=self.baseline),
                patch.object(subject.helper, "_write") as write,
                self.assertRaises(ValueError),
            ):
                subject.issue_cutover(**self.args)
            self.assertFalse(
                any(
                    str(call.args[0]).endswith(".cutover-proof")
                    for call in write.call_args_list
                )
            )

    def test_retry_reuses_authenticated_completed_inspection_without_starting_another(
        self,
    ):
        with patch.object(
            subject.recovery, "fingerprints", return_value=self.fingerprints
        ):
            before = subject._state_payload(
                image=self.args["image"],
                project=self.args["project"],
                identities=self.ids,
                results_volume=self.args["results_volume"],
                prefect_volume=self.args["prefect_volume"],
                source=self.source,
                baseline=self.baseline,
                archive_sha256="d" * 64,
                database_sha256="e" * 64,
            )

        def read(path, _key):
            name = str(path)
            if name.endswith(".cutover-inspect-before"):
                return before
            if name.endswith(".cutover-inspect.migration-success"):
                return self.state
            return self.baseline

        def exists(path):
            return str(path).endswith(
                (
                    ".cutover-inspect-before",
                    ".migration-intent",
                    ".migration-helper",
                    ".cutover-inspect.migration-success",
                )
            )

        with (
            self.environment(),
            patch.object(subject.os.path, "lexists", side_effect=exists),
            patch.object(subject.helper, "_read", side_effect=read),
            patch.object(subject.helper, "_write") as write,
            patch.object(subject, "_inspect_state") as inspect,
        ):
            self.assertEqual(
                subject.issue_cutover(**self.args), {"status": "VERIFIED", "runs": 2}
            )
        inspect.assert_not_called()
        self.assertTrue(str(write.call_args.args[0]).endswith(".cutover-proof"))

    def test_retry_with_unsettled_inspection_never_starts_another(self):
        with patch.object(
            subject.recovery, "fingerprints", return_value=self.fingerprints
        ):
            before = subject._state_payload(
                image=self.args["image"],
                project=self.args["project"],
                identities=self.ids,
                results_volume=self.args["results_volume"],
                prefect_volume=self.args["prefect_volume"],
                source=self.source,
                baseline=self.baseline,
                archive_sha256="d" * 64,
                database_sha256="e" * 64,
            )

        def read(path, _key):
            return (
                before
                if str(path).endswith(".cutover-inspect-before")
                else self.baseline
            )

        def settled(output, *_args):
            if str(output).endswith(".cutover-inspect"):
                raise ValueError("inspection uncertain")

        with (
            self.environment(),
            patch.object(
                subject.os.path,
                "lexists",
                side_effect=lambda path: str(path).endswith(
                    (".cutover-inspect-before", ".cutover-inspect.migration-intent")
                ),
            ),
            patch.object(subject.helper, "_read", side_effect=read),
            patch.object(subject.helper, "require_settled", side_effect=settled),
            patch.object(subject.helper, "_write") as write,
            patch.object(subject, "_inspect_state") as inspect,
            self.assertRaisesRegex(ValueError, "inspection uncertain"),
        ):
            subject.issue_cutover(**self.args)
        inspect.assert_not_called()
        write.assert_not_called()

    def test_verification_allows_postcutover_activity_but_rejects_changed_image(self):
        payload = {
            "version": 1,
            "project": "synthetic",
            "identities": self.ids,
            "image": self.args["image"],
            "results_volume": self.args["results_volume"],
            "prefect_volume": self.args["prefect_volume"],
            "fingerprints": self.fingerprints,
            "backup_sha256": "d" * 64,
            "state_sha256": "b" * 64,
            "runs": 2,
            "database_sha256": "e" * 64,
        }
        with (
            self.environment(db=["f" * 64]),
            patch.object(subject.helper, "_read", side_effect=[payload, self.baseline]),
            patch.object(
                subject,
                "_db_fingerprint",
                side_effect=AssertionError("unexpected DB hash"),
            ),
        ):
            self.assertIsNone(subject.verify_cutover(self.proof, **self.args))
        with (
            self.environment(),
            patch.object(subject.helper, "_read", side_effect=[payload, self.baseline]),
            self.assertRaisesRegex(ValueError, "no longer matches"),
        ):
            subject.verify_cutover(
                self.proof, **{**self.args, "image": "sha256:" + "f" * 64}
            )

    def test_table_name_validation_rejects_sql_injection(self):
        with self.assertRaisesRegex(ValueError, "inventory"):
            subject._db_fingerprint(lambda _: "bad;drop table x")

    def test_inspection_rejects_untracked_record_prefix_before_io(self):
        with (
            patch.object(subject.helper, "write_intent") as write,
            self.assertRaisesRegex(ValueError, "Invalid cutover inspection record"),
        ):
            subject._inspect_state(
                None, None, None, {}, None, {}, None, record_suffix="other"
            )
        write.assert_not_called()

    def test_inspection_seals_observed_state_for_recovery(self):
        source = {
            "ops-service": {
                "Config": {
                    "Env": [
                        "DJANGO_SECRET_KEY=synthetic",
                        "DB_NAME=govbiz_ops_llmops",
                        "DB_USER=synthetic",
                        "DB_PASSWORD=synthetic",
                    ]
                },
                "Mounts": [
                    {
                        "Destination": "/evaluation-data",
                        "Type": "bind",
                        "Source": "/synthetic",
                        "RW": False,
                    }
                ],
            }
        }
        with (
            patch.object(
                subject.runner, "_file_hashes", return_value={"synthetic": "d" * 64}
            ),
            patch.object(subject.helper, "write_intent"),
            patch.object(subject.helper, "write_identity"),
            patch.object(subject.helper, "require_stopped"),
            patch.object(subject.helper, "require_settled"),
            patch.object(subject.helper, "write_success") as success,
            patch.object(
                subject.storage,
                "run",
                side_effect=[b"a" * 64, json.dumps(self.state).encode()],
            ),
        ):
            observed = subject._inspect_state(
                self.archive,
                b"synthetic",
                self.args["image"],
                self.ids,
                self.args["results_volume"],
                source,
                self.args["query"],
            )
        self.assertEqual(observed, self.state)
        report = success.call_args.args[2]
        self.assertEqual(report["state_sha256"], self.state["state_sha256"])
        self.assertEqual(report["runs"], self.state["runs"])

    def test_database_fingerprint_ignores_admission_and_session_churn(self):
        calls = []

        def query(sql):
            calls.append(sql)
            if sql.startswith("SELECT table_name"):
                return "django_session\nevaluations_evaluationadmission\nevaluations_evaluationbudget"
            return "govbiz_ops_llmops.evaluations_evaluationbudget\t42"

        self.assertRegex(subject._db_fingerprint(query), r"^[a-f0-9]{64}$")
        self.assertEqual(len(calls), 2)
        self.assertIn("evaluationbudget", calls[1])


if __name__ == "__main__":
    unittest.main()
