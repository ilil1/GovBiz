"""Exercise the CodeBuild image stage without AWS, Docker or GitHub credentials."""

import json
from pathlib import Path
import re
import subprocess
import tempfile
from threading import Barrier, Event, Lock
import unittest
from unittest.mock import patch

from test_eks_release import ENV, ROOT, SHA, receipt, release


class EksImageBuildTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.output = Path(directory) / "release.json"
        self.available = {}
        self.pushes = []
        self.registry_lock = Lock()
        self.check = self.enterContext(patch.object(release, "check"))
        self.enterContext(patch.object(release, "settings", return_value=(
            ENV["AWS_ACCOUNT_ID"], ENV["AWS_REGION"], ENV["EKS_CLUSTER_NAME"],
        )))
        self.enterContext(patch.object(release, "aws", return_value={
            "repositories": [{"imageTagMutability": "IMMUTABLE"}],
        }))
        self.enterContext(patch.object(release, "archive"))
        self.enterContext(patch.object(release, "digest", side_effect=self.digest))
        self.run = self.enterContext(patch.object(release, "run", side_effect=self.command))

    def digest(self, repository, tag):
        self.assertEqual(tag, "git-" + SHA)
        with self.registry_lock:
            return self.available.get(repository.removeprefix("govbiz-demo/"))

    def command(self, *args, **kwargs):
        if args[:2] == ("docker", "push"):
            name = args[2].split("/")[-1].split(":")[0]
            with self.registry_lock:
                self.pushes.append(name)
                self.available[name] = "sha256:" + str(len(self.pushes)) * 64
        return subprocess.CompletedProcess(args, 0, SHA)

    def test_two_builds_overlap_and_a_free_slot_starts_the_next_image(self):
        self.assert_parallel_stage("build")

    def test_two_pushes_overlap_and_out_of_order_digests_match_their_services(self):
        self.assert_parallel_stage("push")
        self.assertLess(self.pushes.index("catalog-service"), self.pushes.index("core-service"))

    def assert_parallel_stage(self, stage):
        first_pair = Barrier(2, timeout=5)
        third_started = Event()
        lock = Lock()
        running, finished = set(), set()
        peak = 0

        def command(*args, **kwargs):
            nonlocal peak
            if args[:2] == ("docker", stage):
                ref = args[args.index("--tag") + 1] if stage == "build" else args[2]
                name = ref.split("/")[-1].split(":")[0]
                with lock:
                    running.add(name)
                    peak = max(peak, len(running))
                if name in ("core-service", "catalog-service"):
                    first_pair.wait()
                    if name == "core-service":
                        self.assertTrue(third_started.wait(timeout=5))
                elif name == "ai-service":
                    third_started.set()
                with lock:
                    running.remove(name)
                    finished.add(name)
            if stage == "build" and args[:2] == ("docker", "push"):
                self.assertEqual(finished, set(release.COMPONENTS))
            return self.command(*args, **kwargs)

        self.run.side_effect = command
        release.publish(SHA, self.output)
        self.assertEqual(peak, 2)
        self.assertCountEqual(self.pushes, release.COMPONENTS)
        record = json.loads(self.output.read_text())
        release.validate_receipt(record, ENV)
        self.assertEqual(list(record["images"]), list(release.COMPONENTS))
        for name, ref in record["images"].items():
            self.assertTrue(ref.endswith(f"/{name}@{self.available[name]}"))

    def test_build_selection_skips_reused_images_and_existing_ecr_tags(self):
        self.available["ai-service"] = "sha256:" + "c" * 64
        selected = ["ai-service", "ops-service", "evaluation-runner"]
        plan = {
            "sourceSha": SHA, "build": selected,
            "deploy": ["ops-service", "catalog-service", "ai-service", "evaluation-runner"],
            "reuse": {k: v for k, v in receipt()["images"].items() if k not in selected},
        }
        release.publish(SHA, self.output, plan)
        self.assertCountEqual(self.pushes, ["ops-service", "evaluation-runner"])
        commands = [c.args[:2] for c in self.run.call_args_list]
        self.assertEqual(commands.count(("docker", "login")), 1)
        self.assertEqual(commands.count(("docker", "build")), 2)
        record = json.loads(self.output.read_text())
        self.assertEqual(record["selection"], plan)
        self.assertTrue(plan["reuse"].items() <= record["images"].items())
        self.assertTrue(record["images"]["ai-service"].endswith("@" + self.available["ai-service"]))

    def test_repeated_release_reuses_all_digests_without_docker(self):
        self.available = {name: "sha256:" + "b" * 64 for name in release.COMPONENTS}
        release.publish(SHA, self.output)
        self.assertFalse(any(c.args[0] == "docker" for c in self.run.call_args_list))
        self.assertEqual(json.loads(self.output.read_text())["images"], receipt()["images"])

    def test_failed_build_stops_queued_images_and_prevents_every_push(self):
        def command(*args, **kwargs):
            if args[:2] == ("docker", "build"):
                raise subprocess.CalledProcessError(1, args)
            return self.command(*args, **kwargs)

        self.run.side_effect = command
        with self.assertRaises(subprocess.CalledProcessError):
            release.publish(SHA, self.output)
        builds = [c for c in self.run.call_args_list if c.args[:2] == ("docker", "build")]
        self.assertLessEqual(len(builds), 2)
        self.assertEqual(self.pushes, [])
        self.assertFalse(self.output.exists())

    def test_ci_rerun_during_build_blocks_first_push(self):
        def check(sha):
            if any(c.args[:2] == ("docker", "build") for c in self.run.call_args_list):
                raise ValueError("CI pending")

        self.check.side_effect = check
        with self.assertRaisesRegex(ValueError, "CI pending"):
            release.publish(SHA, self.output)
        self.assertEqual(self.pushes, [])
        self.assertFalse(self.output.exists())

    def test_ci_is_rechecked_before_each_push(self):
        approvals = []
        lock = Lock()

        def check(sha):
            self.assertEqual(sha, SHA)
            if any(c.args[:2] == ("docker", "build") for c in self.run.call_args_list):
                with lock:
                    approvals.append(sha)

        def command(*args, **kwargs):
            if args[:2] == ("docker", "push"):
                with lock:
                    self.assertEqual(approvals.pop(), SHA)
            return self.command(*args, **kwargs)

        self.check.side_effect = check
        self.run.side_effect = command
        release.publish(SHA, self.output)
        self.assertEqual(approvals, [])
        self.assertCountEqual(self.pushes, release.COMPONENTS)

    def test_superseded_main_after_first_push_blocks_later_uploads(self):
        def check(sha):
            # Only the first two uploads can be in flight before a digest is confirmed.
            with self.registry_lock:
                if self.pushes:
                    raise ValueError("source superseded")

        self.check.side_effect = check
        with self.assertRaisesRegex(ValueError, "source superseded"):
            release.publish(SHA, self.output)
        self.assertIn(len(self.pushes), (1, 2))
        self.assertNotIn("ai-service", self.pushes)
        self.assertFalse(self.output.exists())

    def test_peer_still_checking_ci_does_not_push_after_failure(self):
        failed = Event()
        checking = Barrier(2, timeout=5)

        def check(sha):
            if checking.wait() == 0:
                self.assertTrue(failed.wait(timeout=5))

        self.check.side_effect = check
        self.run.side_effect = subprocess.CalledProcessError(1, ["docker", "push"])
        refs = {name: f"registry/govbiz-demo/{name}:git-{SHA}" for name in release.COMPONENTS[:2]}
        with patch.object(release, "Event", return_value=failed), self.assertRaises(subprocess.CalledProcessError):
            release.push_images(SHA, refs, "registry", {})
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[:2], ("docker", "push"))

    def test_push_failure_leaves_no_receipt_and_retry_skips_published_image(self):
        first_pair = Barrier(2, timeout=5)

        def command(*args, **kwargs):
            if args[:2] == ("docker", "push"):
                if "/core-service:" in args[2] or "/catalog-service:" in args[2]:
                    first_pair.wait()
                if "/core-service:" not in args[2]:
                    raise subprocess.CalledProcessError(1, args)
            return self.command(*args, **kwargs)

        self.run.side_effect = command
        with self.assertRaises(subprocess.CalledProcessError):
            release.publish(SHA, self.output)
        self.assertEqual(self.pushes, ["core-service"])
        self.assertFalse(self.output.exists())

        self.run.reset_mock()
        self.run.side_effect = self.command
        release.publish(SHA, self.output)
        builds = [c.args for c in self.run.call_args_list if c.args[:2] == ("docker", "build")]
        self.assertEqual(len(builds), 4)
        self.assertFalse(any("/core-service:" in args[args.index("--tag") + 1] for args in builds))
        self.assertCountEqual(self.pushes, release.COMPONENTS)
        release.validate_receipt(json.loads(self.output.read_text()), ENV)

    def test_missing_digest_after_push_blocks_receipt(self):
        with patch.object(release, "digest", return_value=None), self.assertRaisesRegex(
            ValueError, "Published image is missing"
        ):
            release.publish(SHA, self.output)
        self.assertIn(len(self.pushes), (1, 2))
        self.assertTrue(set(self.pushes) <= {"core-service", "catalog-service"})
        self.assertFalse(self.output.exists())

    def test_core_and_catalog_lock_separate_gradle_caches(self):
        cache_ids = []
        for service in ("core-service", "catalog-service"):
            text = (ROOT / "backend" / service / "Dockerfile").read_text()
            mounts = [dict(item.split("=", 1) for item in mount.split(","))
                      for mount in re.findall(r"^RUN --mount=(\S+)", text, re.MULTILINE)
                      if "target=/root/.gradle" in mount]
            self.assertEqual(len(mounts), 1)
            self.assertEqual(mounts[0]["target"], "/root/.gradle")
            self.assertEqual(mounts[0]["type"], "cache")
            self.assertEqual(mounts[0]["sharing"], "locked")
            self.assertTrue(mounts[0]["id"])
            cache_ids.append(mounts[0]["id"])
        self.assertNotEqual(*cache_ids)
