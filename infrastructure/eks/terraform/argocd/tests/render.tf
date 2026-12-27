# Test fixture. Use the real provider for client-only rendering. The installation stays mocked.
provider "helm" {
  alias = "offline"
  kubernetes = {
    host = "https://127.0.0.1:1"
  }
}
data "helm_template" "eks" {
  provider     = helm.offline
  name         = helm_release.argocd.name
  namespace    = helm_release.argocd.namespace
  chart        = helm_release.argocd.chart
  version      = helm_release.argocd.version
  values       = helm_release.argocd.values
  kube_version = "1.36.0"
  validate     = false
}
