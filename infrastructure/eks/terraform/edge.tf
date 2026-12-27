# The AWS Load Balancer Controller owns the ALB. Its implicit IngressGroup is
# namespace/name. A missing or ambiguous match fails the edge plan.
data "aws_lb" "gateway" {
  count = var.enable_api_edge ? 1 : 0
  tags = {
    "elbv2.k8s.aws/cluster" = local.cluster
    "ingress.k8s.aws/stack" = "govbiz-msa/api-gateway"
  }
  lifecycle {
    postcondition {
      condition = (
        self.internal && self.load_balancer_type == "application" &&
        startswith(self.arn, "arn:aws:elasticloadbalancing:${local.region}:${var.account_id}:loadbalancer/app/") &&
        can(regex("^internal-[a-zA-Z0-9-]+\\.ap-southeast-2\\.elb\\.amazonaws\\.com$", self.dns_name))
      )
      error_message = "The Gateway must be an internal Sydney ALB in this account."
    }
  }
}

resource "aws_cloudfront_vpc_origin" "api" {
  count = var.enable_api_edge ? 1 : 0
  lifecycle {
    precondition {
      condition     = data.aws_lb.gateway[0].vpc_id == aws_vpc.govbiz.id
      error_message = "The Gateway must belong to the GovBiz VPC."
    }
  }
  vpc_origin_endpoint_config {
    name                   = "govbiz-api-edge-api"
    arn                    = data.aws_lb.gateway[0].arn
    http_port              = 80
    https_port             = 443
    origin_protocol_policy = "http-only"
    origin_ssl_protocols {
      items    = ["TLSv1.2"]
      quantity = 1
    }
  }
}

locals {
  viewers = merge(
    var.enable_api_edge ? { api = var.argo_allowed_ipv4 } : {},
    var.enable_langfuse_edge ? { langfuse = var.langfuse_allowed_ipv4 } : {}
  )
}

resource "aws_cloudfront_function" "viewer" {
  for_each = local.viewers
  name     = each.key == "api" ? "govbiz-api-edge-argo-access" : "govbiz-langfuse-edge-langfuse-access"
  runtime  = "cloudfront-js-2.0"
  comment  = "GovBiz ${each.key} viewer IP and trusted headers"
  publish  = true
  code     = templatefile("${path.module}/viewer/${each.key}.js.tftpl", { allowed_ipv4 = each.value })
}

resource "aws_cloudfront_distribution" "edge" {
  for_each        = local.viewers
  enabled         = true
  is_ipv6_enabled = each.key == "api"
  http_version    = "http2and3"
  price_class     = "PriceClass_All"
  comment         = "GovBiz ${each.key} via internal EKS ALB"
  viewer_certificate { cloudfront_default_certificate = true }
  restrictions {
    geo_restriction { restriction_type = "none" }
  }
  origin {
    origin_id           = each.key
    domain_name         = data.aws_lb.gateway[0].dns_name
    origin_path         = each.key == "api" ? "" : "/_langfuse"
    connection_attempts = 1
    connection_timeout  = 3
    vpc_origin_config {
      vpc_origin_id            = aws_cloudfront_vpc_origin.api[0].id
      origin_read_timeout      = 120
      origin_keepalive_timeout = 5
    }
    # Only presence is public. Never put the header value in the viewer code or outputs.
    dynamic "custom_header" {
      for_each = each.key == "langfuse" || nonsensitive(var.argo_origin_secret != "") ? [each.key] : []
      content {
        name  = each.key == "api" ? "x-govbiz-argo-origin" : "x-govbiz-langfuse-origin"
        value = each.key == "api" ? var.argo_origin_secret : var.langfuse_origin_secret
      }
    }
  }
  default_cache_behavior {
    target_origin_id       = each.key
    viewer_protocol_policy = "https-only"
    allowed_methods        = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods         = ["GET", "HEAD"]
    compress               = false
    # Managed CachingDisabled and AllViewerExceptHostHeader.
    cache_policy_id          = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad"
    origin_request_policy_id = "b689b0a8-53d0-40ab-baf2-68738e2966ac"
    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.viewer[each.key].arn
    }
  }
  dynamic "custom_error_response" {
    for_each = [400, 403, 404, 405, 414, 416, 500, 501, 502, 503, 504]
    content {
      error_code            = custom_error_response.value
      error_caching_min_ttl = 0
    }
  }
}
