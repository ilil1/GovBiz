"""Target runtime comparison permits only pinned images and code bind changes."""

import copy
import unittest
from types import ModuleType
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_release_target as target
from test_ops_compose_release_journal import ReleaseJournalTests


class TargetProjectionTests(unittest.TestCase):
    def setUp(self):
        self.old = ReleaseJournalTests().source()["ops-service"]
        self.old["HostConfig"]["OomKillDisable"] = None
        self.old["HostConfig"]["Binds"] = ["old"]
        self.old["Config"]["Image"] = "old-image"
        self.old["Mounts"] = [
            {"Type": "bind", "Destination": path, "Source": "/old" + path, "RW": False}
            for path in sorted(target.ALLOWED)
        ]
        self.new = copy.deepcopy(self.old)
        self.new["Id"] = "c" * 64
        self.new["Config"]["Hostname"] = "c" * 12
        self.new["Config"]["Image"] = "new-image"
        self.new["Config"]["Labels"]["com.docker.compose.replace"] = "ops-service-1"
        self.new["Config"]["Labels"]["com.docker.compose.config-hash"] = "2" * 64
        self.new["HostConfig"]["OomKillDisable"] = False
        self.new["HostConfig"]["Binds"] = ["new"]
        self.new["State"] = {"Status": "created", "Running": False, "Restarting": False}
        self.new["NetworkSettings"]["Networks"]["synthetic"]["NetworkID"] = ""
        self.new["NetworkSettings"]["Networks"]["synthetic"]["Aliases"] = ["c" * 12, "ops-service"]
        self.new["Mounts"] = []

    def projection(self, item):
        return target._projection(
            item, "ops-service", networks={"synthetic": "123"}, original_oom=None
        )

    def test_only_authorized_image_and_bind_sources_differ(self):
        baseline = target._projection(self.old, "ops-service", drop_original_code=True)
        self.assertEqual(self.projection(self.new), baseline)
        changed = copy.deepcopy(self.new)
        changed["Config"]["Env"].append("UNAPPROVED=1")
        self.assertNotEqual(self.projection(changed), baseline)
        changed = copy.deepcopy(self.new)
        changed["HostConfig"]["ReadonlyRootfs"] = False
        self.assertNotEqual(self.projection(changed), baseline)
        changed = copy.deepcopy(self.new)
        changed["Mounts"].append(
            {"Destination": "/results", "Source": "/unexpected", "Type": "bind", "RW": True}
        )
        self.assertNotEqual(self.projection(changed), baseline)
        changed["Mounts"].append(
            {"Destination": "/app/extra", "Source": "/unexpected", "Type": "bind", "RW": False}
        )
        with self.assertRaises(ValueError):
            self.projection(changed)

    def test_target_environment_order_does_not_change_projection(self):
        self.old["Config"]["Env"] = ["B=two=parts", "A=one"]
        self.new["Config"]["Env"] = ["A=one", "B=two=parts"]
        baseline = target._projection(self.old, "ops-service", drop_original_code=True)
        self.assertEqual(self.projection(self.new), baseline)
        self.new["Config"]["Env"][1] = "B=changed"
        self.assertNotEqual(self.projection(self.new), baseline)
        self.new["Config"]["Env"].append("B=duplicate")
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.projection(self.new)

    def test_equivalent_windows_bind_paths_match_but_other_sources_do_not(self):
        self.old["Mounts"].append(
            {
                "Type": "bind",
                "Destination": "/evaluation-data",
                "Source": "/run/desktop/mnt/host/c/Users/example/GovBiz/datasets",
                "RW": False,
            }
        )
        self.new["Mounts"].append(
            {
                "Type": "bind",
                "Destination": "/evaluation-data",
                "Source": "C:\\Users\\example\\GovBiz\\datasets",
                "RW": False,
            }
        )
        baseline = target._projection(self.old, "ops-service", drop_original_code=True)
        self.assertEqual(self.projection(self.new), baseline)
        self.new["Mounts"][0]["Source"] = "C:\\Users\\example\\Other\\datasets"
        self.assertNotEqual(self.projection(self.new), baseline)

    def test_runtime_started_or_unexpected_network_fails_closed(self):
        self.new["State"]["Status"] = "running"
        with self.assertRaises(ValueError):
            self.projection(self.new)
        self.new["State"]["Status"] = "created"
        with self.assertRaises(ValueError):
            target._projection(self.new, "ops-service", networks={"other": "123"})

    def test_only_clean_stopped_api_without_restart_policy_is_accepted(self):
        self.new["HostConfig"]["OomKillDisable"] = None
        self.new["HostConfig"]["RestartPolicy"] = {"Name": "no"}
        self.new["State"] = {
            "Status": "exited",
            "Running": False,
            "Restarting": False,
            "ExitCode": 0,
            "FinishedAt": "2026-12-11T00:00:00Z",
        }
        self.projection(self.new)
        self.new["State"]["ExitCode"] = 1
        with self.assertRaises(ValueError):
            self.projection(self.new)
        self.new["State"]["ExitCode"] = 0
        self.new["HostConfig"]["RestartPolicy"]["Name"] = "always"
        with self.assertRaises(ValueError):
            self.projection(self.new)

    def test_committed_resume_requires_authenticated_matching_marker(self):
        from unittest.mock import patch
        from infrastructure.compose.scripts import ops_compose_upgrade_handoff as handoff

        identities = {name: str(index) * 64 for index, name in enumerate(target.journal.SERVICES, 1)}
        saved = {"project": "synthetic", "backup_sha256": "backup", "target_images": {"ops-service": "image"}}
        marker = {"version": 1, "project": "synthetic", "backup": "backup", "identities": identities,
                  "fingerprints": {}, "image": "image", "precommit_sha256": "proof", "origin_sha256": "origin"}
        def fingerprint(path):
            value = str(path)
            return (None, "proof" if value.endswith(".precommit-proof") else "origin" if value.endswith(".compose-cutover-origin") else "backup")
        with (patch.object(target.helper, "_read", return_value=marker),
              patch.object(target.recovery, "private_path", side_effect=str),
              patch.object(handoff, "_archive_fingerprint", side_effect=fingerprint)):
            target._verify_committed_resume("archive", b"key", saved, identities)
            marker["identities"] = {**identities, "ops-sync": "unexpected"}
            with self.assertRaises(ValueError):
                target._verify_committed_resume("archive", b"key", saved, identities)

    def test_recorded_stop_allows_only_safe_nonrestarting_exits(self):
        self.new["HostConfig"]["RestartPolicy"] = {"Name": "unless-stopped"}
        self.new["State"] = {
            "Status": "exited",
            "Running": False,
            "Restarting": False,
            "ExitCode": 143,
            "FinishedAt": "2026-12-11T00:00:00Z",
            "OOMKilled": False,
        }
        for service in ("ops-service", "ops-sync", "evaluation-runner"):
            with self.assertRaises(ValueError):
                target._projection(self.new, service, networks={"synthetic": "123"})
            target._projection(
                self.new, service, networks={"synthetic": "123"}, stopped_runtime=True
            )
        for field, value in (("OOMKilled", True), ("ExitCode", 137), ("Restarting", True)):
            changed = copy.deepcopy(self.new)
            changed["State"][field] = value
            with self.assertRaises(ValueError):
                target._projection(
                    changed, "ops-sync", networks={"synthetic": "123"}, stopped_runtime=True
                )
        self.new["HostConfig"]["RestartPolicy"]["Name"] = "always"
        with self.assertRaises(ValueError):
            target._projection(
                self.new, "ops-sync", networks={"synthetic": "123"}, stopped_runtime=True
            )

    def test_stopped_context_requires_authenticated_matching_identities(self):
        ids = {name: str(i) * 64 for i, name in enumerate(target.journal.SERVICES, 1)}
        context = {
            "identities": {**ids, "prefect": "4" * 64, "ops-mysql": "5" * 64},
            "source": {},
            "stop_output": "synthetic-stop",
        }
        runtime = ModuleType("infrastructure.compose.scripts.ops_compose_release_runtime")
        runtime.verify_stopped_runtime = lambda *_a, **_k: None
        with patch.dict("sys.modules", {"infrastructure.compose.scripts.ops_compose_release_runtime": runtime}):
            target._verify_stopped_context("archive", b"key", ids, context)
            forged = copy.deepcopy(context)
            forged["identities"]["ops-sync"] = "f" * 64
            with self.assertRaisesRegex(ValueError, "identities differ"):
                target._verify_stopped_context("archive", b"key", ids, forged)
            runtime.verify_stopped_runtime = lambda *_a, **_k: False
            with self.assertRaisesRegex(ValueError, "unexpected result"):
                target._verify_stopped_context("archive", b"key", ids, context)
        with patch.dict("sys.modules", {"infrastructure.compose.scripts.ops_compose_release_runtime": None}):
            with self.assertRaisesRegex(ValueError, "unavailable"):
                target._verify_stopped_context("archive", b"key", ids, context)

    def test_rendered_target_forbids_application_mounts(self):
        config = {
            "services": {
                service: {
                    "volumes": [{"type": "volume", "target": "/results", "source": "results"}]
                }
                for service in target.journal.SERVICES
            }
        }
        saved = {
            "project": "synthetic",
            "project_directory": "/tmp",
            "target_compose_files": ["/tmp/a"],
            "target_env_files": [],
            "target_render": {"render_sha256": target.journal._digest(config)},
        }
        with (
            patch.object(target.journal, "_render", return_value=saved["target_render"]),
            patch.object(
                target.helper.storage, "run", return_value=__import__("json").dumps(config).encode()
            ),
        ):
            self.assertIsNone(target._verify_rendered_mounts(saved))
        config["services"]["ops-sync"]["volumes"].append(
            {"type": "bind", "target": "/app/evil", "source": "/evil"}
        )
        saved["target_render"]["render_sha256"] = target.journal._digest(config)
        with (
            patch.object(target.journal, "_render", return_value=saved["target_render"]),
            patch.object(
                target.helper.storage, "run", return_value=__import__("json").dumps(config).encode()
            ),
            self.assertRaises(ValueError),
        ):
            target._verify_rendered_mounts(saved)


if __name__ == "__main__":
    unittest.main()
