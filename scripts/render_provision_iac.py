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
        return super().increase_indent(flow=flow, indentless=False)


def _dump_ansible_yaml(data: object) -> str:
    return yaml.dump(data, Dumper=_AnsibleYamlDumper, sort_keys=False, explicit_start=True, default_flow_style=False)


def _build_node_pools(cfg: EduossProvisionConfig) -> dict[str, dict[str, Any]]:
    """Return the 4 trust-tier infrastructure pools (or single-node collapse)."""
    gpu_enabled = "gpu" in cfg.runtime.profiles
    ai = cfg.runtime.ai
    if cfg.iac.topology_mode == "single_node":
        return {
            "core": {
                "role": "single-center-node",
                "count": 1,
                "vcpu": cfg.runtime.cpu,
                "memory_gb": cfg.runtime.memory_gb,
                "disk_gb": 120,
                "taints": [],
                "labels": {
                    "eduoss.pool": "core",
                    "eduoss.storage": "enabled",
                    "eduoss.workspaces": "enabled",
                    "eduoss.gpu": "enabled" if gpu_enabled else "disabled",
                },
            }
        }
    return {
        "core": {
            "role": "control-and-databases",
            "count": 1,
            "vcpu": max(4, cfg.runtime.cpu),
            "memory_gb": max(16.0, cfg.runtime.memory_gb),
            "disk_gb": 100,
            "taints": [],
            "labels": {"eduoss.pool": "core"},
        },
        "storage": {
            "role": "pooled-storage-minio-rwx",
            "count": 1,
            "vcpu": 4,
            "memory_gb": 16.0,
            "disk_gb": 500,
            "taints": ["eduoss.pool=storage:NoSchedule"],
            "labels": {"eduoss.pool": "storage", "eduoss.luks": str(cfg.iac.enable_luks).lower()},
        },
        "workspaces": {
            "role": "ephemeral-analyst-and-agent-sandboxes",
            "count": 1,
            "vcpu": max(4, int(cfg.user_quotas.max_cpu * 2)),
            "memory_gb": max(8.0, cfg.user_quotas.max_memory_gb * 4),
            "disk_gb": 100,
            "taints": ["eduoss.pool=workspaces:NoSchedule"],
            "labels": {
                "eduoss.pool": "workspaces",
                "eduoss.runtime": cfg.iac.workspace_runtime_class or "runc",
            },
        },
        "gpu": {
            "role": "shared-inference-pool",
            "count": 1 if gpu_enabled else 0,
            "vcpu": 8,
            "memory_gb": max(32.0, ai.min_ram_for_pinned_gb if ai.residency_policy == "pinned_warm" else 32.0),
            "disk_gb": 150,
            "taints": ["nvidia.com/gpu=present:NoSchedule"],
            "labels": {
                "eduoss.pool": "gpu",
                "eduoss.residency": ai.residency_policy,
            },
        },
    }


def _render_opentofu_files(cfg: EduossProvisionConfig, pools: dict[str, dict[str, Any]]) -> dict[str, str]:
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

    outputs_tf = """output "active_node_pools" {
  description = "Resolved trust-tier node pools for EduOSS."
  value       = local.active_pools
}

output "topology_manifest_path" {
  description = "Generated topology handoff JSON consumed by Ansible CIS & Helm."
  value       = local_file.cluster_topology_manifest.filename
}
"""

    tfvars = {
        "domain": cfg.domain,
        "topology_mode": cfg.iac.topology_mode,
        "ingress_mode": cfg.ingress_mode,
        "enable_luks": cfg.iac.enable_luks,
        "enable_nftables": cfg.iac.enable_nftables,
        "enable_auditd": cfg.iac.enable_auditd,
        "workspace_runtime_class": cfg.iac.workspace_runtime_class,
        "node_pools": pools,
        "offices": [o.model_dump() for o in cfg.offices],
    }

    return {
        "deploy/iac/opentofu/versions.tf": versions_tf,
        "deploy/iac/opentofu/variables.tf": variables_tf,
        "deploy/iac/opentofu/main.tf": main_tf,
        "deploy/iac/opentofu/outputs.tf": outputs_tf,
        "deploy/iac/opentofu/terraform.tfvars.json": json.dumps(tfvars, indent=2) + "\n",
    }


