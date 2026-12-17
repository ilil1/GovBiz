"""Exercise real Helm and pinned Git input without reading a cluster or using real data."""

import copy
import io
import json
import subprocess
import tarfile
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

import platform_argo as argo
import official_charts as official
from deployment import commit_tree
from deployment_candidate import git_bytes
from test_evaluation_chart import bundle

REPO = "https://github.com/example/GovBiz.git"
MSA = "govbiz-msa"
HELM = argo.ROOT / "infrastructure/gitops/charts"


def render(chart, name, namespace, values, *options):
    result = subprocess.check_output(
        ["helm", "template", name, str(HELM / chart), "-n", namespace, *options, "-f", "-"],
        input=json.dumps(values).encode(), stderr=subprocess.PIPE, timeout=30,
    )
    return [item for item in yaml.safe_load_all(result) if item]


def inventory():
    data = yaml.safe_load((HELM / "govbiz-local-data/values.yaml").read_text())
    data["rabbitmq"]["enabled"] = True
    for item in [*data["stores"].values(), data["rabbitmq"]]:
        item["image"] += "@sha256:" + "a" * 64
        item["pullPolicy"] = "IfNotPresent"
    data["mysqlImage"] += "@sha256:" + "a" * 64
    data["existingClaims"] = {
        name: "restored-" + name for name in
        ("core-mysql", "catalog-mysql", "ops-mysql", "redis", "elasticsearch", "qdrant", "rabbitmq")
    }
    rows = render("govbiz-local-data", "data", MSA, data)
    rows += render("govbiz-evaluation", "prefect", "govbiz-evaluation", bundle()["prefect"])
    rows += render("govbiz-observability", "langfuse", "govbiz-observability", {"node": "fixture"})
    profiles = yaml.safe_load((HELM / "govbiz-platform/profiles.yaml").read_bytes())
    installed = {(layout["namespace"], name): digest for layout in profiles.values()
                 for name, digest in layout.get("imageDigests", {}).items()}
    for row in list(rows):
        if row["kind"] not in ("StatefulSet", "Deployment"):
            continue
        pod = row["spec"]["template"]["spec"]
        namespace, _, workload = argo.identity(row)
        if (namespace, workload) in installed:
            c = pod["containers"][0]
            c["image"] = c["image"].split("@")[0] + "@" + installed[namespace, workload]
        for vol in pod.get("volumes", []):
            if "persistentVolumeClaim" in vol:
                name = vol["persistentVolumeClaim"]["claimName"]
                ns = row["metadata"]["namespace"]
                rows.append({"kind": "PersistentVolumeClaim", "apiVersion": "v1",
                             "metadata": {"namespace": ns, "name": name},
                             "status": {"phase": "Bound"}, "spec": {"volumeName": ns + "-" + name}})
    return rows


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
            for directory in (argo.CHART, argo.GATEWAY, official.UPSTREAM)
            for path in (argo.ROOT / directory).rglob("*") if path.is_file()
        }
        cls.files[official.BUILDER] = (argo.ROOT / official.BUILDER).read_bytes()
        cls.sha = commit_tree(cls.root, cls.files)
        git_bytes(cls.root, "tag", "govbiz-platform-eks/core-mysql/v1.11.1", cls.sha)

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
            values = app["spec"]["source"]["helm"]["valuesObject"]
            self.assertEqual(values["existingClaims"], {"core-mysql": "restored-core-mysql"})
            subprocess.run(
                ["helm", "lint", str(HELM / "govbiz-platform"), "--strict", "-n", MSA, "-f", "-"],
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

    def test_preserve_all_stores_prefect_and_langfuse_with_independent_auto_sync(self):
        original = copy.deepcopy(self.rows)
        result = argo.plan(self.root, REPO, self.sha, self.rows)
        self.assertEqual(self.rows, original)
        self.assertEqual(len(result), 18)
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
            helm = spec["source"]["helm"]
            values = helm["valuesObject"]
            if "govbiz" in values:
                values = values["govbiz"]
                profile = values["profile"]
                self.assertEqual(spec["source"]["path"], f"release/official/{profile}")
                self.assertEqual(helm["valueFiles"], ["govbiz-values.yaml"])
                self.assertEqual(set(values["patches"]), set(official.MANAGED[profile].values()))
                self.assertNotIn("Deployment/evaluation-runner", values["patches"])
                self.assertNotIn("evaluation-runner", [r["metadata"]["name"] for r in values["retained"]])
            else:
                self.assertEqual(spec["source"]["path"], argo.CHART)
                self.assertNotIn(values["profile"], official.CHARTS)
                self.assertNotIn("evaluation-runner", values["resources"].get("Deployment", {}))
            self.assertEqual(spec["source"]["tagPrefix"], "govbiz-platform-eks/" + values["profile"] + "/")
            prefixes.add(spec["source"]["tagPrefix"])
            claims.extend(values["existingClaims"].values())
        self.assertEqual(len(prefixes), 9)
        self.assertEqual(len(claims), 12)
        self.assertIn("restored-core-mysql", claims)
        self.assertIn("restored-prefect", claims)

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

    def test_official_release_from_git_preserves_installed_objects_and_only_replaces_the_reviewed_source(self):
        layouts = yaml.safe_load(self.files[argo.CHART + "/profiles.yaml"])
        charts = {key: official.chart_files(self.files, key, layouts[key]) for key in official.CHARTS}
        revision = official.release_commit(self.root, self.sha, charts)
        for profile in charts:
            git_bytes(self.root, "tag", f"govbiz-platform-eks/{profile}/v1.12.1", revision)
        docs = argo.plan(self.root, REPO, self.sha, self.rows, selected=list(charts))
        argo.verify_baseline(self.root, self.sha, "eks", docs)
        tree = git_bytes(self.root, "archive", revision, "--", official.RELEASE)
        with tempfile.TemporaryDirectory() as tmp, tarfile.open(fileobj=io.BytesIO(tree)) as archive:
            archive.extractall(tmp, filter="data")
            for app in docs[1::2]:
                name = app["metadata"]["name"]
                source = app["spec"]["source"]
                values = source["helm"]["valuesObject"]
                profile = values["govbiz"]["profile"]
                chart = Path(tmp) / source["path"]
                layout = layouts[profile]
                legacy, expected = argo.profile_values(profile, layout, name, argo.index_inventory(self.rows), set())
                options = ("-f", str(chart / "govbiz-values.yaml"))
                deployed = render(chart, name, layout["namespace"], values, *options)
                self.assertEqual(len(deployed), len(expected))
                self.assertEqual({argo.identity(row): row for row in deployed}, expected)
                self.assertFalse(any(row["kind"] in ("Secret", "PersistentVolumeClaim") for row in deployed))
                self.assertNotIn("restored-", str(charts[profile]))
                broken = copy.deepcopy(values)
                claims = broken["govbiz"]["existingClaims"]
                claims[next(iter(claims))] = "new-empty-claim"
                with self.subTest(profile=profile), self.assertRaises(subprocess.CalledProcessError):
                    render(chart, name, layout["namespace"], broken, *options)

                previous = copy.deepcopy(app)
                previous["metadata"]["resourceVersion"] = "322"
                previous["spec"]["source"].update(path=argo.CHART, helm={
                    "releaseName": name, "valuesObject": copy.deepcopy(legacy),
                })
                previous["status"] = {
                    "sync": {"status": "Synced", "revision": self.sha}, "health": {"status": "Healthy"},
                    "operationState": {"phase": "Succeeded", "syncResult": {"revision": self.sha}},
                }
                patch_set = argo.migration_patch(previous, app, legacy_values=legacy)
                self.assertEqual(patch_set, [
                    {"op": "test", "path": "/metadata/resourceVersion", "value": "322"},
                    {"op": "replace", "path": "/spec/source", "value": source},
                    {"op": "add", "path": "/spec/syncPolicy/automated", "value": app["spec"]["syncPolicy"]["automated"]},
                ])
                if profile == "qdrant":
                    self.check_official_cli(Path(tmp), previous, patch_set)
                for change in (
                    lambda obj: obj["spec"]["source"]["helm"]["valuesObject"].update(existingClaims={}),
                    lambda obj: obj["spec"]["source"].update(tagPrefix="unrelated/"),
                    lambda obj: obj["spec"]["syncPolicy"]["automated"].update(prune=True),
                    lambda obj: obj["status"]["sync"].update(status="OutOfSync"),
                ):
                    invalid = copy.deepcopy(previous)
                    change(invalid)
                    with self.assertRaises(ValueError):
                        argo.migration_patch(invalid, app, legacy_values=legacy)
                previous["spec"]["source"].pop("tagPrefix")
                previous["spec"]["source"]["targetRevision"] = self.sha
                previous["spec"]["syncPolicy"]["automated"]["enabled"] = False
                self.assertEqual(argo.migration_patch(previous, app, legacy_values=legacy), patch_set)

    def check_official_cli(self, directory, current, expected):
        inventory_file, existing, output = [directory / f"{name}.json" for name in ("inventory", "current", "patch")]
        inventory_file.write_text(json.dumps({"kind": "List", "items": self.rows}))
        existing.write_text(json.dumps(current))
        args = ["platform_argo", "--inventory", str(inventory_file), "--profile", "qdrant",
                "--revision", self.sha, "--current-application", str(existing), "--output", str(output)]
        log = io.StringIO()
        with patch.object(argo, "ROOT", self.root), patch("sys.argv", args), redirect_stdout(log):
            argo.main()
        self.assertIn("--type=json", log.getvalue())
        self.assertNotIn("restored-qdrant", log.getvalue())
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(output.read_bytes()), json.loads(json.dumps(expected)))

    def test_active_official_workloads_preserve_settings_and_require_complete_storage(self):
        rows = copy.deepcopy(self.rows)
        image = yaml.safe_load((HELM.parent / "environments/evaluation/prefect.yaml").read_bytes())["image"]
        for row in rows:
            namespace, kind, name = argo.identity(row)
            if kind not in ("StatefulSet", "Deployment") or (namespace == MSA and name != "qdrant"):
                continue
            row["spec"]["replicas"] = 1
            pod = row["spec"]["template"]["spec"]
            pod["nodeSelector"] = {"pool": "existing-node"}
            if name == "prefect":
                for container in pod["containers"] + pod.get("initContainers", []):
                    container["image"] = image
                pod["containers"][0].setdefault("env", []).append({"name": "KEEP_ME", "value": "001"})
        apps = argo.plan(self.root, REPO, self.sha, rows, selected=list(official.CHARTS))[1::2]
        self.assertEqual(len(apps), 3)
        for app in apps:
            helm = app["spec"]["source"]["helm"]
            values = helm["valuesObject"]
            config = values["govbiz"]
            profile = config["profile"]
            if profile == "prefect":
                self.assertEqual(values["global"]["prefect"]["image"]["prefectTag"], image.split(":", 1)[1])
                self.assertIn("KEEP_ME", str(config))
            layout = yaml.safe_load(self.files[argo.CHART + "/profiles.yaml"])[profile]
            with tempfile.TemporaryDirectory() as tmp:
                chart = Path(tmp) / profile
                argo.write_files(chart, official.chart_files(self.files, profile, layout))
                if profile == "langfuse":
                    config["retained"].pop()
                else:
                    config["existingClaims"]["unexpected"] = "extra-volume"
                with self.subTest(profile=profile), self.assertRaises(subprocess.CalledProcessError):
                    render(chart, helm["releaseName"], layout["namespace"], values, "-f", str(chart / "govbiz-values.yaml"))

    def test_digest_update_changes_only_the_image_and_keeps_private_settings(self):
        project, app = argo.plan(self.root, REPO, self.sha, self.rows, selected=["prefect"], environment="local")
        self.assertEqual(app["spec"]["source"]["tagPrefix"], "govbiz-platform-local/prefect/")
        name, namespace = project["metadata"]["name"], "govbiz-evaluation"
        values = app["spec"]["source"]["helm"]["valuesObject"]
        layout = yaml.safe_load(self.files[argo.CHART + "/profiles.yaml"])["prefect"]
        with tempfile.TemporaryDirectory() as tmp:
            chart = Path(tmp).resolve() / "prefect"

            def deploy():
                argo.write_files(chart, official.chart_files(self.files, "prefect", layout))
                return render(chart, name, namespace, values, "-f", str(chart / "govbiz-values.yaml"))

            original = deploy()
            pod = next(o for o in original if o["kind"] == "Deployment")["spec"]["template"]["spec"]
            digest = "sha256:" + ("d" if pod["containers"][0]["image"].endswith("e") else "e") * 64
            for container in pod["containers"] + pod["initContainers"]:
                container["image"] = container["image"].split("@")[0] + "@" + digest
            layout["imageDigests"] = {"prefect": digest}
            self.assertEqual(deploy(), original)
            for invalid in ({"prefect": "latest"}, {"other": digest}):
                layout["imageDigests"] = invalid
                with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                    deploy()

    def test_live_metadata_excluded_immutable_service_and_pod_settings_preserved(self):
        rows = copy.deepcopy(self.rows)
        store = next(r for r in rows if argo.identity(r) == (MSA, "StatefulSet", "core-mysql"))
        pod = store["spec"]["template"]["spec"]
        pod["nodeSelector"] = {"pool": "existing"}
        store["metadata"].update(uid="private-id", annotations={
            "kubectl.kubernetes.io/last-applied-configuration": "private-history"})
        store["status"] = {"replicas": 1}
        result = argo.plan(self.root, REPO, self.sha, rows, selected=["core-mysql"])
        values = result[1]["spec"]["source"]["helm"]["valuesObject"]
        self.assertEqual(values["resources"]["StatefulSet"]["core-mysql"]["spec"], store["spec"])
        self.assertNotIn("private-history", str(result))
        self.assertNotIn("private-id", str(result))
        values["existingClaims"]["core-mysql"] = "wrong-claim"
        with self.assertRaises(subprocess.CalledProcessError):
            render("govbiz-platform", "govbiz-data-core-mysql", MSA, values)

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
