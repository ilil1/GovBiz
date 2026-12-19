"""Exercise real Helm and pinned Git input without reading a cluster or using real data."""

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml
from rendered_argo import rendered_units

from infrastructure.gitops.scripts.argocd import registration_checks as argo
from infrastructure.gitops.scripts.release import platform_release as release
from infrastructure.gitops.scripts.helm import official_charts as official
from infrastructure.gitops.scripts.release.app_manifests import build
from infrastructure.gitops.scripts.release.deployment import commit_tree
from infrastructure.gitops.scripts.release.publication_inputs import git_bytes

REPO = "https://github.com/ilil1/GovBiz.git"
MSA = "govbiz-msa"
HELM = argo.ROOT / "infrastructure/gitops/charts"


def validate_sources(files, profile, environment, name, sources):
    lock, _ = official.package(files, profile)
    path = official.values_path(profile, environment)
    if not isinstance(yaml.load(files[path], Loader=official.UniqueLoader), dict):
        raise ValueError("Expected environment Helm values")
    chart, ref = sources
    if (set(chart) != {"repoURL", "chart", "targetRevision", "helm"}
            or chart["repoURL"] != lock["repository"] or chart["chart"] != lock["name"]
            or chart["targetRevision"] != lock["version"]
            or chart["helm"] != {"releaseName": name, "valueFiles": ["$values/" + path]}
            or set(ref) != ({"repoURL", "ref", "targetRevision"} | ({"path"} if official.pdb_chart(profile, environment) else set()))
            or ref.get("path") != official.pdb_chart(profile, environment) or ref["ref"] != "values"
            or ref["targetRevision"] != official.branch(profile, environment, lock["version"])):
        raise ValueError("Unexpected chart or Git values reference")


def check_scope(project, namespace, rows):
    scope = project["spec"]
    allowed = scope["namespaceResourceWhitelist"]
    rendered = {(row["apiVersion"].rpartition("/")[0], row["kind"]) for row in rows}
    expected = [{"group": group, "kind": kind} for group, kind in sorted(rendered)]
    if (sorted(allowed, key=lambda rule: (rule["group"], rule["kind"])) != expected
            or scope["destinations"] != [{"server": "https://kubernetes.default.svc", "namespace": namespace}]
            or any(row["metadata"].get("namespace", namespace) != namespace for row in rows)):
        raise ValueError("Rendered resources differ from AppProject scope")


def render(chart, name, namespace, values, *options):
    result = subprocess.check_output(
        ["helm", "template", name, str(chart), "-n", namespace, *options, "-f", "-"],
        input=json.dumps(values).encode(), stderr=subprocess.PIPE, timeout=30,
    )
    return [item for item in yaml.safe_load_all(result) if item]


