"""Exercise independent release tags against disposable, offline Git repositories."""

import copy
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

import platform_release as release
from deployment import commit_tree
from deployment_candidate import git_bytes


class PlatformReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        git_bytes(self.root, "init", "--quiet")
        self.origin = str(self.root / "remote.git")
        git_bytes(self.root, "init", "--quiet", "--bare", self.origin)
        self.chart = release.CHART + "/templates/resources.yaml"
        self.gateway = release.GATEWAY + "/kustomization.yaml"
        self.profiles = yaml.safe_load((release.ROOT / release.PROFILES).read_bytes())
        self.files = {self.chart: b"chart", self.gateway: b"gateway"}
        self.files.update({
            str(path.relative_to(release.ROOT)): path.read_bytes()
            for path in (release.ROOT / release.official.UPSTREAM).rglob("*") if path.is_file()
        })
        self.files[release.official.BUILDER] = (release.ROOT / release.official.BUILDER).read_bytes()
        self.commit()
        self.recheck = Mock()

    def commit(self):
        self.files[release.PROFILES] = yaml.safe_dump(self.profiles).encode()
        self.sha = commit_tree(self.root, self.files, base=getattr(self, "sha", None))
        git_bytes(self.root, "update-ref", "HEAD", self.sha)

    def push(self, run, env="eks", attempt=1):
        tags = release.publish(self.root, self.origin, self.sha, env, run, attempt, self.recheck)
        git_bytes(self.root, "fetch", "--quiet", self.origin, "refs/tags/*:refs/tags/*")
        return tags

    def test_immutable_tags_separate_environments_and_do_not_republish_unchanged_inputs(self):
        first = self.sha
        self.assertEqual(len(self.push(9)), 10)
        self.assertEqual(len(self.push(9, "local")), 9)
        self.assertNotIn("api-gateway", release.latest_tags(self.root, "local"))
        self.assertEqual(self.push(9), [])
        self.files[release.GATEWAY + "/README.md"] = b"explanation"
        self.files["backend/core-service/README.md"] = b"unrelated"
        self.commit()
        self.assertEqual(self.push(10), [])
        self.assertEqual(self.recheck.call_count, 2)

        self.files[self.gateway] = b"updated gateway"
        self.commit()
        self.assertEqual(self.push(11), ["govbiz-platform-eks/api-gateway/v1.11.1"])
        self.assertEqual(self.push(11, "local"), [])
        tags = release.latest_tags(self.root, "eks")
        self.assertEqual(tags["api-gateway"], ((11, 1), self.sha))
        self.assertEqual(tags["redis"], ((9, 1), first))

        self.profiles["redis"]["imageDigests"] = {"redis": "sha256:" + "b" * 64}
        self.commit()
        self.assertEqual(self.push(12), ["govbiz-platform-eks/redis/v1.12.1"])
        self.assertEqual(self.push(12, "local"), ["govbiz-platform-local/redis/v1.12.1"])
        self.files[self.chart] = b"changed common template"
        self.commit()
        tags = self.push(12, attempt=2)
        self.assertEqual({tag.split("/")[1] for tag in tags}, set(self.profiles) - release.official.CHARTS.keys())
        self.assertEqual(self.push(13), [])

    def test_first_transition_from_generic_chart_publishes_only_the_three_new_sources(self):
        upstream = release.official
        previous = commit_tree(self.root, {
            k: v for k, v in self.files.items() if not k.startswith(upstream.UPSTREAM + "/") and k != upstream.BUILDER
        })
        for profile in [*self.profiles, "api-gateway"]:
            git_bytes(self.root, "tag", f"govbiz-platform-eks/{profile}/v1.10.1", previous)
        self.assertEqual(self.push(11), [
            "govbiz-platform-eks/langfuse/v1.11.1", "govbiz-platform-eks/prefect/v1.11.1",
            "govbiz-platform-eks/qdrant/v1.11.1",
        ])
        del self.files[f"{upstream.UPSTREAM}/qdrant/chart.lock.yaml"]
        self.commit()
        with self.assertRaisesRegex(ValueError, "Incomplete official"):
            self.push(12)

    def test_official_tags_include_only_the_required_chart_and_preserve_source_checkout(self):
        upstream = release.official
        self.push(20)
        docs = []
        for profile, (_, revision) in release.latest_tags(self.root, "eks").items():
            if profile not in upstream.CHARTS:
                self.assertEqual(revision, self.sha)
                continue
            self.assertEqual(git_bytes(self.root, "rev-parse", revision + "^").decode().strip(), self.sha)
            path = f"{upstream.RELEASE}/{profile}"
            chart = yaml.safe_load(git_bytes(self.root, "show", f"{revision}:{path}/Chart.yaml"))
            lock = yaml.safe_load(self.files[f"{upstream.UPSTREAM}/{profile}/chart.lock.yaml"])
            for key in ("name", "version", "appVersion"):
                self.assertEqual(str(chart[key]), lock[key])
            docs.append({"kind": "Application", "spec": {"source": {
                "path": path, "helm": {"valuesObject": {"govbiz": {"profile": profile}}},
            }}})
        self.assertFalse((self.root / upstream.RELEASE).exists())
        self.assertEqual(git_bytes(self.root, "ls-tree", self.sha, "--", upstream.RELEASE), b"")
        release.verify_baseline(self.root, self.sha, "eks", docs)

        self.files[f"{upstream.UPSTREAM}/qdrant/values.yaml"] += b"\n# reviewed value change\n"
        self.commit()
        self.assertEqual(self.push(21), ["govbiz-platform-eks/qdrant/v1.21.1"])
        revision = release.latest_tags(self.root, "eks")["qdrant"][1]
        self.assertEqual(git_bytes(self.root, "ls-tree", "--name-only", revision + ":" + upstream.RELEASE),
                         b"qdrant\n")
        release.verify_baseline(self.root, self.sha, "eks", docs)
        git_bytes(self.root, "tag", "govbiz-platform-eks/qdrant/v1.22.1", self.sha)
        with self.assertRaisesRegex(ValueError, "Published Helm chart"):
            release.verify_baseline(self.root, self.sha, "eks", docs)

    def test_reject_changed_upstream_package_before_any_tag_is_pushed(self):
        upstream = release.official
        for profile in upstream.CHARTS:
            files = dict(self.files)
            archive = next(k for k in files if k.startswith(f"{upstream.UPSTREAM}/{profile}/") and k.endswith(".tgz"))
            files[archive] += b"tampered"
            with self.subTest(profile=profile), self.assertRaisesRegex(ValueError, "digest mismatch"):
                upstream.chart_files(files, profile, self.profiles[profile])
        self.files = files
        self.commit()
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.push(10)
        self.recheck.assert_not_called()
        self.assertEqual(git_bytes(self.root, "ls-remote", "--tags", self.origin), b"")

    def test_require_released_baseline_for_each_reviewed_component(self):
        docs = [{"kind": "Application", "spec": {"source": {
            "path": release.CHART, "helm": {"valuesObject": {"profile": "core-mysql"}},
        }}}]
        with self.assertRaisesRegex(ValueError, "Fetch release tags"):
            release.verify_baseline(self.root, self.sha, "eks", docs)
        self.push(20)
        self.files[self.gateway] = b"a newer gateway"
        self.commit()
        release.verify_baseline(self.root, self.sha, "eks", docs)
        docs.append({"kind": "Application", "spec": {"source": {"path": release.GATEWAY}}})
        with self.assertRaisesRegex(ValueError, "Fetch release tags"):
            release.verify_baseline(self.root, self.sha, "eks", docs)
        self.push(21)
        release.verify_baseline(self.root, self.sha, "eks", docs)

    def test_unverified_or_regressing_source_cannot_publish(self):
        self.recheck.side_effect = ValueError("CI incomplete")
        with self.assertRaisesRegex(ValueError, "CI incomplete"):
            self.push(10)
        self.assertEqual(git_bytes(self.root, "ls-remote", "--tags", self.origin), b"")
        self.recheck.side_effect = None
        self.push(10)
        old = self.sha
        self.files[self.gateway] = b"different"
        self.commit()
        with self.assertRaisesRegex(ValueError, "Checkout"):
            release.publish(self.root, self.origin, old, "eks", 11, 1, self.recheck)
        with self.assertRaisesRegex(ValueError, "newer platform release"):
            self.push(9)
        git_bytes(self.root, "tag", "govbiz-platform-eks/redis/invalid", self.sha)
        with self.assertRaisesRegex(ValueError, "Unexpected platform tag"):
            self.push(12)

    def test_reject_invalid_profile_or_unpinned_update(self):
        valid = copy.deepcopy(self.profiles)
        for update in ({"redis": "latest"}, {"mysql": "sha256:" + "a" * 64}):
            self.profiles["redis"]["imageDigests"] = update
            self.commit()
            with self.assertRaisesRegex(ValueError, "workload or image"):
                self.push(10)
        self.profiles = valid
        self.commit()
        self.push(10)
        del self.profiles["redis"]
        self.commit()
        with self.assertRaisesRegex(ValueError, "retired"):
            self.push(11)

    def test_workflows_use_protected_environment_and_recheck_before_push(self):
        for env, protected in (("eks", "eks-production"), ("local", "msa-release")):
            path = release.ROOT / f".github/workflows/{env}-release.yml"
            job = yaml.load(path.read_bytes(), Loader=yaml.BaseLoader)["jobs"]["platform"]
            self.assertEqual(job["environment"], protected)
            self.assertEqual(job["permissions"], {"contents": "write", "actions": "read"})
            self.assertEqual(job["needs"], "gate")
            self.assertEqual(job["if"], "needs.gate.outputs.ready == 'true'")
            self.assertEqual(job["env"]["SOURCE_SHA"], job["steps"][0]["with"]["ref"])
            self.assertEqual(job["steps"][0]["with"]["fetch-depth"], "0")
            self.assertIn(f'platform_release.py --environment {env} --sha "$SOURCE_SHA"', job["steps"][-1]["run"])

    def test_local_publisher_requires_both_opt_ins_and_rechecks_source(self):
        args = ["platform_release", "--environment", "local", "--sha", self.sha]
        env = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "example/GovBiz", "GITHUB_RUN_ID": "10",
               "GITHUB_RUN_ATTEMPT": "1", "MSA_RELEASE_ENABLED": "true", "LOCAL_ARGO_RELEASE_ENABLED": "false"}
        with patch("sys.argv", args), patch.dict(os.environ, env), patch.object(release, "ROOT", self.root):
            with self.assertRaisesRegex(ValueError, "disabled"):
                release.main()
            os.environ["LOCAL_ARGO_RELEASE_ENABLED"] = "true"
            with patch.object(release, "source_checks", side_effect=ValueError("CI failed")) as check:
                with self.assertRaisesRegex(ValueError, "CI failed"):
                    release.main()
                self.assertEqual(check.call_args.args[1], self.sha)


if __name__ == "__main__":
    unittest.main()
