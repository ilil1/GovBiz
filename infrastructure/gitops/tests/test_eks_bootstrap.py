"""Empty EKS tests. Verify registration without rendering platform charts or contacting a cluster."""

import copy
import json
import os
import sys
import subprocess
import unittest
from pathlib import Path
from threading import Barrier
from unittest.mock import call, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eks/scripts"))
import bootstrap as fresh


class BootstrapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inputs = fresh.template()
        cls.inputs["external"] = dict.fromkeys(fresh.EXTERNAL, "private-fixture")
        cls.inputs["external"]["ADMIN_EMAIL"] = "admin@example.org"
        settings = fresh.gitops.read_settings()
        with (
            patch.object(fresh, "kube", side_effect=AssertionError),
            patch("infrastructure.gitops.scripts.release.evaluation_release.evaluation_units", side_effect=AssertionError("Unexpected local evaluation registration")),
            patch.object(fresh.official, "package", side_effect=AssertionError("CI only")),
            patch.object(Path, "rglob", side_effect=AssertionError("Unexpected chart scan")),
            patch.object(fresh.gitops, "read_settings", return_value=settings),
            patch.object(fresh.subprocess, "Popen", side_effect=AssertionError("Unexpected registration render")),
        ):
            cls.rows = fresh.plan(cls.inputs)

    def test_inventory_refuses_secrets_and_duplicate_resources(self):
        with self.assertRaisesRegex(ValueError, "Secrets"):
            fresh.index_inventory([{"kind": "Secret"}])
        claim = self.rows["claims"][0]
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            fresh.index_inventory([claim, claim])

    def test_fresh_resources_use_new_claims_and_no_restore_sentinels(self):
        claims = {(r["metadata"]["namespace"], r["metadata"]["name"]) for r in self.rows["claims"]}
        self.assertEqual(len(claims), 11)
        self.assertIn((fresh.EVAL, "restored-results"), claims)
        self.assertNotIn((fresh.MSA, "qdrant"), claims)
        self.assertNotIn((fresh.EVAL, "prefect-sqlite"), claims)
        self.assertNotIn("storage", self.rows)
        self.assertNotIn("bucket", self.rows)
        planned = [r for group in ("platform", "gateway", "apps") for r in self.rows[group]
                   if r["kind"] == "Application"]
        self.assertEqual(len(planned), 15)
        self.assertTrue(all("spec" not in row for row in planned))
        raw = subprocess.check_output(["kubectl", "kustomize", str(fresh.ARGO / "applications/eks")])
        apps = [row for row in yaml.safe_load_all(raw) if row["kind"] == "Application"]
        self.assertCountEqual([row["metadata"]["name"] for row in apps],
                              [row["metadata"]["name"] for row in planned])
        self.assertTrue(all(r["spec"]["syncPolicy"]["automated"]["enabled"] for r in apps))
        for row in apps:
            source = row["spec"].get("source", {})
            if row["metadata"]["name"] in fresh.gitops.APPS.values():
                fresh.gitops.check_application(row)
                self.assertEqual(source["targetRevision"], ">=1.0.0 <2.0.0")
            if "helm" in source:
                self.assertNotIn("valuesObject", source["helm"])
                self.assertNotIn("parameters", source["helm"])
                profile = row["metadata"]["name"].removeprefix("govbiz-data-")
                self.assertEqual(source["helm"]["valueFiles"], [f"environments/eks/{profile}/values.yaml"])
                self.assertIn((fresh.MSA, profile), claims)

    def test_data_images_cannot_be_overridden_by_bootstrap_config(self):
        self.assertNotIn("images", fresh.template())
        config = copy.deepcopy(self.inputs)
        config["images"] = {"mc": "other/mc@sha256:" + "f" * 64}
        with self.assertRaisesRegex(ValueError, "bootstrap images"):
            fresh.plan(config)

    def test_secret_values_stay_out_of_releases_and_shared_connections_match(self):
        secrets = {r["metadata"]["name"]: r["stringData"] for r in self.rows["secrets"]}
        public = json.dumps({k: v for k, v in self.rows.items() if k != "secrets"})
        self.assertNotIn("private-fixture", public)
        self.assertNotIn(secrets["core-runtime"]["RABBITMQ_PASSWORD"], public)
        self.assertEqual(secrets["core-runtime"]["RABBITMQ_PASSWORD"], secrets["rabbitmq-runtime"]["RABBITMQ_PASSWORD"])
        for name in ("catalog", "core", "ops"):
            key = "DB_PASSWORD" if name == "ops" else "SPRING_DATASOURCE_PASSWORD"
            self.assertEqual(secrets[name + "-runtime"][key], secrets[name + "-mysql-runtime"]["MYSQL_PASSWORD"])
        for name in ("ai-runtime", "core-runtime", "ops-langfuse", "llmops-runner"):
            self.assertEqual(secrets[name]["LANGFUSE_SECRET_KEY"], secrets["langfuse-runtime"]["LANGFUSE_SECRET_KEY"])

    def test_initialization_is_create_only_and_stops_on_an_unmanaged_object(self):
        for row in ({"kind": "Namespace", "metadata": {"name": "govbiz-gitops"}}, self.rows["secrets"][0]):
            with patch.object(fresh, "kube", return_value="uid:other") as kube:
                with self.assertRaisesRegex(ValueError, "Unmanaged"):
                    fresh.create_once(row, "our-id")
                self.assertEqual(kube.call_count, 1)
            with patch.object(fresh, "kube", return_value="uid:our-id") as kube:
                fresh.create_once(row, "our-id")
                self.assertEqual(kube.call_count, 1)
            with patch.object(fresh, "kube", return_value="") as kube:
                fresh.create_once(copy.deepcopy(row), "our-id")
                self.assertIn("create", kube.call_args.args)
                self.assertNotIn("private-fixture", str(kube.call_args.args))

    @staticmethod
    def created(row):
        live = copy.deepcopy(row)
        live["metadata"].update(uid="uid-" + row["metadata"]["name"], resourceVersion="123",
                                managedFields=[{"manager": "govbiz-bootstrap-ours", "operation": "Update",
                                                "fieldsV1": {"f:spec": {}}}])
        return live

    def test_direct_git_registration_uses_declared_hpa_and_only_patches_ownership(self):
        def merge(obj, changes):
            for key, value in changes.items():
                if value is None:
                    obj.pop(key, None)
                elif isinstance(value, dict):
                    merge(obj.setdefault(key, {}), value)
                else:
                    obj[key] = value

        def kube(*args):
            self.assertEqual(args[:2], ("-n", "govbiz-gitops"))
            action, target = args[2:4]
            if action == "get":
                self.assertIn("--show-managed-fields", args)
                return json.dumps(live[target]) if target in live else ""
            if action == "create":
                self.assertEqual(target, "-k")
                self.assertEqual(Path(args[4]), fresh.ARGO / "applications/eks" / folder)
                self.assertEqual(args[5:], ("--field-manager=govbiz-bootstrap-ours",))
                raw = subprocess.check_output(["kubectl", "kustomize", args[4]])
                for row in yaml.safe_load_all(raw):
                    key = row["kind"].lower() + "/" + row["metadata"]["name"]
                    self.assertNotIn(key, live)
                    if row["kind"] == "Application":
                        self.assertIn("appproject/" + row["spec"]["project"], live)
                        self.assertIs(row["spec"]["syncPolicy"]["automated"]["enabled"], True)
                    live[key] = self.created(row)
                return ""
            self.assertEqual(action, "patch")
            update = json.loads(args[-1])
            obj = live[target]
            for field in ("uid", "resourceVersion"):
                self.assertEqual(update["metadata"][field], obj["metadata"][field])
            self.assertNotIn("spec", update)
            merge(obj, update)

        stages = {**self.rows, **{n: fresh.registration_names([app]) for n, app in fresh.gitops.APPS.items()}, "foundation": fresh.registration_names([fresh.FOUNDATION_APP]),
                  "mysql-backup": fresh.registration_names(["govbiz-mysql-backup"]),
                  "release-rbac": fresh.registration_names(["govbiz-eks-release"]), "autoscaler": fresh.registration_names(["govbiz-cluster-autoscaler"])}
        for stage, folder in (("platform", "platform"), ("gateway", "gateway"), *((n, "services/" + n) for n in fresh.gitops.ORDER),
                              ("foundation", "foundation"), ("release-rbac", "release-rbac"), ("mysql-backup", "mysql-backup"),
                              ("autoscaler", "platform/cluster-autoscaler")):
            live = {}
            with patch.object(fresh, "kube", side_effect=kube), patch.object(
                fresh.tempfile, "TemporaryDirectory", side_effect=AssertionError("Unexpected temporary overlay")
            ):
                fresh.create_registrations(stage, stages[stage], "ours")
            for row in live.values():
                meta = row["metadata"]
                self.assertEqual(meta.pop("labels"), {"govbiz.io/bootstrap": "ours"})
                for key in ("uid", "resourceVersion", "managedFields"):
                    meta.pop(key)
            self.assertCountEqual(
                [{"kind": row["kind"], "metadata": row["metadata"]} for row in live.values()],
                stages[stage],
            )

    def test_registered_objects_skipped_and_conflicts_stop_entire_stage(self):
        rows = self.rows["apps"][:2]
        for owner, manager in (("other", "ours"), (None, "other"), (None, None)):
            live = self.created(rows[1])
            meta = live["metadata"]
            if owner:
                meta["labels"] = {"govbiz.io/bootstrap": owner}
            if manager != "ours":
                meta["managedFields"] = [] if not manager else [
                    {"manager": "govbiz-bootstrap-other", "operation": "Update", "fieldsV1": {"f:spec": {}}}]
            with patch.object(fresh, "kube", side_effect=["", json.dumps(live)]) as kube:
                with self.assertRaisesRegex(ValueError, "Unmanaged"):
                    fresh.create_registrations("ops-service", rows, "ours")
                self.assertTrue(all("get" in call.args for call in kube.call_args_list))
        owned = json.dumps({"metadata": {"labels": {"govbiz.io/bootstrap": "ours"}}})
        with patch.object(fresh, "kube", return_value=owned) as kube:
            fresh.create_registrations("ops-service", rows, "ours")
            self.assertTrue(all("get" in call.args for call in kube.call_args_list))

    def test_partial_retry_finishes_own_create_and_never_updates_a_racing_object(self):
        rows = self.rows["apps"][:2]
        project = self.created(rows[0])
        failure = subprocess.CalledProcessError(1, "kubectl")
        with patch.object(fresh, "kube", side_effect=["", "", failure]):
            with self.assertRaises(subprocess.CalledProcessError):
                fresh.create_registrations("ops-service", rows, "ours")
        path = str(fresh.ARGO / "applications/eks/services/ops-service")
        rendered = subprocess.check_output(["kubectl", "kustomize", path], text=True)
        with patch.object(fresh, "kube", side_effect=[json.dumps(project), "", rendered, "", "", failure]) as kube:
            with self.assertRaises(subprocess.CalledProcessError):
                fresh.create_registrations("ops-service", rows, "ours")
            calls = kube.call_args_list
            self.assertEqual(calls[2].args, ("kustomize", path))
            self.assertIn("appproject/govbiz-ops", calls[3].args)
            self.assertIn("patch", calls[3].args)
            self.assertEqual(calls[-1].args[-3:], ("create", "-f", "-"))
            doc = json.loads(calls[-1].kwargs["data"])
            self.assertEqual(doc["metadata"]["labels"], {"govbiz.io/bootstrap": "ours"})
            self.assertEqual(doc["spec"], list(yaml.safe_load_all(rendered))[1]["spec"])

    def test_resume_label_patch_stops_on_uid_conflict(self):
        rows = self.rows["apps"][:2]
        current = self.created(rows[1])
        existing = json.dumps({"metadata": {"labels": {"govbiz.io/bootstrap": "ours"}}})
        with patch.object(fresh, "kube", side_effect=[
            existing, json.dumps(current), subprocess.CalledProcessError(1, "kubectl")
        ]) as kube:
            with self.assertRaises(subprocess.CalledProcessError):
                fresh.create_registrations("ops-service", rows, "ours")
            update = json.loads(kube.call_args.args[-1])
            self.assertEqual(update["metadata"]["uid"], "uid-govbiz-ops")
            self.assertEqual(update["metadata"]["resourceVersion"], "123")
            self.assertNotIn("spec", update)
            self.assertEqual(kube.call_count, 3)

    def test_first_release_requires_current_run_source_account_and_highest_tag(self):
        from test_eks_release import receipt
        record = receipt()
        sha = record["sourceSha"]
        record["tag"] = "govbiz-eks/v1.123.1"
        record["selection"] = {"deploy": list(fresh.gitops.ORDER)}
        rev = "b" * 40
        refs = rev + " refs/tags/" + record["tag"] + "\n" + "d" * 40 + " refs/tags/govbiz-eks/v1.99.1"
        for case in ("success", "source", "account", "superseded", "failed", "tag"):
            run = {"head_sha": sha, "status": "completed" if case == "failed" else "in_progress", "run_attempt": 1}
            data = dict(record)
            if case == "source":
                data["sourceSha"] = "c" * 40
            if case == "tag":
                data["tag"] = "govbiz-eks/v1.99.1"
            last = refs + ("\n" + rev + " refs/tags/govbiz-eks/v1.124.1" if case == "superseded" else "")
            replies = [json.dumps({"workflow_run_id": 123}), json.dumps(run), refs, "", rev, json.dumps(data), last,
                       "\n".join(rev + " refs/tags/" + n + "/v1.123.1" for n in fresh.gitops.APPS.values())]
            with self.subTest(case=case), patch.object(fresh, "command", side_effect=replies) as command, patch.object(fresh, "check_source"):
                run_id = fresh.start_bootstrap()
                if case == "success":
                    self.assertEqual(fresh.first_release(sha, record["account"], run_id), rev)
                else:
                    with self.assertRaises(ValueError):
                        fresh.first_release(sha, "999999999999" if case == "account" else record["account"], run_id)
                self.assertIn("inputs[target]=bootstrap", command.call_args_list[0].args)

    def test_ready_requires_exact_gitops_revision(self):
        status = {"status": {"sync": {"status": "Synced", "revision": "old"}, "health": {"status": "Healthy"},
                             "operationState": {"phase": "Succeeded"}}}
        with patch.object(fresh, "kube", return_value=json.dumps(status)):
            self.assertFalse(fresh.ready(self.rows["apps"], "new"))
            self.assertTrue(fresh.ready(self.rows["apps"], "old"))

    def test_gateway_waits_for_argo_retries_and_rejects_terminal_failure(self):
        for phase in (None, "Running", "Succeeded", "Failed", "Error"):
            status = {"operationState": {"phase": phase}, "sync": {"status": "Synced"},
                      "health": {"status": "Healthy"}}
            with self.subTest(phase=phase), patch.object(fresh, "kube", return_value=json.dumps({"status": status})):
                if phase in ("Failed", "Error"):
                    with self.assertRaisesRegex(ValueError, "Argo CD sync failed for govbiz-api-gateway"):
                        fresh.ready(self.rows["gateway"])
                else:
                    self.assertEqual(fresh.ready(self.rows["gateway"]), phase == "Succeeded")

    def test_platform_waits_for_retry_even_when_previous_health_is_green(self):
        rows = self.rows["platform"] + fresh.registration_names(["govbiz-cluster-autoscaler"])
        for phase, active in (("Failed", True), ("Running", False), ("Succeeded", False)):
            app = {"status": {"operationState": {"phase": phase}, "sync": {"status": "Synced"},
                              "health": {"status": "Healthy"}}}
            if active:
                app["operation"] = {"sync": {"revision": "new"}}
            with patch.object(fresh, "kube", return_value=json.dumps(app)):
                for row in rows:
                    if row["kind"] == "Application":
                        self.assertEqual(fresh.ready([row]), phase == "Succeeded", row["metadata"]["name"])

    def test_failed_bucket_sync_stops_platform_readiness(self):
        status = {"status": {"operationState": {"phase": "Failed"},
                             "sync": {"status": "Synced"}, "health": {"status": "Healthy"}}}
        app = next(r for r in self.rows["platform"] if r["kind"] == "Application"
                   and r["metadata"]["name"] == fresh.OBS)
        with patch.object(fresh, "kube", return_value=json.dumps(status)), self.assertRaisesRegex(
            ValueError, "Argo CD sync failed"
        ):
            fresh.ready([app])

    def test_install_stages_are_ordered_and_failed_platform_blocks_workloads(self):
        for fail in (False, True):
            with (
                patch.object(fresh, "create_once"), patch.object(fresh, "sync_foundation"), patch.object(fresh, "sync_release_rbac") as rbac,
                patch.object(fresh, "install_rollouts", side_effect=lambda *_: rbac.assert_called_once_with("id", "sha")) as rollouts,
                patch.object(fresh, "create_registrations") as create,
                patch.object(fresh, "registration_state", return_value=None),
                patch.object(fresh, "start_bootstrap", side_effect=lambda: rollouts.assert_called_once_with("id", "sha") or 123) as start,
                patch.object(fresh, "wait_for_initial_publication", side_effect=lambda *_: self.assertEqual(create.call_count, 0)) as platform,
                patch.object(fresh, "first_release", side_effect=lambda *_: self.assertEqual(create.call_count, 2) or "rev") as first,
                patch.object(fresh, "install_prometheus") as prometheus,
                patch.object(fresh, "kube", return_value=""),
                patch.object(fresh, "check_source"),
                patch.object(fresh, "dispatch") as dispatch,
                patch.object(fresh, "ready", return_value=True),
                patch.object(fresh.time, "sleep") as sleep,
            ):
                if fail:
                    with patch.object(fresh, "wait_for", side_effect=TimeoutError), self.assertRaises(TimeoutError):
                        fresh.install(self.rows, "id", "sha", "account")
                    prometheus.assert_not_called()
                    dispatch.assert_not_called()
                else:
                    with patch.object(fresh, "wait_for", wraps=fresh.wait_for) as wait:
                        fresh.install(self.rows, "id", "sha", "account")
                    prometheus.assert_called_once_with("id", "sha")
                    self.assertGreater(wait.call_args_list[0].kwargs["timeout"], 6 * 300 + 750)
                    sleep.assert_not_called()
                    first.assert_called_once_with("sha", "account", 123)
                    dispatch.assert_not_called()
                rollouts.assert_called_once_with("id", "sha")
                start.assert_called_once_with()
                platform.assert_called_once_with("sha", 123)
                stages = ["platform", "gateway"] if fail else ["platform", "gateway", *fresh.gitops.ORDER]
                actual = [item.args for item in create.call_args_list]
                self.assertCountEqual(actual, [
                    (stage, fresh.registration_names([fresh.gitops.APPS[stage]]) if stage in fresh.gitops.APPS
                     else self.rows[stage], "id") for stage in stages])
                if not fail:
                    self.assertCountEqual([item[0] for item in actual[:2]], ["platform", "gateway"])
                    self.assertEqual(actual[-1][0], fresh.gitops.RUNNER)

    def test_platform_and_gateway_overlap_and_require_ten_healthy_in_one_poll(self):
        registrations = Barrier(2, timeout=5)
        checks = Barrier(10, timeout=5)
        polls = {r["metadata"]["name"]: 0 for stage in ("platform", "gateway")
                 for r in self.rows[stage] if r["kind"] == "Application"}
        self.assertEqual(len(polls), 10)

        def create(stage, rows, installation):
            self.assertEqual(rows, self.rows[stage])
            registrations.wait()

        def ready(rows):
            name = rows[0]["metadata"]["name"]
            checks.wait()
            polls[name] += 1
            return (name, polls[name]) not in {("govbiz-data-redis", 1), ("govbiz-api-gateway", 2),
                                                ("govbiz-observability", 4)}

        release_polls = []

        def release(*args):
            release_polls.append(set(polls.values()))
            return "rev"

        with (patch.object(fresh, "check_source"), patch.object(fresh, "registration_state", return_value=None),
              patch.object(fresh, "create_registrations", side_effect=create),
              patch.object(fresh, "ready", side_effect=ready), patch.object(fresh.time, "sleep"),
              patch.object(fresh, "first_release", side_effect=release)):
            self.assertEqual(fresh.register_platform(self.rows, "ours", "sha", "account", 123), "rev")
        self.assertEqual(release_polls, [{3}, {5}])
        self.assertEqual(set(polls.values()), {6})

    def test_failed_platform_or_gateway_stops_before_service_tags(self):
        for failed in ("govbiz-api-gateway", "govbiz-data-redis"):
            def kube(*args):
                phase = "Failed" if args[4] == failed else "Succeeded"
                return json.dumps({"status": {"operationState": {"phase": phase}, "health": {"status": "Healthy"},
                                              "sync": {"status": "Synced"}}})

            with (self.subTest(failed=failed), patch.object(fresh, "check_source"),
                  patch.object(fresh, "registration_state", return_value=None),
                  patch.object(fresh, "create_registrations"), patch.object(fresh, "kube", side_effect=kube),
                  patch.object(fresh, "first_release") as first, self.assertRaisesRegex(ValueError, failed)):
                fresh.register_platform(self.rows, "ours", "sha", "account", 123)
            first.assert_not_called()

    def test_platform_owner_conflict_prevents_both_creates(self):
        for conflict in ("govbiz-api-gateway", "govbiz-data-redis"):
            def owner(row, installation):
                if row["metadata"]["name"] == conflict:
                    raise ValueError("foreign owner")

            with (self.subTest(conflict=conflict), patch.object(fresh, "registration_state", side_effect=owner),
                  patch.object(fresh, "create_registrations") as create, self.assertRaisesRegex(ValueError, "foreign")):
                fresh.register_platform(self.rows, "ours", "sha", "account", None)
            create.assert_not_called()

    def test_gateway_deadline_and_late_platform_readiness(self):
        for delayed in ("govbiz-api-gateway", "govbiz-observability"):
            now = [0]

            def ready(rows):
                return rows[0]["metadata"]["name"] != delayed or now[0] > 1800

            with (self.subTest(delayed=delayed), patch.object(fresh, "check_source"),
                  patch.object(fresh, "registration_state", return_value="registered"),
                  patch.object(fresh, "create_registrations"), patch.object(fresh, "ready", side_effect=ready),
                  patch.object(fresh.time, "monotonic", side_effect=lambda: now[0]),
                  patch.object(fresh.time, "sleep", side_effect=lambda _: now.__setitem__(0, now[0] + 900))):
                if delayed == "govbiz-api-gateway":
                    with self.assertRaisesRegex(TimeoutError, "gateway"):
                        fresh.register_platform(self.rows, "ours", "sha", "account", None)
                    self.assertEqual(now[0], 1800)
                else:
                    fresh.register_platform(self.rows, "ours", "sha", "account", None)
                    self.assertEqual(now[0], 2700)

    def test_gateway_partial_registration_reuses_owned_platform(self):
        def state(row, installation):
            if row["metadata"]["name"] == "govbiz-api-gateway" and row["kind"] == "Application":
                return None
            return "registered"

        with (patch.object(fresh, "registration_state", side_effect=state), patch.object(fresh, "check_source"),
              patch.object(fresh, "create_once") as create, patch.object(fresh, "ready", return_value=True),
              patch.object(fresh, "kube", side_effect=lambda *args: subprocess.check_output(["kubectl", *args]))):
            fresh.register_platform(self.rows, "ours", "sha", "account", None)
        create.assert_called_once()
        self.assertEqual(create.call_args.args[0]["kind"], "Application")
        self.assertEqual(create.call_args.args[0]["metadata"]["name"], "govbiz-api-gateway")

    def test_parallel_registration_waits_for_all_four_in_the_same_poll(self):
        services = {"ops-service", "catalog-service", "ai-service", "core-service"}
        barrier = Barrier(4, timeout=5)
        polls = {fresh.gitops.APPS[service]: 0 for service in services}

        def register(service, rows, installation):
            if service in services:
                barrier.wait()
            else:
                self.assertEqual(service, fresh.gitops.RUNNER)
                self.assertEqual(set(polls.values()), {3})

        def ready(rows, revision):
            self.assertEqual(revision, "revision")
            name = rows[1]["metadata"]["name"]
            if name == "govbiz-evaluation-runner":
                return True
            polls[name] += 1
            return (name, polls[name]) not in {("govbiz-core", 1), ("govbiz-ops", 2)}

        with (patch.object(fresh, "create_registrations", side_effect=register),
              patch.object(fresh, "ready", side_effect=ready), patch.object(fresh.time, "sleep") as sleep):
            fresh.register_services("ours", "revision")
        self.assertEqual(sleep.call_count, 2)

    def test_runner_blocked_on_registration_failure_sync_failure_or_timeout(self):
        for failure in ("register", "sync", "timeout"):
            def register(service, rows, installation):
                if failure == "register" and service == "ai-service":
                    raise ValueError("conflict")

            def ready(rows, revision):
                if failure == "sync":
                    raise ValueError("sync failed")
                return False

            with (self.subTest(failure=failure), patch.object(fresh, "create_registrations", side_effect=register) as create,
                  patch.object(fresh, "ready", side_effect=ready),
                  patch.object(fresh.time, "monotonic", side_effect=[0, 1, 7201]),
                  patch.object(fresh.time, "sleep"),
                  self.assertRaises(TimeoutError if failure == "timeout" else ValueError)):
                fresh.register_services("ours", "revision")
            self.assertNotIn(fresh.gitops.RUNNER, [c.args[0] for c in create.call_args_list])

    def test_foreign_runner_stops_install_before_release_or_service_registration(self):
        targets = [r["kind"].lower() + "/" + r["metadata"]["name"] for r in self.rows["apps"]]
        checked = []

        def kube(*args, **kwargs):
            if args[:3] == ("-n", "govbiz-gitops", "get"):
                checked.append(args[3])
                if args[3] == "application/govbiz-evaluation-runner":
                    return json.dumps({"metadata": {"labels": {"govbiz.io/bootstrap": "other"}}})
            return ""

        with (patch.object(fresh, "kube", side_effect=kube), patch.object(fresh, "create_once"),
              patch.object(fresh, "sync_foundation"), patch.object(fresh, "sync_release_rbac"),
              patch.object(fresh, "check_source"), patch.object(fresh, "start_bootstrap") as start,
              patch.object(fresh, "dispatch") as dispatch, patch.object(fresh, "create_registrations") as create,
              self.assertRaisesRegex(ValueError, "Unmanaged resource already exists: application/govbiz-evaluation-runner")):
            fresh.install(self.rows, "ours", "sha", "account")
        self.assertEqual(checked, targets)
        start.assert_not_called()
        dispatch.assert_not_called()
        create.assert_not_called()

    def test_retry_with_existing_application_never_requests_initial_release(self):
        with (
            patch.object(fresh, "create_once"), patch.object(fresh, "sync_foundation"), patch.object(fresh, "sync_release_rbac") as rbac,
            patch.object(fresh, "install_rollouts"),
            patch.object(fresh, "create_registrations"),
            patch.object(fresh, "install_prometheus") as prometheus,
            # Catalog can be the only application created before interruption.
            patch.object(fresh, "registration_state", side_effect=lambda row, _: (
                "registered" if row["metadata"]["name"] == "govbiz-catalog" else None)),
            patch.object(fresh, "start_bootstrap", side_effect=AssertionError),
            patch.object(fresh, "wait_for_initial_publication") as platform,
            patch.object(fresh, "first_release", side_effect=AssertionError),
            patch.object(fresh, "kube", return_value=""),
            patch.object(fresh, "check_source"),
            patch.object(fresh, "dispatch") as dispatch,
            patch.object(fresh, "ready", return_value=True),
        ):
            fresh.install(self.rows, "id", "sha", "account")
            prometheus.assert_called_once_with("id", "sha")
            platform.assert_called_once_with("sha", None)
            self.assertEqual(dispatch.call_args_list, [call("platform")])

    def test_first_release_failure_leaves_services_unregistered(self):
        with (
            patch.object(fresh, "create_once"), patch.object(fresh, "sync_foundation"), patch.object(fresh, "sync_release_rbac") as rbac,
            patch.object(fresh, "install_rollouts"),
            patch.object(fresh, "create_registrations") as create,
            patch.object(fresh, "registration_state", side_effect=lambda row, _: "registered" if row["kind"] == "AppProject" else None),
            patch.object(fresh, "start_bootstrap", return_value=123),
            patch.object(fresh, "wait_for_initial_publication"),
            patch.object(fresh, "first_release", side_effect=ValueError("wrong release")),
            patch.object(fresh, "kube"),
            patch.object(fresh, "check_source"),
            patch.object(fresh, "ready", return_value=True),
            self.assertRaisesRegex(ValueError, "wrong release"),
        ):
            fresh.install(self.rows, "id", "sha", "account")
        self.assertCountEqual([call.args[0] for call in create.call_args_list], ["platform", "gateway"])

    def test_provision_prepares_cluster_before_dispatch(self):
        sha = "a" * 40
        account = "123456789012"

        def command(*args):
            self.assertNotEqual(args[0], "helm")
            return {
                ("git", "remote"): fresh.REPO,
                ("git", "status"): "",
                ("git", "rev-parse"): sha,
                ("gh", "variable"): "true",
            }.get(args[:2], "ok")

        with (
            patch.dict(os.environ),
            patch.object(fresh, "command", side_effect=command),
            patch.object(fresh.gitops.release, "aws", return_value={"Account": account}),
            patch.object(fresh, "check_source") as ci,
            patch.object(fresh, "plan", return_value=self.rows) as plan,
            patch.object(fresh, "dispatch") as workflow,
            patch.object(fresh, "start_bootstrap") as start,
            patch.object(fresh, "check_argocd", side_effect=[TimeoutError, None, None]) as argo,
            patch.object(fresh, "core_installed", side_effect=[False, True]),
            patch.object(fresh, "check_reliability_prerequisites") as prerequisites,
            patch.object(fresh, "install_rollouts") as rollouts,
            patch.object(fresh, "install_prometheus") as prometheus, patch.object(fresh, "sync_archive") as backup,
            patch.object(fresh, "install_autoscaler") as autoscaler, patch.object(fresh, "install_grafana") as grafana,
            patch.object(fresh, "sync_foundation"), patch.object(fresh, "sync_release_rbac") as rbac,
            patch.object(fresh, "install") as install,
        ):
            with self.assertRaises(TimeoutError):
                fresh.provision(self.inputs, account)
            install.assert_not_called()
            rbac.assert_not_called()
            fresh.provision(self.inputs, account)
            grafana.assert_called_once()
            prometheus.side_effect = lambda *_: self.assertEqual(grafana.call_count, 2)
            fresh.provision(self.inputs, account)
        self.assertEqual(argo.call_args_list, [call(install.call_args.args[1])] * 3)
        self.assertEqual(prerequisites.call_args_list, [call(account)] * 2)
        rollouts.assert_called_once_with(install.call_args.args[1], sha)
        self.assertEqual(backup.call_args_list, [call(install.call_args.args[1], sha)] * 2)
        prometheus.assert_called_once_with(install.call_args.args[1], sha)
        self.assertEqual(grafana.call_args_list, [call(install.call_args.args[1], sha)] * 2)
        self.assertEqual(plan.call_args_list, [call(self.inputs)] * 3)
        self.assertEqual(autoscaler.call_args_list, [call(install.call_args.args[1], sha, account)] * 2)
        workflow.assert_not_called()
        start.assert_not_called()
        self.assertEqual(ci.call_args_list, [call(sha)] * 3)
        install.assert_called_once_with(self.rows, install.call_args.args[1], sha, account)
        rbac.assert_called_once_with(install.call_args.args[1], sha)

    def test_existing_monitoring_app_requires_explicit_namespace_switch(self):
        for name in ("govbiz-grafana", "govbiz-prometheus"):
            _, row = fresh.registration_names([name])
            app = {"metadata": {"labels": {"govbiz.io/bootstrap": "ours"}},
                   "spec": {"destination": {"namespace": fresh.MSA}}}
            with patch.object(fresh, "kube", return_value=json.dumps(app)), self.assertRaisesRegex(
                    ValueError, "govbiz-observability"):
                fresh.registration_state(row, "ours")
            app["spec"]["destination"]["namespace"] = fresh.OBS
            with patch.object(fresh, "kube", return_value=json.dumps(app)):
                self.assertEqual(fresh.registration_state(row, "ours"), "registered")

    def test_grafana_requires_owned_resources_and_both_revisions(self):
        rows = fresh.registration_names(["govbiz-grafana"])
        with patch.object(fresh, "registration_state", return_value=None), patch.object(
            fresh, "kube", return_value="deployment/govbiz-grafana"
        ), self.assertRaisesRegex(ValueError, "Unmanaged Grafana"):
            fresh.install_grafana("ours", "sha")
        with (
            patch.object(fresh, "registration_state", return_value=None),
            patch.object(fresh, "kube", return_value=""),
            patch.object(fresh, "check_source"),
            patch.object(fresh, "publish_eks_source", return_value="published"),
            patch.object(fresh, "create_once") as create,
            patch.object(fresh, "create_registrations") as register,
            patch.object(fresh, "wait_for", side_effect=lambda check, _: self.assertTrue(check())),
            patch.object(fresh, "ready", return_value=True) as ready,
        ):
            fresh.install_grafana("ours", "sha")
            register.assert_called_once_with("grafana", rows, "ours")
            self.assertEqual(create.call_args.args[0]["metadata"]["name"], "govbiz-grafana-admin")
            self.assertEqual(create.call_args.args[0]["metadata"]["namespace"], fresh.OBS)
            versions = ready.call_args.args[1]
            self.assertEqual(versions[1], "published")
        for revisions in (versions, [versions[0], "old"], ["old", versions[1]]):
            status = {"operationState": {"phase": "Succeeded"}, "health": {"status": "Healthy"},
                      "sync": {"status": "Synced", "revisions": revisions}}
            with patch.object(fresh, "kube", return_value=json.dumps({"status": status})):
                self.assertEqual(fresh.ready(rows, versions), revisions == versions)

    def test_failed_or_skipped_platform_job_blocks_even_matching_tags(self):
        for conclusion in ("failure", "cancelled", "skipped"):
            job = {"name": "platform-publish", "status": "completed", "conclusion": conclusion}
            with (
                patch.object(fresh, "check_bootstrap_run", return_value="run"),
                patch.object(fresh, "command", return_value=json.dumps({"jobs": [job]})),
                patch.object(fresh, "verify_profiles") as baseline,
                self.assertRaisesRegex(ValueError, "Platform publication failed"),
            ):
                fresh.wait_for_initial_publication("sha", 123)
            baseline.assert_not_called()

    def test_wait_only_for_platform_job_and_verify_published_references(self):
        sha = "a" * 40
        run = json.dumps({"head_sha": sha, "status": "in_progress", "run_attempt": 1})
        pending = {"name": "bootstrap-backend", "status": "in_progress"}
        done = {"name": "platform-publish", "status": "completed", "conclusion": "success"}
        replies = [run, json.dumps({"jobs": [pending]}), run, json.dumps({"jobs": [pending, done]}), ""]
        with (
            patch.object(fresh, "command", side_effect=replies) as command,
            patch.object(fresh.time, "sleep"),
            patch.object(fresh, "verify_profiles") as baseline,
            patch.object(fresh, "check_source") as ci,
        ):
            fresh.wait_for_initial_publication(sha, 123)
        self.assertTrue(command.call_args_list[1].args[-1].endswith("/runs/123/jobs"))
        expected = {}
        self.assertEqual(set(fresh.OFFICIAL_APPS), set(fresh.official.CHARTS))
        for profile, name in fresh.OFFICIAL_APPS.items():
            path = fresh.ARGO / "applications/eks/platform" / profile / f"{name}.yaml"
            expected[profile] = yaml.safe_load(path.read_text())["spec"]["sources"][1]["targetRevision"]
        baseline.assert_called_once_with(fresh.ROOT, sha, "eks", {*fresh.DATA_CHARTS, *expected, "api-gateway"}, expected)
        ci.assert_called_once_with(sha)

    def test_no_infrastructure_changes_before_ci(self):
        with (
            patch.object(fresh.gitops.release.gate, "api", return_value={"object": {"sha": "a" * 40}}),
            patch.object(fresh.gitops.release.gate, "ci_blocked_reason", return_value="pending"),
            self.assertRaisesRegex(ValueError, "required CI"),
        ):
            fresh.check_source("a" * 40)

    def test_reject_incomplete_inputs_before_contacting_a_cluster(self):
        with self.assertRaisesRegex(ValueError, "Fill all external inputs"):
            fresh.plan(fresh.template())


