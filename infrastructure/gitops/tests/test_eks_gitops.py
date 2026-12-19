"""Exercise EKS Git publication, real Kustomize rendering and exact sync gates."""

import copy
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from infrastructure.gitops.scripts.release import local_release
from test_legacy_overlay import runtime_overlay
import yaml
from infrastructure.gitops.scripts.release.deployment import commit_tree
from infrastructure.gitops.scripts.release.publication_inputs import git_bytes

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("eks_gitops", ROOT / "infrastructure/eks/scripts/gitops.py")
gitops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gitops)
ENV = {
    "AWS_ACCOUNT_ID": "123456789012",
    "AWS_REGION": "ap-southeast-2",
    "EKS_CLUSTER_NAME": "govbiz-eks",
}
TAG = "govbiz-eks/v1.123.1"


def receipt(sha):
    return {
        "schema": 1,
        "repository": gitops.release.SOURCE,
        "sourceSha": sha,
        "account": ENV["AWS_ACCOUNT_ID"],
        "region": ENV["AWS_REGION"],
        "cluster": ENV["EKS_CLUSTER_NAME"],
        "images": {
            name: f"123456789012.dkr.ecr.ap-southeast-2.amazonaws.com/govbiz-demo/{name}@sha256:"
            + "a" * 64
            for name in gitops.release.COMPONENTS
        },
    }


def runtime_config(app):
    return copy.deepcopy(gitops.check_application(app))


def replace_config(app, values):
    app["spec"]["source"]["kustomize"] = runtime_overlay(values)


def patch_for(app, name):
    if "kustomize" not in app["spec"]["source"]:
        replace_config(app, runtime_config(app))
    return next(p for p in app["spec"]["source"]["kustomize"]["patches"]
                if p["target"]["name"] == name)


def remove_env(app, name):
    patch = patch_for(app, name)
    patch["patch"] = json.dumps([op for op in json.loads(patch["patch"]) if not op["path"].endswith("/env")])


def render_release(files, app=None):
    if app:
        gitops.check_application(app)
    return local_release.render_release(files)


class EksGitOpsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.root = Path(cls.directory.name)
        git_bytes(cls.root, "init", "--quiet")
        files = {}
        for source in gitops.SOURCE_PATHS:
            path = ROOT / source
            for item in [path] if path.is_file() else path.rglob("*"):
                if item.is_file():
                    files[item.relative_to(ROOT).as_posix()] = item.read_bytes()
        cls.scaled_files = files.copy()
        path = gitops.APP_PATH + "/overlays/eks/kustomization.yaml"
        config = yaml.safe_load(files[path])
        # Recreate the single-replica installation before Core and AI moved to HPA.
        for name in ("core-service", "ai-service"):
            config["resources"].remove(f"{name}/hpa.yaml")
            file = f"{gitops.APP_PATH}/overlays/eks/{name}/deployment-patch.yaml"
            patch = yaml.safe_load(files[file])
            spec = patch["spec"]
            del spec["replicas"], spec["strategy"]
            pod = spec["template"]["spec"]
            del pod["affinity"], pod["terminationGracePeriodSeconds"]
            del pod["containers"][0]["lifecycle"]
            files[file] = yaml.safe_dump(patch).encode()
        files[path] = yaml.safe_dump(config).encode()
        cls.source_files = files
        cls.sha = commit_tree(cls.root, files)
        git_bytes(cls.root, "update-ref", "HEAD", cls.sha)
        cls.settings = gitops.read_settings(cls.root, cls.sha)
        cls.record = receipt(cls.sha)
        cls.files = gitops.bundle(cls.root, cls.record, TAG)
        cls.rows = render_release(cls.files)

    def setUp(self):
        read_settings = gitops.read_settings
        mock = patch.object(
            gitops,
            "read_settings",
            side_effect=lambda root=None, sha=None: (
                copy.deepcopy(self.settings) if root is None else read_settings(root, sha)
            ),
        )
        mock.start()
        self.addCleanup(mock.stop)

    def scaling_settings(self):
        settings = copy.deepcopy(self.settings)
        for name in ("core-service", "ai-service"):
            settings["services"][name]["autoscaling"] = {
                "enabled": True,
                "minReplicas": 2,
                "maxReplicas": 3,
                "targetCPUUtilizationPercentage": 70,
            }
        return settings

    def runtime(self, settings=None):
        rows = copy.deepcopy([r for r in self.rows if r["kind"] == "Deployment"])
        bounds = gitops.replica_bounds(settings) if settings is not None else {}
        for row in rows:
            # Adoption preserves the existing cluster's free evaluation profile.
            if row["metadata"]["name"] == "ops-service":
                for container in row["spec"]["template"]["spec"]["containers"]:
                    for item in container["env"]:
                        if item["name"] in ("LLMOPS_LIVE_ENABLED", "LLMOPS_SCHEDULES_ENABLED"):
                            item["value"] = "false"
                        if item["name"] == "LLMOPS_LIVE_FORCE_DISABLED":
                            item["value"] = "true"
            if settings is not None:
                row["spec"]["template"]["spec"]["nodeSelector"] = gitops.node_selector(
                    settings, row["metadata"]["name"]
                )
            replicas = bounds.get(row["metadata"]["name"], (1, 1))[0]
            row["spec"]["replicas"] = replicas
            row["metadata"]["generation"] = 2
            row["status"] = {
                "observedGeneration": 2,
                "replicas": replicas,
                "readyReplicas": replicas,
                "updatedReplicas": replicas,
                "availableReplicas": replicas,
            }
        return {"cluster": "govbiz-eks.ap-southeast-2.eksctl.io", "items": rows}

    def success(self, settings=None):
        runtime = self.runtime(settings)
        app = gitops.application(runtime, settings)[1]
        record = {**self.record, "tag": TAG, "gitopsRevision": "b" * 40}
        app["status"] = {
            "sync": {"status": "Synced", "revision": record["gitopsRevision"]},
            "health": {"status": "Healthy"},
            "operationState": {
                "phase": "Succeeded",
                "syncResult": {
                    "revision": record["gitopsRevision"],
                    "resources": [
                        {
                            "kind": "Job",
                            "name": "ops-service-release-" + phase,
                            "hookPhase": "Succeeded",
                        }
                        for phase in ("prepare", "resume")
                    ],
                },
            },
        }
        return app, record, {r["metadata"]["name"]: r for r in runtime["items"]}

    def test_rendered_release_contains_only_five_apps_and_safe_hooks(self):
        kinds = {r["kind"] for r in self.rows}
        self.assertEqual(kinds, {"Deployment", "Service", "Job", "NetworkPolicy"})
        self.assertEqual(
            {r["metadata"]["name"] for r in self.rows if r["kind"] == "Deployment"},
            {"core-service", "catalog-service", "ai-service", "ops-service", "evaluation-runner"},
        )
        for row in self.rows:
            if row["kind"] in {"Deployment", "Job"}:
                pod = row["spec"]["template"]["spec"]
                self.assertNotIn("kubernetes.io/hostname", pod["nodeSelector"])
                self.assertFalse(pod["automountServiceAccountToken"])
                for c in pod["containers"]:
                    self.assertIn(c["image"], self.record["images"].values())
                if row["metadata"]["name"] == "evaluation-runner":
                    self.assertEqual(
                        pod["nodeSelector"], {"govbiz.io/workload-pool": "observability"}
                    )
                    self.assertEqual(
                        pod["containers"][0]["resources"]["requests"]["memory"], "256Mi"
                    )
                    self.assertNotIn("podAffinity", pod.get("affinity", {}))
            if row["kind"] == "Job":
                pod = row["spec"]["template"]["spec"]
                self.assertIn("argo_release", pod["containers"][0]["command"])
                self.assertIn(TAG, pod["containers"][0]["command"])
                self.assertFalse(any("persistentVolumeClaim" in v for v in pod["volumes"]))
                self.assertNotIn(
                    "app.kubernetes.io/instance",
                    row["spec"]["template"]["metadata"].get("labels", {}),
                )
        self.assertEqual(
            {
                r["metadata"]["annotations"]["argocd.argoproj.io/hook"]
                for r in self.rows
                if r["kind"] == "Job"
            },
            {"PreSync", "PostSync"},
        )

    def test_render_uses_tested_git_source_not_dirty_values(self):
        path = self.root / gitops.APP_PATH / "overlays/eks/core-service/deployment-patch.yaml"
        path.parent.mkdir(parents=True)
        path.write_text("invalid dirty configuration")
        self.assertEqual(gitops.bundle(self.root, self.record, TAG), self.files)

    def test_active_paid_runtime_is_not_silently_adopted(self):
        runtime = self.runtime()
        ops = next(r for r in runtime["items"] if r["metadata"]["name"] == "ops-service")
        for container in ops["spec"]["template"]["spec"]["containers"]:
            next(i for i in container["env"] if i["name"] == "LLMOPS_LIVE_ENABLED")["value"] = "true"
        with self.assertRaisesRegex(ValueError, "free evaluation profile"):
            gitops.application(runtime)

    def test_eks_trace_environment_is_production_without_changing_local_defaults(self):
        for name in ("core-service", "ai-service", "ops-service"):
            row = next(r for r in self.rows if r["kind"] == "Deployment" and r["metadata"]["name"] == name)
            self.assertEqual(row["metadata"]["annotations"]["govbiz.io/langfuse-environment"], "production")
            self.assertEqual(
                [item for item in row["spec"]["template"]["spec"]["containers"][0]["env"]
                 if item["name"] == "LANGFUSE_ENVIRONMENT"],
                [{"name": "LANGFUSE_ENVIRONMENT", "value": "production"}],
            )
            path = ROOT / f"infrastructure/gitops/applications/overlays/local/{name}/deployment-patch.yaml"
            container = yaml.safe_load(path.read_text())["spec"]["template"]["spec"]["containers"][0]
            self.assertIn({"name": "LANGFUSE_ENVIRONMENT", "value": "development"}, container["env"])

    def test_public_env_wins_for_new_and_legacy_applications_including_both_hooks(self):
        runtime = self.runtime()
        managed = gitops.public_environment(self.settings)
        for row in runtime["items"]:
            name = row["metadata"]["name"]
            for container in row["spec"]["template"]["spec"]["containers"]:
                env = container["env"]
                for item in env:
                    if item["name"] in {"LANGFUSE_ENVIRONMENT", "DB_HOST", "REDIS_HOST", "JAVA_TOOL_OPTIONS"}:
                        item["value"] = "stale"
        before = copy.deepcopy(runtime)
        app = gitops.application(runtime)[1]
        self.assertEqual(runtime, before)
        self.assertNotIn("helm", app["spec"]["source"])
        self.assertNotIn("release/Chart.yaml", self.files)
        self.assertIn("release/kustomization.yaml", self.files)
        for name, config in runtime_config(app).items():
            self.assertTrue(set(managed.get(name, ())).isdisjoint(item["name"] for item in config["env"]))
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                candidate = copy.deepcopy(app)
                if legacy:
                    self.add_stale_values(candidate)
                    with self.assertRaises(ValueError):
                        gitops.check_application(candidate)
                    continue
                gitops.check_application(candidate)
                for row in render_release(self.files, candidate):
                    if row["kind"] not in ("Deployment", "Job"):
                        continue
                    name = row["metadata"]["name"]
                    service = "ops-service" if row["kind"] == "Job" else name
                    if service not in managed:
                        continue
                    original = next(r for r in before["items"] if r["metadata"]["name"] == service)
                    previous = original["spec"]["template"]["spec"]["containers"][0]["env"]
                    template = row["spec"]["template"]
                    if row["kind"] == "Job":
                        self.assertEqual(template["metadata"]["labels"], {"app.kubernetes.io/name": "ops-service"})
                        self.assertEqual(template["spec"]["containers"][0]["command"][2:4],
                                         ["argo_release", name.split("-")[-1]])
                    public = managed[service]
                    for container in template["spec"]["containers"]:
                        actual = container["env"]
                        self.assertEqual(len(actual), len({item["name"] for item in actual}))
                        self.assertEqual(
                            [item for item in actual if item["name"] not in public],
                            [item for item in previous if item["name"] not in public],
                        )
                        self.assertCountEqual(
                            [item for item in actual if item["name"] in public],
                            [{"name": k, "value": v} for k, v in public.items()],
                        )

    def test_new_values_reach_an_existing_application_without_updating_private_values(self):
        app, _, _ = self.success()
        settings = copy.deepcopy(self.settings)
        settings["runtime"]["core-service"]["env"]["SERVER_SHUTDOWN"] = "immediate"
        settings["runtime"]["catalog-service"]["env"]["CUSTOM_PUBLIC_FLAG"] = "false"
        settings["runtime"]["ops-service"]["env"]["OPS_WEB_URL"] = "https://new.example.org"
        files = dict(self.source_files)
        for name in ("core-service", "catalog-service", "ops-service"):
            path = f"{gitops.APP_PATH}/overlays/eks/{name}/deployment-patch.yaml"
            patch = yaml.safe_load(files[path])
            env = patch["spec"]["template"]["spec"]["containers"][0]["env"]
            if name == "catalog-service":
                env.append({"name": "CUSTOM_PUBLIC_FLAG", "value": "false"})
            else:
                for entry in env:
                    if "value" in entry:
                        entry["value"] = settings["runtime"][name]["env"][entry["name"]]
            files[path] = yaml.safe_dump(patch).encode()
        sha = commit_tree(self.root, files)
        gitops.check_application(app, settings)
        rendered = render_release(gitops.bundle(self.root, receipt(sha), TAG), app)
        checked = []
        for row in rendered:
            if row["kind"] not in ("Deployment", "Job"):
                continue
            name = row["metadata"]["name"]
            service = "ops-service" if row["kind"] == "Job" else name
            if service not in settings["services"]:
                continue
            for container in row["spec"]["template"]["spec"]["containers"]:
                checked.append((name, container["name"]))
                for key, value in settings["runtime"][service]["env"].items():
                    self.assertEqual(
                        [item for item in container["env"] if item["name"] == key],
                        [{"name": key, "value": value}],
                    )
        self.assertEqual(len(checked), 7)

    def test_ops_adoption_compares_the_retained_env_and_rejects_private_drift(self):
        runtime = self.runtime()
        ops = next(row for row in runtime["items"] if row["metadata"]["name"] == "ops-service")
        sync = ops["spec"]["template"]["spec"]["containers"][1]["env"]
        next(item for item in sync if item["name"] == "OPS_WEB_URL")["value"] = "outdated"
        gitops.check_application(gitops.application(runtime)[1])
        sync.append({"name": "ONLY_ON_SYNC", "value": "unexpected"})
        with self.assertRaisesRegex(ValueError, "environment must agree"):
            gitops.application(runtime)

    def test_single_writer_deployments_follow_their_database_nodes(self):
        deployments = {
            row["metadata"]["name"]: row for row in self.rows if row["kind"] == "Deployment"
        }
        for name, database in (
            ("catalog-service", "catalog-mysql"),
            ("ops-service", "ops-mysql"),
        ):
            with self.subTest(service=name):
                row = deployments[name]
                self.assertEqual(row["spec"]["strategy"], {"type": "Recreate"})
                self.assertEqual(
                    row["spec"]["template"]["spec"]["affinity"],
                    {
                        "podAffinity": {
                            "requiredDuringSchedulingIgnoredDuringExecution": [
                                {
                                    "labelSelector": {
                                        "matchLabels": {"app.kubernetes.io/name": database}
                                    },
                                    "namespaces": ["govbiz-msa"],
                                    "topologyKey": "kubernetes.io/hostname",
                                }
                            ]
                        }
                    },
                )

    def test_database_affinity_excludes_http_and_release_hooks(self):
        for row in self.rows:
            if row["kind"] == "Job" or (
                row["kind"] == "Deployment"
                and row["metadata"]["name"] in ("core-service", "ai-service")
            ):
                with self.subTest(kind=row["kind"], name=row["metadata"]["name"]):
                    self.assertNotIn("affinity", row["spec"]["template"]["spec"])

    def test_opted_in_release_shares_only_http_placement_from_tested_source(self):
        files = self.scaled_files
        sha = commit_tree(self.root, files)
        rendered = gitops.bundle(self.root, receipt(sha), TAG)
        rows = render_release(rendered)
        self.assertEqual(
            {r["metadata"]["name"] for r in rows if r["kind"] == "HorizontalPodAutoscaler"},
            {"core-service", "ai-service"},
        )
        for row in rows:
            if row["kind"] in ("Deployment", "Job"):
                http = row["metadata"]["name"] in ("core-service", "ai-service")
                pool = (
                    "observability"
                    if row["metadata"]["name"] == "evaluation-runner"
                    else "application"
                )
                self.assertEqual(
                    row["spec"]["template"]["spec"]["nodeSelector"],
                    {"govbiz.io/http-pool": "shared"}
                    if http else {"govbiz.io/workload-pool": pool},
                )
            if row["kind"] == "Deployment":
                if row["metadata"]["name"] in ("core-service", "ai-service"):
                    self.assertNotIn("replicas", row["spec"])
                    self.assertEqual(row["spec"]["strategy"], {
                        "type": "RollingUpdate",
                        "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1},
                    })
                    pod = row["spec"]["template"]["spec"]
                    self.assertNotIn("topologySpreadConstraints", pod)
                    self.assertEqual(pod["affinity"], {
                        "podAntiAffinity": {
                            "requiredDuringSchedulingIgnoredDuringExecution": [{
                                "labelSelector": row["spec"]["selector"],
                                "namespaces": ["govbiz-msa"],
                                "topologyKey": "kubernetes.io/hostname",
                            }],
                        },
                    })
                else:
                    self.assertEqual(row["spec"]["replicas"], 1)
                    self.assertNotIn("podAntiAffinity", row["spec"]["template"]["spec"].get("affinity", {}))
            if row["kind"] == "HorizontalPodAutoscaler":
                self.assertEqual(row["spec"]["minReplicas"], 2)
                self.assertEqual(row["spec"]["maxReplicas"], 3)
            if row["kind"] == "Job":
                self.assertNotIn("affinity", row["spec"]["template"]["spec"])

    def test_http_disruption_budgets_allow_node_removal_without_losing_every_replica(self):
        path = ROOT / "infrastructure/eks/autoscaling/pdb.yaml"
        rows = list(yaml.safe_load_all(path.read_text()))
        for name in ("core-service", "ai-service"):
            matching = [
                row for row in rows
                if row["spec"]["selector"]["matchLabels"].get("app.kubernetes.io/name") == name
            ]
            self.assertEqual(len(matching), 1)
            self.assertEqual(matching[0]["metadata"]["namespace"], "govbiz-msa")
            self.assertEqual(matching[0]["spec"], {
                "minAvailable": 1,
                "selector": {"matchLabels": {
                    "app.kubernetes.io/name": name,
                    "app.kubernetes.io/instance": name,
                }},
            })

    def test_distributed_release_rejects_a_single_replica_minimum(self):
        for name in ("core-service", "ai-service"):
            files = dict(self.scaled_files)
            path = f"{gitops.APP_PATH}/overlays/eks/{name}/hpa.yaml"
            hpa = yaml.safe_load(files[path])
            hpa["spec"]["minReplicas"] = 1
            files[path] = yaml.safe_dump(hpa).encode()
            sha = commit_tree(self.root, files)
            with self.subTest(service=name), self.assertRaisesRegex(ValueError, "at least two"):
                gitops.bundle(self.root, receipt(sha), TAG)

    def test_scaled_adoption_preserves_only_bounded_stateless_replica_ownership(self):
        settings = self.scaling_settings()
        runtime = self.runtime(settings)
        for row in runtime["items"]:
            if row["metadata"]["name"] == "core-service":
                row["spec"]["replicas"] = 2
        project, app = gitops.application(runtime, settings)
        gitops.check_application(app, settings)
        self.assertIn(
            {"group": "autoscaling", "kind": "HorizontalPodAutoscaler"},
            project["spec"]["namespaceResourceWhitelist"],
        )
        self.assertEqual(
            {rule["name"] for rule in app["spec"]["ignoreDifferences"]},
            {"core-service", "ai-service"},
        )
        self.assertTrue(
            all(rule["jsonPointers"] == ["/spec/replicas"] for rule in app["spec"]["ignoreDifferences"])
        )
        # The shared helper retains its strict local single-writer default.
        with self.assertRaises(ValueError):
            local_release.runtime_values(runtime, gitops.WORKLOADS)
        for name in ("core-service", "catalog-service", "evaluation-runner"):
            wrong = copy.deepcopy(app)
            replace_config(wrong, gitops.check_application(app, settings))
            item = patch_for(wrong, name)
            item["patch"] = json.dumps(json.loads(item["patch"]) + [{
                "op": "add", "path": "/spec/template/spec/nodeSelector",
                "value": {"govbiz.io/http-pool": "shared"},
            }])
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "source overrides"):
                gitops.check_application(wrong, settings)
        for name, replicas in (("core-service", 0), ("core-service", 4), ("evaluation-runner", 2)):
            wrong = copy.deepcopy(runtime)
            next(r for r in wrong["items"] if r["metadata"]["name"] == name)["spec"]["replicas"] = replicas
            with self.subTest(name=name, replicas=replicas), self.assertRaises(ValueError):
                gitops.application(wrong, settings)

    def test_hpa_cannot_hide_images_or_non_scalable_workloads(self):
        settings = self.scaling_settings()
        for mutate in (
            lambda a: a["spec"]["ignoreDifferences"][0].update(jsonPointers=["/spec/template"]),
            lambda a: a["spec"]["ignoreDifferences"][0].update(name="*"),
            lambda a: a["spec"]["ignoreDifferences"][0].update(managedFieldsManagers=["argocd"]),
            lambda a: a["spec"]["syncPolicy"].update(syncOptions=["FailOnSharedResource=true"]),
        ):
            app = gitops.application(self.runtime(settings), settings)[1]
            mutate(app)
            with self.assertRaisesRegex(ValueError, "sync policy"):
                gitops.check_application(app, settings)
        for name, change in (
            ("catalog-service", {"enabled": True}),
            ("ops-service", {"enabled": True}),
            ("core-service", {"enabled": True, "minReplicas": 0}),
            ("core-service", {"enabled": True, "maxReplicas": 11}),
            ("core-service", {"enabled": True, "maxReplicas": True}),
            ("core-service", {"enabled": "true"}),
        ):
            settings = self.scaling_settings()
            settings["services"][name]["autoscaling"] = change
            with self.subTest(name=name, change=change), self.assertRaises(ValueError):
                gitops.replica_bounds(settings)

    def test_sync_requires_all_scaled_replicas_ready_and_exact_images_and_source(self):
        settings = self.scaling_settings()
        app, record, deployments = self.success(settings)
        self.assertTrue(gitops.synced(app, record, deployments, settings))
        for name in ("core-service", "ai-service"):
            for replicas in (1, 3):
                changed = copy.deepcopy(deployments)
                changed[name]["spec"]["replicas"] = replicas
                for key in ("replicas", "readyReplicas", "updatedReplicas", "availableReplicas"):
                    changed[name]["status"][key] = replicas
                with self.subTest(service=name, replicas=replicas):
                    self.assertEqual(gitops.synced(app, record, changed, settings), replicas == 3)
        for mutate in (
            lambda d: d["core-service"]["spec"].update(replicas=4),
            lambda d: d["core-service"]["status"].update(readyReplicas=1),
            # A RollingUpdate surge is transient; wait rather than declaring success/failure.
            lambda d: d["core-service"]["status"].update(
                replicas=3, readyReplicas=3, updatedReplicas=3, availableReplicas=3
            ),
            lambda d: d["core-service"]["status"].update(observedGeneration=1),
            lambda d: d["core-service"]["spec"]["template"]["metadata"].update(annotations={}),
            lambda d: d["core-service"]["spec"]["template"]["spec"]["containers"][0].update(image="old"),
            lambda d: d["evaluation-runner"]["spec"].update(replicas=2),
        ):
            wrong = copy.deepcopy(deployments)
            mutate(wrong)
            self.assertFalse(gitops.synced(app, record, wrong, settings))

    def test_application_preserves_env_and_pvc_without_hiding_image_updates(self):
        runtime = self.runtime()
        core = next(r for r in runtime["items"] if r["metadata"]["name"] == "core-service")
        core_env = core["spec"]["template"]["spec"]["containers"][0]["env"]
        core_env[:] = [item for item in core_env if item["name"] != gitops.DOCUMENT_JOBS_FLAG]
        core_env.append({"name": gitops.DOCUMENT_JOBS_FLAG, "value": "false"})
        extra = {"name": "PRIVATE_CORE_TOKEN", "valueFrom": {"secretKeyRef": {"name": "core-runtime", "key": "token"}}}
        core_env.append(extra)
        with self.assertRaisesRegex(ValueError, "Secret references"):
            gitops.application(runtime)
        core_env.remove(extra)
        project, app = gitops.application(runtime)
        self.assertIn({"name": gitops.DOCUMENT_JOBS_FLAG, "value": "false"}, core_env)
        gitops.check_application(app)
        self.assertEqual(project["spec"]["clusterResourceWhitelist"], [])
        for row in render_release(self.files, app):
            if row["kind"] == "Job":
                self.assertIn(
                    gitops.TRACE_ENV[1],
                    row["spec"]["template"]["spec"]["containers"][0]["env"],
                )
            if row["kind"] == "Deployment":
                for c in row["spec"]["template"]["spec"]["containers"]:
                    self.assertIn(c["image"], self.record["images"].values())
                if row["metadata"]["name"] == "core-service":
                    environment = row["spec"]["template"]["spec"]["containers"][0]["env"]
                    self.assertEqual(
                        [item for item in environment if item["name"] == gitops.DOCUMENT_JOBS_FLAG],
                        [{"name": gitops.DOCUMENT_JOBS_FLAG, "value": "true"}],
                    )
                    self.assertTrue(any(e["name"] == "ACCOUNT_JWT_SECRET" and "valueFrom" in e for e in environment))

    def add_stale_values(self, app):
        values = runtime_config(app)
        for name, config in values.items():
            managed = self.settings["runtime"].get(name, {}).get("env", {})
            config["env"].extend({"name": key, "value": "stale"} for key in managed)
        replace_config(app, values)

    def test_trace_environment_rejects_private_references_and_duplicate_names(self):
        invalid = [
            [{"name": "LANGFUSE_ENVIRONMENT", "valueFrom": {"secretKeyRef": {"name": "runtime", "key": "environment"}}}],
            [{"name": "LANGFUSE_ENVIRONMENT", "value": "development"}] * 2,
            [{"name": "LANGFUSE_ENVIRONMENT", "value": None}],
        ]
        for name in ("core-service", "ai-service", "ops-service"):
            for entries in invalid:
                app, _, _ = self.success()
                values = runtime_config(app)
                values[name]["env"].extend(entries)
                replace_config(app, values)
                with self.subTest(name=name, entries=entries), self.assertRaisesRegex(
                    ValueError, "runtime reference|Duplicate environment variable|Invalid environment variable"
                ):
                    gitops.check_runtime_values(values, self.settings)

    def test_sync_requires_the_public_langfuse_environment_on_all_services(self):
        for name in ("core-service", "ai-service", "ops-service"):
            app, record, deployments = self.success()
            environment = deployments[name]["spec"]["template"]["spec"]["containers"][0]["env"]
            next(item for item in environment if item["name"] == "LANGFUSE_ENVIRONMENT")["value"] = "development"
            with self.subTest(name=name):
                self.assertFalse(gitops.synced(app, record, deployments))

    def test_sync_requires_operational_prompts_on_ai_ops_and_sync(self):
        for name, index in (("ai-service", 0), ("ops-service", 0), ("ops-service", 1)):
            app, record, deployments = self.success()
            env = deployments[name]["spec"]["template"]["spec"]["containers"][index]["env"]
            flag = next(item for item in env if item["name"] == "LLMOPS_PROMPT_RELEASES_ENABLED")
            self.assertEqual(flag["value"], "true")
            flag["value"] = "false"
            with self.subTest(name=name, index=index):
                self.assertFalse(gitops.synced(app, record, deployments))

    def test_preserved_ops_trace_configuration_is_required_in_every_execution_path(self):
        for name in ("ops-service", *gitops.HOOKS):
            for key in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
                app, _, _ = self.success()
                values = runtime_config(app)
                config = values.setdefault(name, {})
                config["env"] = [item for item in values["ops-service"]["env"] if item["name"] != key]
                replace_config(app, values)
                before = copy.deepcopy(app)
                with self.subTest(name=name, key=key), self.assertRaisesRegex(
                    ValueError, "Ops trace runtime configuration"
                ):
                    gitops.check_runtime_values(values, self.settings)
                self.assertEqual(app, before)

    def test_ops_trace_configuration_rejects_unsafe_sources_and_duplicates(self):
        changes = [
            {"name": "LANGFUSE_BASE_URL", "value": "https://public-langfuse.example"},
            {"name": "LANGFUSE_BASE_URL", "value": gitops.LANGFUSE_ORIGIN + "/api"},
            {"name": "LANGFUSE_SECRET_KEY", "value": "private-key-must-not-be-printed"},
            {"name": "LANGFUSE_PUBLIC_KEY", "valueFrom": {"secretKeyRef": {
                "name": "ops-runtime", "key": "LANGFUSE_PUBLIC_KEY",
            }}},
            {"name": "LANGFUSE_SECRET_KEY", "valueFrom": {"secretKeyRef": {
                "name": "ops-langfuse", "key": "OTHER_SECRET",
            }}},
            {"name": "LANGFUSE_SECRET_KEY", "valueFrom": {"secretKeyRef": {
                "name": "ops-langfuse", "key": "LANGFUSE_SECRET_KEY", "optional": True,
            }}},
        ]
        for changed in changes:
            app, _, _ = self.success()
            values = runtime_config(app)
            config = values["ops-service"]
            config["env"] = [
                changed if item["name"] == changed["name"] else item for item in config["env"]
            ]
            if changed["name"] == "LANGFUSE_BASE_URL":
                config["env"].append(changed)
            replace_config(app, values)
            with self.subTest(entry=changed), self.assertRaises(ValueError) as failure:
                gitops.check_runtime_values(values, self.settings)
            self.assertEqual(str(failure.exception), gitops.OPS_TRACES_RUNTIME_ERROR)
            self.assertEqual(
                gitops.failure_diagnostic("preflight.application", failure.exception)["code"],
                "OPS_TRACES_RUNTIME_CONFIG_MISSING",
            )
        for name in ("ops-service", *gitops.HOOKS):
            app, _, _ = self.success()
            values = runtime_config(app)
            config = values.setdefault(name, {})
            config["env"] = values["ops-service"]["env"] + [gitops.TRACE_ENV[0]]
            replace_config(app, values)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Ops trace runtime configuration"):
                gitops.check_runtime_values(values, self.settings)

    def test_ops_trace_configuration_rejects_missing_environment(self):
        app, _, _ = self.success()
        remove_env(app, "ops-service")
        with self.assertRaisesRegex(ValueError, "overrides"):
            gitops.check_application(app)

    def test_broad_or_unknown_kustomize_targets_cannot_erase_valid_ops_configuration(self):
        for name in ("ops-.*", "ops-service-release-.*", "ops-sync", "ops-service-release", ""):
            app, _, _ = self.success()
            patch_for(app, "ops-service")["target"]["name"] = name
            with self.subTest(name=name), self.assertRaises(ValueError):
                gitops.check_application(app)

    def test_adoption_rejects_unconfigured_ops_without_inserting_credentials(self):
        runtime = self.runtime()
        ops = next(row for row in runtime["items"] if row["metadata"]["name"] == "ops-service")
        for container in ops["spec"]["template"]["spec"]["containers"]:
            environment = container["env"]
            environment[:] = [item for item in environment if not item["name"].startswith("LANGFUSE_")]
        before = copy.deepcopy(runtime)
        with self.assertRaisesRegex(ValueError, "Ops trace runtime configuration"):
            gitops.application(runtime)
        self.assertEqual(runtime, before)

    def test_missing_preserved_ops_trace_configuration_stops_preflight(self):
        app, _, _ = self.success()
        values = runtime_config(app)
        config = values["ops-service"]
        config["env"] = [item for item in config["env"] if not item["name"].startswith("LANGFUSE_")]
        replace_config(app, values)
        with (
            patch.object(gitops, "connect"),
            patch.object(gitops, "kube", return_value=app) as kube,
            patch.object(gitops.subprocess, "run") as run,
            self.assertRaisesRegex(ValueError, "overrides"),
        ):
            gitops.preflight()
        kube.assert_called_once_with("argocd", "application", "govbiz-eks")
        run.assert_not_called()

    def legacy_installation(self):
        app, _, deployments = self.success()
        app["metadata"]["resourceVersion"] = "412"
        source = app["spec"]["source"]
        values = runtime_config(app)
        patches = []
        for name in (*gitops.WORKLOADS, *gitops.HOOKS):
            hook = name in gitops.HOOKS
            runner = name == "evaluation-runner"
            config = values["ops-service" if hook else name]
            settings = {"nodeSelector": gitops.node_selector(self.settings, "ops-service" if hook else name)}
            if runner:
                settings["volumes/0/persistentVolumeClaim/claimName"] = config["existingClaim"]
            else:
                settings["containers/0/env"] = config["env"]
                if name == "ops-service":
                    settings["containers/1/env"] = config["env"]
                if hook:
                    settings["nodeSelector"] = {"govbiz.io/workload-pool": "observability"}
                if name == "core-service":
                    settings["containers/0/env"] = config["env"] + [
                        {"name": gitops.DOCUMENT_JOBS_FLAG, "value": "false"}
                    ]
            patches.append({
                "target": {"name": name, "kind": "Job" if hook else "Deployment",
                           "namespace": "govbiz-evaluation" if runner else "govbiz-msa"},
                "patch": json.dumps([
                    {"op": "add", "path": "/spec/template/spec/" + key, "value": value}
                    for key, value in settings.items()
                ]),
            })
        source["kustomize"] = {"patches": patches}
        runtime = {"cluster": self.runtime()["cluster"], "items": list(deployments.values())}
        return app, runtime

    def test_version_guarded_migration_preserves_installed_profile_pvc_and_hook_overrides(self):
        app, runtime = self.legacy_installation()
        runner = next(r for r in runtime["items"] if r["metadata"]["name"] == "evaluation-runner")
        runner["metadata"]["annotations"] = {"argocd.argoproj.io/tracking-id": "govbiz-eks:apps/Deployment:govbiz-evaluation/evaluation-runner"}
        pod = runner["spec"]["template"]["spec"]
        pod["volumes"].insert(0, {"name": "other", "emptyDir": {}})
        env = pod["containers"][0]["env"]
        live = next(i for i in env if i["name"] == "LLMOPS_LIVE_ENABLED")
        live["value"] = "true"
        with self.assertRaisesRegex(ValueError, "LLMOPS_LIVE_ENABLED"):
            gitops.migrate_kustomize(app, runtime)
        live["value"] = "false"
        before = copy.deepcopy((app, runtime))
        result = gitops.migrate_kustomize(app, runtime)
        self.assertEqual(before, (app, runtime))
        self.assertEqual(result, {"metadata": {"resourceVersion": "412"},
                                  "spec": {"source": {"helm": None, "kustomize": None}}})
        self.assertIn(b"claimName: restored-results", self.files["release/evaluation-runner.yaml"])
        self.assertNotIn(b"private-marker", b"".join(self.files.values()))
        env.append({"name": "CUSTOM_RUNNER", "valueFrom": {"secretKeyRef": {"name": "private-marker", "key": "runner"}}})
        with self.assertRaisesRegex(ValueError, "Secret references"):
            gitops.migrate_kustomize(app, runtime)
        env.pop()
        item = patch_for(app, gitops.HOOKS[0])
        ops = json.loads(item["patch"])
        next(op for op in ops if op["path"].endswith("/env"))["value"].append(
            {"name": "ONLY_ON_PREPARE", "valueFrom": {"secretKeyRef": {"name": "custom", "key": "prepare"}}})
        item["patch"] = json.dumps(ops)
        with self.assertRaisesRegex(ValueError, "Hook references"):
            gitops.migrate_kustomize(app, runtime)

    def test_migration_rejects_unhealthy_ambiguous_or_inconsistent_exports(self):
        for mutate in (
            lambda a, p: a["metadata"].pop("resourceVersion"),
            lambda a, p: a.update(operation={"sync": {}}),
            lambda a, p: a["status"]["sync"].update(revision="other"),
            lambda a, p: a["status"]["health"].update(status="Degraded"),
            lambda a, p: a["spec"]["source"].update(helm={}),
            lambda a, p: p.pop(),
            lambda a, p: p.append(copy.deepcopy(p[0])),
            lambda a, p: p[0]["target"].update(name=".*"),
            lambda a, p: p[0]["target"].update(labelSelector="app=govbiz"),
            lambda a, p: p[0]["target"].update(namespace="other"),
            lambda a, p: p[0].update(patch=json.dumps(json.loads(p[0]["patch"]) * 2)),
            lambda a, p: p[0].update(patch=json.dumps(json.loads(p[0]["patch"]) + [
                {"op": "replace", "path": "/spec/template/spec/containers/0/image", "value": "other"}
            ])),
        ):
            app, runtime = self.legacy_installation()
            mutate(app, app["spec"]["source"]["kustomize"]["patches"])
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                gitops.migrate_kustomize(app, runtime)
        for name in ("core-service", "evaluation-runner"):
            app, runtime = self.legacy_installation()
            pod = next(r for r in runtime["items"] if r["metadata"]["name"] == name)["spec"]["template"]["spec"]
            if name == "core-service":
                pod["containers"][0]["env"].append({"name": "DRIFT", "value": "true"})
            else:
                pod["volumes"][0]["persistentVolumeClaim"]["claimName"] = "drift"
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "differ"):
                gitops.migrate_kustomize(app, runtime)

    def test_adoption_refuses_ambiguous_storage_or_unrepresented_settings(self):
        for mutate in (
            lambda pod: pod["volumes"].pop(0),
            lambda pod: pod["volumes"].append(copy.deepcopy(pod["volumes"][0])),
            lambda pod: pod["volumes"].append({"name": "another", "persistentVolumeClaim": {"claimName": "keep"}}),
            lambda pod: pod["containers"][0].update(envFrom=[{"secretRef": {"name": "runtime"}}]),
            lambda pod: pod["containers"][0]["env"].append({"name": "OPENAI_API_KEY", "value": "example"}),
        ):
            runtime = self.runtime()
            runner = next(r for r in runtime["items"] if r["metadata"]["name"] == "evaluation-runner")
            mutate(runner["spec"]["template"]["spec"])
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                gitops.application(runtime)

    def test_kustomize_rejects_missing_claim_missing_values_and_unsafe_parameters(self):
        for mutate in (
            lambda v: v.clear(),
            lambda v: v.pop(),
            lambda v: v[-1].update(value=""),
            lambda v: v.append({"op": "add", "path": "/spec/template/spec/containers/0/image",
                                "value": "other"}),
        ):
            app, _, _ = self.success()
            patch = patch_for(app, "evaluation-runner")
            operations = json.loads(patch["patch"])
            mutate(operations)
            patch["patch"] = json.dumps(operations)
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                render_release(self.files, app)
        app, _, _ = self.success()
        values = runtime_config(app)
        values["ops-service"]["env"].append(gitops.TRACE_ENV[0])
        replace_config(app, values)
        with self.assertRaises(ValueError):
            gitops.check_application(app)

    def test_final_render_checks_hooks_as_well_as_deployments_before_publication(self):
        app, _, _ = self.success()
        values = runtime_config(app)
        rows = render_release(self.files, app)
        gitops.validate_rendered_runtime(rows, values, self.settings)
        for name in gitops.HOOKS:
            changed = copy.deepcopy(rows)
            job = next(r for r in changed if r["metadata"]["name"] == name)
            for missing in ("LANGFUSE_ENVIRONMENT", "LANGFUSE_PUBLIC_KEY"):
                container = job["spec"]["template"]["spec"]["containers"][0]
                original = container["env"]
                container["env"] = [e for e in original if e["name"] != missing]
                with self.subTest(name=name, missing=missing), self.assertRaises(ValueError):
                    gitops.validate_rendered_runtime(changed, values, self.settings)
                container["env"] = original

    def test_helm_handoff_keeps_private_runtime_and_hook_settings(self):
        app, _, deployments = self.success()
        app["metadata"]["resourceVersion"] = "6"
        source = app["spec"]["source"]
        values = runtime_config(app)
        values[gitops.HOOKS[0]] = copy.deepcopy(values["ops-service"])
        values[gitops.HOOKS[0]]["env"].append({"name": "PREPARE_ONLY", "valueFrom": {"secretKeyRef": {"name": "custom", "key": "prepare"}}})
        source["helm"] = {"valuesObject": {"runtime": values}}
        runtime = {"cluster": self.runtime()["cluster"], "items": list(deployments.values())}
        with self.assertRaisesRegex(ValueError, "Hook references"):
            gitops.migrate_kustomize(app, runtime)
        values[gitops.HOOKS[0]]["env"].pop()
        patch = gitops.migrate_kustomize(app, runtime)
        self.assertEqual(patch["spec"]["source"], {"helm": None, "kustomize": None})
        values["evaluation-runner"]["existingClaim"] = "unexpected-claim"
        with self.assertRaisesRegex(ValueError, "differs"):
            gitops.migrate_kustomize(app, runtime)

    def test_git_placement_change_requires_a_matching_previous_revision(self):
        app, record, deployments = self.success()
        settings = copy.deepcopy(self.settings)
        settings["runtime"]["catalog-service"]["nodeSelector"] = {"pool": "new"}
        with (
            patch.object(gitops, "kube", side_effect=lambda ns, *args: app if ns == "argocd" else deployments[args[1]]),
            patch.object(gitops, "read_settings", return_value=self.settings) as previous,
        ):
            gitops.check_installation(settings)
            previous.assert_called_once_with(ROOT, self.sha)
            self.assertFalse(gitops.synced(app, record, deployments, settings))
            pod = deployments["catalog-service"]["spec"]["template"]["spec"]
            pod["nodeSelector"] = {"pool": "untracked"}
            with self.assertRaisesRegex(ValueError, "differs"):
                gitops.check_installation(settings)

    def test_preflight_and_sync_detect_pvc_private_env_and_placement_drift(self):
        for mutate in (
            lambda pod: pod["volumes"][0]["persistentVolumeClaim"].update(claimName="changed"),
            lambda pod: pod["volumes"].append({"name": "other", "persistentVolumeClaim": {"claimName": "new"}}),
            lambda pod: next(e for e in pod["containers"][0]["env"] if "valueFrom" in e)["valueFrom"]["secretKeyRef"].update(name="wrong"),
            lambda pod: pod.update(nodeSelector={"pool": "other"}),
        ):
            app, record, deployments = self.success()
            mutate(deployments["evaluation-runner"]["spec"]["template"]["spec"])
            self.assertFalse(gitops.synced(app, record, deployments))
            with (
                patch.object(gitops, "connect"),
                patch.object(gitops, "kube", side_effect=lambda ns, *args: app if ns == "argocd" else deployments[args[1]]),
                self.assertRaisesRegex(ValueError, "differs"),
            ):
                gitops.preflight()

    def test_adoption_keeps_references_private_and_rejects_public_name_collisions(self):
        runtime = self.runtime()
        core = next(row for row in runtime["items"] if row["metadata"]["name"] == "core-service")
        env = core["spec"]["template"]["spec"]["containers"][0]["env"]
        entry = next(item for item in env if item["name"] == "SERVER_SHUTDOWN")
        del entry["value"]
        entry["valueFrom"] = {"secretKeyRef": {"name": "runtime", "key": "private"}}
        with self.assertRaisesRegex(ValueError, "runtime reference"):
            gitops.application(runtime)

    def test_missing_private_environment_cannot_revert_to_portfolio_defaults(self):
        app, _, _ = self.success()
        for name in ("core-service", "catalog-service", "ai-service"):
            wrong = copy.deepcopy(app)
            remove_env(wrong, name)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "overrides"):
                gitops.check_application(wrong)

    def test_document_jobs_policy_is_enforced_in_the_eks_settings(self):
        app, _, _ = self.success()
        settings = copy.deepcopy(self.settings)
        settings["runtime"]["core-service"]["env"][gitops.DOCUMENT_JOBS_FLAG] = "false"
        with self.assertRaisesRegex(ValueError, "Enable document jobs"):
            gitops.check_application(app, settings)

    def test_required_public_keys_cannot_silently_fall_back_to_private_values(self):
        for name, key in (
            ("ai-service", "LANGFUSE_ENABLED"),
            ("ops-service", "LLMOPS_PROMPT_RELEASES_ENABLED"),
            ("core-service", "LANGFUSE_ENVIRONMENT"),
        ):
            settings = copy.deepcopy(self.settings)
            del settings["runtime"][name]["env"][key]
            with self.subTest(name=name, key=key), self.assertRaisesRegex(ValueError, "Missing EKS"):
                gitops.public_environment(settings)

    def test_sync_detects_a_stale_non_trace_public_value(self):
        app, record, deployments = self.success()
        env = deployments["ops-service"]["spec"]["template"]["spec"]["containers"][1]["env"]
        next(item for item in env if item["name"] == "OPS_WEB_URL")["value"] = "stale"
        self.assertFalse(gitops.synced(app, record, deployments))

    def test_live_disabled_document_jobs_block_preflight_and_success(self):
        app, record, deployments = self.success()
        environment = deployments["core-service"]["spec"]["template"]["spec"]["containers"][0]["env"]
        next(item for item in environment if item["name"] == gitops.DOCUMENT_JOBS_FLAG)["value"] = "false"
        self.assertFalse(gitops.synced(app, record, deployments))
        with (
            patch.object(gitops, "connect"),
            patch.object(gitops, "kube", side_effect=lambda ns, *args: app if ns == "argocd" else deployments[args[1]]),
            patch.object(gitops.subprocess, "run") as run,
        ):
            with self.assertRaisesRegex(ValueError, "document jobs to be enabled"):
                gitops.preflight()
            run.assert_not_called()

    def test_adoption_rejects_wrong_cluster_selector_ownership_and_failed_release(self):
        for mutate in (
            lambda x: x.update(cluster="kind-govbiz"),
            lambda x: x["items"].pop(),
            lambda x: x["items"][0]["metadata"].update(
                annotations={"argocd.argoproj.io/tracking-id": "other"}
            ),
            lambda x: x["items"][0]["metadata"].update(
                annotations={"govbiz.io/release-in-progress": "old"}
            ),
            lambda x: x["items"][0]["spec"].update(selector={"matchLabels": {"other": "owner"}}),
            lambda x: x["items"][0]["spec"].update(replicas=0),
        ):
            runtime = self.runtime()
            mutate(runtime)
            with self.assertRaises(ValueError):
                gitops.application(runtime)

    def test_receipt_rejects_wrong_revision_registry_and_target(self):
        gitops.validate_record(self.record, self.sha, ENV)
        for mutate in (
            lambda r: r.update(sourceSha="c" * 40),
            lambda r: r.update(account="999999999999"),
            lambda r: r["images"].pop("evaluation-runner"),
            lambda r: r["images"].update({"core-service": "evil/image:latest"}),
        ):
            record = copy.deepcopy(self.record)
            mutate(record)
            with self.assertRaises(ValueError):
                gitops.validate_record(record, self.sha, ENV)

    def test_exact_revision_both_hooks_health_and_every_image_are_required(self):
        app, record, deployments = self.success()
        self.assertTrue(gitops.synced(app, record, deployments))
        for mutate in (
            lambda a, d: a["status"]["sync"].update(revision="c" * 40),
            lambda a, d: a["status"]["health"].update(status="Degraded"),
            lambda a, d: a["status"]["operationState"]["syncResult"]["resources"].pop(),
            lambda a, d: a.update(operation={"sync": {}}),
            lambda a, d: d["core-service"]["status"].update(observedGeneration=1),
            lambda a, d: d["ops-service"]["spec"]["template"]["spec"]["containers"][1].update(
                image="wrong"
            ),
            lambda a, d: d["evaluation-runner"]["spec"]["template"]["spec"]["containers"][0].update(
                image="wrong"
            ),
        ):
            app, record, deployments = self.success()
            mutate(app, deployments)
            self.assertFalse(gitops.synced(app, record, deployments))
        app["status"]["operationState"]["phase"] = "Failed"
        with self.assertRaisesRegex(ValueError, "Argo sync failed"):
            gitops.synced(app, record, deployments)

    def test_override_cannot_mask_the_tested_image(self):
        app, _, _ = self.success()
        item = patch_for(app, "core-service")
        item["patch"] = json.dumps(json.loads(item["patch"]) + [{
            "op": "add", "path": "/spec/template/spec/containers/0/image", "value": "old/image:latest",
        }])
        with self.assertRaisesRegex(ValueError, "overrides"):
            gitops.check_application(app)
        for override in ("images", "replicas", "components", "namespace", "namePrefix"):
            app, _, _ = self.success()
            app["spec"]["source"]["kustomize"] = {override: "spoofed"}
            with self.subTest(override=override), self.assertRaisesRegex(ValueError, "overrides"):
                gitops.check_application(app)
        app, _, _ = self.success()
        app["spec"]["syncPolicy"]["syncOptions"].append("Replace=true")
        with self.assertRaisesRegex(ValueError, "sync policy"):
            gitops.check_application(app)

    def test_eks_tags_are_immutable_and_rechecked_before_push(self):
        calls = []

        def git(root, *args):
            calls.append(args)
            return b""

        gate = Mock()
        with (
            patch.object(local_release, "git_bytes", side_effect=git),
            patch.object(local_release, "commit_tree", return_value="b" * 40),
        ):
            revision = gitops.publish_tag(
                self.root,
                gitops.Fork(gitops.release.SOURCE),
                self.sha,
                TAG,
                self.files,
                gate,
                tag_prefix=gitops.TAG_PREFIX,
            )
            self.assertEqual(revision, "b" * 40)
            gate.assert_called_once_with()
            self.assertEqual(calls[-1][-1], revision + ":refs/tags/" + TAG)
            self.assertNotIn("--force", calls[-1])
            calls.clear()
            gate.side_effect = ValueError("CI changed")
            with self.assertRaisesRegex(ValueError, "CI changed"):
                gitops.publish_tag(
                    self.root,
                    gitops.Fork(gitops.release.SOURCE),
                    self.sha,
                    TAG,
                    self.files,
                    gate,
                    tag_prefix=gitops.TAG_PREFIX,
                )
            self.assertFalse(any(c[0] == "push" for c in calls))
        with (
            patch.object(
                local_release, "git_bytes", return_value=("b" * 40 + "\trefs/tags/" + TAG).encode()
            ),
            patch.object(local_release, "tracked_files", return_value={"different": b"input"}),
            self.assertRaisesRegex(ValueError, "different contents"),
        ):
            gitops.publish_tag(
                self.root,
                gitops.Fork(gitops.release.SOURCE),
                self.sha,
                TAG,
                self.files,
                Mock(),
                tag_prefix=gitops.TAG_PREFIX,
            )

    def test_publication_rechecks_ci_ecr_and_installed_pvc_before_writing_receipt(self):
        env = {**ENV, "GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1"}
        for failure in (None, "ci", "ecr", "pvc"):
            app, _, deployments = self.success()
            if failure == "pvc":
                pod = deployments["evaluation-runner"]["spec"]["template"]["spec"]
                pod["volumes"][0]["persistentVolumeClaim"]["claimName"] = "changed-after-build"
            checks = 0

            def check(sha, *, evidence, failure=failure):
                nonlocal checks
                checks += 1
                evidence.append({"runId": 2 if failure == "ci" and checks == 2 else 1})

            def tag(root, fork, sha, name, files, recheck, *, tag_prefix):
                self.assertEqual(json.loads(files["source-checks.json"]), [{"runId": 1}])
                recheck()
                return "b" * 40

            with (
                self.subTest(failure=failure),
                tempfile.TemporaryDirectory() as temp,
                patch.dict(os.environ, env),
                patch.object(gitops, "ROOT", self.root),
                patch.object(gitops.release, "check", side_effect=check),
                patch.object(
                    gitops.release,
                    "digest",
                    return_value="sha256:" + ("c" if failure == "ecr" else "a") * 64,
                ),
                patch.object(gitops, "kube", side_effect=lambda ns, *args: (
                    app if ns == "argocd" else deployments[args[1]]
                )),
                patch.object(gitops, "bundle", return_value=dict(self.files)),
                patch.object(gitops, "publish_tag", side_effect=tag),
            ):
                path = Path(temp) / "receipt.json"
                path.write_text(json.dumps(self.record))
                if failure:
                    with self.assertRaisesRegex(
                        ValueError, {"ci": "CI evidence changed", "ecr": "ECR receipt differs",
                                     "pvc": "results PVC differs"}[failure]
                    ):
                        gitops.publish(self.sha, path)
                    self.assertEqual(json.loads(path.read_text()), self.record)
                else:
                    gitops.publish(self.sha, path)
                    self.assertEqual(json.loads(path.read_text())["gitopsRevision"], "b" * 40)

    def test_bootstrap_is_dispatch_only_and_rejects_any_live_workload(self):
        settings = self.scaling_settings()
        with patch.dict(os.environ, EKS_RELEASE_TARGET="bootstrap", GITHUB_EVENT_NAME="workflow_run"):
            with self.assertRaisesRegex(ValueError, "explicit dispatch"):
                gitops.bootstrap_release()
        with patch.dict(os.environ, EKS_RELEASE_TARGET="bootstrap", GITHUB_EVENT_NAME="workflow_dispatch"):
            for index in range(6):
                live = [None] * 6
                live[index] = {"metadata": {"name": "existing"}}
                with patch.object(gitops, "kube", side_effect=live), self.assertRaisesRegex(ValueError, "First release"):
                    gitops.check_installation(settings)
            with patch.object(gitops, "kube", return_value=None) as get:
                self.assertEqual(gitops.check_installation(settings), gitops.git_references(settings["runtime"]))
                self.assertEqual(get.call_count, 6)

    def test_bootstrap_waits_for_registration_then_verifies_exact_release(self):
        app, record, deployments = self.success()
        responses = [None, app] + [deployments[name] for _, name, _ in gitops.deploy.TARGETS]
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, ENV, EKS_RELEASE_TARGET="bootstrap", GITHUB_EVENT_NAME="workflow_dispatch"),
            patch.object(gitops, "ROOT", self.root),
            patch.object(gitops, "connect"),
            patch.object(gitops.release, "check") as ci,
            patch.object(gitops.release.gate, "api", return_value={"object": {"sha": self.sha}}),
            patch.object(gitops, "kube", side_effect=responses),
            patch.object(gitops, "time", Mock(monotonic=gitops.time.monotonic, sleep=Mock())) as clock,
        ):
            path = Path(tmp) / "receipt.json"
            path.write_text(json.dumps(record))
            gitops.wait(self.sha, path)
            clock.sleep.assert_called_once_with(15)
            self.assertEqual(ci.call_count, 2)

    def test_new_registration_rejects_hpa_drift_instead_of_rewriting_git(self):
        with self.assertRaisesRegex(ValueError, "sync policy"):
            gitops.application(settings=self.settings)
        settings = self.scaling_settings()
        expected = gitops.argo_units("eks", gitops.Fork(gitops.release.SOURCE).url)[gitops.NAME]
        self.assertEqual(gitops.application(settings=settings), list(expected))

    def test_first_install_uses_git_and_requires_all_five_workloads_absent(self):
        app = gitops.application(self.runtime(), self.settings)[1]
        self.assertEqual(app["spec"]["source"]["targetRevision"], ">=1.0.0 <2.0.0")
        with patch.object(gitops, "kube", side_effect=[app] + [None] * 5):
            self.assertEqual(gitops.check_installation(self.settings), gitops.check_application(app))
        with patch.object(gitops, "kube", side_effect=[app, {"kind": "Deployment"}] + [None] * 4):
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                gitops.check_installation(self.settings)
        app["status"] = {"history": [{"id": 1}]}
        with patch.object(gitops, "kube", side_effect=[app] + [None] * 5):
            with self.assertRaisesRegex(ValueError, "previous sync"):
                gitops.check_installation(self.settings)

    def test_missing_deployment_waits_but_read_errors_propagate(self):
        app, record, deployments = self.success()
        deployments["core-service"] = None
        self.assertFalse(gitops.synced(app, record, deployments))
        with patch.object(gitops.release, "run", return_value=Mock(stdout="")) as run:
            self.assertIsNone(gitops.kube("govbiz-msa", "deployment", "core-service"))
            self.assertIn("--ignore-not-found", run.call_args.args)
        with patch.object(gitops.release, "run", side_effect=subprocess.CalledProcessError(1, "kubectl")):
            with self.assertRaises(subprocess.CalledProcessError):
                gitops.kube("govbiz-msa", "deployment", "core-service")

    def test_preflight_refuses_legacy_codebuild_writer(self):
        app, _, _ = self.success()
        for result, ok in (
            (Mock(returncode=0, stdout="yes\n"), False),
            (Mock(returncode=1, stdout="no\n"), True),
            (Mock(returncode=1, stdout=""), False),
        ):
            with (
                patch.object(gitops, "connect"),
                patch.object(
                    gitops,
                    "kube",
                    side_effect=lambda ns, *args: (
                        app if ns == "argocd" else self.success()[2][args[1]]
                    ),
                ),
                patch.object(gitops.subprocess, "run", return_value=result),
            ):
                if ok:
                    gitops.preflight()
                else:
                    with self.assertRaises(ValueError):
                        gitops.preflight()

    def test_preflight_accepts_bounded_hpa_scaling_without_restarting_stopped_workloads(self):
        settings = self.scaling_settings()
        app, _, deployments = self.success(settings)
        core = deployments["core-service"]
        core["spec"]["replicas"] = 2
        for key in ("replicas", "readyReplicas", "updatedReplicas", "availableReplicas"):
            core["status"][key] = 2
        with (
            patch.object(gitops, "read_settings", return_value=settings),
            patch.object(gitops, "connect"),
            patch.object(
                gitops,
                "kube",
                side_effect=lambda namespace, *args: (
                    app if namespace == "argocd" else deployments[args[1]]
                ),
            ),
            patch.object(gitops.subprocess, "run", return_value=Mock(returncode=1, stdout="no\n")),
        ):
            gitops.preflight()
            core["status"]["readyReplicas"] = 1
            # HPA may still be provisioning capacity; final readiness belongs to wait().
            gitops.preflight()
            core["status"]["readyReplicas"] = 2
            core["spec"]["replicas"] = 0
            with self.assertRaisesRegex(ValueError, "stopped"):
                gitops.preflight()

    def test_timeout_and_superseded_main_do_not_report_success(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, ENV):
            _, record, _ = self.success()
            path = Path(temp) / "receipt.json"
            path.write_text(json.dumps(record))
            with (
                patch.object(gitops, "ROOT", self.root),
                patch.object(gitops, "connect"),
                patch.object(gitops.release, "check") as check,
            ):
                with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "ARGO_SYNC_TIMEOUT"):
                    gitops.wait(self.sha, path, timeout=0)
                check.side_effect = ValueError("Source superseded; deploy the latest tested main")
                with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, "SOURCE_SUPERSEDED"):
                    gitops.wait(self.sha, path)

    def wait_cli(self, *, check=None, kube=None, source=None, app=None, timeout=1200):
        ready_app, record, deployments = self.success()
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.dict(os.environ, ENV),
            patch.object(gitops, "ROOT", self.root),
            patch.object(gitops, "connect"),
            patch.object(gitops.release, "check", side_effect=check) as ci,
            patch.object(gitops.release.gate, "api", side_effect=source,
                         return_value={"object": {"sha": self.sha}}),
            patch.object(gitops, "kube", side_effect=kube or (
                lambda namespace, *args: (app or ready_app) if namespace == "argocd" else deployments[args[1]]
            )),
            patch.object(gitops, "time", Mock(monotonic=gitops.time.monotonic, sleep=Mock())) as clock,
            redirect_stdout(stdout), redirect_stderr(stderr),
        ):
            path = Path(temp) / "receipt.json"
            path.write_text(json.dumps(record))
            with patch.object(gitops, "main", side_effect=lambda: gitops.wait(self.sha, path, timeout)):
                result = gitops.cli()
            clock.sleep.assert_not_called()  # Do not intercept subprocess polling in the shared time module.
        return result, stdout.getvalue(), stderr.getvalue(), ci.call_count

    def test_final_ci_rate_limit_is_distinct_from_successful_argo_sync(self):
        secret = "private-credential-must-not-appear"
        error = subprocess.CalledProcessError(
            1, ["gh", "api", "private-url?token=" + secret],
            output=secret, stderr="gh: API rate limit exceeded " + secret + " (HTTP 403)",
        )
        result, stdout, stderr, calls = self.wait_cli(check=[None, error])
        self.assertEqual(result, 1)
        self.assertEqual(calls, 2)
        self.assertEqual(json.loads(stdout), {
            "event": "eks_gitops_checkpoint", "stage": "wait.argo_verified",
        })
        self.assertEqual(json.loads(stderr), {
            "event": "eks_gitops_error", "stage": "wait.final_ci",
            "error_type": "CalledProcessError", "code": "RATE_LIMITED",
            "tool": "gh", "exit_code": 1, "http_status": 403,
        })
        self.assertNotIn(secret, stdout + stderr)
        self.assertNotIn("all five Deployments succeeded", stdout)

    def test_github_query_and_changed_main_stop_before_success(self):
        for error, code, error_type in (
            (subprocess.CalledProcessError(1, ["gh", "api"], stderr="gh: unavailable (HTTP 503)"),
             "REMOTE_SERVER_ERROR", "CalledProcessError"),
            (lambda _: {"object": {"sha": "c" * 40}}, "SOURCE_SUPERSEDED", "ValueError"),
        ):
            with self.subTest(code=code):
                result, stdout, stderr, calls = self.wait_cli(source=error)
                diagnostic = json.loads(stderr)
                self.assertEqual((result, calls, stdout), (1, 1, ""))
                self.assertEqual(diagnostic["stage"], "wait.source")
                self.assertEqual(diagnostic["code"], code)
                self.assertEqual(diagnostic["error_type"], error_type)

    def test_kubernetes_errors_identify_the_resource_without_command_output(self):
        app, _, deployments = self.success()
        secret = "private-runtime-value"
        for target, error, stage, code in (
            ("govbiz-eks", subprocess.CalledProcessError(
                1, ["kubectl", "get", "application", secret], output=secret,
                stderr="Error from server (Forbidden): " + secret,
            ), "wait.application", "ACCESS_DENIED"),
            ("core-service", subprocess.TimeoutExpired(
                ["kubectl", "get", "deployment", secret], 20, output=secret, stderr=secret,
            ), "wait.deployment", "COMMAND_TIMEOUT"),
        ):
            def kube(namespace, *args):
                if args[1] == target:
                    raise error
                return app if namespace == "argocd" else deployments[args[1]]

            with self.subTest(resource=target):
                result, stdout, stderr, calls = self.wait_cli(kube=kube)
                diagnostic = json.loads(stderr)
                self.assertEqual((result, calls, stdout), (1, 1, ""))
                self.assertEqual(diagnostic["stage"], stage)
                self.assertEqual(diagnostic["resource"], target)
                self.assertEqual(diagnostic["code"], code)
                self.assertNotIn(secret, stderr)

    def test_argo_failure_and_timeout_remain_failed_and_skip_final_ci(self):
        app, _, _ = self.success()
        app["status"]["operationState"]["phase"] = "Failed"
        app["status"]["operationState"]["message"] = "secret-in-hook-error"
        for options, stage, code in (
            ({"app": app}, "wait.verify", "ARGO_SYNC_FAILED"),
            ({"timeout": 0}, "wait.timeout", "ARGO_SYNC_TIMEOUT"),
        ):
            with self.subTest(code=code):
                result, stdout, stderr, calls = self.wait_cli(**options)
                diagnostic = json.loads(stderr)
                self.assertEqual((result, calls, stdout), (1, 1, ""))
                self.assertEqual((diagnostic["stage"], diagnostic["code"]), (stage, code))
                self.assertNotIn("secret-in-hook-error", stderr)

    def test_success_still_requires_final_ci_and_reports_a_checkpoint(self):
        result, stdout, stderr, calls = self.wait_cli()
        self.assertEqual((result, stderr, calls), (0, "", 2))
        self.assertEqual(json.loads(stdout.splitlines()[0])["stage"], "wait.argo_verified")
        self.assertIn("all five Deployments succeeded", stdout)

    def test_ci_policy_rejection_at_either_gate_cannot_report_success(self):
        error = ValueError("Required CI is not ready: ci_run_changed:infra-ci.yml")
        for effects, stage in (([error], "wait.initial_ci"), ([None, error], "wait.final_ci")):
            with self.subTest(stage=stage):
                result, stdout, stderr, calls = self.wait_cli(check=effects)
                diagnostic = json.loads(stderr)
                self.assertEqual((result, calls), (1, len(effects)))
                self.assertEqual(diagnostic["stage"], stage)
                self.assertEqual(diagnostic["code"], "REQUIRED_CI_NOT_READY")
                self.assertEqual(diagnostic["reason"], "ci_run_changed")
                self.assertEqual(diagnostic["workflow"], "infra-ci.yml")
                self.assertNotIn("all five Deployments succeeded", stdout)


