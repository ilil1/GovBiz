import contextlib
import hmac
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_maintenance_stream as stream

KEY = b"a" * 64
DATA = b"synthetic private payload 314159\n" * 5000


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.archive = self.root / "backup.enc"

    def chunks(self, data=DATA):
        return (data[index : index + stream.CHUNK] for index in range(0, len(data), stream.CHUNK))

    def seal(self):
        return stream.seal_stream(self.chunks(), KEY, self.archive, len(DATA))

    def names(self):
        return sorted(path.name for path in self.root.iterdir())

    def test_round_trip_and_only_ciphertext_persisted(self):
        self.assertEqual(self.seal()["plaintext_bytes"], len(DATA))
        raw = self.archive.read_bytes()
        self.assertNotIn(DATA[:80], raw)
        self.assertEqual(b"".join(stream.open_stream(self.archive, KEY, len(DATA))), DATA)
        self.assertEqual(self.names(), ["backup.enc"])

    def test_wrong_key_tampering_and_truncation_never_yield_plaintext(self):
        self.seal()
        original = self.archive.read_bytes()
        with self.assertRaises(stream.StreamError):
            next(stream.open_stream(self.archive, b"b" * 64, len(DATA)))
        damaged = bytearray(original)
        damaged[-20] ^= 1
        self.archive.write_bytes(damaged)
        with self.assertRaises(stream.StreamError):
            next(stream.open_stream(self.archive, KEY, len(DATA)))
        self.archive.write_bytes(original[:-1])
        with self.assertRaises(stream.StreamError):
            next(stream.open_stream(self.archive, KEY, len(DATA)))

    def test_authenticated_truncated_cipher_fails_before_first_plaintext(self):
        self.seal()
        content = self.archive.read_bytes()
        cipher = content[len(stream.MAGIC) + 32 : -1]
        mac_key = hmac.digest(KEY, stream.LABEL, "sha256")
        tag = hmac.digest(mac_key, stream.MAGIC + cipher, "sha256")
        self.archive.write_bytes(stream.MAGIC + tag + cipher)
        with self.assertRaises(stream.StreamError):
            next(stream.open_stream(self.archive, KEY, len(DATA)))

    def test_failure_during_final_verification_removes_staged_archive(self):
        def failed(*args, **kwargs):
            yield b"synthetic"
            raise stream.StreamError("synthetic verification failure")

        with patch.object(stream, "_plaintext", side_effect=failed):
            with self.assertRaises(stream.StreamError):
                self.seal()
        self.assertEqual(self.names(), [])

    def test_limits_and_partial_input_failure_leave_no_archive(self):
        with self.assertRaises(stream.StreamError):
            stream.seal_stream(self.chunks(), KEY, self.archive, len(DATA) - 1)
        self.assertEqual(self.names(), [])

        def broken():
            yield b"safe synthetic"
            raise RuntimeError("private details must not escape")

        with self.assertRaises(stream.StreamError) as error:
            stream.seal_stream(broken(), KEY, self.archive, 100)
        self.assertNotIn("private details", str(error.exception))
        self.assertEqual(self.names(), [])

    @unittest.skipIf(os.name != "posix", "POSIX streaming deadline")
    def test_stalled_input_kills_openssl_without_feeder(self):
        processes = []
        entered = []
        closed = []
        original = stream._openssl

        def start(*args, **kwargs):
            process = original(*args, **kwargs)
            processes.append(process)
            return process

        def stalled():
            try:
                yield b"synthetic"
                entered.append(True)
                time.sleep(10)
                yield b"later"
            finally:
                closed.append(True)

        with (
            patch.object(stream, "TIMEOUT", 0.2),
            patch.object(stream, "_openssl", side_effect=start),
        ):
            with self.assertRaises(stream.StreamError):
                stream.seal_stream(stalled(), KEY, self.archive, 100)
        self.assertTrue(processes)
        self.assertTrue(entered and closed)
        self.assertTrue(all(process.poll() is not None for process in processes))
        self.assertEqual(self.names(), [])

    def test_oversized_and_empty_chunks_are_rejected(self):
        for value in (b"", b"x" * (stream.CHUNK + 1)):
            with self.subTest(size=len(value)), self.assertRaises(stream.StreamError):
                stream.seal_stream(iter([value]), KEY, self.archive, stream.MAX_PLAIN)
            self.assertEqual(self.names(), [])

    def test_existing_destination_is_never_overwritten(self):
        self.archive.write_bytes(b"existing")
        with self.assertRaises(stream.StreamError):
            self.seal()
        self.assertEqual(self.archive.read_bytes(), b"existing")
        self.assertEqual(self.names(), ["backup.enc"])

    def test_verified_ciphertext_snapshot_survives_source_modification(self):
        self.seal()
        reader = stream.open_stream(self.archive, KEY, len(DATA))
        with contextlib.closing(reader):
            first = next(reader)
            self.archive.write_bytes(b"changed after authentication")
            self.assertEqual(first + b"".join(reader), DATA)

    def test_close_on_partial_consume_closes_ciphertext_staging(self):
        self.seal()
        opened = []
        original = tempfile.TemporaryFile

        def capture(*args, **kwargs):
            handle = original(*args, **kwargs)
            opened.append(handle)
            return handle

        with patch.object(stream.tempfile, "TemporaryFile", side_effect=capture):
            with contextlib.closing(stream.open_stream(self.archive, KEY, len(DATA))) as reader:
                self.assertTrue(next(reader))
        self.assertTrue(opened and all(handle.closed for handle in opened))
        self.assertEqual(self.names(), ["backup.enc"])

    def test_plaintext_limit_checked_before_yield(self):
        self.seal()
        with self.assertRaises(stream.StreamError):
            next(stream.open_stream(self.archive, KEY, len(DATA) - 1))

    @unittest.skipIf(os.name == "nt", "POSIX file permissions")
    def test_public_archive_and_symbolic_link_are_rejected(self):
        self.seal()
        self.archive.chmod(0o644)
        with self.assertRaises(stream.StreamError):
            next(stream.open_stream(self.archive, KEY, len(DATA)))
        self.archive.chmod(0o600)
        alias = self.root / "alias.enc"
        alias.symlink_to(self.archive)
        with self.assertRaises(stream.StreamError):
            next(stream.open_stream(alias, KEY, len(DATA)))


if __name__ == "__main__":
    unittest.main()
