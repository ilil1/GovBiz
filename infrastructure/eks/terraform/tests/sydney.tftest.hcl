# No credentials or backend. Real resource arguments, simulated AWS-generated IDs.
mock_provider "aws" {
  mock_resource "aws_vpc" {
    override_during = plan
    defaults        = { id = "vpc-0123456789abcdef0" }
  }
  mock_resource "aws_ecr_repository" {
    override_during = plan
    defaults        = { arn = "arn:aws:ecr:ap-southeast-2:123456789012:repository/govbiz-demo/example" }
  }
  mock_resource "aws_cloudfront_vpc_origin" {
    override_during = plan
    defaults        = { id = "vo-example" }
  }
  mock_resource "aws_cloudfront_function" {
    override_during = plan
    defaults        = { arn = "arn:aws:cloudfront::123456789012:function/example" }
  }
  mock_resource "aws_cloudfront_distribution" {
    override_during = plan
  }
  mock_data "aws_lb" {
    defaults = {
      arn                = "arn:aws:elasticloadbalancing:ap-southeast-2:123456789012:loadbalancer/app/k8s-govbiz/0123456789abcdef"
      dns_name           = "internal-k8s-govbiz-123.ap-southeast-2.elb.amazonaws.com"
      internal           = true
      load_balancer_type = "application"
      vpc_id             = "vpc-0123456789abcdef0"
    }
  }
}

override_resource {
  target          = aws_subnet.private["ap-southeast-2a"]
  override_during = plan
  values          = { id = "subnet-aaaaaaaaaaaaaaaaa" }
}
override_resource {
  target          = aws_subnet.private["ap-southeast-2c"]
  override_during = plan
  values          = { id = "subnet-ccccccccccccccccc" }
}

variables {
  account_id            = "123456789012"
  github_actor_id       = "98765"
  github_connection_arn = "arn:aws:codeconnections:ap-southeast-2:123456789012:connection/12345678-1234-1234-1234-123456789012"
}