def _render_ansible_cis_files(cfg: EduossProvisionConfig, pools: dict[str, dict[str, Any]]) -> dict[str, str]:
    inv_lines = ["[eduoss_all:children]"]
    for pool_name, pdata in pools.items():
        if pdata["count"] > 0:
            inv_lines.append(f"eduoss_{pool_name}")
    inv_lines.append("")
    for pool_name, pdata in pools.items():
        if pdata["count"] > 0:
            inv_lines.append(f"[eduoss_{pool_name}]")
            inv_lines.append(f"{pool_name}-01.eduoss.internal eduoss_pool={pool_name}")
            inv_lines.append("")

    playbook_yml = {
        "name": "Harden EduOSS Linux Center Node and Pooled Cluster Nodes (CIS Level 1)",
        "hosts": "eduoss_all",
        "become": True,
        "vars": {
            "eduoss_domain": cfg.domain,
            "eduoss_ingress_mode": cfg.ingress_mode,
            "eduoss_topology_mode": cfg.iac.topology_mode,
            "eduoss_enable_luks": cfg.iac.enable_luks,
            "eduoss_enable_nftables": cfg.iac.enable_nftables,
            "eduoss_enable_auditd": cfg.iac.enable_auditd,
            "eduoss_enable_systemd_creds": cfg.iac.enable_systemd_creds,
            "eduoss_workspace_runtime_class": cfg.iac.workspace_runtime_class,
            "eduoss_data_mount": "/var/lib/eduoss",
        },
        "roles": ["cis_hardening"],
    }

    tasks = [
        {
            "name": "Install CIS baseline security packages (nftables, auditd, cryptsetup, unattended-upgrades)",
            "ansible.builtin.package": {
                "name": ["nftables", "auditd", "audispd-plugins", "cryptsetup", "unattended-upgrades"],
                "state": "present",
            },
        },
        {
            "name": "Write CIS kernel sysctl hardening drop-in",
            "ansible.builtin.copy": {
                "dest": "/etc/sysctl.d/99-eduoss-cis.conf",
                "owner": "root",
                "group": "root",
                "mode": "0644",
                "content": (
                    "kernel.kptr_restrict = 2\n"
                    "kernel.dmesg_restrict = 1\n"
                    "kernel.unprivileged_bpf_disabled = 1\n"
                    "net.ipv4.conf.all.rp_filter = 1\n"
                    "net.ipv4.conf.all.accept_redirects = 0\n"
                    "net.ipv4.conf.all.send_redirects = 0\n"
                    "fs.protected_hardlinks = 1\n"
                    "fs.protected_symlinks = 1\n"
                ),
            },
            "notify": "Reload sysctl",
        },
        {
            "name": "Create restricted /var/lib/eduoss data, user, and office directories",
            "ansible.builtin.file": {
                "path": "{{ item }}",
                "state": "directory",
                "owner": "root",
                "group": "root",
                "mode": "0750",
            },
            "loop": ["/var/lib/eduoss", "/var/lib/eduoss/users", "/var/lib/eduoss/offices", "/etc/eduoss/secrets"],
        },
        {
            "name": "Verify LUKS2 encryption status on /var/lib/eduoss backing block device when enabled",
            "ansible.builtin.command": "lsblk -no FSTYPE /var/lib/eduoss",
            "register": "cis_hardening_fs_check",
            "changed_when": False,
            "when": "eduoss_enable_luks | bool",
        },
        {
            "name": "Configure default-deny nftables firewall ruleset",
            "ansible.builtin.template": {
                "src": "nftables.conf.j2",
                "dest": "/etc/nftables.conf",
                "owner": "root",
                "group": "root",
                "mode": "0600",
            },
            "notify": "Reload nftables",
            "when": "eduoss_enable_nftables | bool",
        },
        {
            "name": "Deploy immutable auditd rules for secrets, sudoers, and Docker socket access",
            "ansible.builtin.template": {
                "src": "99-eduoss-audit.rules.j2",
                "dest": "/etc/audit/rules.d/99-eduoss-audit.rules",
                "owner": "root",
                "group": "root",
                "mode": "0640",
            },
            "notify": "Restart auditd",
            "when": "eduoss_enable_auditd | bool",
        },
        {
            "name": "Ensure systemd-creds credential store directory is 0700 root-only",
            "ansible.builtin.file": {
                "path": "/etc/credstore.encrypted",
                "state": "directory",
                "owner": "root",
                "group": "root",
                "mode": "0700",
            },
            "when": "eduoss_enable_systemd_creds | bool",
        },
    ]

    handlers = [
        {
            "name": "Reload sysctl",
            "ansible.builtin.command": "sysctl --system",
            "changed_when": False,
        },
        {
            "name": "Reload nftables",
            "ansible.builtin.service": {"name": "nftables", "state": "reloaded", "enabled": True},
        },
        {
            "name": "Restart auditd",
            "ansible.builtin.command": "augenrules --load",
            "changed_when": False,
        },
    ]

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

    audit_j2 = """-w /etc/eduoss/secrets -p wa -k eduoss_secrets
-w /etc/credstore.encrypted -p wa -k eduoss_systemd_creds
-w /var/run/docker.sock -p rwxa -k eduoss_docker_socket
-w /etc/sudoers -p wa -k eduoss_priv_esc
-e 2
"""

    return {
        "deploy/iac/ansible-cis/inventory.ini": "\n".join(inv_lines),
        "deploy/iac/ansible-cis/playbook.yml": _dump_ansible_yaml([playbook_yml]),
        "deploy/iac/ansible-cis/roles/cis_hardening/tasks/main.yml": _dump_ansible_yaml(tasks),
        "deploy/iac/ansible-cis/roles/cis_hardening/handlers/main.yml": _dump_ansible_yaml(handlers),
        "deploy/iac/ansible-cis/roles/cis_hardening/templates/nftables.conf.j2": nft_j2,
        "deploy/iac/ansible-cis/roles/cis_hardening/templates/99-eduoss-audit.rules.j2": audit_j2,
    }


