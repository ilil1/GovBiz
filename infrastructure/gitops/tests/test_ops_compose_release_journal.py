"""Tests for Compose configuration pinning without operating Docker."""

import copy
import unittest
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_release_journal as journal


class ReleaseJournalTests(unittest.TestCase):
    project = "synthetic-project"
    services = journal.SERVICES

    def source(self, first="a"):
        result = {}
        for index, service in enumerate(self.services):
            identity = first * 63 + str(index)
            result[service] = {
                "Id": identity,
                "Name": "/" + self.project + "-" + service + "-1",
                "Image": "sha256:" + "b" * 64,
                "Config": {
                    "Hostname": identity[:12],
                    "Env": ["SECRET=synthetic"],
                    "Labels": {
                        "com.docker.compose.project": self.project,
                        "com.docker.compose.project.working_dir": "/private",
                        "com.docker.compose.service": service,
                        "com.docker.compose.container-number": "1",
                        "com.docker.compose.config-hash": "1" * 64,
                    },
                },
                "HostConfig": {"ReadonlyRootfs": True, "Memory": 10},
                "Mounts": [{"Destination": "/results", "Source": "synthetic", "RW": True}],
                "NetworkSettings": {
                    "Networks": {
                        "synthetic": {
                            "NetworkID": "123",
                            "Aliases": [identity[:12], service],
                            "IPAMConfig": None,
                            "DriverOpts": None,
                        }
                    }
                },
            }
        return result

    def test_environment_order_is_ignored_but_values_and_duplicates_are_not(self):
        original = self.source()["ops-service"]
        original["Config"]["Env"] = ["B=two=parts", "A=one"]
        reordered = copy.deepcopy(original)
        reordered["Config"]["Env"].reverse()
        expected = journal._service_config(original, self.project, "ops-service")
        self.assertEqual(journal._service_config(reordered, self.project, "ops-service"), expected)
        reordered["Config"]["Env"][0] = "A=different"
        self.assertNotEqual(
            journal._service_config(reordered, self.project, "ops-service"), expected
        )
        reordered["Config"]["Env"].append("A=duplicate")
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            journal._service_config(reordered, self.project, "ops-service")

    def test_independent_mount_order_is_ignored_but_changes_are_not(self):
        original = self.source()["ops-service"]
        original["HostConfig"]["Binds"] = ["source-a:/results:rw", "source-b:/evidence:ro"]
        original["Mounts"] = [
            {"Destination": "/results", "Source": "source-a", "RW": True},
            {"Destination": "/evidence", "Source": "source-b", "RW": False},
        ]
        expected = journal._service_config(original, self.project, "ops-service")
        reordered = copy.deepcopy(original)
        reordered["HostConfig"]["Binds"].reverse()
        reordered["Mounts"].reverse()
        self.assertEqual(journal._service_config(reordered, self.project, "ops-service"), expected)
        self.assertEqual(original["Mounts"][0]["Destination"], "/results")
        reordered["Mounts"][0]["RW"] = True
        self.assertNotEqual(journal._service_config(reordered, self.project, "ops-service"), expected)

    def test_nested_or_duplicate_mount_destinations_keep_strict_order(self):
        for second in ("/results/nested", "/results"):
            with self.subTest(second=second):
                original = self.source()["ops-service"]
                original["HostConfig"]["Binds"] = ["source-a:/results:rw", f"source-b:{second}:ro"]
                original["Mounts"] = [
                    {"Destination": "/results", "Source": "source-a", "RW": True},
                    {"Destination": second, "Source": "source-b", "RW": False},
                ]
                expected = journal._service_config(original, self.project, "ops-service")
                reordered = copy.deepcopy(original)
                reordered["HostConfig"]["Binds"].reverse()
                reordered["Mounts"].reverse()
                self.assertNotEqual(
                    journal._service_config(reordered, self.project, "ops-service"), expected
                )
    def test_ambiguous_bind_targets_keep_strict_order(self):
        original = self.source()["ops-service"]
        original["HostConfig"]["Binds"] = ["source-a:/results:rw", "source-b:/results:ro"]
        original["Mounts"] = [
            {"Destination": "/results", "Source": "source-a", "RW": True},
            {"Destination": "/evidence", "Source": "source-b", "RW": False},
        ]
        expected = journal._service_config(original, self.project, "ops-service")
        original["HostConfig"]["Binds"].reverse()
        self.assertNotEqual(journal._service_config(original, self.project, "ops-service"), expected)
    def saved(self):
        source = self.source()
        return {
            "version": 1,
            "project": self.project,
            "project_directory": "/private",
            "compose_files": ["/private/compose.yaml"],
            "env_files": ["/private/env"],
            "original_render": {"inputs": [], "render_sha256": "c" * 64},
            "original_services": {
                service: {
                    **journal._service_config(source[service], self.project, service),
                    "replace_label": None,
                    "compose_name": service + "-1",
                    "networks": {"synthetic": "123"},
                    "oom_kill_disable": None,
                }
                for service in self.services
            },
            "backup_sha256": "d" * 64,
            "target_compose_files": ["/private/target.yaml"],
            "target_env_files": [],
            "target_render": {"inputs": [], "render_sha256": "e" * 64},
            "target_images": {service: "sha256:" + "f" * 64 for service in self.services},
        }

    def verify(self, saved, source, rendered=None):
        target_ids = {service: "b" * 63 + str(i) for i, service in enumerate(self.services)}
        target_names = {service: service + "-1" for service in self.services}
        for service, item in source.items():
            item["Config"]["Labels"].setdefault("com.docker.compose.replace", target_names[service])
        target = {
            "version": 1,
            "backup_sha256": saved["backup_sha256"],
            "project": saved["project"],
            "identities": target_ids,
            "compose_names": target_names,
        }
        with (
            patch.object(journal.recovery, "private_path", side_effect=lambda path: path),
            patch.object(
                journal.helper,
                "_read",
                side_effect=lambda path, key: (
                    target if str(path).endswith(".compose-cutover-target") else saved
                ),
            ),
            patch.object(journal, "_render", return_value=rendered or saved["original_render"]),
            patch(
                "infrastructure.compose.scripts.ops_compose_upgrade_handoff._archive_fingerprint",
                return_value=((1,), saved["backup_sha256"]),
            ),
            patch.object(
                journal.helper.storage,
                "inspect",
                side_effect={item["Id"]: item for item in source.values()}.get,
            ),
        ):
            ids = {service: item["Id"] for service, item in source.items()}
            return journal.verify_recreated_original("/private/archive", b"key", ids)

    def test_recreated_ids_are_allowed_only_with_identical_inspection(self):
        original = self.saved()
        observed = self.source("c")
        ids = self.verify(original, observed)
        self.assertEqual(ids, {service: observed[service]["Id"] for service in self.services})

    def test_rollback_id_label_must_match_the_target_being_replaced(self):
        saved = self.saved()
        observed = self.source("c")
        for index, service in enumerate(self.services):
            observed[service]["Config"]["Labels"]["com.docker.compose.replace"] = (
                "b" * 63 + str(index)
            )
        ids = self.verify(saved, observed)
        self.assertEqual(ids["ops-service"], observed["ops-service"]["Id"])
        for wrong in (saved["original_services"]["ops-service"]["id"], ids["ops-service"], "b" * 12):
            observed["ops-service"]["Config"]["Labels"]["com.docker.compose.replace"] = wrong
            with self.subTest(label=wrong), self.assertRaisesRegex(ValueError, "replacement identity"):
                self.verify(saved, observed)

    def test_changed_env_mount_image_or_project_is_rejected(self):
        original = self.saved()
        for mutator in (
            lambda s: s["ops-service"]["Config"]["Env"].append("OTHER=1"),
            lambda s: s["ops-service"]["Config"]["Labels"].update(
                {"com.docker.compose.replace": "0" * 64}
            ),
            lambda s: s["ops-service"]["Mounts"][0].update(RW=False),
            lambda s: s["ops-service"].update(Image="sha256:" + "a" * 64),
            lambda s: s["ops-service"]["Config"]["Labels"].update(
                {"com.docker.compose.project": "other"}
            ),
        ):
            with self.subTest(mutator=mutator):
                source = self.source("c")
                mutator(source)
                with self.assertRaises(ValueError):
                    self.verify(original, source)

    def test_changed_render_and_missing_service_are_rejected(self):
        original = self.saved()
        with self.assertRaises(ValueError):
            self.verify(original, self.source("c"), {"inputs": [], "render_sha256": "f" * 64})
        source = self.source("c")
        del source["ops-sync"]
        with self.assertRaises(ValueError):
            self.verify(original, source)

    def test_creation_requires_target_render_to_pin_exact_images(self):
        source = self.source()
        identities = {service: item["Id"] for service, item in source.items()}
        images = {service: "sha256:" + "f" * 64 for service in self.services}
        old_render = {
            "inputs": [],
            "render_sha256": "a" * 64,
            "service_hashes": {service: "1" * 64 for service in self.services},
        }
        new_render = {"inputs": [], "render_sha256": "b" * 64, "images": images}
        with (
            patch.object(journal.recovery, "private_path", side_effect=lambda path: path),
            patch.object(journal.helper, "_write") as write,
            patch.object(journal, "_render", side_effect=[old_render, new_render]),
            patch(
                "infrastructure.compose.scripts.ops_compose_upgrade_handoff._archive_fingerprint", return_value=((1,), "d" * 64)
            ),
            patch.object(
                journal.helper.storage,
                "inspect",
                side_effect={item["Id"]: item for item in source.values()}.get,
            ),
        ):
            payload = journal.create_journal(
                "/private/archive",
                b"key",
                project=self.project,
                compose_files=["/private/compose"],
                env_files=[],
                source=identities,
                target_compose_files=["/private/compose", "/private/target"],
                target_env_files=[],
                target_images=images,
            )
        self.assertEqual(payload["target_render"], new_render)
        self.assertNotIn("SECRET=synthetic", str(payload))
        write.assert_called_once()

    def test_creation_rejects_mismatched_target_image(self):
        source = self.source()
        identities = {service: item["Id"] for service, item in source.items()}
        images = {service: "sha256:" + "f" * 64 for service in self.services}
        altered = dict(images, **{"ops-sync": "sha256:" + "e" * 64})
        with (
            patch.object(
                journal,
                "_render",
                side_effect=[
                    {"service_hashes": {service: "1" * 64 for service in self.services}},
                    {"images": altered},
                ],
            ),
            patch(
                "infrastructure.compose.scripts.ops_compose_upgrade_handoff._archive_fingerprint", return_value=((1,), "d" * 64)
            ),
            patch.object(
                journal.helper.storage,
                "inspect",
                side_effect={item["Id"]: item for item in source.values()}.get,
            ),
            self.assertRaises(ValueError),
        ):
            journal.create_journal(
                "/private/archive",
                b"key",
                project=self.project,
                compose_files=["/private/compose"],
                env_files=[],
                source=identities,
                target_compose_files=["/private/compose", "/private/target"],
                target_env_files=[],
                target_images=images,
            )

    def test_target_identity_record_requires_actual_replacement(self):
        saved = self.saved()
        saved["target_render"]["service_hashes"] = {service: "2" * 64 for service in self.services}
        source = self.source("c")
        identities = {service: item["Id"] for service, item in source.items()}
        for service, item in source.items():
            item["Image"] = saved["target_images"][service]
            item["Config"]["Labels"]["com.docker.compose.config-hash"] = "2" * 64
            item["Config"]["Labels"]["com.docker.compose.replace"] = saved["original_services"][
                service
            ]["compose_name"]
        with (
            patch.object(journal.recovery, "private_path", side_effect=lambda path: path),
            patch.object(
                journal.helper,
                "_read",
                side_effect=lambda path, key: (
                    {
                        "version": 1,
                        "backup_sha256": saved["backup_sha256"],
                        "project": saved["project"],
                        "identities": {
                            service: {
                                "id": saved["original_services"][service]["id"],
                                "compose_name": saved["original_services"][service]["compose_name"],
                            }
                            for service in self.services
                        },
                    }
                    if str(path).endswith(".compose-cutover-intent")
                    else saved
                ),
            ),
            patch.object(journal.helper, "_write") as write,
            patch.object(journal, "_render", return_value=saved["target_render"]),
            patch(
                "infrastructure.compose.scripts.ops_compose_upgrade_handoff._archive_fingerprint",
                return_value=((1,), saved["backup_sha256"]),
            ),
            patch.object(
                journal.helper.storage,
                "inspect",
                side_effect={item["Id"]: item for item in source.values()}.get,
            ),
        ):
            journal.record_replacement_targets("/private/archive", b"key", identities)
            write.assert_called_once()
            for service, item in source.items():
                item["Config"]["Labels"]["com.docker.compose.replace"] = (
                    saved["original_services"][service]["id"]
                )
            journal.record_replacement_targets("/private/archive", b"key", identities)
            self.assertEqual(write.call_count, 2)
            source["ops-service"]["Config"]["Labels"]["com.docker.compose.replace"] = "0" * 64
            with self.assertRaises(ValueError):
                journal.record_replacement_targets("/private/archive", b"key", identities)

    def test_created_state_normalizes_only_proven_network_and_oom_defaults(self):
        original = self.source()["ops-service"]
        original["HostConfig"]["OomKillDisable"] = None
        expected = journal._service_config(original, self.project, "ops-service")
        created = copy.deepcopy(original)
        created["Id"] = "c" * 64
        created["Config"]["Hostname"] = "c" * 12
        created["HostConfig"]["OomKillDisable"] = False
        created["NetworkSettings"]["Networks"]["synthetic"]["NetworkID"] = ""
        created["NetworkSettings"]["Networks"]["synthetic"]["Aliases"] = ["c" * 12, "ops-service"]
        created["State"] = {"Status": "created"}
        actual = journal._service_config(
            created,
            self.project,
            "ops-service",
            created_networks={"synthetic": "123"},
            original_oom=None,
        )
        self.assertEqual(actual["inspection_sha256"], expected["inspection_sha256"])
        created["HostConfig"]["OomKillDisable"] = True
        actual = journal._service_config(
            created,
            self.project,
            "ops-service",
            created_networks={"synthetic": "123"},
            original_oom=None,
        )
        self.assertNotEqual(actual["inspection_sha256"], expected["inspection_sha256"])

    def test_compose_input_order_and_repeated_overrides_are_preserved(self):
        with patch.object(
            journal, "_file", side_effect=lambda path: {"path": path, "sha256": "a" * 64}
        ):
            actual = journal._inputs(["/a", "/b", "/a"])
        self.assertEqual([item["path"] for item in actual], ["/a", "/b", "/a"])

    def test_wsl_windows_compose_paths_are_translated_without_shell(self):
        from types import SimpleNamespace

        with (
            patch.dict(journal.os.environ, {"WSL_DISTRO_NAME": "synthetic"}),
            patch.object(
                journal.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=0, stdout=b"/mnt/c/compose.yaml\n"),
            ) as run,
        ):
            self.assertEqual(
                journal._translated_path(r"C:\compose.yaml", windows=False), "/mnt/c/compose.yaml"
            )
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0], ["wslpath", "-u", r"C:\compose.yaml"])

    def test_compose_pathlike_input_is_converted_before_wsl_translation(self):
        from pathlib import Path
        from types import SimpleNamespace

        with (
            patch.dict(journal.os.environ, {"WSL_DISTRO_NAME": "synthetic"}),
            patch.object(
                journal.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=0, stdout=b"C:/tmp/web.yaml\n"),
            ) as run,
        ):
            self.assertEqual(
                journal._translated_path(Path("/tmp/web.yaml"), windows=True), "C:/tmp/web.yaml"
            )
            self.assertEqual(run.call_args.args[0], ["wslpath", "-w", "/tmp/web.yaml"])

        for value in (b"/tmp/web.yaml", 123):
            with self.subTest(value=value), self.assertRaises(ValueError):
                journal._translated_path(value, windows=True)

    def test_wsl_path_translation_failure_is_rejected(self):
        from types import SimpleNamespace

        with (
            patch.dict(journal.os.environ, {"WSL_DISTRO_NAME": "synthetic"}),
            patch.object(
                journal.subprocess, "run", return_value=SimpleNamespace(returncode=1, stdout=b"")
            ),
            self.assertRaises(ValueError),
        ):
            journal._translated_path(r"C:\compose.yaml", windows=False)

    def test_any_commit_marker_forbids_original_recovery(self):
        with patch.object(journal.os.path, "lexists", return_value=True):
            with self.assertRaisesRegex(ValueError, "forbidden"):
                journal.guard_original_recovery("/archive")
        with patch.object(journal.os.path, "lexists", return_value=False):
            journal.guard_original_recovery("/archive")

    def test_journal_structure_is_strict(self):
        original = self.saved()
        altered = copy.deepcopy(original)
        altered["unexpected"] = "x"
        with self.assertRaises(ValueError):
            self.verify(altered, self.source("c"))


if __name__ == "__main__":
    unittest.main()