run "initial_install" {
  command = plan
  assert {
    condition     = length(aws_vpc_security_group_egress_rule.deploy) == 0
    error_message = "The runner must have no CIDR-based egress before destinations are approved."
  }
  assert {
    condition = (
      aws_vpc.govbiz.cidr_block == "10.80.0.0/16" && aws_nat_gateway.shared.connectivity_type == "public" &&
      toset(keys(aws_subnet.private)) == toset(["ap-southeast-2a", "ap-southeast-2c"]) &&
      alltrue([for subnet in aws_subnet.private : !subnet.map_public_ip_on_launch && subnet.tags["kubernetes.io/role/internal-elb"] == "1"]) &&
      toset(aws_eks_cluster.govbiz.vpc_config[0].subnet_ids) == toset(["subnet-aaaaaaaaaaaaaaaaa", "subnet-ccccccccccccccccc"]) &&
      aws_eks_cluster.govbiz.vpc_config[0].endpoint_private_access &&
      !aws_eks_cluster.govbiz.vpc_config[0].endpoint_public_access &&
      length(aws_vpc_security_group_ingress_rule.admin_api) == 0 &&
      aws_eks_cluster.govbiz.access_config[0].authentication_mode == "API_AND_CONFIG_MAP" &&
      aws_eks_cluster.govbiz.version == "1.36" && aws_cloudwatch_log_group.cluster.retention_in_days == 7
    )
    error_message = "Sydney private VPC, ALB discovery or private-only EKS API contract changed."
  }
  assert {
    condition = (
      toset(keys(aws_eks_node_group.pool)) == toset(["application", "observability"]) &&
      alltrue([for pool, group in aws_eks_node_group.pool :
        group.labels["govbiz.io/workload-pool"] == pool && group.labels["govbiz.io/http-pool"] == "shared" &&
        one(group.instance_types) == "m7i-flex.large" && group.ami_type == "AL2023_x86_64_STANDARD" &&
        group.scaling_config[0].min_size == 1 && group.scaling_config[0].max_size == 1 &&
        group.scaling_config[0].desired_size == 1 && one(group.subnet_ids) == "subnet-aaaaaaaaaaaaaaaaa"
      ]) && aws_launch_template.nodes.metadata_options[0].http_tokens == "required" &&
      aws_launch_template.nodes.metadata_options[0].http_put_response_hop_limit == 1 &&
      tobool(aws_launch_template.nodes.block_device_mappings[0].ebs[0].encrypted) &&
      aws_launch_template.nodes.block_device_mappings[0].ebs[0].volume_size == 80 &&
      strcontains(base64decode(aws_launch_template.nodes.user_data), "vm.max_map_count=1048576") &&
      toset(keys(aws_eks_addon.network)) == toset(["eks-pod-identity-agent", "vpc-cni", "kube-proxy"]) &&
      toset(keys(aws_eks_addon.services)) == toset(["coredns", "aws-ebs-csi-driver"]) &&
      one(aws_eks_addon.network["vpc-cni"].pod_identity_association).service_account == "aws-node" &&
      one(aws_eks_addon.services["aws-ebs-csi-driver"].pod_identity_association).service_account == "ebs-csi-controller-sa" &&
      jsondecode(aws_eks_addon.network["vpc-cni"].configuration_values).enableNetworkPolicy == "true" &&
      length(aws_autoscaling_group_tag.application) == 0
    )
    error_message = "Node pools must start private, IMDSv2-only and compatible with Elasticsearch and NetworkPolicy."
  }
  assert {
    condition = (
      length(aws_codebuild_webhook.deploy) == 0 && length(aws_cloudfront_distribution.edge) == 0 &&
      aws_codebuild_project.deploy.name == "govbiz-eks-release-deploy" &&
      aws_codebuild_project.deploy.concurrent_build_limit == 2 && aws_codebuild_project.deploy.build_timeout == 195 &&
      aws_codebuild_project.deploy.queued_timeout == 30 && aws_codebuild_project.deploy.environment[0].privileged_mode &&
      aws_codebuild_project.deploy.environment[0].compute_type == "BUILD_GENERAL1_MEDIUM" &&
      aws_codebuild_project.deploy.source[0].auth[0].type == "CODECONNECTIONS" &&
      aws_codebuild_project.deploy.source[0].auth[0].resource == var.github_connection_arn &&
      aws_codebuild_project.deploy.source[0].type == "GITHUB" &&
      aws_codebuild_project.deploy.source[0].location == "https://github.com/ilil1/GovBiz.git" &&
      aws_codebuild_project.deploy.source_version == "refs/heads/main" &&
      strcontains(aws_codebuild_project.deploy.source[0].buildspec, "exit 1") &&
      aws_codebuild_project.deploy.vpc_config[0].vpc_id == aws_vpc.govbiz.id &&
      toset(aws_codebuild_project.deploy.vpc_config[0].subnets) == toset(["subnet-aaaaaaaaaaaaaaaaa", "subnet-ccccccccccccccccc"]) &&
      aws_vpc_security_group_ingress_rule.deploy_api.from_port == 443 &&
      aws_vpc_security_group_ingress_rule.deploy_api.to_port == 443 &&
      aws_vpc_security_group_egress_rule.deploy_api.ip_protocol == "tcp" &&
      aws_vpc_security_group_egress_rule.deploy_api.from_port == 443 &&
      aws_vpc_security_group_egress_rule.deploy_api.to_port == 443 &&
      aws_vpc_security_group_egress_rule.deploy_api.cidr_ipv4 == null &&
      one(aws_eks_access_entry.deploy.kubernetes_groups) == "govbiz-eks-release"
    )
    error_message = "Private runner, restricted release access or initial closed webhook/edge policy changed."
  }
  assert {
    condition = (
      toset([for repo in aws_ecr_repository.service : repo.name]) == toset([
        "govbiz-demo/core-service", "govbiz-demo/catalog-service", "govbiz-demo/ai-service",
        "govbiz-demo/ops-service", "govbiz-demo/evaluation-runner"
        ]) && alltrue([for repo in aws_ecr_repository.service :
        repo.image_tag_mutability == "IMMUTABLE" && repo.image_scanning_configuration[0].scan_on_push && !repo.force_delete
      ]) &&
      jsondecode(aws_iam_role.deploy.assume_role_policy).Statement[0].Principal.Service == "codebuild.amazonaws.com" &&
      jsondecode(aws_iam_role.deploy.assume_role_policy).Statement[0].Condition.ArnEquals["aws:SourceArn"] == "arn:aws:codebuild:ap-southeast-2:123456789012:project/govbiz-eks-release-deploy" &&
      length(one([for s in jsondecode(aws_iam_role_policy.deploy.policy).Statement : s.Resource if contains(s.Action, "ecr:PutImage")])) == 5 &&
      one([for s in jsondecode(aws_iam_role_policy.deploy.policy).Statement : s.Resource if contains(s.Action, "codeconnections:GetConnectionToken")]) == var.github_connection_arn &&
      alltrue([for s in jsondecode(aws_iam_role_policy.deploy.policy).Statement : !contains(s.Action, "iam:*") && !contains(s.Action, "sts:AssumeRoleWithWebIdentity")])
    )
    error_message = "Release IAM scope or ECR retention changed."
  }
  assert {
    condition = (
      aws_s3_bucket.archive.bucket == "govbiz-eks-mysql-123456789012-ap-southeast-2" && !aws_s3_bucket.archive.force_destroy &&
      aws_s3_bucket_versioning.archive.versioning_configuration[0].status == "Enabled" &&
      aws_s3_bucket_public_access_block.archive.restrict_public_buckets &&
      aws_s3_bucket_public_access_block.archive.block_public_acls && aws_s3_bucket_public_access_block.archive.ignore_public_acls &&
      aws_s3_bucket_public_access_block.archive.block_public_policy &&
      one(aws_s3_bucket_server_side_encryption_configuration.archive.rule).apply_server_side_encryption_by_default[0].sse_algorithm == "AES256" &&
      toset(keys(aws_eks_pod_identity_association.archive)) == toset(["mysql-archive", "mysql-restore"]) &&
      alltrue([for role in aws_iam_role_policy.archive : jsondecode(role.policy).Statement[1].Resource == "arn:aws:s3:::govbiz-eks-mysql-123456789012-ap-southeast-2/mysql/*"]) &&
      aws_s3_bucket_lifecycle_configuration.archive.rule[0].expiration[0].days == 35 &&
      aws_s3_bucket_lifecycle_configuration.archive.rule[0].noncurrent_version_expiration[0].noncurrent_days == 35 &&
      alltrue([for sa, association in aws_eks_pod_identity_association.archive :
        association.namespace == "govbiz-msa" && association.service_account == sa &&
        jsondecode(aws_iam_role.archive[sa].assume_role_policy).Statement[0].Condition.StringEquals["aws:RequestTag/kubernetes-service-account"] == sa
      ]) &&
      toset(jsondecode(aws_iam_role_policy.archive["mysql-archive"].policy).Statement[1].Action) == toset(["s3:PutObject", "s3:AbortMultipartUpload"]) &&
      toset(jsondecode(aws_iam_role_policy.archive["mysql-restore"].policy).Statement[1].Action) == toset(["s3:GetObject"])
    )
    error_message = "Archive retention, write-only backup or read-only restore contract changed."
  }
}

