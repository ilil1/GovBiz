"""Replacement must use owned volumes, change the real address and fail closed."""

import copy
import json
import subprocess
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from infrastructure.gitops.scripts.local import ops_bridge
from infrastructure.gitops.scripts.smoke import smoke_ops_evaluation as evaluation
from infrastructure.gitops.scripts.smoke import smoke_ops_replacement as smoke

PROJECT = "govbiz-bridge-smoke-0123456789"
RUN_ID = "8f54ebfc-8692-4f71-836e-8ad9debce471"
SETTINGS = {"cluster": PROJECT, "namespace": "govbiz-msa", "stateId": "a" * 32}
NETWORK = "fixture-network"
OLD = {
    "prefect": {
        "id": "p-old",
        "image": "p-image",
        "volume": PROJECT + "_prefect-data",
        "address": "172.28.0.2",
    },
}
NEW = {
    "prefect": {**OLD["prefect"], "id": "p-new", "address": "172.28.0.4"},
}


def topology(endpoints):
    return {
        "networkId": NETWORK,
        "subnets": ["172.28.0.0/16"],
        "nodeId": "node",
        "nodeConnected": True,
        "containers": {name: item["id"] for name, item in endpoints.items()},
        "addresses": {name: item["address"] for name, item in endpoints.items()},
    }


class ContainerOwnershipTests(unittest.TestCase):
    def info(self):
        return {
            "Id": "p-old",
            "Image": "p-image",
            "Running": True,
            "Labels": {
                "com.docker.compose.project": PROJECT,
                "com.docker.compose.service": "prefect",
            },
            "Mounts": [
                {
                    "Type": "volume",
                    "Name": PROJECT + "_prefect-data",
                    "Destination": "/var/lib/prefect",
                    "RW": True,
                }
            ],
            "Networks": {NETWORK: {"NetworkID": NETWORK, "IPAddress": "172.28.0.2"}},
        }

    def test_returns_only_identity_image_volume_address(self):
        with patch.object(
            smoke, "execute", return_value=json.dumps(self.info())
        ) as command:
            self.assertEqual(
                smoke.container("p-old", PROJECT, "prefect", NETWORK, NETWORK),
                OLD["prefect"],
            )
        self.assertNotIn("Config.Env", str(command.call_args))

    def test_foreign_stopped_oneoff_or_wrong_volume_cannot_be_replaced(self):
        for mutate in (
            lambda x: x.update(Running=False),
            lambda x: x["Labels"].update(
                {"com.docker.compose.project": "user-project"}
            ),
            lambda x: x["Labels"].update({"com.docker.compose.service": "database"}),
            lambda x: x["Labels"].update({"com.docker.compose.oneoff": "True"}),
            lambda x: x["Mounts"][0].update(Name="user-data"),
            lambda x: x["Mounts"][0].update(Type="bind"),
            lambda x: x["Mounts"][0].update(RW=False),
            lambda x: x["Networks"][NETWORK].update(NetworkID="other"),
        ):
            info = self.info()
            mutate(info)
            with (
                patch.object(smoke, "execute", return_value=json.dumps(info)),
                self.assertRaises(AssertionError),
            ):
                smoke.container("p-old", PROJECT, "prefect", NETWORK, NETWORK)


class ReplacementTests(unittest.TestCase):
    def test_only_prefect_is_recreated_and_its_volume_and_image_must_match(self):
        for change in ({}, {"image": "changed"}, {"volume": "other"}, {"id": "p-old"}):
            with (
                self.subTest(change=change),
                patch.object(smoke, "container", side_effect=[OLD["prefect"], NEW["prefect"] | change]),
                patch.object(smoke, "execute", side_effect=["", "p-new"]) as run,
            ):
                if change:
                    with self.assertRaises(AssertionError):
                        smoke.replace_endpoints(["compose"], {}, PROJECT, NETWORK, topology(OLD))
                else:
                    self.assertEqual(
                        smoke.replace_endpoints(["compose"], {}, PROJECT, NETWORK, topology(OLD)),
                        (OLD, NEW),
                    )
                    self.assertIn("--force-recreate", run.call_args_list[0].args[0])
                    self.assertEqual(run.call_args_list[0].args[0][-1], "prefect")

    def test_multiple_prefect_containers_are_not_adopted(self):
        with (
            patch.object(smoke, "container", return_value=OLD["prefect"]),
            patch.object(smoke, "execute", side_effect=["", "p-new other"]),
            self.assertRaises(AssertionError),
        ):
            smoke.replace_endpoints(["compose"], {}, PROJECT, NETWORK, topology(OLD))


