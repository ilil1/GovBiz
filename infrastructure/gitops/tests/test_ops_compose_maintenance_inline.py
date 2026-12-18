"""Windows helper command size and source/stream preservation tests."""

import ast
import base64
import hashlib
import subprocess
import sys
import unittest
import zlib
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_maintenance_capture as capture
from infrastructure.compose.scripts import ops_compose_maintenance_inline as inline
from infrastructure.compose.scripts import ops_compose_maintenance_restore as restore


def unpack(stub):
    tree = ast.parse(stub)
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "b64decode"
    ]
    if len(calls) != 1 or not isinstance(calls[0].args[0], ast.Constant):
        raise ValueError("Invalid packed script")
    return zlib.decompress(base64.b64decode(calls[0].args[0].value, validate=True))


class PackedHelperTests(unittest.TestCase):
    def test_exact_source_and_stdin_are_preserved(self):
        source = (
            "import sys\nsys.stdout.buffer.write(sys.stdin.buffer.read()+sys.argv[1].encode())\n"
        )
        stub = inline.pack_script(source)
        self.assertEqual(unpack(stub), source.encode())
        result = subprocess.run(
            [sys.executable, "-c", stub, "-ok"], input=b"synthetic", capture_output=True, check=True
        )
        self.assertEqual(result.stdout, b"synthetic-ok")

    def test_changed_digest_fails_before_source_runs(self):
        source = "raise RuntimeError('source must never run')\n"
        stub = inline.pack_script(source)
        digest = hashlib.sha256(source.encode()).hexdigest()
        result = subprocess.run(
            [sys.executable, "-c", stub.replace(digest, "0" * 64)], capture_output=True
        )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, b"")

    def test_prefect_and_restore_fit_windows_command_limit(self):
        captured = []

        def fake_run(args, **_kwargs):
            captured.extend(args)
            return b"{}"

        with patch.object(capture.storage, "run", side_effect=fake_run):
            capture.prefect_snapshot("sha256:" + "a" * 64, "b" * 64)
        packed = captured[captured.index("-c") + 1]
        self.assertIn(b"prefect_quiescent", unpack(packed))
        self.assertLess(len(subprocess.list2cmdline(captured)), 30_000)
        raw_restore = restore._helper_script()
        packed_restore = inline.pack_script(raw_restore)
        self.assertEqual(unpack(packed_restore), raw_restore.encode())
        args = [
            "docker",
            "create",
            "--interactive",
            "--entrypoint",
            "python",
            "sha256:" + "c" * 64,
            "-B",
            "-c",
            packed_restore,
            "results",
        ]
        self.assertLess(len(subprocess.list2cmdline(args)), 30_000)
