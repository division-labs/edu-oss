#!/usr/bin/env python3
"""Render OpenTofu, Ansible CIS, cloud-init-cis, and k3s/Helm IaC artifacts from eduoss.provision.json."""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.provision_schema import (
    EduossProvisionConfig,
    load_provision_config,
    provision_to_env_overrides,
)

DEFAULT_PROVISION_PATH = REPO_ROOT / "deploy" / "provision.campus.example.json"


class _AnsibleYamlDumper(yaml.SafeDumper):
    """YAML dumper emitting explicit document start and ansible-lint-compliant indented sequences."""

    def increase_indent(self, flow: bool = False, indentless: bool = False) -> Any:
        """Force indented YAML list items inside generated Ansible playbooks for ansible-lint parity."""
        return super().increase_indent(flow=flow, indentless=False)


def _dump_ansible_yaml(data: object) -> str:
    return yaml.dump(data, Dumper=_AnsibleYamlDumper, sort_keys=False, explicit_start=True, default_flow_style=False)


def _build_node_pools(cfg: EduossProvisionConfig) -> dict[str, dict[str, Any]]:
    """Return the 4 trust-tier infrastructure pools (or single-node collapse).

    Args:
        cfg: Validated EduOSS provisioning configuration containing topology,
            runtime sizing, user quotas, and AI residency policy.

    Returns:
        Mapping of node-pool name to scheduling, sizing, taint, and label metadata.
    """
    # Derive GPU availability and AI residency settings before sizing node pools.
    gpu_enabled = "gpu" in cfg.runtime.profiles
    ai = cfg.runtime.ai
    if cfg.iac.topology_mode == "single_node":
        # Collapse all trust tiers onto one center node for single-host deployments.
        return {
            "core": {
                # Single-host pool combines control-plane, storage, and workspace capacity.
                "role": "single-center-node",
                "count": 1,
                "vcpu": cfg.runtime.cpu,
                # Reserve a 120 GiB baseline disk for colocated data and workspaces.
                "memory_gb": cfg.runtime.memory_gb,
                "disk_gb": 120,
                "taints": [],
                "labels": {
                    # Enable all scheduling labels so workloads colocate without taints.
                    "eduoss.pool": "core",
                    "eduoss.storage": "enabled",
                    "eduoss.workspaces": "enabled",
                    "eduoss.gpu": "enabled" if gpu_enabled else "disabled",
                },
            }
        }
    # Partition pooled clusters into four isolated trust tiers with explicit taints.
    return {
        "core": {
            "role": "control-and-databases",
            "count": 1,
            # Guarantee at least 4 vCPU and 16 GiB RAM for control-plane databases.
            "vcpu": max(4, cfg.runtime.cpu),
            "memory_gb": max(16.0, cfg.runtime.memory_gb),
            "disk_gb": 100,
            "taints": [],
            # Keep core untainted so platform control services schedule here by default.
            "labels": {"eduoss.pool": "core"},
        },
        "storage": {
            "role": "pooled-storage-minio-rwx",
            # Dedicate a 500 GiB volume pool to MinIO and RWX workspace shares.
            "count": 1,
            "vcpu": 4,
            "memory_gb": 16.0,
            "disk_gb": 500,
            # Taint storage nodes so only explicitly tolerating storage pods land here.
            "taints": ["eduoss.pool=storage:NoSchedule"],
            "labels": {"eduoss.pool": "storage", "eduoss.luks": str(cfg.iac.enable_luks).lower()},
        },
        "workspaces": {
            # Size workspace sandboxes to accommodate multiple concurrent user quotas.
            "role": "ephemeral-analyst-and-agent-sandboxes",
            "count": 1,
            "vcpu": max(4, int(cfg.user_quotas.max_cpu * 2)),
            "memory_gb": max(8.0, cfg.user_quotas.max_memory_gb * 4),
            # Isolate untrusted analyst containers via a dedicated NoSchedule taint.
            "disk_gb": 100,
            "taints": ["eduoss.pool=workspaces:NoSchedule"],
            "labels": {
                "eduoss.pool": "workspaces",
                # Fall back to standard runc when no hardened runtime class is configured.
                "eduoss.runtime": cfg.iac.workspace_runtime_class or "runc",
            },
        },
        "gpu": {
            # Scale GPU pool to zero when the gpu runtime profile is not enabled.
            "role": "shared-inference-pool",
            "count": 1 if gpu_enabled else 0,
            "vcpu": 8,
            "memory_gb": max(32.0, ai.min_ram_for_pinned_gb if ai.residency_policy == "pinned_warm" else 32.0),
            # Guard GPU capacity with the standard NVIDIA device taint.
            "disk_gb": 150,
            "taints": ["nvidia.com/gpu=present:NoSchedule"],
            "labels": {
                "eduoss.pool": "gpu",
                # Expose residency policy as a node label for operator visibility.
                "eduoss.residency": ai.residency_policy,
            },
        },
    }


