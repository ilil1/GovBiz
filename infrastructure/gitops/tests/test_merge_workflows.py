"""Ensure adding/skipping a CI job cannot silently weaken the merge summaries."""

import shlex
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "infrastructure/release"))
from ci_policy import SUMMARY_NAMES, WORKFLOW_JOBS, WORKFLOWS


class WorkflowPolicyTests(unittest.TestCase):
    def test_canary_only_skips_kind_with_a_verified_main_push(self):
        workflows = ROOT / ".github/workflows"
        core, ai = (yaml.load((workflows / filename).read_text(), Loader=yaml.BaseLoader)
                    for filename in ("core-canary.yml", "ai-canary.yml"))
        for workflow in (core, ai):
            triggers = workflow["on"]
            self.assertEqual(triggers["push"]["branches"], ["main"])
            self.assertEqual(triggers["pull_request"]["paths"], triggers["push"]["paths"])
            self.assertIn("infrastructure/release/ci_policy.py", triggers["push"]["paths"])
            self.assertIn("workflow_dispatch", triggers)
        planner = core["jobs"]["reuse"]
        worker = core["jobs"]["kind-canary"]
        read = {"contents": "read", "actions": "read", "pull-requests": "read"}
        self.assertEqual(ai["jobs"]["ai-canary"]["permissions"], read)
        self.assertEqual(planner["permissions"], read)
        self.assertEqual(planner["if"], "github.event_name == 'push' && github.ref == 'refs/heads/main'")
        self.assertEqual(planner["outputs"]["selected"], "${{ steps.scope.outputs.selected }}")
        self.assertEqual(worker["needs"], "reuse")
        self.assertEqual(worker["if"], "${{ !cancelled() && (needs.reuse.result != 'success' || needs.reuse.outputs.selected != '[]') }}")
        self.assertEqual(worker["permissions"], {"contents": "read"})
        for job in (planner, worker):
            checkout, = [s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@")]
            self.assertEqual(checkout["with"], {"persist-credentials": "false"})
        scope, = [s for s in planner["steps"] if s.get("id") == "scope"]
        self.assertIn("inputs.ai && 'ai-canary.yml' || 'core-canary.yml'", scope["run"])
        lab, = [s for s in worker["steps"] if s.get("id") == "lab"]
        self.assertEqual(lab["name"], "Run isolated ${{ matrix.mode }} checks for ${{ github.ref }} @ ${{ github.sha }}")
        self.assertNotIn("if", lab)
        self.assertNotIn("continue-on-error", lab)

    def test_codex_ship_uses_the_reviewed_pr_path_and_ci_exercises_it(self):
        skill = ROOT / ".agents/skills/gstack-ship"
        _, metadata, instructions = (skill / "SKILL.md").read_text(encoding="utf-8").split("---", 2)
        self.assertEqual(yaml.safe_load(metadata)["name"], "gstack-ship")
        agent = yaml.safe_load((skill / "agents/openai.yaml").read_text(encoding="utf-8"))
        self.assertIn("$gstack-ship", agent["interface"]["default_prompt"])
        for path in ("AGENTS.md", "infrastructure/release/ship.py", ".github/pull_request_template.md"):
            self.assertTrue((ROOT / path).is_file())
            self.assertIn(path, instructions)
        self.assertNotIn("git push origin main", instructions)
        self.assertNotIn("gh pr merge", instructions)
        ci = (ROOT / ".github/workflows/ci.yml").read_text()
        self.assertIn("unittest discover -s ../../infrastructure/release -p 'test_*.py'", ci)
        self.assertTrue((ROOT / "infrastructure/release/test_ship.py").is_file())

    def test_pr_validates_the_change_and_only_main_push_validates_the_release(self):
        for filename in WORKFLOWS:
            with self.subTest(filename=filename):
                workflow = yaml.load(
                    (ROOT / ".github/workflows" / filename).read_text(),
                    Loader=yaml.BaseLoader,
                )
                # No feature pushes, deployment branches or tags. No PR path filters
                # that could leave a required check permanently pending.
                self.assertEqual(workflow["on"], {
                    "push": {"branches": ["main"]},
                    "pull_request": "",
                    "workflow_dispatch": "",
                })
                # The recorded github.sha must be the checkout used for each test.
                for name, job in workflow["jobs"].items():
                    checkouts = [s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@")]
                    self.assertEqual(len(checkouts), 1, name)
                    for key in ("ref", "repository"):
                        self.assertNotIn(key, checkouts[0].get("with", {}), name)

    def test_required_ci_cancels_only_the_same_workflow_and_ref(self):
        groups = set()
        for filename in WORKFLOWS:
            workflow = yaml.load(
                (ROOT / ".github/workflows" / filename).read_text(),
                Loader=yaml.BaseLoader,
            )
            with self.subTest(filename=filename):
                concurrency = workflow["concurrency"]
                self.assertEqual(
                    concurrency,
                    {
                        "group": "${{ github.workflow }}-${{ github.ref }}",
                        "cancel-in-progress": "true",
                    },
                )
                # Different branches, PR refs and workflows must never collide.
                for ref in (
                    "refs/heads/main",
                    "refs/heads/skn-test",
                    "refs/pull/1/merge",
                    "refs/pull/2/merge",
                ):
                    group = (
                        concurrency["group"]
                        .replace("${{ github.workflow }}", workflow["name"])
                        .replace("${{ github.ref }}", ref)
                        .lower()
                    )
                    self.assertNotIn(group, groups)
                    groups.add(group)

    def test_publication_and_package_setup_are_not_interrupted_by_new_ci(self):
        expected = {
            "msa-images.yml": "msa-image-candidates",
            "evaluation-images.yml": "evaluation-image-candidate",
            "evaluation-package-setup.yml": "${{ inputs.component == 'web' && 'msa-image-candidates' || 'evaluation-image-candidate' }}",
        }
        for filename, group in expected.items():
            workflow = yaml.load(
                (ROOT / ".github/workflows" / filename).read_text(),
                Loader=yaml.BaseLoader,
            )
            with self.subTest(filename=filename):
                self.assertEqual(
                    workflow["concurrency"],
                    {"group": group, "cancel-in-progress": "false"},
                )

    def test_runner_publication_reuses_exact_ci_gate_without_changing_business_matrix(
        self,
    ):
        workflows = {
            name: yaml.load(
                (ROOT / ".github/workflows" / name).read_text(), Loader=yaml.BaseLoader
            )
            for name in ("msa-images.yml", "evaluation-images.yml")
        }
        business, runner = workflows.values()
        self.assertEqual(runner["on"]["workflow_run"], business["on"]["workflow_run"])
        self.assertEqual(
            business["on"]["workflow_dispatch"]["inputs"]["component"]["default"],
            "services",
        )
        self.assertEqual(runner["jobs"]["gate"], business["jobs"]["gate"])
        self.assertNotEqual(
            runner["concurrency"]["group"], business["concurrency"]["group"]
        )
        self.assertEqual(
            business["jobs"]["publish"]["strategy"]["matrix"]["service"],
            '${{ fromJSON(github.event_name == \'workflow_dispatch\' && inputs.component == \'web\' && \'["web"]\' || \'["core-service","catalog-service","ai-service","ops-service"]\') }}',
        )
        publication = runner["jobs"]["publish"]
        self.assertNotIn("strategy", publication)
        self.assertEqual(publication["needs"], business["jobs"]["publish"]["needs"])
        self.assertEqual(publication["if"], business["jobs"]["publish"]["if"])
        self.assertEqual(
            publication["permissions"], business["jobs"]["publish"]["permissions"]
        )
        self.assertEqual(
            publication["steps"][0], business["jobs"]["publish"]["steps"][0]
        )
        self.assertTrue(
            any(
                'gate.py --check-sha "$SOURCE_SHA"' in step.get("run", "")
                for step in publication["steps"]
            )
        )
        self.assertTrue(
            any(
                'publish.py --service evaluation-runner --sha "$SOURCE_SHA"'
                in step.get("run", "")
                for step in publication["steps"]
            )
        )
        preflight = runner["jobs"]["package-preflight"]
        self.assertEqual(
            preflight["permissions"], {"contents": "read", "packages": "read"}
        )
        self.assertEqual(preflight["if"], runner["jobs"]["gate"]["if"])
        self.assertIn(
            "--check-packages --service evaluation-runner", preflight["steps"][1]["run"]
        )
        self.assertEqual(preflight["steps"][0], runner["jobs"]["gate"]["steps"][0])
        self.assertEqual(
            runner["jobs"]["outcome"]["needs"], ["gate", "package-preflight", "publish"]
        )
        for job in runner["jobs"].values():
            self.assertNotIn("continue-on-error", job)
            for step in job["steps"]:
                self.assertNotIn("continue-on-error", step)
                if step.get("uses", "").startswith("actions/upload-artifact@"):
                    self.assertTrue(step["with"]["name"].startswith("evaluation-"))

    def test_package_preflight_is_read_only_and_cannot_bypass_source_ci(self):
        workflow = yaml.load(
            (ROOT / ".github/workflows/msa-images.yml").read_text(),
            Loader=yaml.BaseLoader,
        )
        self.assertEqual(set(workflow["on"]), {"workflow_run", "workflow_dispatch"})
        jobs = workflow["jobs"]
        preflight = jobs["package-preflight"]
        self.assertNotIn("needs", preflight)
        self.assertEqual(preflight["if"], jobs["gate"]["if"])
        self.assertEqual(
            preflight["permissions"], {"contents": "read", "packages": "read"}
        )
        self.assertNotIn("continue-on-error", preflight)
        checkout, check, upload = preflight["steps"]
        self.assertEqual(checkout, jobs["gate"]["steps"][0])
        self.assertEqual(
            checkout["with"]["ref"], "${{ github.event.repository.default_branch }}"
        )
        self.assertEqual(checkout["with"]["persist-credentials"], "false")
        self.assertEqual(check["env"]["GH_TOKEN"], "${{ github.token }}")
        self.assertEqual(
            check["env"]["COMPONENT"],
            "${{ github.event_name == 'workflow_dispatch' && inputs.component || 'services' }}",
        )
        self.assertIn(
            'if [[ "$COMPONENT" == "web" ]]; then args+=(--service web); fi',
            check["run"],
        )
        self.assertIn('publish.py --check-packages "${args[@]}" --report', check["run"])
        self.assertNotIn("continue-on-error", check)
        self.assertEqual(upload["if"], "${{ always() }}")
        self.assertEqual(upload["with"]["name"], "msa-package-preflight")
        self.assertEqual(upload["with"]["if-no-files-found"], "error")
        publication = jobs["publish"]
        self.assertEqual(set(publication["needs"]), {"gate", "package-preflight"})
        self.assertEqual(
            publication["if"],
            "needs.gate.outputs.ready == 'true' && needs.package-preflight.result == 'success'",
        )
        self.assertEqual(
            publication["steps"][0]["with"]["ref"], "${{ needs.gate.outputs.sha }}"
        )
        self.assertTrue(
            any(
                'gate.py --check-sha "$SOURCE_SHA"' in step.get("run", "")
                for step in publication["steps"]
            )
        )
        self.assertEqual(
            set(jobs["outcome"]["needs"]), {"gate", "package-preflight", "publish"}
        )
        self.assertEqual(jobs["outcome"]["if"], "${{ always() }}")

    def test_summaries_cover_all_jobs_and_run_after_failures(self):
        for filename, expected in WORKFLOW_JOBS.items():
            with self.subTest(filename=filename):
                workflow = yaml.load(
                    (ROOT / ".github/workflows" / filename).read_text(),
                    Loader=yaml.BaseLoader,
                )
                jobs = workflow["jobs"]
                self.assertEqual(set(jobs), {*expected, "changes", "merge-readiness"})
                summary = jobs["merge-readiness"]
                self.assertEqual(summary["if"], "${{ always() }}")
                self.assertEqual(summary["name"], SUMMARY_NAMES[filename])
                self.assertEqual(set(summary["needs"]), {*expected, "changes"})
                self.assertNotIn("continue-on-error", summary)
                self.assertEqual(summary["defaults"]["run"]["working-directory"], ".")
                step = summary["steps"][-1]
                self.assertEqual(step["name"], "Verify required CI / ${{ needs.changes.outputs.validation }}")
                self.assertEqual(step["env"]["NEEDS_JSON"], "${{ toJSON(needs) }}")
                self.assertEqual(
                    step["run"],
                    f"python3 -B infrastructure/release/ci_policy.py {filename}",
                )
                self.assertNotIn("continue-on-error", step)
                names = []
                for identity in expected:
                    job = jobs[identity]
                    name = job.get("name", identity)
                    if identity == "fork-identity":
                        names.extend(
                            name.replace("${{ matrix.os }}", os)
                            for os in job["strategy"]["matrix"]["os"]
                        )
                    else:
                        names.append(name)
                    self.assertNotIn("continue-on-error", job)
                self.assertEqual(tuple(names) + (summary["name"],), WORKFLOWS[filename])

    def test_security_scans_are_required_steps_and_codeql_builds_both_kotlin_services(self):
        def steps(workflow, job):
            config = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())
            return config["jobs"][job]["steps"]

        for workflow, job, command in (
            ("infra-ci.yml", "repository", "bash ../security/check.sh secrets"),
            ("ci.yml", "trivy", "bash infrastructure/security/check.sh dependencies"),
            ("ci.yml", "ai-service", "bash tests/security_policy/check.sh"),
        ):
            with self.subTest(job=job):
                matches = [s for s in steps(workflow, job) if command in s.get("run", "")]
                self.assertEqual(len(matches), 1)
                self.assertNotIn("continue-on-error", matches[0])
                self.assertNotIn("if", matches[0])
        codeql = steps("ci.yml", "codeql")
        for step in codeql:
            self.assertNotIn("continue-on-error", step)
            self.assertNotIn("if", step)
        init = next(i for i, s in enumerate(codeql) if "codeql-action/init@" in s.get("uses", ""))
        analyze = next(i for i, s in enumerate(codeql) if "codeql-action/analyze@" in s.get("uses", ""))
        self.assertEqual(set(codeql[init]["with"]["languages"].split(",")),
                         {"java-kotlin", "python", "javascript-typescript"})
        build = " ".join(s.get("run", "") for s in codeql[init + 1:analyze])
        for token in ("core-service", "catalog-service", "./gradlew"):
            self.assertIn(token, build)

    def test_llmops_suites_keep_isolated_setup_and_all_scenarios(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/llmops-ci.yml").read_text())["jobs"]
        scripts = {
            "integration": ("infrastructure/llmops/verification/ops_smoke.py",),
            "cancellation": ("infrastructure/llmops/verification/cancellation/cancellation_smoke.py",),
            "kubernetes": ("scripts/smoke/smoke_evaluation_pvc.py", "scripts/smoke/smoke_ops_bridge.py --evaluate --verify-restored-history"),
            "evaluation": ("scripts/smoke/smoke_evaluation.py",),
        }
        for identity, commands in scripts.items():
            steps = jobs[identity]["steps"]
            self.assertEqual(jobs[identity]["needs"], "changes")
            self.assertTrue(steps[0]["uses"].startswith("actions/checkout@"))
            installs = [step for step in steps if step.get("run", "").startswith("uv sync ")]
            self.assertEqual(len(installs), 1, identity)
            self.assertEqual(installs[0].get("working-directory"), "llm-evaluation-pipelines")
            arguments = shlex.split(installs[0]["run"])
            self.assertIn("--locked", arguments)
            options = set(zip(arguments, arguments[1:]))
            self.assertIn(("--extra", "dev"), options)
            self.assertIn(("--group", "integration"), options)
            self.assertNotIn("--no-dev", arguments)
            self.assertNotIn(("--no-group", "integration"), options)
            for command in commands:
                matched = [step for step in steps if command in step.get("run", "")]
                self.assertTrue(matched, (identity, command))
                for step in matched:
                    self.assertNotIn("if", step)
                    self.assertNotIn("continue-on-error", step)
            self.assertFalse(any(step.get("uses", "").startswith("actions/download-artifact@") for step in steps))
        k8s = "\n".join(step.get("run", "") for step in jobs["kubernetes"]["steps"])
        self.assertIn("pnpm install --frozen-lockfile", k8s)
        self.assertIn("playwright-core install --with-deps --only-shell chromium", k8s)
        for tool in ("kind", "kubectl", "helm"):
            self.assertIn(tool, k8s)

    def test_scope_planner_is_read_only_and_exposes_selection_to_existing_jobs(self):
        names = {
            "ci.yml": "GovBiz",
            "catalog-ci.yml": "Catalog",
            "ops-ci.yml": "Ops",
            "infra-ci.yml": "Infra",
            "llmops-ci.yml": "LLMOps",
        }
        # Self-contained jobs run in parallel after scope selection.
        for filename, expected in WORKFLOW_JOBS.items():
            with self.subTest(filename=filename):
                workflow = yaml.load(
                    (ROOT / ".github/workflows" / filename).read_text(),
                    Loader=yaml.BaseLoader,
                )
                self.assertEqual(
                    workflow["permissions"], {"contents": "read", "actions": "read"}
                )
                jobs = workflow["jobs"]
                planner = jobs["changes"]
                self.assertEqual(planner["name"], "CI scope / " + names[filename])
                self.assertEqual(planner["runs-on"], "ubuntu-24.04")
                self.assertEqual(planner["timeout-minutes"], "5")
                self.assertEqual(planner["defaults"]["run"]["working-directory"], ".")
                self.assertEqual(
                    planner["permissions"], {"contents": "read", "actions": "read", "pull-requests": "read"}
                )
                self.assertEqual(
                    planner["outputs"], {"selected": "${{ steps.scope.outputs.selected }}",
                                         "validation": "${{ steps.scope.outputs.validation }}"}
                )
                self.assertNotIn("if", planner)
                self.assertNotIn("needs", planner)
                self.assertNotIn("continue-on-error", planner)
                checkout, plan = planner["steps"]
                self.assertEqual(
                    checkout["uses"],
                    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
                )
                self.assertEqual(checkout["with"], {"persist-credentials": "false"})
                self.assertEqual(plan["id"], "scope")
                self.assertEqual(plan["name"], "Select CI scope for ${{ github.ref }} @ ${{ github.sha }}")
                self.assertEqual(plan["env"], {"GH_TOKEN": "${{ github.token }}"})
                self.assertEqual(
                    plan["run"],
                    f"python3 -B infrastructure/release/ci_policy.py --plan {filename}",
                )
                self.assertNotIn("continue-on-error", plan)
                for identity in expected:
                    with self.subTest(job=identity):
                        job = jobs[identity]
                        needs = job["needs"]
                        if isinstance(needs, str):
                            needs = [needs]
                        self.assertEqual(
                            set(needs),
                            {"changes"},
                        )
                        self.assertEqual(
                            job["if"],
                            "${{ contains(fromJSON(needs.changes.outputs.selected), '"
                            + identity
                            + "') }}",
                        )


if __name__ == "__main__":
    unittest.main()
