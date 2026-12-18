import copy
import unittest

from infrastructure.gitops.scripts.validation.check_msa import SERVICES
from infrastructure.gitops.scripts.smoke.smoke_msa import STUBS, validate_manifest


class MsaSmokeSafetyTests(unittest.TestCase):
    def fixture(self):
        names = set(SERVICES) | set(STUBS) | {"elasticsearch"}
        return {"images": {n: f"govbiz-{n}:msa-test-001" for n in names},
                "imageIds": {n: "sha256:" + "a" * 64 for n in names}}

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