run "scaling_and_release" {
  command = plan
  variables {
    enable_autoscaler  = true
    enable_webhook     = true
    deploy_https_cidrs = ["192.0.2.8/32", "198.51.100.0/24"]
  }
  assert {
    condition = (
      toset([for rule in aws_vpc_security_group_egress_rule.deploy : rule.cidr_ipv4]) ==
      toset(["192.0.2.8/32", "198.51.100.0/24"]) &&
      alltrue([for rule in aws_vpc_security_group_egress_rule.deploy :
        rule.ip_protocol == "tcp" && rule.from_port == 443 && rule.to_port == 443
      ])
    )
    error_message = "Only the approved HTTPS destinations may be reachable by CIDR."
  }
  assert {
    condition = (
      aws_eks_node_group.pool["application"].scaling_config[0].max_size == 2 &&
      aws_eks_node_group.pool["observability"].scaling_config[0].max_size == 1 &&
      length(aws_autoscaling_group_tag.application) == 3 &&
      aws_autoscaling_group_tag.application["k8s.io/cluster-autoscaler/enabled"].tag[0].value == "true" &&
      aws_autoscaling_group_tag.application["k8s.io/cluster-autoscaler/govbiz-eks"].tag[0].value == "owned" &&
      aws_autoscaling_group_tag.application["govbiz.io/workload-pool"].tag[0].value == "application" &&
      aws_eks_pod_identity_association.autoscaler[0].service_account == "cluster-autoscaler" &&
      jsondecode(aws_iam_role_policy.autoscaler[0].policy).Statement[0].Condition.StringEquals["autoscaling:ResourceTag/govbiz.io/workload-pool"] == "application"
    )
    error_message = "Autoscaler must discover and scale only the application group."
  }
  assert {
    condition = { for f in one(aws_codebuild_webhook.deploy[0].filter_group).filter : f.type => f.pattern } == {
      EVENT            = "WORKFLOW_JOB_QUEUED"
      WORKFLOW_NAME    = "^EKS and Vercel release$"
      ACTOR_ACCOUNT_ID = "^98765$"
    }
    error_message = "Runner filters must be ANDed in a single group."
  }
}

