resource "aws_iam_role" "cluster" {
  name = "govbiz-eks-cluster"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "eks.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy_attachment" "cluster" {
  role       = aws_iam_role.cluster.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonEKSClusterPolicy"
}

resource "aws_cloudwatch_log_group" "cluster" {
  name              = "/aws/eks/${local.cluster}/cluster"
  retention_in_days = 7
}

resource "aws_eks_cluster" "govbiz" {
  name                          = local.cluster
  role_arn                      = aws_iam_role.cluster.arn
  version                       = "1.36"
  enabled_cluster_log_types     = ["api", "audit", "authenticator"]
  bootstrap_self_managed_addons = false
  access_config {
    authentication_mode                         = "API_AND_CONFIG_MAP"
    bootstrap_cluster_creator_admin_permissions = true
  }
  vpc_config {
    subnet_ids              = values(aws_subnet.private)[*].id
    endpoint_private_access = true
    endpoint_public_access  = false
  }
  tags       = local.tags
  depends_on = [aws_iam_role_policy_attachment.cluster, aws_cloudwatch_log_group.cluster]
}

resource "aws_vpc_security_group_ingress_rule" "admin_api" {
  count                        = var.admin_security_group_id == null ? 0 : 1
  security_group_id            = aws_eks_cluster.govbiz.vpc_config[0].cluster_security_group_id
  referenced_security_group_id = var.admin_security_group_id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_iam_role" "nodes" {
  name = "govbiz-eks-nodes"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "ec2.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy_attachment" "nodes" {
  for_each   = toset(["AmazonEKSWorkerNodePolicy", "AmazonEC2ContainerRegistryPullOnly"])
  role       = aws_iam_role.nodes.name
  policy_arn = "arn:aws:iam::aws:policy/${each.key}"
}

# EKS supplies the AL2023 AMI and merges nodeadm configuration into this MIME archive.
resource "aws_launch_template" "nodes" {
  name_prefix = "govbiz-eks-"
  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
  block_device_mappings {
    device_name = "/dev/xvda"
    ebs {
      encrypted             = true
      volume_type           = "gp3"
      volume_size           = 80
      delete_on_termination = true
    }
  }
  user_data = base64encode(<<-MIME
    MIME-Version: 1.0
    Content-Type: multipart/mixed; boundary="GOVBIZ"

    --GOVBIZ
    Content-Type: text/x-shellscript; charset="us-ascii"

    #!/bin/bash
    set -eu
    echo 'vm.max_map_count=1048576' > /etc/sysctl.d/99-govbiz-elasticsearch.conf
    sysctl -p /etc/sysctl.d/99-govbiz-elasticsearch.conf
    --GOVBIZ--
  MIME
  )
  tag_specifications {
    resource_type = "instance"
    tags          = local.tags
  }
  tags = local.tags
}

resource "aws_eks_node_group" "pool" {
  for_each        = { application = var.enable_autoscaler ? 2 : 1, observability = 1 }
  cluster_name    = aws_eks_cluster.govbiz.name
  node_group_name = each.key
  node_role_arn   = aws_iam_role.nodes.arn
  version         = aws_eks_cluster.govbiz.version
  ami_type        = "AL2023_x86_64_STANDARD"
  instance_types  = ["m7i-flex.large"]
  capacity_type   = "ON_DEMAND"
  subnet_ids      = [aws_subnet.private[local.data_zone].id]
  launch_template {
    id      = aws_launch_template.nodes.id
    version = aws_launch_template.nodes.latest_version
  }
  scaling_config {
    min_size     = 1
    desired_size = 1
    max_size     = each.value
  }
  labels = {
    "govbiz.io/workload-pool" = each.key
    "govbiz.io/http-pool"     = "shared"
  }
  tags = local.tags
  # Preserve the live replica count when Cluster Autoscaler has scaled up.
  lifecycle {
    ignore_changes = [scaling_config[0].desired_size]
  }
  depends_on = [
    aws_iam_role_policy_attachment.nodes, aws_eks_addon.network,
    aws_route_table_association.public, aws_route_table_association.private
  ]
}
