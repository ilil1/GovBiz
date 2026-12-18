import unittest
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_release_plan as plan


class ReleasePlanTests(unittest.TestCase):
    def test_only_expected_code_binds_are_removed(self):
        code = [
            {"type": "bind", "target": name, "source": "/source"}
            for name in ("/app/apps", "/app/config", "/app/manage.py")
        ]
        data = [
            {"type": "volume", "target": "/results", "source": "results"},
            {"type": "bind", "target": "/evaluation-data", "source": "/data", "read_only": True},
        ]
        config = {"services": {"ops-service": {"volumes": code + data}}}
        self.assertEqual(plan._data_volumes(config, "ops-service"), data)
        config["services"]["ops-service"]["volumes"].append(
            {"type": "bind", "target": "/app/extra", "source": "/extra"}
        )
        with self.assertRaises(ValueError):
            plan._data_volumes(config, "ops-service")

    def test_runner_tag_rejected_before_docker(self):
        with patch.object(plan.helper.storage, "run") as run:
            with self.assertRaises(ValueError):
                plan.verify_runner("mutable:latest")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
