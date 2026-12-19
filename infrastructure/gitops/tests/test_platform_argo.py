"""Exercise real Helm and pinned Git input without reading a cluster or using real data."""

import copy
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

from infrastructure.gitops.scripts.local import bootstrap_data
from infrastructure.gitops.scripts.argocd import platform_argo as argo
from infrastructure.gitops.scripts.argocd import official_charts as official
from infrastructure.gitops.scripts.release.deployment import commit_tree
from infrastructure.gitops.scripts.release.publication_inputs import git_bytes
from test_evaluation_chart import bundle, check

REPO = "https://github.com/example/GovBiz.git"
MSA = "govbiz-msa"
HELM = argo.ROOT / "infrastructure/gitops/charts"


def render(chart, name, namespace, values, *options):
    result = subprocess.check_output(
        ["helm", "template", name, str(chart), "-n", namespace, *options, "-f", "-"],
        input=json.dumps(values).encode(), stderr=subprocess.PIPE, timeout=30,
    )
    return [item for item in yaml.safe_load_all(result) if item]


def inventory():
    rows = bootstrap_data.render_data(bootstrap_data.disposable(rabbitmq=True))
    rows = [r for r in rows if r["kind"] in ("Service", "StatefulSet") and r["metadata"]["name"] != "qdrant-headless"]
    for row in rows:
        if row["kind"] == "StatefulSet":
            container = row["spec"]["template"]["spec"]["containers"][0]
            if row["metadata"]["name"] == "qdrant":
                row["spec"]["template"]["spec"].pop("initContainers", None)
                container["volumeMounts"] = [{"name": "data", "mountPath": "/qdrant/storage"}]
                container["image"] += "@sha256:" + "a" * 64
            if "imagePullPolicy" in container:
                container["imagePullPolicy"] = "IfNotPresent"
            row["spec"].pop("volumeClaimTemplates")
            claim = "restored-" + row["metadata"]["name"]
            row["spec"]["template"]["spec"]["volumes"] = [
                {"name": "data", "persistentVolumeClaim": {"claimName": claim}}
            ]
    rows += check.render_bundle(bundle())["prefect"]
    storage = yaml.safe_load((argo.ROOT / official.values_path("langfuse", "eks")).read_text())
    for row in storage["extraManifests"]:
        if row["kind"] != "Job":
            row["metadata"].pop("annotations")
            rows.append(row)
    # Existing installations had a Service for each app. Keep that inventory
    # in this adoption fixture, independent of the current official chart.
    compose = yaml.safe_load((argo.ROOT / "infrastructure/llmops/compose.yaml").read_text())["services"]
    for app, port in (("langfuse-web", 3000), ("langfuse-worker", 3030)):
        metadata = {"name": app, "namespace": "govbiz-observability"}
        labels = {"app.kubernetes.io/name": app}
        rows.append({"apiVersion": "v1", "kind": "Service", "metadata": metadata.copy(),
                     "spec": {"type": "ClusterIP", "selector": labels, "ports": [{"port": port}]}})
        rows.append({"apiVersion": "apps/v1", "kind": "Deployment", "metadata": metadata.copy(),
                     "spec": {"replicas": 0, "selector": {"matchLabels": labels},
                              "template": {"metadata": {"labels": labels}, "spec": {
                                  "containers": [{"name": app, "image": compose[app]["image"]}]}}}})
    for row in list(rows):
        if row["kind"] not in ("StatefulSet", "Deployment"):
            continue
        pod = row["spec"]["template"]["spec"]
        namespace, _, workload = argo.identity(row)
        if namespace == MSA and workload in argo.DATA_CHARTS:
            chart = argo.ROOT / argo.DATA_CHARTS[workload]
            image = yaml.safe_load((chart / f"environments/local/{workload}/values.yaml").read_text())["image"]
            pod["containers"][0]["image"] = image["repository"] + "@" + image["digest"]
        for vol in pod.get("volumes", []):
            if "persistentVolumeClaim" in vol:
                name = vol["persistentVolumeClaim"]["claimName"]
                ns = row["metadata"]["namespace"]
                rows.append({"kind": "PersistentVolumeClaim", "apiVersion": "v1",
                             "metadata": {"namespace": ns, "name": name},
                             "status": {"phase": "Bound"}, "spec": {"volumeName": ns + "-" + name}})
    return rows


