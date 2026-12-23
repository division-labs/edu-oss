variable "domain" {
  type        = string
  description = "Primary HTTPS domain for the EduOSS portal."
}

variable "topology_mode" {
  type        = string
  description = "Deployment topology: single_node or pooled_cluster."
  validation {
    condition     = contains(["single_node", "pooled_cluster"], var.topology_mode)
    error_message = "topology_mode must be single_node or pooled_cluster."
  }
}

variable "ingress_mode" {
  type        = string
  description = "Edge ingress mode: caddy_internal, caddy_acme, or tailscale."
}

variable "enable_luks" {
  type        = bool
  default     = true
  description = "Require LUKS2 volume encryption on Linux data disks."
}

variable "enable_nftables" {
  type        = bool
  default     = true
  description = "Enforce default-deny nftables firewall rules."
}

variable "enable_auditd" {
  type        = bool
  default     = true
  description = "Enable immutable auditd kernel logging."
}

variable "workspace_runtime_class" {
  type        = string
  default     = ""
  description = "Optional Kubernetes RuntimeClassName for workspace sandboxes (kata, gvisor, or empty)."
}

variable "node_pools" {
  type = map(object({
    role      = string
    count     = number
    vcpu      = number
    memory_gb = number
    disk_gb   = number
    taints    = list(string)
    labels    = map(string)
  }))
  description = "Trust-tier node pool topology derived from eduoss.provision.json."
}

variable "offices" {
  type = list(object({
    office_id       = string
    display_name    = string
    oidc_groups     = list(string)
    shared_quota_gb = number
    minio_prefix    = string
    pgbouncer_role  = string
  }))
  default     = []
  description = "Authorized shared office workspaces."
}
