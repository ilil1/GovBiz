"""Local auto-sync: source provenance, rendering, preservation and publication guards."""

import copy
import io
import json
import shutil
from contextlib import redirect_stdout
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from infrastructure.gitops.scripts.release.app_manifests import check_runner, git_references
from test_legacy_overlay import runtime_overlay
from infrastructure.gitops.scripts.release import local_release as release
import yaml
from infrastructure.gitops.scripts.release.deployment import commit_tree
from infrastructure.gitops.scripts.release.publication_inputs import git_bytes
from repository import Fork

FORK = Fork("ilil1/GovBiz")
TAG = "govbiz-local/v1.123.1"


class FreeOpsRuntimePolicyTests(unittest.TestCase):
    def test_common_literals_live_only_in_base_and_overlays_own_resources(self):
        root = release.ROOT / release.APP_PATH
        local = release.local_settings(release.ROOT)
        eks = release.runtime_settings(release.build(root / "overlays/eks"), "eks")["runtime"]
        live = eks[release.RUNNER]["env"]["LLMOPS_LIVE_ENABLED"] == "true"
        for name, config in eks.items():
            base = yaml.safe_load((root / "base" / name / "deployment.yaml").read_text())
            container = base["spec"]["template"]["spec"]["containers"][0]
            common = {e["name"]: e["value"] for e in container["env"] if "value" in e}
            if live and name in ("ops-service", release.RUNNER):
                self.assertEqual(common.pop("LLMOPS_LIVE_ENABLED"), "false")
                if name == "ops-service":
                    self.assertEqual(common.pop("LLMOPS_LIVE_FORCE_DISABLED"), "true")
            self.assertEqual(common, dict(config["env"].items() & local[name]["env"].items()))
            self.assertNotIn("resources", container)
            self.assertNotIn("secretKeyRef", str(base))
            self.assertNotIn("claimName", str(base))
            extras = {"RABBITMQ_PASSWORD"}
            if live and name == release.RUNNER:
                extras.add("OPENAI_API_KEY")
            self.assertEqual([e for e in config["references"] if e["name"] not in extras],
                             local[name]["references"])
        self.assertEqual(sum(len(c["references"]) for c in eks.values()), 27 + int(live))
        for settings in (local, eks):
            self.assertEqual(settings[release.RUNNER]["existingClaim"], "restored-results")
        for profile, settings in (("local", local), ("eks", eks)):
            overlay = root / "overlays" / profile
            config = yaml.safe_load((overlay / "kustomization.yaml").read_text())
            services = {Path(r).name for r in config["resources"] if r.startswith("../../base/")}
            patches = [p["path"] for p in config["patches"]]
            if profile == "local":
                self.assertIn("evaluation-runner", config["resources"])
                runner = yaml.safe_load((overlay / "evaluation-runner/kustomization.yaml").read_text())
                self.assertEqual(runner["resources"], ["../../../base/evaluation-runner"])
                services.add("evaluation-runner")
                patches.extend("evaluation-runner/" + p["path"] for p in runner["patches"])
            self.assertEqual(services, set(settings))
            self.assertCountEqual(
                patches,
                [f"{name}/deployment-patch.yaml" for name in services],
            )
            for name in services:
                patch = yaml.safe_load((overlay / name / "deployment-patch.yaml").read_text())
                self.assertEqual(patch["kind"], "Deployment")
                self.assertEqual(patch["metadata"]["name"], name)
                for c in patch["spec"]["template"]["spec"]["containers"]:
                    for entry in c.get("env", []):
                        if "value" in entry:
                            key = entry["name"]
                            self.assertNotEqual(local[name]["env"].get(key), eks[name]["env"].get(key))

    def test_eks_overlay_drives_resources_and_hpa_without_script_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(release.ROOT / release.APP_PATH, root / release.APP_PATH)
            overlay = root / release.APP_PATH / "overlays/eks"
            storage = overlay / "evaluation-runner/deployment-patch.yaml"
            storage.write_text(storage.read_text().replace("restored-results", "eks-results"))
            path = overlay / "ops-service/deployment-patch.yaml"
            ops = yaml.safe_load(path.read_text())
            ops["spec"]["template"]["spec"]["containers"][0]["resources"]["requests"]["memory"] = "192Mi"
            path.write_text(yaml.safe_dump(ops))
            path = overlay / "core-service/hpa.yaml"
            hpa = yaml.safe_load(path.read_text())
            hpa["spec"]["maxReplicas"] = 5
            hpa["spec"]["metrics"][0]["containerResource"]["target"]["averageUtilization"] = 65
            path.write_text(yaml.safe_dump(hpa))
            images = {name: "example.org/" + name + "@sha256:" + "a" * 64
                      for name in release.WORKLOADS if name != "web"}
            apps, settings = release.render_apps(root, "eks", images)
            self.assertEqual(settings["runtime"][release.RUNNER]["existingClaim"], "eks-results")
            self.assertEqual(release.local_settings(root)[release.RUNNER]["existingClaim"], "restored-results")
            self.assertEqual(settings["services"]["core-service"]["autoscaling"], {
                "enabled": True, "minReplicas": 2, "maxReplicas": 5, "targetCPUUtilizationPercentage": 65,
            })
            for row in apps["ops-service"]:
                if row["kind"] in ("Deployment", "Job"):
                    for c in row["spec"]["template"]["spec"]["containers"]:
                        self.assertEqual(c["resources"]["requests"]["memory"], "192Mi")

    def test_overlay_rejects_inline_credentials_and_unresolved_claims(self):
        rows = release.build(release.ROOT / release.APP_PATH / "overlays/eks")
        runner = next(row for row in rows if row["kind"] == "Deployment"
                      and row["metadata"]["name"] == release.RUNNER)
        pod = runner["spec"]["template"]["spec"]
        pvc = pod["volumes"][0]["persistentVolumeClaim"]
        for claim in ("", "results-claim-required", "not valid"):
            pvc["claimName"] = claim
            with self.assertRaisesRegex(ValueError, "results PVC"):
                release.runtime_settings(rows, "eks")
        pvc["claimName"] = "restored-results"
        entry = next(e for e in pod["containers"][0]["env"] if "valueFrom" in e)
        entry.pop("valueFrom")
        entry["value"] = "placeholder"
        with self.assertRaisesRegex(ValueError, "public string"):
            release.runtime_settings(rows, "eks")

    def test_local_bundle_reuses_the_stopped_runner_without_adding_prefect(self):
        local = release.ROOT / release.APP_PATH / "overlays/local"
        standalone = release.build(local / "evaluation-runner")
        combined = release.build(local)
        self.assertFalse(any(r["metadata"]["name"] == "prefect" for r in combined))
        for row in standalone:
            if row["kind"] == "Deployment":
                self.assertEqual(row["spec"]["replicas"], 0)
                row["spec"]["replicas"] = 1
            self.assertIn(row, combined)

    def test_runner_uses_one_existing_volume_and_preserves_internal_peers(self):
        base = release.ROOT / release.APP_PATH / "base/evaluation-runner"
        runner = next(r for r in release.build(release.ROOT / release.APP_PATH / "overlays/local")
                      if r["kind"] == "Deployment" and r["metadata"]["name"] == release.RUNNER)
        policy = yaml.safe_load((base / "network-policy.yaml").read_text())
        check_runner(runner, policy)
        for change in (
            lambda s: s.update(replicas=2),
            lambda s: s["template"]["spec"]["volumes"][0]["persistentVolumeClaim"].pop("claimName"),
            lambda s: s["template"]["spec"]["volumes"].append({"persistentVolumeClaim": {}}),
            lambda s: s["template"]["spec"]["containers"][0].update(volumeMounts=[]),
        ):
            row = copy.deepcopy(runner)
            change(row["spec"])
            with self.assertRaisesRegex(ValueError, "one writer"):
                check_runner(row, policy)
        policy["spec"]["egress"].pop()
        with self.assertRaisesRegex(ValueError, "network peers"):
            check_runner(runner, policy)

    def test_ops_adoption_requires_force_disabled(self):
        def deployment(name, env):
            names = [name, "ops-sync"] if name == "ops-service" else [name]
            pod = {
                "containers": [{"name": item, "env": copy.deepcopy(env)} for item in names],
                "nodeSelector": {"purpose": "evaluation"},
            }
            if name == release.RUNNER:
                pod["volumes"] = [{"name": "data", "persistentVolumeClaim": {"claimName": "results"}}]
            namespace = "govbiz-msa" if name == "ops-service" else "govbiz-evaluation"
            return {"kind": "Deployment", "metadata": {"name": name, "namespace": namespace},
                    "spec": {"replicas": 1, "template": {"spec": pod}}}

        flags = [{"name": "LLMOPS_LIVE_ENABLED", "value": "false"},
                 {"name": "LLMOPS_LIVE_FORCE_DISABLED", "value": "true"}]
        runner_env = [{"name": "LLMOPS_OPS_API_URL",
                       "value": "http://ops-service.govbiz-msa.svc.cluster.local:8000"},
                      {"name": "LANGFUSE_BASE_URL", "value": release.LANGFUSE_ORIGIN}]
        runtime = {"items": [deployment("ops-service", flags),
                             deployment(release.RUNNER, runner_env)]}
        workloads = ("ops-service", release.RUNNER)
        self.assertTrue(release.runtime_values(runtime, workloads))
        extra = copy.deepcopy(runtime)
        extra["items"][0]["spec"]["template"]["spec"]["volumes"] = [
            {"name": "data", "persistentVolumeClaim": {"claimName": "unmanaged"}}
        ]
        with self.assertRaisesRegex(ValueError, "volumes"):
            release.runtime_values(extra, workloads)
        for value in (None, "false"):
            with self.subTest(value=value):
                unsafe = copy.deepcopy(runtime)
                for container in unsafe["items"][0]["spec"]["template"]["spec"]["containers"]:
                    container["env"] = [item for item in container["env"]
                                        if item["name"] != "LLMOPS_LIVE_FORCE_DISABLED"]
                    if value is not None:
                        container["env"].append({"name": "LLMOPS_LIVE_FORCE_DISABLED", "value": value})
                with self.assertRaisesRegex(ValueError, "free evaluation profile"):
                    release.runtime_values(unsafe, workloads)


