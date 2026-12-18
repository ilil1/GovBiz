import hashlib
import io
import signal
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_maintenance_capture as capture
from infrastructure.compose.scripts import ops_compose_maintenance_volume as volume


class CaptureTests(unittest.TestCase):
    def test_scan_matches_stream_and_extracts_only_review_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            request = "12345678-1234-1234-1234-123456789abc"
            (root / request / "evaluation").mkdir(parents=True)
            (root / request / "evaluation" / "manifest.json").write_bytes(b"{}")
            (root / request / "evaluation" / "report.html").write_bytes(b"private html")
            (root / request / "unselected.bin").write_bytes(b"private" * 100)
            stream = io.BytesIO()
            volume.capture(root, stream)
            raw = stream.getvalue()
            chunks = [raw[i : i + capture.CHUNK] for i in range(0, len(raw), capture.CHUNK)]
            metadata, entries = capture.inspect_stream(chunks, extract=True)
            self.assertEqual(metadata["stream_sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(metadata["stream_bytes"], len(raw))
            self.assertEqual(
                set(entries),
                {request + "/evaluation/manifest.json", request + "/evaluation/report.html"},
            )
            html = entries[request + "/evaluation/report.html"]
            self.assertNotIn("data", html)
            self.assertTrue(html["stream_verified"])
            self.assertEqual(html["sha256"], hashlib.sha256(b"private html").hexdigest())

    def test_prefect_helper_disables_container_logs(self):
        calls = []

        def fake_run(args, **kwargs):
            calls.append(args)
            return b"{}"

        with patch.object(capture.storage, "run", side_effect=fake_run):
            self.assertEqual(capture.prefect_snapshot("sha256:" + "a" * 64, "b" * 64), {})
        self.assertIn("--log-driver=none", calls[0])
        self.assertIn("--network=none", calls[0])

    def test_prefect_restart_during_guard_invalidates_result(self):
        identity = "b" * 64
        stopped = {"Id": identity, "State": {"Running": False}}
        running = {"Id": identity, "State": {"Running": True}}
        with (
            patch.object(capture.storage, "inspect", side_effect=[stopped, running]),
            patch.object(capture.storage, "run", return_value=b"{}"),
        ):
            with self.assertRaisesRegex(ValueError, "restarted"):
                capture.prefect_snapshot("sha256:" + "a" * 64, identity, require_no_schedules=True)

    def test_volume_helper_disables_container_logs_and_removes_only_owned_id(self):
        calls = []
        marker = {}
        identity = "c" * 64

        def fake_run(args, **kwargs):
            calls.append(args)
            if args[:2] == ["docker", "create"]:
                marker["value"] = next(
                    value.split("=", 2)[-1]
                    for value in args
                    if value.startswith("--label=ai.govbiz.maintenance-source=")
                )
                return identity.encode()
            return b""

        class Process:
            def __init__(self):
                self.stdout = io.BytesIO(b"source")

            def wait(self, **kwargs):
                return 0

            def poll(self):
                return 0

        def inspect(actual):
            self.assertEqual(actual, identity)
            return {
                "Id": identity,
                "Config": {"Labels": {"ai.govbiz.maintenance-source": marker["value"]}},
            }

        with (
            patch.object(capture.storage, "run", side_effect=fake_run),
            patch.object(capture.storage, "inspect", side_effect=inspect),
            patch.object(capture.subprocess, "Popen", return_value=Process()),
            patch.object(capture.select, "select", side_effect=lambda *args: ([True], [], [])),
        ):
            self.assertEqual(
                b"".join(
                    capture.container_stream("sha256:" + "a" * 64, "b" * 64, "capture-results")
                ),
                b"source",
            )
        self.assertIn("--log-driver=none", calls[0])
        self.assertIn("--network=none", calls[0])
        self.assertEqual(calls[-1], ["docker", "rm", "--force", identity])

    def test_deadline_interrupts_and_restores_signal_handler(self):
        original_timer = threading.Timer
        previous = signal.getsignal(signal.SIGUSR1)
        with patch.object(
            capture.threading, "Timer", side_effect=lambda _, fn: original_timer(0.02, fn)
        ):
            with self.assertRaisesRegex(TimeoutError, "time limit"):
                with capture.maintenance_deadline(30):
                    time.sleep(1)
        self.assertEqual(signal.getsignal(signal.SIGUSR1), previous)

    def test_mysql_dump_hash_only_second_scan(self):
        class Process:
            def __init__(self):
                self.stdout = io.BytesIO(b"synthetic sql")

            def wait(self, **kwargs):
                return 0

            def poll(self):
                return 0

        with (
            patch.object(capture.subprocess, "Popen", side_effect=lambda *a, **k: Process()),
            patch.object(capture.select, "select", side_effect=lambda *a: ([True], [], [])),
        ):
            digest, content = capture.mysql_dump("a" * 64, "govbiz_ops_llmops", retain=True)
            again, omitted = capture.mysql_dump("a" * 64, "govbiz_ops_llmops", retain=False)
        self.assertEqual(content, b"synthetic sql")
        self.assertEqual(digest, hashlib.sha256(content).hexdigest())
        self.assertEqual(again, digest)
        self.assertIsNone(omitted)

    def test_unverified_direct_capture_fails_before_any_io(self):
        with (
            patch("infrastructure.compose.scripts.ops_compose_maintenance_operation.SYNC_RECOVERY_VERIFIED", False),
            patch.object(capture.storage, "run") as docker,
        ):
            with self.assertRaisesRegex(ValueError, "disabled"):
                capture.create_snapshot(
                    project="x",
                    identities={},
                    results_volume="x",
                    prefect_volume="x",
                    output="unused",
                    key_file="unused",
                    host_free_bytes=1,
                    stop_writers=True,
                )
        docker.assert_not_called()

    def test_rejects_truncated_or_tampered_content(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "file").write_bytes(b"safe")
            stream = io.BytesIO()
            volume.capture(root, stream)
            raw = stream.getvalue()
            for broken in (raw[:-1], raw.replace(b"c2FmZQ==", b"ZXZpbA==")):
                with self.assertRaises(ValueError):
                    capture.inspect_stream([broken])


if __name__ == "__main__":
    unittest.main()