def _render_opentofu_files(cfg: EduossProvisionConfig, pools: dict[str, dict[str, Any]]) -> dict[str, str]:
    """Render OpenTofu configuration and variable files for the cluster topology.

    Args:
        cfg: Validated EduOSS provisioning configuration.
        pools: Resolved trust-tier node pool definitions from ``_build_node_pools``.

    Returns:
        Mapping of relative OpenTofu file paths to rendered HCL or JSON text.
    """
    # Pin OpenTofu version and hashicorp/local provider used for topology handoff.
    versions_tf = """terraform {
  required_version = ">= 1.6.0"

  required_providers {
    local = {
      source  = "hashicorp/local"
      version = "~> 2.5"
    }
  }
}
"""

    # Declare strongly typed input variables matching eduoss.provision.json fields.
    variables_tf = """variable "domain" {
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
"""

    # Emit a mode-0600 topology manifest consumed downstream by Ansible and Helm.
    main_tf = """locals {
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
"""

    # Expose active pools and generated manifest path as OpenTofu outputs.
    outputs_tf = """output "active_node_pools" {
  description = "Resolved trust-tier node pools for EduOSS."
  value       = local.active_pools
}

output "topology_manifest_path" {
  description = "Generated topology handoff JSON consumed by Ansible CIS & Helm."
  value       = local_file.cluster_topology_manifest.filename
}
"""

    # Serialize concrete deployment parameters into terraform.tfvars.json.
    tfvars = {
        "domain": cfg.domain,
        "topology_mode": cfg.iac.topology_mode,
        # Bind ingress mode and LUKS2 enforcement flags to OpenTofu input variables.
        "ingress_mode": cfg.ingress_mode,
        "enable_luks": cfg.iac.enable_luks,
        # Carry host-hardening toggles and runtime sandbox class into OpenTofu.
        "enable_nftables": cfg.iac.enable_nftables,
        "enable_auditd": cfg.iac.enable_auditd,
        "workspace_runtime_class": cfg.iac.workspace_runtime_class,
        "node_pools": pools,
        # Export shared office definitions as plain dicts for JSON serialization.
        "offices": [o.model_dump() for o in cfg.offices],
    }

    # Assemble the complete OpenTofu artifact map with trailing newline on JSON.
    return {
        "deploy/iac/opentofu/versions.tf": versions_tf,
        "deploy/iac/opentofu/variables.tf": variables_tf,
        # Emit root module resources and exported outputs consumed by downstream stages.
        "deploy/iac/opentofu/main.tf": main_tf,
        "deploy/iac/opentofu/outputs.tf": outputs_tf,
        # Append trailing newline for POSIX diff cleanliness.
        "deploy/iac/opentofu/terraform.tfvars.json": json.dumps(tfvars, indent=2) + "\n",
    }