class AutoscalerBootstrapTests(unittest.TestCase):
    account = "123456789012"

    def test_aws_prerequisites_are_read_only_and_pool_specific(self):
        def aws(service, action, *args):
            self.assertEqual(args[-2:], ("--region", "ap-southeast-2"))
            if action == "list-addons":
                return {"addons": [] if case == "agent" else ["eks-pod-identity-agent"]}
            if action == "describe-addon":
                return {"addon": {"status": "ACTIVE"}}
            if action == "list-pod-identity-associations":
                return {"associations": [] if case == "identity" else [{"associationId": "id"}]}
            if action == "describe-pod-identity-association":
                return {"association": {"namespace": "kube-system", "serviceAccount": "cluster-autoscaler",
                                        "roleArn": f"arn:aws:iam::{self.account}:role/autoscaler"}}
            if action == "list-nodegroups":
                return {"nodegroups": ["application", "observability"]}
            pool = args[-3]
            if action == "describe-nodegroup":
                maximum = 2 if pool == "application" and case != "size" else 1
                return {"nodegroup": {"status": "ACTIVE", "scalingConfig": {"minSize": 1, "maxSize": maximum},
                                      "resources": {"autoScalingGroups": [{"name": pool}]}}}
            self.assertEqual(action, "describe-auto-scaling-groups")
            tags = []
            if (pool == "application" and case != "tags") or case == "unsafe":
                tags = [{"Key": key, "Value": value} for key, value in [
                    ("k8s.io/cluster-autoscaler/enabled", "true"),
                    ("k8s.io/cluster-autoscaler/govbiz-eks", "owned"), ("govbiz.io/workload-pool", "application")]]
            return {"AutoScalingGroups": [{"AutoScalingGroupName": pool, "Tags": tags}]}

        with patch.object(fresh.gitops.release, "aws", side_effect=aws):
            for case in ("agent", "identity", "size", "tags"):
                with self.subTest(case=case):
                    self.assertTrue(fresh.autoscaler_pending(self.account))
            case = "unsafe"
            with self.assertRaisesRegex(ValueError, "observability"):
                fresh.autoscaler_pending(self.account)
            case = "ready"
            self.assertIsNone(fresh.autoscaler_pending(self.account))

    def test_defer_retry_and_completed_registration(self):
        with (
            patch.object(fresh, "kube", side_effect=["{}", "{}"]),
            patch.object(fresh, "registration_state", side_effect=[None, None, "registered", None,
                                                                   "registered", "registered"]),
            patch.object(fresh, "autoscaler_pending", side_effect=["missing tags", None]) as aws,
            patch.object(fresh, "command") as command,
            patch.object(fresh, "check_source") as ci,
            patch.object(fresh, "verify_profiles") as verify,
            patch.object(fresh, "check_autoscaler_conflicts") as conflicts,
            patch.object(fresh, "check_autoscaler_probe") as probe,
            patch.object(fresh, "create_registrations") as register,
            patch.object(fresh, "ready", return_value=True),
        ):
            fresh.install_autoscaler("ours", "sha", self.account)
            command.assert_not_called()
            conflicts.assert_not_called()
            register.assert_not_called()
            fresh.install_autoscaler("ours", "sha", self.account)
            fresh.install_autoscaler("ours", "sha", self.account)
            self.assertEqual(aws.call_count, 2)
            verify.assert_called_once()
            self.assertEqual(ci.call_count, 2)
            conflicts.assert_called_once_with()
            self.assertEqual(probe.call_args_list, [call({})] * 2)
            register.assert_called_once_with("autoscaler", fresh.registration_names(["govbiz-cluster-autoscaler"]), "ours")

    def test_existing_core_requires_owned_resources_and_healthy_apps(self):
        with (
            patch.object(fresh, "needs_creation", return_value=False) as missing,
            patch.object(fresh, "registration_state", return_value="registered") as state,
            patch.object(fresh, "ready", return_value=True) as ready,
        ):
            stages = dict.fromkeys(("platform", "apps", "gateway", "claims", "secrets"), [{}])
            self.assertTrue(fresh.core_installed(stages, "ours"))
            ready.return_value = False
            self.assertFalse(fresh.core_installed(stages, "ours"))
            state.side_effect = ValueError("Unmanaged")
            with self.assertRaisesRegex(ValueError, "Unmanaged"):
                fresh.core_installed(stages, "ours")
            missing.return_value = True
            self.assertFalse(fresh.core_installed(stages, "ours"))

    def test_foreign_registration_stops_before_aws_or_writes(self):
        for replies in (['{"metadata": {}}'], ["", '{"metadata": {}}']):
            with (patch.object(fresh, "kube", side_effect=replies) as kube,
                  patch.object(fresh, "autoscaler_pending", side_effect=AssertionError),
                  patch.object(fresh, "create_registrations", side_effect=AssertionError),
                  self.assertRaisesRegex(ValueError, "Unmanaged resource")):
                fresh.install_autoscaler("ours", "sha", self.account)
            for query in kube.call_args_list:
                self.assertIn("get", query.args)

    def test_aws_query_errors_and_unpublished_inputs_block_creation(self):
        with (
            patch.object(fresh, "kube", return_value=""),
            patch.object(fresh, "command"),
            patch.object(fresh, "autoscaler_pending", side_effect=[subprocess.CalledProcessError(1, "aws"), None]),
            patch.object(fresh, "verify_profiles", side_effect=ValueError("unpublished branch")) as verify,
            patch.object(fresh, "check_autoscaler_conflicts", side_effect=AssertionError),
            patch.object(fresh, "create_registrations", side_effect=AssertionError),
        ):
            with self.assertRaisesRegex(ValueError, "AWS Autoscaler checks failed"):
                fresh.install_autoscaler("ours", "sha", self.account)
            verify.assert_not_called()
            with self.assertRaisesRegex(ValueError, "unpublished branch"):
                fresh.install_autoscaler("ours", "sha", self.account)

    def test_empty_cluster_leaves_all_five_rbac_resources_to_argo(self):
        with patch.object(fresh, "kube", return_value="") as kube:
            fresh.check_autoscaler_conflicts()
        kinds = []
        for query in kube.call_args_list:
            self.assertIn("--ignore-not-found", query.args)
            kinds.append(query.args[query.args.index("get") + 1])
        self.assertCountEqual(kinds, ["deployment", "serviceaccount", "role", "clusterrole",
                                      "rolebinding", "clusterrolebinding"])

    def test_managed_probe_requires_chart_defaults(self):
        container = {"name": "cluster-autoscaler", "ports": [{"containerPort": 8085}],
                     "livenessProbe": {"httpGet": {"port": 8085, "path": "/health-check"}, "periodSeconds": 10}}
        live = {"kind": "Deployment", "metadata": {"namespace": "kube-system", "name": "cluster-autoscaler"},
                "spec": {"template": {"spec": {"serviceAccountName": "cluster-autoscaler",
                                               "containers": [container]}}}}
        fresh.check_autoscaler_probe(live)
        for field, value in (("path", "/wrong"), ("port", 8080)):
            with patch.dict(container["livenessProbe"]["httpGet"], {field: value}), self.assertRaises(ValueError):
                fresh.check_autoscaler_probe(live)
        for field, value in (("initialDelaySeconds", 30), ("periodSeconds", 5)):
            with patch.dict(container["livenessProbe"], {field: value}), self.assertRaises(ValueError):
                fresh.check_autoscaler_probe(live)

    def test_existing_resources_block_initial_registration(self):
        for index, kind in enumerate(("Deployment", "ServiceAccount", "Role", "ClusterRole",
                                      "RoleBinding", "ClusterRoleBinding")):
            with (self.subTest(kind=kind),
                  patch.object(fresh, "kube", side_effect=[""] * index + [kind]) as kube,
                  self.assertRaisesRegex(ValueError, "Unmanaged Autoscaler resource: " + kind)):
                fresh.check_autoscaler_conflicts()
            for query in kube.call_args_list:
                self.assertIn("get", query.args)


class FoundationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def render(path):
            return list(yaml.safe_load_all(subprocess.check_output(["kubectl", "kustomize", str(path)])))
        cls.rows = render(fresh.FOUNDATION)
        cls.claims = [r for r in cls.rows if r["kind"] == "PersistentVolumeClaim"]
        cls.project, cls.app = render(fresh.ARGO / "applications/eks/foundation")

    def test_protected_foundation_matches_eks_and_excludes_argocd_and_chart_volumes(self):
        spec = self.app["spec"]
        self.assertEqual(spec["project"], fresh.FOUNDATION_APP)
        self.assertEqual(spec["source"], dict(repoURL=fresh.REPO, targetRevision=fresh.FOUNDATION_BRANCH,
                                              path=fresh.FOUNDATION_PATH, kustomize={}))
        self.assertEqual(spec["syncPolicy"]["automated"], dict(enabled=True, prune=False, selfHeal=False))
        self.assertEqual(spec["syncPolicy"]["syncOptions"], ["FailOnSharedResource=true"])
        project = self.project["spec"]
        self.assertEqual(project["clusterResourceWhitelist"], [
            dict(group="", kind="Namespace"), dict(group="storage.k8s.io", kind="StorageClass")])
        self.assertEqual(project["namespaceResourceWhitelist"], [dict(group="", kind="PersistentVolumeClaim")])
        namespaces = {fresh.MSA, fresh.OBS, fresh.EVAL}
        self.assertCountEqual([d["namespace"] for d in project["destinations"]], namespaces)
        self.assertCountEqual([r["metadata"]["name"] for r in self.rows if r["kind"] == "Namespace"], namespaces)
        self.assertEqual(len(self.rows), 15)
        for row in self.rows:
            self.assertEqual(row["metadata"]["annotations"]["argocd.argoproj.io/sync-options"],
                             "Prune=false,Delete=false")
        storage, = [r for r in self.rows if r["kind"] == "StorageClass"]
        self.assertEqual(storage["metadata"]["name"], "govbiz-ebs-gp3")
        self.assertEqual(storage["reclaimPolicy"], "Retain")
        self.assertEqual(storage["volumeBindingMode"], "WaitForFirstConsumer")
        self.assertTrue(storage["allowVolumeExpansion"])
        self.assertEqual(storage["provisioner"], "ebs.csi.aws.com")
        self.assertEqual(storage["parameters"], {"type": "gp3", "encrypted": "true", "csi.storage.k8s.io/fstype": "ext4"})
        self.assertEqual(len(self.claims), 11)
        for row in self.claims:
            self.assertEqual(row["spec"], dict(accessModes=["ReadWriteOnce"], storageClassName="govbiz-ebs-gp3",
                                                resources={"requests": {"storage": "10Gi"}}))

    def test_existing_ownership_checked_before_publishing(self):
        for metadata in ({}, {"labels": {"govbiz.io/bootstrap": "other"}},
                         {"labels": {"govbiz.io/bootstrap": "ours"}, "deletionTimestamp": "now"},
                         {"annotations": {"argocd.argoproj.io/tracking-id": "other:/Namespace:/ns"}}):
            with (patch.object(fresh, "kube", return_value=json.dumps({"metadata": metadata})),
                  patch.object(fresh, "registration_state", return_value=None),
                  patch.object(fresh, "publish_eks_source") as publish, self.assertRaises(ValueError)):
                fresh.sync_foundation({"claims": self.claims}, "ours", "sha")
            publish.assert_not_called()

    def test_owned_existing_resources_and_pending_claims(self):
        objects = copy.deepcopy(self.rows)
        for row in objects:
            row["metadata"]["labels"] = {"govbiz.io/bootstrap": "ours"}

        def lookup(*args):
            ns = args[1] if args[0] == "-n" else None
            resource = args[args.index("get") + 1]
            row, = [r for r in objects if r["metadata"].get("namespace") == ns
                    and r["kind"].lower() + "/" + r["metadata"]["name"] == resource]
            return json.dumps(row)

        def verify(required):
            with patch.object(fresh, "kube", side_effect=lookup):
                fresh.check_foundation(self.claims, "ours", registered=required, required=required)
        verify(False)
        objects[-1]["spec"]["resources"]["requests"]["storage"] = "20Gi"
        with self.assertRaisesRegex(ValueError, "capacity"):
            verify(False)
        objects[-1]["spec"]["resources"]["requests"]["storage"] = "10Gi"
        for row in objects:
            row["metadata"].pop("labels")
            meta = row["metadata"]
            group = "storage.k8s.io" if row["kind"] == "StorageClass" else ""
            meta["annotations"]["argocd.argoproj.io/tracking-id"] = (
                f"govbiz-eks-foundation:{group}/{row['kind']}:{meta.get('namespace', '')}/{meta['name']}"
            )
        verify(True)
        objects[-1]["spec"]["storageClassName"] = "other"
        with self.assertRaisesRegex(ValueError, "Conflicting PVC"):
            verify(True)
        status = {"sync": {"status": "Synced", "revision": "sha"}, "health": {"status": "Progressing"}}
        with patch.object(fresh, "kube", return_value=json.dumps({"status": status})):
            self.assertTrue(fresh.ready([self.app], "sha", pending_claims=True))
            self.assertFalse(fresh.ready([self.app], "old", pending_claims=True))
            self.assertFalse(fresh.ready([self.app], "sha"))

    def test_foundation_sync_before_workloads_and_retry(self):
        rows = fresh.registration_names([fresh.FOUNDATION_APP])
        for state in (None, "registered"):
            with (patch.object(fresh, "registration_state", side_effect=["registered", state]),
                  patch.object(fresh, "check_source"), patch.object(fresh, "check_foundation") as verify,
                  patch.object(fresh, "publish_eks_source", return_value="revision") as publish,
                  patch.object(fresh, "create_registrations") as create,
                  patch.object(fresh, "ready", return_value=True) as ready):
                fresh.sync_foundation({"claims": self.claims}, "ours", "sha")
                self.assertEqual(publish.call_args.args[-2:], ("deploy/eks/foundation", "infrastructure/gitops/cluster/eks"))
                ready.assert_called_once_with(rows, "revision", pending_claims=True)
                self.assertEqual(verify.call_args_list, [
                    call(self.claims, "ours", registered=bool(state)),
                    call(self.claims, "ours", registered=True, required=True)])
                if state:
                    create.assert_not_called()
                else:
                    create.assert_called_once_with("foundation", rows, "ours")

    def test_private_repository_before_sync_and_no_direct_workload_creation_on_failure(self):
        repo = {"kind": "Secret", "metadata": {"namespace": "govbiz-gitops"}}
        stages = {"secrets": [{"kind": "Secret", "metadata": {"namespace": fresh.MSA}}, repo]}
        with (patch.object(fresh, "kube"), patch.object(fresh, "create_once") as create,
              patch.object(fresh, "sync_foundation", side_effect=TimeoutError),
              patch.object(fresh, "sync_release_rbac") as rbac, self.assertRaises(TimeoutError)):
            fresh.install(stages, "ours", "sha", "account")
        self.assertEqual(create.call_args_list, [
            call(repo, "ours")])
        rbac.assert_not_called()


