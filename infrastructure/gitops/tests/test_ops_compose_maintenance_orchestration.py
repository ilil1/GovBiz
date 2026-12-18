"""Offline tests for snapshot publication and restoration of paused writers."""

import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_maintenance_capture as capture
from infrastructure.compose.scripts import ops_compose_maintenance_key as keys
from infrastructure.compose.scripts import ops_compose_maintenance_links as links
from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as quiet
from infrastructure.compose.scripts import ops_compose_maintenance_restore as restore
from infrastructure.compose.scripts import ops_compose_maintenance_schedule as schedule
from infrastructure.compose.scripts import ops_compose_maintenance_space as space
from infrastructure.compose.scripts import ops_compose_maintenance_stream as stream


@patch("infrastructure.compose.scripts.ops_compose_maintenance_operation.SYNC_RECOVERY_VERIFIED", True)
class CaptureOrchestrationTests(unittest.TestCase):
    def exercise(self, phase, *, defer_api_restore=False):
        ids = {
            name: str(index) * 64 for index, name in enumerate(quiet.ALL_SERVICES, 1)
        }
        images = {
            name: {
                "Id": identity,
                "Image": "sha256:" + "a" * 64,
                "Config": {"Env": ["DB_HOST=ops-mysql", "DB_NAME=govbiz_ops_llmops"]},
                "State": {"Running": name != "ops-sync"},
                "_maintenance_volume_fingerprint": {"name": "synthetic"},
            }
            for name, identity in ids.items()
        }
        actions = []

        def inspect(identity):
            return copy.deepcopy(
                next(item for item in images.values() if item["Id"] == identity)
            )

        def docker(args, **_):
            action, identity = args[1], args[-1]
            actions.append((action, identity))
            images[next(name for name in ids if ids[name] == identity)]["State"][
                "Running"
            ] = action == "start"
            return b""

        def chunks():
            yield b"synthetic"

        def seal(parts, key, path, maximum):
            self.assertTrue(b"".join(parts))
            if phase == "interrupt":
                raise KeyboardInterrupt()
            Path(path).write_bytes(b"encrypted synthetic")
            if phase == "interrupt-after-write":
                raise KeyboardInterrupt()

        def verify(*_):
            if phase == "lost-response":
                raise TimeoutError("synthetic response loss")
            if phase == "failed-verification":
                raise ValueError("synthetic verification failure")
            return {"status": "VERIFIED"}

        info = {
            "stream_sha256": "a" * 64,
            "stream_bytes": 9,
            "source_bytes": 1,
            "entries": 1,
        }
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "archive"
            args = {
                "project": "fixture",
                "identities": ids,
                "results_volume": "fixture_ops-results",
                "prefect_volume": "fixture_prefect-data",
                "output": output,
                "key_file": root / "key",
                "host_free_bytes": 999999999,
                "stop_writers": True,
                "defer_api_restore": defer_api_restore,
            }
            with (
                patch.object(keys, "read_private_key", return_value=b"a" * 64),
                patch.object(
                    quiet,
                    "inspect_source",
                    side_effect=lambda *a: copy.deepcopy(images),
                ),
                patch.object(quiet.storage, "inspect", side_effect=inspect),
                patch.object(quiet.storage, "run", side_effect=docker),
                patch.object(quiet, "check_quiet", return_value=3),
                patch.object(schedule, "guard_window"),
                patch.object(capture, "mysql_query", return_value=lambda _: "0"),
                patch.object(
                    capture,
                    "mysql_snapshot",
                    return_value=({"name": "fixture"}, b"sql"),
                ),
                patch.object(
                    capture, "container_stream", side_effect=lambda *a: chunks()
                ),
                patch.object(capture, "inspect_stream", return_value=(info, {})),
                patch.object(capture, "prefect_snapshot", return_value={}),
                patch.object(links, "capture_links", return_value={}),
                patch.object(
                    space,
                    "estimate",
                    return_value={"required_free_bytes": 1, "max_plain_bytes": 500000},
                ),
                patch.object(capture, "host_c_free_bytes", return_value=999999999),
                patch.object(space, "check_destination"),
                patch.object(
                    capture, "_repeat_stream", side_effect=lambda *a: chunks()
                ),
                patch.object(stream, "seal_stream", side_effect=seal),
                patch.object(restore, "verify_archive", side_effect=verify),
            ):
                if phase == "success":
                    report = capture.create_snapshot(**args)
                    self.assertEqual(report["status"], "VERIFIED")
                    self.assertTrue(output.is_file())
                else:
                    expected = (
                        KeyboardInterrupt
                        if phase.startswith("interrupt")
                        else (TimeoutError if phase == "lost-response" else ValueError)
                    )
                    with self.assertRaises(expected):
                        capture.create_snapshot(**args)
                    self.assertFalse(output.exists())
                self.assertEqual(list(root.glob(".govbiz-verified-*")), [])
        starts = (
            () if defer_api_restore else ("prefect", "ops-service", "evaluation-runner")
        )
        self.assertEqual(
            actions,
            [
                ("stop", ids[name])
                for name in ("evaluation-runner", "ops-service", "prefect")
            ]
            + [("start", ids[name]) for name in starts],
        )
        self.assertFalse(images["ops-sync"]["State"]["Running"])
        self.assertEqual(
            images["ops-service"]["State"]["Running"], not defer_api_restore
        )
        for name in ("evaluation-runner", "prefect"):
            self.assertEqual(images[name]["State"]["Running"], not defer_api_restore)

    def test_publish_only_after_success_and_restore_original_writers(self):
        self.exercise("success")

    def test_failed_verification_never_publishes_and_restores_writers(self):
        self.exercise("failed-verification")

    def test_lost_response_never_publishes_and_restores_writers(self):
        self.exercise("lost-response")

    def test_interrupt_never_publishes_and_restores_writers(self):
        self.exercise("interrupt")

    def test_interrupt_after_ciphertext_write_removes_staging_and_restores_writers(
        self,
    ):
        self.exercise("interrupt-after-write")

    def test_deferred_writers_stay_stopped_after_success(self):
        self.exercise("success", defer_api_restore=True)

    def test_deferred_writers_stay_stopped_after_failure(self):
        self.exercise("failed-verification", defer_api_restore=True)