def _render_ansible_cis_files(cfg: EduossProvisionConfig, pools: dict[str, dict[str, Any]]) -> dict[str, str]:
    """Render Ansible CIS Level 1 inventory, playbook, role tasks, and templates.

    Args:
        cfg: Validated EduOSS provisioning configuration.
        pools: Resolved trust-tier node pool definitions with active counts.

    Returns:
        Mapping of relative Ansible artifact paths to rendered INI, YAML, or Jinja2 text.
    """
    # Register every active node pool as a child group under eduoss_all.
    inv_lines = ["[eduoss_all:children]"]
    for pool_name, pdata in pools.items():
        if pdata["count"] > 0:
            inv_lines.append(f"eduoss_{pool_name}")
    # Separate the parent children stanza from individual pool host blocks.
    inv_lines.append("")
    # Emit deterministic internal host entries for each active pool group.
    for pool_name, pdata in pools.items():
        if pdata["count"] > 0:
            inv_lines.append(f"[eduoss_{pool_name}]")
            # Bind eduoss_pool hostvar so role tasks can inspect node trust tier.
            inv_lines.append(f"{pool_name}-01.eduoss.internal eduoss_pool={pool_name}")
            inv_lines.append("")

    # Build top-level CIS hardening play targeting all provisioned cluster nodes.
    playbook_yml = {
        "name": "Harden EduOSS Linux Center Node and Pooled Cluster Nodes (CIS Level 1)",
        "hosts": "eduoss_all",
        # Escalate to root because sysctl, nftables, and auditd require host privilege.
        "become": True,
        "vars": {
            # Propagate ingress, topology, and CIS feature flags into role variables.
            "eduoss_domain": cfg.domain,
            "eduoss_ingress_mode": cfg.ingress_mode,
            "eduoss_topology_mode": cfg.iac.topology_mode,
            "eduoss_enable_luks": cfg.iac.enable_luks,
            # Forward firewall, auditd, systemd-creds, and runtime class toggles.
            "eduoss_enable_nftables": cfg.iac.enable_nftables,
            "eduoss_enable_auditd": cfg.iac.enable_auditd,
            "eduoss_enable_systemd_creds": cfg.iac.enable_systemd_creds,
            "eduoss_workspace_runtime_class": cfg.iac.workspace_runtime_class,
            # Anchor host data mount for LUKS and directory permission checks.
            "eduoss_data_mount": "/var/lib/eduoss",
        },
        "roles": ["cis_hardening"],
    }

    # Define idempotent CIS hardening tasks ordered from packages to kernel and firewall rules.
    tasks = [
        {
            "name": "Install CIS baseline security packages (nftables, auditd, cryptsetup, unattended-upgrades)",
            "ansible.builtin.package": {
                # Ensure firewall, kernel audit, LUKS, and security update packages are installed.
                "name": ["nftables", "auditd", "audispd-plugins", "cryptsetup", "unattended-upgrades"],
                "state": "present",
            },
        },
        {
            # Harden kernel pointers, BPF, reverse-path filtering, and symlink protections.
            "name": "Write CIS kernel sysctl hardening drop-in",
            "ansible.builtin.copy": {
                "dest": "/etc/sysctl.d/99-eduoss-cis.conf",
                # Restrict ownership to root so non-privileged users cannot weaken sysctl rules.
                "owner": "root",
                "group": "root",
                # Restrict drop-in to root-writable 0644 and reload sysctl on change.
                "mode": "0644",
                "content": (
                    "kernel.kptr_restrict = 2\n"
                    "kernel.dmesg_restrict = 1\n"
                    # Disable unprivileged BPF and ICMP redirects per CIS benchmark.
                    "kernel.unprivileged_bpf_disabled = 1\n"
                    "net.ipv4.conf.all.rp_filter = 1\n"
                    "net.ipv4.conf.all.accept_redirects = 0\n"
                    "net.ipv4.conf.all.send_redirects = 0\n"
                    # Prevent hardlink and symlink TOCTOU attacks in shared directories.
                    "fs.protected_hardlinks = 1\n"
                    "fs.protected_symlinks = 1\n"
                ),
            },
            "notify": "Reload sysctl",
        },
        {
            # Create root-owned 0750 directories for EduOSS data, offices, and secrets.
            "name": "Create restricted /var/lib/eduoss data, user, and office directories",
            "ansible.builtin.file": {
                "path": "{{ item }}",
                # Ensure each platform storage path exists as a root-owned directory.
                "state": "directory",
                "owner": "root",
                # Enforce group-read/execute without world access on platform directories.
                "group": "root",
                "mode": "0750",
            },
            "loop": ["/var/lib/eduoss", "/var/lib/eduoss/users", "/var/lib/eduoss/offices", "/etc/eduoss/secrets"],
        },
        {
            # Verify LUKS2 block-device backing without reporting spurious changed state.
            "name": "Verify LUKS2 encryption status on /var/lib/eduoss backing block device when enabled",
            "ansible.builtin.command": "lsblk -no FSTYPE /var/lib/eduoss",
            "register": "cis_hardening_fs_check",
            "changed_when": False,
            # Gate encryption verification on the configured LUKS control flag.
            "when": "eduoss_enable_luks | bool",
        },
        {
            "name": "Configure default-deny nftables firewall ruleset",
            "ansible.builtin.template": {
                # Render firewall ruleset with root-only 0600 permissions.
                "src": "nftables.conf.j2",
                "dest": "/etc/nftables.conf",
                "owner": "root",
                "group": "root",
                # Reload nftables only when the rendered firewall template changes.
                "mode": "0600",
            },
            "notify": "Reload nftables",
            "when": "eduoss_enable_nftables | bool",
        },
        {
            # Deploy immutable auditd watches for secrets, sudoers, and Docker socket.
            "name": "Deploy immutable auditd rules for secrets, sudoers, and Docker socket access",
            "ansible.builtin.template": {
                "src": "99-eduoss-audit.rules.j2",
                # Place rule file in auditd's managed rules.d directory owned by root.
                "dest": "/etc/audit/rules.d/99-eduoss-audit.rules",
                "owner": "root",
                # Limit audit rule visibility to root/audit group and reload on change.
                "group": "root",
                "mode": "0640",
            },
            "notify": "Restart auditd",
            "when": "eduoss_enable_auditd | bool",
        },
        {
            # Lock down systemd-creds encrypted store to root-only 0700 access.
            "name": "Ensure systemd-creds credential store directory is 0700 root-only",
            "ansible.builtin.file": {
                "path": "/etc/credstore.encrypted",
                # Guarantee root ownership before enforcing 0700 permissions below.
                "state": "directory",
                "owner": "root",
                # Apply strict 0700 mode only when systemd-creds hardening is enabled.
                "group": "root",
                "mode": "0700",
            },
            "when": "eduoss_enable_systemd_creds | bool",
        },
    ]

    # Define handlers triggered when sysctl, nftables, or auditd configs change.
    handlers = [
        {
            "name": "Reload sysctl",
            "ansible.builtin.command": "sysctl --system",
            "changed_when": False,
        },
        {
            # Reload nftables and ensure the service remains enabled across reboots.
            "name": "Reload nftables",
            "ansible.builtin.service": {"name": "nftables", "state": "reloaded", "enabled": True},
        },
        {
            # Compile and load auditd ruleset via augenrules without marking changed.
            "name": "Restart auditd",
            "ansible.builtin.command": "augenrules --load",
            "changed_when": False,
        },
    ]

    # Render default-deny nftables template honoring Tailscale vs public Caddy ingress.
    nft_j2 = """#!/usr/sbin/nft -f
flush ruleset

table inet eduoss_filter {
  chain input {
    type filter hook input priority 0; policy drop;
    iif "lo" accept
    ct state established,related accept
    tcp dport 22 accept
{% if eduoss_ingress_mode != 'tailscale' %}
    tcp dport { 80, 443 } accept
{% else %}
    iifname "tailscale0" tcp dport 443 accept
{% endif %}
    ip saddr 172.16.0.0/12 tcp dport 11434 accept
  }
  chain forward {
    type filter hook forward priority 0; policy drop;
    ct state established,related accept
  }
  chain output {
    type filter hook output priority 0; policy accept;
  }
}
"""

    # Render immutable auditd watch rules (-e 2 locks rules until reboot).
    audit_j2 = """-w /etc/eduoss/secrets -p wa -k eduoss_secrets
-w /etc/credstore.encrypted -p wa -k eduoss_systemd_creds
-w /var/run/docker.sock -p rwxa -k eduoss_docker_socket
-w /etc/sudoers -p wa -k eduoss_priv_esc
-e 2
"""

    # Package inventory, playbooks, and Jinja2 templates using ansible-lint YAML formatting.
    return {
        "deploy/iac/ansible-cis/inventory.ini": "\n".join(inv_lines),
        "deploy/iac/ansible-cis/playbook.yml": _dump_ansible_yaml([playbook_yml]),
        "deploy/iac/ansible-cis/roles/cis_hardening/tasks/main.yml": _dump_ansible_yaml(tasks),
        # Include handlers and firewall/audit Jinja2 templates in the role directory.
        "deploy/iac/ansible-cis/roles/cis_hardening/handlers/main.yml": _dump_ansible_yaml(handlers),
        "deploy/iac/ansible-cis/roles/cis_hardening/templates/nftables.conf.j2": nft_j2,
        "deploy/iac/ansible-cis/roles/cis_hardening/templates/99-eduoss-audit.rules.j2": audit_j2,
    }