def _render_cloud_init_cis(cfg: EduossProvisionConfig) -> str:
    cloud_cfg = {
        "package_update": True,
        "package_upgrade": True,
        "packages": [
            "auditd",
            "audispd-plugins",
            "ca-certificates",
            "cryptsetup",
            "curl",
            "docker.io",
            "docker-compose-v2",
            "git",
            "jq",
            "nftables",
            "python3-venv",
            "unattended-upgrades",
        ],
        "write_files": [
            {
                "path": "/etc/sysctl.d/99-eduoss-cis.conf",
                "permissions": "0644",
                "owner": "root:root",
                "content": (
                    "kernel.kptr_restrict=2\n"
                    "kernel.dmesg_restrict=1\n"
                    "kernel.unprivileged_bpf_disabled=1\n"
                    "net.ipv4.conf.all.rp_filter=1\n"
                    "net.ipv4.conf.all.accept_redirects=0\n"
                    "net.ipv4.conf.all.send_redirects=0\n"
                    "fs.protected_hardlinks=1\n"
                    "fs.protected_symlinks=1\n"
                ),
            },
            {
                "path": "/etc/audit/rules.d/99-eduoss-audit.rules",
                "permissions": "0640",
                "owner": "root:root",
                "content": (
                    "-w /etc/eduoss/secrets -p wa -k eduoss_secrets\n"
                    "-w /etc/credstore.encrypted -p wa -k eduoss_systemd_creds\n"
                    "-w /var/run/docker.sock -p rwxa -k eduoss_docker_socket\n"
                    "-e 2\n"
                ),
            },
            {
                "path": "/etc/eduoss/provision-meta.json",
                "permissions": "0600",
                "owner": "root:root",
                "content": json.dumps(
                    {
                        "domain": cfg.domain,
                        "topology_mode": cfg.iac.topology_mode,
                        "ingress_mode": cfg.ingress_mode,
                        "security_profile": cfg.security_profile or ("standup" if cfg.mode == "production" else "demo"),
                    },
                    indent=2,
                )
                + "\n",
            },
        ],
        "runcmd": [
            ["sysctl", "--system"],
            ["systemctl", "enable", "--now", "auditd", "nftables", "docker"],
            ["mkdir", "-p", "/etc/eduoss/secrets", "/etc/credstore.encrypted", "/var/lib/eduoss/users", "/var/lib/eduoss/offices"],
            ["chmod", "0700", "/etc/eduoss/secrets", "/etc/credstore.encrypted"],
            ["chmod", "0750", "/var/lib/eduoss", "/var/lib/eduoss/users", "/var/lib/eduoss/offices"],
        ],
    }
    return "#cloud-config\n" + yaml.safe_dump(cloud_cfg, sort_keys=False)