@patch("infrastructure.compose.scripts.ops_compose_maintenance_operation.SYNC_RECOVERY_VERIFIED", True)
class DockerReplyLossTests(unittest.TestCase):
    def test_stop_applied_but_reply_lost_still_restarts_writer(self):
        identities = {
            name: str(index) * 64 for index, name in enumerate(quiet.ALL_SERVICES, 1)
        }
        states = {
            name: {"Id": identity, "State": {"Running": name != "ops-sync"}}
            for name, identity in identities.items()
        }
        actions = []
        first = identities["evaluation-runner"]

        def inspect(identity):
            return copy.deepcopy(
                next(item for item in states.values() if item["Id"] == identity)
            )

        def docker(args, **_):
            action, identity = args[1], args[-1]
            actions.append((action, identity))
            name = next(name for name, value in identities.items() if value == identity)
            states[name]["State"]["Running"] = action == "start"
            if action == "stop" and identity == first:
                raise TimeoutError("synthetic lost stop response")
            return b""

        with (
            patch.object(
                quiet, "inspect_source", side_effect=lambda *a: copy.deepcopy(states)
            ),
            patch.object(quiet.storage, "inspect", side_effect=inspect),
            patch.object(quiet.storage, "run", side_effect=docker) as mocked_run,
            patch.object(quiet, "check_quiet", return_value=3),
            patch.object(schedule, "guard_window"),
        ):
            # Establish and check every Docker double before creating the context.
            self.assertIs(quiet.storage.run, mocked_run)
            with (
                self.assertRaises(TimeoutError),
                quiet.suspend_writers(
                    "fixture",
                    identities,
                    "fixture_ops-results",
                    "fixture_prefect-data",
                    lambda _: "0",
                    stop_writers=True,
                ),
            ):
                self.fail("capture must not start")
        self.assertEqual(actions, [("stop", first), ("start", first)])
        self.assertTrue(states["evaluation-runner"]["State"]["Running"])
        self.assertTrue(states["ops-service"]["State"]["Running"])
        self.assertTrue(states["prefect"]["State"]["Running"])
        self.assertFalse(states["ops-sync"]["State"]["Running"])
