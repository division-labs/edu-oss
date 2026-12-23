locals {
  active_pools = {
    for k, v in var.node_pools : k => v
    if v.count > 0
  }

  cis_controls = {
    luks_enabled            = var.enable_luks
    nftables_enabled        = var.enable_nftables
    auditd_enabled          = var.enable_auditd
    workspace_runtime_class = var.workspace_runtime_class
  }
}

resource "local_file" "cluster_topology_manifest" {
  filename        = "${path.module}/generated-topology.json"
  file_permission = "0600"
  content = jsonencode({
    domain        = var.domain
    topology_mode = var.topology_mode
    ingress_mode  = var.ingress_mode
    node_pools    = local.active_pools
    offices       = var.offices
    cis_controls  = local.cis_controls
  })
}