class ReleaseRbacTests(unittest.TestCase):
    def test_sync_uses_published_revision_before_dispatch_and_resumes_partial_registration(self):
        for states in ([None, None], ["registered", None], ["registered", "registered"]):
            with (self.subTest(states=states), patch.object(fresh, "registration_state", side_effect=states),
                  patch.object(fresh, "check_source"), patch.object(fresh, "check_release_roles") as verify,
                  patch.object(fresh, "publish_eks_source", return_value="published"),
                  patch.object(fresh, "create_registrations") as create,
                  patch.object(fresh, "ready", return_value=True) as ready):
                fresh.sync_release_rbac("ours", "sha")
                rows = fresh.registration_names(["govbiz-eks-release"])
                ready.assert_called_once_with(rows, "published")
                if states[1] is None:
                    create.assert_called_once_with("release-rbac", rows, "ours")
                    self.assertEqual(verify.call_args_list, [call(required=False), call(required=True)])
                else:
                    create.assert_not_called()
                    verify.assert_called_once_with(required=True)

    def test_rbac_failure_blocks_both_workflow_paths(self):
        with (patch.object(fresh, "kube") as kube, patch.object(fresh, "create_once"),
              patch.object(fresh, "check_source"), patch.object(fresh, "start_bootstrap") as start,
              patch.object(fresh, "dispatch") as dispatch, patch.object(fresh, "create_registrations") as create,
              patch.object(fresh, "sync_foundation"), patch.object(fresh, "sync_release_rbac", side_effect=TimeoutError), self.assertRaises(TimeoutError)):
            fresh.install({"platform": [], "secrets": []}, "ours", "sha", "account")
        start.assert_not_called()
        dispatch.assert_not_called()
        create.assert_not_called()
        self.assertNotIn("release-rbac.yaml", str(kube.call_args_list))

    def test_live_roles_reject_extra_access_foreign_ownership_and_missing_binding(self):
        objects = list(yaml.safe_load_all((fresh.ARGO / "release-rbac/release-rbac.yaml").read_text()))
        for case in ("ok", "extra", "binding", "foreign", "missing"):
            data = copy.deepcopy(objects)
            if case == "extra":
                data[0]["rules"][0]["verbs"].append("list")
            if case == "binding":
                data[1]["subjects"][0]["name"] = "unexpected"
            if case == "foreign":
                data[0]["metadata"]["annotations"] = {"argocd.argoproj.io/tracking-id": "other:resource"}
            replies = [json.dumps(row) for row in data]
            if case == "missing":
                replies[-1] = ""
            with self.subTest(case=case), patch.object(fresh, "kube", side_effect=replies):
                if case == "ok":
                    fresh.check_release_roles(required=True)
                else:
                    with self.assertRaises(ValueError):
                        fresh.check_release_roles(required=True)