run "reject_webhook_without_destinations" {
  command = plan
  variables { enable_webhook = true }
  expect_failures = [var.deploy_https_cidrs]
}

run "reject_unrestricted_build_egress" {
  command = plan
  variables { deploy_https_cidrs = ["0.0.0.0/0"] }
  expect_failures = [var.deploy_https_cidrs]
}

run "reject_overbroad_build_egress" {
  command = plan
  variables { deploy_https_cidrs = ["0.0.0.0/1", "128.0.0.0/1"] }
  expect_failures = [var.deploy_https_cidrs]
}

run "reject_invalid_build_egress" {
  command = plan
  variables { deploy_https_cidrs = ["192.0.2.3/24"] }
  expect_failures = [var.deploy_https_cidrs]
}

run "api_without_dashboards" {
  command = plan
  variables { enable_api_edge = true }
  assert {
    condition     = length(aws_cloudfront_distribution.edge) == 1 && length(one(aws_cloudfront_distribution.edge["api"].origin).custom_header) == 0
    error_message = "API alone must work without dashboard secrets."
  }
}

run "both_dashboards" {
  command = plan
  variables {
    enable_api_edge        = true
    enable_langfuse_edge   = true
    argo_allowed_ipv4      = "203.0.113.9"
    langfuse_allowed_ipv4  = "203.0.113.8"
    argo_origin_secret     = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    langfuse_origin_secret = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  }
  assert {
    condition = (
      length(aws_cloudfront_vpc_origin.api) == 1 && length(aws_cloudfront_distribution.edge) == 2 &&
      alltrue([for id, cdn in aws_cloudfront_distribution.edge :
        one(cdn.origin).vpc_origin_config[0].vpc_origin_id == "vo-example" &&
        one(cdn.origin).domain_name == "internal-k8s-govbiz-123.ap-southeast-2.elb.amazonaws.com" &&
        one(cdn.origin).connection_attempts == 1 && one(cdn.origin).vpc_origin_config[0].origin_read_timeout == 120 &&
        cdn.viewer_certificate[0].cloudfront_default_certificate && length(cdn.logging_config) == 0 &&
        length(cdn.ordered_cache_behavior) == 0 &&
        cdn.default_cache_behavior[0].target_origin_id == id &&
        cdn.default_cache_behavior[0].viewer_protocol_policy == "https-only" &&
        cdn.default_cache_behavior[0].cache_policy_id == "4135ea2d-6df8-44a3-9df3-4b5a84be39ad" &&
        cdn.default_cache_behavior[0].origin_request_policy_id == "b689b0a8-53d0-40ab-baf2-68738e2966ac" &&
        toset(cdn.default_cache_behavior[0].allowed_methods) == toset(["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"]) &&
        one(cdn.default_cache_behavior[0].function_association).event_type == "viewer-request" &&
        aws_cloudfront_function.viewer[id].runtime == "cloudfront-js-2.0" && aws_cloudfront_function.viewer[id].publish &&
        toset([for err in cdn.custom_error_response : err.error_code]) == toset([400, 403, 404, 405, 414, 416, 500, 501, 502, 503, 504]) &&
        alltrue([for err in cdn.custom_error_response : err.error_caching_min_ttl == 0 && err.response_code == null])
      ])
    )
    error_message = "Authenticated requests must use a single private origin without caching or retries."
  }
  assert {
    condition = (
      !aws_cloudfront_distribution.edge["langfuse"].is_ipv6_enabled &&
      one(aws_cloudfront_distribution.edge["langfuse"].origin).origin_path == "/_langfuse" &&
      one(one(aws_cloudfront_distribution.edge["langfuse"].origin).custom_header).value == var.langfuse_origin_secret &&
      one(one(aws_cloudfront_distribution.edge["api"].origin).custom_header).value == var.argo_origin_secret &&
      one(one(aws_cloudfront_distribution.edge["api"].origin).custom_header).name == "x-govbiz-argo-origin" &&
      one(one(aws_cloudfront_distribution.edge["langfuse"].origin).custom_header).name == "x-govbiz-langfuse-origin" &&
      strcontains(aws_cloudfront_function.viewer["api"].code, "203.0.113.9") &&
      strcontains(aws_cloudfront_function.viewer["langfuse"].code, "203.0.113.8") &&
      alltrue([for viewer in aws_cloudfront_function.viewer : !strcontains(viewer.code, var.argo_origin_secret) && !strcontains(viewer.code, var.langfuse_origin_secret)])
    )
    error_message = "The dashboard routes, client IPs and private origin secrets must remain separate."
  }
}

