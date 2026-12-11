terraform {
  required_version = ">= 1.9, < 2.0"
  required_providers {
    linode = {
      source  = "linode/linode"
      version = "= 3.8.0"
    }
  }
  backend "http" {}
}

provider "linode" {}

variable "target" {
  description = "Account-scoped deployment identity and fixed baseline resources."
  type = object({
    environment               = string
    account_euuid             = string
    region                    = string
    cluster_label             = string
    pool_label                = optional(string)
    additional_tags           = optional(list(string), [])
    existing_cluster_id       = optional(number)
    kubernetes_version        = string
    worker_type               = string
    control_plane_acl_enabled = optional(bool, true)
    api_ipv4_cidrs            = optional(list(string), [])
    worker_firewall_id        = optional(number)
    bucket                    = string
    bucket_region             = string
    s3_endpoint               = string
    existing_bucket           = bool
    retention_days            = optional(number)
  })
  validation {
    condition = can(regex("^[a-z0-9]([a-z0-9-]*[a-z0-9])?$", var.target.environment)) && (
      var.target.environment == "customer" || var.target.control_plane_acl_enabled
      ) && (var.target.existing_cluster_id != null || (
        var.target.control_plane_acl_enabled
        ? length(var.target.api_ipv4_cidrs) > 0 && alltrue([for c in var.target.api_ipv4_cidrs : can(cidrnetmask(c)) && !endswith(c, "/0")])
        : length(var.target.api_ipv4_cidrs) == 0
    ))
    error_message = "Use a lowercase environment label. Only the customer environment may disable the ACL. For a managed cluster supply restricted IPv4 CIDRs when enabled, or an empty list when disabled."
  }
  validation {
    condition     = var.target.retention_days == null ? true : (!var.target.existing_bucket && var.target.retention_days >= 1 && floor(var.target.retention_days) == var.target.retention_days)
    error_message = "Expiration takes positive whole days and only applies to a managed bucket."
  }
}

module "aggregator" {
  source = "./modules/linode-aggregator"
  target = var.target
}

output "cluster_id" { value = module.aggregator.cluster_id }
output "bucket" { value = module.aggregator.bucket }
