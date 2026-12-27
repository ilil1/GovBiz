"""Both Infra CI render jobs must supply the CLI required by workload and storage checks."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml
from infrastructure.gitops.scripts.validation.check_msa import REPOSITORY_ROOT
from infrastructure.gitops.scripts.release.publication_inputs import HELM_VERSION
from infrastructure.release.ci_policy import affected_jobs


class InfraToolchainTests(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.safe_load(
            (REPOSITORY_ROOT / ".github/workflows/infra-ci.yml").read_text(
                encoding="utf-8"
            )
        )

    def test_schema_gate_runs_for_all_three_databases_with_git_history(self):
        steps = self.workflow["jobs"]["repository"]["steps"]
        self.assertEqual(steps[0]["with"]["fetch-depth"], 0)
        guard, = [step for step in steps if "schema_compatibility.py" in step.get("run", "")]
        self.assertIn("pull_request.base.sha", guard["env"]["SCHEMA_BASE"])
        self.assertIn("github.event.before", guard["env"]["SCHEMA_BASE"])
        for path in (
            "backend/core-service/src/main/resources/db/migration/V78__label.sql",
            "backend/catalog-service/src/main/resources/db/migration/V4__note.sql",
            "backend/ops-service/apps/evaluations/migrations/0048_note.py",
        ):
            self.assertIn("repository", affected_jobs([path])["infra-ci.yml"])

    def test_eks_image_publication_changes_require_the_pipeline_tests(self):
        for path in (
            ".github/workflows/eks-release.yml",
            ".github/workflows/eks-rollback-watch.yml",
            "infrastructure/gitops/scripts/smoke/joint_rollback/watch.yml.in",
            "infrastructure/gitops/scripts/smoke/joint_rollback/proof.py",
            "infrastructure/gitops/tests/test_joint_rollback_lab.py",
            "infrastructure/eks/scripts/rollback_watch.py",
            "infrastructure/gitops/tests/test_eks_rollback_watch.py",
            "infrastructure/eks/terraform/release.tf",
            "infrastructure/eks/terraform/argocd/providers.tf",
            "infrastructure/eks/terraform/argocd/argocd.tf",
            "infrastructure/eks/terraform/argocd/.terraform.lock.hcl",
            "infrastructure/eks/terraform/argocd/tests/argocd.tftest.hcl",
            "infrastructure/eks/terraform/argocd/tests/render.tf",
            "infrastructure/eks/terraform/argocd/tests/compare.py",
            "infrastructure/gitops/argocd/argocd-config.yaml",
            "infrastructure/eks/terraform/.terraform.lock.hcl",
            "infrastructure/eks/terraform/tests/sydney.tftest.hcl",
            "infrastructure/eks/terraform/viewer/api.js.tftpl",
            "infrastructure/eks/terraform/viewer/langfuse.js.tftpl",
            "infrastructure/eks/scripts/check_terraform.sh",
            "infrastructure/eks/scripts/release.py",
            "infrastructure/gitops/tests/test_eks_image_builds.py",
            "infrastructure/eks/scripts/gitops.py",
            "infrastructure/eks/scripts/bootstrap.py",
            "infrastructure/gitops/tests/observability_placement.py",
            "infrastructure/gitops/official-charts/argo-rollouts/eks/values.yaml",
            "infrastructure/gitops/tests/test_rollouts_chart.py",
            "infrastructure/gitops/official-charts/prometheus/eks/values.yaml",
            "infrastructure/gitops/official-charts/grafana/eks/values.yaml",
            "infrastructure/gitops/official-charts/cluster-autoscaler/eks/values.yaml",
            "infrastructure/gitops/official-charts/argo-cd/eks/values.yaml",
            "infrastructure/gitops/official-charts/argo-cd/local/values.yaml",
            "infrastructure/gitops/official-charts/argo-cd/common.yaml",
            "infrastructure/gitops/scripts/helm/argocd.py",
            "infrastructure/gitops/scripts/local/fork_cluster.py",
            "infrastructure/gitops/scripts/helm/plugins/govbiz-argocd/render.py",
            "infrastructure/gitops/tests/test_argocd_helm.py",
            "infrastructure/gitops/tests/test_eks_bootstrap.py",
            "infrastructure/gitops/tests/test_eks_parallel_release.py",
            "infrastructure/eks/scripts/platform_rollout.py",
            "infrastructure/gitops/tests/test_platform_rollout.py",
            "infrastructure/gitops/tests/test_eks_incremental.py",
            "infrastructure/gitops/tests/test_eks_gateway_rollback.py",
            "infrastructure/gitops/applications/base/api-gateway/nginx.conf.template",
            "infrastructure/gitops/tests/test_eks_gitops.py",
            "infrastructure/gitops/applications/base/core-service/deployment.yaml",
            "infrastructure/gitops/applications/overlays/eks/evaluation-runner/live/live-network-policy.yaml",
            "infrastructure/gitops/applications/overlays/eks/ops-service/kustomization.yaml",
            "infrastructure/gitops/argocd/applications/eks/services/core-service/govbiz-core.yaml",
            "infrastructure/gitops/argocd/applications/eks/services/ops-service/govbiz-ops.yaml",
            "infrastructure/gitops/argocd/applications/eks/services/evaluation-runner/govbiz-evaluation-runner.yaml",
            "infrastructure/gitops/scripts/release/app_manifests.py",
            "infrastructure/gitops/scripts/release/platform_release.py",
            "infrastructure/gitops/argocd/release-rbac/release-rbac.yaml",
            "infrastructure/gitops/argocd/applications/eks/gateway/govbiz-api-gateway.yaml",
            "infrastructure/gitops/argocd/applications/eks/gateway/Kustomization",
            "infrastructure/gitops/argocd/applications/eks/platform/Kustomization",
            "infrastructure/gitops/tests/test_eks_release.py",
            "infrastructure/gitops/tests/test_platform_release.py",
            "infrastructure/gitops/scripts/validation/check_kubernetes.py",
            "infrastructure/gitops/scripts/validation/check_msa.py",
            "infrastructure/gitops/tests/test_check_kubernetes.py",
            "infrastructure/gitops/tests/test_eks_service_releases.py",
        ):
            with self.subTest(path=path):
                self.assertIn("kubernetes-manifests", affected_jobs([path])["infra-ci.yml"])

    def test_terraform_check_required_without_deployment_credentials(self):
        steps = self.workflow["jobs"]["kubernetes-manifests"]["steps"]
        checks = [s for s in steps if "../eks/scripts/check_terraform.sh" in s.get("run", "")]
        self.assertEqual(len(checks), 1)
        self.assertFalse(checks[0].get("continue-on-error"))
        self.assertNotIn("if", checks[0])
        self.assertNotIn("secrets.", checks[0]["run"])
        guard = next(step for step in steps if step.get("name") == "Verify pinned Helm version")
        self.assertLess(steps.index(guard), steps.index(checks[0]))
        subprocess.run(["bash", "-n"], input=checks[0]["run"], text=True, check=True)

    def test_shared_bootstrap_rendering_is_required(self):
        for job, command in (
            ("kubernetes-manifests", "tests/observability_placement.py tests/test_{prometheus,grafana,argocd_helm,rollouts_chart,cluster_autoscaler,ai_canary}.py"),
            ("kubernetes-manifests", "for target in eks local; do"),
            ("kubernetes-manifests", "scripts/local/fork_cluster.py --help"),
            ("kubernetes-manifests", "helm lint official-charts/argo-rollouts/*.tgz --strict -n govbiz-gitops"),
            ("kubernetes-manifests", "helm lint official-charts/argo-cd/*.tgz --strict -n govbiz-gitops"),
            ("kubernetes-manifests", "scripts/helm/plugins/govbiz-argocd/{plugin.yaml,render.py} tests/test_argocd_helm.py"),
            ("kubernetes-manifests", "find argocd/argocd-config.yaml argocd/applications argocd/projects"),
            ("kubernetes-manifests", r"\( -name Kustomization -o -name '*.yaml' \) -exec git ls-files --error-unmatch {} +"),
            ("kubernetes-manifests", "argocd/{applications,projects}/*/Kustomization tests/test_argocd_manifests.py tests/rendered_argo.py"),
            ("kubernetes-manifests", "kubectl create --help"),
            ("kubernetes-manifests", 'kubectl kustomize "argocd/applications/eks/services/$service"'),
            ("kubernetes-manifests", "applications/base/$service/kustomization.yaml"),
            ("kubernetes-manifests", "kubectl kustomize applications/overlays/eks/api-gateway"),
            ("kubernetes-manifests", "applications/overlays/eks/evaluation-runner/live/{kustomization,live-network-policy}.yaml"),
            ("kubernetes-manifests", "../eks/terraform/autoscaler.tf official-charts/cluster-autoscaler/eks/{kustomization,rbac,values}.yaml"),
            ("kubernetes-manifests", "helm lint official-charts/cluster-autoscaler/*.tgz"),
            ("kubernetes-manifests", "bootstrap.py --help | grep -F -- --install"),
            ("kubernetes-manifests", "argocd/applications/eks/services/$service"),
            ("kubernetes-manifests", 'git ls-files --error-unmatch "applications/overlays/eks/$service/pdb.yaml"'),
            ("kubernetes-manifests", "applications/overlays/eks/ops-service/live/kustomization.yaml"),
            ("kubernetes-manifests", "tests/test_check_kubernetes.py tests/test_eks_service_releases.py"),
            ("kubernetes-manifests", "tests/test_eks_parallel_release.py tests/test_eks_incremental.py"),
            ("kubernetes-manifests", "kubectl kustomize cluster/eks"),
            ("kubernetes-manifests", "kubectl kustomize argocd/applications/eks/foundation"),
            ("kubernetes-manifests", "kubectl kustomize argocd/release-rbac"),
            ("kubernetes-manifests", "kubectl kustomize argocd/applications/eks/release-rbac"),
            ("kubernetes-manifests", "kubectl kustomize official-charts/cluster-autoscaler/eks"),
            ("kubernetes-manifests", "kubectl kustomize argocd/applications/eks/platform/cluster-autoscaler"),
            ("kubernetes-manifests", "--field-manager"),
            ("kubernetes-manifests", "../eks/scripts/bootstrap.py --help"),
            ("kubernetes-manifests", "../eks/scripts/release.py --help"),
            ("kubernetes-manifests", "grep -Fq -- 'verification-mode'"),
            ("kubernetes-manifests", "grep -Fq -- 'pre-build-check'"),
            ("kubernetes-manifests", "grep -Fq -- 'final-health-check'"),
            ("kubernetes-manifests", "local_release.py application --help"),
            ("kubernetes-manifests", "local_release.py register --help"),
            ("kubernetes-manifests", "tests/test_evaluation_registration.py tests/test_evaluation_sync.py scripts/release/evaluation_release.py"),
            ("kubernetes-manifests", "-k, --kustomize"),
            ("kubernetes-manifests", "for environment in eks local local-evaluation"),
            ("kubernetes-manifests", 'kubectl kustomize "argocd/applications/$environment"'),
            ("kubernetes-manifests", "eks/{platform,gateway,services} local/{platform,services}"),
            ("kubernetes-manifests", "--print-path"),
            ("kubernetes-manifests", "official-charts/qdrant/local/values.yaml"),
            ("kubernetes-manifests", "official-charts/qdrant/integration-test/values.yaml"),
            ("kubernetes-manifests", "official-charts/prefect/integration-test/values.yaml"),
            ("kubernetes-manifests", "official-charts/langfuse/integration-test/values.yaml"),
            ("kubernetes-manifests", "kubectl kustomize applications/overlays/integration-test/evaluation-runner"),
            ("kubernetes-manifests", "official-charts/prefect/local/values.yaml -f official-charts/prefect/local/existing-pvc.yaml"),
            ("kubernetes-manifests", "helm template prefect official-charts/prefect/*.tgz -n govbiz-evaluation --skip-tests -f official-charts/prefect/local/values.yaml"),
            ("kubernetes-manifests", "kubectl kustomize applications/overlays/local/evaluation-runner"),
            ("kubernetes-manifests", "scripts/validation/check_kubernetes.py"),
            ("kubernetes-manifests", "for profile in qdrant prefect langfuse"),
            ("kubernetes-manifests", "argocd/applications/$environment/platform/$profile"),
            ("kubernetes-manifests", "tests/test_platform_release.py tests/test_eks_gitops.py"),
            ("kubernetes-manifests", "scripts/argocd/registration_checks.py tests/test_argocd_registration_checks.py"),
            ("kubernetes-manifests", "../../.github/workflows/eks-release.yml tests/test_eks_release.py"),
            ("kubernetes-manifests", "../../.github/workflows/eks-rollback-watch.yml ../eks/scripts/rollback_watch.py tests/test_eks_rollback_watch.py"),
            ("kubernetes-manifests", "python3 -I -S -B ../eks/scripts/rollback_watch.py"),
            ("kubernetes-manifests", "tests/test_eks_image_builds.py ../eks/scripts/release.py ../eks/scripts/gitops.py"),
            ("kubernetes-manifests", "../eks/scripts/bootstrap.py tests/test_eks_bootstrap.py tests/test_langfuse_storage_chart.py"),
            ("kubernetes-manifests", "../eks/scripts/bootstrap.py --help"),
            ("kubernetes-manifests", "../eks/scripts/gitops.py --help"),
            ("kubernetes-manifests", "scripts/release/local_release.py --help"),
            ("kubernetes-manifests", "scripts/release/evaluation_release.py --help"),
            ("kubernetes-manifests", "unittest discover -s tests -p 'test_*.py'"),
            ("kubernetes-manifests", "../backup/scripts/ops_db_snapshot.py --help"),
            ("kubernetes-manifests", "scripts/release/deployment.py --help"),
            ("kubernetes-manifests", "scripts/validation/check_msa.py"),
            ("kubernetes-manifests", "scripts/validation/check_portfolio.py"),
            ("kubernetes-manifests", "scripts/local/bootstrap_data.py --disposable"),
            ("helm-gitops", "environments/integration-test/values.yaml"),
            ("helm-gitops", "helm lint official-charts/qdrant/eks/pdb --namespace govbiz-msa --strict"),
            ("helm-gitops", "helm lint official-charts/prefect/eks/pdb --namespace govbiz-evaluation --strict"),
            ("helm-gitops", "cd official-charts/langfuse"),
            ("helm-gitops", "--strict -f local/values.yaml"),
            ("helm-gitops", "helm template govbiz-observability ./*.tgz -n govbiz-observability --skip-tests -f eks/values.yaml"),
        ):
            steps = self.workflow["jobs"][job]["steps"]
            step = next((s for s in steps if command in s.get("run", "")), None)
            self.assertIsNotNone(step, f"{job} is missing {command}")
            self.assertNotIn("if", step)
            self.assertNotIn("continue-on-error", step)
            if job == "kubernetes-manifests":
                self.assertTrue(any("kubectl" in s.get("run", "") for s in steps[:steps.index(step)]))

    def test_application_policies_run_once_in_discovery(self):
        steps = self.workflow["jobs"]["kubernetes-manifests"]["steps"]
        commands = [line.strip() for step in steps for line in step.get("run", "").splitlines()]
        self.assertEqual(sum("unittest discover -s tests" in line for line in commands), 1)
        for command in ("python -B scripts/validation/check_kubernetes.py",
                        'kubectl kustomize "applications/overlays/eks/$service" >/dev/null',
                        "kubectl kustomize applications/overlays/integration-test >/dev/null"):
            self.assertNotIn(command, commands)

    def test_helm_job_uses_native_tools_for_environment_values(self):
        steps = self.workflow["jobs"]["helm-gitops"]["steps"]
        commands = "\n".join(step.get("run", "") for step in steps)
        self.assertNotIn("python", commands)
        self.assertFalse(any("setup-python" in step.get("uses", "") for step in steps))
        self.assertIn("charts/*/environments/{local,eks}/*/values.yaml", commands)
        self.assertIn('helm lint "$chart" --namespace govbiz-msa --strict -f "$values"', commands)
        self.assertIn('helm template "smoke-$profile"', commands)

    def test_both_render_jobs_install_and_verify_helm_before_checks(self):
        for name in ("kubernetes-manifests", "helm-gitops"):
            with self.subTest(job=name):
                steps = self.workflow["jobs"][name]["steps"]
                install = next(
                    i
                    for i, step in enumerate(steps)
                    if step.get("name")
                    == "Install pinned Helm with checksum verification"
                )
                guard = next(
                    i
                    for i, step in enumerate(steps)
                    if step.get("name") == "Verify pinned Helm version"
                )
                check = (
                    "unittest discover"
                    if name == "kubernetes-manifests"
                    else "environments/integration-test/values.yaml"
                )
                tests = next(
                    i for i, step in enumerate(steps) if check in step.get("run", "")
                )
                self.assertLess(install, guard)
                self.assertLess(guard, tests)
                for index in (install, guard, tests):
                    self.assertNotIn("if", steps[index])
                    self.assertNotIn("continue-on-error", steps[index])
                script = steps[install]["run"]
                archive = f"helm-{HELM_VERSION}-linux-amd64.tar.gz"
                self.assertIn(f"https://get.helm.sh/{archive}", script)
                self.assertIn(f"sha256sum --check {archive}.sha256sum", script)
                self.assertLess(
                    script.index("sha256sum --check"), script.index("tar -xzf")
                )
                self.assertIn('"$tool_dir/linux-amd64" >> "$GITHUB_PATH"', script)
                self.assertIn("set -euo pipefail", script)
                subprocess.run(["bash", "-n"], input=script, text=True, check=True)

    def test_script_suite_has_one_required_full_discovery(self):
        jobs = self.workflow["jobs"]
        discoveries = [
            (name, step)
            for name, job in jobs.items()
            for step in job["steps"]
            if "unittest discover -s tests" in step.get("run", "")
        ]
        self.assertEqual(len(discoveries), 1)
        name, step = discoveries[0]
        self.assertEqual(name, "kubernetes-manifests")
        self.assertEqual(
            step["run"], "PYTHONPATH=../.. python -B -m unittest discover -s tests -p 'test_*.py'"
        )
        self.assertNotIn("if", step)
        self.assertNotIn("continue-on-error", step)
        self.assertIn(name, jobs["merge-readiness"]["needs"])

    def test_workflow_version_guard_rejects_wrong_cli_and_cli_failure(self):
        for job in ("kubernetes-manifests", "helm-gitops"):
            guard = next(
                step["run"]
                for step in self.workflow["jobs"][job]["steps"]
                if step.get("name") == "Verify pinned Helm version"
            )
            for version, exit_code, accepted in (
                (HELM_VERSION, 0, True),
                ("v3.19.0", 0, False),
                ("v4.3.1", 0, False),
                ("", 1, False),
                (HELM_VERSION, 1, False),
            ):
                with (
                    self.subTest(job=job, version=version),
                    tempfile.TemporaryDirectory() as directory,
                ):
                    cli = Path(directory) / "helm"
                    cli.write_text(
                        f"#!/bin/sh\nprintf '%s' '{version}'\nexit {exit_code}\n",
                        encoding="utf-8",
                    )
                    cli.chmod(0o700)
                    result = subprocess.run(
                        ["bash", "-e", "-o", "pipefail", "-c", guard],
                        env={
                            **os.environ,
                            "PATH": directory + os.pathsep + os.environ["PATH"],
                        },
                        capture_output=True,
                        check=False,
                    )
                    self.assertEqual(result.returncode == 0, accepted)


if __name__ == "__main__":
    unittest.main()
