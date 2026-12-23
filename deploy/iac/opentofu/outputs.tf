output "active_node_pools" {
  description = "Resolved trust-tier node pools for EduOSS."
  value       = local.active_pools
}

output "topology_manifest_path" {
  description = "Generated topology handoff JSON consumed by Ansible CIS & Helm."
  value       = local_file.cluster_topology_manifest.filename
}
