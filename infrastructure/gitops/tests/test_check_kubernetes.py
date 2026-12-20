"""Policy regressions against current rendered application releases."""

import shutil
import tempfile
import unittest
from pathlib import Path
from copy import deepcopy

from infrastructure.gitops.scripts.release import app_manifests, local_release
from infrastructure.gitops.scripts.validation.check_kubernetes import (
    application_profiles, check_eks_settings, check_local_argo, check_overlay, check_policy,
)
from infrastructure.release.repository import Fork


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

    def test_ci_rejects_shared_patches_outside_service_diff_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = Path(app_manifests.APP_PATH) / "overlays/eks/kustomization.yaml"
            (root / path).parent.mkdir(parents=True)
            (root / path).write_text((local_release.ROOT / path).read_text() + "\npatches: []\n")
            with self.assertRaisesRegex(ValueError, "EKS aggregate"):
                check_overlay("eks", root)

    def test_each_overlay_has_a_ci_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            overlays = root / local_release.APP_PATH / "overlays"
            (overlays / "local").mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "CI profiles"):
                application_profiles(root)
            (overlays / "eks").mkdir()
            with self.assertRaisesRegex(ValueError, "CI profiles"):
                application_profiles(root)
            (overlays / "integration-test").mkdir()
            self.assertCountEqual(application_profiles(root), ["local", "eks", "integration-test"])
            (overlays / "unchecked").mkdir()
            with self.assertRaisesRegex(ValueError, "unchecked"):
                application_profiles(root)

    def test_environment_boundaries(self):
        self.assertEqual(set(self.local) - set(self.eks), {"web"})
        self.assertEqual(set(self.eks), {"core-service", "catalog-service", "ai-service",
                                         "ops-service", "evaluation-runner", "disruption-budgets"})
        self.assertNotIn("disruption-budgets", self.local)
        self.assertFalse(any(row["kind"] == "PodDisruptionBudget"
                             for rows in self.local.values() for row in rows))
        self.assertEqual(len(self.eks["disruption-budgets"]), 5)
        self.assertTrue(all(row["kind"] == "PodDisruptionBudget"
                            for row in self.eks["disruption-budgets"]))
        with self.assertRaisesRegex(ValueError, "HPA"):
            check_policy(self.local, "eks")

    def test_incomplete_eks_inputs_stop_bootstrap_and_deployment_comparison(self):
        rows = [row for name, resources in self.eks.items() if name != "catalog-service" for row in resources]
        for read in (app_manifests.runtime_settings, app_manifests.deployment_settings):
            with self.subTest(reader=read.__name__), self.assertRaisesRegex(ValueError, "EKS workload"):
                read(rows, "eks")

    def test_eks_ci_requires_ops_traces_and_explicit_node_placement(self):
        rows = [row for resources in self.eks.values() for row in resources]
        settings = local_release.runtime_settings(rows, "eks")
        check_eks_settings(settings)
        for name in settings["runtime"]:
            modified = deepcopy(settings)
            modified["runtime"][name]["nodeSelector"] = {}
            with self.subTest(service=name), self.assertRaisesRegex(ValueError, "placement"):
                check_eks_settings(modified)
        for key in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL"):
            modified = deepcopy(settings)
            ops = modified["runtime"]["ops-service"]
            ops["references"] = [entry for entry in ops["references"] if entry["name"] != key]
            ops["env"].pop(key, None)
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "Ops trace"):
                check_eks_settings(modified)

    def test_local_application_rejects_wrong_source_sync_and_scope(self):
        fork = Fork("ilil1/GovBiz")
        runtime = {"items": [r for rows in self.local.values() for r in rows if r["kind"] == "Deployment"]}
        project, app = local_release.application(fork, runtime)
        for field, value in (("repoURL", "https://github.com/another/project.git"),
                             ("path", "infrastructure/gitops/applications/overlays/eks"), ("targetRevision", "main"),
                             ("tagPrefix", "govbiz-eks/"), ("helm", {})):
            with self.subTest(field=field):
                changed = deepcopy(app)
                changed["spec"]["source"][field] = value
                with self.assertRaisesRegex(ValueError, "source"):
                    check_local_argo(project, changed, fork.url, self.local)
        for field, value in (("enabled", False), ("prune", True), ("selfHeal", True)):
            with self.subTest(field=field):
                changed = deepcopy(app)
                changed["spec"]["syncPolicy"]["automated"][field] = value
                with self.assertRaisesRegex(ValueError, "auto-sync"):
                    check_local_argo(project, changed, fork.url, self.local)
        for key, rule in (("destinations", {"server": "*", "namespace": "*"}),
                          ("namespaceResourceWhitelist", {"group": "", "kind": "Secret"}),
                          ("clusterResourceWhitelist", {"group": "*", "kind": "*"})):
            with self.subTest(key=key):
                changed = deepcopy(project)
                changed["spec"][key].append(rule)
                with self.assertRaisesRegex(ValueError, "permissions"):
                    check_local_argo(changed, app, fork.url, self.local)

    def test_local_ai_digest_change_and_revert_are_isolated(self):
        images = {name: f"registry.invalid/{name}@sha256:{i:064x}"
                  for i, name in enumerate(self.local, 1)}
        original = images["ai-service"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = local_release.APP_PATH
            shutil.copytree(local_release.ROOT / path, root / path)

            def templates(ai_image):
                images["ai-service"] = ai_image
                workloads, _ = local_release.render_apps(root, "local", images)
                return {name: row["spec"]["template"] for name, rows in workloads.items()
                        for row in rows if row["kind"] == "Deployment"}

            before = templates(original)
            after = templates("registry.invalid/ai-service@sha256:" + "f" * 64)
            self.assertEqual({name for name in before if before[name] != after[name]}, {"ai-service"})
            self.assertEqual(templates(original), before)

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