class RouteRecoveryTests(unittest.TestCase):
    def exercise(
        self,
        *,
        stale_error="address changed",
        changed_service=False,
        repair_on_check=False,
    ):
        report = {"compose_project": PROJECT}
        old_routes = {
            (item["kind"], item["metadata"]["name"]): item
            for item in ops_bridge.manifests(
                SETTINGS, PROJECT, topology(OLD)["addresses"]
            )
        }
        if repair_on_check:
            old_routes[("EndpointSlice", "ops-compose-prefect")]["endpoints"][0][
                "addresses"
            ] = ["172.28.0.4"]
        identities = {
            "ops-compose-prefect": {"uid": "p-service", "cluster_ip": "10.96.0.1"},
        }
        with (
            patch.object(
                smoke.fork_cluster, "commands", return_value=([], ["kubectl"], [])
            ),
            patch.object(smoke.artifacts, "require_disposable"),
            patch.object(
                smoke.ops_bridge,
                "connect",
                side_effect=[
                    None,
                    ValueError(stale_error) if stale_error else None,
                    None,
                    None,
                ],
            ) as connect,
            patch.object(
                smoke.ops_bridge, "topology", side_effect=[topology(OLD), topology(NEW)]
            ),
            patch.object(smoke, "replace_endpoints", return_value=(OLD, NEW)),
            patch.object(
                smoke,
                "service_identities",
                side_effect=[identities, {} if changed_service else identities],
            ),
            patch.object(
                smoke.ops_bridge, "existing_resources", return_value=old_routes
            ),
            patch.object(smoke, "wait_runtime", return_value={"status": "PASS"}),
            patch.object(smoke.fork_web, "forwards", return_value=nullcontext()),
            patch.object(
                smoke.artifacts,
                "check_access",
                return_value={"report_http_status": 200},
            ),
        ):
            smoke.verify(
                Path("state"),
                SETTINGS,
                [],
                {},
                "password",
                {"id": RUN_ID},
                "a" * 64,
                report,
            )
        self.assertEqual(
            [call.kwargs.get("check", False) for call in connect.call_args_list],
            [True, True, False, True],
        )
        return report

    def test_route_recovery_still_requires_new_evaluation_before_pass(self):
        report = self.exercise()
        evidence = report["replacement_recovery"]
        self.assertTrue(evidence["routes_recovered"])
        self.assertTrue(evidence["prefect_address_changed"])
        self.assertTrue(evidence["volumes_preserved"])
        self.assertEqual(evidence["status"], "FAIL")

    def test_unrelated_errors_and_missing_stale_detection_do_not_pass(self):
        with self.assertRaisesRegex(ValueError, "ownership"):
            self.exercise(stale_error="ownership")
        with self.assertRaisesRegex(AssertionError, "not rejected"):
            self.exercise(stale_error=None)

    def test_service_replacement_or_mutating_read_only_check_is_rejected(self):
        for kwargs in ({"changed_service": True}, {"repair_on_check": True}):
            with self.assertRaises(AssertionError):
                self.exercise(**kwargs)

    def test_readiness_retries_are_bounded_and_require_http_result_verification(self):
        value = {
            "status": "PASS",
            "storage_transport": "database",
            "result_artifact_verified": True,
            "checks": {"result_artifact": "PASS"},
        }
        with (
            patch.object(
                smoke,
                "execute",
                side_effect=[
                    subprocess.CalledProcessError(1, ["probe"]),
                    json.dumps(value),
                ],
            ),
            patch.object(smoke.time, "monotonic", side_effect=[0, 1]),
            patch.object(smoke.time, "sleep"),
        ):
            self.assertEqual(smoke.wait_runtime(["kubectl"], RUN_ID), value)
        with (
            patch.object(
                smoke,
                "execute",
                side_effect=subprocess.CalledProcessError(1, ["probe"]),
            ),
            patch.object(smoke.time, "monotonic", side_effect=[0, 121]),
            self.assertRaises(TimeoutError),
        ):
            smoke.wait_runtime(["kubectl"], RUN_ID)
        with (
            patch.object(
                smoke,
                "execute",
                return_value=json.dumps({**value, "result_artifact_verified": False}),
            ),
            self.assertRaises(AssertionError),
        ):
            smoke.wait_runtime(["kubectl"], RUN_ID)


