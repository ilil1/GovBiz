"""Offline Helm values policy, Git publication and Argo CD recovery checks."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
from threading import Barrier

import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "infrastructure/eks/scripts"))
import platform_rollout as rollout
from infrastructure.gitops.scripts.release.deployment import commit_tree
from infrastructure.gitops.scripts.release.publication_inputs import git_bytes
from infrastructure.gitops.scripts.release import platform_release as platform


def values(profile):
    return yaml.safe_load((ROOT / platform.values_key(profile)).read_bytes())


def settings(profile, obj):
    return ({platform.values_key(profile): yaml.safe_dump(obj).encode()}, {})


class ValuesPolicy(unittest.TestCase):
    def test_real_helm_resources_change_only_cpu_for_all_ten_applications(self):
        for profile in rollout.APPS:
            with self.subTest(profile=profile):
                data = values(profile)
                changed = deepcopy(data)
                spec = rollout.application(profile)
                if profile in platform.DATA_CHARTS:
                    obj = changed["container"]
                    source = spec["source"]
                    chart = ROOT / source["path"]
                else:
                    source = spec["sources"][0]
                    chart = ROOT / platform.official.UPSTREAM / profile / (
                        source["chart"] + "-" + source["targetRevision"] + ".tgz")
                    obj = changed
                    if profile == "langfuse":
                        obj = changed["langfuse"]["web"]
                    if profile == "prefect":
                        obj = changed["server"]
                obj.setdefault("resources", {}).setdefault("requests", {})["cpu"] = "137m"
                self.assertTrue(platform.recoverable(profile, settings(profile, data), settings(profile, changed)))
                cmd = ["helm", "template", source["helm"]["releaseName"], str(chart), "--skip-tests",
                       "--kube-version", "1.36.0", "-n", spec["destination"]["namespace"], "-f", "-"]

                def workloads(config):
                    rows = yaml.safe_load_all(subprocess.check_output(cmd, input=yaml.safe_dump(config).encode()))
                    result = {}
                    jobs = []
                    for row in rows:
                        if row and row["kind"] in ("Job", "CronJob"):
                            jobs.append((row["kind"], row["metadata"]["name"]))
                        if not row or row["kind"] not in ("StatefulSet", "Deployment"):
                            continue
                        pod = row["spec"]["template"]["spec"]
                        result[row["metadata"]["name"]] = (pod, row["spec"].get("volumeClaimTemplates"))
                    self.assertEqual(jobs, [("Job", "create-langfuse-bucket")] if profile == "langfuse" else [])
                    return result

                before, after = workloads(data), workloads(changed)
                self.assertNotEqual(before, after)
                for name, (pod, _) in after.items():
                    for index, container in enumerate(pod["containers"]):
                        original = before[name][0]["containers"][index]
                        if container.get("resources", {}).get("requests", {}).get("cpu") == "137m":
                            if "resources" in original:
                                container["resources"] = original["resources"]
                            else:
                                del container["resources"]
                self.assertEqual(before, after)

    def test_mixed_updates_and_non_values_files_are_excluded(self):
        for profile in rollout.APPS:
            before = values(profile)
            after = deepcopy(before)
            obj = after["server"] if profile == "prefect" else after["langfuse"] if profile == "langfuse" else after
            obj["nodeSelector"] = {"govbiz.io/workload-pool": "other"}
            old = settings(profile, before)
            new = settings(profile, after)
            self.assertTrue(platform.recoverable(profile, old, new))
            new[0]["templates/statefulset.yaml"] = b"change"
            self.assertFalse(platform.recoverable(profile, old, new))
            for key in ("image", "existingClaims", "persistence", "secret", "env", "replicaCount", "config"):
                with self.subTest(profile=profile, key=key):
                    mixed = settings(profile, {**after, key: {"changed": True}})
                    self.assertFalse(platform.recoverable(profile, old, mixed))

    def test_langfuse_storage_probe_timings_only(self):
        profile = "langfuse"
        data = values(profile)
        before = settings(profile, data)
        stateful = next(row for row in data["extraManifests"] if row["kind"] == "StatefulSet")
        pod = stateful["spec"]["template"]["spec"]
        container = pod["containers"][0]
        container["readinessProbe"]["timeoutSeconds"] = 18
        self.assertTrue(platform.recoverable(profile, before, settings(profile, data)))
        container["readinessProbe"]["exec"] = {"command": ["different"]}
        self.assertFalse(platform.recoverable(profile, before, settings(profile, data)))

    def test_secret_key_and_pvc_cannot_be_changed_alongside_cpu(self):
        data = values("core-mysql")
        before = settings("core-mysql", data)
        data["container"]["resources"]["requests"]["cpu"] = "123m"
        for field in ("key", "name"):
            mixed = deepcopy(data)
            env = next(e for e in mixed["container"]["env"] if "valueFrom" in e)
            env["valueFrom"]["secretKeyRef"][field] = "new"
            self.assertFalse(platform.recoverable("core-mysql", before, settings("core-mysql", mixed)))
        data["existingClaims"]["core-mysql"] = "different"
        self.assertFalse(platform.recoverable("core-mysql", before, settings("core-mysql", data)))

    def test_duplicate_keys_and_aliases_are_not_automatically_recovered(self):
        key = platform.values_key("qdrant")
        for unsafe in (b"replicaCount: 1\nreplicaCount: 2", b"resources: &ref {requests: {cpu: 17m}}\nconfig: *ref"):
            self.assertFalse(platform.recoverable("qdrant", ({key: b"{}"}, {}), ({key: unsafe}, {})))


class PlatformSelection(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.old, self.sha = "a" * 40, "b" * 40
        files = {str(f.relative_to(ROOT)): f.read_bytes()
                 for folder in (*platform.DATA_PATHS, platform.official.UPSTREAM, *platform.GATEWAY_PATHS)
                 for f in (ROOT / folder).rglob("*") if f.is_file()}
        self.candidate = files.copy()
        self.enterContext(patch.object(platform, "tracked_files", side_effect=lambda root, sha, paths:
                                      self.candidate if sha == self.sha else files))
        def tags(root, env):
            profiles = (*rollout.APPS, "api-gateway") if env == "eks" else (
                *platform.DATA_CHARTS, *platform.OFFICIAL_APPS)
            return {name: ((11, 1), self.old) for name in profiles}

        self.enterContext(patch.object(platform, "latest_tags", side_effect=tags))
        self.remote = self.enterContext(patch.object(rollout.argo, "latest_tags_by_prefix", return_value=tags(ROOT, "eks")))
        self.log = self.enterContext(patch.object(rollout, "print", create=True))
        self.enterContext(patch.dict(os.environ, GITHUB_RUN_ID="12", GITHUB_RUN_ATTEMPT="2",
                                     EKS_RELEASE_TARGET="all", GITHUB_OUTPUT=str(self.directory / "output")))
        self.enterContext(patch.object(rollout.argo, "check_checkout"))
        self.enterContext(patch.object(rollout.argo, "connect"))
        self.enterContext(patch.object(rollout.release, "check"))

    def change(self, name):
        data = values(name)
        data["nodeSelector"] = {"govbiz.io/workload-pool": "new-pool"}
        self.candidate[platform.values_key(name)] = yaml.safe_dump(data).encode()

    def plan(self, *names, attempt=2):
        return {"sourceSha": self.sha, "runId": 12, "attempt": attempt,
                "baselines": {name: {"version": [11, 1], "sha": self.old} for name in names}}

    def publish(self):
        with patch.object(platform, "git_bytes", return_value=self.sha.encode()):
            tags = platform.publish(ROOT, "local", self.sha, "eks", 12, 2, lambda: None, target="all")
        line, verify = (self.directory / "output").read_text().splitlines()
        self.assertEqual(verify, "verify_required=true")
        self.assertTrue(line.startswith("rollout_plan="))
        return tags, json.loads(line.split("=", 1)[1])

    def test_skip_only_for_unchanged_verified_platform_on_first_attempt(self):
        for previous, attempt, required in (("11", 1, "false"), ("10", 1, "true"), ("", 1, "true"), ("11", 2, "true")):
            with self.subTest(previous=previous, attempt=attempt), patch.dict(os.environ, PLATFORM_VERIFIED_RUN=previous), \
                    patch.object(platform, "git_bytes", return_value=self.sha.encode()):
                self.assertFalse(platform.publish(ROOT, "local", self.sha, "eks", 12, attempt, lambda: None, target="all"))
                self.assertEqual((self.directory / "output").read_text().splitlines()[-1], "verify_required=" + required)

    def test_service_success_cannot_skip_an_unverified_redis_revision(self):
        for backend, verified, expected in (("10", "11", "false"), ("11", "10", "true"), ("11", "", "true")):
            with (self.subTest(backend=backend, platform=verified),
                  patch.dict(os.environ, PLATFORM_VERIFIED_RUN=verified, BACKEND_VERIFIED_RUN=backend),
                  patch.object(platform, "git_bytes", return_value=self.sha.encode())):
                platform.publish(ROOT, "local", self.sha, "eks", 12, 1, lambda: None, target="all")
                self.assertEqual((self.directory / "output").read_text().splitlines()[-1],
                                 "verify_required=" + expected)

    def test_direct_only_and_mixed_rollouts_check_outstanding_revisions(self):
        with patch.object(rollout.argo, "verify_platform") as verify, patch.object(rollout, "rollout") as guarded:
            rollout.publish_and_verify(self.sha, {}, self.directory)
            guarded.assert_not_called()
            verify.assert_called_once_with(self.sha, connected=False, excluded=set())
            plan = self.plan("redis")
            with patch.dict(os.environ, GATEWAY_CHANGED="true"):
                rollout.publish_and_verify(self.sha, plan, self.directory)
            guarded.assert_called_once_with(self.sha, plan, self.directory)
            verify.assert_called_with(self.sha, connected=True, excluded={"govbiz-data-redis", "govbiz-api-gateway"})
            verify.side_effect = ValueError("failed sync")
            with self.assertRaisesRegex(ValueError, "failed sync"):
                rollout.publish_and_verify(self.sha, {}, self.directory)

    def test_only_publisher_selects_and_classifies_changes(self):
        self.change("redis")
        self.change("qdrant")
        self.candidate[platform.values_key("core-mysql")] += b"\n# config review\n"
        with patch.object(platform, "gateway_inputs", side_effect=AssertionError("unexpected Gateway read")):
            published, plan = self.publish()
        self.assertEqual(published, ["govbiz-data-eks/core-mysql/v1.12.3"])
        self.assertEqual(plan, self.plan("qdrant", "redis"))
        with (patch.object(platform, "changed_profiles", side_effect=AssertionError("duplicate selection")),
              patch.object(platform, "recoverable", side_effect=AssertionError("duplicate policy")),
              patch.object(platform, "release_inputs", side_effect=AssertionError("duplicate inputs")),
              patch.object(rollout, "deploy") as deploy):
            rollout.rollout(self.sha, plan, self.directory)
        self.assertCountEqual([c.args[0] for c in deploy.call_args_list], ["qdrant", "redis"])
        for call in deploy.call_args_list:
            self.assertEqual(call.args[1:4], (self.sha, ((11, 1), self.old), (12, 3)))
        self.assertFalse(list(platform.changed_profiles(ROOT, self.sha, "local", ["redis", "qdrant"])))

    def test_invalid_or_stale_plan_blocks_all_pushes(self):
        valid = self.plan("redis")
        bad = [None, {}, self.plan(), self.plan("api-gateway"), self.plan(attempt=3),
               {**valid, "runId": 999}, {**valid, "sourceSha": self.old}]
        for change in ({"sha": "short"}, {"sha": self.sha}, {"version": [12, 3]}, {"version": [False, 1]}):
            bad.append({**valid, "baselines": {"redis": {**valid["baselines"]["redis"], **change}}})
        with patch.object(rollout, "deploy") as deploy:
            for plan in bad:
                with self.subTest(plan=plan), self.assertRaises(ValueError):
                    rollout.rollout(self.sha, plan, self.directory)
            for ref in (((11, 1), "c" * 40), ((11, 2), self.old), ((13, 1), self.sha), ((12, 3), self.sha)):
                self.remote.return_value["redis"] = ref
                with self.subTest(ref=ref), self.assertRaisesRegex(ValueError, "superseded"):
                    rollout.rollout(self.sha, self.plan("qdrant", "redis"), self.directory)
            deploy.assert_not_called()

    def test_retry_requires_matching_success_and_keeps_autoscaler_advisory(self):
        for name in ("cluster-autoscaler", "redis"):
            self.remote.return_value[name] = ((12, 1), self.sha)
        with patch.object(rollout.argo, "warn_if_autoscaler_unhealthy") as warn:
            rollout.rollout(self.sha, self.plan("cluster-autoscaler", attempt=1), self.directory)
            warn.assert_called_once()
        with patch.object(rollout, "observe", return_value={"status": {}}), self.assertRaisesRegex(
            ValueError, "Interrupted"
        ):
            rollout.rollout(self.sha, self.plan("redis", attempt=1), self.directory)

    def test_partial_retry_skips_verified_tag_and_redeploys_restored_target(self):
        self.remote.return_value["redis"] = ((12, 1), self.sha)
        self.remote.return_value["rabbitmq"] = ((12, 2), self.old)
        plan = self.plan("redis", "rabbitmq", attempt=1)
        with (patch.object(rollout, "observe", return_value={}),
              patch.object(rollout.argo, "revision_synced", return_value=True) as synced,
              patch.object(rollout, "deploy") as deploy):
            rollout.rollout(self.sha, plan, self.directory)
            synced.assert_called_once_with({}, self.sha)
            deploy.assert_called_once()
            self.assertEqual(deploy.call_args.args[:4], ("rabbitmq", self.sha, ((12, 2), self.old), (12, 3)))
            self.remote.return_value["rabbitmq"] = ((12, 2), self.sha)
            with self.assertRaisesRegex(ValueError, "retry revision"):
                rollout.rollout(self.sha, plan, self.directory)

    def test_autoscaler_optional_empty_options_but_not_rbac_overrides(self):
        spec = rollout.application("cluster-autoscaler")
        current = deepcopy(spec)
        del current["sources"][1]["kustomize"]
        with patch.object(rollout.release, "run") as run:
            def check():
                run.return_value.stdout = json.dumps({"metadata": {"name": "govbiz-cluster-autoscaler"},
                                                      "spec": current})
                rollout.observe("cluster-autoscaler", spec)
            check()
            current["sources"][1]["kustomize"] = {"namePrefix": "other"}
            with self.assertRaisesRegex(ValueError, "Unexpected platform"):
                check()

    def test_publisher_excludes_mixed_storage_change_from_plan(self):
        self.change("redis")
        path = platform.values_key("redis")
        self.candidate[path] = self.candidate[path].replace(b"redis: redis", b"redis: other")
        tags, plan = self.publish()
        self.assertEqual(tags, ["govbiz-data-eks/redis/v1.12.3"])
        self.assertEqual(plan, {})

    def test_independent_rollouts_finish_even_when_another_fails(self):
        self.change("redis")
        self.change("qdrant")
        barrier = Barrier(2, timeout=5)
        def deploy(name, *args):
            barrier.wait()
            if name == "redis":
                raise ValueError("restored")
        with patch.object(rollout, "deploy", side_effect=deploy) as run, self.assertRaisesRegex(
            ValueError, "blocked: redis$"
        ):
            rollout.rollout(self.sha, self.plan("redis", "qdrant"), self.directory)
        self.assertEqual(run.call_count, 2)
        self.assertFalse(barrier.broken)
        self.assertIn("::error title=govbiz-data-redis", self.log.call_args.args[0])

    def test_autoscaler_failure_is_only_a_warning_and_bootstrap_is_excluded(self):
        self.change("cluster-autoscaler")
        with patch.object(rollout, "deploy", side_effect=ValueError("db")) as deploy:
            rollout.rollout(self.sha, self.plan("cluster-autoscaler"), self.directory)
            deploy.assert_called_once()
            self.assertIn("::warning title=govbiz-cluster-autoscaler", self.log.call_args.args[0])
            with patch.dict(os.environ, EKS_RELEASE_TARGET="bootstrap", GITHUB_EVENT_NAME="workflow_dispatch"), self.assertRaises(ValueError):
                rollout.rollout(self.sha, self.plan("cluster-autoscaler"), self.directory)


class GitRecovery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.url = str(self.root / "remote.git")
        self.receipt = self.root / "report.json"
        git_bytes(self.root, "init", "-q")
        git_bytes(self.root, "init", "-q", "--bare", self.url)
        self.old = commit_tree(self.root, {"values.yaml": b"old"})
        self.sha = commit_tree(self.root, {"values.yaml": b"new"}, base=self.old)
        self.enterContext(patch.object(rollout, "ROOT", self.root))
        self.enterContext(patch.object(rollout.argo, "Fork")).return_value.url = self.url
        self.ci = self.enterContext(patch.object(rollout.argo, "confirm_ci"))
        self.observe = self.enterContext(patch.object(rollout, "observe"))

    def prepare(self, profile):
        self.profile = profile
        self.prefix = "refs/tags/" + platform.tag_prefix(profile, "eks")
        refs = [self.old + ":" + self.prefix + "v1.11.1"]
        self.version = None
        spec = rollout.application(profile)
        if "sources" in spec:
            self.version = spec["sources"][0]["targetRevision"]
            self.branch = "refs/heads/" + spec["sources"][1]["targetRevision"]
            refs.append(self.old + ":" + self.branch)
            path = Path(platform.official.UPSTREAM) / profile / "chart.lock.yaml"
            (self.root / path).parent.mkdir(parents=True)
            (self.root / path).write_bytes((ROOT / path).read_bytes())
        git_bytes(self.root, "push", "-q", self.url, *refs)

    def ref(self, name):
        return git_bytes(self.root, "ls-remote", "--refs", self.url, name).decode().split()[0]

    def status(self, sha, phase="Succeeded", health="Healthy"):
        revision = {"revisions": [self.version, sha]} if self.version else {"revision": sha}
        return {"status": {"sync": {"status": "Synced", **revision}, "health": {"status": health},
                           "operationState": {"phase": phase, "syncResult": revision}}}

    def deploy(self, *observations):
        self.observe.side_effect = observations
        rollout.deploy(self.profile, self.sha, ((11, 1), self.old), (12, 3), self.receipt, [], timeout=0)

    def test_data_restores_exact_old_commit_without_tag_replacement(self):
        self.prepare("redis")
        failed = self.status(self.sha, "Failed")
        with self.assertRaisesRegex(ValueError, "block promotion"):
            self.deploy(self.status(self.old), failed, failed, self.status(self.old))
        self.assertEqual(self.ref(self.prefix + "v1.12.3"), self.sha)
        self.assertEqual(self.ref(self.prefix + "v1.12.4"), self.old)
        self.assertEqual(json.loads(self.receipt.read_text())["state"], "restored")

    def test_official_atomic_rollback_and_following_release_fast_forward(self):
        self.prepare("prefect")
        failed = self.status(self.sha, health="Degraded")

        def observe(profile, spec):
            if self.observe.call_count == 1:
                return self.status(self.old)
            if self.observe.call_count < 4:
                return failed
            return self.status(self.ref(self.branch))

        self.observe.side_effect = observe
        with self.assertRaisesRegex(ValueError, "block promotion"):
            rollout.deploy(self.profile, self.sha, ((11, 1), self.old), (12, 3), self.receipt, [], timeout=0)
        restored = self.ref(self.branch)
        self.assertEqual(restored, self.ref(self.prefix + "v1.12.4"))
        self.assertEqual(git_bytes(self.root, "show", restored + ":values.yaml"), b"old")
        git_bytes(self.root, "merge-base", "--is-ancestor", self.sha, restored)
        next_sha = commit_tree(self.root, {"values.yaml": b"next"}, base=self.sha)
        next_release = platform.forward_commit(self.root, self.profile, next_sha, restored)
        git_bytes(self.root, "push", "-q", self.url, next_release + ":" + self.branch)
        self.assertEqual(git_bytes(self.root, "show", self.ref(self.branch) + ":values.yaml"), b"next")

    def test_reused_plan_recognizes_official_recovery_and_verified_forward_tree(self):
        self.prepare("prefect")
        plan = {"sourceSha": self.sha, "runId": 12, "attempt": 1,
                "baselines": {self.profile: {"version": [11, 1], "sha": self.old}}}
        restored = platform.values_commit(self.root, self.old, self.sha, self.profile)
        git_bytes(self.root, "push", "-q", self.url, restored + ":" + self.branch,
                  restored + ":" + self.prefix + "v1.12.2")
        with (patch.dict(os.environ, GITHUB_RUN_ID="12", GITHUB_RUN_ATTEMPT="2", EKS_RELEASE_TARGET="eks"),
              patch.object(rollout.argo, "check_checkout"), patch.object(rollout.argo, "connect"),
              patch.object(rollout.release, "check"), patch.object(rollout, "deploy") as deploy):
            rollout.rollout(self.sha, plan, self.root)
            deploy.assert_called_once()
            self.assertEqual(deploy.call_args.args[2], ((12, 2), restored))
            forward = platform.forward_commit(self.root, self.profile, self.sha, restored)
            self.assertNotEqual(forward, self.sha)
            git_bytes(self.root, "push", "-q", self.url, forward + ":" + self.branch,
                      forward + ":" + self.prefix + "v1.12.3")
            self.observe.return_value = self.status(forward)
            with patch.dict(os.environ, GITHUB_RUN_ATTEMPT="3"):
                rollout.rollout(self.sha, plan, self.root)
                deploy.assert_called_once()
                self.observe.assert_called_once()
                newer = commit_tree(self.root, {"values.yaml": b"other"}, base=forward)
                git_bytes(self.root, "push", "-q", self.url, newer + ":" + self.branch)
                with self.assertRaisesRegex(ValueError, "branch changed"):
                    rollout.rollout(self.sha, plan, self.root)
                deploy.assert_called_once()

    def test_wrong_chart_or_running_operation_never_reverts(self):
        self.prepare("qdrant")
        other = self.status(self.sha, "Failed")
        other["status"]["operationState"]["syncResult"]["revisions"] = ["wrong", self.sha]
        with self.assertRaisesRegex(ValueError, "Unconfirmed"):
            self.deploy(self.status(self.old), other)
        self.assertEqual(self.ref(self.branch), self.sha)
        running = self.status(self.sha, "Error")
        running["operation"] = {"sync": {}}
        self.assertFalse(rollout.argo.operation_failed(running, [self.version, self.sha], timed_out=True))

    def test_recovery_rechecks_branch_and_never_overwrites_newer_commit(self):
        self.prepare("langfuse")
        newer = commit_tree(self.root, {"values.yaml": b"other"}, base=self.sha)
        def change(*args):
            if self.ci.call_count == 2:
                git_bytes(self.root, "push", "-q", self.url, newer + ":" + self.branch)
        self.ci.side_effect = change
        with self.assertRaisesRegex(ValueError, "branch changed"):
            self.deploy(self.status(self.old), self.status(self.sha, "Error"))
        self.assertEqual(self.ref(self.branch), newer)

    def test_pending_retry_then_success_does_not_publish_recovery(self):
        self.prepare("redis")
        pending = self.status(self.sha, "Failed", "Degraded")
        pending["operation"] = {"sync": {"revision": self.sha}}
        self.observe.side_effect = [self.status(self.old), pending, self.status(self.sha, "Running"),
                                    self.status(self.sha)]
        # Git 하위 프로세스가 종료를 기다리는 시간은 롤아웃 재시도 횟수에 포함하지 않는다.
        with patch.object(rollout, "time") as clock:
            clock.monotonic.return_value = 0
            rollout.deploy(self.profile, self.sha, ((11, 1), self.old), (12, 3), self.receipt, [])
        self.assertEqual(clock.sleep.call_count, 2)
        self.assertEqual(json.loads(self.receipt.read_text())["state"], "verified")
        self.assertEqual(git_bytes(self.root, "ls-remote", self.url, self.prefix + "v1.12.4"), b"")

    def test_success_has_no_recovery_tag(self):
        self.prepare("rabbitmq")
        self.deploy(self.status(self.old), self.status(self.sha))
        self.assertEqual(json.loads(self.receipt.read_text())["state"], "verified")
        self.assertEqual(git_bytes(self.root, "ls-remote", self.url, self.prefix + "v1.12.4"), b"")

    def test_failed_restore_stops_after_one_attempt(self):
        self.prepare("elasticsearch")
        failed = self.status(self.sha, "Error")
        with self.assertRaisesRegex(ValueError, "recovery failed"):
            self.deploy(self.status(self.old), failed, failed, self.status(self.old, "Failed"))
        self.assertEqual(self.ref(self.prefix + "v1.12.4"), self.old)
        self.assertEqual(self.ci.call_count, 2)

    def test_missing_healthy_baseline_blocks_push(self):
        self.prepare("core-mysql")
        with self.assertRaisesRegex(ValueError, "baseline"):
            self.deploy(self.status(self.old, health="Degraded"))
        self.assertEqual(git_bytes(self.root, "ls-remote", self.url, self.prefix + "v1.12.*"), b"")

    def test_uninstalled_autoscaler_publishes_values_without_attempting_recovery(self):
        self.prepare("cluster-autoscaler")
        self.deploy(None)
        self.assertEqual(self.ref(self.branch), self.sha)
        self.assertEqual(json.loads(self.receipt.read_text())["state"], "not-installed")
