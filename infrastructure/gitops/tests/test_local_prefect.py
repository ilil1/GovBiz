"""Verify the two Argo sources against the pinned chart, without touching a cluster."""
import shutil
import tempfile
import unittest
from pathlib import Path

from infrastructure.gitops.scripts.argocd import official_charts
from infrastructure.gitops.scripts.local import prefect_chart
from infrastructure.gitops.scripts.release import evaluation_release as release
from infrastructure.gitops.scripts.release.chart_paths import PREFECT_DIR
from infrastructure.gitops.scripts.validation import check_evaluation
from test_evaluation_chart import bundle, workload


class LocalPrefectTests(unittest.TestCase):
    def test_sources_pin_the_chart_and_git_policy_to_independent_revisions(self):
        value = bundle()["prefect"]
        repo, sha = "https://github.com/example/GovBiz.git", "a" * 40
        sources = prefect_chart.sources(repo, sha, value)
        chart, git = sources
        self.assertEqual(chart["repoURL"], "https://prefecthq.github.io/prefect-helm")
        self.assertEqual(chart["chart"], "prefect-server")
        self.assertEqual(chart["helm"]["valueFiles"], [
            "$values/" + PREFECT_DIR + "/local/values.yaml",
            "$values/" + PREFECT_DIR + "/local/existing-pvc.yaml",
        ])
        self.assertEqual(git, {"repoURL": repo, "ref": "values", "targetRevision": sha,
                               "path": PREFECT_DIR + "/local",
                               "directory": {"include": "networkpolicy.yaml"}})
        self.assertEqual(release.sync_operation({"spec": {"sources": sources}})["sync"]["revisions"],
                         [chart["targetRevision"], sha])
        self.assertEqual(prefect_chart.inspect_sources({"sources": sources}, repo), (sha, chart["helm"]["valuesObject"]))
        git.pop("directory")
        with self.assertRaises(ValueError):
            prefect_chart.inspect_sources({"sources": sources}, repo)

    def test_new_install_creates_and_mounts_its_own_claim(self):
        rows = official_charts.render_kind("prefect", "govbiz-evaluation", "local")
        self.assertCountEqual([r["kind"] for r in rows], ["Deployment", "Service", "PersistentVolumeClaim"])
        claim, = [r for r in rows if r["kind"] == "PersistentVolumeClaim"]
        self.assertEqual(claim["metadata"]["name"], "prefect-sqlite")
        pod = workload(rows)["spec"]["template"]["spec"]
        self.assertEqual([v["persistentVolumeClaim"]["claimName"] for v in pod["volumes"]
                          if "persistentVolumeClaim" in v], ["prefect-sqlite"])
        self.assertNotIn("restored-prefect-database", [x["name"] for x in pod.get("initContainers", [])])

    def test_selected_claim_and_network_policy_survive_direct_chart_rendering(self):
        for claim in ("prefect-restored", "prefect-cutover"):
            values = bundle()
            values["prefect"]["storage"]["existingClaim"] = claim
            rows = check_evaluation.render_bundle(values)["prefect"]
            self.assertCountEqual([r["kind"] for r in rows], ["Service", "Deployment", "NetworkPolicy"])
            spec = workload(rows)["spec"]
            self.assertEqual(spec["replicas"], 0)
            pod = spec["template"]["spec"]
            self.assertEqual(pod["securityContext"]["fsGroup"], 10001)
            self.assertEqual(pod["initContainers"][0]["command"][-1], "/data/prefect.db")
            self.assertEqual([v["persistentVolumeClaim"]["claimName"] for v in pod["volumes"]
                              if "persistentVolumeClaim" in v], [claim])
            self.assertEqual(rows[0]["spec"]["egress"], check_evaluation.prefect_egress())

    def test_wrong_package_or_new_volume_creation_blocks_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / PREFECT_DIR
            shutil.copytree(prefect_chart.ROOT / PREFECT_DIR, folder)
            shutil.copyfile(folder / "local/values.yaml", root / prefect_chart.EXISTING)
            with self.assertRaises(ValueError):
                prefect_chart.render(bundle()["prefect"], "govbiz-evaluation", root)
            next(folder.glob("*.tgz")).write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "digest"):
                prefect_chart.locked_chart(root)
