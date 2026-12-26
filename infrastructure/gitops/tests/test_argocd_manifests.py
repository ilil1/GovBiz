"""Validate every declared Argo CD deployment unit, including optional local plans."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
from rendered_argo import rendered_units

from infrastructure.gitops.scripts.argocd import registration_checks
from infrastructure.gitops.scripts.argocd.registration_checks import ARGO
from infrastructure.gitops.scripts.release.evaluation_release import evaluation_units
from infrastructure.gitops.scripts.helm import official_charts as official
from infrastructure.gitops.scripts.release import platform_release as platform

ORIGIN = "https://github.com/ilil1/GovBiz.git"
SHA = "b" * 40
UPSTREAM = {"govbiz-evaluation-prefect": "prefect", "govbiz-observability": "langfuse",
            "govbiz-data-qdrant": "qdrant"}
PLATFORM = set(UPSTREAM) | {"govbiz-data-" + profile for profile in platform.DATA_CHARTS}
SERVICES = {"govbiz-" + n.removesuffix("-service"): n for n in (
    "core-service", "catalog-service", "ai-service", "ops-service", "evaluation-runner")}
AUTO = {"eks": PLATFORM | set(SERVICES) | {"govbiz-api-gateway"}, "local": PLATFORM | {"govbiz-local"}}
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
    def test_only_admin_projects_can_target_the_controller_namespace(self):
        allowed = set()
        for path in (ARGO / "projects").rglob("*.yaml"):
            project = yaml.safe_load(path.read_text())
            self.assertEqual(project["metadata"]["namespace"], "govbiz-gitops", path)
            for dest in project["spec"]["destinations"]:
                namespace = dest["namespace"]
                self.assertNotIn("*", namespace, path)
                if namespace == "govbiz-gitops":
                    allowed.add(project["metadata"]["name"])
        self.assertEqual(allowed, {"govbiz-argo-rollouts", "govbiz-eks-release"})

    def test_all_units_and_sync_contracts(self):
        expected = {
            "applications/eks/foundation/govbiz-eks-foundation.yaml",
            "projects/eks/foundation/govbiz-eks-foundation.yaml",
            "applications/eks/mysql-backup/govbiz-mysql-backup.yaml",
            "projects/eks/mysql-backup/govbiz-mysql-backup.yaml",
            "applications/eks/release-rbac/govbiz-eks-release.yaml",
            "projects/eks/release-rbac/govbiz-eks-release.yaml",
            "release-rbac/release-rbac.yaml",
            "applications/eks/platform/argo-rollouts/govbiz-argo-rollouts.yaml",
            "projects/eks/argo-rollouts/govbiz-argo-rollouts.yaml",
            "applications/eks/platform/prometheus/govbiz-prometheus.yaml",
            "projects/eks/prometheus/govbiz-prometheus.yaml",
            "applications/eks/platform/grafana/govbiz-grafana.yaml",
            "projects/eks/grafana/govbiz-grafana.yaml",
            "applications/eks/platform/cluster-autoscaler/govbiz-cluster-autoscaler.yaml",
            "projects/eks/cluster-autoscaler/govbiz-cluster-autoscaler.yaml",
        }
        for env, names in AUTO.items():
            units = rendered_units(env)
            self.assertEqual(set(units), names)
            for name in names:
                stage = "platform" if name in PLATFORM else "gateway" if name == "govbiz-api-gateway" else "services"
                if name in SERVICES:
                    stage = "services/" + SERVICES[name]
                folder = f"{stage}/{UPSTREAM[name]}" if name in UPSTREAM else stage
                expected.add(f"applications/{env}/{folder}/{name}.yaml")
                scope = env
                group = UPSTREAM.get(name, "data" if name in BUDGET_PROJECTS else stage)
                expected.add(f"projects/{scope}/{group}/{name}.yaml")
                with self.subTest(env=env, name=name):
                    project, app = units[name]
                    self.check_declaration(project, app)
                    retries = 5 if env == "eks" or name == "govbiz-local" else 0
                    self.check_policy(app, True, retries)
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
            units = evaluation_units(ORIGIN, revision=SHA)
            self.assertEqual(len(units), len(components))
            for component in components:
                name = project_name + "-" + component
                expected.add(f"applications/{env}/{name}.yaml")
                project, app = units[name]
                self.check_declaration(project, app)
                self.check_policy(app, False, 0)
                self.assertNotIn("REQUIRED_GIT_SHA", str(app))
                self.assertIn(SHA, str(app))
        self.assertEqual({str(p.relative_to(ARGO)) for p in ARGO.rglob("*.yaml")},
                         expected | {"argocd-config.yaml"})

    def test_backup_only_manages_archive_objects_after_services(self):
        path = ARGO / "applications/eks/mysql-backup"
        self.assertTrue(path.is_dir(), "Missing dedicated EKS backup registration")
        project, app = rendered_units("eks/mysql-backup")["govbiz-mysql-backup"]
        self.check_declaration(project, app)
        self.check_policy(app, True, 5)
        self.assertEqual(app["spec"]["source"], {
            "repoURL": ORIGIN, "targetRevision": platform.ARCHIVE_BRANCH,
            "path": platform.ARCHIVE_PATH + "/overlays/eks", "kustomize": {},
        })
        self.assertEqual(project["spec"]["sourceRepos"], [ORIGIN])
        self.assertEqual(project["spec"]["destinations"], [
            {"namespace": "govbiz-msa", "server": "https://kubernetes.default.svc"}])
        self.assertCountEqual(project["spec"]["namespaceResourceWhitelist"], [
            {"group": "batch", "kind": "CronJob"}, {"group": "", "kind": "ServiceAccount"},
            {"group": "", "kind": "PersistentVolumeClaim"}, {"group": "", "kind": "ConfigMap"}])

    def test_invalid_values_and_source_overrides_are_rejected_before_render(self):
        for field, value in (("valueFiles", ["environments/local/redis/values.yaml"]),
                             ("parameters", [{"name": "replicas", "value": "2"}])):
            _, app = rendered_units("eks")["govbiz-data-redis"]
            app["spec"]["source"]["helm"][field] = value
            with self.assertRaisesRegex(ValueError, "Unexpected data chart"):
                validate_data_source(app["spec"]["source"], "redis", "eks")

    def test_eks_budget_permissions_and_environment_isolation(self):
        self.assertEqual(len(BUDGET_PROJECTS), 8)
        units = {env: rendered_units(env) for env in AUTO}
        permission = {"group": "policy", "kind": "PodDisruptionBudget"}
        for env, expected in (("eks", set(SERVICES) | BUDGET_PROJECTS), ("local", set())):
            allowed = {name for name, (project, _) in units[env].items()
                       if permission in project["spec"]["namespaceResourceWhitelist"]}
            self.assertEqual(allowed, expected, env)
        for name in BUDGET_PROJECTS:
            local = units["local"][name][0]["spec"]
            eks = units["eks"][name][0]["spec"]
            self.assertEqual(eks, {**local, "namespaceResourceWhitelist": local["namespaceResourceWhitelist"] + [permission]})

        def permissions(env):
            project = units[env]["govbiz-observability"][0]
            return {r["kind"] for r in project["spec"]["namespaceResourceWhitelist"]}

        self.assertIn("Job", permissions("eks"))
        self.assertNotIn("Job", permissions("local"))
        self.assertNotIn("StatefulSet", permissions("local"))

    def test_duplicate_platform_project_is_rejected_by_kustomize(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(registration_checks, "ARGO", Path(tmp)):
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
        if app["metadata"]["name"] in ("govbiz-core", "govbiz-ai", "govbiz-api-gateway"):
            self.assertNotIn("ignoreDifferences", app["spec"])
        self.assertEqual(policy["syncOptions"], ["FailOnSharedResource=true"])

    def test_cluster_tracking(self):
        config = yaml.safe_load((ARGO / "argocd-config.yaml").read_text())
        self.assertEqual(config["metadata"], {"name": "argocd-cm", "namespace": "govbiz-gitops"})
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
            stages = {"services": set(SERVICES) if env == "eks" else {"govbiz-local"}, "platform": PLATFORM}
            if env == "eks":
                stages["release-rbac"] = {"govbiz-eks-release"}
                stages["mysql-backup"] = {"govbiz-mysql-backup"}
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

    def test_rendered_environments_match_declared_resources(self):
        for env in AUTO:
            for name, (project, app) in rendered_units(env).items():
                for folder, row in (("projects", project), ("applications", app)):
                    path, = (ARGO / folder / env).rglob(name + ".yaml")
                    self.assertEqual(row, yaml.safe_load(path.read_bytes()))

    def test_only_evaluation_git_sha_changes_without_temporary_overlay(self):
        with patch.object(tempfile, "TemporaryDirectory", side_effect=AssertionError("Unexpected overlay")):
            units = evaluation_units(ORIGIN, revision=SHA)
        raw = subprocess.check_output(["kubectl", "kustomize", str(ARGO / "applications/local-evaluation")])
        self.assertEqual(raw.count(b"REQUIRED_GIT_SHA"), 2)
        expected = list(yaml.safe_load_all(raw.decode().replace("REQUIRED_GIT_SHA", SHA)))
        project = units["govbiz-evaluation-prefect"][0]
        self.assertCountEqual(expected, [project, *(app for _, app in units.values())])
        for revision in (None, "", "abc123", "a" * 41):
            with self.assertRaises(ValueError):
                evaluation_units(ORIGIN, revision=revision)

    def test_another_origin_cannot_redirect_registration(self):
        other = "https://github.com/example/GovBiz.git"
        for env in AUTO:
            for project, app in rendered_units(env).values():
                with self.assertRaisesRegex(ValueError, "fixed Argo CD repository"):
                    registration_checks.git_source(project, app, other)
        with self.assertRaisesRegex(ValueError, "fixed Argo CD repository"):
            evaluation_units(other, revision=SHA)
