"""Exercise real Helm and pinned Git input without reading a cluster or using real data."""

import copy
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

import platform_argo as argo
from deployment import commit_tree
from deployment_candidate import git_bytes
from test_evaluation_chart import bundle

REPO = "https://github.com/example/GovBiz.git"
MSA = "govbiz-msa"
HELM = argo.ROOT / "infrastructure/gitops/charts"


def render(chart, name, namespace, values):
    result = subprocess.check_output(
        ["helm", "template", name, str(HELM / chart), "-n", namespace, "-f", "-"],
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
        cls.sha = commit_tree(cls.root, {
            str(path.relative_to(argo.ROOT)): path.read_bytes()
            for directory in (argo.CHART, argo.GATEWAY)
            for path in (argo.ROOT / directory).rglob("*") if path.is_file()
        })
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
            self.assertEqual(spec["source"]["path"], argo.CHART)
            values = spec["source"]["helm"]["valuesObject"]
            self.assertEqual(spec["source"]["tagPrefix"], "govbiz-platform-eks/" + values["profile"] + "/")
            prefixes.add(spec["source"]["tagPrefix"])
            self.assertNotIn("evaluation-runner", values["resources"].get("Deployment", {}))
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

    def test_digest_update_changes_only_the_image_and_keeps_private_settings(self):
        project, app = argo.plan(self.root, REPO, self.sha, self.rows, selected=["prefect"], environment="local")
        self.assertEqual(app["spec"]["source"]["tagPrefix"], "govbiz-platform-local/prefect/")
        name, namespace = project["metadata"]["name"], "govbiz-evaluation"
        values = app["spec"]["source"]["helm"]["valuesObject"]
        original = render("govbiz-platform", name, namespace, values)
        container = next(o for o in original if o["kind"] == "Deployment")["spec"]["template"]["spec"]["containers"][0]
        new_digest = "sha256:" + ("d" if container["image"].endswith("e") else "e") * 64
        container["image"] = container["image"].split("@")[0] + "@" + new_digest
        with tempfile.TemporaryDirectory() as tmp:
            chart = shutil.copytree(HELM / "govbiz-platform", Path(tmp).resolve() / "updated")
            profiles = yaml.safe_load((chart / "profiles.yaml").read_bytes())
            profiles["prefect"]["imageDigests"] = {"prefect": new_digest}
            (chart / "profiles.yaml").write_text(yaml.safe_dump(profiles))
            self.assertEqual(render(chart, name, namespace, values), original)
            for invalid in ({"prefect": "latest"}, {"other": new_digest}):
                profiles["prefect"]["imageDigests"] = invalid
                (chart / "profiles.yaml").write_text(yaml.safe_dump(profiles))
                with self.assertRaises(subprocess.CalledProcessError):
                    render(chart, name, namespace, values)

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
