"""Offline scheduling and failure boundaries for incremental EKS releases."""

from contextlib import redirect_stdout
from io import StringIO
from itertools import combinations
import json
import os
from pathlib import Path
import tempfile
from threading import Barrier
import unittest
from unittest.mock import call, patch

from test_eks_gitops import ENV, TAG, gitops, receipt


class ParallelReleaseTests(unittest.TestCase):
    def setUp(self):
        self.sha = "a" * 40
        self.record = {**receipt(self.sha), "tag": TAG, "gitopsRevision": "b" * 40}
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "receipt.json"
        self.enterContext(patch.dict(os.environ, ENV, EKS_RELEASE_TARGET="eks"))
        self.output = self.enterContext(redirect_stdout(StringIO()))
        self.connect = self.enterContext(patch.object(gitops, "connect"))
        self.enterContext(patch.object(gitops, "release_settings"))
        self.ci = self.enterContext(patch.object(gitops.release, "check"))
        self.source = self.enterContext(patch.object(
            gitops.release.gate, "api", return_value={"object": {"sha": self.sha}},
        ))
        self.publish = self.enterContext(patch.object(gitops, "point_services"))
        self.ready = self.enterContext(patch.object(gitops, "service_ready", return_value=True))
        self.clock = self.enterContext(patch.object(gitops, "time"))
        self.clock.monotonic.return_value = 0

    def wait(self, selected):
        self.record["selection"]["deploy"] = selected
        self.path.write_text(json.dumps(self.record))
        gitops.wait(self.sha, self.path)

    @patch.dict(os.environ, EKS_RELEASE_TARGET="bootstrap", GITHUB_EVENT_NAME="workflow_dispatch")
    def test_bootstrap_checks_four_services_concurrently_before_runner(self):
        first = Barrier(4, timeout=5)
        for delayed in gitops.HTTP_SERVICES:
            with self.subTest(delayed=delayed):
                attempts = {name: 0 for name in gitops.ORDER}

                def check(name, record, settings):
                    attempts[name] += 1
                    if name == gitops.RUNNER:
                        self.assertEqual(attempts[delayed], 2)
                    elif attempts[name] == 1:
                        first.wait()
                    return name != delayed or attempts[name] == 2

                self.ready.side_effect = check
                self.wait(list(gitops.ORDER))
                self.assertEqual(attempts[gitops.RUNNER], 1)
        self.publish.assert_not_called()

    def test_every_subset_publishes_only_selected_tags_and_checks_each_once(self):
        for count in range(len(gitops.ORDER) + 1):
            for subset in combinations(gitops.ORDER, count):
                with self.subTest(subset=subset):
                    self.publish.reset_mock()
                    self.ready.reset_mock()
                    self.ci.reset_mock()
                    self.wait(list(subset))
                    if not subset:
                        self.connect.assert_not_called()
                        self.ci.assert_called_once_with(self.sha)
                        self.publish.assert_not_called()
                        self.ready.assert_not_called()
                        continue
                    batches = [list(subset)]
                    if gitops.OPS in subset and gitops.RUNNER in subset:
                        batches[0].remove(gitops.RUNNER)
                        batches.append([gitops.RUNNER])
                    self.assertEqual(self.publish.call_args_list, [call(self.record, b) for b in batches])
                    self.assertCountEqual([c.args[0] for c in self.ready.call_args_list], subset)
                    self.assertEqual(self.ci.call_args_list, [call(self.sha), call(self.sha)])
        self.clock.sleep.assert_not_called()

    def test_checks_overlap_and_only_ops_blocks_runner_while_web_waits_for_core(self):
        first_checks = Barrier(3, timeout=5)
        responses = {
            gitops.OPS: [False, True],
            "ai-service": [True],
            "core-service": [False, False, False, True],
            gitops.RUNNER: [True],
        }

        def ready(name, record, settings):
            if not self.clock.sleep.called:
                first_checks.wait()
            return responses[name].pop(0)

        def publish(record, names):
            if gitops.RUNNER in names:
                self.assertEqual(responses[gitops.OPS], [])
                self.assertEqual(responses["core-service"], [False, True])
                self.assertEqual(self.ci.call_count, 1)

        self.publish.side_effect = publish
        self.ready.side_effect = ready
        self.wait(list(responses))
        self.assertEqual(self.publish.call_count, 2)
        self.assertTrue(all(not pending for pending in responses.values()))
        self.assertEqual(self.ci.call_count, 2)
        self.assertIn("wait.argo_verified", self.output.getvalue())

    def test_peer_failure_blocks_next_batch_even_if_ops_succeeds(self):
        def ready(name, record, settings):
            if name == "core-service":
                raise gitops.GitOpsDiagnosticError("wait.verify", ValueError(
                    "Argo sync failed; inspect hooks before retrying"
                ), gitops.APPS[name])
            return True

        self.ready.side_effect = ready
        self.assert_blocked("ARGO_SYNC_FAILED")

    def test_new_main_prevents_runner_publication(self):
        self.source.side_effect = [self.source.return_value, {"object": {"sha": "c" * 40}}]
        self.assert_blocked("SOURCE_SUPERSEDED")

    def test_shared_deadline_prevents_runner_publication(self):
        self.clock.monotonic.side_effect = [0, 1199, 1200]
        self.assert_blocked("ARGO_SYNC_TIMEOUT")

    def assert_blocked(self, code):
        with self.assertRaisesRegex(gitops.GitOpsDiagnosticError, code):
            self.wait([gitops.OPS, "core-service", gitops.RUNNER])
        self.publish.assert_called_once_with(self.record, [gitops.OPS, "core-service"])
        self.ci.assert_called_once_with(self.sha)
        self.assertNotIn("wait.argo_verified", self.output.getvalue())

    def test_invalid_selection_is_rejected_before_connecting_or_publishing(self):
        for selected in ([gitops.OPS, gitops.OPS], ["unknown"], None):
            with self.subTest(selected=selected), self.assertRaisesRegex(
                gitops.GitOpsDiagnosticError, "wait.receipt"
            ):
                self.wait(selected)
        self.connect.assert_not_called()
        self.publish.assert_not_called()
