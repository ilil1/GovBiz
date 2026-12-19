"""Evaluation publication provenance and manual plans without network or a cluster."""

import contextlib
import copy
import io
import json
import sys
import unittest
import zipfile
from unittest.mock import patch

from infrastructure.gitops.scripts.release import deployment as deploy
from infrastructure.gitops.scripts.release import publication_inputs as source
from infrastructure.gitops.scripts.release import evaluation_release as release
from infrastructure.gitops.scripts.local import fork_cluster
from infrastructure.gitops.scripts.validation.check_msa import REPOSITORY_ROOT
from test_deployment import FORK, SourceFixture
from test_sync_images import FORK as CI_FORK
from test_sync_images import SHA, ci_results, run


class EvaluationSourceTests(unittest.TestCase):
    def test_pinned_sqlite_base_keeps_original_argo_source(self):
        from infrastructure.gitops.scripts.release.chart_paths import installed_evaluation_base

        directory = release.RESTORE_EVALUATION
        source_path = directory + "/prefect-restore"
        original = {
            source_path + "/deployment.yaml": b"pinned deployment",
            directory + "/prefect.yaml": b"pinned configuration",
        }
        with patch.object(release, "tracked_files", return_value=original):
            files, previous = release.evaluation_files(REPOSITORY_ROOT, "a" * 40)
        self.assertEqual(previous, source_path)
        self.assertTrue(installed_evaluation_base("prefect", previous))
        self.assertFalse(installed_evaluation_base("evaluation-runner", previous))
        self.assertEqual(files[release.EVALUATION_BASES["prefect"] + "/deployment.yaml"], b"pinned deployment")
        self.assertEqual(files[release.VALUES + "/prefect.yaml"], b"pinned configuration")


