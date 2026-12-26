"""Offline contracts for the disposable Core rollout. No Docker or AWS needed."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[3]
LAB = ROOT / "infrastructure/gitops/scripts/smoke/core_canary"
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from infrastructure.gitops.scripts.smoke.core_canary import lab


class CoreCanaryTests(unittest.TestCase):
    def test_new_application_waits_for_first_reconciliation(self):
        for current in ({}, {"status": None}, {"status": {"health": {"status": "Healthy"}}}):
            with patch.object(lab, "app", return_value=current), patch.object(lab, "rollout") as rollout:
                self.assertFalse(lab.healthy("current"))
                rollout.assert_not_called()

    def test_isolation_before_writes(self):
        with patch.dict(os.environ, LAB_NAME="govbiz-eks"), patch.object(lab, "run") as command:
            with self.assertRaises(RuntimeError):
                lab.isolated()
            command.assert_not_called()

    def test_real_core_pod_and_canary_only_scrape(self):
        base = yaml.safe_load((ROOT / "infrastructure/gitops/applications/base/core-service/deployment.yaml").read_text())
        for case in ("error", "slow", "good"):
            service, preview, analysis, rollout = lab.manifests(case, "local:trial")
            self.assertEqual(rollout["kind"], "Rollout")
            self.assertEqual(rollout["spec"]["selector"], base["spec"]["selector"])
            self.assertEqual(service["spec"]["selector"], rollout["spec"]["selector"]["matchLabels"])
            pod = rollout["spec"]["template"]["spec"]
            core, proxy = pod["containers"]
            self.assertEqual(core["imagePullPolicy"], "Never")
            self.assertIn({"name": "GOVBIZ_CANARY_METRICS", "value": "true"}, core["env"])
            self.assertEqual({port["port"] for port in preview["spec"]["ports"]}, {8080, 9091})
            self.assertEqual(core["readinessProbe"], base["spec"]["template"]["spec"]["containers"][0]["readinessProbe"])
            self.assertFalse(pod["enableServiceLinks"])
            self.assertEqual(proxy["env"][0]["value"], case)
            strategy = rollout["spec"]["strategy"]["canary"]
            self.assertEqual(strategy["canaryService"], preview["metadata"]["name"])
            first, pause, check, last = strategy["steps"]
            self.assertEqual([first["setWeight"], last["setWeight"]], [50, 100])
            self.assertIn("duration", pause["pause"])
            self.assertEqual(check["analysis"]["args"][0]["value"], case)
            self.assertEqual(check["analysis"]["templates"][0]["templateName"], analysis["metadata"]["name"])

    def test_core_scrape_uses_the_application_port_in_addition_to_the_fault_probe(self):
        resources = []
        with patch.object(lab, "runtime_secret"), patch.object(lab, "pod"), patch.object(lab, "source"), \
                patch.object(lab, "apply", resources.append), patch.object(lab, "init_repo"):
            lab.setup()
        config, = [r["data"]["prometheus.yml"] for r in resources if r["metadata"]["name"] == "metrics"]
        jobs = {j["job_name"]: j for j in yaml.safe_load(config)["scrape_configs"]}
        self.assertEqual(jobs["core"]["metrics_path"], "/internal/core-metrics")
        self.assertEqual(jobs["core"]["static_configs"], [{"targets": ["preview:8080"]}])
        self.assertEqual(jobs["core-canary"]["static_configs"], [{"targets": ["preview:9091"]}])

    def test_metrics_must_not_pass_with_no_samples(self):
        metric = lab.manifests("good", "local:trial")[2]["spec"]["metrics"][0]
        query = metric["provider"]["prometheus"]["query"]
        for key in ("core_probe_errors", "core_probe_slow", "core_probe_samples", ">= 100", "or vector(-1)"):
            self.assertIn(key, query)
        self.assertIn("result[0] < 0", metric["failureCondition"])
        self.assertIn("result[0] > 0.05", metric["failureCondition"])
        self.assertIn("len(result) == 1", metric["successCondition"])

    def test_failure_must_be_for_selected_revision(self):
        status = {"health": {"status": "Degraded"}, "sync": {"revision": "current"},
                  "operationState": {"phase": "Succeeded", "syncResult": {"revision": "current"}}}
        with patch.object(lab, "app", return_value={"status": status, "spec": {"source": {"repoURL": lab.URL}}}):
            self.assertFalse(lab.check_failed(lab.CORE, "older", timed_out=True))
            self.assertFalse(lab.check_failed(lab.CORE, "current", timed_out=False))
            self.assertTrue(lab.check_failed(lab.CORE, "current", timed_out=True))
            status["health"]["status"] = "Healthy"
            self.assertFalse(lab.check_failed(lab.CORE, "current", timed_out=True))

    def test_distinct_ready_image_ids_only(self):
        def pod(digest, ready=True, deleting=False):
            return {"metadata": {"deletionTimestamp": "now"} if deleting else {},
                    "status": {"containerStatuses": [{"name": lab.CORE, "ready": ready, "imageID": digest}]}}
        items = [pod("stable"), pod("candidate", False), pod("old", deleting=True)]
        with patch.object(lab, "kube", return_value=json.dumps({"items": items})):
            self.assertEqual(lab.image_ids(), {"stable"})

    def test_single_service_drill_uses_real_rollback_call_contract(self):
        name = "govbiz-proof-fixture"
        run = lab.run

        def offline(*args, **kwargs):
            if args == ("kubectl", "config", "current-context"):
                return "kind-" + name
            if args[0] == "docker":
                return ""
            self.assertEqual(args[0], "git")
            return run(*args, **kwargs)

        for service in ("core-service", "ai-service"):
            with self.subTest(service=service), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp).resolve()
                ai = service == "ai-service"
                app = lab.gitops.APPS[service]
                # Keep both release tags and rollback checkpoints in the lab's bare repository.
                with (patch.dict(os.environ, LAB_NAME=name, KUBECONFIG=str(work / "kubeconfig"),
                                 GIT_ALLOW_PROTOCOL="file"),
                      patch.multiple(lab, SERVICE=service, APP=app, WORK=work, REPO=work / "repo",
                                     REMOTE=work / "remote.git", AI_MODE=ai, IMAGE=name + (":ai" if ai else ":core"),
                                     run=offline, check_failed=lambda *a, **kw: True),
                      patch.object(lab, "kube", return_value=f"node/{name}-control-plane"),
                      patch.object(lab, "healthy", return_value=True),
                      patch.object(lab, "app", return_value={"spec": {"project": app, "source": {"repoURL": lab.URL}}}),
                      lab.isolated()):
                    lab.init_repo()
                    baseline = lab.commit("baseline", 1)
                    lab.publish(baseline, [service])
                    failed = lab.commit("error", 2, baseline["gitopsRevision"])
                    lab.publish(failed, [service])
                    report = lab.recover(failed, 2)
                    self.assertEqual(report["state"], "verified")
                    restored = report["recoveryRevision"]
                    self.assertEqual(lab.gitops.latest_services([service])[service], ((2, 2), restored))
                    self.assertEqual(lab.git("diff", baseline["gitopsRevision"], restored, "--", "app"), "")
                    refs = lab.git("ls-remote", "--refs", str(lab.REMOTE)).splitlines()
                    checkpoints = lab.gitops.rollback_watch.single_markers(
                        2, 1, service, {ref: sha for sha, ref in (line.split() for line in refs)})
                    cause = "ARGO_SYNC_FAILED" if ai else "ARGO_SYNC_TIMEOUT"
                    self.assertEqual(checkpoints, {
                        f"pending/{failed['sourceSha']}/1/{cause}": failed["gitopsRevision"],
                        "prepared": restored, "verified": failed["gitopsRevision"],
                    })

    def test_ci_and_cleanup(self):
        script = LAB / "run.sh"
        subprocess.run(["bash", "-n", script], check=True)
        workflow = yaml.load((ROOT / ".github/workflows/core-canary.yml").read_text(), Loader=yaml.BaseLoader)
        self.assertIn("backend/core-service/*.gradle", workflow["on"]["pull_request"]["paths"])
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertIn(str(script.relative_to(ROOT)), str(workflow["jobs"]))
        self.assertIn("trap cleanup EXIT", script.read_text())
        self.assertIn("status.txt", workflow["jobs"]["kind-canary"]["steps"][-1]["with"]["path"])
        self.assertLess(script.read_text().index('tee "$LAB_ROOT/status.txt"'), script.read_text().index("kind delete"))
        self.assertIn('KUBECONFIG="$LAB_ROOT/kubeconfig"', script.read_text())