class DataValuesTests(unittest.TestCase):
    def test_gateway_scope_matches_rendered_groups_kinds_and_namespace(self):
        project, _ = rendered_units("eks")["govbiz-api-gateway"]
        scope = project["spec"]
        scope["namespaceResourceWhitelist"] = [{"group": "apps", "kind": "Deployment"}]
        row = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"namespace": "govbiz-msa"}}
        check_scope(project, "govbiz-msa", [row, row])
        for change in ({"apiVersion": "other/v1"}, {"kind": "Job"}, {"metadata": {"namespace": "other"}}):
            with self.assertRaisesRegex(ValueError, "AppProject scope"):
                check_scope(project, "govbiz-msa", [row | change])

    def test_disposable_values_require_matching_smoke_release(self):
        for name, directory in release.DATA_CHARTS.items():
            chart = argo.ROOT / directory
            local = yaml.safe_load((chart / "environments/local" / name / "values.yaml").read_text())
            smoke = yaml.safe_load((chart / "environments/integration-test/values.yaml").read_text())
            with self.subTest(name=name):
                for release_name, settings in [(name, local | smoke), ("smoke-" + name, local)]:
                    with self.assertRaises(subprocess.CalledProcessError):
                        render(chart, release_name, MSA, settings)
                rows = render(chart, "smoke-" + name, MSA, local | smoke)
                spec = next(row["spec"] for row in rows if row["kind"] == "StatefulSet")
                self.assertNotIn("volumes", spec["template"]["spec"])
                self.assertEqual(spec["volumeClaimTemplates"][0]["spec"]["resources"]["requests"]["storage"], "1Gi")
                self.assertEqual(spec["template"]["spec"]["containers"][0]["image"], smoke["smoke"]["image"])

    def test_split_templates_reject_invalid_inputs_and_scope_image_pins(self):
        chart = HELM / "govbiz-mysql"
        values = yaml.safe_load((chart / "environments/eks/core-mysql/values.yaml").read_text())
        image = {"repository": "registry.example.org:5000/db/mysql", "digest": "sha256:" + "b" * 64}
        docs = render(chart, "store", MSA, {**values, "image": image})
        spec = next(row["spec"] for row in docs if row["kind"] == "StatefulSet")
        self.assertEqual(spec["template"]["spec"]["containers"][0]["image"],
                         image["repository"] + "@" + image["digest"])
        for namespace, override in [
            ("other", {}), (MSA, {"existingClaims": {"ops-mysql": "other"}}),
            (MSA, {"image": {"repository": "mysql"}}), (MSA, {"image": {"digest": image["digest"]}}),
            (MSA, {"image": {**image, "digest": "latest"}}), (MSA, {"image": {**image, "digest": "sha256:1234"}}),
            (MSA, {"image": {**image, "repository": "mysql:latest"}}),
            (MSA, {"image": "example.org/mysql:latest"}), (MSA, {"replicas": 2}),
        ]:
            with self.subTest(namespace=namespace, override=override), self.assertRaises(subprocess.CalledProcessError):
                render(chart, "store", namespace, {**values, **override})

    def test_data_charts_require_profile_settings_and_reject_full_resource_overrides(self):
        for profile, path in release.DATA_CHARTS.items():
            chart = argo.ROOT / path
            values = yaml.safe_load((chart / "environments" / "eks" / profile / "values.yaml").read_text())
            docs = render(chart, "store", MSA, values)
            resources = {doc["kind"]: {profile: {"spec": doc["spec"]}} for doc in docs}
            with self.subTest(profile=profile), self.assertRaises(subprocess.CalledProcessError):
                render(chart, "store", MSA, {"profile": profile, "existingClaims": values["existingClaims"],
                                             "resources": resources})
            other = "redis" if profile.endswith("-mysql") else "core-mysql"
            with self.subTest(profile=profile, other=other), self.assertRaises(subprocess.CalledProcessError):
                render(argo.ROOT / release.DATA_CHARTS[other], "store", MSA, values)

    def test_environment_files_render_the_expected_storage_and_secret_bindings(self):
        for environment in ("eks", "local"):
            for profile in release.DATA_CHARTS:
                with self.subTest(environment=environment, profile=profile):
                    project, app = rendered_units(environment)["govbiz-data-" + profile]
                    source = app["spec"]["source"]
                    chart = argo.ROOT / source["path"]
                    values = chart / source["helm"]["valueFiles"][0]
                    subprocess.run(["helm", "lint", str(chart), "--strict", "-n", MSA, "-f", str(values)], check=True, capture_output=True, timeout=30)
                    docs = render(chart, source["helm"]["releaseName"], MSA, yaml.safe_load(values.read_text()))
                    check_scope(project, MSA, docs)
                    expected = [(MSA, kind, profile) for kind in ("Service", "StatefulSet")]
                    spec = next(row for row in docs if row["kind"] == "StatefulSet")["spec"]
                    if environment == "eks":
                        expected.append((MSA, "PodDisruptionBudget", profile + "-singleton"))
                        budget, = [row for row in docs if row["kind"] == "PodDisruptionBudget"]
                        official.check_budget(profile, budget, spec["template"])
                    self.assertCountEqual([argo.identity(row) for row in docs], expected)
                    self.assertEqual(spec["replicas"], 1)
                    self.assertNotIn("volumeClaimTemplates", spec)
                    self.assertEqual(spec["persistentVolumeClaimRetentionPolicy"],
                                     {"whenDeleted": "Retain", "whenScaled": "Retain"})
                    pod = spec["template"]["spec"]
                    claims = [v for v in pod["volumes"] if "persistentVolumeClaim" in v]
                    self.assertEqual([v["persistentVolumeClaim"]["claimName"] for v in claims], [profile])
                    self.assertIn(claims[0]["name"], [m["name"] for m in pod["containers"][0]["volumeMounts"]])
                    self.assertEqual(pod.get("nodeSelector", {}),
                                     {"govbiz.io/workload-pool": "application"} if environment == "eks" else {})
                    container = pod["containers"][0]
                    image = yaml.safe_load(values.read_text())["image"]
                    self.assertEqual(container["image"], image["repository"] + "@" + image["digest"])
                    self.assertNotIn("parameters", source["helm"])
                    refs = {item["name"]: item["valueFrom"]["secretKeyRef"]
                            for item in container.get("env", []) if "valueFrom" in item}
                    expected = {}
                    if profile.endswith("-mysql"):
                        self.assertEqual("--datadir=/var/lib/mysql/db" in container["args"], environment == "eks")
                        expected = {key: {"name": profile + "-runtime", "key": key}
                                    for key in ("MYSQL_PASSWORD", "MYSQL_ROOT_PASSWORD")}
                    elif profile == "rabbitmq":
                        expected = {
                            "RABBITMQ_DEFAULT_PASS": {"name": "rabbitmq-runtime", "key": "RABBITMQ_PASSWORD"},
                            "RABBITMQ_ERLANG_COOKIE": {"name": "rabbitmq-runtime", "key": "RABBITMQ_ERLANG_COOKIE"},
                        }
                    self.assertEqual(refs, expected)


class PlatformArgoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ns = "govbiz-observability"
        cls.rows = [{"kind": "PersistentVolumeClaim", "metadata": {"namespace": ns, "name": name}}
                    for name in official.LANGFUSE_STORES]
        storage = yaml.safe_load((argo.ROOT / official.values_path("langfuse", "eks")).read_text())
        cls.rows.extend(row for row in storage["extraManifests"] if row["kind"] == "Service")
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name).resolve()
        git_bytes(cls.root, "init", "--quiet")
        git_bytes(cls.root, "remote", "add", "origin", REPO)
        cls.files = {
            str(path.relative_to(argo.ROOT)): path.read_bytes()
            for directory in (*release.DATA_PATHS, *release.GATEWAY_PATHS, official.UPSTREAM)
            for path in (argo.ROOT / directory).rglob("*") if path.is_file()
        }
        cls.sha = commit_tree(cls.root, cls.files)

    def test_gateway_bootstrap_uses_kustomize_and_leaves_replicas_to_hpa(self):
        project, app = rendered_units("eks")["govbiz-api-gateway"]
        self.assertEqual(app["spec"]["source"], {
            "repoURL": REPO, "path": release.GATEWAY, "kustomize": {},
            **release.tracking("eks", "api-gateway"),
        })
        check_scope(project, MSA, build(argo.ROOT / app["spec"]["source"]["path"]))
        self.assertEqual(app["spec"]["project"], project["metadata"]["name"])
        self.assertEqual(app["spec"]["source"]["path"], release.GATEWAY)
        self.assertEqual(app["spec"]["source"]["tagPrefix"], "govbiz-platform-eks/api-gateway/")
        self.assertEqual(app["spec"]["ignoreDifferences"], [{
            "group": "apps", "kind": "Deployment", "name": "api-gateway",
            "namespace": MSA, "jsonPointers": ["/spec/replicas"],
        }])

    def test_inventory_refuses_secrets_and_duplicate_resources(self):
        with self.assertRaisesRegex(ValueError, "Secrets"):
            argo.index_inventory([{"kind": "Secret"}])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            argo.index_inventory([self.rows[0], self.rows[0]])

    def test_inventory_requires_live_namespace_without_reading_chart_files(self):
        for rows in ([], [{"kind": "Namespace", "metadata": {"name": MSA, "deletionTimestamp": "pending"}}]):
            with self.assertRaisesRegex(official.ChartMismatch, "missing namespace"):
                argo.fresh_install(REPO, rows, "qdrant", build(argo.ARGO / "applications/eks/platform/qdrant"))
        with patch.object(official, "package", side_effect=AssertionError("CI only")):
            _, app = argo.fresh_install(REPO, [{"kind": "Namespace", "metadata": {"name": MSA}}], "qdrant",
                                        build(argo.ARGO / "applications/eks/platform/qdrant"))
        self.assertEqual(app["spec"]["destination"]["namespace"], MSA)

    def test_fresh_install_with_stock_helm_for_each_environment(self):
        profiles = release.chart_profiles(self.files)
        secrets = {"langfuse-runtime", "langfuse-storage"}
        self.assertEqual(set(argo.OFFICIAL_APPS), set(official.CHARTS))
        for profile in official.FRESH:
            self.assertFalse(profiles[profile].get("imageDigests"))
            ns = profiles[profile]["namespace"]
            for environment in ("eks", "local"):
                with self.subTest(profile=profile, environment=environment):
                    kinds = official.fresh_resources(profile, environment)
                    rows = [{"kind": "Namespace", "metadata": {"name": ns}}]
                    if profile == "langfuse":
                        prerequisite = "Service" if environment == "local" else "PersistentVolumeClaim"
                        rows += [row for row in self.rows if row["kind"] == prerequisite
                                 and row["metadata"]["namespace"] == ns
                                 and row["metadata"]["name"] in official.LANGFUSE_STORES]
                    preview = build(argo.ARGO / "applications" / environment / "platform" / profile)
                    project, app = argo.fresh_install(REPO, rows, profile, preview,
                                             environment=environment, secret_names=secrets)
                    self.assertEqual({r["kind"] for r in project["spec"]["namespaceResourceWhitelist"]}, set(kinds))
                    self.assertNotIn("source", app["spec"])
                    self.assertTrue(app["spec"]["syncPolicy"]["automated"]["enabled"])
                    self.assertFalse(app["spec"]["syncPolicy"]["automated"]["prune"])
                    sources = app["spec"]["sources"]
                    self.assertNotIn("valuesObject", sources[0]["helm"])
                    validate_sources(self.files, profile, environment, app["metadata"]["name"], sources)
                    docs = official.render(argo.ROOT, sources, ns)
                    official.check_rendered(profile, ns, docs, environment)
                    check_scope(project, ns, docs)
                    for obj in docs:
                        if profile == "langfuse" and obj["kind"] == "StatefulSet":
                            continue
                        if obj["kind"] not in ("Deployment", "StatefulSet"):
                            continue
                        pod = obj["spec"]["template"]
                        expected = {"qdrant": "qdrant", "prefect": "prefect", "langfuse": "langfuse-web"}
                        self.assertEqual(pod["metadata"]["labels"]["app.kubernetes.io/name"], expected[profile])
                        env = {v["name"]: v.get("value") for v in pod["spec"]["containers"][0].get("env", [])}
                        if profile == "prefect":
                            self.assertEqual(env["PREFECT_SERVER_SERVICES_SCHEDULER_ENABLED"], "true")
                        if profile == "langfuse":
                            self.assertEqual(env["CLICKHOUSE_USER"], "langfuse")
                            self.assertEqual(env["TELEMETRY_ENABLED"], "false")
                    inventory = argo.index_inventory(rows[1:])
                    if profile == "langfuse":
                        for seen in [set(), secrets | {"langfuse-app"}]:
                            with self.assertRaises(official.ChartMismatch):
                                official.check_inventory(profile, ns, inventory, seen, environment)
                        with self.assertRaises(official.ChartMismatch):
                            official.check_inventory(profile, ns, {}, secrets, environment)
                    else:
                        claim = "prefect-sqlite" if profile == "prefect" else "qdrant-storage-qdrant-0"
                        with self.assertRaises(official.ChartMismatch):
                            official.check_inventory(profile, ns, {(ns, "PersistentVolumeClaim", claim): {}},
                                                 secrets, environment)
                    existing = next(obj for obj in docs if obj["kind"] in ("Deployment", "StatefulSet"))
                    # Helm may omit the namespace when it inherits the release namespace.
                    key = (ns, existing["kind"], existing["metadata"]["name"])
                    with self.assertRaisesRegex(official.ChartMismatch, "already exists"):
                        official.check_inventory(profile, ns, {**inventory, key: existing},
                                             secrets, environment)

    def test_fresh_cli_checks_only_selected_preview_and_published_baseline(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(argo, "ROOT", self.root):
            ns = "govbiz-observability"
            rows = [{"kind": "Namespace", "metadata": {"name": ns}}] + [
                row for row in self.rows if row["kind"] == "PersistentVolumeClaim" and row["metadata"]["namespace"] == ns
                and row["metadata"]["name"] in official.LANGFUSE_STORES]
            inventory_file = Path(directory) / "input.json"
            names = Path(directory) / "secret-names"
            inventory_file.write_text(json.dumps({"kind": "List", "items": rows}))
            names.write_text("secret/langfuse-runtime\nsecret/langfuse-storage\n")
            args = ["registration_checks", "--inventory", str(inventory_file), "--profile", "langfuse",
                    "--fresh", "--secret-names", str(names), "--revision", self.sha, "--context", "test-eks", "--print-path"]
            version = yaml.safe_load(self.files[official.UPSTREAM + "/langfuse/chart.lock.yaml"])["version"]
            ref = "refs/remotes/origin/" + official.branch("langfuse", "eks", version)
            git_bytes(self.root, "update-ref", ref, self.sha)
            path = argo.ARGO / "applications/eks/platform/langfuse"
            preview = yaml.safe_dump_all(build(path)).encode()
            check_output = subprocess.check_output

            def dry_run(cmd, **kwargs):
                if cmd[0] != "kubectl":
                    return check_output(cmd, **kwargs)
                self.assertEqual(cmd, ["kubectl", "--context", "test-eks", "-n", "argocd", "create",
                                       "--dry-run=server", "-k", str(path), "-o", "yaml"])
                return preview

            result = io.StringIO()
            with (patch("sys.argv", args), redirect_stdout(result),
                  patch("infrastructure.gitops.scripts.release.evaluation_release.evaluation_units", side_effect=AssertionError("Unexpected YAML scan")),
                  patch.object(subprocess, "check_output", side_effect=dry_run)):
                with self.assertRaises(SystemExit):
                    argo.main()
                self.assertEqual(result.getvalue(), "")
                git_bytes(self.root, "tag", "govbiz-values-eks/langfuse/v1.12.1", self.sha)
                argo.main()
                self.assertEqual(result.getvalue().strip(), str(path))
                preview = preview.replace(REPO.encode(), b"unexpected-origin")
                with self.assertRaises(SystemExit):
                    argo.main()

    def test_fresh_cli_requires_explicit_profile_and_no_existing_application(self):
        for args in ([], ["--profile", "redis"], ["--profile", "qdrant", "--profile", "prefect"]):
            with patch("sys.argv", ["registration_checks", "--fresh", "--inventory", "input", "--context", "test-eks", "--print-path",
                                    "--revision", self.sha, *args]), patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit):
                    argo.main()
        rows = [{"kind": "Namespace", "metadata": {"name": MSA}},
                {"kind": "Application", "metadata": {"name": "govbiz-data-qdrant", "namespace": "argocd"}}]
        with self.assertRaisesRegex(official.ChartMismatch, "existing Argo"):
            argo.fresh_install(REPO, rows, "qdrant", build(argo.ARGO / "applications/eks/platform/qdrant"))