class LocalRegistrationTests(unittest.TestCase):
    def test_register_uses_live_references_and_server_preview_only(self):
        preview = subprocess.check_output(["kubectl", "kustomize", str(release.LOCAL_SERVICES)])
        base = ["kubectl", "--context", "kind-local"]
        create = base + ["-n", "argocd", "create", "-k", str(release.LOCAL_SERVICES)]
        with (patch("sys.argv", ["local_release", "register", "--context", "kind-local"]),
              patch.object(release, "from_origin", return_value=FORK),
              patch.object(release, "argo_units", side_effect=AssertionError("Unexpected YAML scan")),
              patch.object(release, "validate_local_references") as validate,
              patch.object(subprocess, "check_output", side_effect=[b'{"items":[]}', preview]) as read,
              patch.object(subprocess, "run") as write):
            release.main()
            validate.assert_called_once_with({"items": []})
            self.assertEqual([c.args[0] for c in read.call_args_list], [
                base + ["get", "deployments", "-A", "-o", "json"], create + ["--dry-run=server", "-o", "yaml"]])
            write.assert_called_once_with(create, check=True)

    def test_registration_stops_before_writing_on_conflict_or_invalid_references(self):
        preview = subprocess.check_output(["kubectl", "kustomize", str(release.LOCAL_SERVICES)])
        for result in (subprocess.CalledProcessError(1, "kubectl"),
                       preview.replace(FORK.url.encode(), b"other"),
                       preview.replace(b"FailOnSharedResource=true", b"FailOnSharedResource=false"),
                       preview.replace(b"govbiz-local", b"govbiz-eks")):
            with (patch.object(release, "validate_local_references"),
                  patch.object(subprocess, "check_output", side_effect=[b"{}", result]),
                  patch.object(subprocess, "run") as write,
                  self.assertRaises((ValueError, subprocess.CalledProcessError))):
                release.register_local(FORK, "kind-local")
            write.assert_not_called()
        with (patch.object(release, "validate_local_references", side_effect=ValueError("PVC mismatch")),
              patch.object(subprocess, "check_output", return_value=b"{}") as read,
              patch.object(subprocess, "run") as write, self.assertRaisesRegex(ValueError, "PVC mismatch")):
            release.register_local(FORK, "kind-local")
        self.assertEqual(read.call_count, 1)
        write.assert_not_called()