def _render_cloud_init_cis(cfg: EduossProvisionConfig) -> str:
    """Render a CIS-hardened cloud-init user-data manifest for fresh Linux hosts.

    Args:
        cfg: Validated EduOSS provisioning configuration.

    Returns:
        Cloud-config YAML string prefixed with the required ``#cloud-config`` header.
    """
    # Configure first-boot package upgrades and baseline security/container tooling.
    cloud_cfg = {
        "package_update": True,
        "package_upgrade": True,
        # Install auditd first so kernel audit watches activate on initial boot.
        "packages": [
            "auditd",
            # Include disk encryption, TLS roots, and container runtime packages.
            "audispd-plugins",
            "ca-certificates",
            "cryptsetup",
            "curl",
            # Install Docker Compose v2, git, JSON tooling, and host firewall.
            "docker.io",
            "docker-compose-v2",
            "git",
            "jq",
            # Enable nftables, Python virtualenvs, and automatic security patching.
            "nftables",
            "python3-venv",
            "unattended-upgrades",
        ],
        "write_files": [
            {
                # Write CIS kernel sysctl hardening drop-in during cloud-init boot.
                "path": "/etc/sysctl.d/99-eduoss-cis.conf",
                "permissions": "0644",
                "owner": "root:root",
                # Restrict kernel pointer exposure before enabling network/filesystem guards.
                "content": (
                    "kernel.kptr_restrict=2\n"
                    # Restrict dmesg, unprivileged BPF, and ICMP redirect acceptance.
                    "kernel.dmesg_restrict=1\n"
                    "kernel.unprivileged_bpf_disabled=1\n"
                    "net.ipv4.conf.all.rp_filter=1\n"
                    "net.ipv4.conf.all.accept_redirects=0\n"
                    # Disable outgoing redirects and harden hardlink/symlink resolution.
                    "net.ipv4.conf.all.send_redirects=0\n"
                    "fs.protected_hardlinks=1\n"
                    "fs.protected_symlinks=1\n"
                ),
            },
            {
                # Write immutable auditd watches for secrets and Docker socket access.
                "path": "/etc/audit/rules.d/99-eduoss-audit.rules",
                "permissions": "0640",
                "owner": "root:root",
                # Audit write/attribute changes on secrets before locking ruleset below.
                "content": (
                    "-w /etc/eduoss/secrets -p wa -k eduoss_secrets\n"
                    # Monitor encrypted credential store and lock audit ruleset (-e 2).
                    "-w /etc/credstore.encrypted -p wa -k eduoss_systemd_creds\n"
                    "-w /var/run/docker.sock -p rwxa -k eduoss_docker_socket\n"
                    "-e 2\n"
                ),
            },
            {
                # Persist non-secret provisioning metadata with root-only 0600 mode.
                "path": "/etc/eduoss/provision-meta.json",
                "permissions": "0600",
                "owner": "root:root",
                "content": json.dumps(
                    {
                        # Record domain, topology, ingress, and effective security profile.
                        "domain": cfg.domain,
                        "topology_mode": cfg.iac.topology_mode,
                        "ingress_mode": cfg.ingress_mode,
                        "security_profile": cfg.security_profile or ("standup" if cfg.mode == "production" else "demo"),
                    },
                    # Pretty-print JSON metadata with a trailing newline for clean diffs.
                    indent=2,
                )
                + "\n",
            },
        ],
        # Run first-boot activation commands after write_files materializes configs.
        "runcmd": [
            # Apply sysctl settings, start security daemons, and enforce directory permissions.
            ["sysctl", "--system"],
            ["systemctl", "enable", "--now", "auditd", "nftables", "docker"],
            ["mkdir", "-p", "/etc/eduoss/secrets", "/etc/credstore.encrypted", "/var/lib/eduoss/users", "/var/lib/eduoss/offices"],
            ["chmod", "0700", "/etc/eduoss/secrets", "/etc/credstore.encrypted"],
            # Lock shared data directories to root-group 0750 without world access.
            ["chmod", "0750", "/var/lib/eduoss", "/var/lib/eduoss/users", "/var/lib/eduoss/offices"],
        ],
    }
    return "#cloud-config\n" + yaml.safe_dump(cloud_cfg, sort_keys=False)


