import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper
from infrastructure.compose.scripts import ops_compose_vector_cache_volume as volume


class CacheVolumePreparationUnitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.journal = Path(self.temp.name) / "journal"
        self.owner = "a" * 32
        self.name = "govbiz-cache-" + self.owner
        self.image = "sha256:" + "b" * 64
        self.id = "c" * 64
        self.key = b"synthetic-key"
        self.enterContext(patch.object(helper.recovery, "private_path", side_effect=Path))
        self.enterContext(
            patch.object(
                helper.storage, "seal", side_effect=lambda data, _: json.dumps(data).encode()
            )
        )
        self.enterContext(
            patch.object(helper.storage, "open_payload", side_effect=lambda raw, _: json.loads(raw))
        )
        self.enterContext(patch.object(volume.keys, "read_private_key", return_value=self.key))

    @patch.object(volume, "VOLUME_PREPARATION_VERIFIED", False)
    def test_default_guard_prevents_docker_access(self):
        with patch.object(volume.storage, "run") as docker:
            with self.assertRaisesRegex(ValueError, "disabled"):
                volume.prepare(self.journal, "unused", self.image)
        docker.assert_not_called()

    def test_recorded_intent_is_read_only_and_discloses_no_key(self):
        intent = {"version": 1, "owner": self.owner, "volume": self.name, "image": self.image}
        helper._write(Path(str(self.journal) + ".cache-volume-intent"), self.key, intent)
        with patch.object(volume.storage, "run") as docker:
            result = volume.inspect_preparation(self.journal, "unused")
        self.assertEqual(
            result, {"status": "INTENT_RECORDED", "volume": self.name, "owner": self.owner}
        )
        docker.assert_not_called()

    def test_wrong_owner_fails_before_docker_access(self):
        ready = {
            "version": 1,
            "owner": self.owner,
            "volume": self.name,
            "image": self.image,
            "id": self.id,
            "finished_at": "2026-12-11T00:00:00Z",
        }
        helper._write(Path(str(self.journal) + ".cache-volume-ready"), self.key, ready)
        with patch.object(volume.storage, "run") as docker:
            with self.assertRaisesRegex(ValueError, "Invalid cache volume"):
                volume.verify_ready(self.journal, "unused", volume=self.name, owner="d" * 32)
        docker.assert_not_called()

    def test_proof_from_different_image_is_rejected_before_docker(self):
        ready = {
            "version": 1,
            "owner": self.owner,
            "volume": self.name,
            "image": self.image,
            "id": self.id,
            "finished_at": "2026-12-11T00:00:00Z",
        }
        helper._write(Path(str(self.journal) + ".cache-volume-ready"), self.key, ready)
        with patch.object(volume.storage, "run") as docker:
            with self.assertRaisesRegex(ValueError, "Invalid cache volume"):
                volume.verify_ready(
                    self.journal,
                    "unused",
                    volume=self.name,
                    owner=self.owner,
                    expected_image="sha256:" + "d" * 64,
                )
        docker.assert_not_called()

    def test_only_chown_capability_is_allowed(self):
        item = {
            "Id": self.id,
            "Image": self.image,
            "Name": "/govbiz-cache-init-" + self.owner,
            "RestartCount": 0,
            "Config": {
                "Labels": {"ai.govbiz.cache-init-owner": self.owner},
                "User": "0:0",
                "Entrypoint": ["python"],
                "Cmd": ["-B", "-c", volume.INIT],
            },
            "HostConfig": {
                "CapDrop": ["ALL"],
                "CapAdd": ["CAP_CHOWN"],
                "SecurityOpt": ["no-new-privileges:true"],
                "NetworkMode": "none",
                "ReadonlyRootfs": True,
                "RestartPolicy": {"Name": "no"},
            },
            "Mounts": [
                {"Destination": "/recovery", "Type": "volume", "Name": self.name, "RW": True}
            ],
            "State": {"Running": False, "Status": "created"},
        }
        with patch.object(volume.storage, "inspect", return_value=item):
            volume._check_init(self.id, self.image, self.name, self.owner, finished=False)
            item["HostConfig"]["CapAdd"].append("CAP_SYS_ADMIN")
            with self.assertRaisesRegex(ValueError, "identity differs"):
                volume._check_init(self.id, self.image, self.name, self.owner, finished=False)
