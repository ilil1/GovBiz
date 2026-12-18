import copy
import unittest
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_maintenance_quiesce as subject


class EvidenceWriterTests(unittest.TestCase):
    def test_only_running_containers_are_listed_and_writers_remain_blocked(self):
        identity = "a" * 64
        container = {
            "State": {"Running": True},
            "Mounts": [{"Type": "bind", "RW": True, "Source": "/project/evidence"}],
        }
        with (
            patch.object(subject.storage, "run", return_value=identity.encode()) as run,
            patch.object(subject.storage, "inspect", return_value=container),
            self.assertRaisesRegex(ValueError, "can write the evidence"),
        ):
            subject._check_evidence_writers("/project/evidence")
        run.assert_called_once_with(["docker", "ps", "-q", "--no-trunc"])


class QuietTests(unittest.TestCase):
    def test_gate_must_be_closed_and_runs_must_be_terminal(self):
        calls = iter(["1", "0", "0", "0"])
        subject.check_quiet(lambda _, iterator=calls: next(iterator))
        for values in (
            ["0", "0", "0", "0"],
            ["1", "1", "0", "0"],
            ["1", "0", "1", "0"],
            ["1", "0", "0", "1"],
        ):
            calls = iter(values)
            with self.assertRaises(ValueError):
                subject.check_quiet(lambda _, iterator=calls: next(iterator))

    def test_database_sessions_must_be_absent(self):
        subject.check_no_user_sessions(lambda _: "0")
        for value in ("1", "", "unexpected"):
            with self.assertRaisesRegex(ValueError, "Database sessions remain"):
                subject.check_no_user_sessions(lambda _, result=value: result)