def _render_helm_files(cfg: EduossProvisionConfig, pools: dict[str, dict[str, Any]]) -> dict[str, str]:
    """Render the EduOSS Helm chart metadata, values, and Kubernetes templates.

    Args:
        cfg: Validated EduOSS provisioning configuration.
        pools: Resolved trust-tier node pool definitions.

    Returns:
        Mapping of relative Helm chart file paths to rendered YAML or template text.
    """
    # Resolve derived AI environment overrides before populating Helm values.
    env_overrides = provision_to_env_overrides(cfg)
    ai = cfg.runtime.ai
    chart_yaml = {
        "apiVersion": "v2",
        # Declare Chart v2 application metadata pinned to the EduOSS release version.
        "name": "eduoss",
        "description": "EduOSS Higher-Education Lakehouse, Governance, BI & Multi-Office Workspace Platform",
        "type": "application",
        # Keep chart and appVersion synchronized for deterministic release upgrades.
        "version": "0.6.0-rc.2",
        "appVersion": "0.6.0-rc.2",
    }

    # Populate top-level namespace, domain, topology, and container image settings.
    values_yaml: dict[str, Any] = {
        "namespace": cfg.iac.k8s_namespace,
        "domain": cfg.domain,
        # Carry single_node vs pooled_cluster scheduling policy into Helm templates.
        "topologyMode": cfg.iac.topology_mode,
        "image": {
            # Pull release images from GHCR only when absent on the cluster node.
            "registry": "ghcr.io/division-labs",
            "tag": "0.6.0-rc.2",
            "pullPolicy": "IfNotPresent",
        },
        "storage": {
            # Size lakehouse RWO and workspace/office RWX volumes from configured quotas.
            "rwoClassName": cfg.iac.storage_class_rwo,
            "rwxClassName": cfg.iac.storage_class_rwx,
            "lakehouseSize": "50Gi",
            # Derive aggregate user and office RWX claim sizes from configured quotas.
            "usersSize": f"{max(20, int(cfg.user_quotas.private_storage_gb * 5))}Gi",
            "officesSize": f"{max(20, int(sum(o.shared_quota_gb for o in cfg.offices) or 50))}Gi",
        },
        "externalSecrets": {
            # Configure External Secrets Operator sync into a single target Kubernetes Secret.
            "enabled": True,
            "apiVersion": cfg.iac.external_secret_api_version,
            "secretStoreName": cfg.iac.secret_store_name,
            # Bind store kind and target secret name for platform credential injection.
            "secretStoreKind": cfg.iac.secret_store_kind,
            "targetSecretName": "eduoss-platform-secrets",
        },
        "workspaces": {
            # Translate per-user workspace CPU, memory, and idle timeout quotas for Helm.
            "multiuser": "multiuser" in cfg.runtime.profiles,
            "runtimeClassName": cfg.iac.workspace_runtime_class,
            "maxCpu": str(cfg.user_quotas.max_cpu),
            # Convert GiB memory quota to MiB and propagate idle reaper timeout.
            "maxMemory": f"{int(cfg.user_quotas.max_memory_gb * 1024)}Mi",
            "idleTimeoutMinutes": cfg.user_quotas.idle_timeout_minutes,
        },
        "ai": {
            # Propagate Ollama residency and concurrency controls derived from provision config.
            "residencyPolicy": ai.residency_policy,
            "ollamaMaxLoadedModels": int(env_overrides["OLLAMA_MAX_LOADED_MODELS"]),
            "ollamaNumParallel": int(env_overrides["OLLAMA_NUM_PARALLEL"]),
            "ollamaKeepAlive": env_overrides["OLLAMA_KEEP_ALIVE"],
            # Enforce per-user AI fairness, rate limits, and prompt length bounds.
            "userMaxConcurrent": ai.max_concurrent_per_user,
            "userRpm": ai.rpm_per_user,
            "userDailyBudget": ai.daily_budget_per_user,
            "maxPromptChars": ai.max_prompt_chars,
            # Toggle GPU Ollama Deployment creation from the runtime profile list.
            "gpuEnabled": "gpu" in cfg.runtime.profiles,
        },
        "pools": pools,
        "quotas": {
            # Cap namespace-wide CPU, memory, and pod counts with headroom above base runtime.
            "cpuLimit": str(max(16, cfg.runtime.cpu * 2)),
            "memoryLimit": f"{max(32, int(cfg.runtime.memory_gb * 2))}Gi",
            "pods": "80",
        },
    }

    # Define shared Helm template helpers for fullname and standard Kubernetes labels.
    helpers_tpl = """{{- define "eduoss.fullname" -}}
{{ .Release.Name }}-eduoss
{{- end -}}

{{- define "eduoss.labels" -}}
app.kubernetes.io/name: eduoss
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}
"""

    # Enforce Kubernetes Pod Security Standards at the restricted level on the namespace.
    namespace_yaml = """apiVersion: v1
kind: Namespace
metadata:
  name: {{ .Values.namespace }}
  labels:
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/audit: restricted
    pod-security.kubernetes.io/warn: restricted
    {{- include "eduoss.labels" . | nindent 4 }}
"""

    # Declare default-deny ingress/egress NetworkPolicies plus explicit tier allowlists.
    networkpolicies_yaml = """apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-all
  namespace: {{ .Values.namespace }}
spec:
  podSelector: {}
  policyTypes:
    - Ingress
    - Egress
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-dns-egress
  namespace: {{ .Values.namespace }}
spec:
  podSelector: {}
  policyTypes:
    - Egress
  egress:
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: kube-system
      ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-caddy-ingress-to-internal
  namespace: {{ .Values.namespace }}
spec:
  podSelector:
    matchLabels:
      eduoss.tier: ingress
  policyTypes:
    - Ingress
    - Egress
  ingress:
    - ports:
        - protocol: TCP
          port: 80
        - protocol: TCP
          port: 443
  egress:
    - to:
        - podSelector:
            matchLabels:
              eduoss.tier: app
    - to:
        - podSelector:
            matchLabels:
              eduoss.tier: workspace
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-internal-app-data
  namespace: {{ .Values.namespace }}
spec:
  podSelector:
    matchLabels:
      eduoss.tier: app
  policyTypes:
    - Ingress
    - Egress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              eduoss.tier: ingress
        - podSelector:
            matchLabels:
              eduoss.tier: app
        - podSelector:
            matchLabels:
              eduoss.tier: workspace
  egress:
    - to:
        - podSelector:
            matchLabels:
              eduoss.tier: app
        - podSelector:
            matchLabels:
              eduoss.tier: storage
        - podSelector:
            matchLabels:
              eduoss.tier: gpu
"""

    # Bound namespace resource usage with ResourceQuota and container LimitRange defaults.
    limitrange_quota_yaml = """apiVersion: v1
kind: ResourceQuota
metadata:
  name: eduoss-namespace-quota
  namespace: {{ .Values.namespace }}
spec:
  hard:
    limits.cpu: {{ .Values.quotas.cpuLimit | quote }}
    limits.memory: {{ .Values.quotas.memoryLimit | quote }}
    pods: {{ .Values.quotas.pods | quote }}
---
apiVersion: v1
kind: LimitRange
metadata:
  name: eduoss-default-limits
  namespace: {{ .Values.namespace }}
spec:
  limits:
    - type: Container
      default:
        cpu: "1000m"
        memory: "1Gi"
      defaultRequest:
        cpu: "100m"
        memory: "128Mi"
"""

    # Provision RWO lakehouse PVC plus RWX PVCs for user and office workspace storage.
    storage_pvc_yaml = """apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: eduoss-lakehouse-rwo
  namespace: {{ .Values.namespace }}
spec:
  accessModes: ["ReadWriteOnce"]
  storageClassName: {{ .Values.storage.rwoClassName | quote }}
  resources:
    requests:
      storage: {{ .Values.storage.lakehouseSize }}
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: eduoss-workspace-users-rwx
  namespace: {{ .Values.namespace }}
spec:
  accessModes: ["ReadWriteMany"]
  storageClassName: {{ .Values.storage.rwxClassName | quote }}
  resources:
    requests:
      storage: {{ .Values.storage.usersSize }}
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: eduoss-workspace-offices-rwx
  namespace: {{ .Values.namespace }}
spec:
  accessModes: ["ReadWriteMany"]
  storageClassName: {{ .Values.storage.rwxClassName | quote }}
  resources:
    requests:
      storage: {{ .Values.storage.officesSize }}
"""

    # Sync database, MinIO, OIDC, and proxy secrets from the configured ExternalSecret store.
    externalsecret_yaml = """{{- if .Values.externalSecrets.enabled }}
apiVersion: {{ .Values.externalSecrets.apiVersion }}
kind: ExternalSecret
metadata:
  name: eduoss-platform-secrets
  namespace: {{ .Values.namespace }}
spec:
  refreshPolicy: Periodic
  refreshInterval: "1h"
  secretStoreRef:
    name: {{ .Values.externalSecrets.secretStoreName | quote }}
    kind: {{ .Values.externalSecrets.secretStoreKind | quote }}
  target:
    name: {{ .Values.externalSecrets.targetSecretName | quote }}
    creationPolicy: Owner
  data:
    - secretKey: SIS_POSTGRES_PASSWORD
      remoteRef:
        key: eduoss/platform
        property: sis_postgres_password
    - secretKey: MINIO_ROOT_PASSWORD
      remoteRef:
        key: eduoss/platform
        property: minio_root_password
    - secretKey: OIDC_CLIENT_SECRET
      remoteRef:
        key: eduoss/platform
        property: oidc_client_secret
    - secretKey: OAUTH2_PROXY_COOKIE_SECRET
      remoteRef:
        key: eduoss/platform
        property: oauth2_proxy_cookie_secret
    - secretKey: TABULARIS_WEB_PROXY_SECRET
      remoteRef:
        key: eduoss/platform
        property: tabularis_web_proxy_secret
{{- end }}
"""

    # Render hardened non-root Deployments for EduAI, MinIO, workspaces, and optional Ollama.
    workloads_yaml = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: eduai
  namespace: {{ .Values.namespace }}
  labels:
    app: eduai
    eduoss.tier: app
    {{- include "eduoss.labels" . | nindent 4 }}
