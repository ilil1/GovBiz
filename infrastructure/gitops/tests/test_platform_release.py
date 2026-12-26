"""Exercise independent release tags against disposable, offline Git repositories."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

from rendered_argo import rendered_units
from infrastructure.gitops.scripts.release import platform_release as release
from infrastructure.gitops.scripts.release.deployment import commit_tree
from infrastructure.gitops.scripts.release.publication_inputs import git_bytes


class PlatformReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        git_bytes(self.root, "init", "--quiet")
        self.origin = str(self.root / "remote.git")
        git_bytes(self.root, "init", "--quiet", "--bare", self.origin)
        self.chart = release.DATA_CHARTS["core-mysql"] + "/templates/statefulset.yaml"
        self.gateway = release.GATEWAY + "/kustomization.yaml"
        self.files = {path + "/kustomization.yaml": b"gateway" for path in release.GATEWAY_PATHS}
        self.files.update({
            str(path.relative_to(release.ROOT)): path.read_bytes()
            for directory in (*release.DATA_PATHS, release.official.UPSTREAM)
            for path in (release.ROOT / directory).rglob("*") if path.is_file()
        })
        self.profiles = release.chart_profiles(self.files)
        self.commit()
        self.recheck = Mock()

    def test_release_rbac_branch_requires_ci_and_only_moves_for_rbac(self):
        path = release.RELEASE_RBAC_PATH + "/release-rbac.yaml"
        foundation = release.FOUNDATION_PATH + "/claims.yaml"
        self.files = {path: b"rbac", foundation: b"claims"}
        self.commit()
        initial = self.sha
        ref = "refs/heads/" + release.RELEASE_RBAC_BRANCH

        def publish():
            return release.publish_eks_source(self.root, self.origin, self.sha, self.recheck,
                                              release.RELEASE_RBAC_BRANCH, release.RELEASE_RBAC_PATH)

        self.recheck.side_effect = ValueError("CI failed")
        with self.assertRaisesRegex(ValueError, "CI failed"):
            publish()
        self.assertEqual(git_bytes(self.root, "ls-remote", self.origin, ref), b"")
        self.recheck.side_effect = None
        self.assertEqual(publish(), initial)
        self.assertEqual(publish(), initial)
        self.files["README.md"] = b"unrelated"
        self.commit()
        self.assertEqual(publish(), initial)
        self.files[path] += b" changed"
        self.commit()
        self.assertEqual(publish(), self.sha)
        self.assertEqual(git_bytes(self.root, "ls-remote", self.origin, ref).split()[0].decode(), self.sha)
        self.assertEqual(self.recheck.call_count, 3)

        def publish_foundation():
            return release.publish_eks_source(self.root, self.origin, self.sha, self.recheck,
                                              release.FOUNDATION_BRANCH, release.FOUNDATION_PATH)

        previous = self.sha
        self.assertEqual(publish_foundation(), previous)
        self.files[foundation] += b" changed"
        self.commit()
        self.assertEqual(publish(), previous)
        self.assertEqual(publish_foundation(), self.sha)

    def test_mysql_backup_branch_includes_base_and_overlay_only_after_ci(self):
        def publish():
            return release.publish_eks_source(self.root, self.origin, self.sha, self.recheck,
                                              release.ARCHIVE_BRANCH, release.ARCHIVE_PATH)

        self.recheck.side_effect = ValueError("CI failed")
        with self.assertRaisesRegex(ValueError, "CI failed"):
            publish()
        self.recheck.side_effect = None
        initial = self.sha
        self.assertEqual(publish(), initial)
        self.files[self.gateway] += b" unrelated"
        self.commit()
        self.assertEqual(publish(), initial)
        for filename in ("base/cronjob.yaml", "overlays/eks/core/kustomization.yaml",
                         "overlays/eks/mysql.py", "overlays/eks/deletions.py"):
            self.files["infrastructure/gitops/reliability/" + filename] = b"changed"
            self.commit()
            self.assertEqual(publish(), self.sha)
        ref = "refs/heads/deploy/eks/mysql-backup"
        self.assertEqual(git_bytes(self.root, "ls-remote", self.origin, ref).split()[0].decode(), self.sha)

    def test_grafana_publication_only_tracks_dashboard_inputs(self):
        def publish():
            return release.publish_eks_source(self.root, self.origin, self.sha, self.recheck,
                                              release.GRAFANA_BRANCH, release.GRAFANA_PATH)

        initial = self.sha
        self.assertEqual(publish(), initial)
        self.files[self.gateway] += b" change"
        self.commit()
        self.assertEqual(publish(), initial)
        self.files[release.GRAFANA_PATH + "/eks/canary.json"] += b"\n"
        self.commit()
        self.assertEqual(publish(), self.sha)
        self.assertEqual(self.recheck.call_count, 2)

    def test_rollouts_branch_only_moves_for_approved_chart_changes(self):
        def publish():
            return release.publish_eks_source(self.root, self.origin, self.sha, self.recheck,
                                              release.ROLLOUTS_BRANCH, release.ROLLOUTS_PATH)

        initial = self.sha
        self.assertEqual(publish(), initial)
        self.files[self.gateway] += b" change"
        self.commit()
        self.assertEqual(publish(), initial)
        self.files[release.ROLLOUTS_PATH + "/eks/values.yaml"] += b"\n"
        self.commit()
        self.assertEqual(publish(), self.sha)
        self.assertEqual(self.recheck.call_count, 2)

    def test_prometheus_publication_only_tracks_server_and_discovery_inputs(self):
        def publish():
            return release.publish_eks_source(self.root, self.origin, self.sha, self.recheck,
                                              release.PROMETHEUS_BRANCH, release.PROMETHEUS_PATH)

        initial = self.sha
        self.assertEqual(publish(), initial)
        self.files[release.GRAFANA_PATH + "/eks/canary.json"] += b"\n"
        self.commit()
        self.assertEqual(publish(), initial)
        for filename in ("values.yaml", "rbac.yaml", "service.yaml", "networkpolicy.yaml"):
            self.files[release.PROMETHEUS_PATH + "/eks/" + filename] += b"\n"
            self.commit()
            self.assertEqual(publish(), self.sha)
        self.assertEqual(self.recheck.call_count, 5)

    def set_image(self, name, environment, **changes):
        path = release.DATA_CHARTS[name] + "/" + release.data_values_file(name, environment)
        values = yaml.safe_load(self.files[path])
        values["image"].update(changes)
        self.files[path] = yaml.safe_dump(values).encode()

    def commit(self):
        self.sha = commit_tree(self.root, self.files, base=getattr(self, "sha", None))
        git_bytes(self.root, "update-ref", "HEAD", self.sha)

    def push(self, run, env="eks", attempt=1):
        tags = release.publish(self.root, self.origin, self.sha, env, run, attempt, self.recheck, target="bootstrap" if env == "eks" else "")
        git_bytes(self.root, "fetch", "--quiet", self.origin, "refs/tags/*:refs/tags/*",
                  "refs/heads/*:refs/remotes/origin/*")
        return tags

    def test_regular_eks_skips_gateway_files_and_output_even_with_previous_gateway_tag(self):
        self.push(9)
        self.files[self.gateway] += b" change"
        self.set_image("redis", "eks", digest="sha256:" + "b" * 64)
        self.files[release.official.values_path("qdrant", "eks")] += b"\n# changed\n"
        self.commit()
        for run, target in enumerate(("", "all", "eks"), 10):
            output = self.root / f"outputs-{run}"
            with (self.subTest(target=target), patch.dict(os.environ, GITHUB_OUTPUT=str(output)),
                  patch.object(release, "tracked_files", wraps=release.tracked_files) as reads,
                  patch.object(release, "latest_tags", wraps=release.latest_tags) as tags_read,
                  patch.object(release, "gateway_inputs", side_effect=AssertionError("Gateway belongs to release-plan"))):
                tags = release.publish(self.root, self.origin, self.sha, "eks", run, 1, self.recheck, target=target)
                self.assertCountEqual(tags, [f"govbiz-data-eks/redis/v1.{run}.1", f"govbiz-values-eks/qdrant/v1.{run}.1"])
                self.assertEqual(output.read_text().splitlines(), ["rollout_plan={}", "verify_required=true"])
                tags_read.assert_called_once_with(self.root, "eks")
                self.assertEqual(sum(call.args[1] == self.sha for call in reads.call_args_list), 1)
                for call in reads.call_args_list:
                    self.assertTrue(set(release.GATEWAY_PATHS).isdisjoint(call.args[2]))

    def test_platform_only_defers_changed_gateway_and_keeps_other_tags(self):
        output = self.root / "outputs"
        with patch.dict(os.environ, GITHUB_OUTPUT=str(output)):
            def defer(run):
                return release.publish(self.root, self.origin, self.sha, "eks", run, 1, self.recheck,
                                       target="platform")
            self.push(9)
            self.assertEqual(defer(10), [])
            self.files[self.gateway] += b" change"
            self.set_image("redis", "eks", digest="sha256:" + "b" * 64)
            self.commit()
            self.assertEqual(defer(11), ["govbiz-data-eks/redis/v1.11.1"])
            self.assertEqual(output.read_text().splitlines(), ["gateway=false", "rollout_plan={}", "verify_required=true",
                                                                  "gateway=true", "rollout_plan={}", "verify_required=true"])
            self.assertEqual(git_bytes(self.root, "ls-remote", self.origin,
                                       "refs/tags/govbiz-platform-eks/api-gateway/v1.11.*"), b"")

    def test_immutable_tags_separate_environments_and_do_not_republish_unchanged_inputs(self):
        first = self.sha
        self.assertEqual(len(self.push(9)), 11)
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

        for env in ("eks", "local"):
            self.set_image("redis", env, digest="sha256:" + "b" * 64)
        self.commit()
        self.assertEqual(self.push(12), ["govbiz-data-eks/redis/v1.12.1"])
        self.assertEqual(self.push(12, "local"), ["govbiz-data-local/redis/v1.12.1"])
        self.files[self.chart] = b"changed common template"
        self.commit()
        tags = self.push(12, attempt=2)
        self.assertEqual({tag.split("/")[1] for tag in tags}, {"core-mysql", "catalog-mysql", "ops-mysql"})
        self.assertEqual(self.push(13), [])

    def test_web_checks_independent_revisions_and_rejects_unpublished_inputs(self):
        branches = {profile: rendered_units("eks")[name][1]["spec"]["sources"][1]["targetRevision"]
                    for profile, name in release.OFFICIAL_APPS.items()}
        profiles = {*release.DATA_CHARTS, *branches, "api-gateway"}

        def revisions():
            return release.verify_profiles(self.root, self.sha, "eks", profiles, branches)

        first = self.sha
        self.push(9)
        git_bytes(self.root, "tag", "-d", "govbiz-values-eks/cluster-autoscaler/v1.9.1")
        self.files["frontend/web/example"] = b"new web"
        self.commit()
        self.assertEqual(revisions(), dict.fromkeys(profiles, first))
        self.files[release.GATEWAY_BASE + "/kustomization.yaml"] += b" changed"
        self.commit()
        with self.assertRaisesRegex(ValueError, "Fetch release tags"):
            revisions()
        git_bytes(self.root, "tag", "govbiz-platform-eks/api-gateway/v1.10.1", self.sha)
        self.assertEqual(revisions(), {**dict.fromkeys(profiles, first), "api-gateway": self.sha})
        git_bytes(self.root, "tag", "-d", "govbiz-data-eks/redis/v1.9.1")
        with self.assertRaisesRegex(ValueError, "Fetch release tags"):
            revisions()

    def test_gateway_base_changes_only_publish_the_gateway(self):
        self.push(9)
        self.files[release.GATEWAY_BASE + "/start.sh"] = b"updated"
        self.commit()
        self.assertEqual(self.push(10), ["govbiz-platform-eks/api-gateway/v1.10.1"])
        del self.files[self.gateway]
        self.commit()
        with self.assertRaisesRegex(ValueError, "Missing Gateway"):
            self.push(11)

    def test_split_templates_upgrade_from_previous_data_tags(self):
        old = dict(self.files)
        for chart in release.DATA_PATHS:
            group = {k: v for k, v in self.profiles.items() if release.DATA_CHARTS.get(k) == chart}
            old[chart + "/profiles.yaml"] = yaml.safe_dump(group).encode()
            old[chart + "/values.yaml"] = b"# previous defaults"
            for template in ("service.yaml", "statefulset.yaml"):
                del old[chart + "/templates/" + template]
            old[chart + "/templates/resources.yaml"] = b"# previous combined template"
        with self.assertRaisesRegex(ValueError, "Incomplete data chart"):
            release.chart_profiles(old)
        previous = commit_tree(self.root, old)
        for name in release.DATA_CHARTS:
            git_bytes(self.root, "tag", f"govbiz-data-eks/{name}/v1.10.1", previous)
        self.assertEqual(list(release.changed_profiles(self.root, self.sha, "eks", release.DATA_CHARTS)),
                         [(name, (10, 1)) for name in sorted(release.DATA_CHARTS)])

    def test_data_chart_switch_freezes_previous_paths_and_preserves_other_sources(self):
        upstream = release.official
        previous = commit_tree(self.root, {
            **{k: v for k, v in self.files.items() if k.startswith(upstream.UPSTREAM + "/")},
            release.LEGACY_CHART + "/profiles.yaml": yaml.safe_dump(self.profiles).encode(),
            **{path + "/kustomization.yaml": b"gateway" for path in release.GATEWAY_PATHS},
        })
        for profile in [*self.profiles, "api-gateway"]:
            prefix = "govbiz-values" if profile in upstream.CHARTS else "govbiz-platform"
            git_bytes(self.root, "tag", f"{prefix}-eks/{profile}/v1.10.1", previous)
        self.assertCountEqual(self.push(11), ["govbiz-values-eks/cluster-autoscaler/v1.11.1"] + [
            f"govbiz-data-eks/{profile}/v1.11.1" for profile in sorted(release.DATA_CHARTS)
        ])
        for run, name in enumerate(("redis", "elasticsearch", "rabbitmq"), 12):
            self.files[release.DATA_CHARTS[name] + "/templates/statefulset.yaml"] += b"\n"
            self.commit()
            self.assertEqual(self.push(run), [f"govbiz-data-eks/{name}/v1.{run}.1"])
        del self.files[f"{upstream.UPSTREAM}/qdrant/chart.lock.yaml"]
        self.commit()
        with self.assertRaisesRegex(ValueError, "Incomplete official"):
            self.push(12)

    def test_autoscaler_branch_tracks_only_published_eks_inputs(self):
        name = "cluster-autoscaler"
        self.push(10)
        self.push(10, "local")
        self.assertNotIn(name, release.latest_tags(self.root, "local"))
        app = yaml.safe_load((release.ROOT / "infrastructure/gitops/argocd/applications/eks/platform/cluster-autoscaler/govbiz-cluster-autoscaler.yaml").read_text())
        branches = {name: app["spec"]["sources"][1]["targetRevision"]}
        release.verify_profiles(self.root, self.sha, "eks", {name}, branches)
        self.files[release.official.values_path(name, "eks")] += b"\n# reviewed change\n"
        self.commit()
        with self.assertRaises(ValueError):
            release.verify_profiles(self.root, self.sha, "eks", {name}, branches)
        self.assertCountEqual(self.push(11), ["govbiz-values-eks/cluster-autoscaler/v1.11.1"])
        release.verify_profiles(self.root, self.sha, "eks", {name}, branches)
        self.assertEqual(self.push(11, "local"), [])
        self.assertEqual(self.push(12), [])
        for run, filename in enumerate(("rbac.yaml", "kustomization.yaml"), 13):
            self.files[f"{release.official.UPSTREAM}/{name}/eks/{filename}"] += b"\n# reviewed change\n"
            self.commit()
            self.assertEqual(self.push(run), [f"govbiz-values-eks/{name}/v1.{run}.1"])
            self.assertEqual(self.push(run, "local"), [])
            release.verify_profiles(self.root, self.sha, "eks", {name}, branches)

    def test_values_releases_are_independent_and_never_rebuild_upstream_charts(self):
        upstream = release.official
        self.push(20)
        self.push(20, "local")
        branches = {}
        for profile, name in (("qdrant", "govbiz-data-qdrant"), ("prefect", "govbiz-evaluation-prefect"),
                              ("langfuse", "govbiz-observability")):
            branches[profile] = rendered_units("eks")[name][1]["spec"]["sources"][1]["targetRevision"]
            revision = release.latest_tags(self.root, "eks")[profile][1]
            self.assertEqual(revision, self.sha)
            self.assertFalse(git_bytes(self.root, "ls-tree", revision, "--", "release/official"))
        release.verify_profiles(self.root, self.sha, "eks", set(branches), branches)
        self.files[upstream.values_path("qdrant", "eks")] += b"\n# approved settings\n"
        self.commit()
        self.assertEqual(self.push(21), ["govbiz-values-eks/qdrant/v1.21.1"])
        self.assertEqual(self.push(21, "local"), [])
        release.verify_profiles(self.root, self.sha, "eks", set(branches), branches)
        git_bytes(self.root, "tag", "govbiz-values-eks/prefect/v1.22.1", self.sha)
        with self.assertRaisesRegex(ValueError, "published values branch"):
            release.verify_profiles(self.root, self.sha, "eks", set(branches), branches)

    def test_eks_budget_changes_are_scoped_to_the_owning_application(self):
        with patch.object(release, "tracked_files", return_value=self.files), patch.object(release, "latest_tags", return_value={}):
            def inputs(env):
                return release.release_inputs(self.root, self.sha, env)

            local, eks = inputs("local"), inputs("eks")
            for profile in ("qdrant", "prefect"):
                path = release.official.pdb_chart(profile, "eks") + "/templates/pdb.yaml"
                previous = self.files.pop(path)
                with self.assertRaisesRegex(ValueError, "supplemental disruption budget"):
                    list(release.changed_profiles(self.root, self.sha, "eks"))
                self.files[path] = previous + b"\n"
                changed = inputs("eks")
                self.assertEqual([name for name in eks if eks[name] != changed[name]], [profile])
                self.assertEqual(inputs("local"), local)
                self.files[path] = previous
            path = release.DATA_CHARTS["redis"] + "/environments/eks/redis/values.yaml"
            self.files[path] = self.files[path].replace(b"minAvailable: 1", b"minAvailable: 0")
            with self.assertRaisesRegex(ValueError, "data disruption budget"):
                list(release.changed_profiles(self.root, self.sha, "eks"))
            self.assertEqual(inputs("local"), local)

    def test_integration_test_values_are_excluded_from_local_and_eks_releases(self):
        for environment in ("local", "eks"):
            with self.subTest(environment=environment), patch.object(release, "tracked_files", return_value=self.files):
                inputs = release.release_inputs(self.root, self.sha, environment)
                for name, chart in release.DATA_CHARTS.items():
                    files, _ = inputs[name]
                    self.assertIn(chart + "/" + release.data_values_file(name, environment), files)
                    self.assertNotIn(chart + "/environments/integration-test/values.yaml", files)

    def test_values_are_scoped_to_one_store_and_environment(self):
        self.push(30)
        self.push(30, "local")
        profile = "core-mysql"
        path = release.DATA_CHARTS[profile] + "/" + release.data_values_file(profile, "eks")
        self.files[path] = self.files[path].replace(b"640Mi", b"768Mi")
        self.commit()
        self.assertEqual(self.push(31), ["govbiz-data-eks/core-mysql/v1.31.1"])
        self.assertEqual(self.push(31, "local"), [])
        del self.files[path]
        self.commit()
        with self.assertRaisesRegex(ValueError, "Missing or mismatched"):
            self.push(32)

    def test_mysql_profile_change_does_not_publish_the_other_two_databases(self):
        self.push(40)
        self.push(40, "local")
        self.set_image("ops-mysql", "eks", repository="registry.example.org/mysql", digest="sha256:" + "c" * 64)
        self.commit()
        self.assertEqual(self.push(41), ["govbiz-data-eks/ops-mysql/v1.41.1"])
        self.assertEqual(self.push(41, "local"), [])

    def test_reject_changed_upstream_package_before_any_tag_is_pushed(self):
        upstream = release.official
        for profile in upstream.release_charts("eks"):
            files = dict(self.files)
            archive = next(k for k in files if k.startswith(f"{upstream.UPSTREAM}/{profile}/") and k.endswith(".tgz"))
            files[archive] += b"tampered"
            with self.subTest(profile=profile), self.assertRaisesRegex(ValueError, "digest mismatch"):
                upstream.package(files, profile)
        self.files = files
        self.commit()
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.push(10)
        self.recheck.assert_not_called()
        self.assertEqual(git_bytes(self.root, "ls-remote", "--tags", self.origin), b"")

    def test_require_released_baseline_for_each_reviewed_component(self):
        profiles = {"core-mysql"}
        with self.assertRaisesRegex(ValueError, "Fetch release tags"):
            release.verify_profiles(self.root, self.sha, "eks", profiles, {})
        self.push(20)
        self.files[self.gateway] = b"a newer gateway"
        self.commit()
        release.verify_profiles(self.root, self.sha, "eks", profiles, {})
        profiles.add("api-gateway")
        with self.assertRaisesRegex(ValueError, "Fetch release tags"):
            release.verify_profiles(self.root, self.sha, "eks", profiles, {})
        self.push(21)
        release.verify_profiles(self.root, self.sha, "eks", profiles, {})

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
            release.publish(self.root, self.origin, old, "eks", 11, 1, self.recheck, target="bootstrap")
        with self.assertRaisesRegex(ValueError, "newer platform release"):
            self.push(9)
        git_bytes(self.root, "tag", "govbiz-platform-eks/redis/invalid", self.sha)
        with self.assertRaisesRegex(ValueError, "Unexpected platform tag"):
            self.push(12)

    def test_reject_invalid_profile_or_unpinned_update(self):
        valid = dict(self.files)
        for update in ({"digest": "latest"}, {"repository": "mysql:latest"}, {"repository": ""}):
            self.set_image("redis", "eks", **update)
            self.commit()
            with self.assertRaisesRegex(ValueError, "repository or image"):
                self.push(10)
            self.files = dict(valid)
        self.commit()
        self.push(10)
        path = release.DATA_CHARTS["redis"] + "/values.schema.json"
        schema = yaml.safe_load(self.files[path])
        schema["properties"]["profile"]["enum"] = ["retired-redis"]
        self.files[path] = yaml.safe_dump(schema).encode()
        self.commit()
        with self.assertRaisesRegex(ValueError, "retired"):
            self.push(11)

    def test_workflows_use_protected_environment_and_recheck_before_push(self):
        for env, protected in (("eks", "eks-production"), ("local", "msa-release")):
            path = release.ROOT / f".github/workflows/{env}-release.yml"
            job_id = "platform-publish" if env == "eks" else "platform"
            job = yaml.load(path.read_bytes(), Loader=yaml.BaseLoader)["jobs"][job_id]
            if env == "eks":
                self.assertEqual(job["steps"][-1]["env"]["EKS_RELEASE_TARGET"], "${{ inputs.target }}")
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
