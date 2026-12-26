"""Exercise build gates, workflow/IAM wiring offline."""

import hashlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[3]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "infrastructure/eks/scripts" / filename
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release = load("eks_release", "release.py")
SHA = "a" * 40
ENV = {
    "GITHUB_REPOSITORY": release.SOURCE,
    "GOVBIZ_RELEASE_BRANCH": "main",
    "EKS_RELEASE_ENABLED": "true",
    "AWS_ACCOUNT_ID": "123456789012",
    "AWS_REGION": "ap-southeast-2",
    "EKS_CLUSTER_NAME": "govbiz-eks",
    "KUBECONFIG": "/tmp/test-kube",
}


def receipt():
    return {
        "schema": 1,
        "repository": release.SOURCE,
        "sourceSha": SHA,
        "account": ENV["AWS_ACCOUNT_ID"],
        "region": ENV["AWS_REGION"],
        "cluster": ENV["EKS_CLUSTER_NAME"],
        "images": {
            name: f"123456789012.dkr.ecr.ap-southeast-2.amazonaws.com/govbiz-demo/{name}@sha256:"
            + "b" * 64
            for name in release.COMPONENTS
        },
    }


class EksReleaseTests(unittest.TestCase):
    def test_publication_archives_shared_packages_and_builds_from_repository_root(self):
        commands, archives = [], {}

        def command(*args, **kwargs):
            commands.append(args)
            return subprocess.CompletedProcess(args, 0, SHA if args[:2] == ("git", "rev-parse") else "fixture")

        def archive(sha, paths, target):
            self.assertEqual(sha, SHA)
            archives[target.name] = (paths, target)

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(release, "check"),
            patch.object(release, "settings", return_value=(ENV["AWS_ACCOUNT_ID"], ENV["AWS_REGION"], ENV["EKS_CLUSTER_NAME"])),
            patch.object(release, "run", side_effect=command),
            patch.object(release, "aws", return_value={"repositories": [{"imageTagMutability": "IMMUTABLE"}]}),
            patch.object(release, "digest", side_effect=lambda repo, tag: (
                "sha256:" + "b" * 64 if any(
                    args[:2] == ("docker", "push") and args[2].endswith(f"/{repo}:{tag}")
                    for args in commands
                ) else None
            )),
            patch.object(release, "archive", side_effect=archive),
        ):
            release.publish(SHA, Path(directory) / "receipt.json")
        builds = [args for args in commands if args[:2] == ("docker", "build")]
        self.assertEqual(len(builds), len(release.COMPONENTS))
        by_service = {args[args.index("--tag") + 1].split("/")[-1].split(":")[0]: args for args in builds}
        self.assertEqual(set(by_service), set(release.COMPONENTS))
        for service, build in by_service.items():
            paths, source = archives[service]
            runner = service == "evaluation-runner"
            expected = release.RUNNER_PATHS if runner else release.SERVICE_PATHS.get(service, ("backend/" + service,))
            self.assertEqual(paths, expected)
            context = source if runner or service in release.SERVICE_PATHS else source / "backend" / service
            self.assertEqual(Path(build[-1]), context)
            dockerfile = source / ("infrastructure/llmops/Dockerfile.runner" if runner else "backend/" + service + "/Dockerfile")
            self.assertEqual(Path(build[build.index("--file") + 1]), dockerfile)

    def test_only_explicitly_enabled_selected_main_can_release(self):
        self.assertEqual(release.SOURCE, "ilil1/GovBiz")
        with patch.dict(os.environ, ENV):
            self.assertEqual(release.authority().repository, release.SOURCE)
        for change in (
            {"GITHUB_REPOSITORY": "SKNETWORKS-FAMILY-AICAMP/SKN34-4th-1Team"},
            {"GITHUB_REPOSITORY": "someone/SKN34-4th-1Team"},
            {"GOVBIZ_RELEASE_BRANCH": "skn-451"},
            {"EKS_RELEASE_ENABLED": "false"},
        ):
            with (
                patch.dict(os.environ, {**ENV, **change}),
                self.assertRaises(ValueError),
            ):
                release.authority()

    def test_required_ci_gate_and_current_head_are_both_checked(self):
        get = Mock(return_value={"object": {"sha": SHA}})
        with (
            patch.dict(os.environ, ENV),
            patch.object(release.gate, "ci_blocked_reason", return_value=None) as ci,
        ):
            release.check(SHA, get)
            self.assertEqual(ci.call_args.args[0], SHA)
            self.assertEqual(get.call_count, 2)
        with (
            patch.dict(os.environ, ENV),
            patch.object(
                release.gate,
                "ci_blocked_reason",
                return_value="ci_jobs_not_successful_or_incomplete:ci.yml",
            ),
            self.assertRaisesRegex(ValueError, "Required CI"),
        ):
            release.check(SHA, get)

    def test_head_change_during_ci_blocks_release(self):
        get = Mock(
            side_effect=[{"object": {"sha": SHA}}, {"object": {"sha": "d" * 40}}]
        )
        with (
            patch.dict(os.environ, ENV),
            patch.object(release.gate, "ci_blocked_reason", return_value=None),
            self.assertRaisesRegex(ValueError, "changed during"),
        ):
            release.check(SHA, get)

    def test_unready_ci_never_authenticates_or_builds(self):
        with (
            patch.object(release, "check", side_effect=ValueError("CI pending")),
            patch.object(release, "settings") as settings,
        ):
            with self.assertRaisesRegex(ValueError, "CI pending"):
                release.publish(SHA, Path("never-created"))
            settings.assert_not_called()

    def test_ecr_lookup_distinguishes_missing_image_from_lookup_failure(self):
        for response, expected in (
            (
                {"images": [{"imageId": {"imageDigest": "sha256:" + "b" * 64}}]},
                "sha256:" + "b" * 64,
            ),
            ({"failures": [{"failureCode": "ImageNotFound"}]}, None),
        ):
            with patch.object(release, "aws", return_value=response):
                self.assertEqual(
                    release.digest("govbiz-demo/core-service", "git-" + SHA), expected
                )
        for response in (
            {},
            {"failures": [{"failureCode": "AccessDenied"}]},
            {"images": [{"imageId": {"imageDigest": "latest"}}]},
        ):
            with (
                patch.object(release, "aws", return_value=response),
                self.assertRaises(ValueError),
            ):
                release.digest("govbiz-demo/core-service", "git-" + SHA)

    def test_receipt_rejects_other_account_registry_tag_and_missing_runner(self):
        release.validate_receipt(receipt(), ENV)
        for mutate in (
            lambda r: r.update(account="999999999999"),
            lambda r: r.update(repository="someone/else"),
            lambda r: r.update(repository="SKNETWORKS-FAMILY-AICAMP/SKN34-4th-1Team"),
            lambda r: r["images"].update({"core-service": "docker.io/app:latest"}),
            lambda r: r["images"].pop("evaluation-runner"),
            lambda r: r.update(sourceSha="main"),
        ):
            record = receipt()
            mutate(record)
            with self.assertRaises(ValueError):
                release.validate_receipt(record, ENV)

    def test_archive_uses_only_tracked_selected_inputs(self):
        with tempfile.TemporaryDirectory() as temp:
            root, output = Path(temp) / "repo", Path(temp) / "archive"
            root.mkdir()
            output.mkdir()
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / "web").mkdir()
            (root / "web/index.txt").write_text("tracked")
            (root / "private.txt").write_text("not selected")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.com",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "-qm",
                    "fixture",
                ],
                check=True,
            )
            sha = subprocess.check_output(
                ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
            ).strip()
            (root / "web/.env").write_text("UNTRACKED_SECRET")
            with patch.object(release, "ROOT", root):
                release.archive(sha, ("web",), output)
            self.assertEqual((output / "web/index.txt").read_text(), "tracked")
            self.assertFalse((output / "web/.env").exists())
            self.assertFalse((output / "private.txt").exists())

    def test_backend_plan_survives_job_output_between_clean_runners(self):
        jobs = yaml.load((ROOT / ".github/workflows/eks-release.yml").read_text(), Loader=yaml.BaseLoader)["jobs"]
        build = next(s["run"] for s in jobs["backend-build"]["steps"] if s.get("id") == "build")
        deploy = next(s["run"] for s in jobs["backend-deploy"]["steps"] if "BUILD_RECEIPT" in s.get("env", {}))
        # Exercise the workflow's actual serialization without AWS, GitHub or a cluster.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "outputs"
            env = dict(os.environ, GITHUB_OUTPUT=str(output), SOURCE_SHA=SHA)
            record = {"sourceSha": SHA, "selection": {"deploy": ["core-service"],
                      "gateway": {"changed": True, "version": [41, 1], "sha": "c" * 40},
                      "baselines": {"core-service": "b" * 40}}, "images": {"core-service": "digest"}}
            (root / "release.json").write_text(json.dumps(record, indent=2))
            export = next(line for line in build.splitlines() if "GITHUB_OUTPUT" in line)
            subprocess.run(["bash", "-ec", export], env={**env, "RUNNER_TEMP": tmp}, check=True)
            value, = output.read_text().splitlines()
            self.assertTrue(value.startswith("receipt="))

            destination = root / "deploy"
            destination.mkdir()
            env["RUNNER_TEMP"] = str(destination)
            restore = deploy[deploy.index("if [["):deploy.index("python3 -B")]
            env["BUILD_REQUIRED"] = "true"
            subprocess.run(["bash", "-ec", restore], env={**env, "BUILD_RECEIPT": value.partition("=")[2]},
                           check=True)
            self.assertEqual(json.loads((destination / "release.json").read_text()), record)
            missing = subprocess.run(["bash", "-ec", restore], env={**env, "BUILD_RECEIPT": ""},
                                     capture_output=True)
            self.assertNotEqual(missing.returncode, 0)
            (destination / "release.json").unlink()
            subprocess.run(["bash", "-ec", restore], env={**env, "BUILD_REQUIRED": "false"}, check=True)
            self.assertFalse((destination / "release.json").exists())
            for job in ("backend-build", "backend-deploy", "release-check", "backend-reuse"):
                step, = [s for s in jobs[job]["steps"] if "BACKEND_PLAN" in s.get("env", {})]
                self.assertEqual(step["env"]["BACKEND_PLAN"], "${{ needs.release-plan.outputs.plan }}")
                save = next(line for line in step["run"].splitlines() if "BACKEND_PLAN" in line)
                subprocess.run(["bash", "-ec", save], env={**env, "BACKEND_PLAN": json.dumps(record["selection"])}, check=True)
                self.assertEqual(json.loads((destination / "plan.json").read_text()), record["selection"])
                self.assertNotEqual(subprocess.run(["bash", "-ec", save], env={**env, "BACKEND_PLAN": ""},
                                                   capture_output=True).returncode, 0)

    def test_deduplication_requires_an_actual_successful_automatic_release(self):
        run = dict(id=12, head_sha=SHA, event="workflow_run", head_branch="main", status="completed",
                   conclusion="success", head_repository={"full_name": release.SOURCE})
        jobs = {name: {"name": name, "conclusion": "success", "steps": []}
                for name in ("gate", "platform-publish", "backend-plan", "web-plan", "web-promote", "pre-build-check", "platform-rollout")}
        def previous():
            get = Mock(side_effect=[{"workflow_runs": [run]}, {"jobs": list(jobs.values()), "total_count": len(jobs)}])
            return release.verified_runs("b" * 40, get)[0]
        with patch.dict(os.environ, GITHUB_EVENT_NAME="workflow_run", GITHUB_RUN_ID="13", GITHUB_RUN_ATTEMPT="1", GITHUB_SHA=SHA):
            self.assertEqual(previous(), run)
            for change in ({"conclusion": "failure"}, {"event": "workflow_dispatch"}, {"id": 13}):
                with patch.dict(run, change):
                    self.assertIsNone(previous())
            for change in ({"GITHUB_EVENT_NAME": "workflow_dispatch"}, {"GITHUB_RUN_ATTEMPT": "2"}):
                with patch.dict(os.environ, change):
                    self.assertIsNone(previous())
            with patch.dict(jobs["platform-publish"], conclusion="skipped"):
                self.assertIsNone(previous())
            jobs["web-promote"]["conclusion"] = "skipped"
            self.assertIsNone(previous())
            jobs["pre-build-check"]["conclusion"] = "skipped"
            jobs["platform-rollout"] = {"name": "platform-rollout", "conclusion": "skipped"}
            jobs["backend-deploy"] = {"name": "backend-deploy", "conclusion": "success"}
            jobs["web-plan"]["steps"] = [{"name": "Web inputs unchanged", "conclusion": "success"}]
            self.assertEqual(previous(), run)
            with patch.dict(jobs["platform-rollout"], conclusion="failure"):
                self.assertIsNone(previous())
            jobs["backend-deploy"]["conclusion"] = "skipped"
            self.assertIsNone(previous())
            jobs["backend-verify"] = {"name": "backend-verify", "conclusion": "success"}
            self.assertEqual(previous(), run)
            jobs["backend-verify"]["conclusion"] = "skipped"
            jobs["backend-reuse"] = {"name": "backend-reuse", "conclusion": "success"}
            self.assertIsNone(previous())
            get = Mock(side_effect=[{"workflow_runs": [run]}, {"jobs": list(jobs.values()), "total_count": len(jobs)}])
            self.assertEqual(release.verified_runs(SHA, get), (None, None, True))
            self.assertEqual(release.verified_runs(SHA, Mock(side_effect=OSError())), (None, None, False))

    def test_platform_verification_advances_without_replacing_the_last_backend_check(self):
        def run(number):
            return dict(id=number, head_sha=f"{number:040x}", event="workflow_run", head_branch="main",
                        status="completed", conclusion="success", head_repository={"full_name": release.SOURCE})

        def jobs(backend, rollout):
            names = ("gate", "platform-publish", "release-plan", "platform-rollout", backend)
            rows = [dict(name=name, conclusion=rollout if name == "platform-rollout" else "success")
                    for name in names]
            rows[2]["steps"] = [dict(name="Web inputs unchanged", conclusion="success")]
            return {"total_count": len(rows), "jobs": rows}

        skipped = {"total_count": 1, "jobs": [dict(name="platform-publish", conclusion="skipped")]}
        first = {"workflow_runs": [run(n) for n in range(116, 101, -1)]}
        redis = jobs("backend-reuse", "success")
        backend = jobs("backend-deploy", "skipped")
        with patch.dict(os.environ, GITHUB_EVENT_NAME="workflow_run", GITHUB_RUN_ID="117", GITHUB_RUN_ATTEMPT="1"):
            get = Mock(side_effect=[first, *([skipped] * 15), {"workflow_runs": [run(101), run(100)]}, redis, backend])
            self.assertEqual(release.verified_runs(SHA, get), (run(100), 101, False))
            self.assertIn("page=2", get.call_args_list[16].args[0])
            failed = dict(run(100), conclusion="failure")
            get = Mock(side_effect=[{"workflow_runs": [run(101), failed, run(99)]}, redis])
            self.assertEqual(release.verified_runs(SHA, get), (None, 101, False))
            get = Mock(side_effect=[{"workflow_runs": [run(101), run(100)]}, jobs("release-check", "skipped"),
                                    jobs("backend-reuse", "success")])
            self.assertEqual(release.verified_runs(SHA, get), (run(101), 100, False))

    def test_merged_web_history_requires_both_live_check_and_promotion(self):
        run = dict(id=42, head_sha=SHA, event="workflow_run", head_branch="main", status="completed",
                   conclusion="success", head_repository={"full_name": release.SOURCE})
        jobs = {name: dict(name=name, conclusion="success", steps=[]) for name in
                ("gate", "release-plan", "platform-publish", "platform-rollout", "release-check", "web-promote")}
        with patch.dict(os.environ, GITHUB_EVENT_NAME="workflow_run", GITHUB_RUN_ID="43", GITHUB_RUN_ATTEMPT="1"):
            for skipped in (None, "release-check", "web-promote", "release-plan"):
                rows = [dict(job, conclusion="skipped" if name == skipped else "success")
                        for name, job in jobs.items()]
                get = Mock(side_effect=[{"workflow_runs": [run]}, {"jobs": rows, "total_count": len(rows)}])
                self.assertEqual(release.verified_runs(SHA, get), (None, None, skipped is None))

    def test_verification_mode_handles_web_only_manual_and_retried_releases(self):
        for action, expected in (("deploy", "none"), ("verify", "live"), ("reuse", "reuse")):
            self.assertEqual(release.verification_mode(action, "false", "", "workflow_run", "1"), expected)
            live = "none" if action == "deploy" else "live"
            self.assertEqual(release.verification_mode(action, "false", "", "workflow_run", "2"), live)
            self.assertEqual(release.verification_mode(action, "", "eks", "workflow_dispatch", "1"), live)
            self.assertEqual(release.verification_mode(action, "false", "all", "workflow_dispatch", "1"), live)
            for event, target in (("workflow_run", ""), ("workflow_dispatch", "all")):
                self.assertEqual(release.verification_mode(action, "true", target, event, "1"), "web")
                with self.assertRaises(ValueError):
                    release.verification_mode(action, "", target, event, "1")
        with self.assertRaises(ValueError):
            release.verification_mode("deploy", "true", "eks", "workflow_dispatch", "1")
        with self.assertRaises(ValueError):
            release.verification_mode("", "true", "", "workflow_run", "1")

    def test_history_stops_at_three_pages(self):
        get = Mock(return_value={"workflow_runs": [{}] * 15})
        self.assertEqual(len(list(release.release_history(get, "repo"))), 45)
        self.assertEqual(get.call_count, 3)

    def test_platform_failure_blocks_record_reuse_live_checks_and_web_build(self):
        jobs = yaml.load((ROOT / ".github/workflows/eks-release.yml").read_text(), Loader=yaml.BaseLoader)["jobs"]
        guard = ("(needs.platform-rollout.result == 'success' || (needs.platform-rollout.result == 'skipped' && "
                 "needs.platform-publish.outputs.rollout_required == 'false'))")
        for name in ("backend-reuse", "release-check"):
            self.assertIn("platform-rollout", jobs[name]["needs"])
            self.assertIn(guard, " ".join(jobs[name]["if"].split()))
        self.assertIn("github.run_attempt != '1'", jobs["release-check"]["if"])
        env = jobs["platform-publish"]["steps"][-1]["env"]
        for domain in ("backend", "platform"):
            key = domain + "_verified_run"
            self.assertEqual(env[key.upper()], "${{ needs.gate.outputs." + key + " }}")
            self.assertEqual(jobs["gate"]["outputs"][key], "${{ steps.gate.outputs." + key + " }}")

    def test_release_checkout_depth_and_caches(self):
        jobs = yaml.load((ROOT / ".github/workflows/eks-release.yml").read_text(), Loader=yaml.BaseLoader)["jobs"]
        depths = {name: job["steps"][0]["with"].get("fetch-depth", "1") for name, job in jobs.items()}
        self.assertEqual(depths["backend-reuse"], "1")
        self.assertIn("github.run_attempt == '1'", depths["backend-build"])
        self.assertIn("verifiedBaseline.run && '1' || '0'", depths["backend-build"])
        for job in ("release-plan", "backend-deploy", "platform-rollout"):
            self.assertEqual(depths[job], "0")
        for name, job in jobs.items():
            steps = job["steps"]
            uses = [step.get("uses", "").split("@")[0] for step in steps]
            if any("pip install" in step.get("run", "") for step in steps):
                options = steps[uses.index("actions/setup-python")]["with"]
                self.assertEqual(options["cache"], "pip")
                self.assertEqual(options["cache-dependency-path"], "infrastructure/gitops/scripts/requirements.txt")
            if job["runs-on"].startswith("codebuild-"):
                index = uses.index("actions/cache")
                cache = steps[index]
                self.assertRegex(cache["uses"], r"@[0-9a-f]{40}$")
                self.assertEqual(cache["with"]["path"], "${{ runner.temp }}/eks-tools/kubectl")
                self.assertIn(cache["with"]["key"].split("-")[-1], steps[index + 1]["run"])

    def test_kubectl_cache_is_verified_before_use(self):
        jobs = yaml.load((ROOT / ".github/workflows/eks-release.yml").read_text(), Loader=yaml.BaseLoader)["jobs"]
        script, = [s["run"] for s in jobs["backend-build"]["steps"] if "verify_kubectl" in s.get("run", "")]
        stubs = """
        aws() { :; }
        gh() { :; }
        curl() {
          if [[ "$2" == *.sha256 ]]; then echo "$EXPECTED"; return; fi
          echo download >> "$RUNNER_TEMP/log"
          printf '%s' "$PAYLOAD" > "$4"
        }
        """
        for cached, payload, ok in ((None, "good", True), ("good", "unused", True),
                                    ("bad", "good", True), ("bad", "bad", False)):
            with self.subTest(cached=cached, payload=payload), tempfile.TemporaryDirectory() as tmp:
                tool = Path(tmp) / "eks-tools/kubectl"
                if cached:
                    tool.parent.mkdir()
                    tool.write_text(cached)
                path = Path(tmp) / "path"
                env = dict(os.environ, RUNNER_TEMP=tmp, GITHUB_PATH=str(path), PAYLOAD=payload,
                           EXPECTED=hashlib.sha256(b"good").hexdigest())
                result = subprocess.run(["bash", "-c", stubs + script], env=env, capture_output=True)
                self.assertEqual(result.returncode == 0, ok, result.stderr)
                self.assertEqual(path.exists(), ok)
                self.assertEqual((Path(tmp) / "log").exists(), cached != "good")
                if ok:
                    self.assertEqual(tool.read_text(), "good")

    def test_workflow_requires_all_ci_serializes_and_waits_before_web_promotion(self):
        w = yaml.load(
            (ROOT / ".github/workflows/eks-release.yml").read_text(),
            Loader=yaml.BaseLoader,
        )
        self.assertEqual(set(w["on"]), {"workflow_run", "workflow_dispatch"})
        self.assertEqual(len(w["on"]["workflow_run"]["workflows"]), 5)
        self.assertEqual(w["concurrency"]["cancel-in-progress"], "false")
        self.assertIn(
            "github.repository == 'ilil1/GovBiz'", w["jobs"]["gate"]["if"]
        )
        self.assertNotIn("id-token", w["permissions"])
        publish = w["jobs"]["platform-publish"]
        # GitHub's jobs API returns the display name, used by the external bootstrap installer.
        self.assertEqual(publish.get("name", "platform-publish"), "platform-publish")
        build = w["jobs"]["backend-build"]
        backend = w["jobs"]["backend-deploy"]
        plan = w["jobs"]["release-plan"]
        self.assertEqual(plan["needs"], "gate")
        self.assertEqual(plan["runs-on"], "ubuntu-24.04")
        self.assertEqual(plan["permissions"], {"contents": "read", "actions": "read"})
        self.assertNotIn("KUBECONFIG", plan["env"])
        self.assertIn("gitops.py plan", str(plan))
        self.assertNotIn("kubectl", str(plan))
        self.assertNotIn("docker info", str(plan))
        for key in ("plan", "build_required", "backend_action", "gateway_changed"):
            self.assertEqual(plan["outputs"][key], "${{ steps.plan.outputs." + key + " }}")
        self.assertEqual(plan["outputs"]["verification_mode"], "${{ steps.route.outputs.verification_mode }}")
        self.assertEqual(plan["outputs"]["web_failed"], "${{ steps.plan.outcome == 'success' && steps.web.outcome == 'failure' }}")
        for job in (build, backend):
            self.assertIn("needs.release-plan.result == 'success' || needs.release-plan.outputs.web_failed == 'true'", job["if"])
        self.assertEqual(backend["needs"], ["gate", "platform-publish", "release-plan", "backend-build"])
        deploy_if = " ".join(backend["if"].split())
        self.assertIn("!cancelled()", deploy_if)
        self.assertIn("needs.platform-publish.result == 'success'", deploy_if)
        self.assertIn("needs.release-plan.outputs.backend_action == 'deploy' && "
                      "((needs.release-plan.outputs.build_required == 'true' && needs.backend-build.result == 'success' && "
                      "needs.backend-build.outputs.receipt != '') || "
                      "(needs.release-plan.outputs.build_required == 'false' && needs.backend-build.result == 'skipped'))", deploy_if)
        self.assertEqual(build["permissions"], {"contents": "read", "actions": "read"})
        self.assertEqual(build["outputs"], {"receipt": "${{ steps.build.outputs.receipt }}"})
        self.assertIn("needs.release-plan.outputs.build_required == 'true'", build["if"])
        check = w["jobs"]["release-check"]
        evidence, = [s for s in check["steps"] if s.get("uses", "").startswith("actions/upload-artifact@")]
        unchanged, = [s for s in check["steps"] if "gitops.py verify-unchanged" in s.get("run", "")]
        self.assertEqual(evidence["if"], "needs.release-plan.outputs.backend_action != 'deploy'")
        self.assertEqual(unchanged["if"], evidence["if"])
        self.assertLess(check["steps"].index(unchanged), check["steps"].index(evidence))
        self.assertEqual(evidence["with"]["name"], "eks-release")
        self.assertEqual(evidence["with"]["path"], "${{ runner.temp }}/release.json")
        self.assertEqual(evidence["with"]["if-no-files-found"], "error")
        self.assertEqual(build["runs-on"], backend["runs-on"])
        self.assertEqual(build["env"], backend["env"])
        build_step, = [step for step in build["steps"] if step.get("id") == "build"]
        self.assertIn("gitops.py build", build_step["run"])
        self.assertIn("$GITHUB_OUTPUT", build_step["run"])
        self.assertNotIn("gitops.py deploy", str(build))
        self.assertNotIn("docker info", str(backend))
        self.assertNotIn("continue-on-error", build)
        self.assertNotIn("id-token", backend["permissions"])
        self.assertEqual(backend["environment"], "eks-production")
        self.assertEqual(build["needs"], ["gate", "release-plan"])
        self.assertEqual(publish["needs"], "gate")
        self.assertNotIn("needs.platform-rollout", str(backend))
        self.assertEqual(backend["permissions"]["actions"], "read")
        for target in ("platform", "bootstrap"):
            self.assertIn(f"inputs.target != '{target}'", plan["if"])
        self.assertIn("needs.gate.outputs.ready == 'true'", plan["if"])
        self.assertNotIn("GATEWAY_CHANGED", backend["env"])
        initial = w["jobs"]["bootstrap-backend"]
        self.assertEqual(initial["needs"], "gate")
        self.assertEqual(initial["if"], "needs.gate.outputs.ready == 'true' && inputs.target == 'bootstrap'")
        self.assertIn("gitops.py bootstrap", str(initial["steps"]))
        self.assertIn("docker info", str(initial["steps"]))
        self.assertEqual(initial["env"]["EKS_RELEASE_TARGET"], "${{ inputs.target }}")
        self.assertEqual(initial["timeout-minutes"], "165")
        self.assertEqual(
            backend["runs-on"],
            "codebuild-${{ vars.EKS_DEPLOY_PROJECT }}-${{ github.run_id }}-${{ github.run_attempt }}",
        )
        commands = "\n".join(step.get("run", "") for step in backend["steps"])
        self.assertNotIn("release.py rollout", commands)
        self.assertEqual(backend["steps"][0]["with"]["fetch-depth"], "0")
        self.assertNotIn("selection.json", commands)
        deploy, = [s for s in backend["steps"] if "gitops.py deploy" in s.get("run", "")]
        self.assertEqual(deploy["env"]["BUILD_RECEIPT"], "${{ needs.backend-build.outputs.receipt }}")
        self.assertEqual(deploy["if"], "inputs.target != 'platform'")
        self.assertNotIn("continue-on-error", deploy)
        self.assertIn('--sha "$SOURCE_SHA"', deploy["run"])
        self.assertIn('--receipt "$RUNNER_TEMP/release.json"', deploy["run"])
        self.assertIn("gh auth setup-git", deploy["run"])
        self.assertNotIn("gitops.py preflight", commands)
        self.assertNotIn("release.py check", commands)
        for old_step in ("release.py publish", "gitops.py publish", "gitops.py wait"):
            self.assertNotIn(old_step, commands)
        artifact, = [s for s in backend["steps"] if "rollback-evaluation.json" in s.get("with", {}).get("path", "")]
        self.assertEqual(artifact["with"]["name"],
                         "${{ github.run_attempt == '1' && 'eks-release' || format('eks-release-{0}', github.run_attempt) }}")
        self.assertEqual(backend["steps"][0]["with"]["fetch-depth"], "0")
        self.assertIn("always()", artifact["if"])
        for path in ("release.json", "release-*-service.json", "rollback-*-service.json",
                     "release-evaluation-runner.json", "rollback-evaluation-runner.json", "rollback-evaluation.json"):
            self.assertIn(path, artifact["with"]["path"])
        self.assertNotIn("continue-on-error", backend)
        self.assertEqual(backend["permissions"]["contents"], "write")
        self.assertNotIn("release.py dispatch", commands)
        self.assertFalse(
            any(
                "configure-aws-credentials" in step.get("uses", "")
                for step in backend["steps"]
            )
        )
        web = w["jobs"]["web-build"]
        final = w["jobs"]["final-health-check"]
        promote = w["jobs"]["web-promote"]
        release_check = w["jobs"]["release-check"]
        self.assertEqual(release_check["needs"], ["gate", "release-plan", "platform-publish", "backend-build", "backend-deploy", "platform-rollout", "backend-reuse"])
        self.assertNotIn("gateway", w["jobs"])
        self.assertEqual(len(w["jobs"]), 12)
        guarded = w["jobs"]["platform-rollout"]
        self.assertEqual(guarded["needs"], ["gate", "platform-publish", "release-plan", "bootstrap-backend"])
        self.assertEqual(guarded["runs-on"], backend["runs-on"])
        self.assertEqual(guarded["permissions"], backend["permissions"])
        self.assertIn("needs.platform-publish.outputs.rollout_plan", guarded["env"]["PLATFORM_ROLLOUT_PLAN"])
        self.assertIn("needs.release-plan.outputs.gateway_changed", guarded["env"]["GATEWAY_CHANGED"])
        self.assertIn("needs.platform-publish.outputs.rollout_required != 'false'", guarded["if"])
        self.assertIn("github.run_attempt != '1'", guarded["if"])
        self.assertIn("inputs.target != 'bootstrap'", guarded["if"])
        self.assertNotIn("needs.backend", guarded["if"])
        self.assertGreater(int(guarded["timeout-minutes"]), 2 * 50)
        self.assertNotIn("continue-on-error", guarded)
        run, = [s for s in guarded["steps"] if "platform_rollout.py" in s.get("run", "")]
        self.assertIn("gh auth setup-git", run["run"])
        self.assertNotIn("continue-on-error", run)
        self.assertIn("needs.platform-rollout.result == 'success'", release_check["if"])
        self.assertIn("needs.platform-rollout.result == 'skipped'", release_check["if"])
        self.assertIn("inputs.target == 'bootstrap' && needs.bootstrap-backend.result == 'success'", guarded["if"])
        condition = " ".join(release_check["if"].split())
        self.assertIn("needs.release-plan.outputs.plan != ''", condition)
        self.assertIn("backend_action == 'deploy' && needs.backend-deploy.result == 'success'", condition)
        self.assertIn(unchanged["if"], condition)
        self.assertIn("needs.backend-build.result == 'skipped' && needs.backend-deploy.result == 'skipped'", condition)
        self.assertIn("needs.platform-publish.result == 'success'", condition)
        self.assertIn("needs.platform-publish.outputs.gateway == 'true'", deploy_if)
        self.assertIn("inputs.target == 'platform'", deploy_if)
        self.assertIn("needs.release-plan.result == 'skipped' && needs.backend-build.result == 'skipped'", deploy_if)
        restore, = [step for step in backend["steps"] if step.get("name") == "Read backend plan"]
        self.assertEqual(restore["if"], deploy["if"])
        self.assertIn("gateway.json", backend["steps"][-1]["with"]["path"])
        self.assertIn("always()", backend["steps"][-1]["if"])
        run, = [s for s in backend["steps"] if "gitops.py gateway" in s.get("run", "")]
        self.assertNotIn("continue-on-error", run)
        self.assertIn("gh auth setup-git", run["run"])
        self.assertIn('--receipt "$RUNNER_TEMP/gateway.json"', run["run"])
        self.assertEqual(run["if"], "inputs.target == 'platform'")
        self.assertEqual(web["needs"], ["gate", "release-plan", "release-check"])
        self.assertIn("needs.release-check.result == 'success'", web["if"])
        self.assertIn("needs.release-plan.outputs.verification_mode == 'web'", web["if"])
        self.assertEqual(web["env"]["SOURCE_SHA"], "${{ needs.gate.outputs.sha }}")
        reuse = w["jobs"]["backend-reuse"]
        self.assertEqual(reuse["runs-on"], "ubuntu-24.04")
        self.assertIn("needs.release-plan.outputs.verification_mode == 'reuse'", reuse["if"])
        self.assertEqual(reuse["steps"][-1], evidence)
        self.assertIn("needs.platform-rollout.result == 'success'", reuse["if"])
        self.assertIn("needs.platform-publish.outputs.rollout_required == 'false'", reuse["if"])
        self.assertIn("github.run_attempt == '1'", reuse["if"])
        self.assertIn("gitops.py backend-reuse", str(reuse["steps"]))
        self.assertIn("needs.gate.outputs.backend_verified_run", build["env"]["BACKEND_VERIFIED_RUN"])
        self.assertIn("needs.backend-reuse.result == 'skipped'", condition)
        self.assertEqual(sum("actions/checkout@" in step.get("uses", "") for step in plan["steps"]), 1)
        web_step, = [step for step in plan["steps"] if "VERCEL_TOKEN" in step.get("env", {})]
        self.assertIn("release.py web-plan", web_step["run"])
        self.assertEqual(web_step["if"], "github.event_name == 'workflow_run' || inputs.target == 'all'")
        self.assertIn("release.py verification-mode", str(plan["steps"]))
        self.assertIn("--check-web", unchanged["run"])
        self.assertEqual(unchanged["env"]["WEB_REQUIRED"], "${{ needs.release-plan.outputs.verification_mode == 'web' }}")
        for required in ("true", "false", ""):
            command = unchanged["run"]
            command = command[command.index("set --"):command.index("python3 -B")]
            result = subprocess.check_output(["bash", "-eu", "-c", command + 'echo "$@"'],
                                             env={**os.environ, "WEB_REQUIRED": required}, text=True)
            self.assertEqual(result.strip(), "--check-web" if required == "true" else "")
        for mode in ("web", "live", "reuse"):
            self.assertIn(f"needs.release-plan.outputs.verification_mode == '{mode}'", condition)
        self.assertIn("needs.release-plan.result == 'success'", condition)
        self.assertIn("needs.platform-publish.outputs.rollout_required == 'false'", condition)
        for job in (release_check, web):
            self.assertIn("!cancelled()", job["if"])
            self.assertNotIn("always()", job["if"])
        self.assertEqual(w["jobs"]["platform-publish"]["outputs"], {"gateway": "${{ steps.publish.outputs.gateway }}",
                                                           "rollout_required": "${{ steps.publish.outputs.verify_required != 'false' || steps.publish.outputs.rollout_plan != '{}' }}",
                                                           "rollout_plan": "${{ steps.publish.outputs.rollout_plan }}"})
        self.assertEqual(release_check["env"]["EKS_RELEASE_TARGET"], "${{ inputs.target }}")
        # Leave time for runner setup and CI checks outside the shared 30-minute wait.
        self.assertIn("verification_mode == 'web' && 65 || 35", release_check["timeout-minutes"])
        self.assertEqual(release_check["runs-on"], backend["runs-on"])
        self.assertEqual(release_check["permissions"], {"contents": "read", "actions": "read"})
        self.assertNotIn("VERCEL_TOKEN", release_check["env"])
        self.assertIn("backend_action == 'deploy' && '1' || '0'",
                      release_check["steps"][0]["with"]["fetch-depth"])
        verify, = [s for s in release_check["steps"] if "gitops.py pre-build-check" in s.get("run", "")]
        self.assertIn('--sha "$SOURCE_SHA"', verify["run"])
        self.assertNotIn("gh auth setup-git", verify["run"])
        self.assertEqual(verify["if"], "needs.release-plan.outputs.backend_action == 'deploy'")
        self.assertNotIn("continue-on-error", release_check)
        self.assertNotIn("continue-on-error", verify)
        self.assertEqual(w["jobs"]["platform-publish"]["if"], "needs.gate.outputs.ready == 'true'")
        self.assertEqual(backend["timeout-minutes"], "195")
        self.assertEqual(backend["env"]["EKS_RELEASE_TARGET"], "${{ inputs.target }}")
        self.assertEqual(w["on"]["workflow_dispatch"]["inputs"]["target"]["options"], ["all", "platform", "eks", "bootstrap"])
        steps = "\n".join(s.get("run", "") for s in web["steps"])
        self.assertIn("--prod --skip-domain", steps)
        self.assertNotIn("vercel promote", steps)
        self.assertNotIn("web-promote", steps)
        self.assertEqual(web["outputs"]["deployment_url"], "${{ steps.stage.outputs.deployment_url }}")
        self.assertIn('release.py web-candidate --sha "$SOURCE_SHA"', steps)
        self.assertEqual(web["outputs"]["verified_deployment_id"],
                         "${{ steps.candidate.outcome == 'success' && steps.stage.outputs.deployment_id || '' }}")
        self.assertEqual(final["needs"], ["gate", "web-build"])
        self.assertEqual(final["runs-on"], backend["runs-on"])
        self.assertEqual(final["permissions"], {"contents": "read", "actions": "read"})
        self.assertNotIn("VERCEL_TOKEN", final["env"])
        self.assertIn("needs.web-build.result == 'success'", final["if"])
        self.assertIn("needs.web-build.outputs.verified_deployment_id != ''", final["if"])
        health, = [s for s in final["steps"] if s.get("id") == "health"]
        self.assertNotIn("if", health)
        for step in (final, health):
            self.assertNotIn("continue-on-error", step)
        self.assertIn("set -euo pipefail", health["run"])
        self.assertIn('gitops.py final-health-check --sha "$SOURCE_SHA"', health["run"])
        self.assertLess(health["run"].index("final-health-check"), health["run"].index("GITHUB_OUTPUT"))
        self.assertEqual(promote["needs"], ["gate", "web-build", "final-health-check"])
        self.assertIn("needs.final-health-check.result == 'success'", promote["if"])
        self.assertEqual(promote["runs-on"], web["runs-on"])
        self.assertEqual(promote["env"], web["env"])
        for job in (web, final, promote):
            self.assertEqual(job["steps"][0]["with"]["ref"], "${{ needs.gate.outputs.sha }}")
            self.assertEqual(job["environment"], "eks-production")
        switch, = [s for s in promote["steps"] if "release.py web-promote" in s.get("run", "")]
        self.assertEqual(switch["env"]["DEPLOYMENT_URL"], "${{ needs.web-build.outputs.deployment_url }}")
        self.assertEqual(switch["env"]["VERIFIED_DEPLOYMENT_ID"], "${{ needs.web-build.outputs.verified_deployment_id }}")
        for env, key in (("FINAL_HEALTH_ATTEMPT", "attempt"), ("FINAL_HEALTH_TIMESTAMP", "checked_at")):
            self.assertEqual(switch["env"][env], "${{ needs.final-health-check.outputs." + key + " }}")
            self.assertEqual(final["outputs"][key], "${{ steps.health.outputs." + key + " }}")
        self.assertIn('--deployment-url-file "$RUNNER_TEMP/vercel-url.txt"', switch["run"])
        self.assertTrue(any(s.get("with", {}).get("name") == "vercel-release" for s in promote["steps"]))
        for job in w["jobs"].values():
            self.assertNotIn("continue-on-error", job)
            for step in job["steps"]:
                self.assertNotIn("continue-on-error", step)
                if "uses" in step:
                    self.assertRegex(step["uses"], r"@[a-f0-9]{40}$")
        config = json.loads((ROOT / "frontend/web/vercel.json").read_text())
        self.assertIs(config["git"]["deploymentEnabled"]["main"], False)

    def test_release_rbac_exact_roles_bindings_and_scope(self):
        argo = ROOT / "infrastructure/gitops/argocd"
        def render(path):
            return list(yaml.safe_load_all(subprocess.check_output(["kubectl", "kustomize", str(argo / path)])))

        name = "govbiz-eks-release"
        project, app = render("applications/eks/release-rbac")
        expected = {
            "govbiz-msa": ("apps", "deployments", ["core-service", "catalog-service", "ai-service", "ops-service"]),
            "govbiz-evaluation": ("apps", "deployments", ["evaluation-runner"]),
            "govbiz-gitops": ("argoproj.io", "applications", ["govbiz-ops", "govbiz-catalog", "govbiz-ai", "govbiz-core", "govbiz-evaluation-runner", "govbiz-api-gateway",
                "govbiz-data-core-mysql", "govbiz-data-catalog-mysql", "govbiz-data-ops-mysql",
                "govbiz-data-redis", "govbiz-data-elasticsearch", "govbiz-data-rabbitmq",
                "govbiz-data-qdrant", "govbiz-evaluation-prefect", "govbiz-observability", "govbiz-cluster-autoscaler"]),
        }
        scope = project["spec"]
        group = "rbac.authorization.k8s.io"
        repo = "https://github.com/ilil1/GovBiz.git"
        self.assertEqual(scope["sourceRepos"], [repo])
        self.assertEqual(scope["clusterResourceWhitelist"], [])
        self.assertCountEqual(scope["destinations"], [
            {"server": "https://kubernetes.default.svc", "namespace": ns} for ns in expected])
        self.assertCountEqual(scope["namespaceResourceWhitelist"],
                              [{"group": group, "kind": k} for k in ("Role", "RoleBinding")])
        self.assertEqual(app["spec"]["project"], name)
        self.assertEqual(app["spec"]["source"], {"repoURL": repo, "targetRevision": "deploy/eks/release-rbac",
                         "path": "infrastructure/gitops/argocd/release-rbac", "kustomize": {}})
        policy = app["spec"]["syncPolicy"]
        self.assertEqual(policy["automated"], {"enabled": True, "prune": False, "selfHeal": False})
        self.assertEqual(policy["syncOptions"], ["FailOnSharedResource=true"])
        rows = render("release-rbac")
        self.assertCountEqual([(r["metadata"]["namespace"], r["kind"]) for r in rows],
                              [(ns, k) for ns in expected for k in ("Role", "RoleBinding")])
        for row in rows:
            self.assertEqual(row["metadata"]["name"], name)
            api, resource, names = expected[row["metadata"]["namespace"]]
            if row["kind"] == "Role":
                rules = [{"apiGroups": [api], "resources": [resource], "resourceNames": names, "verbs": ["get"]}]
                if row["metadata"]["namespace"] == "govbiz-msa":
                    rules.insert(0, {"apiGroups": ["argoproj.io"], "resources": ["rollouts"],
                                     "resourceNames": ["core-service", "ai-service"], "verbs": ["get"]})
                self.assertEqual(row["rules"], rules)
            else:
                self.assertEqual(row["subjects"], [{"kind": "Group", "apiGroup": group, "name": name}])
                self.assertEqual(row["roleRef"], {"kind": "Role", "apiGroup": group, "name": name})