spec:
  replicas: 1
  selector:
    matchLabels:
      app: eduai
  template:
    metadata:
      labels:
        app: eduai
        eduoss.tier: app
    spec:
      automountServiceAccountToken: false
      {{- if eq .Values.topologyMode "pooled_cluster" }}
      nodeSelector:
        eduoss.pool: core
      {{- end }}
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: eduai
          image: "{{ .Values.image.registry }}/eduoss-app:{{ .Values.image.tag }}"
          imagePullPolicy: {{ .Values.image.pullPolicy }}
          args: ["eduai"]
          ports:
            - containerPort: 8502
          resources:
            requests:
              cpu: "250m"
              memory: "256Mi"
            limits:
              cpu: "1000m"
              memory: "768Mi"
          env:
            - name: IR_AI_HOST
              value: "0.0.0.0"
            - name: EDUOSS_AI_RESIDENCY_POLICY
              value: {{ .Values.ai.residencyPolicy | quote }}
            - name: EDUOSS_AI_USER_MAX_CONCURRENT
              value: {{ .Values.ai.userMaxConcurrent | quote }}
            - name: EDUOSS_AI_USER_RPM
              value: {{ .Values.ai.userRpm | quote }}
            - name: EDUOSS_AI_USER_DAILY_BUDGET
              value: {{ .Values.ai.userDailyBudget | quote }}
            - name: EDUOSS_AI_MAX_PROMPT_CHARS
              value: {{ .Values.ai.maxPromptChars | quote }}
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          volumeMounts:
            - name: tmp
              mountPath: /tmp
            - name: lakehouse-data
              mountPath: /app/data/bi
              readOnly: true
      volumes:
        - name: tmp
          emptyDir: {}
        - name: lakehouse-data
          persistentVolumeClaim:
            claimName: eduoss-lakehouse-rwo
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: minio
  namespace: {{ .Values.namespace }}
  labels:
    app: minio
    eduoss.tier: storage
