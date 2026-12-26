locals {
  addon_permissions = {
    aws-node              = "AmazonEKS_CNI_Policy"
    ebs-csi-controller-sa = "AmazonEBSCSIDriverPolicyV2"
  }
  pod_namespaces = {
    aws-node              = "kube-system"
    ebs-csi-controller-sa = "kube-system"
    cluster-autoscaler    = "kube-system"
    mysql-archive         = "govbiz-msa"
    mysql-restore         = "govbiz-msa"
  }
  pod_trust = {
    for sa, namespace in local.pod_namespaces : sa => jsonencode({
      Version = "2012-10-17"
      Statement = [{
        Effect    = "Allow"
        Principal = { Service = "pods.eks.amazonaws.com" }
        Action    = ["sts:AssumeRole", "sts:TagSession"]
        Condition = { StringEquals = {
          "aws:SourceAccount"                         = var.account_id
          "aws:RequestTag/eks-cluster-name"           = local.cluster
          "aws:RequestTag/kubernetes-namespace"       = namespace
          "aws:RequestTag/kubernetes-service-account" = sa
        } }
      }]
    })
  }
}

resource "aws_iam_role" "addon" {
  for_each           = local.addon_permissions
  name               = "govbiz-eks-${each.key}"
  assume_role_policy = local.pod_trust[each.key]
}

resource "aws_iam_role_policy_attachment" "addon" {
  for_each   = local.addon_permissions
  role       = aws_iam_role.addon[each.key].name
  policy_arn = "arn:aws:iam::aws:policy/${each.value}"
}

# Network agents run as DaemonSets and must exist before private nodes join.
resource "aws_eks_addon" "network" {
  for_each             = toset(["eks-pod-identity-agent", "kube-proxy", "vpc-cni"])
  cluster_name         = aws_eks_cluster.govbiz.name
  addon_name           = each.key
  configuration_values = each.key == "vpc-cni" ? jsonencode({ enableNetworkPolicy = "true" }) : null
  dynamic "pod_identity_association" {
    for_each = each.key == "vpc-cni" ? ["aws-node"] : []
    content {
      service_account = pod_identity_association.value
      role_arn        = aws_iam_role.addon[pod_identity_association.value].arn
    }
  }
  depends_on = [aws_iam_role_policy_attachment.addon]
}

# Controller Deployments need schedulable nodes.
resource "aws_eks_addon" "services" {
  for_each     = toset(["coredns", "aws-ebs-csi-driver"])
  cluster_name = aws_eks_cluster.govbiz.name
  addon_name   = each.key
  dynamic "pod_identity_association" {
    for_each = each.key == "aws-ebs-csi-driver" ? ["ebs-csi-controller-sa"] : []
    content {
      service_account = pod_identity_association.value
      role_arn        = aws_iam_role.addon[pod_identity_association.value].arn
    }
  }
  depends_on = [aws_eks_node_group.pool, aws_iam_role_policy_attachment.addon]
}
