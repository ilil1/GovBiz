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

    def test_two_builds_and_two_pushes_overlap_and_refill_independently(self):
        catalog_uploading = Event()
        four_active = Barrier(4, timeout=5)
        runner_building = Event()
        next_uploading = Event()
        lock = Lock()
        running = {"build": set(), "push": set()}
        peaks = {"build": 0, "push": 0}
        built = set()

        def command(*args, **kwargs):
            if args[:2] not in (("docker", "build"), ("docker", "push")):
                return self.command(*args, **kwargs)
            stage = args[1]
            ref = args[args.index("--tag") + 1] if stage == "build" else args[2]
            name = ref.split("/")[-1].split(":")[0]
            with lock:
                if stage == "push":
                    self.assertIn(name, built)
                running[stage].add(name)
                peaks[stage] = max(peaks[stage], len(running[stage]))

            # The second build must upload even though the first is still running.
            if stage == "build":
                if name == "core-service":
                    self.assertTrue(catalog_uploading.wait(timeout=5))
                elif name in ("ai-service", "ops-service"):
                    four_active.wait()
                    if name == "ai-service":
                        self.assertTrue(runner_building.wait(timeout=5))
                elif name == "evaluation-runner":
                    runner_building.set()
            elif name in ("core-service", "catalog-service"):
                if name == "catalog-service":
                    catalog_uploading.set()
                four_active.wait()
                if name == "core-service":
                    self.assertTrue(next_uploading.wait(timeout=5))
            else:
                next_uploading.set()

            result = self.command(*args, **kwargs)
            with lock:
                running[stage].remove(name)
                if stage == "build":
                    built.add(name)
            return result

        self.run.side_effect = command
        release.publish(SHA, self.output)
        self.assertEqual(self.check.call_count, 1 + len(release.COMPONENTS))
        self.assertEqual(peaks, {"build": 2, "push": 2})
        self.assertLess(self.pushes.index("catalog-service"), self.pushes.index("core-service"))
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

    def test_first_builds_failing_stop_queued_images_and_prevent_every_push(self):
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

    def test_late_build_failure_blocks_receipt_and_retry_reuses_completed_upload(self):
        published = Event()

        def digest(repository, tag):
            value = self.digest(repository, tag)
            if value:
                published.set()
            return value

        def command(*args, **kwargs):
            if args[:2] == ("docker", "build") and "/catalog-service:" not in args[args.index("--tag") + 1]:
                self.assertTrue(published.wait(timeout=5))
                raise subprocess.CalledProcessError(1, args)
            return self.command(*args, **kwargs)

        self.run.side_effect = command
        with patch.object(release, "digest", side_effect=digest), self.assertRaises(subprocess.CalledProcessError):
            release.publish(SHA, self.output)
        self.assertEqual(self.pushes, ["catalog-service"])
        self.assertFalse(self.output.exists())

        self.run.reset_mock()
        self.run.side_effect = self.command
        release.publish(SHA, self.output)
        builds = [c.args for c in self.run.call_args_list if c.args[:2] == ("docker", "build")]
        self.assertEqual(len(builds), 4)
        self.assertFalse(any("/catalog-service:" in args[args.index("--tag") + 1] for args in builds))
        self.assertCountEqual(self.pushes, release.COMPONENTS)
        release.validate_receipt(json.loads(self.output.read_text()), ENV)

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
        with (
            patch.object(release, "Event", return_value=failed),
            patch.object(release, "build_image"),
            self.assertRaises(subprocess.CalledProcessError),
        ):
            release.build_and_push_images(SHA, refs, self.output.parent, "registry", {})
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[:2], ("docker", "push"))

    def test_upload_failure_stops_queued_builds_and_discards_late_results(self):
        failed = Event()

        def command(*args, **kwargs):
            if args[:2] == ("docker", "build"):
                if "/core-service:" not in args[args.index("--tag") + 1]:
                    self.assertTrue(failed.wait(timeout=5))
            if args[:2] == ("docker", "push"):
                raise subprocess.CalledProcessError(1, args)
            return self.command(*args, **kwargs)

        self.run.side_effect = command
        with patch.object(release, "Event", return_value=failed), self.assertRaises(subprocess.CalledProcessError):
            release.publish(SHA, self.output)
        builds = [c for c in self.run.call_args_list if c.args[:2] == ("docker", "build")]
        pushes = [c for c in self.run.call_args_list if c.args[:2] == ("docker", "push")]
        # Only Core and up to two in-flight builds may start before Core's push fails.
        self.assertLessEqual(len(builds), 3)
        self.assertEqual(len(pushes), 1)
        self.assertIn("/core-service:", pushes[0].args[2])
        self.assertFalse(self.output.exists())

    def test_push_failure_leaves_no_receipt_and_retry_skips_published_image(self):
        self.available = {name: "sha256:" + "b" * 64 for name in release.COMPONENTS[2:]}
        first_pair = Barrier(2, timeout=5)

        def command(*args, **kwargs):
            if args[:2] == ("docker", "push"):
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
        self.assertEqual(len(builds), 1)
        self.assertIn("/catalog-service:", builds[0][builds[0].index("--tag") + 1])
        self.assertEqual(self.pushes, ["core-service", "catalog-service"])
        release.validate_receipt(json.loads(self.output.read_text()), ENV)

    def test_missing_digest_after_push_blocks_receipt(self):
        with patch.object(release, "digest", return_value=None), self.assertRaisesRegex(
            ValueError, "Published image is missing"
        ):
            release.publish(SHA, self.output)
        self.assertIn(len(self.pushes), (1, 2))
        self.assertFalse(self.output.exists())

    def test_debian_packages_use_https_before_first_apt_request(self):
        for service in ("ai-service", "ops-service"):
            dockerfile = (ROOT / "backend" / service / "Dockerfile").read_text()
            for stage in dockerfile.split("FROM "):
                setup, update, _ = stage.partition("apt-get update")
                if not update:
                    continue
                with self.subTest(service=service, stage=stage.splitlines()[0]):
                    self.assertIn("https://deb.debian.org/", setup)
                    if stage.startswith("node:"):
                        self.assertIn("/etc/ssl/certs/ca-certificates.crt", setup)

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
