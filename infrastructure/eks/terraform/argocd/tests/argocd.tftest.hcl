mock_provider "aws" {
  mock_data "aws_eks_cluster" {
    defaults = {
      arn                   = "arn:aws:eks:ap-southeast-2:123456789012:cluster/govbiz-eks"
      endpoint              = "https://example.invalid"
      certificate_authority = [{ data = "dGVzdA==" }]
      status                = "ACTIVE"
    }
  }
}
mock_provider "kubernetes" {
  mock_data "kubernetes_resources" {
    defaults = { objects = [] }
  }
}
mock_provider "helm" {}

variables {
  account_id      = "123456789012"
  installation_id = "0123456789abcdef0123456789abcdef"
}

run "new_cluster" {
  # Materialize the mocked release so the test-only client renderer can consume it.
  command = apply

  assert {
    condition = (
      kubernetes_namespace_v1.gitops.metadata[0].labels["govbiz.io/bootstrap"] == var.installation_id &&
      helm_release.argocd.namespace == "govbiz-gitops" && helm_release.argocd.name == "argocd" &&
      !helm_release.argocd.create_namespace && !helm_release.argocd.take_ownership &&
      !helm_release.argocd.replace && !helm_release.argocd.force_update && !helm_release.argocd.upgrade_install &&
      helm_release.argocd.wait && !helm_release.argocd.skip_crds
    )
    error_message = "New installs must preserve ownership and wait for Argo CD."
  }

  assert {
    condition = (
      filesha256(helm_release.argocd.chart) == "6eda90bdd18de538511c9b9aca1ca7ba7a1ca5b919f598714d0e91cd7155d119" &&
      helm_release.argocd.version == "10.9.6" &&
      helm_release.argocd.values[0] == file("../../../gitops/official-charts/argo-cd/common.yaml") &&
      helm_release.argocd.values[1] == file("../../../gitops/official-charts/argo-cd/eks/values.yaml") &&
      yamldecode(helm_release.argocd.values[2]).server.service.labels["govbiz.io/bootstrap"] == var.installation_id &&
      helm_release.argocd.postrender.binary_path == "python3" &&
      filesha256(one(helm_release.argocd.postrender.args)) == filesha256("../../../gitops/scripts/helm/plugins/govbiz-argocd/render.py")
    )
    error_message = "Terraform must install the audited chart and run the HTTPS and RBAC renderer with EKS values."
  }
}

run "wrong_account" {
  command = plan
  variables {
    account_id = "999999999999"
  }
  expect_failures = [data.aws_eks_cluster.govbiz]
}

run "foreign_namespace" {
  command = plan
  override_data {
    target = data.kubernetes_resources.namespace
    values = { objects = [{ metadata = { labels = { "govbiz.io/bootstrap" = "foreign" } } }] }
  }
  expect_failures = [kubernetes_namespace_v1.gitops]
}

run "foreign_release" {
  command = plan
  override_data {
    target = data.kubernetes_resources.server
    values = { objects = [{ metadata = {
      labels      = { "govbiz.io/bootstrap" = "foreign" }
      annotations = { "meta.helm.sh/release-name" = "argocd", "meta.helm.sh/release-namespace" = "govbiz-gitops" }
    } }] }
  }
  expect_failures = [helm_release.argocd]
}

run "unmanaged_server" {
  command = plan
  override_data {
    target = data.kubernetes_resources.server
    values = { objects = [{ metadata = { labels = { "govbiz.io/bootstrap" = "0123456789abcdef0123456789abcdef" } } }] }
  }
  expect_failures = [helm_release.argocd]
}

run "wrong_helm_release" {
  command = plan
  override_data {
    target = data.kubernetes_resources.server
    values = { objects = [{ metadata = {
      labels      = { "govbiz.io/bootstrap" = "0123456789abcdef0123456789abcdef" }
      annotations = { "meta.helm.sh/release-name" = "other", "meta.helm.sh/release-namespace" = "govbiz-gitops" }
    } }] }
  }
  expect_failures = [helm_release.argocd]
}

run "terminating_namespace" {
  command = plan
  override_data {
    target = data.kubernetes_resources.namespace
    values = { objects = [{ metadata = {
      labels            = { "govbiz.io/bootstrap" = "0123456789abcdef0123456789abcdef" }
      deletionTimestamp = "2026-01-01T00:00:00Z"
    } }] }
  }
  expect_failures = [kubernetes_namespace_v1.gitops]
}

run "owned_retry" {
  command = plan
  override_data {
    target = data.kubernetes_resources.namespace
    values = { objects = [{ metadata = { labels = { "govbiz.io/bootstrap" = "0123456789abcdef0123456789abcdef" } } }] }
  }
  override_data {
    target = data.kubernetes_resources.server
    values = { objects = [{ metadata = {
      labels      = { "govbiz.io/bootstrap" = "0123456789abcdef0123456789abcdef" }
      annotations = { "meta.helm.sh/release-name" = "argocd", "meta.helm.sh/release-namespace" = "govbiz-gitops" }
    } }] }
  }
}
