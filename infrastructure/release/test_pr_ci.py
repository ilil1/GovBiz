"""GitHub API fixtures for the PR merge commit, its CI and the independent push gate."""

import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ci_policy as policy
import gate
from repository import Fork

REPO = "ilil1/GovBiz"
BASE, HEAD, TESTED, MAIN, TREE = (letter * 40 for letter in "abcde")
FILE = "ci.yml"


class PullRequestReuseTests(unittest.TestCase):
    def setUp(self):
        repo = {"full_name": REPO}
        self.pr = {"number": 2, "state": "closed", "merged_at": "2026-12-25T13:28:05Z",
                   "merge_commit_sha": MAIN, "base": {"ref": "main", "sha": BASE, "repo": repo},
                   "head": {"ref": "topic", "sha": HEAD, "repo": repo}}
        self.commits = {sha: {"sha": sha, "tree": {"sha": TREE},
                              "parents": [{"sha": BASE}, {"sha": HEAD}]} for sha in (TESTED, MAIN)}
        self.prs = [self.pr]
        self.runs = {}
        self.jobs = {}
        self.confirmed = {}
        self.calls = []
        for i, filename in enumerate(policy.WORKFLOWS):
            for event, sha, branch, rid in (("pull_request", HEAD, "topic", 10+i),
                                            ("push", MAIN, "main", 20+i)):
                run = {"id": rid, "run_attempt": 1, "head_sha": sha, "head_branch": branch,
                       "event": event, "status": "completed", "conclusion": "success",
                       "path": ".github/workflows/" + filename, "repository": repo, "head_repository": repo}
                self.runs[rid] = run
                rows = [{"name": name, "run_id": rid, "run_attempt": 1, "head_sha": sha,
                         "status": "completed", "conclusion": "success", "steps": []}
                        for name in (policy.SCOPE_NAMES[filename], *policy.WORKFLOWS[filename])]
                is_push = event == "push"
                ref = "refs/heads/main" if is_push else "refs/pull/2/merge"
                rows[0]["steps"] = [self.step(f"Select CI scope for {ref} @ {MAIN if is_push else TESTED}")]
                if is_push:
                    rows[-1]["steps"] = [self.step(f"Verify required CI / PR #2 {HEAD} run {10+i}.1")]
                    for job in rows[1:-1]:
                        job["conclusion"] = "skipped"
                self.jobs[rid] = {"jobs": rows, "total_count": len(rows)}

    @staticmethod
    def step(name):
        return {"name": name, "status": "completed", "conclusion": "success"}

    def get(self, path):
        self.calls.append(path)
        prefix = f"repos/{REPO}/"
        self.assertTrue(path.startswith(prefix), path)
        path = path[len(prefix):]
        if path == f"commits/{MAIN}/pulls":
            return self.prs
        if path.startswith("git/commits/"):
            return self.commits[path.split("/")[-1]]
        if path.startswith("actions/runs?"):
            self.assertIn("event=pull_request", path)
            self.assertIn("head_sha=" + HEAD, path)
            runs = [r for r in self.runs.values() if r["id"] < 20]
            return {"workflow_runs": runs, "total_count": len(runs)}
        if path.startswith("actions/workflows/"):
            filename = path.split("/")[2]
            self.assertIn("event=push", path)
            if "head_sha=" in path:
                self.assertIn("head_sha=" + MAIN, path)
                return {"workflow_runs": [self.runs[20 + list(policy.WORKFLOWS).index(filename)]]}
            return {"workflow_runs": []}
        if path.startswith("actions/runs/"):
            rid = int(path.split("/")[2])
            if "/jobs?" in path:
                self.assertTrue(path.endswith("?filter=latest&per_page=100"))
                return self.jobs[rid]
            return {**self.runs[rid], **self.confirmed.get(rid, {})}
        self.fail(path)

    def push(self, filename=FILE, get=None):
        return policy.push_plan(filename, REPO, MAIN, 20, get or self.get)

    def gate(self, evidence=None):
        return gate.ci_blocked_reason(MAIN, Fork(REPO), self.get, evidence=evidence)

    def assert_full(self, result):
        self.assertEqual(result["selected"], list(policy.WORKFLOW_JOBS[FILE]))
        self.assertEqual(result["validation"], "full")

    def canary_run(self, ai=False):
        filename = "ai-canary.yml" if ai else "core-canary.yml"
        rid = 16 if ai else 15
        self.runs[rid] = {**self.runs[10], "path": ".github/workflows/" + filename,
                          "id": rid, "run_attempt": 2}
        prefix = "ai-canary / " if ai else ""
        row = {"run_id": rid, "run_attempt": 2, "head_sha": HEAD, "status": "completed"}
        jobs = [{**row, "name": prefix + "Canary PR evidence", "conclusion": "skipped"}]
        for mode in (["ai-canary"] if ai else ["canary", "recovery"]):
            jobs.append({**row, "name": prefix + f"kind-canary ({mode})", "conclusion": "success",
                         "steps": [self.step(f"Run isolated {mode} checks for refs/pull/2/merge @ {TESTED}")]})
        self.jobs[rid] = {"jobs": jobs, "total_count": len(jobs)}
        return jobs

    def test_canary_uses_its_own_latest_pr_run_without_expanding_release_requirements(self):
        self.canary_run()
        self.assertEqual(self.push("core-canary.yml")["validation"], f"PR #2 {HEAD} run 15.2")
        self.assertEqual(self.push("core-canary.yml")["selected"], [])
        self.assertEqual(self.push("ai-canary.yml")["selected"], ["ai-canary"])
        self.canary_run(ai=True)
        with patch.dict(self.runs[15], {"conclusion": "failure"}):
            self.assertEqual(self.push("ai-canary.yml")["validation"], f"PR #2 {HEAD} run 16.2")
            self.assertIsNone(self.gate())

    def test_canary_unproven_merge_selects_all_modes_of_the_triggered_workflow(self):
        self.canary_run()
        self.canary_run(ai=True)
        for filename, modes in (("core-canary.yml", ["canary", "recovery"]), ("ai-canary.yml", ["ai-canary"])):
            with self.subTest(filename=filename):
                for obj, change in ((self.commits[MAIN], {"tree": {"sha": BASE}}),
                                    (self.commits[TESTED], {"parents": [{"sha": HEAD}, {"sha": BASE}]}),
                                    (self.pr, {"head": {**self.pr["head"], "repo": {"full_name": "other/fork"}}}),
                                    (self.pr, {"merged_at": None})):
                    with patch.dict(obj, change):
                        self.assertEqual(self.push(filename)["selected"], modes)
                self.assertEqual(self.push(filename, get=lambda _: (_ for _ in ()).throw(OSError()))["selected"], modes)

    def test_core_cannot_reuse_partial_recovery_or_different_checkout(self):
        planner, canary, recovery = self.canary_run()
        for obj, change in (
                (self.jobs[15], {"total_count": 2, "jobs": [planner, canary]}),
                (self.jobs[15], {"total_count": 4}),
                (recovery, {"name": canary["name"]}), (recovery, {"conclusion": "skipped"}),
                (recovery, {"run_attempt": 1}), (recovery, {"head_sha": MAIN}),
                (canary, {"status": "in_progress"}), (canary, {"run_id": 14}),
                (canary, {"steps": []}), (recovery, {"steps": canary["steps"]}),
                (recovery, {"steps": [self.step(f"Run isolated recovery checks for refs/pull/3/merge @ {TESTED}")]}),
                (recovery, {"steps": [self.step(f"Run isolated recovery checks for refs/pull/2/merge @ {MAIN}")]}),
                (recovery["steps"][0], {"conclusion": "failure"}),
                (self.runs, {17: {**self.runs[15], "id": 17, "conclusion": "cancelled"}}),
                (self.confirmed, {15: {"run_attempt": 3}})):
            with self.subTest(change=change), patch.dict(obj, change):
                result = self.push("core-canary.yml")
                self.assertEqual(result["selected"], ["canary", "recovery"])
                self.assertEqual(result["validation"], "full")

    def test_same_tree_different_commit_reuses_exact_runs_and_keeps_main_receipts(self):
        for i, filename in enumerate(policy.WORKFLOWS):
            result = self.push(filename)
            self.assertEqual(result["selected"], [])
            self.assertEqual(result["validation"], f"PR #2 {HEAD} run {10+i}.1")
            self.assertEqual(result["tested_sha"], TESTED)
        self.assertNotIn(f"repos/{REPO}/git/commits/{HEAD}", self.calls)
        self.calls.clear()
        evidence = []
        self.assertIsNone(self.gate(evidence))
        self.assertEqual([row["runId"] for row in evidence], list(range(20, 25)))
        self.assertFalse(any(path.endswith("/pulls") for path in self.calls))

    def test_unproven_input_or_different_tree_runs_all_even_for_doc_changes(self):
        for field, value in (("state", "open"), ("merged_at", None), ("number", 0),
                             ("merge_commit_sha", HEAD), ("head", {**self.pr["head"], "repo": None}),
                             ("base", {**self.pr["base"], "ref": "other"})):
            with self.subTest(field=field), patch.dict(self.pr, {field: value}):
                self.assert_full(self.push())
        for prs in ([], [self.pr, self.pr]):
            with patch.object(self, "prs", prs):
                self.assert_full(self.push())
        for bad in ({"tree": {"sha": BASE}}, {"tree": {}}, {"parents": [{"sha": HEAD}]}, {"sha": MAIN}):
            with patch.dict(self.commits[TESTED], bad):
                self.assert_full(self.push())
                self.assertIsNotNone(self.gate())
        self.assert_full(self.push(get=lambda _: (_ for _ in ()).throw(OSError())))

    def test_only_latest_complete_trusted_pr_runs_can_supply_proof(self):
        for change in ({"status": "in_progress"}, {"conclusion": "failure"}, {"event": "push"},
                       {"head_repository": {"full_name": "someone/fork"}}, {"head_sha": BASE},
                       {"path": ".github/workflows/other.yml"}, {"run_attempt": 2}):
            with self.subTest(change=change), patch.dict(self.runs[10], change):
                self.assert_full(self.push())
                self.assertIsNotNone(self.gate())
        with patch.dict(self.runs, {16: {**self.runs[10], "id": 16, "conclusion": "cancelled"}}):
            self.assert_full(self.push())
            self.assertIsNotNone(self.gate())
        for rid in (10, 20):
            with patch.dict(self.confirmed, {rid: {"run_attempt": 2}}):
                self.assertIsNotNone(self.gate())
                if rid == 10:
                    self.assert_full(self.push())

    def test_missing_or_changed_steps_and_jobs_are_not_accepted(self):
        rows = self.jobs[10]["jobs"]
        for row, change in ((rows[0], {"steps": []}),
                            (rows[0], {"steps": [self.step(f"Select CI scope for refs/pull/3/merge @ {TESTED}")]}),
                            (rows[-1], {"conclusion": "skipped"}), (rows[1], {"run_id": 99}),
                            (rows[1], {"head_sha": MAIN}), (rows[1], {"name": rows[2]["name"]}),
                            (rows[1], {"conclusion": "skipped"}), (self.jobs[10], {"total_count": 99})):
            with self.subTest(change=change), patch.dict(row, change):
                self.assert_full(self.push())
                self.assertIsNotNone(self.gate())

    def test_partial_pr_must_prove_skips_against_the_tested_merge_scope(self):
        for job in self.jobs[10]["jobs"][2:-1]:
            job["conclusion"] = "skipped"
        with patch.object(policy, "plan", return_value={"selected": ["frontend"]}) as plan:
            self.assertEqual(self.push()["selected"], [])
            self.assertEqual(plan.call_args.args[:5], (FILE, REPO, "main", TESTED, 10))
        with patch.object(policy, "plan", return_value={"selected": ["frontend", "mobile"]}):
            self.assert_full(self.push())

    def test_main_summary_must_bind_success_to_the_same_pr_attempt(self):
        rows = self.jobs[20]["jobs"]
        for invalid in ([], [self.step("Verify required CI / full")],
                        [self.step(f"Verify required CI / PR #2 {HEAD} run 10.2")],
                        [self.step(f"Verify required CI / PR #2 {HEAD} run 11.1")]):
            with patch.dict(rows[-1], {"steps": invalid}):
                self.assertIsNotNone(self.gate())
        for row in (rows[0], rows[-1]):
            with patch.dict(row, {"conclusion": "failure"}):
                self.assertIsNotNone(self.gate())
            with patch.dict(row, {"run_attempt": 2}):
                self.assertIsNotNone(self.gate())

    def test_pre_upgrade_push_can_still_use_its_original_change_scope(self):
        rows = self.jobs[20]["jobs"]
        rows[0]["steps"] = [self.step("Select required validation from verified changes")]
        rows[-1]["steps"] = [self.step("Require every dependency to succeed")]
        with patch.object(gate, "plan", return_value={"selected": []}) as old_scope:
            self.assertIsNone(self.gate())
            self.assertEqual(old_scope.call_args.args[:5], (FILE, REPO, "main", MAIN, 20))
        with patch.object(gate, "plan", return_value={"selected": ["frontend"]}):
            self.assertIsNotNone(self.gate())

    def test_all_success_push_stays_independent_of_pr_availability(self):
        self.prs = []
        for rid in range(20, 25):
            for row in self.jobs[rid]["jobs"]:
                row["conclusion"] = "success"
            self.jobs[rid]["jobs"][-1]["steps"] = [self.step("Verify required CI / full")]
        self.assertIsNone(self.gate())
        self.assertFalse(any("/pulls" in path or "event=pull_request" in path for path in self.calls))

    def test_skipped_matrix_is_only_a_placeholder_after_real_pr_matrix_success(self):
        index = list(policy.WORKFLOWS).index("infra-ci.yml")
        payload = self.jobs[20 + index]
        rows = payload["jobs"]
        # Actions may evaluate a false job condition before expanding the matrix.
        rows[1:4] = [{**rows[1], "name": "fork-identity"}]
        payload["total_count"] = len(rows)
        self.assertIsNone(self.gate())
        self.assertTrue(policy.successful_baseline("infra-ci.yml", self.runs[20 + index], payload))
        with patch.dict(rows[1], {"conclusion": "success"}):
            self.assertIsNotNone(self.gate())
        with patch.dict(self.jobs[10 + index]["jobs"][2], {"conclusion": "failure"}):
            self.assertIsNotNone(self.gate())

    def test_summary_rejects_unproven_skip_and_mismatched_modes(self):
        proof = self.push()["validation"]
        for mode, selected, valid in ((proof, [], True), ("full", list(policy.WORKFLOW_JOBS[FILE]), True),
                                      ("full", [], False), ("scope", [], False), ("", [], False),
                                      (proof, ["mobile"], False)):
            needs = {"changes": {"result": "success", "outputs": {
                "selected": json.dumps(selected), "validation": mode}}}
            for name in policy.WORKFLOW_JOBS[FILE]:
                needs[name] = {"result": "success" if name in selected else "skipped"}
            with self.subTest(mode=mode, selected=selected):
                if valid:
                    policy.check_results(FILE, needs, main_push=True)
                else:
                    with self.assertRaises(ValueError):
                        policy.check_results(FILE, needs, main_push=True)

    def test_cli_uses_push_proof_only_for_main_and_keeps_pr_and_manual_checks(self):
        self.canary_run()
        self.canary_run(ai=True)
        for filename, modes, run in ((FILE, list(policy.WORKFLOW_JOBS[FILE]), "10.1"),
                                     ("core-canary.yml", ["canary", "recovery"], "15.2"),
                                     ("ai-canary.yml", ["ai-canary"], "16.2")):
            with self.subTest(filename=filename):
                self.check_cli_events(filename, modes, run)

    def check_cli_events(self, filename, modes, run):
        def command(args, **kwargs):
            if args == ["git", "rev-parse", "HEAD"]:
                return MAIN + "\n"
            self.assertEqual(args[:2], ["gh", "api"])
            return json.dumps(self.get(args[2]))

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for event in ("push", "pull_request", "workflow_dispatch"):
                self.calls.clear()
                data = {"repository": {"default_branch": "main"}}
                if event == "pull_request":
                    data["pull_request"] = self.pr
                (root / "event").write_text(json.dumps(data))
                env = {"GITHUB_EVENT_NAME": event, "GITHUB_REF_NAME": "main", "GITHUB_REPOSITORY": REPO,
                       "GITHUB_SHA": MAIN, "GITHUB_RUN_ID": "20", "GITHUB_EVENT_PATH": str(root / "event"),
                       "GITHUB_OUTPUT": str(root / event), "GITHUB_STEP_SUMMARY": str(root / "summary")}
                with patch.dict(os.environ, env), patch.object(subprocess, "check_output", command), \
                        patch.object(sys, "argv", [policy.__file__, "--plan", filename]), patch("builtins.print"):
                    runpy.run_path(policy.__file__, run_name="__main__")
                output = (root / event).read_text()
                if event == "push":
                    self.assertEqual(output, f"selected=[]\nvalidation=PR #2 {HEAD} run {run}\n")
                else:
                    self.assertNotIn("validation=PR", output)
                    self.assertIn("selected=" + json.dumps(modes), output)
                    self.assertFalse(any(path.endswith("/pulls") for path in self.calls))