class EvaluationReleaseTests(SourceFixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        files = dict(cls.source)
        files["evaluation/answer-history/fixture.json"] = b"{}"
        for path in release.RUNNER_PATHS:
            if path in (
                "packages/govbiz-ai-runtime",
                "packages/govbiz-evaluation-contracts",
                "llm-evaluation-pipelines/orchestration", "llm-evaluation-pipelines/engine",
            ):
                files[path + "/fixture.txt"] = b"runner tree\n"
            else:
                files[path] = b"runner blob\n"
        files[release.RUNNER_RELEASE] = b'{"fixture": "execution release"}\n'
        for directory in (*release.EVALUATION_BASES.values(), release.VALUES):
            for path in (REPOSITORY_ROOT / directory).rglob("*"):
                if path.is_file():
                    files[path.relative_to(REPOSITORY_ROOT).as_posix()] = (
                        path.read_bytes()
                    )
        cls.sha = deploy.commit_tree(cls.root, files, cls.sha)
        source.git_bytes(cls.root, "update-ref", "HEAD", cls.sha)
        cls.receipts = cls.receipts_for(cls.sha)
        cls.inputs = {
            path: source.git_bytes(cls.root, "rev-parse", cls.sha + ":" + path)
            .decode()
            .strip()
            for path in release.RUNNER_PATHS
        }
        cls.publisher_tree = (
            source.git_bytes(cls.root, "rev-parse", cls.sha + ":infrastructure/release")
            .decode()
            .strip()
        )
        cls.trees = [
            {
                "path": path,
                "type": "tree",
                "sha": source.git_bytes(cls.root, "rev-parse", cls.sha + ":" + path)
                .decode()
                .strip(),
            }
            for path in (
                "infrastructure/release",
                *("backend/" + s for s in source.SERVICES),
                *(path for paths in source.SERVICE_PATHS.values() for path in paths[1:]),
            )
        ]

    def setUp(self):
        self.publisher = run() | {
            "id": 900,
            "run_attempt": 1,
            "head_sha": self.sha,
            "head_repository": {"full_name": FORK.repository},
            "repository": {"id": 456, "full_name": FORK.repository},
        }
        self.runner = self.publisher | {"id": 901, "path": release.WORKFLOW}
        self.extra_runs = []
        self.artifacts = []
        self.payloads = {}
        for index, receipt in enumerate(self.receipts):
            self.artifacts.append(
                self.pack(receipt, 1000 + index, 900, "msa-image-" + receipt["service"])
            )
        key = release.runner_input_key(self.inputs, self.publisher_tree)
        self.receipt = {
            "schemaVersion": 3,
            "service": release.RUNNER,
            "visibility": "public",
            "repository": FORK.image(release.RUNNER),
            "digest": "sha256:" + "a" * 64,
            "tag": "src-" + key,
            "platform": "linux/amd64",
            "verifiedRevision": self.sha,
            "inputKey": key,
            "sourceInputs": dict(self.inputs),
            "publisherTree": self.publisher_tree,
            "executionReleaseSha256": source.digest(
                b'{"fixture": "execution release"}\n'
            ),
        }
        self.runner_artifacts = [self.pack(self.receipt, 2000, 901, release.ARTIFACT)]
        self.total_count = 1
        self.ci_state = ["success"]
        self.ci_attempt = 1
        self.current_sha = self.sha
        self.calls = []
        self.ancestor = True

    def pack(self, receipt, identity, run_id, name, *, filename=None, extra=False):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(
                filename or receipt["service"] + ".json", json.dumps(receipt)
            )
            if extra:
                archive.writestr("extra.json", "{}")
        payload = buffer.getvalue()
        self.payloads[identity] = payload
        return {
            "id": identity,
            "name": name,
            "expired": False,
            "size_in_bytes": len(payload),
            "digest": "sha256:" + source.digest(payload),
            "workflow_run": {
                "id": run_id,
                "head_sha": self.sha,
                "head_branch": "main",
                "head_repository_id": 456,
                "repository_id": 456,
            },
        }

    def get(self, path, binary=False):
        self.calls.append(path)
        if path.endswith("/actions/runs/900"):
            return copy.deepcopy(self.publisher)
        if path.endswith("/actions/runs/901"):
            return copy.deepcopy(self.runner)
        if path == f"repos/{FORK.repository}/compare/{self.current_sha}...{self.sha}":
            return {
                "status": "behind" if self.ancestor else "diverged",
                "base_commit": {"sha": self.current_sha},
                "merge_base_commit": {"sha": self.sha},
                "ahead_by": 0,
                "behind_by": 1,
                "total_commits": 0,
                "commits": [],
                "files": [],
            }
        if "/workflows/evaluation-images.yml/runs?" in path:
            return {"workflow_runs": copy.deepcopy([self.runner, *self.extra_runs])}
        if "/workflows/msa-images.yml/runs?" in path:
            return {"workflow_runs": [copy.deepcopy(self.publisher)]}
        if "/runs/900/artifacts?" in path:
            return {"artifacts": copy.deepcopy(self.artifacts)}
        if "/runs/901/artifacts?" in path:
            return {
                "artifacts": copy.deepcopy(self.runner_artifacts),
                "total_count": self.total_count,
            }
        if "/actions/artifacts/" in path:
            self.assertTrue(binary)
            return self.payloads[int(path.split("/artifacts/")[1].split("/")[0])]
        if path == f"repos/{FORK.repository}/git/ref/heads/main":
            return {"object": {"sha": self.current_sha}}
        if path == f"repos/{FORK.repository}/git/trees/{self.sha}?recursive=1":
            return {"tree": self.trees, "truncated": False}
        result = json.loads(
            json.dumps(ci_results(self.ci_state)(path))
            .replace(SHA, self.sha)
            .replace(CI_FORK.repository, FORK.repository)
        )
        for item in result.get("workflow_runs", [result]):
            if "run_attempt" in item:
                item["run_attempt"] = self.ci_attempt
        return result

    def checked(self):
        return release.checked_runner_receipt(
            self.root,
            FORK,
            self.sha,
            release.select_runner_release(FORK, self.get),
            self.get,
        )

    def plan(self, **kwargs):
        return release.plan(
            self.root,
            FORK,
            get=self.get,
            **(
                {
                    "node": "fixture-control-plane",
                    "prefect_claim": "restored-prefect",
                    "results_claim": "restored-results",
                    "langfuse_url": "http://172.20.0.2:3000",
                }
                | kwargs
            ),
        )

    def test_receipt_matches_actual_git_inputs_and_manifest_bytes(self):
        self.assertEqual(self.checked(), self.receipt)
        altered = [
            {"schemaVersion": 2},
            {"service": "ops-service"},
            {"visibility": "private"},
            {"repository": "ghcr.io/mallory/runner"},
            {"platform": "linux/arm64"},
            {"verifiedRevision": "b" * 40},
            {"digest": "latest"},
            {"tag": "src-wrong"},
            {"inputKey": "b" * 64},
            {"publisherTree": "b" * 40},
            {"executionReleaseSha256": "b" * 64},
            {"unexpected": True},
            {"sourceInputs": {key: "b" * 40 for key in self.inputs}},
            {
                "sourceInputs": {
                    key: value
                    for key, value in self.inputs.items()
                    if key != "packages/govbiz-evaluation-contracts"
                }
            },
        ]
        for change in altered:
            with self.subTest(change=change):
                self.runner_artifacts = [
                    self.pack(self.receipt | change, 2000, 901, release.ARTIFACT)
                ]
                with self.assertRaises(ValueError):
                    self.checked()

    def test_archive_checksum_path_count_and_expansion_limits(self):
        self.payloads[2000] += b"tampered"
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.checked()
        for options in ({"filename": "../evaluation-runner.json"}, {"extra": True}):
            self.runner_artifacts = [
                self.pack(self.receipt, 2000, 901, release.ARTIFACT, **options)
            ]
            with self.assertRaisesRegex(ValueError, "archive contents"):
                self.checked()
        huge = self.receipt | {"extra": "x" * 8200}
        self.runner_artifacts = [self.pack(huge, 2000, 901, release.ARTIFACT)]
        with self.assertRaisesRegex(ValueError, "archive contents"):
            self.checked()

    def test_publisher_identity_and_artifact_origin_are_required(self):
        original = copy.deepcopy(self.runner)
        for change in (
            {"path": ".github/workflows/msa-images.yml"},
            {"head_branch": "topic"},
            {"event": "pull_request"},
            {"run_attempt": 0},
            {"head_repository": {"full_name": "mallory/project"}},
        ):
            self.runner = original | change
            with self.subTest(change=change), self.assertRaises(ValueError):
                release.select_runner_release(FORK, self.get)
        self.runner = original
        artifact = copy.deepcopy(self.runner_artifacts[0])
        for change in (
            {"expired": True},
            {"size_in_bytes": 20000},
            {"id": 0},
            {"name": "msa-image-evaluation-runner"},
            {"workflow_run": artifact["workflow_run"] | {"head_repository_id": 999}},
            {"workflow_run": artifact["workflow_run"] | {"head_sha": "b" * 40}},
        ):
            self.runner_artifacts = [artifact | change]
            with self.subTest(change=change), self.assertRaises(ValueError):
                release.select_runner_release(FORK, self.get)
        self.runner_artifacts = [artifact]
        self.total_count = 101
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            release.select_runner_release(FORK, self.get)

    def test_newer_failed_or_pending_publication_cannot_fall_back(self):
        for changes in (
            {"conclusion": "failure"},
            {"status": "in_progress"},
            {"conclusion": "cancelled"},
        ):
            self.extra_runs = [self.runner | {"id": 902} | changes]
            self.assertIsNone(release.select_runner_release(FORK, self.get))
        self.extra_runs = []
        self.runner_artifacts = [{"name": name} for name in release.REPORTS]
        self.total_count = len(self.runner_artifacts)
        self.assertIsNone(release.select_runner_release(FORK, self.get))

    def test_explicit_publications_keep_the_tested_ancestor_when_main_advances(self):
        self.current_sha = "b" * 40
        with (
            patch.object(fork_cluster, "verify_pull_rights"),
            patch.object(release, "verify_pull_rights"),
        ):
            with self.assertRaisesRegex(ValueError, "Source advanced"):
                self.plan()
            result = self.plan(publication=(900, 901))
        self.assertEqual(result["sourceSha"], self.sha)
        self.assertEqual(result["msaPublisherRunId"], 900)
        self.assertEqual(result["runnerPublisherRunId"], 901)
        self.assertTrue(
            all(
                app["spec"]["source"]["targetRevision"] == self.sha
                for app in result["resources"][1:]
            )
        )

    def test_pinning_does_not_accept_failed_ci_unmerged_sources_or_wrong_receipts(self):
        self.current_sha = "b" * 40
        for scenario in ("ancestry", "ci", "publisher", "runner-sha", "upstream"):
            self.ancestor, self.ci_state, self.publisher["conclusion"] = (
                True,
                ["success"],
                "success",
            )
            self.runner["head_sha"] = self.sha
            if scenario == "ancestry":
                self.ancestor = False
            elif scenario == "ci":
                self.ci_state = ["failure"]
            elif scenario == "publisher":
                self.publisher["conclusion"] = "cancelled"
            elif scenario == "runner-sha":
                self.runner["head_sha"] = "c" * 40
            with (
                self.subTest(scenario=scenario),
                patch.object(fork_cluster, "verify_pull_rights"),
                patch.object(release, "verify_pull_rights"),
                patch.object(
                    deploy, "upstream_merged", return_value=scenario != "upstream"
                ),
                self.assertRaises(ValueError),
            ):
                self.plan(publication=(900, 901))

    def test_partial_or_invalid_publication_selection_is_rejected_before_api_calls(
        self,
    ):
        for selection in ((900,), (0, 901), (900, True), "900,901"):
            with self.subTest(selection=selection), self.assertRaises(ValueError):
                self.plan(publication=selection)
        self.assertEqual(self.calls, [])

    def test_real_source_ci_and_kustomize_plan_is_manual_dormant_and_separate(self):
        dirty = self.root / release.EVALUATION_BASES["evaluation-runner"] / "templates/dirty.yaml"
        dirty.parent.mkdir(parents=True)
        dirty.write_text("not a valid chart {{", encoding="utf-8")
        self.addCleanup(dirty.unlink)
        before = source.git_bytes(self.root, "status", "--porcelain")
        with (
            patch.object(fork_cluster, "verify_pull_rights") as msa_registry,
            patch.object(release, "verify_pull_rights") as runner_registry,
        ):
            result = self.plan()
        self.assertEqual(msa_registry.call_count, 1)
        runner_registry.assert_called_once_with(
            None, None, {"images": {release.RUNNER: result["images"][release.RUNNER]}}
        )
        self.assertEqual(result["status"], "PLANNED")
        self.assertEqual(result["sourceSha"], self.sha)
        self.assertEqual(
            result["executionReleaseSha256"], self.receipt["executionReleaseSha256"]
        )
        self.assertEqual(set(result["renderedSha256"]), set(release.COMPONENTS))
        for field in (
            "clusterChanged",
            "storageRestored",
            "runtimeVerified",
            "deploymentAuthorized",
            "layersDownloaded",
            "automaticSyncEnabled",
        ):
            self.assertIs(result[field], False)
        project, *apps = result["resources"]
        self.assertEqual(project["metadata"]["name"], "govbiz-evaluation")
        self.assertEqual(project["spec"]["clusterResourceWhitelist"], [])
        self.assertEqual(
            project["spec"]["namespaceResourceWhitelist"],
            [
                {"group": "apps", "kind": "Deployment"},
                {"group": "", "kind": "Service"},
                {"group": "networking.k8s.io", "kind": "NetworkPolicy"},
            ],
        )
        self.assertEqual(len(apps), 2)
        for name, app in zip(release.COMPONENTS, apps, strict=True):
            spec = app["spec"]
            self.assertEqual(spec["destination"]["namespace"], "govbiz-evaluation")
            self.assertEqual(spec["source"]["targetRevision"], self.sha)
            self.assertEqual(spec["source"]["path"], release.EVALUATION_BASES[name])
            self.assertEqual(spec["source"]["kustomize"]["replicas"][0]["name"], name)
            value = result["settings"][name]
            self.assertEqual(value["replicas"], 0)
            self.assertEqual(value["image"], result["images"][name])
            self.assertEqual(value["imagePullSecrets"], [])
            self.assertFalse(value["allowLocalImages"])
            self.assertEqual(
                spec["syncPolicy"],
                {
                    "automated": {"enabled": False, "prune": False, "selfHeal": False},
                    "retry": {"limit": 0},
                    "syncOptions": ["FailOnSharedResource=true"],
                },
            )
            self.assertNotIn("finalizers", app["metadata"])
        self.assertEqual(source.git_bytes(self.root, "status", "--porcelain"), before)

    def test_failed_required_ci_stops_before_receipt_download(self):
        for state in ("failure", "missing", "skipped"):
            self.ci_state[0] = state
            with (
                self.subTest(state=state),
                self.assertRaisesRegex(ValueError, "source blocked"),
            ):
                self.plan()
        self.assertFalse(any("/actions/artifacts/" in path for path in self.calls))

    @contextlib.contextmanager
    def restored_storage(self):
        path = self.root / "retained-restore.json"
        path.write_text(
            json.dumps(
                {
                    "archive_sha256": "c" * 64,
                    "cross_store_business_links_verified": True,
                }
            ),
            encoding="utf-8",
        )
        self.addCleanup(path.unlink, missing_ok=True)
        observed = {
            "namespace": release.NAMESPACE,
            "namespace_uid": "namespace-uid",
            "claims": {
                "prefect": {"claim_uid": "prefect-uid"},
                "results": {"claim_uid": "results-uid"},
            },
            "data_reverified": False,
        }
        with (
            patch.object(
                fork_cluster,
                "load_settings",
                return_value={
                    "repository": FORK.repository,
                    "branch": FORK.branch,
                    "cluster": "fixture",
                },
            ) as settings,
            patch.object(fork_cluster, "commands", return_value=(["kubectl"], [], [])),
            patch.object(fork_cluster, "verify_context") as context,
            patch.object(
                release.pvc_restore, "inspect_retained", return_value=observed
            ) as inspection,
            patch.object(fork_cluster, "verify_pull_rights"),
            patch.object(release, "verify_pull_rights"),
        ):
            yield path, inspection, context, settings

    def restored_plan(self, path):
        return release.plan_from_restore(
            self.root,
            FORK,
            state=self.root,
            restore_report=path,
            langfuse_url="http://172.20.0.2:3000",
            get=self.get,
        )

    def test_retained_report_binds_dormant_plan_and_rechecks_live_storage(self):
        with self.restored_storage() as (path, inspection, context, _):
            result = self.restored_plan(path)
        self.assertEqual(inspection.call_count, 2)
        self.assertEqual(context.call_count, 2)
        self.assertEqual(inspection.call_args.args[1], "fixture-control-plane")
        self.assertTrue(result["retainedStorageIdentityVerified"])
        self.assertEqual(
            result["restoreReportSha256"], source.digest(path.read_bytes())
        )
        self.assertEqual(result["reportedArchiveSha256"], "c" * 64)
        for field in (
            "clusterChanged",
            "storageRestored",
            "runtimeVerified",
            "deploymentAuthorized",
            "restoreReportAuthenticated",
        ):
            self.assertIs(result[field], False)
        for app in result["resources"][1:]:
            values = result["settings"][release.component(app)]
            component = app["spec"]["source"]["kustomize"]["replicas"][0]["name"]
            self.assertEqual(values["replicas"], 0)
            self.assertEqual(
                values["storage"],
                {
                    "node": "fixture-control-plane",
                    "existingClaim": "prefect" if component == "prefect" else "results",
                },
            )

    def test_retained_plan_cannot_bypass_required_ci_or_live_storage_checks(self):
        with self.restored_storage() as (path, inspection, context, settings):
            settings.return_value["repository"] = "foreign/project"
            with self.assertRaisesRegex(ValueError, "repository differ"):
                self.restored_plan(path)
            context.assert_not_called()
            settings.return_value["repository"] = FORK.repository
            self.ci_state[0] = "failure"
            with self.assertRaisesRegex(ValueError, "source blocked"):
                self.restored_plan(path)
            self.assertEqual(inspection.call_count, 1)
            self.ci_state[0] = "success"
            inspection.reset_mock()
            inspection.side_effect = [
                inspection.return_value,
                ValueError("Retained volume identity changed"),
            ]
            with self.assertRaisesRegex(ValueError, "identity changed"):
                self.restored_plan(path)
            self.assertEqual(inspection.call_count, 2)
            inspection.side_effect = [
                inspection.return_value,
                inspection.return_value | {"namespace_uid": "replacement"},
            ]
            with self.assertRaisesRegex(ValueError, "changed during"):
                self.restored_plan(path)

    def test_incomplete_or_oversize_report_fails_before_cluster_read(self):
        with self.restored_storage() as (path, inspection, context, _):
            for raw in (
                b"{}",
                b"not json",
                b"x" * 65537,
                b'{"archive_sha256":"bad","cross_store_business_links_verified":true}',
            ):
                path.write_bytes(raw)
                with self.subTest(raw=raw[:50]), self.assertRaises(ValueError):
                    self.restored_plan(path)
            context.assert_not_called()
            inspection.assert_not_called()

    def test_cli_accepts_only_one_complete_storage_input_mode(self):
        base = ["evaluation_release.py", "--langfuse-url", "http://172.20.0.2:3000"]
        for flags in (
            [],
            ["--node", "node"],
            ["--restore-report", "report.json"],
            [
                "--state-dir",
                "state",
                "--node",
                "node",
                "--prefect-claim",
                "a",
                "--results-claim",
                "b",
            ],
            [
                "--restore-report",
                "report.json",
                "--state-dir",
                "state",
                "--node",
                "node",
            ],
        ):
            with (
                self.subTest(flags=flags),
                patch.object(sys, "argv", base + flags),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as raised,
            ):
                release.main()
            self.assertEqual(raised.exception.code, 2)
        output = io.StringIO()
        with (
            patch.object(
                sys,
                "argv",
                base + ["--restore-report", "report.json", "--state-dir", "state"],
            ),
            patch.object(release, "from_origin", return_value=FORK),
            patch.object(
                release,
                "plan_from_restore",
                side_effect=ValueError("Retained private report secret-value"),
            ),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(release.main(), 1)
        self.assertNotIn("secret-value", output.getvalue())
        self.assertEqual(
            json.loads(output.getvalue())["reason"], "retained_storage_not_verified"
        )

    def test_plan_blocks_mixed_source_or_private_registry_or_invalid_storage(self):
        with patch.object(fork_cluster, "verify_pull_rights"), self.mocked_renderer():
            self.runner["head_sha"] = "e" * 40
            self.runner_artifacts[0]["workflow_run"]["head_sha"] = "e" * 40
            with self.assertRaisesRegex(ValueError, "same source SHA"):
                self.plan()
            self.runner["head_sha"] = self.sha
            self.runner_artifacts[0]["workflow_run"]["head_sha"] = self.sha
            with (
                patch.object(
                    release,
                    "verify_pull_rights",
                    side_effect=ValueError("private registry"),
                ),
                self.assertRaisesRegex(ValueError, "private registry"),
            ):
                self.plan()
            with (
                patch.object(release, "verify_pull_rights"),
                self.assertRaisesRegex(ValueError, "separate claims"),
            ):
                self.plan(prefect_claim="restored-results")

    def test_publication_and_ci_changes_during_rendering_block_the_plan(self):
        actual_render = release.render_bundle
        mutations = {
            "runner rerun": lambda: self.runner.update(run_attempt=2),
            "CI rerun": lambda: setattr(self, "ci_attempt", 2),
            "source moved": lambda: setattr(self, "current_sha", "e" * 40),
            "artifact replaced": lambda: self.runner_artifacts[0].update(
                digest="sha256:" + "e" * 64
            ),
            "MSA rerun": lambda: self.publisher.update(run_attempt=2),
        }
        for name, mutate in mutations.items():
            self.setUp()

            def render(*args, mutate=mutate, **kwargs):
                result = actual_render(*args, **kwargs)
                mutate()
                return result

            with (
                self.subTest(name=name),
                patch.object(fork_cluster, "verify_pull_rights"),
                patch.object(release, "verify_pull_rights"),
                self.mocked_renderer(),
                patch.object(release, "render_bundle", side_effect=render),
                self.assertRaises(ValueError),
            ):
                self.plan()

    def test_extra_chart_resource_is_rejected_and_errors_do_not_leak_inputs(self):
        with (
            patch.object(fork_cluster, "verify_pull_rights"),
            patch.object(release, "verify_pull_rights"),
            self.mocked_renderer(),
            patch.object(
                release,
                "render_bundle",
                return_value={
                    name: [{"kind": "PersistentVolumeClaim"}]
                    for name in release.COMPONENTS
                },
            ),
            self.assertRaisesRegex(ValueError, "resource scope"),
        ):
            self.plan()
        output = io.StringIO()
        with (
            patch.object(
                sys,
                "argv",
                [
                    "evaluation_release.py",
                    "--node",
                    "node",
                    "--prefect-claim",
                    "a",
                    "--results-claim",
                    "b",
                    "--langfuse-url",
                    "http://secret:password@host",
                ],
            ),
            patch.object(release, "from_origin", return_value=FORK),
            patch.object(
                release, "plan", side_effect=ValueError("private data secret:password")
            ),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(release.main(), 1)
        self.assertNotIn("password", output.getvalue())
        self.assertEqual(json.loads(output.getvalue())["status"], "BLOCKED")

    def test_missing_or_broadened_ingress_policy_blocks_release_plan(self):
        actual_render = release.render_bundle
        for mutation in ("missing", "all_peers", "all_ports", "all_pods", "wrong_wave"):

            def render(*args, mutation=mutation, **kwargs):
                rows = actual_render(*args, **kwargs)
                policy = next(
                    r for r in rows["prefect"] if r["kind"] == "NetworkPolicy"
                )
                if mutation == "missing":
                    rows["prefect"].remove(policy)
                elif mutation == "all_peers":
                    policy["spec"]["ingress"][0]["from"] = [{}]
                elif mutation == "all_ports":
                    del policy["spec"]["ingress"][0]["ports"]
                elif mutation == "all_pods":
                    policy["spec"]["podSelector"] = {}
                else:
                    policy["metadata"]["annotations"][
                        "argocd.argoproj.io/sync-wave"
                    ] = "1"
                return rows

            with (
                self.subTest(mutation=mutation),
                patch.object(fork_cluster, "verify_pull_rights"),
                patch.object(release, "verify_pull_rights"),
                self.mocked_renderer(),
                patch.object(release, "render_bundle", side_effect=render),
                self.assertRaises(ValueError),
            ):
                self.plan()

    def test_missing_or_broadened_egress_blocks_release_plan(self):
        actual_render = release.render_bundle
        for mutation in (
            "missing",
            "all_destinations",
            "all_ports",
            "subnet",
            "dns_namespace",
            "ops_pods",
            "server_egress",
        ):

            def render(*args, mutation=mutation, **kwargs):
                rows = actual_render(*args, **kwargs)
                name = "prefect" if mutation == "server_egress" else release.RUNNER
                policy = next(r for r in rows[name] if r["kind"] == "NetworkPolicy")[
                    "spec"
                ]
                if mutation == "missing":
                    policy["policyTypes"] = ["Ingress"]
                    del policy["egress"]
                elif mutation in ("all_destinations", "server_egress"):
                    policy["egress"] = [{}]
                elif mutation == "all_ports":
                    del policy["egress"][2]["ports"]
                elif mutation == "subnet":
                    policy["egress"][-1]["to"] = [
                        {"ipBlock": {"cidr": "172.16.0.0/12"}}
                    ]
                elif mutation == "dns_namespace":
                    del policy["egress"][0]["to"][0]["namespaceSelector"]
                else:
                    del policy["egress"][2]["to"][0]["podSelector"]
                return rows

            with (
                self.subTest(mutation=mutation),
                patch.object(fork_cluster, "verify_pull_rights"),
                patch.object(release, "verify_pull_rights"),
                self.mocked_renderer(),
                patch.object(release, "render_bundle", side_effect=render),
                self.assertRaises(ValueError),
            ):
                self.plan()


if __name__ == "__main__":
    unittest.main()
