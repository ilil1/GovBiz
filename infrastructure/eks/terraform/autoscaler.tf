locals {
  discovery_tags = {
    "k8s.io/cluster-autoscaler/enabled"          = "true"
    "k8s.io/cluster-autoscaler/${local.cluster}" = "owned"
    "govbiz.io/workload-pool"                    = "application"
  }
}

# EKS node group tags do not propagate to the underlying ASG.
resource "aws_autoscaling_group_tag" "application" {
  for_each               = var.enable_autoscaler ? local.discovery_tags : {}
  autoscaling_group_name = one(aws_eks_node_group.pool["application"].resources[0].autoscaling_groups).name
  tag {
    key                 = each.key
    value               = each.value
    propagate_at_launch = false
  }
}

resource "aws_iam_role" "autoscaler" {
  count              = var.enable_autoscaler ? 1 : 0
  name               = "govbiz-eks-cluster-autoscaler"
  assume_role_policy = local.pod_trust["cluster-autoscaler"]
  tags               = local.tags
}

resource "aws_iam_role_policy" "autoscaler" {
  count = var.enable_autoscaler ? 1 : 0
  name  = "discover-and-scale-govbiz-pool"
  role  = aws_iam_role.autoscaler[0].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["autoscaling:SetDesiredCapacity", "autoscaling:TerminateInstanceInAutoScalingGroup"]
      Resource = "*"
      Condition = { StringEquals = {
        for key, value in local.discovery_tags : "autoscaling:ResourceTag/${key}" => value
      } }
      }, {
      Effect = "Allow"
      Action = [
        "autoscaling:DescribeAutoScalingGroups", "autoscaling:DescribeAutoScalingInstances",
        "autoscaling:DescribeLaunchConfigurations", "autoscaling:DescribeScalingActivities",
        "autoscaling:DescribeTags", "ec2:DescribeImages", "ec2:DescribeInstanceTypes",
        "ec2:DescribeLaunchTemplateVersions", "ec2:GetInstanceTypesFromInstanceRequirements"
      ]
      Resource = "*"
      }, {
      Effect   = "Allow"
      Action   = ["eks:DescribeNodegroup"]
      Resource = "arn:aws:eks:${local.region}:${var.account_id}:nodegroup/${local.cluster}/application/*"
    }]
  })
}

resource "aws_eks_pod_identity_association" "autoscaler" {
  count           = var.enable_autoscaler ? 1 : 0
  cluster_name    = aws_eks_cluster.govbiz.name
  namespace       = local.pod_namespaces["cluster-autoscaler"]
  service_account = "cluster-autoscaler"
  role_arn        = aws_iam_role.autoscaler[0].arn
  depends_on      = [aws_iam_role_policy.autoscaler, aws_eks_addon.network]
}