class LocalReleaseTests(unittest.TestCase):
    def test_local_registration_directory_only_contains_the_local_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp) / "runtime.json"
            runtime.write_text("{}")
            argv = ["local_release", "application", "--runtime", str(runtime), "--print-path"]
            output = io.StringIO()
            with (patch("sys.argv", argv), patch.object(release, "from_origin", return_value=FORK),
                  patch.object(release, "argo_units", side_effect=AssertionError("Unexpected YAML scan")),
                  patch.object(release, "validate_local_references") as validate, redirect_stdout(output)):
                release.main()
                validate.assert_called_once_with({})
            directory = Path(output.getvalue().strip())
            self.assertEqual(directory, release.ARGO / "applications/local/services")
            rows = list(yaml.safe_load_all(subprocess.check_output(["kubectl", "kustomize", str(directory)])))
            self.assertEqual([row["kind"] for row in rows], ["AppProject", "Application"])
            self.assertEqual([row["metadata"]["name"] for row in rows], ["govbiz-local"] * 2)
            self.assertEqual(rows[1]["spec"]["source"]["tagPrefix"], release.TAG_PREFIX)

    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        cls.root = Path(cls.directory.name)
        git_bytes(cls.root, "init", "--quiet")
        files = {"infrastructure/release/policy.txt": b"fixture"}
        for source in release.SOURCE_PATHS:
            path = release.ROOT / source
            for item in [path] if path.is_file() else path.rglob("*"):
                if item.is_file():
                    files[item.relative_to(release.ROOT).as_posix()] = item.read_bytes()
        for name in release.SERVICES:
            files[f"backend/{name}/source.txt"] = name.encode()
        files["evaluation/answer-history/fixture.json"] = b"{}"
        tree_paths = {
            "packages/govbiz-ai-runtime", "packages/govbiz-evaluation-contracts",
            "llm-evaluation-pipelines/orchestration", "llm-evaluation-pipelines/engine",
            "frontend/web",
            "frontend/packages/shared",
        }
        for path in (*release.RUNNER_PATHS, *release.WEB_PATHS):
            files[path + "/fixture.txt" if path in tree_paths else path] = b"fixture"
        files[release.RUNNER_RELEASE] = b"fixture"
        cls.sha = commit_tree(cls.root, files)
        git_bytes(cls.root, "update-ref", "HEAD", cls.sha)
        publisher = cls.git_identity("infrastructure/release")
        cls.receipts = {}
        for name in release.COMPONENTS:
            if name in release.SERVICES and name not in release.SERVICE_PATHS:
                tree = cls.git_identity("backend/" + name)
                key = release.input_key(tree, publisher)
                source = {"schemaVersion": 2, "sourceTree": tree}
            else:
                paths = release.SERVICE_PATHS.get(
                    name, release.RUNNER_PATHS if name == release.RUNNER else release.WEB_PATHS
                )
                inputs = {path: cls.git_identity(path) for path in paths}
                key = release.workspace_input_key(name, inputs, publisher)
                source = {
                    "schemaVersion": 5 if name in release.SERVICE_PATHS else 3 if name == release.RUNNER else 4,
                    "sourceInputs": inputs,
                    "publisherTree": publisher,
                }
                if name == release.RUNNER:
                    source["executionReleaseSha256"] = release.digest(b"fixture")
                elif name == release.WEB:
                    source["webMode"] = release.WEB_MODE
            cls.receipts[name] = {
                **source,
                "service": name,
                "repository": FORK.image(name),
                "digest": "sha256:" + "a" * 64,
                "visibility": "public",
                "verifiedRevision": cls.sha,
                "inputKey": key,
                "tag": "src-" + key,
                "platform": "linux/amd64",
            }

    @classmethod
    def git_identity(cls, path):
        return git_bytes(cls.root, "rev-parse", cls.sha + ":" + path).decode().strip()

    def test_provenance_rejects_wrong_source_policy_visibility_and_workspace_inputs(
        self,
    ):
        for name, receipt in self.receipts.items():
            self.assertEqual(
                release.validate_receipt(self.root, FORK, self.sha, name, receipt),
                receipt,
            )
            for key, value in (
                ("verifiedRevision", "b" * 40),
                ("visibility", "private"),
                ("inputKey", "b" * 64),
                ("repository", "ghcr.io/other/image"),
            ):
                with self.subTest(name=name, key=key), self.assertRaises(ValueError):
                    release.validate_receipt(
                        self.root, FORK, self.sha, name, receipt | {key: value}
                    )
        for name in (release.WEB, release.RUNNER, *release.SERVICE_PATHS):
            with self.assertRaises(ValueError):
                release.validate_receipt(
                    self.root,
                    FORK,
                    self.sha,
                    name,
                    self.receipts[name] | {"sourceInputs": {}},
                )

    def test_archive_identity_checksum_attempt_and_completeness(self):
        artifacts, payloads = [], {}
        for index, (name, receipt) in enumerate(self.receipts.items(), 1):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w") as archive:
                archive.writestr(name + ".json", json.dumps(receipt))
            payloads[index] = stream.getvalue()
            artifacts.append(
                {
                    "id": index,
                    "name": "local-receipt-1-" + name,
                    "expired": False,
                    "size_in_bytes": len(payloads[index]),
                    "digest": "sha256:" + release.digest(payloads[index]),
                    "workflow_run": {
                        "id": 123,
                        "head_sha": self.sha,
                        "head_branch": "main",
                        "repository_id": 77,
                        "head_repository_id": 77,
                    },
                }
            )
        run = {
            "id": 123,
            "run_attempt": 1,
            "path": release.WORKFLOW,
            "event": "workflow_run",
            "head_sha": self.sha,
            "head_branch": "main",
            "repository": {"id": 77, "full_name": FORK.repository},
            "head_repository": {"full_name": FORK.repository},
        }

        def get(path, binary=False):
            if binary:
                return payloads[int(path.split("/")[-2])]
            return (
                {"total_count": len(artifacts), "artifacts": artifacts}
                if "/artifacts?" in path
                else run
            )

        self.assertEqual(
            release.receipts_for_run(self.root, FORK, self.sha, 123, 1, get),
            self.receipts,
        )
        for field, value in (
            ("digest", "sha256:" + "0" * 64),
            ("expired", True),
            ("name", "local-receipt-2-core-service"),
        ):
            before = copy.deepcopy(artifacts)
            artifacts[0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                release.receipts_for_run(self.root, FORK, self.sha, 123, 1, get)
            artifacts[:] = before
        with self.assertRaises(ValueError):
            release.receipts_for_run(self.root, FORK, self.sha, 123, 2, get)

    def rendered(self):
        self.assertIsNotNone(shutil.which("kubectl"), "kubectl is required")
        return release.bundle(self.root, FORK, self.sha, TAG, self.receipts)

    def test_real_kustomize_bundle_covers_all_images_and_bounds_hooks_without_data_ownership(
        self,
    ):
        files = self.rendered()
        objects = release.render_release(files)
        self.assertEqual(
            {row["kind"] for row in objects},
            {"Deployment", "Service", "Job", "NetworkPolicy"},
        )
        self.assertEqual(
            {row["metadata"]["name"] for row in objects if row["kind"] == "Deployment"},
            set(release.WORKLOADS),
        )
        jobs = [row for row in objects if row["kind"] == "Job"]
        self.assertEqual(
            {j["metadata"]["annotations"]["argocd.argoproj.io/hook"] for j in jobs},
            {"PreSync", "PostSync"},
        )
        for job in jobs:
            pod = job["spec"]["template"]["spec"]
            self.assertEqual(pod["containers"][0]["command"][-2:], ["--release", TAG])
            self.assertFalse(pod["automountServiceAccountToken"])
        for row in objects:
            if row["kind"] != "Deployment":
                continue
            name = row["metadata"]["name"]
            if name == "ops-service":
                for container in row["spec"]["template"]["spec"]["containers"]:
                    env = {item["name"]: item.get("value") for item in container["env"]}
                    self.assertEqual(env["LLMOPS_LIVE_FORCE_DISABLED"], "true")
                    self.assertEqual(env["LLMOPS_LIVE_ENABLED"], "false")
                    self.assertEqual(env["LLMOPS_SCHEDULES_ENABLED"], "false")
            receipt = self.receipts[name]
            self.assertEqual(
                row["spec"]["template"]["spec"]["containers"][0]["image"],
                receipt["repository"] + "@" + receipt["digest"],
            )
        runtime = {
            "items": copy.deepcopy(
                [row for row in objects if row["kind"] == "Deployment"]
            )
        }
        for row in runtime["items"]:
            pod = row["spec"]["template"]["spec"]
            for container in pod["containers"]:
                container["image"] = "old-runtime-image:kept-out-of-values"
                for key in release.PROMPT_ENV.get(row["metadata"]["name"], ()):
                    next(entry for entry in container["env"] if entry["name"] == key)["value"] = "false"
        for name in ("core-service", release.RUNNER):
            changed = copy.deepcopy(runtime)
            pod = next(r for r in changed["items"] if r["metadata"]["name"] == name)["spec"]["template"]["spec"]
            if name == release.RUNNER:
                pod["volumes"][0]["persistentVolumeClaim"]["claimName"] = "other-results"
            else:
                pod["containers"][0]["env"].append(
                    {"name": "CUSTOM_LOCAL_SETTING", "valueFrom": {"secretKeyRef": {"name": "local", "key": "test"}}}
                )
            with self.assertRaisesRegex(ValueError, "Secret references or results PVC"):
                release.application(FORK, changed)
        project, app = release.application(FORK, runtime)
        self.assertEqual(project["spec"]["clusterResourceWhitelist"], [])
        self.assertEqual({entry["kind"] for entry in project["spec"]["namespaceResourceWhitelist"]},
                         {"Deployment", "Service", "NetworkPolicy", "Job"})
        self.assertEqual(project["spec"]["sourceRepos"], [FORK.url])
        self.assertTrue(app["spec"]["syncPolicy"]["automated"]["enabled"])
        self.assertFalse(app["spec"]["syncPolicy"]["automated"]["prune"])
        self.assertEqual(app["spec"]["source"]["tagPrefix"], release.TAG_PREFIX)
        self.assertNotIn("helm", app["spec"]["source"])
        self.assertNotIn("release/Chart.yaml", files)
        self.assertIn("release/kustomization.yaml", files)
        self.assertNotIn("kustomize", app["spec"]["source"])
        self.assertNotIn(b"old-runtime-image", b"".join(files.values()))
        self.assertIn(b"claimName: restored-results", files["release/evaluation-runner.yaml"])
        values = git_references(release.local_settings(release.ROOT))
        old = copy.deepcopy(app)
        old["metadata"]["resourceVersion"] = "18"
        old["status"] = {
            "sync": {"status": "Synced", "revision": "abc"}, "health": {"status": "Healthy"},
            "operationState": {"phase": "Succeeded", "syncResult": {"revision": "abc"}},
        }
        old["spec"]["source"]["kustomize"] = runtime_overlay(values)
        self.assertIsNone(release.migrate_kustomize(FORK, old, runtime)["spec"]["source"]["kustomize"])
        previous = release.runtime_values(runtime)
        del old["spec"]["source"]["kustomize"]
        old["spec"]["source"]["helm"] = {"valuesObject": {"runtime": previous}}
        self.assertEqual(release.migrate_kustomize(FORK, old, runtime), {
            "metadata": {"resourceVersion": "18"},
            "spec": {"source": {"helm": None, "kustomize": None}},
        })
        previous[release.RUNNER]["existingClaim"] = "other"
        with self.assertRaisesRegex(ValueError, "PVC"):
            release.migrate_kustomize(FORK, old, runtime)
        old["status"]["operationState"]["phase"] = "Running"
        with self.assertRaisesRegex(ValueError, "fully synced"):
            release.migrate_kustomize(FORK, old, runtime)
        wrong = copy.deepcopy(runtime)
        wrong["items"].pop()
        with self.assertRaises(ValueError):
            release.application(FORK, wrong)
        actual = release.render_release(files)
        self.assertEqual(len(actual), len(objects))
        for row in actual:
            if row["kind"] == "Job":
                container = row["spec"]["template"]["spec"]["containers"][0]
                env = {item["name"]: item.get("value") for item in container["env"]}
                self.assertEqual(len(env), len(container["env"]))
                phase = row["metadata"]["name"].removeprefix("ops-service-release-")
                self.assertEqual(container["command"][2:4], ["local_release", phase])
                self.assertEqual(env["LLMOPS_PROMPT_RELEASES_ENABLED"], "true")
                self.assertEqual(env["LANGFUSE_ENVIRONMENT"], "development")
            if row["kind"] != "Deployment":
                continue
            name = row["metadata"]["name"]
            pod = row["spec"]["template"]["spec"]
            receipt = self.receipts[
                name
            ]
            self.assertEqual(
                pod["containers"][0]["image"],
                receipt["repository"] + "@" + receipt["digest"],
            )
            for container in pod["containers"]:
                self.assertEqual([e for e in container.get("env", []) if "valueFrom" in e], values[name]["env"])
            if name in ("ai-service", "ops-service"):
                for container in pod["containers"]:
                    env = {item["name"]: item.get("value") for item in container["env"]}
                    self.assertEqual(env["LLMOPS_PROMPT_RELEASES_ENABLED"], "true")
                    if name == "ai-service":
                        self.assertEqual(env["LANGFUSE_ENABLED"], "true")
            if name == release.RUNNER:
                self.assertNotIn("nodeSelector", pod)
                self.assertEqual(
                    pod["volumes"][0]["persistentVolumeClaim"]["claimName"],
                    "restored-results",
                )

    def test_stale_source_or_ci_prevents_tag_push(self):
        def git(root, *args):
            if args[0] == "ls-remote":
                return b""
            self.fail("Must not push after the final gate fails")

        with (
            patch.object(release, "git_bytes", side_effect=git),
            patch.object(release, "commit_tree", return_value="a" * 40),
            self.assertRaisesRegex(ValueError, "CI changed"),
        ):
            release.publish_tag(
                self.root,
                FORK,
                self.sha,
                TAG,
                {},
                Mock(side_effect=ValueError("CI changed")),
            )

    def test_existing_tag_cannot_be_overwritten(self):
        calls = []

        def git(root, *args):
            calls.append(args)
            return (
                ("b" * 40 + "\trefs/tags/" + TAG).encode()
                if args[0] == "ls-remote"
                else b""
            )

        with (
            patch.object(release, "git_bytes", side_effect=git),
            patch.object(release, "tracked_files", return_value={"wrong": b"x"}),
            self.assertRaisesRegex(ValueError, "different contents"),
        ):
            release.publish_tag(self.root, FORK, self.sha, TAG, {}, Mock())
        self.assertFalse(any(call[0] == "push" for call in calls))

    def test_workflow_gates_all_six_images_and_tag_publication(self):
        workflow = yaml.safe_load((release.ROOT / release.WORKFLOW).read_text())
        jobs = workflow["jobs"]
        self.assertIn("LOCAL_ARGO_RELEASE_ENABLED", jobs["gate"]["if"])
        self.assertEqual(
            set(jobs["images"]["strategy"]["matrix"]["service"]),
            set(release.COMPONENTS),
        )
        self.assertEqual(jobs["release"]["needs"], ["gate", "images"])
        self.assertIn("needs.images.result == 'success'", jobs["release"]["if"])
        self.assertEqual(
            jobs["release"]["permissions"], {"contents": "write", "actions": "read"}
        )
        self.assertFalse(workflow["concurrency"]["cancel-in-progress"])


if __name__ == "__main__":
    unittest.main()