class FreeEvaluationTests(unittest.TestCase):

    def test_only_initial_evaluation_seeds_accounts_and_password_is_not_an_argument(
        self,
    ):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "result.json"
            output.write_text(json.dumps({"status": "COMPLETED", "model_api_calls": 0}))
            for seed in (True, False):
                with patch.object(evaluation, "execute") as execute:
                    evaluation.free_evaluation(
                        output,
                        "private-password",
                        {"PATH": "fixture"},
                        nk=["kubectl"],
                        seed=seed,
                    )
                command = execute.call_args.args[0]
                self.assertEqual("--seed-dev-accounts" in command, seed)
                self.assertNotIn("--rag-replay", command)
                self.assertNotIn("private-password", str(command))
                self.assertEqual(
                    execute.call_args.kwargs["env"]["CORE_ADMIN_PASSWORD"],
                    "private-password",
                )
                self.assertIn("--legacy-contract", command)

    def test_isolated_kubernetes_command_is_required(self):
        with self.assertRaises(TypeError):
            evaluation.free_evaluation(Path("unused"), "password", {})
        for command in (None, []):
            with self.subTest(command=command), self.assertRaises(ValueError):
                evaluation.free_evaluation(Path("unused"), "password", {}, nk=command)

    def test_legacy_fixture_command_serializes_kubectl_path(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "result.json"
            output.write_text(json.dumps({"status": "COMPLETED", "model_api_calls": 0}))
            with patch.object(evaluation, "execute") as execute:
                evaluation.free_evaluation(output, "password", {}, nk=[Path("kubectl"), "-n", "govbiz"])
            env = execute.call_args.kwargs["env"]
            self.assertEqual(env["LLMOPS_ISOLATED_LEGACY_TEST"], "1")
            self.assertEqual(json.loads(env["LLMOPS_LEGACY_FIXTURE_COMMAND"])[:3], ["kubectl", "-n", "govbiz"])

    def test_failed_or_paid_result_is_not_successful_replacement_evaluation(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "result.json"
            for state, calls in (("FAILED", 0), ("COMPLETED", 1)):
                output.write_text(
                    json.dumps({"status": state, "model_api_calls": calls})
                )
                with (
                    patch.object(evaluation, "execute"),
                    self.assertRaises(AssertionError),
                ):
                    evaluation.free_evaluation(output, "password", {}, nk=["kubectl"])


class EvaluationEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.result = {
            "request_id": RUN_ID,
            "status": "COMPLETED",
            "model_api_calls": 0,
            "prefect_flow_run_id": "flow",
            "execution_spec_sha256": "b" * 64,
        }
        self.record = {
            "run": {
                "id": RUN_ID,
                **{
                    key: value
                    for key, value in self.result.items()
                    if key != "request_id"
                },
            },
            "execution_release_sha256": "c" * 64,
        }
        self.flow = {"id": "flow", "state": "COMPLETED", "spec": "b" * 64}
        self.evidence = {
            "evaluation": self.result,
            "kubernetes_database": self.record,
            "request_flow_count": 1,
            "report_sha256": "d" * 64,
        }


    def test_missing_duplicate_unfinished_or_mismatched_flow_is_rejected(self):
        for flows in (
            [],
            [self.flow, self.flow],
            [{**self.flow, "state": "RUNNING"}],
            [{**self.flow, "id": "wrong"}],
            [{**self.flow, "spec": "wrong"}],
        ):
            with (
                patch.object(evaluation, "database_record", return_value=self.record),
                patch.object(
                    evaluation.smoke_ops_sync_recovery,
                    "prefect_runs",
                    return_value=flows,
                ),
                self.assertRaises(AssertionError),
            ):
                evaluation.verify_execution_record(["kubectl"], self.result)

    def test_database_request_status_flow_spec_and_usage_must_match_http_result(self):
        for key, value in (
            ("id", "wrong"),
            ("status", "RUNNING"),
            ("prefect_flow_run_id", "wrong"),
            ("execution_spec_sha256", "wrong"),
            ("model_api_calls", 1),
        ):
            changed = copy.deepcopy(self.record)
            changed["run"][key] = value
            with (
                patch.object(evaluation, "database_record", return_value=changed),
                self.assertRaises(AssertionError),
            ):
                evaluation.verify_execution_record(["kubectl"], self.result)



if __name__ == "__main__":
    unittest.main()
