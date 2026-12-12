terraform {
  required_providers {
    linode = { source = "linode/linode", version = "3.8.0" }
  }
}

variable "target" {
  type = object({
    environment               = string
    region                    = string
    cluster_label             = string
    pool_label                = optional(string)
    additional_tags           = optional(list(string), [])
    existing_cluster_id       = optional(number)
    kubernetes_version        = string
    worker_type               = string
    worker_autoscaler         = optional(object({ min = number, max = number }))
    control_plane_acl_enabled = optional(bool, true)
    api_ipv4_cidrs            = optional(list(string), [])
    worker_firewall_id        = optional(number)
    bucket                    = string
    bucket_region             = string
    s3_endpoint               = string
    existing_bucket           = bool
    retention_days            = optional(number)
  })
}

locals {
  tags = distinct(concat(["ds2-aggregator", var.target.environment], var.target.additional_tags))
}

resource "linode_lke_cluster" "collector" {
  count       = var.target.existing_cluster_id == null ? 1 : 0
  label       = var.target.cluster_label
  region      = var.target.region
  k8s_version = var.target.kubernetes_version
  tags        = local.tags
  control_plane {
    acl {
      enabled = var.target.control_plane_acl_enabled
      addresses {
        ipv4 = var.target.api_ipv4_cidrs
      }
    }
  }
  pool {
    type        = var.target.worker_type
    count       = var.target.worker_autoscaler == null ? 2 : null
    label       = var.target.pool_label
    tags        = var.target.additional_tags
    firewall_id = var.target.worker_firewall_id
    dynamic "autoscaler" {
      for_each = var.target.worker_autoscaler == null ? [] : [var.target.worker_autoscaler]
      content {
        min = autoscaler.value.min
        max = autoscaler.value.max
      }
    }
  }
  lifecycle { prevent_destroy = true }
}

resource "linode_object_storage_bucket" "archive" {
  count       = var.target.existing_bucket ? 0 : 1
  label       = var.target.bucket
  region      = var.target.bucket_region
  s3_endpoint = var.target.s3_endpoint
  acl         = "private"
  dynamic "lifecycle_rule" {
    for_each = var.target.retention_days == null ? [] : [var.target.retention_days]
    content {
      id      = "expire-ds2"
      enabled = true
      prefix  = "ds2/"
      expiration { days = lifecycle_rule.value }
    }
  }
  lifecycle { prevent_destroy = true }
}

output "cluster_id" {
  value = var.target.existing_cluster_id != null ? tostring(var.target.existing_cluster_id) : linode_lke_cluster.collector[0].id
}
output "bucket" {
  value = var.target.existing_bucket ? var.target.bucket : linode_object_storage_bucket.archive[0].label
}
