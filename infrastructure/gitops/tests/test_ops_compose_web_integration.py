"""Opt-in: isolated Compose web replacement using only synthetic files/volumes."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from infrastructure.compose.scripts import ops_compose_web_switch as web


@unittest.skipUnless(
    os.environ.get("GOVBIZ_WEB_SYNTHETIC_TEST") == "1"
    and os.environ.get("OPS_WEB_SYNTHETIC_TEST_IMAGE"),
    "synthetic Docker test image required",
)
class SyntheticWebSwitch(unittest.TestCase):
    def setUp(self):
        self.directory = Path(
            tempfile.mkdtemp(prefix="govbiz-web-synthetic-", dir=os.environ["GOVBIZ_TEST_CDIR"])
        )
        self.addCleanup(shutil.rmtree, self.directory)
        self.project = "govbizweb" + uuid4().hex[:18]
        self.old = self.directory / "old"
        self.new = self.directory / "new"
        for root in (self.old, self.new):
            webroot = root / "frontend/web/src/presentation/features/ops"
            webroot.mkdir(parents=True)
            (root / "frontend/web/package.json").write_text("{}", encoding="utf-8")
            for filename in ("OpsApp.tsx", "ScheduleSettingsPanel.tsx"):
                (webroot / filename).write_text("synthetic", encoding="utf-8")
        shared = self.directory / "shared"
        shared.mkdir()
        sources = {
            name: str(path)
            for name, path in {
                web.WEB_ROOT: self.old / "frontend/web",
                web.OPS_APP: self.old / "frontend/web/src/presentation/features/ops/OpsApp.tsx",
                web.SCHEDULE: self.old
                / "frontend/web/src/presentation/features/ops/ScheduleSettingsPanel.tsx",
                "/app/frontend/packages/shared": shared,
            }.items()
        }
        volumes = [
            {
                "type": "bind",
                "source": web.journal._translated_path(source, windows=True),
                "target": target,
            }
            for target, source in sources.items()
        ]
        for index, target in enumerate(sorted(web.REQUIRED_VOLUMES)):
            volumes.append({"type": "volume", "source": "data" + str(index), "target": target})
        config = {
            "services": {
                "web": {
                    "image": os.environ["OPS_WEB_SYNTHETIC_TEST_IMAGE"],
                    "command": ["sh", "-c", "sleep 600"],
                    "volumes": volumes,
                }
            },
            "volumes": {"data0": {}, "data1": {}, "data2": {}},
        }
        self.files = []
        for index in range(12):
            path = self.directory / ("compose-" + str(index) + ".json")
            path.write_text(
                json.dumps(config if index == 0 else {"services": {}}), encoding="utf-8"
            )
            self.files.append(str(path))
        self.base = web._command(self.project, str(self.directory), self.files, [])
        self.addCleanup(self.cleanup_resources)
        proc = subprocess.run(
            self.base + ["up", "-d", "--no-deps", "--no-build", "--pull", "never", "web"],
            timeout=120,
            capture_output=True,
            check=False,
        )
        if proc.returncode:
            raise ValueError(
                "Synthetic Compose start failed: "
                + proc.stderr.decode("utf-8", errors="replace")[-1200:]
            )

    def cleanup_resources(self):
        web.helper.storage.run(self.base + ["down", "--volumes", "--remove-orphans"], timeout=120)

    def test_real_target_and_failure_rollback(self):
        initial = web._inspect(self.project)
        # This fixture runs a sleeping synthetic container, not the actual Vite server.
        with patch.object(web, "WEB_SWITCH_VERIFIED", True), patch.object(web, "_verify_ready"):
            candidate = self.directory / "preflight.json"
            self.assertEqual(
                web.preflight(self.project, str(self.new), str(candidate)), {"status": "VERIFIED"}
            )
            self.assertFalse(candidate.exists())
            verify = web._verify_runtime

            def fail_once(current, original, replacements):
                if current["Id"] != original["Id"] and not fail_once.failed:
                    fail_once.failed = True
                    raise ValueError("synthetic failure")
                verify(current, original, replacements)

            fail_once.failed = False
            with patch.object(web, "_verify_runtime", side_effect=fail_once):
                with self.assertRaisesRegex(ValueError, "synthetic failure"):
                    web.switch(self.project, str(self.new), str(self.directory / "failed.json"))
            restored = web._inspect(self.project)
            self.assertNotEqual(initial["Id"], restored["Id"])
            result = web.switch(self.project, str(self.new), str(self.directory / "success.json"))
            self.assertEqual(result["status"], "RESTORED_NEW")
            web._verify_runtime(web._inspect(self.project), restored, web._targets(str(self.new)))


if __name__ == "__main__":
    unittest.main()
