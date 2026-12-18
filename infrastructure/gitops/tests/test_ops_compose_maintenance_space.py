import unittest

from infrastructure.compose.scripts import ops_compose_maintenance_space as space


class SpaceTests(unittest.TestCase):
    def test_production_sized_synthetic_inputs_include_staging_and_headroom(self):
        stores = {
            "results": {"bytes": 128_241_470, "entries": 1000},
            "evidence": {"bytes": 1_022_271, "entries": 1000},
            "prefect": {"bytes": 11_381_045, "entries": 1000},
        }
        estimate = space.estimate(1_040_186, stores, metadata_bytes=1024 * 1024)
        self.assertGreater(estimate["max_plain_bytes"], 4 * 140_644_786 // 3)
        self.assertGreaterEqual(
            estimate["required_free_bytes"], 2 * estimate["max_ciphertext_bytes"] + space.HEADROOM
        )
        self.assertLess(estimate["required_free_bytes"], 900 * 1024 * 1024)

    def test_rejects_oversized_and_missing_inventory(self):
        with self.assertRaises(ValueError):
            space.estimate(1, {}, metadata_bytes=0)
        oversized = {
            name: {"bytes": 1, "entries": 1} for name in ("results", "evidence", "prefect")
        }
        oversized["results"]["bytes"] = 257 * 1024 * 1024
        with self.assertRaises(ValueError):
            space.estimate(1, oversized, metadata_bytes=0)


if __name__ == "__main__":
    unittest.main()
