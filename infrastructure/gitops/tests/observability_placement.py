"""Check the scheduling policy in rendered EKS Pod specs, including chart defaults."""


def assert_observability_preferred(test, pod, *, weight=100):
    test.assertFalse(pod.get("nodeName"))
    test.assertIn(pod.get("nodeSelector", {}), ({}, {"kubernetes.io/os": "linux"}))
    affinity = pod.get("affinity", {})
    test.assertEqual(affinity.get("nodeAffinity"), {
        "preferredDuringSchedulingIgnoredDuringExecution": [{
            "weight": weight,
            "preference": {"matchExpressions": [{
                "key": "govbiz.io/workload-pool", "operator": "In", "values": ["observability"],
            }]},
        }],
    })
