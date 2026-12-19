"""Validate every declared Argo CD deployment unit, including optional local plans."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from infrastructure.gitops.argocd.scripts import manifests
from infrastructure.gitops.scripts.helm import official_charts as official
from infrastructure.gitops.argocd.scripts import platform_argo as platform

FORK = "https://github.com/example/GovBiz.git"
SHA = "b" * 40
UPSTREAM = {"govbiz-evaluation-prefect": "prefect", "govbiz-observability": "langfuse",
            "govbiz-data-qdrant": "qdrant"}
PLATFORM = set(UPSTREAM) | {"govbiz-data-" + profile for profile in platform.DATA_CHARTS}
AUTO = {"eks": PLATFORM | {"govbiz-eks", "govbiz-api-gateway"}, "local": PLATFORM | {"govbiz-local"}}
COMMON = PLATFORM - {"govbiz-observability"}
MANUAL = {"local-evaluation": ("govbiz-evaluation", ("prefect", "evaluation-runner"))}


class ArgoDeclarations(unittest.TestCase):
    def test_all_units_and_sync_contracts(self):
        expected = set()
        for env, names in AUTO.items():
            for name in names:
                expected.add(f"applications/{env}/{name}.yaml")
                scope = "common" if name in COMMON else env
                expected.add(f"projects/{scope}/{name}.yaml")
                with self.subTest(env=env, name=name):
                    project = manifests.project(env, name, FORK)
                    app = manifests.application(env, name, FORK)
                    self.check_declaration(project, app)
                    self.check_policy(app, True, 5 if name == "govbiz-" + env else 0)
                    if name in UPSTREAM:
                        profile = UPSTREAM[name]
                        spec = app["spec"]
                        version = yaml.safe_load((manifests.ROOT.parent / "official-charts" / profile /
                                                  "chart.lock.yaml").read_text())["version"]
                        chart, git = spec["sources"]
                        self.assertEqual(chart["targetRevision"], version)
                        self.assertEqual(git["targetRevision"], official.branch(profile, env, version))
                        self.assertEqual(chart["helm"]["valueFiles"], ["$values/" + official.values_path(profile, env)])
                    elif name in PLATFORM:
                        platform.validate_data_source(app["spec"]["source"], name.removeprefix("govbiz-data-"), env)
        for env, (project_name, components) in MANUAL.items():
            expected.add(f"projects/{env}/{project_name}.yaml")
            project = manifests.project(env, project_name, FORK)
            for component in components:
                name = project_name + "-" + component
                expected.add(f"applications/{env}/{name}.yaml")
                with self.assertRaises(ValueError):
                    manifests.application(env, name, FORK)
                app = manifests.application(env, name, FORK, revision=SHA)
                self.check_declaration(project, app)
                self.check_policy(app, False, 0)
                self.assertNotIn("REQUIRED_GIT_SHA", str(app))
                self.assertIn(SHA, str(app))
        self.assertEqual({str(p.relative_to(manifests.ROOT)) for p in manifests.ROOT.rglob("*.yaml")},
                         expected | {"argocd-config.yaml"})

    def test_invalid_values_and_source_overrides_are_rejected_before_render(self):
        for field, value in (("valueFiles", ["environments/local/redis/values.yaml"]),
                             ("parameters", [{"name": "replicas", "value": "2"}])):
            project, app = manifests.platform_unit("eks", "govbiz-data-redis", FORK)
            app["spec"]["source"]["helm"][field] = value
            with patch.object(manifests, "platform_unit", return_value=(project, app)):
                with self.assertRaisesRegex(ValueError, "Unexpected data chart"):
                    platform.data_unit(FORK, "redis", "eks")

    def test_gateway_scope_matches_rendered_groups_kinds_and_namespace(self):
        project, _ = manifests.platform_unit("eks", "govbiz-api-gateway", FORK)
        scope = project["spec"]
        scope["namespaceResourceWhitelist"] = [{"group": "apps", "kind": "Deployment"}]
        row = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"namespace": "govbiz-msa"}}
        platform.check_scope(project, "govbiz-msa", [row, row])
        for change in ({"apiVersion": "other/v1"}, {"kind": "Job"}, {"metadata": {"namespace": "other"}}):
            with self.assertRaisesRegex(ValueError, "AppProject scope"):
                platform.check_scope(project, "govbiz-msa", [row | change])

    def test_common_scope_and_environment_isolation(self):
        self.assertEqual(len(COMMON), 8)
        for name in COMMON:
            eks = manifests.project("eks", name, FORK)
            local = manifests.project("local", name, FORK)
            self.assertEqual(eks, local)
            self.assertIsNot(eks, local)
        def permissions(env):
            project = manifests.project(env, "govbiz-observability", FORK)
            return {r["kind"] for r in project["spec"]["namespaceResourceWhitelist"]}

        self.assertIn("Job", permissions("eks"))
        self.assertNotIn("Job", permissions("local"))
        self.assertNotIn("StatefulSet", permissions("local"))
        with tempfile.TemporaryDirectory() as tmp, patch.object(manifests, "ROOT", Path(tmp)):
            for folder in ("common", "local"):
                path = Path(tmp) / "projects" / folder / "govbiz-data-redis.yaml"
                path.parent.mkdir(parents=True)
                path.touch()
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                manifests.project("local", "govbiz-data-redis", FORK)

    def check_policy(self, app, enabled, limit):
        policy = app["spec"]["syncPolicy"]
        self.assertEqual(policy["automated"], {"enabled": enabled, "prune": False, "selfHeal": False})
        self.assertEqual(policy["retry"]["limit"], limit)
        if limit:
            self.assertEqual(policy["retry"]["backoff"], {"duration": "30s", "factor": 2, "maxDuration": "5m"})
        options = ["FailOnSharedResource=true"]
        if app["metadata"]["name"] in ("govbiz-api-gateway", "govbiz-eks"):
            options.append("RespectIgnoreDifferences=true")
        self.assertEqual(policy["syncOptions"], options)
        self.assertNotIn(manifests.ORIGIN, str(app))

    def test_cluster_tracking(self):
        config = yaml.safe_load((manifests.ROOT / "argocd-config.yaml").read_text())
        self.assertEqual(config["metadata"], {"name": "argocd-cm", "namespace": "argocd"})
        self.assertEqual(config["data"]["application.resourceTrackingMethod"], "annotation")
        self.assertEqual(config["data"]["application.instanceLabelKey"], "argocd.argoproj.io/instance")

    def check_declaration(self, project, app):
        scope, spec = project["spec"], app["spec"]
        self.assertEqual(scope["clusterResourceWhitelist"], [])
        for dest in scope["destinations"]:
            self.assertEqual(dest["server"], manifests.SERVER)
            self.assertIn(dest["namespace"], {"govbiz-msa", "govbiz-evaluation", "govbiz-observability"})
        self.assertEqual(spec["project"], project["metadata"]["name"])
        self.assertIn(spec["destination"], scope["destinations"])
        self.assertNotEqual("source" in spec, "sources" in spec)
        sources = spec["sources"] if "sources" in spec else [spec["source"]]
        self.assertEqual(scope["sourceRepos"].count(FORK), 1)
        self.assertEqual(sum(source["repoURL"] == FORK for source in sources), 1)
        for source in sources:
            self.assertIn(source["repoURL"], scope["sourceRepos"])

    def test_only_git_origin_and_requested_sha_change(self):
        for env, name, revision in (("eks", "govbiz-data-qdrant", None),
                                    ("local", "govbiz-local", None),
                                    ("local-evaluation", "govbiz-evaluation-prefect", SHA)):
            path = manifests.ROOT / "applications" / env / (name + ".yaml")
            expected = path.read_text().replace(manifests.ORIGIN, FORK)
            if revision:
                expected = expected.replace("REQUIRED_GIT_SHA", revision)
            self.assertEqual(manifests.application(env, name, FORK, revision=revision), yaml.safe_load(expected))
        with self.assertRaises(ValueError):
            manifests.application("eks", "govbiz-eks", FORK, revision=SHA)
        with self.assertRaises(ValueError):
            manifests.application("local-evaluation", "govbiz-evaluation-prefect", FORK, revision="abc123")
