mock_provider "linode" {}

variables {
  target = {
    environment         = "validation"
    account_euuid       = "00000000-0000-4000-8000-000000000001"
    region              = "test"
    cluster_label       = "ds2-test"
    pool_label          = "ds2-test-workers"
    additional_tags     = ["example-tag"]
    existing_cluster_id = null
    kubernetes_version  = "1.32"
    worker_type         = "g6-standard-4"
    api_ipv4_cidrs      = ["192.0.2.1/32"]
    bucket              = "ds2-example"
    bucket_region       = "test"
    s3_endpoint         = "s3.example.invalid"
    existing_bucket     = false
    retention_days      = null
  }
}

run "new_fixed_resources" {
  command = plan
  module { source = "./modules/linode-aggregator" }
  assert {
    condition     = linode_lke_cluster.collector[0].pool[0].count == 2 && length(linode_lke_cluster.collector[0].pool[0].autoscaler) == 0
    error_message = "A new cluster requires two fixed workers."
  }
  assert {
    condition     = contains(linode_lke_cluster.collector[0].tags, "example-tag") && contains(linode_lke_cluster.collector[0].pool[0].tags, "example-tag") && linode_lke_cluster.collector[0].pool[0].label == "ds2-test-workers"
    error_message = "Optional naming and tags must reach the cluster and pool."
  }
  assert {
    condition     = linode_object_storage_bucket.archive[0].acl == "private" && length(linode_object_storage_bucket.archive[0].lifecycle_rule) == 0
    error_message = "A private baseline bucket must have no implicit expiration."
  }
}

run "existing_resources" {
  command = plan
  module { source = "./modules/linode-aggregator" }
  variables {
    target = merge(var.target, { existing_cluster_id = 1234, existing_bucket = true })
  }
  assert {
    condition     = length(linode_lke_cluster.collector) == 0 && length(linode_object_storage_bucket.archive) == 0 && output.cluster_id == "1234" && output.bucket == "ds2-example"
    error_message = "Existing infrastructure must be referenced without creation."
  }
}

run "new_integrated_worker_pool" {
  command = plan
  module { source = "./modules/linode-aggregator" }
  variables {
    target = merge(var.target, {
      environment       = "customer"
      worker_autoscaler = { min = 2, max = 8 }
    })
  }
  assert {
    condition = (
      linode_lke_cluster.collector[0].pool[0].autoscaler[0].min == 2 &&
      linode_lke_cluster.collector[0].pool[0].autoscaler[0].max == 8
    )
    error_message = "The integrated pool must pass the 2–8 worker bounds to the Linode resource."
  }
}

run "customer_can_disable_control_plane_acl" {
  command = plan
  module { source = "./modules/linode-aggregator" }
  variables {
    target = merge(var.target, {
      environment               = "customer"
      control_plane_acl_enabled = false
      api_ipv4_cidrs            = []
    })
  }
  assert {
    condition     = linode_lke_cluster.collector[0].control_plane[0].acl[0].enabled == false
    error_message = "The customer choice to disable the control plane ACL must reach the cluster."
  }
}

run "validation_keeps_the_control_plane_acl" {
  command = plan
  variables {
    target = merge(var.target, {
      control_plane_acl_enabled = false
      api_ipv4_cidrs            = []
    })
  }
  expect_failures = [var.target]
}
