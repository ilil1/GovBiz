"""Validate every declared Argo CD deployment unit, including optional local plans."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from infrastructure.gitops.argocd.scripts import platform_argo
from infrastructure.gitops.argocd.scripts.platform_argo import ARGO, argo_units
from infrastructure.gitops.scripts.helm import official_charts as official
from infrastructure.gitops.scripts.release import platform_release as platform

ORIGIN = "https://github.com/ilil1/GovBiz.git"
SHA = "b" * 40
UPSTREAM = {"govbiz-evaluation-prefect": "prefect", "govbiz-observability": "langfuse",
            "govbiz-data-qdrant": "qdrant"}
PLATFORM = set(UPSTREAM) | {"govbiz-data-" + profile for profile in platform.DATA_CHARTS}
AUTO = {"eks": PLATFORM | {"govbiz-eks", "govbiz-api-gateway"}, "local": PLATFORM | {"govbiz-local"}}
BUDGET_PROJECTS = PLATFORM - {"govbiz-observability"}
MANUAL = {"local-evaluation": ("govbiz-evaluation", ("prefect", "evaluation-runner"))}


def validate_data_source(source, profile, environment):
    if (profile not in platform.DATA_CHARTS or source["path"] != platform.DATA_CHARTS[profile]
            or set(source) != {"repoURL", "path", "helm", "tagPrefix", "targetRevision"}
            or any(source[key] != value for key, value in platform.tracking(environment, profile).items())
            or source["helm"] != {"releaseName": "govbiz-data-" + profile,
                                  "valueFiles": [platform.data_values_file(profile, environment)]}):
        raise ValueError("Unexpected data chart, values or release tracking")


class ArgoDeclarations(unittest.TestCase):
    def test_all_units_and_sync_contracts(self):
        expected = {
            "applications/eks/platform/cluster-autoscaler/govbiz-cluster-autoscaler.yaml",
            "projects/eks/cluster-autoscaler/govbiz-cluster-autoscaler.yaml",
        }
        for env, names in AUTO.items():
            units = argo_units(env, ORIGIN)
            self.assertEqual(set(units), names)
            for name in names:
                stage = "platform" if name in PLATFORM else "gateway" if name == "govbiz-api-gateway" else "services"
                folder = f"{stage}/{UPSTREAM[name]}" if name in UPSTREAM else stage
                expected.add(f"applications/{env}/{folder}/{name}.yaml")
                scope = env
                group = UPSTREAM.get(name, "data" if name in BUDGET_PROJECTS else stage)
                expected.add(f"projects/{scope}/{group}/{name}.yaml")
                with self.subTest(env=env, name=name):
                    project, app = units[name]
                    self.check_declaration(project, app)
                    self.check_policy(app, True, 5 if name == "govbiz-" + env else 0)
                    if name in UPSTREAM:
                        profile = UPSTREAM[name]
                        spec = app["spec"]
                        version = yaml.safe_load((ARGO.parent / "official-charts" / profile /
                                                  "chart.lock.yaml").read_text())["version"]
                        chart, git = spec["sources"]
                        self.assertEqual(chart["targetRevision"], version)
                        self.assertEqual(git["targetRevision"], official.branch(profile, env, version))
                        self.assertEqual(chart["helm"]["valueFiles"], ["$values/" + official.values_path(profile, env)])
                    elif name in PLATFORM:
                        validate_data_source(app["spec"]["source"], name.removeprefix("govbiz-data-"), env)
        for env, (project_name, components) in MANUAL.items():
            expected.add(f"projects/{env}/{project_name}.yaml")
            units = argo_units(env, ORIGIN, revision=SHA)
            self.assertEqual(len(units), len(components))
            for component in components:
                name = project_name + "-" + component
                expected.add(f"applications/{env}/{name}.yaml")
                with self.assertRaises(ValueError):
                    argo_units(env, ORIGIN)
                project, app = units[name]
                self.check_declaration(project, app)
                self.check_policy(app, False, 0)
                self.assertNotIn("REQUIRED_GIT_SHA", str(app))
                self.assertIn(SHA, str(app))
        self.assertEqual({str(p.relative_to(ARGO)) for p in ARGO.rglob("*.yaml")},
                         expected | {"argocd-config.yaml", "dashboard/kustomization.yaml",
                                     "dashboard/argocd-dashboard.yaml"})

    def test_invalid_values_and_source_overrides_are_rejected_before_render(self):
        for field, value in (("valueFiles", ["environments/local/redis/values.yaml"]),
                             ("parameters", [{"name": "replicas", "value": "2"}])):
            _, app = argo_units("eks", ORIGIN)["govbiz-data-redis"]
            app["spec"]["source"]["helm"][field] = value
            with self.assertRaisesRegex(ValueError, "Unexpected data chart"):
                validate_data_source(app["spec"]["source"], "redis", "eks")

    def test_eks_budget_permissions_and_environment_isolation(self):
        self.assertEqual(len(BUDGET_PROJECTS), 8)
        units = {env: argo_units(env, ORIGIN) for env in AUTO}
        for name in BUDGET_PROJECTS:
            local = units["local"][name][0]["spec"]
            eks = units["eks"][name][0]["spec"]
            permission = {"group": "policy", "kind": "PodDisruptionBudget"}
            self.assertNotIn(permission, local["namespaceResourceWhitelist"])
            self.assertEqual(eks, {**local, "namespaceResourceWhitelist": local["namespaceResourceWhitelist"] + [permission]})

        def permissions(env):
            project = units[env]["govbiz-observability"][0]
            return {r["kind"] for r in project["spec"]["namespaceResourceWhitelist"]}

        self.assertIn("Job", permissions("eks"))
        self.assertNotIn("Job", permissions("local"))
        self.assertNotIn("StatefulSet", permissions("local"))

    def test_duplicate_platform_project_is_rejected_by_kustomize(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(platform_argo, "ARGO", Path(tmp)):
            for folder in ("projects", "applications"):
                shutil.copytree(ARGO / folder, Path(tmp) / folder)
            path = Path(tmp) / "applications/local/platform/Kustomization"
            with path.open("a") as stream:
                stream.write("  - ../../../projects/eks/data\n")
            with self.assertRaises(subprocess.CalledProcessError) as error:
                subprocess.check_output(["kubectl", "kustomize", str(Path(tmp) / "applications/local")],
                                        stderr=subprocess.PIPE)
            self.assertIn(b"already registered", error.exception.stderr)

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

    def test_cluster_tracking(self):
        config = yaml.safe_load((ARGO / "argocd-config.yaml").read_text())
        self.assertEqual(config["metadata"], {"name": "argocd-cm", "namespace": "argocd"})
        self.assertEqual(config["data"]["application.resourceTrackingMethod"], "annotation")
        self.assertEqual(config["data"]["application.instanceLabelKey"], "argocd.argoproj.io/instance")

    def check_declaration(self, project, app):
        scope, spec = project["spec"], app["spec"]
        self.assertEqual(scope["clusterResourceWhitelist"], [])
        for dest in scope["destinations"]:
            self.assertEqual(dest["server"], "https://kubernetes.default.svc")
            self.assertIn(dest["namespace"], {"govbiz-msa", "govbiz-evaluation", "govbiz-observability"})
        self.assertEqual(spec["project"], project["metadata"]["name"])
        self.assertIn(spec["destination"], scope["destinations"])
        self.assertNotEqual("source" in spec, "sources" in spec)
        sources = spec["sources"] if "sources" in spec else [spec["source"]]
        self.assertEqual(scope["sourceRepos"].count(ORIGIN), 1)
        self.assertEqual(sum(source["repoURL"] == ORIGIN for source in sources), 1)
        for source in sources:
            self.assertIn(source["repoURL"], scope["sourceRepos"])

    def test_direct_stage_registration_scopes_and_order(self):
        for env in AUTO:
            stages = {"services": {"govbiz-" + env}, "platform": PLATFORM}
            if env == "eks":
                stages["gateway"] = {"govbiz-api-gateway"}
            for name, profile in UPSTREAM.items():
                stages["platform/" + profile] = {name}
            for stage, names in stages.items():
                path = ARGO / "applications" / env / stage
                rows = list(yaml.safe_load_all(subprocess.check_output(["kubectl", "kustomize", str(path)])))
                keys = [(r["kind"], r["metadata"]["name"]) for r in rows]
                self.assertCountEqual(keys, [(k, n) for n in names for k in ("Application", "AppProject")])
                for name in names:
                    self.assertLess(keys.index(("AppProject", name)), keys.index(("Application", name)))

    def test_registration_matches_committed_kustomizations(self):
        for env in (*AUTO, *MANUAL):
            revision = SHA if env in MANUAL else None
            units = argo_units(env, ORIGIN, revision=revision)
            raw = subprocess.check_output(["kubectl", "kustomize", str(ARGO / "applications" / env)])
            rows = yaml.safe_load_all(raw.decode().replace("REQUIRED_GIT_SHA", SHA))
            def index(resources):
                return {(row["kind"], row["metadata"]["name"]): row for row in resources}
            self.assertEqual(index(rows), index(row for pair in units.values() for row in pair))

    def test_only_evaluation_git_sha_changes_without_temporary_overlay(self):
        for env in (*AUTO, *MANUAL):
            revision = SHA if env in MANUAL else None
            with patch.object(tempfile, "TemporaryDirectory", side_effect=AssertionError("Unexpected overlay")):
                units = argo_units(env, ORIGIN, revision=revision)
            for name, (project, app) in units.items():
                src, = (ARGO / "applications" / env).rglob(name + ".yaml")
                expected = src.read_text()
                if revision:
                    expected = expected.replace("REQUIRED_GIT_SHA", revision)
                self.assertEqual(app, yaml.safe_load(expected))
                folder = env
                scope, = (ARGO / "projects" / folder).rglob(app["spec"]["project"] + ".yaml")
                self.assertEqual(project, yaml.safe_load(scope.read_text()))
        with self.assertRaises(ValueError):
            argo_units("eks", ORIGIN, revision=SHA)
        with self.assertRaises(ValueError):
            argo_units("local-evaluation", ORIGIN, revision="abc123")

    def test_another_origin_cannot_redirect_registration(self):
        for env in (*AUTO, *MANUAL):
            with self.assertRaisesRegex(ValueError, "fixed Argo CD repository"):
                argo_units(env, "https://github.com/example/GovBiz.git", revision=SHA if env in MANUAL else None)
