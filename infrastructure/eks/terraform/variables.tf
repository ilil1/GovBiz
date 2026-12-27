variable "account_id" {
  type     = string
  nullable = false
  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "Specify the 12-digit Sydney AWS account."
  }
}

variable "admin_cidr" {
  description = "One public IPv4 /32 for the administrator's EKS API access."
  type        = string
  nullable    = false
  validation {
    condition = (
      can(cidrnetmask(var.admin_cidr)) && endswith(var.admin_cidr, "/32") &&
      !can(regex("^(0\\.|10\\.|127\\.|169\\.254\\.|172\\.(1[6-9]|2[0-9]|3[01])\\.|192\\.168\\.|192\\.0\\.2\\.|198\\.51\\.100\\.|203\\.0\\.113\\.|(22[4-9]|2[3-5][0-9])\\.)", var.admin_cidr))
    )
    error_message = "Use a real public administrator IPv4 /32, not an example or private address."
  }
}

variable "github_connection_arn" {
  description = "Available CodeConnections connection approved for ilil1/GovBiz."
  type        = string
  nullable    = false
  validation {
    condition     = can(regex("^arn:aws:codeconnections:ap-southeast-2:${var.account_id}:connection/[a-f0-9-]+$", var.github_connection_arn))
    error_message = "The connection must belong to the Sydney deployment account."
  }
}

variable "github_actor_id" {
  type     = string
  nullable = false
  validation {
    condition     = can(regex("^[1-9][0-9]*$", var.github_actor_id))
    error_message = "Set the numeric GitHub ID of the trusted release operator."
  }
}

variable "enable_webhook" {
  type        = bool
  default     = false
  description = "Enable the restricted CodeBuild webhook only after the release preflight."
}

variable "enable_autoscaler" {
  type        = bool
  default     = false
  description = "Allow a second application node and prepare AWS access for the GitOps-managed Autoscaler."
}

variable "enable_api_edge" {
  type        = bool
  default     = false
  description = "Connect CloudFront after the internal api-gateway Ingress is ready."
}

variable "enable_langfuse_edge" {
  type    = bool
  default = false
  validation {
    condition     = !var.enable_langfuse_edge || var.enable_api_edge
    error_message = "Langfuse must reuse the existing API VPC origin."
  }
}

variable "argo_allowed_ipv4" {
  type     = string
  default  = ""
  nullable = false
  validation {
    condition     = var.argo_allowed_ipv4 == "" || try(cidrhost("${var.argo_allowed_ipv4}/32", 0) == var.argo_allowed_ipv4 && !strcontains(var.argo_allowed_ipv4, ":"), false)
    error_message = "Specify one IPv4 without a mask, or leave empty to deny access."
  }
}

variable "langfuse_allowed_ipv4" {
  type     = string
  default  = ""
  nullable = false
  validation {
    condition     = var.langfuse_allowed_ipv4 == "" || try(cidrhost("${var.langfuse_allowed_ipv4}/32", 0) == var.langfuse_allowed_ipv4 && !strcontains(var.langfuse_allowed_ipv4, ":"), false)
    error_message = "Specify one IPv4 without a mask, or leave empty to deny access."
  }
}

variable "argo_origin_secret" {
  type      = string
  default   = ""
  nullable  = false
  sensitive = true
  validation {
    condition     = can(regex("^[a-f0-9]{64}$", var.argo_origin_secret)) || (var.argo_origin_secret == "" && var.argo_allowed_ipv4 == "")
    error_message = "Argo access requires a separate 64-character lowercase hex secret."
  }
}

variable "langfuse_origin_secret" {
  type      = string
  default   = ""
  nullable  = false
  sensitive = true
  validation {
    condition = (
      (can(regex("^[a-f0-9]{64}$", var.langfuse_origin_secret)) && var.langfuse_origin_secret != var.argo_origin_secret)
      || (!var.enable_langfuse_edge && var.langfuse_origin_secret == "")
    )
    error_message = "Langfuse requires a separate 64-character lowercase hex secret."
  }
}
