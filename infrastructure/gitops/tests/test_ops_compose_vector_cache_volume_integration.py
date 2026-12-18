"""Optional synthetic Docker test for cache recovery volume preparation."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

from infrastructure.compose.scripts import ops_compose_upgrade_helper as helper
from infrastructure.compose.scripts import ops_compose_vector_cache_volume as volume
from test_ops_compose_maintenance_integration import run


@unittest.skipUnless(os.environ.get("OPS_COMPOSE_UPGRADE_TEST_IMAGE"), "Synthetic image required")
class CacheVolumePreparationTests(unittest.TestCase):
    def setUp(self):
        self.owner = os.environ.get("GOVBIZ_SYNTHETIC_OWNER") or uuid4().hex
        self.name = "govbiz-cache-" + self.owner
        self.helper_name = "govbiz-cache-init-" + self.owner
        self.temp = tempfile.TemporaryDirectory(dir=os.environ["GOVBIZ_SYNTHETIC_PRIVATE_DIR"])
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.cleanup_owned)
        self.path = Path(self.temp.name)
        self.key = self.path / "key"
        self.key.write_bytes(b"a" * 64)
        self.key.chmod(0o600)
        self.journal = self.path / "journal"
        self.image = (
            run(
                [
                    "docker",
                    "image",
                    "inspect",
                    "--format",
                    "{{.Id}}",
                    os.environ["OPS_COMPOSE_UPGRADE_TEST_IMAGE"],
                ]
            )
            .decode()
            .strip()
        )

    def cleanup_owned(self):
        result = subprocess.run(
            [
                "docker",
                "inspect",
                "--format",
                '{{index .Config.Labels "ai.govbiz.cache-init-owner"}}',
                self.helper_name,
            ],
            capture_output=True,
            check=False,
        )
        if result.returncode == 0 and result.stdout.decode().strip() == self.owner:
            run(["docker", "rm", "--force", self.helper_name])
        result = subprocess.run(
            ["docker", "volume", "inspect", "--format", "{{json .Labels}}", self.name],
            capture_output=True,
            check=False,
        )
        if (
            result.returncode == 0
            and json.loads(result.stdout).get("ai.govbiz.cache-owner") == self.owner
        ):
            run(["docker", "volume", "rm", self.name])

    def test_creation_permissions_and_authenticated_ownership(self):
        with (
            patch.object(volume, "VOLUME_PREPARATION_VERIFIED", True),
            patch.object(volume, "uuid4", return_value=UUID(self.owner)),
        ):
            result = volume.prepare(self.journal, self.key, self.image)
            self.assertEqual(
                result, {"status": "VERIFIED", "volume": self.name, "owner": self.owner}
            )
            again = volume.verify_ready(self.journal, self.key, volume=self.name, owner=self.owner)
            self.assertEqual(again["status"], "VERIFIED")
        state = helper._read(Path(str(self.journal) + ".cache-volume-ready"), b"a" * 64)
        self.assertEqual(state["owner"], self.owner)
        self.assertEqual(state["volume"], self.name)

    def test_existing_owned_volume_is_never_reinitialized(self):
        run(
            [
                "docker",
                "volume",
                "create",
                "--label",
                "ai.govbiz.cache-owner=" + self.owner,
                self.name,
            ]
        )
        with (
            patch.object(volume, "VOLUME_PREPARATION_VERIFIED", True),
            patch.object(volume, "uuid4", return_value=UUID(self.owner)),
        ):
            with self.assertRaisesRegex(ValueError, "already exists"):
                volume.prepare(self.journal, self.key, self.image)
        self.assertFalse(Path(str(self.journal) + ".cache-volume-intent").exists())
