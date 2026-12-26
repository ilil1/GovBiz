output "cluster_name" {
  value = aws_eks_cluster.govbiz.name
}

output "vpc_id" {
  value = aws_vpc.govbiz.id
}

output "deploy_project_name" {
  value = aws_codebuild_project.deploy.name
}

output "deploy_role_arn" {
  value = aws_iam_role.deploy.arn
}

output "archive_bucket" {
  value = aws_s3_bucket.archive.bucket
}

output "autoscaler_role_arn" {
  value = one(aws_iam_role.autoscaler[*].arn)
}

output "api_origin" {
  value = var.enable_api_edge ? "https://${aws_cloudfront_distribution.edge["api"].domain_name}" : null
}

output "langfuse_origin" {
  value = var.enable_langfuse_edge ? "https://${aws_cloudfront_distribution.edge["langfuse"].domain_name}" : null
}

output "distribution_ids" {
  value = { for key, distribution in aws_cloudfront_distribution.edge : key => distribution.id }
}