class DataValuesTests(unittest.TestCase):
    def test_disposable_values_require_matching_smoke_release(self):
        for name, directory in argo.DATA_CHARTS.items():
            chart = argo.ROOT / directory
            local = yaml.safe_load((chart / "environments/local" / name / "values.yaml").read_text())
            smoke = yaml.safe_load((chart / "environments/integration-test/values.yaml").read_text())
            with self.subTest(name=name):
                for release, settings in [(name, local | smoke), ("smoke-" + name, local)]:
                    with self.assertRaises(subprocess.CalledProcessError):
                        render(chart, release, MSA, settings)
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
        for profile, path in argo.DATA_CHARTS.items():
            chart = argo.ROOT / path
            values = yaml.safe_load((chart / "environments" / "eks" / profile / "values.yaml").read_text())
            docs = render(chart, "store", MSA, values)
            resources = {doc["kind"]: {profile: {"spec": doc["spec"]}} for doc in docs}
            with self.subTest(profile=profile), self.assertRaises(subprocess.CalledProcessError):
                render(chart, "store", MSA, {"profile": profile, "existingClaims": values["existingClaims"],
                                             "resources": resources})
            other = "redis" if profile.endswith("-mysql") else "core-mysql"
            with self.subTest(profile=profile, other=other), self.assertRaises(subprocess.CalledProcessError):
                render(argo.ROOT / argo.DATA_CHARTS[other], "store", MSA, values)

    def test_environment_files_render_the_expected_storage_and_secret_bindings(self):
        for environment in ("eks", "local"):
            for profile in argo.DATA_CHARTS:
                with self.subTest(environment=environment, profile=profile):
                    source = argo.data_source(REPO, profile, environment)
                    chart = argo.ROOT / source["path"]
                    values = chart / source["helm"]["valueFiles"][0]
                    subprocess.run(["helm", "lint", str(chart), "--strict", "-n", MSA, "-f", str(values)], check=True, capture_output=True, timeout=30)
                    docs = argo.render_data(argo.ROOT, source, MSA)
                    self.assertCountEqual([argo.identity(row) for row in docs],
                                          [(MSA, kind, profile) for kind in ("Service", "StatefulSet")])
                    spec = next(row for row in docs if row["kind"] == "StatefulSet")["spec"]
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
        cls.rows = inventory()
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name).resolve()
        git_bytes(cls.root, "init", "--quiet")
        git_bytes(cls.root, "remote", "add", "origin", REPO)
        cls.files = {
            str(path.relative_to(argo.ROOT)): path.read_bytes()
            for directory in (*argo.DATA_PATHS, argo.GATEWAY, official.UPSTREAM)
            for path in (argo.ROOT / directory).rglob("*") if path.is_file()
        }
        # The inventory represents a restored installation, with its own PVC names and local placement.
        for profile, chart in argo.DATA_CHARTS.items():
            local = cls.files[f"{chart}/environments/local/{profile}/values.yaml"]
            values = yaml.safe_load(local)
            values["existingClaims"][profile] = "restored-" + profile
            cls.files[f"{chart}/environments/eks/{profile}/values.yaml"] = yaml.safe_dump(values).encode()
        cls.sha = commit_tree(cls.root, cls.files)
        git_bytes(cls.root, "tag", "govbiz-data-eks/core-mysql/v1.11.1", cls.sha)

    def git_values(self, app):
        source = app["spec"]["source"]
        helm = source["helm"]
        self.assertNotIn("valuesObject", helm)
        values = yaml.safe_load(self.files[source["path"] + "/" + helm["valueFiles"][0]])
        self.assertEqual(helm["valueFiles"], [f"environments/eks/{values['profile']}/values.yaml"])
        self.assertNotIn("parameters", helm)
        return values

    def test_private_cli_and_helm_lint_use_only_pinned_inputs(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(argo, "ROOT", self.root):
            source, output = Path(directory) / "inventory.json", Path(directory) / "adopt.yaml"
            source.write_text(json.dumps({"kind": "List", "items": self.rows}))
            args = ["platform_argo", "--inventory", str(source), "--profile", "core-mysql",
                    "--revision", self.sha, "--output", str(output)]
            log = io.StringIO()
            with patch("sys.argv", args), redirect_stdout(log):
                argo.main()
                with self.assertRaises(SystemExit):
                    argo.main()
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("restored-core-mysql", log.getvalue())
            project, app = yaml.safe_load_all(output.read_bytes())
            self.assertEqual(project["spec"]["sourceRepos"], [REPO])
            self.assertEqual(app["spec"]["source"]["repoURL"], REPO)
            values = self.git_values(app)
            self.assertEqual(values["existingClaims"], {"core-mysql": "restored-core-mysql"})
            subprocess.run(
                ["helm", "lint", str(HELM / "govbiz-mysql"), "--strict", "-n", MSA, "-f", "-"],
                input=json.dumps(values).encode(), capture_output=True, check=True, timeout=30,
            )

    def test_gateway_keeps_existing_ingress_and_leaves_replica_count_to_hpa(self):
        rows = argo.build(argo.ROOT / argo.GATEWAY)
        pod = next(r for r in rows if r["kind"] == "Deployment")["spec"]
        pod["replicas"] = 3
        next(r for r in rows if r["kind"] == "Service")["spec"]["clusterIP"] = "10.0.0.23"
        project, app = argo.gateway_plan(self.root, REPO, self.sha, rows)
        self.assertEqual(app["spec"]["source"], {
            "repoURL": REPO, "path": argo.GATEWAY, "kustomize": {},
            "tagPrefix": "govbiz-platform-eks/api-gateway/", "targetRevision": ">=1.0.0 <2.0.0",
        })
        self.assertEqual(app["spec"]["ignoreDifferences"][0]["jsonPointers"], ["/spec/replicas"])
        self.assertIn("RespectIgnoreDifferences=true", app["spec"]["syncPolicy"]["syncOptions"])
        self.assertEqual(app["spec"]["syncPolicy"]["automated"],
                         {"enabled": True, "prune": False, "selfHeal": False})
        self.assertEqual({item["kind"] for item in project["spec"]["namespaceResourceWhitelist"]},
                         {r["kind"] for r in rows})
        with self.assertRaises(ValueError):
            argo.gateway_plan(self.root, REPO, self.sha, [r for r in rows if r["kind"] != "Ingress"])
        for kind, change in (
            ("HorizontalPodAutoscaler", lambda spec: spec.update(maxReplicas=12)),
            ("Ingress", lambda spec: spec["rules"][0]["http"]["paths"].pop()),
            ("Service", lambda spec: spec["ports"][0].update(targetPort="other")),
            ("NetworkPolicy", lambda spec: spec.update(egress=[])),
        ):
            altered = copy.deepcopy(rows)
            change(next(r for r in altered if r["kind"] == kind)["spec"])
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "Gateway settings"):
                argo.gateway_plan(self.root, REPO, self.sha, altered)
        pod["template"]["spec"]["containers"][0]["env"].append({"name": "EXTRA", "value": "one"})
        with self.assertRaises(ValueError):
            argo.gateway_plan(self.root, REPO, self.sha, rows)

    def test_preserve_product_stores_with_independent_auto_sync(self):
        original = copy.deepcopy(self.rows)
        profiles = argo.chart_profiles(self.files)
        selected = list(profiles.keys() - official.CHARTS.keys())
        result = argo.plan(self.root, REPO, self.sha, self.rows, selected=selected)
        self.assertEqual(self.rows, original)
        self.assertEqual(len(result), 12)
        claims = []
        prefixes = set()
        for project, app in zip(result[::2], result[1::2], strict=True):
            allowed = {k["kind"] for k in project["spec"]["namespaceResourceWhitelist"]}
            self.assertFalse(allowed & {"PersistentVolumeClaim", "Secret", "Namespace", "PersistentVolume"})
            self.assertEqual(project["spec"]["clusterResourceWhitelist"], [])
            self.assertEqual(project["spec"]["destinations"], [app["spec"]["destination"]])
            spec = app["spec"]
            self.assertEqual(spec["syncPolicy"]["automated"], {"enabled": True, "prune": False, "selfHeal": False})
            self.assertIn("FailOnSharedResource=true", spec["syncPolicy"]["syncOptions"])
            self.assertNotIn("finalizers", app["metadata"])
            self.assertEqual(spec["source"]["targetRevision"], ">=1.0.0 <2.0.0")
            values = self.git_values(app)
            self.assertEqual(spec["source"]["path"], argo.DATA_CHARTS[values["profile"]])
            self.assertNotIn(values["profile"], official.CHARTS)
            self.assertEqual(spec["source"]["tagPrefix"], "govbiz-data-eks/" + values["profile"] + "/")
            prefixes.add(spec["source"]["tagPrefix"])
            claims.extend(values["existingClaims"].values())
        self.assertEqual(len(prefixes), 6)
        self.assertEqual(len(claims), 6)
        self.assertIn("restored-core-mysql", claims)

    def test_switch_a_synced_application_without_overwriting_existing_values_or_hpa(self):
        mysql = argo.plan(self.root, REPO, self.sha, self.rows, selected=["core-mysql"])[1]
        gateway = argo.gateway_plan(self.root, REPO, self.sha, argo.build(argo.ROOT / argo.GATEWAY))[1]
        for desired in (mysql, gateway):
            previous = copy.deepcopy(desired)
            previous["metadata"]["resourceVersion"] = "123"
            previous["spec"]["source"].pop("tagPrefix")
            previous["spec"]["source"]["targetRevision"] = self.sha
            previous["spec"]["syncPolicy"]["automated"]["enabled"] = False
            previous["status"] = {
                "sync": {"status": "Synced", "revision": self.sha}, "health": {"status": "Healthy"},
                "operationState": {"phase": "Succeeded", "syncResult": {"revision": self.sha}},
            }
            self.assertEqual(argo.migration_patch(previous, desired), {
                "metadata": {"resourceVersion": "123"},
                "spec": {"source": {"targetRevision": ">=1.0.0 <2.0.0",
                                    "tagPrefix": desired["spec"]["source"]["tagPrefix"]},
                         "syncPolicy": {"automated": {"enabled": True}}},
            })
            for change in (
                lambda obj: obj["status"]["sync"].update(status="OutOfSync"),
                lambda obj: obj["spec"]["source"].update(targetRevision="main"),
                lambda obj: obj["spec"]["syncPolicy"]["automated"].update(prune=True),
                lambda obj: obj["spec"]["source"].update(helm={"valuesObject": {"existingClaims": {}}}),
                lambda obj: obj["metadata"].update(name="other-application"),
            ):
                invalid = copy.deepcopy(previous)
                change(invalid)
                with self.assertRaises(ValueError):
                    argo.migration_patch(invalid, desired)

    def test_fresh_install_with_stock_helm_for_each_environment(self):
        profiles = argo.chart_profiles(self.files)
        secrets = {"langfuse-runtime", "langfuse-storage"}
        for profile in official.FRESH:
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
                    project, app = argo.plan(self.root, REPO, self.sha, rows, selected=[profile],
                                             environment=environment, fresh=True, secret_names=secrets)
                    self.assertEqual({r["kind"] for r in project["spec"]["namespaceResourceWhitelist"]}, set(kinds))
                    self.assertNotIn("source", app["spec"])
                    self.assertTrue(app["spec"]["syncPolicy"]["automated"]["enabled"])
                    self.assertFalse(app["spec"]["syncPolicy"]["automated"]["prune"])
                    sources = app["spec"]["sources"]
                    self.assertNotIn("valuesObject", sources[0]["helm"])
                    docs = official.render(argo.ROOT, sources, ns)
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
                                official.check_fresh(profile, ns, docs, inventory, seen, environment)
                        with self.assertRaises(official.ChartMismatch):
                            official.check_fresh(profile, ns, docs, {}, secrets, environment)
                    else:
                        claim = "prefect-sqlite" if profile == "prefect" else "qdrant-storage-qdrant-0"
                        with self.assertRaises(official.ChartMismatch):
                            official.check_fresh(profile, ns, docs, {(ns, "PersistentVolumeClaim", claim): {}},
                                                 secrets, environment)
            with self.assertRaisesRegex(official.ChartMismatch, "already exists"):
                argo.plan(self.root, REPO, self.sha, [rows[0], *self.rows], selected=[profile],
                          fresh=True, secret_names=secrets)

    def test_fresh_cli_generates_only_after_published_baseline(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(argo, "ROOT", self.root):
            ns = "govbiz-observability"
            rows = [{"kind": "Namespace", "metadata": {"name": ns}}] + [
                row for row in self.rows if row["kind"] == "PersistentVolumeClaim" and row["metadata"]["namespace"] == ns
                and row["metadata"]["name"] in official.LANGFUSE_STORES]
            inventory_file = Path(directory) / "input.json"
            names = Path(directory) / "secret-names"
            out = Path(directory) / "app.yaml"
            inventory_file.write_text(json.dumps({"kind": "List", "items": rows}))
            names.write_text("secret/langfuse-runtime\nsecret/langfuse-storage\n")
            args = ["platform_argo", "--inventory", str(inventory_file), "--profile", "langfuse",
                    "--fresh", "--secret-names", str(names), "--revision", self.sha, "--output", str(out)]
            version = yaml.safe_load(self.files[official.UPSTREAM + "/langfuse/chart.lock.yaml"])["version"]
            ref = "refs/remotes/origin/" + official.branch("langfuse", "eks", version)
            git_bytes(self.root, "update-ref", ref, self.sha)
            with patch("sys.argv", args), redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit):
                    argo.main()
                self.assertFalse(out.exists())
                git_bytes(self.root, "tag", "govbiz-values-eks/langfuse/v1.12.1", self.sha)
                argo.main()
            project, application = yaml.safe_load_all(out.read_bytes())
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
            self.assertEqual(project["spec"]["sourceRepos"], [official.CHARTS["langfuse"][1], REPO])
            self.assertEqual(application["spec"]["sources"][1]["ref"], "values")
            self.assertNotIn("valuesObject", out.read_text())

    def test_fresh_cli_requires_explicit_profile_and_no_existing_application(self):
        for selected in ([], ["redis"], ["qdrant", "prefect"]):
            with self.assertRaises(ValueError):
                argo.plan(self.root, REPO, self.sha, [], selected=selected, fresh=True)
        rows = [{"kind": "Namespace", "metadata": {"name": MSA}},
                {"kind": "Application", "metadata": {"name": "govbiz-data-qdrant", "namespace": "argocd"}}]
        with self.assertRaisesRegex(official.ChartMismatch, "existing Argo"):
            argo.plan(self.root, REPO, self.sha, rows, selected=["qdrant"], fresh=True)

    def test_upstream_sources_use_only_the_environment_file_and_reject_installed_drift(self):
        profiles = argo.chart_profiles(self.files)
        reasons = {"qdrant": "volumeClaimTemplates", "prefect": "volumes", "langfuse": "Secret/langfuse-app"}
        for environment in ("local", "eks"):
            for profile, (chart, repo) in official.CHARTS.items():
                with self.subTest(environment=environment, profile=profile):
                    sources = official.sources(self.files, profile, environment, REPO, profile)
                    version = yaml.safe_load(self.files[f"{official.UPSTREAM}/{profile}/chart.lock.yaml"])["version"]
                    self.assertEqual(sources, [
                        {"repoURL": repo, "chart": chart, "targetRevision": version,
                         "helm": {"releaseName": profile, "valueFiles": [
                             f"$values/{official.UPSTREAM}/{profile}/{environment}/values.yaml"]}},
                        {"repoURL": REPO, "ref": "values",
                         "targetRevision": f"deploy/values/{environment}/{profile}/{version}"},
                    ])
                    layout = profiles[profile]
                    name = {"prefect": "govbiz-evaluation-prefect", "langfuse": "govbiz-observability",
                            "qdrant": "govbiz-data-qdrant"}[profile]
                    sources = official.sources(self.files, profile, environment, REPO, name)
                    project, app = argo.project_and_application(
                        name, layout["namespace"], sources, official.fresh_resources(profile, environment), environment=environment
                    )
                    self.assertEqual(project["spec"]["sourceRepos"], [repo, REPO])
                    self.assertNotIn("source", app["spec"])
                    self.assertEqual(app["spec"]["sources"], sources)
                    self.assertEqual(app["spec"]["syncPolicy"]["automated"],
                                     {"enabled": True, "prune": False, "selfHeal": False})
                    with self.assertRaisesRegex(official.ChartMismatch, reasons[profile]):
                        argo.plan(self.root, REPO, self.sha, self.rows, selected=[profile], environment=environment)

    def test_active_installation_checks_all_three_products_and_retains_existing_settings(self):
        rows = copy.deepcopy(self.rows)
        for row in rows:
            if row["kind"] in {"Deployment", "StatefulSet"}:
                if row["metadata"]["name"] in argo.DATA_CHARTS and row["metadata"]["namespace"] == MSA:
                    continue
                row["spec"]["replicas"] = 1
                pod = row["spec"]["template"]["spec"]
                pod["nodeSelector"] = {"pool": "existing"}
                pod["containers"][0].setdefault("env", []).append({"name": "KEEP_ME", "value": "001"})
        original = copy.deepcopy(rows)
        with self.assertRaises(official.ChartMismatch) as error:
            argo.plan(self.root, REPO, self.sha, rows)
        for profile in official.CHARTS:
            self.assertIn(profile + ":", str(error.exception))
        self.assertNotIn("KEEP_ME", str(error.exception))
        self.assertEqual(rows, original)

    def test_refuse_to_write_private_output_on_real_chart_difference(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(argo, "ROOT", self.root):
            source, output = Path(directory) / "inventory.json", Path(directory) / "patch.json"
            source.write_text(json.dumps({"kind": "List", "items": self.rows}))
            args = ["platform_argo", "--inventory", str(source), "--profile", "qdrant",
                    "--revision", self.sha, "--output", str(output)]
            with patch("sys.argv", args), self.assertRaisesRegex(SystemExit, "volumeClaimTemplates") as failure:
                argo.main()
            self.assertFalse(output.exists())
            self.assertNotIn("restored-", str(failure.exception))

    def test_exact_match_only_and_in_place_migration_for_both_previous_formats(self):
        profiles = argo.chart_profiles(self.files)
        claims = []
        for profile in official.CHARTS:
            layout = profiles[profile]
            name = {"qdrant": "govbiz-data-qdrant", "prefect": "govbiz-evaluation-prefect",
                    "langfuse": "govbiz-observability"}[profile]
            expected, bindings = argo.installed_resources(layout, name, argo.index_inventory(self.rows), set())
            legacy = argo.previous_official_values(profile, expected, bindings)
            claims.extend(legacy["existingClaims"].values())
            # Model a future chart whose complete output matches the pre-existing inventory.
            with patch.object(official, "render", return_value=list(expected.values())):
                project, app = argo.plan(self.root, REPO, self.sha, self.rows, selected=[profile])
            self.assertEqual({r["kind"] for r in project["spec"]["namespaceResourceWhitelist"]},
                             set(layout["resources"]))
            self.assertNotIn("restored-", str(app))
            previous = copy.deepcopy(app)
            sources = previous["spec"].pop("sources")
            previous["spec"]["source"] = {
                "repoURL": REPO, "path": argo.LEGACY_CHART, **argo.tracking("eks", profile),
                "helm": {"releaseName": name, "valuesObject": copy.deepcopy(legacy)},
            }
            previous["metadata"]["resourceVersion"] = "322"
            previous["status"] = {
                "sync": {"status": "Synced", "revision": self.sha}, "health": {"status": "Healthy"},
                "operationState": {"phase": "Succeeded", "syncResult": {"revision": self.sha}},
            }
            ops = argo.migration_patch(previous, app, legacy_values=legacy)
            self.assertEqual(ops[:3], [
                {"op": "test", "path": "/metadata/resourceVersion", "value": "322"},
                {"op": "remove", "path": "/spec/source"},
                {"op": "add", "path": "/spec/sources", "value": sources},
            ])
            manual = copy.deepcopy(previous)
            manual["spec"]["source"].pop("tagPrefix")
            manual["spec"]["source"]["targetRevision"] = self.sha
            manual["spec"]["syncPolicy"]["automated"]["enabled"] = False
            self.assertEqual(argo.migration_patch(manual, app, legacy_values=legacy), ops)
            previous["spec"]["source"].update(path="release/official/" + profile, helm={
                "releaseName": name, "valueFiles": ["govbiz-values.yaml"],
                "valuesObject": {"govbiz": {"profile": profile, "existingClaims": legacy["existingClaims"]}},
            })
            self.assertEqual(argo.migration_patch(previous, app, legacy_values=legacy), ops)
            for change in (
                lambda obj: obj["spec"]["source"]["helm"]["valuesObject"]["govbiz"].update(existingClaims={}),
                lambda obj: obj["spec"]["source"].update(tagPrefix="unrelated/"),
                lambda obj: obj["spec"]["syncPolicy"]["automated"].update(prune=True),
                lambda obj: obj["status"]["sync"].update(status="OutOfSync"),
            ):
                invalid = copy.deepcopy(previous)
                change(invalid)
                with self.assertRaises(ValueError):
                    argo.migration_patch(invalid, app, legacy_values=legacy)
            for field in ("selector", "replicas"):
                broken = copy.deepcopy(list(expected.values()))
                workload = next(item for item in broken if item["kind"] in ("Deployment", "StatefulSet"))
                workload["spec"].pop(field)
                with self.assertRaises(official.ChartMismatch):
                    official.check_installation(profile, layout["namespace"], broken, expected)
        self.assertEqual(len(claims), 6)
        self.assertIn("restored-prefect", claims)

    def test_live_metadata_excluded_immutable_service_and_pod_settings_preserved(self):
        rows = copy.deepcopy(self.rows)
        store = next(r for r in rows if argo.identity(r) == (MSA, "StatefulSet", "core-mysql"))
        pod = store["spec"]["template"]["spec"]
        pod["nodeSelector"] = {"pool": "existing"}
        with self.assertRaisesRegex(ValueError, "Helm render changed"):
            argo.plan(self.root, REPO, self.sha, rows, selected=["core-mysql"])
        del pod["nodeSelector"]
        container = pod["containers"][0]
        original_image = container["image"]
        container["image"] = "other/mysql@sha256:" + "f" * 64
        with self.assertRaisesRegex(ValueError, "Helm render changed"):
            argo.plan(self.root, REPO, self.sha, rows, selected=["core-mysql"])
        container["image"] = original_image
        secret = pod["containers"][0]["env"][-1]["valueFrom"]["secretKeyRef"]
        original = secret["name"]
        secret["name"] = "unrelated"
        with self.assertRaisesRegex(ValueError, "Helm render changed"):
            argo.plan(self.root, REPO, self.sha, rows, selected=["core-mysql"])
        secret["name"] = original
        store["metadata"].update(uid="private-id", annotations={
            "kubectl.kubernetes.io/last-applied-configuration": "private-history"})
        store["status"] = {"replicas": 1}
        result = argo.plan(self.root, REPO, self.sha, rows, selected=["core-mysql"])
        values = self.git_values(result[1])
        actual = render(HELM / "govbiz-mysql", "govbiz-data-core-mysql", MSA, values)
        self.assertEqual(next(r for r in actual if r["kind"] == "StatefulSet")["spec"], store["spec"])
        self.assertNotIn("private-history", str(result))
        self.assertNotIn("private-id", str(result))
        claim = next(r for r in rows if r["metadata"]["name"] == "restored-core-mysql")
        claim["metadata"]["name"] = "wrong-claim"
        pod["volumes"][0]["persistentVolumeClaim"]["claimName"] = "wrong-claim"
        with self.assertRaisesRegex(ValueError, "Helm render changed"):
            argo.plan(self.root, REPO, self.sha, rows, selected=["core-mysql"])

    def test_prefect_must_not_share_the_results_volume_even_when_selected_alone(self):
        rows = copy.deepcopy(self.rows)
        extra = copy.deepcopy(next(r for r in rows if r["kind"] == "Deployment"
                                   and r["metadata"]["name"] == "prefect"))
        extra["metadata"]["name"] = "evaluation-runner"
        with self.assertRaisesRegex(ValueError, "Another installed workload"):
            argo.plan(self.root, REPO, self.sha, rows + [extra], selected=["prefect"])

    def test_reject_unsafe_or_incomplete_inventory_before_adoption(self):
        for change in (
            lambda r, c: c["status"].update(phase="Pending"),
            lambda r, c: c["metadata"].update(deletionTimestamp="today"),
            lambda r, c: c["metadata"].update(namespace="other"),
            lambda r, c: r["spec"].update(volumeClaimTemplates=[{}]),
            lambda r, c: r["spec"].update(persistentVolumeClaimRetentionPolicy={"whenDeleted": "Delete"}),
            lambda r, c: r["metadata"].update(annotations={"argocd.argoproj.io/tracking-id": "other:apps/x"}),
            lambda r, c: r["metadata"].update(annotations={"meta.helm.sh/release-name": "mysql"}),
            lambda r, c: r["spec"]["template"]["spec"]["containers"][0].update(image="mysql:latest"),
            lambda r, c: r["spec"]["template"]["spec"]["containers"][0].update(
                env=[{"name": "DB_PASSWORD", "value": "literal"}]),
        ):
            rows = copy.deepcopy(self.rows)
            store = next(r for r in rows if argo.identity(r) == (MSA, "StatefulSet", "core-mysql"))
            claim = next(r for r in rows if r["metadata"]["name"] == "restored-core-mysql")
            change(store, claim)
            with self.subTest(change=change), self.assertRaises(ValueError):
                argo.plan(self.root, REPO, self.sha, rows, selected=["core-mysql"])
        for rows in (self.rows + [{"kind": "Secret"}], self.rows + self.rows, []):
            with self.assertRaises(ValueError):
                argo.plan(self.root, REPO, self.sha, rows, selected=["core-mysql"])
