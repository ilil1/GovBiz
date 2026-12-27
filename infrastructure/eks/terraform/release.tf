locals {
  project_name = "govbiz-eks-release-deploy"
  image_names  = toset(["core-service", "catalog-service", "ai-service", "ops-service", "evaluation-runner"])
}

resource "aws_ecr_repository" "service" {
  for_each             = local.image_names
  name                 = "govbiz-demo/${each.key}"
  image_tag_mutability = "IMMUTABLE"
  image_scanning_configuration { scan_on_push = true }
  force_delete = false
  lifecycle { prevent_destroy = true }
}

resource "aws_cloudwatch_log_group" "deploy" {
  name              = "/aws/codebuild/${local.project_name}"
  retention_in_days = 7
}

resource "aws_security_group" "deploy" {
  name_prefix = "govbiz-eks-release-"
  description = "Private CodeBuild runner"
  vpc_id      = aws_vpc.govbiz.id
}

variable "deploy_https_cidrs" {
  description = "Approved IPv4 destinations for the CodeBuild runner, one /16 or narrower network per HTTPS rule."
  type        = set(string)
  nullable    = false
  default     = []
  validation {
    condition = alltrue([for cidr in var.deploy_https_cidrs : try(
      cidrnetmask(cidr) != "" && cidrsubnet(cidr, 0, 0) == cidr && tonumber(split("/", cidr)[1]) >= 16,
      false
    )])
    error_message = "Use canonical IPv4 networks from /16 to /32 for approved build destinations."
  }
  validation {
    condition     = !var.enable_webhook || length(var.deploy_https_cidrs) > 0
    error_message = "Approve HTTPS destinations and check runner connectivity before enabling the release webhook."
  }
}

resource "aws_vpc_security_group_egress_rule" "deploy" {
  for_each          = var.deploy_https_cidrs
  security_group_id = aws_security_group.deploy.id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = each.value
}

resource "aws_vpc_security_group_egress_rule" "deploy_api" {
  security_group_id            = aws_security_group.deploy.id
  referenced_security_group_id = aws_eks_cluster.govbiz.vpc_config[0].cluster_security_group_id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_security_group_ingress_rule" "deploy_api" {
  security_group_id            = aws_eks_cluster.govbiz.vpc_config[0].cluster_security_group_id
  referenced_security_group_id = aws_security_group.deploy.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_iam_role" "deploy" {
  name = local.project_name
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "codebuild.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = var.account_id }
        ArnEquals    = { "aws:SourceArn" = "arn:aws:codebuild:${local.region}:${var.account_id}:project/${local.project_name}" }
      }
    }]
  })
}

resource "aws_iam_role_policy" "deploy" {
  name = "private-cluster-deploy"
  role = aws_iam_role.deploy.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = "arn:aws:logs:${local.region}:${var.account_id}:log-group:${aws_cloudwatch_log_group.deploy.name}:*"
      }, {
      Effect   = "Allow"
      Action   = ["codeconnections:GetConnection", "codeconnections:GetConnectionToken", "codeconnections:UseConnection"]
      Resource = var.github_connection_arn
      }, {
      Effect   = "Allow"
      Action   = ["ecr:GetAuthorizationToken"]
      Resource = "*"
      }, {
      Effect = "Allow"
      Action = [
        "ecr:DescribeRepositories", "ecr:BatchGetImage", "ecr:BatchCheckLayerAvailability",
        "ecr:GetDownloadUrlForLayer", "ecr:InitiateLayerUpload", "ecr:UploadLayerPart",
        "ecr:CompleteLayerUpload", "ecr:PutImage"
      ]
      Resource = values(aws_ecr_repository.service)[*].arn
      }, {
      Effect   = "Allow"
      Action   = ["eks:DescribeCluster"]
      Resource = "arn:aws:eks:${local.region}:${var.account_id}:cluster/${aws_eks_cluster.govbiz.name}"
      }, {
      Effect = "Allow"
      Action = [
        "ec2:CreateNetworkInterface", "ec2:DeleteNetworkInterface", "ec2:DescribeNetworkInterfaces",
        "ec2:DescribeVpcs", "ec2:DescribeSubnets", "ec2:DescribeSecurityGroups", "ec2:DescribeDhcpOptions"
      ]
      Resource = "*"
      }, {
      Effect    = "Allow"
      Action    = ["ec2:CreateNetworkInterfacePermission"]
      Resource  = "arn:aws:ec2:${local.region}:${var.account_id}:network-interface/*"
      Condition = { StringEquals = { "ec2:AuthorizedService" = "codebuild.amazonaws.com" } }
    }]
  })
}

resource "aws_eks_access_entry" "deploy" {
  cluster_name      = aws_eks_cluster.govbiz.name
  principal_arn     = aws_iam_role.deploy.arn
  type              = "STANDARD"
  kubernetes_groups = ["govbiz-eks-release"]
}

resource "aws_codebuild_project" "deploy" {
  name                   = local.project_name
  service_role           = aws_iam_role.deploy.arn
  concurrent_build_limit = 2
  build_timeout          = 195
  queued_timeout         = 30
  artifacts { type = "NO_ARTIFACTS" }
  source_version = "refs/heads/main"
  source {
    type            = "GITHUB"
    location        = "https://github.com/ilil1/GovBiz.git"
    git_clone_depth = 1
    auth {
      type     = "CODECONNECTIONS"
      resource = var.github_connection_arn
    }
    buildspec = <<-BUILD
      version: 0.2
      phases:
        build:
          commands:
            - echo 'Use the CI-gated EKS and Vercel release workflow'; exit 1
    BUILD
  }
  environment {
    type            = "LINUX_CONTAINER"
    compute_type    = "BUILD_GENERAL1_MEDIUM"
    image           = "aws/codebuild/standard:7.0"
    privileged_mode = true
    environment_variable {
      name  = "AWS_ACCOUNT_ID"
      value = var.account_id
    }
    environment_variable {
      name  = "EKS_CLUSTER_NAME"
      value = aws_eks_cluster.govbiz.name
    }
    environment_variable {
      name  = "KUBECONFIG"
      value = "/tmp/govbiz-eks-kubeconfig"
    }
  }
  vpc_config {
    vpc_id             = aws_vpc.govbiz.id
    subnets            = values(aws_subnet.private)[*].id
    security_group_ids = [aws_security_group.deploy.id]
  }
  logs_config {
    cloudwatch_logs {
      status     = "ENABLED"
      group_name = aws_cloudwatch_log_group.deploy.name
    }
  }
  depends_on = [
    aws_iam_role_policy.deploy, aws_eks_access_entry.deploy,
    aws_vpc_security_group_ingress_rule.deploy_api, aws_vpc_security_group_egress_rule.deploy_api,
    aws_vpc_security_group_egress_rule.deploy
  ]
}

resource "aws_codebuild_webhook" "deploy" {
  count        = var.enable_webhook ? 1 : 0
  project_name = aws_codebuild_project.deploy.name
  filter_group {
    filter {
      type    = "EVENT"
      pattern = "WORKFLOW_JOB_QUEUED"
    }
    filter {
      type    = "WORKFLOW_NAME"
      pattern = "^EKS and Vercel release$"
    }
    filter {
      type    = "ACTOR_ACCOUNT_ID"
      pattern = "^${var.github_actor_id}$"
    }
  }
}
