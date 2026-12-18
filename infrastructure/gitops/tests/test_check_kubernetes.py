"""Policy regressions against current rendered application releases."""

import unittest
from copy import deepcopy

from infrastructure.gitops.scripts.validation.check_kubernetes import check_overlay, check_policy


class KubernetesPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.local = check_overlay("local")
        cls.eks = check_overlay("eks")

    def setUp(self):
        self.rows = deepcopy(self.local)
        self.pod = next(row for row in self.rows["ops-service"]
                        if row["kind"] == "Deployment")["spec"]["template"]["spec"]
        self.app = self.pod["containers"][0]

    def test_environment_boundaries(self):
        self.assertEqual(set(self.local) - set(self.eks), {"web"})
        self.assertEqual(set(self.eks), {"core-service", "catalog-service", "ai-service",
                                         "ops-service", "evaluation-runner"})
        with self.assertRaisesRegex(ValueError, "HPA"):
            check_policy(self.local, "eks")

    def test_services_cannot_expose_ports(self):
        service = next(row for row in self.rows["web"] if row["kind"] == "Service")
        service["spec"]["type"] = "NodePort"
        with self.assertRaisesRegex(ValueError, "internal"):
            check_policy(self.rows, "local")

    def test_ops_runtime(self):
        env = {entry["name"]: entry for entry in self.app["env"]}
        for key, value in (("DB_HOST", "localhost"), ("DJANGO_DEBUG", "true"),
                           ("DJANGO_ALLOWED_HOSTS", "*")):
            with self.subTest(key=key):
                previous = env[key]["value"]
                env[key]["value"] = value
                with self.assertRaisesRegex(ValueError, "database"):
                    check_policy(self.rows, "local")
                env[key]["value"] = previous

    def test_ops_credentials_must_reference_the_service_secret(self):
        entry = next(e for e in self.app["env"] if e["name"] == "DB_PASSWORD")
        entry["valueFrom"]["secretKeyRef"]["name"] = "other-runtime"
        with self.assertRaisesRegex(ValueError, "DB_PASSWORD"):
            check_policy(self.rows, "local")
        self.app["env"].remove(entry)
        with self.assertRaisesRegex(ValueError, "DB_PASSWORD"):
            check_policy(self.rows, "local")

    def test_db_failure_is_not_liveness_failure(self):
        self.app["livenessProbe"] = self.app["readinessProbe"]
        with self.assertRaisesRegex(ValueError, "liveness"):
            check_policy(self.rows, "local")

    def test_readiness_exceeds_db_timeout(self):
        self.app["readinessProbe"]["timeoutSeconds"] = 5
        with self.assertRaisesRegex(ValueError, "timeout"):
            check_policy(self.rows, "local")

    def test_bounded_storage_and_non_root_identity(self):
        self.pod["volumes"][0]["emptyDir"].clear()
        with self.assertRaisesRegex(ValueError, "isolation"):
            check_policy(self.rows, "local")
        self.pod["volumes"][0]["emptyDir"]["sizeLimit"] = "256Mi"
        self.pod["securityContext"]["runAsUser"] = 0
        with self.assertRaisesRegex(ValueError, "isolation"):
            check_policy(self.rows, "local")