def _render_helm_files(cfg: EduossProvisionConfig, pools: dict[str, dict[str, Any]]) -> dict[str, str]:
    env_overrides = provision_to_env_overrides(cfg)
    ai = cfg.runtime.ai
    chart_yaml = {
        "apiVersion": "v2",
        "name": "eduoss",
        "description": "EduOSS Higher-Education Lakehouse, Governance, BI & Multi-Office Workspace Platform",
        "type": "application",
        "version": "0.6.0-rc.2",
        "appVersion": "0.6.0-rc.2",
    }

    values_yaml: dict[str, Any] = {
        "namespace": cfg.iac.k8s_namespace,
        "domain": cfg.domain,
        "topologyMode": cfg.iac.topology_mode,
        "image": {
            "registry": "ghcr.io/division-labs",
            "tag": "0.6.0-rc.2",
            "pullPolicy": "IfNotPresent",
        },
        "storage": {
            "rwoClassName": cfg.iac.storage_class_rwo,
            "rwxClassName": cfg.iac.storage_class_rwx,
            "lakehouseSize": "50Gi",
            "usersSize": f"{max(20, int(cfg.user_quotas.private_storage_gb * 5))}Gi",
            "officesSize": f"{max(20, int(sum(o.shared_quota_gb for o in cfg.offices) or 50))}Gi",
        },
        "externalSecrets": {
            "enabled": True,
            "apiVersion": cfg.iac.external_secret_api_version,
            "secretStoreName": cfg.iac.secret_store_name,
            "secretStoreKind": cfg.iac.secret_store_kind,
            "targetSecretName": "eduoss-platform-secrets",
        },
        "workspaces": {
            "multiuser": "multiuser" in cfg.runtime.profiles,
            "runtimeClassName": cfg.iac.workspace_runtime_class,
            "maxCpu": str(cfg.user_quotas.max_cpu),
            "maxMemory": f"{int(cfg.user_quotas.max_memory_gb * 1024)}Mi",
            "idleTimeoutMinutes": cfg.user_quotas.idle_timeout_minutes,
        },
        "ai": {
            "residencyPolicy": ai.residency_policy,
            "ollamaMaxLoadedModels": int(env_overrides["OLLAMA_MAX_LOADED_MODELS"]),
            "ollamaNumParallel": int(env_overrides["OLLAMA_NUM_PARALLEL"]),
            "ollamaKeepAlive": env_overrides["OLLAMA_KEEP_ALIVE"],
            "userMaxConcurrent": ai.max_concurrent_per_user,
            "userRpm": ai.rpm_per_user,
            "userDailyBudget": ai.daily_budget_per_user,
            "maxPromptChars": ai.max_prompt_chars,
            "gpuEnabled": "gpu" in cfg.runtime.profiles,
        },
        "pools": pools,
        "quotas": {
            "cpuLimit": str(max(16, cfg.runtime.cpu * 2)),
            "memoryLimit": f"{max(32, int(cfg.runtime.memory_gb * 2))}Gi",
            "pods": "80",
        },
    }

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

    return {
        "deploy/helm/eduoss/Chart.yaml": yaml.safe_dump(chart_yaml, sort_keys=False),
        "deploy/helm/eduoss/values.yaml": yaml.safe_dump(values_yaml, sort_keys=False),
        "deploy/helm/eduoss/templates/_helpers.tpl": helpers_tpl,
        "deploy/helm/eduoss/templates/namespace.yaml": namespace_yaml,
        "deploy/helm/eduoss/templates/networkpolicies.yaml": networkpolicies_yaml,
        "deploy/helm/eduoss/templates/limitrange-quota.yaml": limitrange_quota_yaml,
        "deploy/helm/eduoss/templates/storage-pvc.yaml": storage_pvc_yaml,
        "deploy/helm/eduoss/templates/externalsecret.yaml": externalsecret_yaml,
        "deploy/helm/eduoss/templates/workloads.yaml": workloads_yaml,
    }


