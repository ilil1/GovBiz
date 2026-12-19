"""Check official chart provenance and the existing SQLite PVC without a cluster."""
from pathlib import Path
import shutil
import tempfile
import unittest

from infrastructure.gitops.scripts.local import prefect_chart
from infrastructure.gitops.scripts.release.chart_paths import EVALUATION_OVERLAYS, PREFIX
from infrastructure.gitops.scripts.validation import check_evaluation
from test_evaluation_chart import bundle, workload


class LocalPrefectTests(unittest.TestCase):
    def test_official_chart_keeps_the_existing_service_and_sqlite_database(self):
        prefect_chart.verify()
        rows = prefect_chart.render(prefect_chart.ROOT)
        self.assertCountEqual([r["kind"] for r in rows], ["Service", "Deployment"])
        spec = workload(rows)["spec"]
        self.assertEqual(spec["replicas"], 0)
        self.assertEqual(spec["selector"]["matchLabels"], {"app.kubernetes.io/name": "prefect"})
        pod = spec["template"]["spec"]
        self.assertEqual(pod["securityContext"]["fsGroup"], 10001)
        self.assertEqual(pod["initContainers"][0]["command"][-1], "/data/prefect.db")
        self.assertEqual(pod["volumes"][0]["persistentVolumeClaim"]["claimName"], "restored-prefect")

    def test_selected_claim_is_not_replaced_by_the_chart_default(self):
        for claim in ("prefect-restored", "prefect-cutover"):
            values = bundle()
            values["prefect"]["storage"]["existingClaim"] = claim
            rows = check_evaluation.render_bundle(values)["prefect"]
            pod = workload(rows)["spec"]["template"]["spec"]
            self.assertEqual([v["persistentVolumeClaim"]["claimName"] for v in pod["volumes"]
                              if "persistentVolumeClaim" in v], [claim])

    def test_changed_manifest_or_automatic_volume_creation_blocks_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for sub in (EVALUATION_OVERLAYS["prefect"], PREFIX + "official-charts/prefect"):
                shutil.copytree(prefect_chart.ROOT / sub, root / sub)
            output = root / EVALUATION_OVERLAYS["prefect"] / "helm-rendered.yaml"
            output.write_text(output.read_text().replace("restored-prefect", "another-claim"))
            with self.assertRaisesRegex(ValueError, "differ"):
                prefect_chart.verify(root)
            folder = root / PREFIX / "official-charts/prefect/local"
            shutil.copyfile(folder / "values.yaml", folder / "existing-pvc.yaml")
            with self.assertRaisesRegex(ValueError, "must not create"):
                prefect_chart.verify(root)
