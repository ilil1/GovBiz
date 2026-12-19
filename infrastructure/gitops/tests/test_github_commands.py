"""GitHub CLI response, error and timeout handling in release tools."""

import subprocess
import sys
import unittest
from unittest.mock import patch

from infrastructure.gitops.scripts.release import deployment, sync_images


class GitHubCommandTests(unittest.TestCase):
    def test_api_preserves_json_and_binary_receipt_contracts(self):
        for api in (deployment.api, sync_images.api):
            with patch.object(subprocess, "check_output", return_value=b'{"ok":true}'):
                self.assertEqual(api("repos/alice/project"), {"ok": True})
        with patch.object(subprocess, "check_output", return_value=b"PK\x00receipt"):
            self.assertEqual(
                sync_images.api("repos/alice/project/zip", binary=True),
                b"PK\x00receipt",
            )

    def test_external_stderr_is_captured_and_real_timeout_is_propagated(self):
        real_output = subprocess.check_output
        for api in (deployment.api, sync_images.api):
            for timeout in (False, True):

                def execute(command, *, should_timeout=timeout, timeout=90, **kwargs):
                    self.assertEqual(command[:2], ["gh", "api"])
                    self.assertEqual(timeout, 90)
                    self.assertEqual(kwargs.get("stderr"), subprocess.PIPE)
                    script = (
                        "import time; time.sleep(10)"
                        if should_timeout
                        else "import sys; sys.stderr.write('PRIVATE'); sys.exit(3)"
                    )
                    return real_output(
                        [sys.executable, "-c", script],
                        timeout=0.2 if should_timeout else 10,
                        **kwargs,
                    )

                expected = (
                    subprocess.TimeoutExpired
                    if timeout
                    else subprocess.CalledProcessError
                )
                with (
                    self.subTest(api=api.__module__, timeout=timeout),
                    patch.object(subprocess, "check_output", side_effect=execute),
                ):
                    with self.assertRaises(expected) as caught:
                        api("repos/alice/project")
                    if not timeout:
                        self.assertIn("PRIVATE", str(caught.exception.stderr))


if __name__ == "__main__":
    unittest.main()
