import io
import unittest
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_maintenance_sections as sections


class SectionTests(unittest.TestCase):
    def make_sections(self):
        return [(name, [name.encode(), b"-data"]) for name in sections.NAMES]

    def test_round_trip_and_digests(self):
        raw = b"".join(sections.pack_sections(self.make_sections()))
        restored = {name: bytearray() for name in sections.NAMES}
        ended = []

        def consume(name, chunk):
            if chunk is None:
                ended.append(name)
            else:
                restored[name].extend(chunk)

        summary = sections.unpack_sections(io.BytesIO(raw), consume)
        self.assertEqual(ended, list(sections.NAMES))
        for name in sections.NAMES:
            self.assertEqual(restored[name], (name + "-data").encode())
            self.assertEqual(summary[name]["bytes"], len(name) + 5)

    def test_truncation_tampering_and_trailing_bytes_fail(self):
        raw = b"".join(sections.pack_sections(self.make_sections()))
        for broken in (raw[:-1], raw.replace(b"-data", b"-evil", 1), raw + b"x"):
            with self.assertRaises(ValueError):
                sections.unpack_sections(io.BytesIO(broken), lambda *_: None)

    def test_order_and_size_limits(self):
        with self.assertRaises(ValueError):
            list(sections.pack_sections(self.make_sections()[::-1]))
        values = self.make_sections()
        values[0] = ("metadata", [b"x" * (sections.CHUNK + 1)])
        with self.assertRaises(ValueError):
            list(sections.pack_sections(values))
        with patch.object(sections, "MAX_BYTES", 1), self.assertRaises(ValueError):
            list(sections.pack_sections(self.make_sections()))


if __name__ == "__main__":
    unittest.main()
