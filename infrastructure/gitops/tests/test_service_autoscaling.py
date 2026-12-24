"""Render the opt-in HTTP HPA and retain default single-writer behavior."""

import copy
import unittest

from infrastructure.gitops.scripts.validation.check_msa import policy_errors, ROOT
from infrastructure.gitops.scripts.local.bootstrap_apps import render_service as render


from infrastructure.gitops.scripts.release.app_manifests import build


def eks(service):
    return [row for row in build(ROOT / "applications/overlays/eks") if row["metadata"]["name"] == service]


class ServiceAutoscalingTests(unittest.TestCase):
    def test_existing_services_keep_single_writer_defaults(self):
        for service in ("core-service", "catalog-service", "ai-service", "ops-service"):
            with self.subTest(service=service):
                objects = render(service)
                self.assertEqual(policy_errors(service, objects), [])
                deployment = next(item for item in objects if item["kind"] == "Deployment")
                self.assertEqual(deployment["spec"]["replicas"], 1)
                self.assertEqual(deployment["spec"]["strategy"], {"type": "Recreate"})
                self.assertEqual(deployment["spec"]["template"]["spec"]["terminationGracePeriodSeconds"], 60)
                self.assertFalse(any(item["kind"] == "HorizontalPodAutoscaler" for item in objects))

    def test_eks_hpa_targets_only_core_and_ai(self):
        rows = build(ROOT / "applications/overlays/eks")
        self.assertEqual({r["metadata"]["name"] for r in rows if r["kind"] == "HorizontalPodAutoscaler"},
                         {"ai-service", "core-service"})
        for service in ("ai-service", "core-service"):
            resources = {r["kind"]: r for r in rows if r["metadata"]["name"] == service}
            self.assertNotIn("Deployment", resources)
            self.assertNotIn("replicas", resources["Rollout"]["spec"])
            self.assertEqual(resources["HorizontalPodAutoscaler"]["spec"]["scaleTargetRef"],
                             {"apiVersion": "argoproj.io/v1alpha1", "kind": "Rollout", "name": service})

    def test_rendered_hpa_target_and_manual_replica_drift_are_rejected(self):
        original = eks("ai-service")
        settings = {"enabled": True, "minReplicas": 2, "maxReplicas": 3, "targetCPUUtilizationPercentage": 60}
        self.assertEqual(policy_errors("ai-service", original, autoscaling=settings, eks=True), [])
        for drift in ("target", "kind", "bounds", "replicas", "cpu", "hpa-missing"):
            objects = copy.deepcopy(original)
            deployment = next(item for item in objects if item["kind"] == "Rollout")
            hpa = next(item for item in objects if item["kind"] == "HorizontalPodAutoscaler")
            if drift == "target":
                hpa["spec"]["scaleTargetRef"]["name"] = "ops-service"
            elif drift == "kind":
                hpa["spec"]["scaleTargetRef"].update(kind="Deployment", apiVersion="apps/v1")
            elif drift == "bounds":
                hpa["spec"]["maxReplicas"] = 10
            elif drift == "replicas":
                deployment["spec"]["replicas"] = 1
            elif drift == "cpu":
                deployment["spec"]["template"]["spec"]["containers"][0]["resources"]["requests"]["cpu"] = "0m"
            else:
                objects.remove(hpa)
            with self.subTest(drift=drift):
                self.assertTrue(policy_errors("ai-service", objects, autoscaling=settings, eks=True))


if __name__ == "__main__":
    unittest.main()