@patch("infrastructure.compose.scripts.ops_compose_maintenance_operation.SYNC_RECOVERY_VERIFIED", True)
class SuspensionTests(unittest.TestCase):
    def setUp(self):
        self.ids = {name: str(index) * 64 for index, name in enumerate(subject.ALL_SERVICES, 1)}
        self.items = {
            name: {"Id": self.ids[name], "State": {"Running": name != "ops-sync"}}
            for name in subject.ALL_SERVICES
        }
        for service in ("evaluation-runner", "prefect", "ops-mysql"):
            self.items[service]["_maintenance_volume_fingerprint"] = {"name": service}
        self.calls = []

    def inspect(self, identity):
        return copy.deepcopy(next(item for item in self.items.values() if item["Id"] == identity))

    def docker_run(self, args, **kwargs):
        self.calls.append((args[1], args[-1]))
        item = next(item for item in self.items.values() if item["Id"] == args[-1])
        item["State"]["Running"] = args[1] == "start"
        return b""

    def invoke(self, action):
        with (
            patch.object(
                subject, "inspect_source", side_effect=lambda *a: copy.deepcopy(self.items)
            ),
            patch.object(subject.storage, "inspect", side_effect=self.inspect),
            patch.object(subject.storage, "run", side_effect=self.docker_run),
            patch.object(subject, "check_quiet"),
            patch.object(subject.schedule, "guard_window"),
        ):
            with subject.suspend_writers(
                "project",
                self.ids,
                "project_ops-results",
                "project_prefect-data",
                lambda _: "0",
                stop_writers=True,
            ):
                action()

    def test_failure_restores_only_original_running_ids_in_reverse_order(self):
        with self.assertRaisesRegex(RuntimeError, "test"):
            self.invoke(lambda: (_ for _ in ()).throw(RuntimeError("test")))
        self.assertEqual(
            self.calls,
            [("stop", self.ids[name]) for name in ("evaluation-runner", "ops-service", "prefect")]
            + [
                ("start", self.ids[name])
                for name in ("prefect", "ops-service", "evaluation-runner")
            ],
        )
        self.assertFalse(self.items["ops-sync"]["State"]["Running"])

    def test_sync_must_be_stopped_before_gate_closure(self):
        self.items["ops-sync"]["State"]["Running"] = True
        with self.assertRaisesRegex(ValueError, "dispatcher"):
            self.invoke(lambda: None)
        self.assertEqual(self.calls, [])

    def test_gate_version_change_aborts_and_restores_same_writers(self):
        with (
            patch.object(
                subject, "inspect_source", side_effect=lambda *a: copy.deepcopy(self.items)
            ),
            patch.object(subject.storage, "inspect", side_effect=self.inspect),
            patch.object(subject.storage, "run", side_effect=self.docker_run),
            patch.object(subject, "check_quiet", side_effect=[3, 3, 4]),
            patch.object(subject.schedule, "guard_window"),
        ):
            with self.assertRaisesRegex(ValueError, "version changed"):
                with subject.suspend_writers(
                    "project",
                    self.ids,
                    "project_ops-results",
                    "project_prefect-data",
                    lambda _: "0",
                    stop_writers=True,
                ):
                    pass
        self.assertEqual(
            self.calls[-3:],
            [("start", self.ids[name]) for name in ("prefect", "ops-service", "evaluation-runner")],
        )
        self.assertFalse(self.items["ops-sync"]["State"]["Running"])

    def test_new_database_session_during_capture_restores_original_writers(self):
        with patch.object(
            subject, "check_no_user_sessions", side_effect=[None, ValueError("DB session")]
        ):
            with self.assertRaisesRegex(ValueError, "DB session"):
                self.invoke(lambda: None)
        self.assertEqual(
            self.calls[-3:],
            [("start", self.ids[name]) for name in ("prefect", "ops-service", "evaluation-runner")],
        )

    def test_restart_failure_does_not_prevent_remaining_restarts(self):
        original = self.docker_run

        def fail_prefect_start(args, **kwargs):
            if args[1] == "start" and args[-1] == self.ids["prefect"]:
                self.calls.append((args[1], args[-1]))
                raise ValueError("synthetic start failure")
            return original(args, **kwargs)

        with (
            patch.object(
                subject, "inspect_source", side_effect=lambda *a: copy.deepcopy(self.items)
            ),
            patch.object(subject.storage, "inspect", side_effect=self.inspect),
            patch.object(subject.storage, "run", side_effect=fail_prefect_start),
            patch.object(subject, "check_quiet", return_value=3),
            patch.object(subject.schedule, "guard_window"),
        ):
            with self.assertRaisesRegex(ValueError, "Failed to restore"):
                with subject.suspend_writers(
                    "project",
                    self.ids,
                    "project_ops-results",
                    "project_prefect-data",
                    lambda _: "0",
                    stop_writers=True,
                ):
                    pass
        self.assertTrue(self.items["ops-service"]["State"]["Running"])
        self.assertTrue(self.items["evaluation-runner"]["State"]["Running"])
        self.assertFalse(self.items["prefect"]["State"]["Running"])
        self.assertFalse(self.items["ops-sync"]["State"]["Running"])

    def test_replaced_volume_is_detected_and_writers_restored(self):
        with (
            patch.object(
                subject, "inspect_source", side_effect=lambda *a: copy.deepcopy(self.items)
            ),
            patch.object(subject.storage, "inspect", side_effect=self.inspect),
            patch.object(subject.storage, "run", side_effect=self.docker_run),
            patch.object(subject, "check_quiet", return_value=3),
            patch.object(subject.schedule, "guard_window"),
        ):
            with self.assertRaisesRegex(ValueError, "fingerprint changed"):
                with subject.suspend_writers(
                    "project",
                    self.ids,
                    "project_ops-results",
                    "project_prefect-data",
                    lambda _: "0",
                    stop_writers=True,
                ):
                    self.items["prefect"]["_maintenance_volume_fingerprint"]["name"] = "replaced"
        self.assertTrue(self.items["prefect"]["State"]["Running"])
        self.assertTrue(self.items["ops-service"]["State"]["Running"])
        self.assertTrue(self.items["evaluation-runner"]["State"]["Running"])

    def test_stop_requires_explicit_option(self):
        with self.assertRaisesRegex(ValueError, "explicit"):
            with subject.suspend_writers(
                "project", self.ids, "project_ops-results", "project_prefect-data", lambda _: "0"
            ):
                self.fail("unreachable")


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.project = "testproject"
        self.ids = {name: str(index) * 64 for index, name in enumerate(subject.ALL_SERVICES, 1)}
        self.items = {}
        for service, identity in self.ids.items():
            self.items[identity] = {
                "Id": identity,
                "Config": {
                    "Labels": {
                        "com.docker.compose.project": self.project,
                        "com.docker.compose.service": service,
                        "com.docker.compose.project.working_dir": (
                            "/work/govbiz/infrastructure/llmops"
                        ),
                    },
                    "Env": ["LLMOPS_EVIDENCE_DIR=/evaluation-data"],
                },
                "State": {"Running": service != "ops-sync", "Paused": False, "Restarting": False},
                "Mounts": [],
            }
        for service in ("ops-service", "ops-sync"):
            self.items[self.ids[service]]["Mounts"].append(
                {
                    "Type": "bind",
                    "Source": "/work/govbiz/evaluation/answer-history",
                    "Destination": "/evaluation-data",
                    "RW": False,
                }
            )
        self.volumes = {
            "ops-results": ("evaluation-runner", "/results"),
            "prefect-data": ("prefect", "/var/lib/prefect"),
            "ops-mysql-data": ("ops-mysql", "/var/lib/mysql"),
        }
        for suffix, (service, destination) in self.volumes.items():
            self.items[self.ids[service]]["Mounts"].append(
                {
                    "Name": self.project + "_" + suffix,
                    "Type": "volume",
                    "Source": "/var/lib/docker/volumes/" + self.project + "_" + suffix + "/_data",
                    "Destination": destination,
                    "RW": True,
                }
            )

    def inspect(self, identity):
        return copy.deepcopy(self.items[identity])

    def read_json(self, args):
        return [
            {
                "Name": args[-1],
                "Driver": "local",
                "Options": {},
                "CreatedAt": "2026-01-01T00:00:00Z",
                "Mountpoint": "/var/lib/docker/volumes/" + args[-1] + "/_data",
                "Labels": {
                    "com.docker.compose.project": self.project,
                    "com.docker.compose.volume": args[-1][len(self.project) + 1 :],
                },
            }
        ]

    def docker_run(self, args, **kwargs):
        if args[-1].startswith("volume="):
            name = args[-1].split("=", 1)[1]
            identities = [
                i for i, v in self.items.items() if any(m.get("Name") == name for m in v["Mounts"])
            ]
        else:
            identities = list(self.items)
        return "\n".join(identities).encode()

    def check(self):
        with (
            patch.object(subject.storage, "inspect", side_effect=self.inspect),
            patch.object(subject.storage, "run", side_effect=self.docker_run),
            patch.object(subject.database, "read_json", side_effect=self.read_json),
        ):
            return subject.inspect_source(
                self.project,
                self.ids,
                self.project + "_ops-results",
                self.project + "_prefect-data",
            )

    def test_exact_services_and_volumes_are_accepted(self):
        self.assertEqual(set(self.check()), set(subject.ALL_SERVICES))

    def test_unlabelled_volume_with_pinned_owner_and_mount_is_accepted(self):
        original = self.read_json

        def no_labels(args):
            value = original(args)
            value[0]["Labels"] = {}
            return value

        with (
            patch.object(subject.storage, "inspect", side_effect=self.inspect),
            patch.object(subject.storage, "run", side_effect=self.docker_run),
            patch.object(subject.database, "read_json", side_effect=no_labels),
        ):
            result = subject.inspect_source(
                self.project,
                self.ids,
                self.project + "_ops-results",
                self.project + "_prefect-data",
            )
        self.assertEqual(result["prefect"]["_maintenance_volume_fingerprint"]["labels"], {})

    def test_conflicting_or_partial_volume_labels_are_rejected(self):
        original = self.read_json
        for labels in (
            {"com.docker.compose.project": "another", "com.docker.compose.volume": "prefect-data"},
            {"com.docker.compose.project": self.project},
            {"com.docker.compose.project": None, "com.docker.compose.volume": None},
            {"com.docker.compose.project": self.project, "com.docker.compose.volume": "other"},
        ):

            def conflict(args, current=labels):
                value = original(args)
                value[0]["Labels"] = current
                return value

            with (
                self.subTest(labels=labels),
                patch.object(subject.storage, "inspect", side_effect=self.inspect),
                patch.object(subject.storage, "run", side_effect=self.docker_run),
                patch.object(subject.database, "read_json", side_effect=conflict),
                self.assertRaisesRegex(ValueError, "ownership labels conflict"),
            ):
                subject.inspect_source(
                    self.project,
                    self.ids,
                    self.project + "_ops-results",
                    self.project + "_prefect-data",
                )

    def test_owner_mountpoint_mismatch_and_nested_mount_are_rejected(self):
        owner = self.items[self.ids["prefect"]]
        owner["Mounts"][0]["Source"] = "/unrelated"
        with self.assertRaisesRegex(ValueError, "owner mount"):
            self.check()
        owner["Mounts"][0]["Source"] = (
            "/var/lib/docker/volumes/" + self.project + "_prefect-data/_data"
        )
        owner["Mounts"].append({"Type": "volume", "Destination": "/var/lib/prefect/nested"})
        with self.assertRaisesRegex(ValueError, "Nested source volume"):
            self.check()

    def test_unexpected_running_project_writer_is_rejected(self):
        extra = "f" * 64
        self.items[extra] = copy.deepcopy(self.items[self.ids["ops-service"]])
        self.items[extra]["Id"] = extra
        with self.assertRaisesRegex(ValueError, "Unknown running"):
            self.check()

    def test_unexpected_running_volume_writer_is_rejected(self):
        extra = "f" * 64
        self.items[extra] = copy.deepcopy(self.items[self.ids["evaluation-runner"]])
        self.items[extra]["Id"] = extra
        self.items[extra]["Config"]["Labels"]["com.docker.compose.service"] = "other"
        with self.assertRaisesRegex(ValueError, "unexpected running"):
            self.check()

    def test_missing_evidence_bind_or_wrong_directory_is_rejected(self):
        service = self.items[self.ids["ops-service"]]
        service["Mounts"].clear()
        with self.assertRaisesRegex(ValueError, "evidence bind"):
            self.check()
        service["Mounts"] = [
            {
                "Type": "bind",
                "Source": "/work/other/datasets",
                "Destination": "/evaluation-data",
                "RW": False,
            }
        ]
        with self.assertRaisesRegex(ValueError, "evidence bind"):
            self.check()

    def test_nested_evidence_mount_is_rejected(self):
        service = self.items[self.ids["ops-service"]]
        service["Mounts"].append(
            {"Type": "volume", "Destination": "/evaluation-data/nested", "RW": False}
        )
        with self.assertRaisesRegex(ValueError, "Nested evidence mounts"):
            self.check()

    def test_writable_or_misconfigured_evidence_is_rejected(self):
        service = self.items[self.ids["ops-service"]]
        service["Mounts"][0]["RW"] = True
        with self.assertRaisesRegex(ValueError, "evidence bind"):
            self.check()
        service["Mounts"][0]["RW"] = False
        service["Config"]["Env"].append("LLMOPS_EVIDENCE_DIR=/unexpected")
        with self.assertRaisesRegex(ValueError, "evidence configuration"):
            self.check()

    def test_another_container_with_overlapping_writable_bind_is_rejected(self):
        extra = "f" * 64
        self.items[extra] = copy.deepcopy(self.items[self.ids["ops-service"]])
        self.items[extra]["Id"] = extra
        self.items[extra]["Config"]["Labels"]["com.docker.compose.service"] = "other"
        self.items[extra]["Mounts"] = [
            {
                "Type": "bind",
                "Source": "/work/govbiz/evaluation",
                "Destination": "/somewhere",
                "RW": True,
            }
        ]
        with self.assertRaisesRegex(ValueError, "write the evidence"):
            self.check()

    def test_windows_docker_source_paths_match_wsl_project_paths(self):
        self.assertEqual(
            subject._host_path(r"C:\Users\Owner\GovBiz"),
            subject._host_path("/run/desktop/mnt/host/c/Users/Owner/GovBiz"),
        )
        self.assertEqual(
            subject._host_path("/mnt/c/Users/Owner/GovBiz"),
            subject._host_path("/run/desktop/mnt/host/c/Users/Owner/GovBiz"),
        )

    def test_wrong_database_volume_is_rejected(self):
        self.items[self.ids["ops-mysql"]]["Mounts"].clear()
        with self.assertRaisesRegex(ValueError, "owner mount"):
            self.check()


if __name__ == "__main__":
    unittest.main()
