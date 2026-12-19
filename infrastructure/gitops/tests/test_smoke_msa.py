import copy
import unittest
from unittest.mock import patch

from infrastructure.gitops.scripts.validation.check_msa import SERVICES
from infrastructure.gitops.scripts.smoke.smoke_msa import STUBS, business_stores, validate_manifest


class MsaSmokeSafetyTests(unittest.TestCase):
    def fixture(self):
        names = set(SERVICES) | set(STUBS) | {"elasticsearch"}
        return {"images": {n: f"govbiz-{n}:msa-test-001" for n in names},
                "imageIds": {n: "sha256:" + "a" * 64 for n in names}}

    def test_business_stores_use_official_qdrant_without_evaluation(self):
        with patch("infrastructure.gitops.scripts.smoke.integration_charts.prefect",
                   side_effect=AssertionError("Business tests must not start Prefect")):
            rows = business_stores("govbiz-elasticsearch:msa-test-001")
        services = {r["metadata"]["name"]: r for r in rows if r["kind"] == "Service"}
        self.assertNotIn("prefect", services)
        self.assertIn(6333, [p["port"] for p in services["qdrant"]["spec"]["ports"]])
        stores = {r["metadata"]["name"]: r for r in rows if r["kind"] == "StatefulSet"}
        self.assertEqual(set(stores), {"core-mysql", "catalog-mysql", "ops-mysql", "redis", "elasticsearch", "qdrant"})
        qdrant = stores["qdrant"]
        self.assertTrue(qdrant["metadata"]["labels"]["helm.sh/chart"].startswith("qdrant-"))
        self.assertEqual(qdrant["spec"]["volumeClaimTemplates"][0]["spec"]["resources"]["requests"]["storage"], "1Gi")
        self.assertFalse(qdrant["spec"]["template"]["spec"]["automountServiceAccountToken"])
        self.assertEqual({r["metadata"]["namespace"] for r in rows}, {"govbiz-msa"})

    def test_accept_complete_local_manifest(self):
        validate_manifest(self.fixture())

    def test_reject_missing_images(self):
        fixture = self.fixture()
        del fixture["images"]["catalog-service"]
        with self.assertRaises(RuntimeError):
            validate_manifest(fixture)

    def test_reject_unrelated_and_mutable_tags(self):
        for image in ("another-project:msa-test-001", "govbiz-core-service:latest", "govbiz-core-service:stable"):
            fixture = copy.deepcopy(self.fixture())
            fixture["images"]["core-service"] = image
            with self.subTest(image=image), self.assertRaises(RuntimeError):
                validate_manifest(fixture)

    def test_require_image_ids(self):
        fixture = self.fixture()
        fixture["imageIds"]["core-service"] = "fake"
        with self.assertRaises(RuntimeError):
            validate_manifest(fixture)


if __name__ == "__main__":
    unittest.main()
