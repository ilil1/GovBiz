# A separate root so AWS-only plans never need a reachable Kubernetes API.
terraform {
  required_version = "~> 1.14.7"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.39.0"
    }
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "3.6.0"
    }
    helm = {
      source  = "hashicorp/helm"
      version = "3.3.0"
    }
  }

  backend "s3" {
    key          = "govbiz/sydney/argocd.tfstate"
    region       = "ap-southeast-2"
    encrypt      = true
    use_lockfile = true
  }
}

variable "account_id" {
  type     = string
  nullable = false
  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "Specify the 12-digit Sydney AWS account."
  }
}

variable "installation_id" {
  type     = string
  nullable = false
  validation {
    condition     = can(regex("^[a-f0-9]{32}$", var.installation_id))
    error_message = "Use the owner ID printed by bootstrap.py --installation-id."
  }
}

locals {
  region  = "ap-southeast-2"
  cluster = "govbiz-eks"
}

provider "aws" {
  region              = local.region
  allowed_account_ids = [var.account_id]
}

data "aws_eks_cluster" "govbiz" {
  name = local.cluster
  lifecycle {
    postcondition {
      condition     = self.arn == "arn:aws:eks:${local.region}:${var.account_id}:cluster/${local.cluster}" && self.status == "ACTIVE"
      error_message = "Argo CD requires the active Sydney govbiz-eks cluster in the selected account."
    }
  }
}

# Obtain short-lived credentials at use time, without exporting a token or using the current kind context.
locals {
  endpoint = data.aws_eks_cluster.govbiz.endpoint
  ca       = base64decode(data.aws_eks_cluster.govbiz.certificate_authority[0].data)
  auth = {
    api_version = "client.authentication.k8s.io/v1beta1"
    command     = "aws"
    args        = ["eks", "get-token", "--cluster-name", local.cluster, "--region", local.region, "--output", "json"]
  }
}

provider "kubernetes" {
  host                   = local.endpoint
  cluster_ca_certificate = local.ca
  insecure               = false
  exec {
    api_version = local.auth.api_version
    command     = local.auth.command
    args        = local.auth.args
  }
}

provider "helm" {
  helm_driver = "secret"
  kubernetes = {
    host                   = local.endpoint
    cluster_ca_certificate = local.ca
    insecure               = false
    exec                   = local.auth
  }
}
