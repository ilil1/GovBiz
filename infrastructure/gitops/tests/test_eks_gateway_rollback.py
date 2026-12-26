"""Exercise Gateway routing and immutable recovery tags without AWS or a cluster."""

import json
import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from rendered_argo import rendered_units
from test_eks_gitops import gitops as g
from infrastructure.gitops.scripts.release.deployment import commit_tree
from infrastructure.gitops.scripts.release.publication_inputs import git_bytes


class GatewayRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = g.build(g.ROOT / g.platform_release.GATEWAY)
        cls.services = {name: g.build(g.ROOT / g.EKS_OVERLAYS / name) for name in ("core-service", g.OPS)}

    def test_both_service_ports_and_gateway_digest(self):
        self.assertRegex(g.gateway_contract(self.rows, self.services), r"^nginx@sha256:[0-9a-f]{64}$")
        for name in self.services:
            services = deepcopy(self.services)
            next(r for r in services[name] if r["kind"] == "Service")["spec"]["ports"][0]["port"] += 1
            with self.subTest(name=name), self.assertRaises(ValueError):
                g.gateway_contract(self.rows, services)

    def test_watch_prefixes_cover_exactly_the_backend_targets(self):
        self.assertEqual(g.rollback_watch.APPS, {**g.APPS, "api-gateway": g.GATEWAY_PREFIX.rstrip("/")})

    def test_wrong_route_prefix_egress_ingress_and_unpinned_image(self):
        for kind, change in (
            ("ConfigMap", lambda r: r["data"].update({
                "nginx.conf.template": r["data"]["nginx.conf.template"].replace("/api/v1/ops", "/api/v2/ops")})),
            ("Ingress", lambda r: r["spec"]["rules"][0]["http"]["paths"].pop(0)),
            ("NetworkPolicy", lambda r: r["spec"].update(egress=[])),
            ("Deployment", lambda r: r["spec"]["template"]["spec"]["containers"][0].update(image="nginx:latest")),
        ):
            rows = deepcopy(self.rows)
            change(next(row for row in rows if row["kind"] == kind))
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                g.gateway_contract(rows, self.services)