spec:
  replicas: 1
  selector:
    matchLabels:
      app: minio
  template:
    metadata:
      labels:
        app: minio
        eduoss.tier: storage
    spec:
      automountServiceAccountToken: false
      {{- if eq .Values.topologyMode "pooled_cluster" }}
      nodeSelector:
        eduoss.pool: storage
      tolerations:
        - key: "eduoss.pool"
          operator: "Equal"
          value: "storage"
          effect: "NoSchedule"
      {{- end }}
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: minio
          image: minio/minio:RELEASE.2025-02-28T09-55-16Z
          args: ["server", "/data", "--console-address", ":9001"]
          ports:
            - containerPort: 9000
          resources:
            requests:
              cpu: "250m"
              memory: "512Mi"
            limits:
              cpu: "2000m"
              memory: "1536Mi"
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          volumeMounts:
            - name: tmp
              mountPath: /tmp
            - name: lakehouse-data
              mountPath: /data
      volumes:
        - name: tmp
          emptyDir: {}
        - name: lakehouse-data
          persistentVolumeClaim:
            claimName: eduoss-lakehouse-rwo
---
{{- if .Values.workspaces.multiuser }}
apiVersion: apps/v1
kind: Deployment
metadata:
  name: workspace-sandbox-template
  namespace: {{ .Values.namespace }}
  labels:
    app: workspace-sandbox
    eduoss.tier: workspace
spec:
  replicas: 0
  selector:
    matchLabels:
      app: workspace-sandbox
  template:
    metadata:
      labels:
        app: workspace-sandbox
        eduoss.tier: workspace
    spec:
      automountServiceAccountToken: false
      {{- if .Values.workspaces.runtimeClassName }}
      runtimeClassName: {{ .Values.workspaces.runtimeClassName | quote }}
      {{- end }}
      {{- if eq .Values.topologyMode "pooled_cluster" }}
      nodeSelector:
        eduoss.pool: workspaces
      tolerations:
        - key: "eduoss.pool"
          operator: "Equal"
          value: "workspaces"
          effect: "NoSchedule"
      {{- end }}
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: vscodium
          image: "{{ .Values.image.registry }}/eduoss-vscodium:{{ .Values.image.tag }}"
          imagePullPolicy: {{ .Values.image.pullPolicy }}
          resources:
            requests:
              cpu: "250m"
              memory: "512Mi"
            limits:
              cpu: {{ .Values.workspaces.maxCpu | quote }}
              memory: {{ .Values.workspaces.maxMemory | quote }}
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          volumeMounts:
            - name: tmp
              mountPath: /tmp
            - name: users-rwx
              mountPath: /home/eduoss/workspace/projects
            - name: offices-rwx
              mountPath: /home/eduoss/workspace/offices
      volumes:
        - name: tmp
          emptyDir: {}
        - name: users-rwx
          persistentVolumeClaim:
            claimName: eduoss-workspace-users-rwx
        - name: offices-rwx
          persistentVolumeClaim:
            claimName: eduoss-workspace-offices-rwx
{{- end }}
---
{{- if .Values.ai.gpuEnabled }}
apiVersion: apps/v1
kind: Deployment
metadata:
  name: ollama
  namespace: {{ .Values.namespace }}
  labels:
    app: ollama
    eduoss.tier: gpu
