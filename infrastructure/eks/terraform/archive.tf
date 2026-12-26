resource "aws_s3_bucket" "archive" {
  bucket        = "govbiz-eks-mysql-${var.account_id}-${local.region}"
  force_destroy = false
  lifecycle { prevent_destroy = true }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "archive" {
  bucket = aws_s3_bucket.archive.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}

resource "aws_s3_bucket_versioning" "archive" {
  bucket = aws_s3_bucket.archive.id
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_bucket_public_access_block" "archive" {
  bucket                  = aws_s3_bucket.archive.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "archive" {
  bucket = aws_s3_bucket_versioning.archive.bucket
  rule {
    id     = "RetainThirtyFiveDays"
    status = "Enabled"
    filter {}
    expiration { days = 35 }
    noncurrent_version_expiration { noncurrent_days = 35 }
    abort_incomplete_multipart_upload { days_after_initiation = 3 }
  }
}

locals {
  archive_actions = {
    mysql-archive = ["s3:PutObject", "s3:AbortMultipartUpload"]
    mysql-restore = ["s3:GetObject"]
  }
}

resource "aws_iam_role" "archive" {
  for_each           = local.archive_actions
  name               = "govbiz-eks-${each.key}"
  assume_role_policy = local.pod_trust[each.key]
}

resource "aws_iam_role_policy" "archive" {
  for_each = local.archive_actions
  name     = each.key
  role     = aws_iam_role.archive[each.key].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["s3:ListBucket", "s3:GetBucketLocation"]
      Resource = "arn:aws:s3:::${aws_s3_bucket.archive.bucket}"
      }, {
      Effect   = "Allow"
      Action   = each.value
      Resource = "arn:aws:s3:::${aws_s3_bucket.archive.bucket}/mysql/*"
    }]
  })
}

resource "aws_eks_pod_identity_association" "archive" {
  for_each        = local.archive_actions
  cluster_name    = aws_eks_cluster.govbiz.name
  namespace       = local.pod_namespaces[each.key]
  service_account = each.key
  role_arn        = aws_iam_role.archive[each.key].arn
  depends_on      = [aws_iam_role_policy.archive, aws_eks_addon.network]
}
