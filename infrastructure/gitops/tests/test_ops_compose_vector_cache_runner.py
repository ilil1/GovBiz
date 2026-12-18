import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_vector_cache_runner as runner


class CacheRecoveryVolumeTests(unittest.TestCase):
    def setUp(self):
        self.owner = "a" * 32
        self.volume = "govbiz-cache-" + self.owner
        self.results = "synthetic_ops-results"
        self.recovery = {
            "Name": self.volume,
            "Driver": "local",
            "Labels": {"ai.govbiz.cache-owner": self.owner},
            "Mountpoint": "/var/lib/docker/volumes/" + self.volume + "/_data",
            "Options": None,
        }
        self.original = {
            "Name": self.results,
            "Driver": "local",
            "Labels": {},
            "Mountpoint": "/var/lib/docker/volumes/" + self.results + "/_data",
            "Options": None,
        }

    def responses(self, *, running=b""):
        return [json.dumps([self.recovery]).encode(), json.dumps([self.original]).encode(), running]

    def test_distinct_owned_default_volumes_are_accepted(self):
        with patch.object(runner.storage, "run", side_effect=self.responses()):
            runner._volume(self.volume, self.owner, self.results)

    def test_bind_volume_is_rejected_before_helper_start(self):
        self.recovery["Options"] = {"type": "none", "device": "/source", "o": "bind"}
        with (
            patch.object(runner.storage, "run", side_effect=self.responses()),
            self.assertRaises(ValueError),
        ):
            runner._volume(self.volume, self.owner, self.results)

    def test_result_alias_is_rejected_before_helper_start(self):
        self.original["Mountpoint"] = self.recovery["Mountpoint"]
        with (
            patch.object(runner.storage, "run", side_effect=self.responses()),
            self.assertRaises(ValueError),
        ):
            runner._volume(self.volume, self.owner, self.results)

    def test_running_holder_is_rejected(self):
        with (
            patch.object(runner.storage, "run", side_effect=self.responses(running=b"running")),
            self.assertRaises(ValueError),
        ):
            runner._volume(self.volume, self.owner, self.results)

    def test_both_fixed_helper_programs_compile(self):
        for action in ("stage", "restore"):
            code = runner._driver(action)
            compile(code, "<synthetic>", "exec")
            args = [
                "docker",
                "create",
                "--network",
                "container:" + "a" * 64,
                "--mount",
                "type=volume,src=synthetic_ops-results,dst=/results",
                "--mount",
                "type=volume,src=govbiz-cache-" + "b" * 32 + ",dst=/recovery",
                "--entrypoint",
                "python",
                "sha256:" + "c" * 64,
                "-B",
                "-c",
                code,
            ]
            self.assertLess(len(subprocess.list2cmdline(args)), 30_000)


class CacheRecoveryProofWindowTests(unittest.TestCase):
    def test_preparation_proof_is_rechecked_after_backup_restore(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "backup"
            archive.write_bytes(b"synthetic encrypted backup")
            archive.chmod(0o600)
            evidence = {"vector-cache/" + "a" * 64 + ".json": {"kind": "file"}}
            args = dict(
                output=archive,
                key=b"a" * 64,
                key_file=Path(directory) / "key",
                image="sha256:" + "b" * 64,
                mysql="c" * 64,
                mysql_image="sha256:" + "d" * 64,
                restore_image="sha256:" + "e" * 64,
                results_volume="synthetic_ops-results",
                recovery_volume="govbiz-cache-" + "f" * 32,
                recovery_owner="f" * 32,
                recovery_proof=Path(directory) / "proof",
                host_free_bytes=999999999,
                query=lambda _: "0",
                project="synthetic",
                identities={},
                prefect_volume="synthetic_prefect-data",
                source={},
            )
            with (
                patch.object(runner, "VECTOR_HELPER_VERIFIED", True),
                patch.object(runner.journal, "VECTOR_JOURNAL_VERIFIED", True),
                patch.object(runner.operation, "SYNC_RECOVERY_VERIFIED", True),
                patch.object(runner, "_window"),
                patch.object(runner, "_volume"),
                patch.object(runner.restore, "_private_archive"),
                patch.object(
                    runner.restore,
                    "verify_archive",
                    return_value={"status": "VERIFIED", "vector_cache_evidence": evidence},
                ),
                patch("infrastructure.compose.scripts.ops_compose_vector_cache_volume.verify_ready") as proof,
                patch.object(runner.journal, "begin"),
                patch.object(
                    runner,
                    "_run_helper",
                    return_value={"status": "VERIFIED", "completed": 1, "copied_files": 1},
                ),
            ):
                runner.stage_in_helper(**args)
            self.assertEqual(proof.call_count, 2)