class GatewayRelease(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.remote = str(self.root / "origin.git")
        self.receipt = self.root / "gateway.json"
        git_bytes(self.root, "init", "--quiet")
        git_bytes(self.root, "init", "--quiet", "--bare", self.remote)
        self.enterContext(patch.dict(os.environ, GITHUB_ACTIONS="true", GITHUB_RUN_ID="42", GITHUB_RUN_ATTEMPT="2"))
        self.enterContext(patch.object(g, "ROOT", self.root))
        self.enterContext(patch.object(g, "connect"))
        self.ci = self.enterContext(patch.object(g.release, "check"))
        self.enterContext(patch.object(g, "Fork")).return_value.url = self.remote
        self.enterContext(patch.object(g, "check_application"))
        self.manifest = self.enterContext(patch.object(g, "gateway_manifest"))
        self.route = self.enterContext(patch.object(g, "gateway_contract", return_value="nginx@sha256:" + "1" * 64))
        files = {path + "/kustomization.yaml": b"old" for path in g.platform_release.GATEWAY_PATHS}
        self.old = commit_tree(self.root, files)
        files[g.platform_release.GATEWAY + "/kustomization.yaml"] = b"new"
        self.sha = commit_tree(self.root, files, base=self.old)
        git_bytes(self.root, "update-ref", "HEAD", self.sha)
        ref = "refs/tags/" + g.GATEWAY_PREFIX + "v1.41.1"
        git_bytes(self.root, "update-ref", ref, self.old)
        git_bytes(self.root, "push", "--quiet", self.remote, ref, self.sha + ":refs/heads/main",
                  *(self.old + ":refs/tags/" + g.APPS[n] + "/v1.41.1" for n in ("core-service", g.OPS)))
        self.units = rendered_units("eks")
        self.upstream = self.old
        self.enterContext(patch.object(g, "read_application", side_effect=self.read))

    def read(self, name, stage):
        if name == g.GATEWAY_APP:
            return next(self.steps)
        return self.app(self.upstream, name=name)

    def app(self, revision, phase="Succeeded", health="Healthy", name=g.GATEWAY_APP):
        app = deepcopy(self.units[name][1])
        app["status"] = {"sync": {"status": "Synced", "revision": revision}, "health": {"status": health},
                         "operationState": {"phase": phase, "syncResult": {"revision": revision}}}
        return app

    def deploy(self, *steps):
        self.steps = iter(steps)
        g.deploy_gateway(self.sha, self.receipt, timeout=0)

    def tags(self):
        rows = git_bytes(self.root, "ls-remote", "--tags", self.remote, "refs/tags/" + g.GATEWAY_PREFIX + "v1.*")
        return {ref.split("/")[-1]: sha for sha, ref in (line.split() for line in rows.decode().splitlines())}

    def interrupt_rollback(self, *, before=False):
        os.environ["GITHUB_RUN_ATTEMPT"] = "1"
        failed = self.app(self.sha, "Failed")
        # Interrupt before revalidating the failed operation or while observing the restored one.
        self.steps = iter([self.app(self.old), failed] + ([] if before else [failed]))
        original = self.read

        def read(*args):
            try:
                return original(*args)
            except StopIteration:
                raise KeyboardInterrupt

        with patch.object(g, "read_application", side_effect=read), self.assertRaises(KeyboardInterrupt):
            g.deploy_gateway(self.sha, self.receipt)
        self.receipt.unlink()
        os.environ.update(GITHUB_RUN_ATTEMPT="2", GITHUB_TRIGGERING_ACTOR="github-actions[bot]")

    def test_platform_only_resume_before_push_rerenders_routes_and_restores_original_tag(self):
        self.interrupt_rollback(before=True)
        self.assertNotIn("v1.42.2", self.tags())
        self.route.reset_mock()
        with self.assertRaisesRegex(ValueError, "promotion blocked"):
            self.deploy(self.app(self.sha, "Failed"), self.app(self.old))
        self.assertEqual(self.route.call_count, 2)
        self.assertEqual(self.tags(), {"v1.41.1": self.old, "v1.42.1": self.sha, "v1.42.2": self.old})
        self.assertEqual(json.loads(self.receipt.read_bytes())["state"], "restored")

    def test_combined_gateway_resume_after_push_never_redeploys_services(self):
        self.interrupt_rollback()
        self.steps = iter([self.app(self.old)])
        original = self.tags()
        with (patch.object(g, "deploy_services") as deploy, self.assertRaisesRegex(g.GitOpsDiagnosticError,
                "ROLLBACK_VERIFIED")):
            g.deploy(self.sha, self.root / "release.json", {
                "sourceSha": self.sha, "deploy": [], "gateway": {"changed": True, "sha": self.old},
            })
        deploy.assert_not_called()
        self.assertEqual(original, self.tags())
        self.assertEqual(json.loads(self.receipt.read_bytes())["state"], "restored")

    def test_interrupted_gateway_refuses_changed_upstreams_and_bot_fallback(self):
        self.interrupt_rollback(before=True)
        self.upstream = self.sha
        with self.assertRaisesRegex(ValueError, "upstream"):
            self.deploy()
        self.assertNotIn("v1.42.2", self.tags())
        os.environ["GITHUB_RUN_ATTEMPT"] = "3"
        with self.assertRaisesRegex(ValueError, "checkpoint"):
            self.deploy()
        self.assertEqual(len(self.tags()), 2)

    def test_interrupted_gateway_rejects_unobserved_new_core_tag(self):
        self.interrupt_rollback(before=True)
        def change_after_checkpoint(sha):
            if self.ci.call_count == 4:
                git_bytes(self.root, "push", "--quiet", self.remote, sha + ":refs/tags/govbiz-core/v1.43.1")
        self.ci.side_effect = change_after_checkpoint
        with self.assertRaisesRegex(ValueError, "upstream"):
            self.deploy(self.app(self.sha, "Failed"), self.app(self.old))
        self.assertNotIn("v1.42.2", self.tags())

    def test_upstream_drift_after_group_success_blocks_gateway_before_publication(self):
        with (patch.object(g, "connect") as connect, patch.object(g, "check_checkout") as checkout,
              self.assertRaisesRegex(ValueError, "upstream changed")):
            g.deploy_gateway(self.sha, self.receipt, expected_upstreams={"core-service": self.sha, g.OPS: self.old})
        checkout.assert_not_called()
        self.ci.assert_called_once_with(self.sha)
        connect.assert_not_called()
        self.assertEqual(len(self.tags()), 1)

    def test_planned_gateway_rechecks_remote_tag_after_upstreams_finish(self):
        self.steps = iter([self.app(self.old)])
        ref = "refs/tags/" + g.GATEWAY_PREFIX + "v1.41.2"
        git_bytes(self.root, "push", "--quiet", self.remote, self.old + ":" + ref)
        with (patch.object(g.platform_release, "latest_tags", side_effect=AssertionError("local tag lookup")),
              self.assertRaisesRegex(ValueError, "Gateway changed before publication")):
            g.deploy_gateway(self.sha, self.receipt, expected_upstreams={"core-service": self.old, g.OPS: self.old},
                             baseline=((41, 1), self.old))
        self.assertEqual(self.tags(), {"v1.41.1": self.old, "v1.41.2": self.old})

    def test_changed_sync_policy_blocks_release(self):
        app = self.app(self.old)
        app["spec"]["syncPolicy"]["automated"]["prune"] = True
        with self.assertRaisesRegex(ValueError, "policy"):
            self.deploy(app)
        self.assertEqual(len(self.tags()), 1)

    def test_recovered_during_recheck_is_not_rolled_back(self):
        with self.assertRaisesRegex(ValueError, "no longer confirmed"):
            self.deploy(self.app(self.old), self.app(self.sha, "Error"), self.app(self.sha))
        self.assertEqual(len(self.tags()), 2)

    def test_combined_gateway_rejects_wrong_checkout_before_scheduling(self):
        git_bytes(self.root, "update-ref", "HEAD", self.old)
        plan = {"deploy": [], "gateway": {"changed": True}}
        with (patch.object(g, "deploy_services") as schedule,
              self.assertRaisesRegex(ValueError, "tested Actions checkout")):
            g.deploy(self.sha, self.receipt, plan)
        schedule.assert_not_called()
        self.assertEqual(len(self.tags()), 1)

    def test_standalone_gateway_rejects_wrong_checkout_before_publication(self):
        git_bytes(self.root, "update-ref", "HEAD", self.old)
        with self.assertRaisesRegex(ValueError, "tested Actions checkout"):
            self.deploy()
        self.ci.assert_not_called()
        self.assertEqual(len(self.tags()), 1)

    def test_success_only_publishes_odd_tag(self):
        self.deploy(self.app(self.old), self.app(self.sha))
        self.assertEqual(self.tags(), {"v1.41.1": self.old, "v1.42.3": self.sha})
        self.assertEqual(json.loads(self.receipt.read_bytes())["state"], "verified")

    def test_failed_revision_restores_exact_old_commit_and_blocks_web(self):
        failed = self.app(self.sha, "Failed")
        with self.assertRaisesRegex(ValueError, "promotion blocked"):
            self.deploy(self.app(self.old), failed, failed, self.app(self.old))
        self.assertEqual(self.tags(), {"v1.41.1": self.old, "v1.42.3": self.sha, "v1.42.4": self.old})
        self.assertEqual(json.loads(self.receipt.read_bytes())["state"], "restored")
        self.assertEqual(self.ci.call_count, 3)
        self.assertEqual([c.args[1] for c in self.manifest.call_args_list if c.args[0] == "api-gateway"], [self.old, self.sha])

    def test_timed_out_degraded_revision_does_not_loop_if_recovery_fails(self):
        bad = self.app(self.sha, health="Degraded")
        with self.assertRaisesRegex(ValueError, "rollback failed"):
            self.deploy(self.app(self.old), bad, bad, self.app(self.old, "Error"))
        self.assertEqual(len(self.tags()), 3)
        self.assertEqual(json.loads(self.receipt.read_bytes())["state"], "recovering")

    def test_active_operation_must_not_be_replaced(self):
        pending = self.app(self.sha, "Failed")
        pending["operation"] = {"sync": {}}
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.deploy(self.app(self.old), pending)
        self.assertEqual(len(self.tags()), 2)

    def test_unrelated_failure_must_not_trigger_rollback(self):
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            self.deploy(self.app(self.old), self.app(self.old, "Failed"))
        self.assertEqual(len(self.tags()), 2)

    def test_latest_tag_superseded_before_restore(self):
        failed = self.app(self.sha, "Failed")
        with patch.object(g, "latest_tags_by_prefix", side_effect=[
            {"api-gateway": ((41, 1), self.old)}, {"api-gateway": ((43, 1), self.old)}
        ]), self.assertRaisesRegex(ValueError, "changed before publication"):
            self.deploy(self.app(self.old), failed, failed)
        self.assertEqual(len(self.tags()), 2)

    def test_changed_ops_revision_blocks_recovery(self):
        def recheck(sha):
            if self.ci.call_count == 3:
                self.upstream = sha
        self.ci.side_effect = recheck
        with self.assertRaisesRegex(ValueError, "upstream changed"):
            self.deploy(self.app(self.old), self.app(self.sha, "Error"))
        self.assertEqual(len(self.tags()), 2)

    def test_unhealthy_baseline_or_route_mismatch_never_publishes(self):
        with self.assertRaisesRegex(ValueError, "baseline"):
            self.deploy(self.app(self.old, health="Degraded"))
        self.route.side_effect = ValueError("route mismatch")
        with self.assertRaisesRegex(ValueError, "route mismatch"):
            self.deploy()
        self.assertEqual(self.tags(), {"v1.41.1": self.old})