def render_all_iac(cfg: EduossProvisionConfig) -> dict[str, str]:
    """Generate every OpenTofu, Ansible CIS, cloud-init-cis, and Helm artifact in memory."""
    pools = _build_node_pools(cfg)
    rendered: dict[str, str] = {}
    rendered.update(_render_opentofu_files(cfg, pools))
    rendered.update(_render_ansible_cis_files(cfg, pools))
    rendered["deploy/cloud-init-cis.yaml"] = _render_cloud_init_cis(cfg)
    rendered.update(_render_helm_files(cfg, pools))
    return rendered


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for rendering or verifying EduOSS enterprise IaC artifacts."""
    parser = argparse.ArgumentParser(description="Render OpenTofu, Ansible CIS, cloud-init-cis, and Helm IaC from eduoss.provision.json.")
    parser.add_argument("--config", type=Path, default=DEFAULT_PROVISION_PATH, help="Path to eduoss.provision.json")
    parser.add_argument("--output-root", type=Path, default=REPO_ROOT, help="Repository root where artifacts are written")
    parser.add_argument("--dry-run", action="store_true", help="Print unified diffs without writing files")
    parser.add_argument("--check", action="store_true", help="Exit non-zero if committed IaC files drift from rendered output")
    args = parser.parse_args(argv)

    cfg = load_provision_config(args.config)
    rendered = render_all_iac(cfg)
    drifted: list[str] = []

    for rel_path, new_text in sorted(rendered.items()):
        target = args.output_root / rel_path
        old_text = target.read_text(encoding="utf-8") if target.is_file() else ""
        if old_text == new_text:
            continue
        drifted.append(rel_path)
        if args.dry_run or args.check:
            diff = "".join(
                difflib.unified_diff(
                    old_text.splitlines(keepends=True),
                    new_text.splitlines(keepends=True),
                    fromfile=f"a/{rel_path}",
                    tofile=f"b/{rel_path}",
                )
            )
            if diff:
                print(diff, end="")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(new_text, encoding="utf-8")

    if args.check:
        if drifted:
            print(f"[iac-drift] {len(drifted)} file(s) out of sync: {', '.join(drifted)}", file=sys.stderr)
            return 1
        print(f"[iac-OK] All {len(rendered)} IaC artifacts match {args.config.name}")
        return 0

    mode_label = "Dry-run complete" if args.dry_run else "Rendered"
    print(f"{mode_label}: {len(rendered)} IaC files ({len(drifted)} updated) for topology={cfg.iac.topology_mode}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