class EksGitOpsDiagnosticRedactionTests(unittest.TestCase):
    def test_unexpected_failure_outside_a_stage_is_also_redacted(self):
        stderr = io.StringIO()
        with patch.object(gitops, "main", side_effect=RuntimeError("private-secret")), redirect_stderr(stderr):
            self.assertEqual(gitops.cli(), 1)
        self.assertEqual(json.loads(stderr.getvalue()), {
            "event": "eks_gitops_error", "stage": "cli",
            "error_type": "RuntimeError", "code": "UNEXPECTED_ERROR",
        })

    def test_raw_errors_never_escape_the_cli_and_nested_stages_keep_the_origin(self):
        secret = "private-value\n::error::injected-message"
        for error, code in (
            (ValueError(secret), "VALIDATION_REJECTED"),
            (KeyError(secret), "MISSING_FIELD"),
            (TypeError(secret), "INVALID_TYPE"),
            (RuntimeError(secret), "UNEXPECTED_ERROR"),
            (PermissionError(13, secret, secret), "OS_ERROR"),
            (json.JSONDecodeError(secret, secret, 0), "INVALID_JSON"),
            (yaml.YAMLError(secret), "INVALID_YAML"),
            (subprocess.CalledProcessError(1, ["kubectl", secret], output=secret, stderr=secret),
             "COMMAND_FAILED"),
        ):
            def fail():
                with gitops.diagnostic_stage("wait"):
                    with gitops.diagnostic_stage("wait.settings"):
                        raise error

            stdout, stderr = io.StringIO(), io.StringIO()
            with self.subTest(code=code), patch.object(gitops, "main", side_effect=fail), redirect_stdout(stdout), redirect_stderr(stderr):
                self.assertEqual(gitops.cli(), 1)
            diagnostic = json.loads(stderr.getvalue())
            self.assertEqual(diagnostic["stage"], "wait.settings")
            self.assertEqual(diagnostic["code"], code)
            self.assertEqual(stdout.getvalue(), "")
            self.assertNotIn(secret, stderr.getvalue())
            self.assertNotIn("injected-message", stderr.getvalue())
            self.assertNotIn("Traceback", stderr.getvalue())

    def test_http_status_and_ci_reasons_are_allowlisted(self):
        for status, code in ((401, "ACCESS_DENIED"), (403, "ACCESS_DENIED"),
                             (429, "RATE_LIMITED"), (500, "REMOTE_SERVER_ERROR"),
                             (404, "HTTP_ERROR")):
            error = subprocess.CalledProcessError(
                1, ["gh", "api", "private"], stderr=f"gh: private details (HTTP {status})".encode(),
            )
            diagnostic = gitops.failure_diagnostic("wait.final_ci", error)
            self.assertEqual((diagnostic["http_status"], diagnostic["code"]), (status, code))
            self.assertNotIn("private", json.dumps(diagnostic))
        for reason, visible in (("ci_run_changed:infra-ci.yml", True),
                                ("private:infra-ci.yml", False),
                                ("ci_run_changed:private-secret", False)):
            diagnostic = gitops.failure_diagnostic(
                "wait.final_ci", ValueError("Required CI is not ready: " + reason),
            )
            self.assertEqual(diagnostic["code"], "REQUIRED_CI_NOT_READY")
            self.assertEqual("workflow" in diagnostic, visible)
            self.assertNotIn("private", json.dumps(diagnostic))

    def test_real_cli_rejects_invalid_private_receipt_without_a_traceback(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "private-receipt.json"
            path.write_text("private-secret-invalid-json")
            result = subprocess.run(
                [sys.executable, "-B", str(ROOT / "infrastructure/eks/scripts/gitops.py"),
                 "wait", "--sha", "a" * 40, "--receipt", str(path)],
                text=True, capture_output=True, timeout=10,
            )
        self.assertEqual(result.returncode, 1)
        diagnostic = json.loads(result.stderr)
        self.assertEqual((diagnostic["stage"], diagnostic["code"]), ("wait.receipt", "INVALID_JSON"))
        self.assertEqual(result.stdout, "")
        self.assertNotIn("private-secret", result.stderr)
        self.assertNotIn(str(path), result.stderr)


class EksArgoDashboardTests(unittest.TestCase):
    def setUp(self):
        manifest = ROOT / "infrastructure/eks/cluster/argocd-dashboard.yaml"
        self.rows = list(yaml.safe_load_all(manifest.read_text(encoding="utf-8")))
        self.resources = {row["kind"]: row for row in self.rows}

    def test_installation_cannot_overwrite_core_or_application_resources(self):
        server_kinds = {
            "ServiceAccount",
            "Role",
            "RoleBinding",
            "ClusterRole",
            "ClusterRoleBinding",
            "Deployment",
            "Service",
        }
        expected = {(kind, "argocd-server") for kind in server_kinds}
        expected.add(("NetworkPolicy", "argocd-server-ingress"))
        self.assertEqual(len(self.rows), len(expected))
        self.assertEqual(
            {(row["kind"], row["metadata"]["name"]) for row in self.rows}, expected
        )
        for row in self.rows:
            if row["kind"] not in {"ClusterRole", "ClusterRoleBinding"}:
                self.assertEqual(row["metadata"]["namespace"], "argocd")
        for kind in ("RoleBinding", "ClusterRoleBinding"):
            self.assertEqual(
                self.resources[kind]["subjects"],
                [{"kind": "ServiceAccount", "name": "argocd-server", "namespace": "argocd"}],
            )

    def test_dashboard_requires_authentication_and_private_tls_access(self):
        deployment = self.resources["Deployment"]
        pod = deployment["spec"]["template"]["spec"]
        container = pod["containers"][0]
        self.assertEqual(
            container["args"],
            ["/usr/local/bin/argocd-server", "--insecure=false", "--disable-auth=false", "--rootpath=/argocd"],
        )
        self.assertEqual(pod["serviceAccountName"], "argocd-server")
        self.assertFalse(pod.get("hostNetwork"))
        self.assertTrue(all("hostPort" not in port for port in container["ports"]))
        service = self.resources["Service"]["spec"]
        self.assertEqual(service["type"], "ClusterIP")
        self.assertNotIn("externalIPs", service)
        self.assertEqual(service["ports"], [{"name": "https", "port": 8080, "protocol": "TCP", "targetPort": 8080}])
        self.assertTrue(all("nodePort" not in port for port in service["ports"]))
        policy = self.resources["NetworkPolicy"]["spec"]
        self.assertEqual(policy["podSelector"]["matchLabels"], service["selector"])
        self.assertEqual(
            service["selector"]["app.kubernetes.io/name"],
            deployment["spec"]["template"]["metadata"]["labels"]["app.kubernetes.io/name"],
        )
        self.assertEqual(policy["policyTypes"], ["Ingress"])
        self.assertEqual(policy["ingress"], [{
            "from": [{
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "govbiz-msa"}},
                "podSelector": {"matchLabels": {"app.kubernetes.io/name": "api-gateway"}},
            }],
            "ports": [{"protocol": "TCP", "port": 8080}],
        }])
        self.assertNotIn("egress", policy)

    def test_server_reuses_redis_and_fits_the_existing_observability_pool(self):
        deployment = self.resources["Deployment"]["spec"]
        pod = deployment["template"]["spec"]
        self.assertEqual(deployment["replicas"], 1)
        self.assertEqual(deployment["strategy"]["rollingUpdate"]["maxSurge"], 0)
        self.assertEqual(deployment["strategy"]["rollingUpdate"]["maxUnavailable"], 1)
        self.assertEqual(pod["nodeSelector"]["govbiz.io/workload-pool"], "observability")
        self.assertEqual(len(pod["containers"]), 1)
        self.assertFalse(pod.get("initContainers"))
        container = pod["containers"][0]
        self.assertEqual(container["image"], "quay.io/argoproj/argocd:v3.5.3")
        self.assertEqual(container["resources"]["requests"], {"cpu": "50m", "memory": "128Mi"})
        self.assertEqual(container["resources"]["limits"], {"cpu": "500m", "memory": "384Mi"})
        redis = next(env for env in container["env"] if env["name"] == "REDIS_PASSWORD")
        self.assertEqual(
            redis["valueFrom"]["secretKeyRef"], {"key": "auth", "name": "argocd-redis"}
        )


if __name__ == "__main__":
    unittest.main()