class VercelPromotionTests(unittest.TestCase):
    url = "https://govbiz-test-team.vercel.app"

    def test_web_source_stamps_only_the_vercel_archive_with_the_approved_revision(self):
        original = ROOT / "frontend/web/index.html"
        content = original.read_text()

        def archive(sha, paths, destination):
            self.assertEqual(sha, SHA)
            index = destination / "frontend/web/index.html"
            index.parent.mkdir(parents=True)
            index.write_text(content)

        with tempfile.TemporaryDirectory() as directory, patch.object(release, "archive", archive):
            destination = Path(directory) / "web"
            release.web_source(SHA, destination)
            self.check.assert_called_once_with(SHA)
            html = (destination / "frontend/web/index.html").read_text()
            self.assertIn(f'<meta name="govbiz-release" content="{SHA}">', html.split("</head>")[0])
            self.assertEqual(original.read_text(), content)

    def test_candidate_is_mandatory_before_final_health_and_operating_domain_check(self):
        jobs = yaml.load((ROOT / ".github/workflows/eks-release.yml").read_text(), Loader=yaml.BaseLoader)["jobs"]
        build, promote = jobs["web-build"], jobs["web-promote"]
        before, after = build["steps"], promote["steps"]

        def position(steps, needle):
            return next(i for i, step in enumerate(steps) if needle in step.get("run", ""))

        self.assertLess(position(before, "web_browser.mjs before"), position(before, "vercel deploy"))
        stage = before[position(before, "vercel deploy")]
        self.assertLess(stage["run"].index("vercel deploy"), stage["run"].index("release.py web-candidate"))
        self.assertLess(position(before, "vercel deploy"), position(before, "web_browser.mjs candidate"))
        candidate = before[position(before, "web_browser.mjs candidate")]
        self.assertEqual(candidate["id"], "candidate")
        self.assertNotIn("if", candidate)
        self.assertNotIn("continue-on-error", candidate)
        self.assertEqual(candidate["env"]["DEPLOYMENT_URL"], "${{ steps.stage.outputs.deployment_url }}")
        self.assertEqual(candidate["env"]["VERCEL_AUTOMATION_BYPASS_SECRET"],
                         "${{ secrets.VERCEL_AUTOMATION_BYPASS_SECRET }}")
        self.assertEqual([s for job in jobs.values() for s in job["steps"]
                          if "VERCEL_AUTOMATION_BYPASS_SECRET" in str(s)], [candidate])
        evidence, = [s for s in before if "web-browser/candidate" in str(s.get("with", {}))]
        self.assertIn("steps.candidate.outcome == 'failure'", evidence["if"])
        self.assertIn("!cancelled()", evidence["if"])
        self.assertIn("github.run_attempt", evidence["with"]["name"])
        self.assertIn("needs.web-build.result == 'success'", promote["if"])
        self.assertIn("needs.final-health-check.result == 'success'", promote["if"])
        self.assertIn("github.run_attempt", build["outputs"]["baseline"])
        self.assertIn("needs.web-build.outputs.baseline", str(after))
        self.assertLess(position(after, "release.py web-promote"), position(after, "web_browser.mjs after"))
        self.assertIn("always()", after[-1]["if"])
        self.assertIn("web-browser", after[-1]["with"]["name"])
        for job, count in ((build, 2), (promote, 1)):
            self.assertNotIn("VERCEL_TOKEN", job["env"])
            self.assertNotIn("GH_TOKEN", job["env"])
            self.assertIn("--frozen-lockfile", str(job["steps"]))
            self.assertIn("playwright-core install", str(job["steps"]))
            browsers = [step for step in job["steps"] if "web_browser.mjs" in step.get("run", "")]
            self.assertEqual(len(browsers), count)
            for step in browsers:
                for key in ("VERCEL_TOKEN", "GH_TOKEN"):
                    self.assertNotIn(key, step.get("env", {}))
        frontend = yaml.load((ROOT / ".github/workflows/ci.yml").read_text(), Loader=yaml.BaseLoader)["jobs"]["frontend"]
        self.assertLess(position(frontend["steps"], "govbiz-web build"),
                        position(frontend["steps"], "test_web_browser.mjs"))

    def setUp(self):
        self.project = {"id": "prj_Test", "accountId": "team_Test"}
        self.deployment = {
            "id": "dpl_Test",
            "projectId": "prj_Test",
            "url": "govbiz-test-team.vercel.app",
            "meta": {"githubCommitSha": SHA},
            "readyState": "READY",
            "target": "production",
        }
        for patcher in (
            patch.dict(
                os.environ,
                {
                    "VERCEL_ORG_ID": "team_Test",
                    "VERCEL_PROJECT_ID": "prj_Test",
                    "VERCEL_TOKEN": "test-token",
                    "VERIFIED_DEPLOYMENT_ID": "dpl_Test",
                    "GITHUB_RUN_ATTEMPT": "2",
                    "FINAL_HEALTH_ATTEMPT": "2",
                    "FINAL_HEALTH_TIMESTAMP": str(int(release.time.time())),
                },
            ),
            patch.object(release.time, "sleep"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        checker = patch.object(release, "check")
        self.check = checker.start()
        self.addCleanup(checker.stop)

    def promoted(self, status="succeeded"):
        return {
            **self.project,
            "lastAliasRequest": {"toDeploymentId": "dpl_Test", "jobStatus": status},
            "targets": {"production": {"id": "dpl_Test"}},
        }

    def test_candidate_outputs_only_validated_canonical_url_and_id_without_promoting(self):
        with tempfile.TemporaryDirectory() as tmp:
            target, output = Path(tmp) / "url", Path(tmp) / "out"
            target.write_text(self.url + "/\n")
            with (
                patch.dict(os.environ, GITHUB_OUTPUT=str(output)),
                patch.object(release.sys, "argv", [
                    "release.py", "web-candidate", "--sha", SHA, "--deployment-url-file", str(target),
                ]),
                patch.object(release, "vercel_api", return_value=self.deployment) as api,
            ):
                release.main()
            self.assertEqual(output.read_text().splitlines(), ["deployment_url=" + self.url, "deployment_id=dpl_Test"])
            api.assert_called_once_with("/v13/deployments/govbiz-test-team.vercel.app", "team_Test", "test-token")

    def test_unverified_or_replaced_deployment_cannot_be_promoted_even_at_same_sha(self):
        for verified in ("", "dpl_Other"):
            with (
                self.subTest(verified=verified),
                patch.dict(os.environ, VERIFIED_DEPLOYMENT_ID=verified),
                patch.object(release, "vercel_api", side_effect=[self.deployment, self.project]) as api,
                self.assertRaisesRegex(ValueError, "Playwright"),
            ):
                release.promote_web(SHA, self.url)
            self.assertFalse(any("POST" in call.args for call in api.call_args_list))

    def test_web_plan_compares_production_with_full_web_inputs(self):
        from infrastructure.gitops.scripts.release.deployment import commit_tree
        with tempfile.TemporaryDirectory() as tmp, patch.object(release, "ROOT", Path(tmp)):
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", tmp], check=True)
            base = commit_tree(root, {"README.md": b"old"})
            self.deployment["meta"]["githubCommitSha"] = base
            for path, expected in (("README.md", False), ("backend/core-service/main.kt", False),
                                   ("frontend/web/src/app.tsx", True), ("frontend/packages/shared/x.ts", True),
                                   ("pnpm-lock.yaml", True), (release.WEB_PATHS[-1], True)):
                sha = commit_tree(root, {path: b"new"}, base=base)
                with self.subTest(path=path), patch.object(release, "vercel_api", side_effect=[self.promoted(), self.deployment]):
                    self.assertIs(release.web_required(sha), expected)

    def test_web_plan_unknown_or_failed_promotion_and_manual_override(self):
        for responses in ([self.project], [self.promoted(), {**self.deployment, "meta": {}}],
                          [self.promoted("failed"), self.deployment]):
            with patch.object(release, "vercel_api", side_effect=responses):
                self.assertTrue(release.web_required(SHA))
        with patch.object(release, "vercel_api", return_value={"id": "other"}), self.assertRaises(ValueError):
            release.web_required(SHA)
        with patch.dict(os.environ, FORCE_WEB="true", GITHUB_EVENT_NAME="workflow_dispatch"), patch.object(release, "vercel_api") as api:
            self.assertTrue(release.web_required(SHA))
            api.assert_not_called()

    def test_missing_stale_or_previous_attempt_check_never_promotes(self):
        for attempt, timestamp in (("1", "1000"), ("", "1000"), ("2", ""), ("2", "699"), ("2", "1001")):
            with (
                self.subTest(attempt=attempt, timestamp=timestamp),
                patch.dict(os.environ, FINAL_HEALTH_ATTEMPT=attempt, FINAL_HEALTH_TIMESTAMP=timestamp),
                patch.object(release.time, "time", return_value=1000),
                patch.object(release, "vercel_api", side_effect=[self.deployment, self.project]) as api,
                self.assertRaisesRegex(ValueError, "rerun final-health-check"),
            ):
                release.promote_web(SHA, self.url)
            self.assertEqual(api.call_count, 2)

    def test_team_scoped_api_and_actual_domain_completion_without_user_lookup(self):
        responses = [
            self.deployment,
            self.project,
            {},
            self.promoted("pending"),
            self.promoted(),
        ]
        with patch.object(release, "vercel_api", side_effect=responses) as api:
            record = release.promote_web(SHA, self.url)
        self.assertEqual(record["sourceSha"], SHA)
        self.assertEqual(record["deploymentId"], "dpl_Test")
        self.assertEqual(self.check.call_count, 2)
        self.assertEqual(
            api.call_args_list[2].args,
            (
                "/v10/projects/prj_Test/promote/dpl_Test",
                "team_Test",
                "test-token",
                "POST",
            ),
        )
        self.assertTrue(all("user" not in call.args[0] for call in api.call_args_list))
        self.assertTrue(all(call.args[1] == "team_Test" for call in api.call_args_list))

    def test_project_status_requires_rollback_info_query_at_http_boundary(self):
        requested = False

        def respond(request, **kwargs):
            nonlocal requested
            url = urlsplit(request.full_url)
            query = parse_qs(url.query)
            self.assertEqual(query.get("teamId"), ["team_Test"])
            if url.path == "/v13/deployments/govbiz-test-team.vercel.app":
                payload = self.deployment
            elif url.path == "/v10/projects/prj_Test/promote/dpl_Test":
                self.assertEqual(request.get_method(), "POST")
                requested = True
                payload = {}
            elif url.path == "/v9/projects/prj_Test":
                # The real project API hides alias job details by default.
                payload = (
                    self.promoted()
                    if requested and query.get("rollbackInfo") == ["true"]
                    else self.project
                )
            else:
                self.fail("Unexpected Vercel endpoint: " + url.path)
            return io.BytesIO(json.dumps(payload).encode())

        with (
            patch.object(release, "urlopen", side_effect=respond),
            patch.object(release.time, "monotonic", side_effect=[0, 0, 181]),
        ):
            record = release.promote_web(SHA, self.url)
        self.assertTrue(requested)
        self.assertEqual(record["deploymentId"], "dpl_Test")
        self.assertEqual(self.check.call_count, 2)

    def test_unready_preview_wrong_project_sha_and_url_never_promote(self):
        for change in (
            {"readyState": "BUILDING"},
            {"target": "preview"},
            {"projectId": "prj_Other"},
            {"meta": {"githubCommitSha": "b" * 40}},
            {"url": "other.vercel.app"},
            {"id": "bad/id"},
        ):
            with (
                self.subTest(change=change),
                patch.object(
                    release,
                    "vercel_api",
                    side_effect=[{**self.deployment, **change}, self.project],
                ) as api,
            ):
                with self.assertRaises(ValueError):
                    release.promote_web(SHA, self.url)
                self.assertFalse(
                    any(len(call.args) == 4 for call in api.call_args_list)
                )

    def test_wrong_team_and_changed_main_reject_before_post(self):
        with patch.object(
            release,
            "vercel_api",
            side_effect=[self.deployment, {**self.project, "accountId": "team_Other"}],
        ) as api:
            with self.assertRaisesRegex(ValueError, "configured team"):
                release.promote_web(SHA, self.url)
            self.assertEqual(api.call_count, 2)
        self.check.side_effect = ValueError("Source superseded")
        with patch.object(
            release, "vercel_api", side_effect=[self.deployment, self.project]
        ) as api:
            with self.assertRaisesRegex(ValueError, "superseded"):
                release.promote_web(SHA, self.url)
            self.assertEqual(api.call_count, 2)

    def test_failed_or_skipped_alias_job_is_not_success(self):
        for status in ("failed", "skipped"):
            with (
                self.subTest(status=status),
                patch.object(
                    release,
                    "vercel_api",
                    side_effect=[
                        self.deployment,
                        self.project,
                        {},
                        self.promoted(status),
                    ],
                ),
                self.assertRaisesRegex(ValueError, "promotion failed"),
            ):
                release.promote_web(SHA, self.url)

    def test_accepted_request_and_different_production_id_are_not_completion(self):
        incomplete = self.promoted()
        incomplete["targets"]["production"]["id"] = "dpl_Other"
        for last in (self.project, incomplete):
            with (
                self.subTest(last=last),
                patch.object(
                    release,
                    "vercel_api",
                    side_effect=[self.deployment, self.project, {}, last],
                ),
                patch.object(release.time, "monotonic", side_effect=[0, 0, 181]),
                self.assertRaisesRegex(ValueError, "did not complete"),
            ):
                release.promote_web(SHA, self.url)

    def test_invalid_output_or_missing_credentials_never_call_external_api(self):
        with patch.object(release, "vercel_api") as api:
            for url in (
                "http://govbiz-test.vercel.app",
                "https://govbiz.vercel.app",
                "https://govbiz-test.vercel.app/other",
                "https://govbiz-test.vercel.app:443",
                "https://govbiz-test.vercel.app@other.vercel.app",
                "https://evil.example",
                self.url + "?token=x",
                self.url + "\n" + self.url,
            ):
                with self.subTest(url=url), self.assertRaises(ValueError):
                    release.promote_web(SHA, url)
            with (
                patch.dict(os.environ, {"VERCEL_TOKEN": ""}),
                self.assertRaises(ValueError),
            ):
                release.promote_web(SHA, self.url)
            api.assert_not_called()
            self.check.assert_not_called()

    def test_http_client_scopes_every_request_and_keeps_token_out_of_error(self):
        with patch.object(
            release, "urlopen", return_value=io.BytesIO(b"{}")
        ) as open_url:
            release.vercel_api("/v9/projects/prj_Test", "team_Test", "secret")
        request = open_url.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "https://api.vercel.com/v9/projects/prj_Test?teamId=team_Test",
        )
        self.assertEqual(request.get_header("Authorization"), "Bearer secret")
        error = HTTPError(
            "https://api.vercel.com", 403, "secret", {}, io.BytesIO(b"secret")
        )
        with (
            patch.object(release, "urlopen", side_effect=error),
            self.assertRaises(ValueError) as raised,
        ):
            release.vercel_api(
                "/v10/projects/prj_Test/promote/dpl_Test", "team_Test", "secret", "POST"
            )
        self.assertEqual(str(raised.exception), "Vercel POST request failed (HTTP 403)")


if __name__ == "__main__":
    unittest.main()