run "private_admin_access" {
  command = plan
  variables { admin_security_group_id = "sg-0123456789abcdef0" }
  assert {
    condition = (
      aws_eks_cluster.govbiz.vpc_config[0].endpoint_private_access &&
      !aws_eks_cluster.govbiz.vpc_config[0].endpoint_public_access &&
      one(aws_vpc_security_group_ingress_rule.admin_api).referenced_security_group_id == "sg-0123456789abcdef0" &&
      one(aws_vpc_security_group_ingress_rule.admin_api).ip_protocol == "tcp" &&
      one(aws_vpc_security_group_ingress_rule.admin_api).from_port == 443 &&
      one(aws_vpc_security_group_ingress_rule.admin_api).to_port == 443
    )
    error_message = "Operator access must be limited to HTTPS from the specified private management security group."
  }
}

run "reject_public_api" {
  command = plan
  variables { admin_security_group_id = "0.0.0.0/0" }
  expect_failures = [var.admin_security_group_id]
}
run "reject_wrong_account" {
  command = plan
  variables { github_connection_arn = "arn:aws:codeconnections:ap-southeast-2:999999999999:connection/abcd" }
  expect_failures = [var.github_connection_arn]
}
run "reject_bad_viewer_input" {
  command = plan
  variables {
    argo_allowed_ipv4     = "203.0.113.9/32"
    langfuse_allowed_ipv4 = "256.2.3.4"
  }
  expect_failures = [var.argo_allowed_ipv4, var.langfuse_allowed_ipv4]
}
run "reject_invalid_argo_secret" {
  command = plan
  variables { argo_origin_secret = "invalid" }
  expect_failures = [var.argo_origin_secret]
}
run "reject_shared_dashboard_secret" {
  command = plan
  variables {
    enable_api_edge        = true
    enable_langfuse_edge   = true
    argo_origin_secret     = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    langfuse_origin_secret = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  }
  expect_failures = [var.langfuse_origin_secret]
}
run "require_langfuse_secret" {
  command = plan
  variables {
    enable_api_edge      = true
    enable_langfuse_edge = true
  }
  expect_failures = [var.langfuse_origin_secret]
}
run "reject_public_origin" {
  command = plan
  variables { enable_api_edge = true }
  override_data {
    target = data.aws_lb.gateway[0]
    values = {
      arn                = "arn:aws:elasticloadbalancing:ap-southeast-2:123456789012:loadbalancer/app/k8s-govbiz/0123456789abcdef"
      dns_name           = "internal-k8s-govbiz-123.ap-southeast-2.elb.amazonaws.com"
      internal           = false
      load_balancer_type = "application"
      vpc_id             = "vpc-0123456789abcdef0"
    }
  }
  expect_failures = [data.aws_lb.gateway[0]]
}

run "reject_another_vpc" {
  command = plan
  variables { enable_api_edge = true }
  override_data {
    target = data.aws_lb.gateway[0]
    values = {
      arn                = "arn:aws:elasticloadbalancing:ap-southeast-2:123456789012:loadbalancer/app/k8s-govbiz/0123456789abcdef"
      dns_name           = "internal-k8s-govbiz-123.ap-southeast-2.elb.amazonaws.com"
      internal           = true
      load_balancer_type = "application"
      vpc_id             = "vpc-11111111111111111"
    }
  }
  expect_failures = [aws_cloudfront_vpc_origin.api[0]]
}
