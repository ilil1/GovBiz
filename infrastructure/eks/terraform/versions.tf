terraform {
  required_version = "~> 1.14.7"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.39.0"
    }
  }

  # Supply a pre-existing, private state bucket at init. Never use the archive bucket.
  backend "s3" {
    key          = "govbiz/sydney/terraform.tfstate"
    region       = "ap-southeast-2"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region              = local.region
  allowed_account_ids = [var.account_id]
}

locals {
  region  = "ap-southeast-2"
  cluster = "govbiz-eks"
  tags    = { project = "govbiz", environment = "first-deployment" }
}
