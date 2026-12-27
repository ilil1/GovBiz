locals {
  namespace = "govbiz-gitops"
  release   = "argocd"
  owner     = "govbiz.io/bootstrap"
  gitops    = "${path.module}/../../../gitops"
  chart_dir = "${local.gitops}/official-charts/argo-cd"
  lock      = yamldecode(file("${local.chart_dir}/chart.lock.yaml"))
  archive   = "${local.chart_dir}/argo-cd-${local.lock.version}.tgz"
  renderer  = "${local.gitops}/scripts/helm/plugins/govbiz-argocd/render.py"
  config    = "${local.gitops}/argocd/argocd-config.yaml"
}

# Read the live owners even on a retry. Never repair an ownership mismatch by relabelling.
data "kubernetes_resources" "namespace" {
  api_version    = "v1"
  kind           = "Namespace"
  field_selector = "metadata.name=${local.namespace}"
}

resource "kubernetes_namespace_v1" "gitops" {
  metadata {
    name   = local.namespace
    labels = { (local.owner) = var.installation_id }
  }
  lifecycle {
    prevent_destroy = true
    precondition {
      condition = alltrue([for obj in data.kubernetes_resources.namespace.objects :
        try(obj.metadata.labels[local.owner], "") == var.installation_id &&
        try(obj.metadata.deletionTimestamp, null) == null
      ])
      error_message = "The GitOps namespace is terminating or belongs to a different installation."
    }
  }
}

# The provider cannot set Helm CLI --labels on the release Secret. Put the
# installation ID on the chart's server Service alongside Helm's own annotations.
data "kubernetes_resources" "server" {
  api_version    = "v1"
  kind           = "Service"
  namespace      = local.namespace
  field_selector = "metadata.name=argocd-server"
}

resource "helm_release" "argocd" {
  name      = local.release
  namespace = kubernetes_namespace_v1.gitops.metadata[0].name
  chart     = local.archive
  version   = local.lock.version
  values = [
    file("${local.chart_dir}/common.yaml"),
    file("${local.chart_dir}/eks/values.yaml"),
    yamlencode({ server = { service = { labels = { (local.owner) = var.installation_id } } } })
  ]

  # Track the two inputs outside the Helm values, including edits at the same path.
  description = "GovBiz ${local.lock.sha256} ${filesha256(local.renderer)} ${filesha256(local.config)}"
  postrender = {
    binary_path = "python3"
    args        = [local.renderer]
  }

  create_namespace = false
  upgrade_install  = false
  take_ownership   = false
  force_update     = false
  replace          = false
  wait             = true
  timeout          = 300
  max_history      = 10
  skip_crds        = false

  lifecycle {
    prevent_destroy = true
    precondition {
      condition     = local.lock.name == "argo-cd" && filesha256(local.archive) == local.lock.sha256
      error_message = "Argo CD chart does not match chart.lock.yaml."
    }
    precondition {
      condition = alltrue([for obj in data.kubernetes_resources.server.objects :
        try(obj.metadata.labels[local.owner], "") == var.installation_id &&
        try(obj.metadata.annotations["meta.helm.sh/release-name"], "") == local.release &&
        try(obj.metadata.annotations["meta.helm.sh/release-namespace"], "") == local.namespace &&
        try(obj.metadata.deletionTimestamp, null) == null
      ])
      error_message = "An existing Argo CD server is terminating or belongs to a different installation."
    }
  }
}