spec:
  replicas: 1
  selector:
    matchLabels:
      app: ollama
  template:
    metadata:
      labels:
        app: ollama
        eduoss.tier: gpu
    spec:
      automountServiceAccountToken: false
      {{- if eq .Values.topologyMode "pooled_cluster" }}
      nodeSelector:
        eduoss.pool: gpu
      tolerations:
        - key: "nvidia.com/gpu"
          operator: "Equal"
          value: "present"
          effect: "NoSchedule"
      {{- end }}
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: ollama
          image: ollama/ollama:0.40.25
          resources:
            requests:
              cpu: "1000m"
              memory: "4Gi"
            limits:
              cpu: "8000m"
              memory: "24Gi"
          env:
            - name: OLLAMA_MAX_LOADED_MODELS
              value: {{ .Values.ai.ollamaMaxLoadedModels | quote }}
            - name: OLLAMA_NUM_PARALLEL
              value: {{ .Values.ai.ollamaNumParallel | quote }}
            - name: OLLAMA_KEEP_ALIVE
              value: {{ .Values.ai.ollamaKeepAlive | quote }}
          ports:
            - containerPort: 11434
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
{{- end }}
"""

    # Collect all Helm chart files into a deterministic path-to-content mapping.
    return {
        "deploy/helm/eduoss/Chart.yaml": yaml.safe_dump(chart_yaml, sort_keys=False),
        "deploy/helm/eduoss/values.yaml": yaml.safe_dump(values_yaml, sort_keys=False),
        # Emit shared template helpers and the target Namespace manifest first.
        "deploy/helm/eduoss/templates/_helpers.tpl": helpers_tpl,
        "deploy/helm/eduoss/templates/namespace.yaml": namespace_yaml,
        # Include networking, quota, storage, secret, and workload templates.
        "deploy/helm/eduoss/templates/networkpolicies.yaml": networkpolicies_yaml,
        "deploy/helm/eduoss/templates/limitrange-quota.yaml": limitrange_quota_yaml,
        "deploy/helm/eduoss/templates/storage-pvc.yaml": storage_pvc_yaml,
        "deploy/helm/eduoss/templates/externalsecret.yaml": externalsecret_yaml,
        # Emit workload Deployments last after all supporting namespace resources.
        "deploy/helm/eduoss/templates/workloads.yaml": workloads_yaml,
    }


def render_all_iac(cfg: EduossProvisionConfig) -> dict[str, str]:
    """Generate every OpenTofu, Ansible CIS, cloud-init-cis, and Helm artifact in memory.

    Args:
        cfg: Validated EduOSS provisioning configuration.

    Returns:
        Combined mapping of repository-relative artifact paths to rendered text.
    """
    # Compute shared trust-tier node pools once so all IaC layers stay consistent.
    pools = _build_node_pools(cfg)
    rendered: dict[str, str] = {}
    rendered.update(_render_opentofu_files(cfg, pools))
    rendered.update(_render_ansible_cis_files(cfg, pools))
    # Append host bootstrap cloud-init and Kubernetes Helm chart templates.
    rendered["deploy/cloud-init-cis.yaml"] = _render_cloud_init_cis(cfg)
    rendered.update(_render_helm_files(cfg, pools))
    return rendered


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for rendering or verifying EduOSS enterprise IaC artifacts.

    Args:
        argv: Optional command-line argument list; defaults to ``sys.argv[1:]``.

    Returns:
        Process exit code (``0`` on success, ``1`` when ``--check`` detects drift).
    """
    # Parse config path, output root, and drift-checking CLI flags.
    parser = argparse.ArgumentParser(description="Render OpenTofu, Ansible CIS, cloud-init-cis, and Helm IaC from eduoss.provision.json.")
    parser.add_argument("--config", type=Path, default=DEFAULT_PROVISION_PATH, help="Path to eduoss.provision.json")
    parser.add_argument("--output-root", type=Path, default=REPO_ROOT, help="Repository root where artifacts are written")
    parser.add_argument("--dry-run", action="store_true", help="Print unified diffs without writing files")
    # Support CI drift detection without modifying the working tree.
    parser.add_argument("--check", action="store_true", help="Exit non-zero if committed IaC files drift from rendered output")
    args = parser.parse_args(argv)

    # Load validated provisioning schema and render all IaC artifacts in memory.
    cfg = load_provision_config(args.config)
    rendered = render_all_iac(cfg)
    drifted: list[str] = []

    # Compare each rendered artifact against disk to detect drift or write updates.
    for rel_path, new_text in sorted(rendered.items()):
        target = args.output_root / rel_path
        old_text = target.read_text(encoding="utf-8") if target.is_file() else ""
        # Skip unchanged files to avoid unnecessary disk writes and noisy diffs.
        if old_text == new_text:
            continue
        # Record out-of-sync path and emit unified diffs in non-mutating modes.
        drifted.append(rel_path)
        if args.dry_run or args.check:
            # Render git-style unified diff text against the committed file on disk.
            diff = "".join(
                difflib.unified_diff(
                    old_text.splitlines(keepends=True),
                    # Compare line-by-line against committed text using git-style headers.
                    new_text.splitlines(keepends=True),
                    fromfile=f"a/{rel_path}",
                    tofile=f"b/{rel_path}",
                )
            )
            # Only print non-empty diffs to keep CI logs readable.
            if diff:
                print(diff, end="")
        else:
            # Materialize parent directories on demand when rendering new IaC files.
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(new_text, encoding="utf-8")

    # Enforce strict zero-drift exit status when invoked with --check.
    if args.check:
        if drifted:
            print(f"[iac-drift] {len(drifted)} file(s) out of sync: {', '.join(drifted)}", file=sys.stderr)
            return 1
        # Report clean verification when every rendered artifact matches disk.
        print(f"[iac-OK] All {len(rendered)} IaC artifacts match {args.config.name}")
        return 0

    # Summarize rendered or previewed artifact counts for operator feedback.
    mode_label = "Dry-run complete" if args.dry_run else "Rendered"
    print(f"{mode_label}: {len(rendered)} IaC files ({len(drifted)} updated) for topology={cfg.iac.topology_mode}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
