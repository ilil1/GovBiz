"""Offline checks for fault isolation, restoration and strict HTTP evidence."""

import hashlib
import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from infrastructure.gitops.scripts.smoke import smoke_ops_results as smoke

RUN_ID = "8f54ebfc-8692-4f71-836e-8ad9debce471"
PROJECT = "govbiz-bridge-smoke-0123456789"
NK = ["kubectl", "--context", "kind-" + PROJECT, "-n", "govbiz-msa"]
RUN = {
    "id": RUN_ID,
    "status": "COMPLETED",
    "model_api_calls": 0,
    "prefect_flow_run_id": RUN_ID,
    "execution_spec_sha256": "a" * 64,
}
RAW = b"<html>" + b"report" * 200 + b"</html>"
FINGERPRINT = hashlib.sha256(RAW).hexdigest()


class AccessEvidenceTests(unittest.TestCase):
    def replies(self):
        checks = {
            key: "PASS"
            for key in (
                "evidence",
                "results_directory",
                "prefect_deployment",
                "result_artifact",
            )
        }
        return [
            (200, {}, json.dumps({"status": "UP"}).encode()),
            (200, {}, json.dumps({"status": "UP"}).encode()),
            (
                200,
                {},
                json.dumps(
                    {
                        "status": "PASS",
                        "storage_transport": "database",
                        "checks": checks,
                    }
                ).encode(),
            ),
            (200, {"Content-Security-Policy": "sandbox allow-scripts;"}, RAW),
        ]

    def check(self, replies, run=None):
        with (
            patch.object(smoke, "authenticated_client"),
            patch.object(
                smoke,
                "completed_run",
                return_value=run or {**RUN, "report_url": "/report"},
            ),
            patch.object(smoke, "response", side_effect=replies),
        ):
            return smoke.check_access("password", RUN, FINGERPRINT)

    def test_recovery_requires_healthy_database_diagnostics(self):
        for change in ({"storage_transport": "http"}, {"status": "FAIL"}, {"checks": {}}):
            with self.subTest(change=change), self.assertRaises(AssertionError):
                replies = self.replies()
                body = json.loads(replies[2][2])
                replies[2] = (200, {}, json.dumps(body | change).encode())
                self.check(replies)

    def test_record_mutation_and_probe_failure_are_not_recovery(self):
        with self.assertRaises(AssertionError):
            self.check(self.replies(), run={**RUN, "model_api_calls": 1})
        replies = self.replies()
        replies[0] = (503, {}, b'{"status":"DOWN"}')
        with self.assertRaises(AssertionError):
            self.check(replies)

    def test_recovery_requires_original_report_and_sandbox(self):
        self.assertEqual(self.check(self.replies())["report_http_status"], 200)
        for headers, raw in (
            ({"Content-Security-Policy": "sandbox allow-scripts;"}, RAW + b"changed"),
            ({}, RAW),
        ):
            replies = self.replies()
            replies[3] = (200, headers, raw)
            with self.assertRaises((AssertionError, KeyError)):
                self.check(replies)

    def test_http_error_body_is_read_and_connection_closed(self):
        body = io.BytesIO(b'{"detail":"unavailable"}')
        error = HTTPError("http://localhost/report", 404, "missing", {}, body)
        with patch.object(smoke, "build_opener") as opener:
            client = opener.return_value
            client.open.side_effect = error
            self.assertEqual(
                smoke.response(client, "/report", allow_error=True)[0], 404
            )
        self.assertTrue(body.closed)

    def test_startup_http_error_remains_retryable_and_closes_connection(self):
        body = io.BytesIO(b"proxy starting")
        error = HTTPError("http://localhost/login", 503, "starting", {}, body)
        with patch.object(smoke, "build_opener") as opener:
            client = opener.return_value
            client.open.side_effect = error
            with self.assertRaises(HTTPError):
                smoke.response(client, "/login")
        self.assertTrue(body.closed)


class RecoveryEvidenceTests(unittest.TestCase):
    def test_wrong_project_cluster_or_runner_blocks_all_faults(self):
        for project, nk, owner in (
            ("govbiz-ops-preview", NK, PROJECT),
            (PROJECT, ["kubectl", "--context", "kind-user"], PROJECT),
            (PROJECT, NK, "govbiz-ops-preview"),
        ):
            with (
                patch.object(smoke, "execute", side_effect=["container", owner]),
                patch.object(smoke.fork_web, "forwards") as inject,
                self.assertRaises(ValueError),
            ):
                smoke.verify_database(
                    nk,
                    [],
                    {},
                    "password",
                    RUN,
                    FINGERPRINT,
                    {"compose_project": project},
                )
            inject.assert_not_called()

    def test_database_results_require_verified_rollback_and_report_access(self):
        for outcome in ("verified", "failed"):
            report = {"compose_project": "isolated"}
            with (
                self.subTest(outcome=outcome),
                patch.object(smoke, "require_disposable"),
                patch.object(smoke, "execute", return_value=json.dumps(
                    {"missing": "rejected", "corrupt": "rejected", "rollback": outcome}
                )),
                patch.object(smoke.fork_web, "forwards"),
                patch.object(smoke, "check_access", return_value={"probes": "PASS"}) as check,
            ):
                if outcome == "verified":
                    smoke.verify_database([], [], {}, "password", RUN, FINGERPRINT, report)
                    self.assertEqual(report["artifact_recovery"]["status"], "PASS")
                    check.assert_called_once()
                else:
                    with self.assertRaises(AssertionError):
                        smoke.verify_database([], [], {}, "password", RUN, FINGERPRINT, report)
                    self.assertEqual(report["artifact_recovery"]["status"], "FAIL")
                    check.assert_not_called()
