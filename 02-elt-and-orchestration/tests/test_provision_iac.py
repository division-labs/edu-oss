"""Deterministic tests for enterprise IaC generation (OpenTofu, Ansible CIS, cloud-init-cis, Helm, Center Node)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.provision_schema import EduossProvisionConfig, load_provision_config, provision_to_env_overrides
from scripts.render_provision_iac import main as render_main
from scripts.render_provision_iac import render_all_iac
from scripts.setup_center_node import (
    build_colima_start_command,
    check_disk_encryption_status,
    render_ollama_firewall_rules,
    render_wslconfig,
)


def test_render_iac_pooled_cluster_4_pools_and_single_node_collapse(tmp_path: Path) -> None:
    campus_cfg = load_provision_config(REPO_ROOT / "deploy" / "provision.campus.example.json")
    assert campus_cfg.iac.topology_mode == "pooled_cluster"
    assert campus_cfg.iac.workspace_runtime_class == "kata"

    rendered = render_all_iac(campus_cfg)
    assert len(rendered) == 21

    tfvars = json.loads(rendered["deploy/iac/opentofu/terraform.tfvars.json"])
    assert tfvars["topology_mode"] == "pooled_cluster"
    assert set(tfvars["node_pools"].keys()) == {"core", "storage", "workspaces", "gpu"}
    assert tfvars["node_pools"]["core"]["count"] == 1
    assert tfvars["node_pools"]["storage"]["count"] == 1
    assert tfvars["node_pools"]["workspaces"]["count"] == 1
    assert tfvars["workspace_runtime_class"] == "kata"

    # Single-node topology collapses all services cleanly into 1 core node (no multi-VM bloat)
    single_cfg = EduossProvisionConfig.model_validate({"mode": "sandbox", "iac": {"topology_mode": "single_node"}})
    single_rendered = render_all_iac(single_cfg)
    single_vars = json.loads(single_rendered["deploy/iac/opentofu/terraform.tfvars.json"])
    assert set(single_vars["node_pools"].keys()) == {"core"}
    assert single_vars["node_pools"]["core"]["count"] == 1
    assert provision_to_env_overrides(single_cfg)["EDUOSS_TOPOLOGY_MODE"] == "single_node"


def test_rendered_ansible_cis_cloud_init_and_helm_security_contracts() -> None:
    campus_cfg = load_provision_config(REPO_ROOT / "deploy" / "provision.campus.example.json")
    rendered = render_all_iac(campus_cfg)

    # Ansible CIS hardening includes sysctl, LUKS check, nftables, auditd, and systemd-creds
    tasks = yaml.safe_load(rendered["deploy/iac/ansible-cis/roles/cis_hardening/tasks/main.yml"])
    task_names = " ".join(str(t.get("name", "")) for t in tasks)
    assert "sysctl" in task_names.lower()
    assert "luks2" in task_names.lower()
    assert "nftables" in task_names.lower()
    assert "auditd" in task_names.lower()
    assert "systemd-creds" in task_names.lower()
    assert "policy drop" in rendered["deploy/iac/ansible-cis/roles/cis_hardening/templates/nftables.conf.j2"]
    assert "-e 2" in rendered["deploy/iac/ansible-cis/roles/cis_hardening/templates/99-eduoss-audit.rules.j2"]

    # Cloud-init CIS is valid YAML with immutable audit & sysctl rules
    ci_cis = yaml.safe_load(rendered["deploy/cloud-init-cis.yaml"])
    assert "auditd" in ci_cis["packages"] and "nftables" in ci_cis["packages"]

    # Helm chart enforces Pod Security Standards (restricted), default-deny NetworkPolicy, ExternalSecrets v1, and Kata
    ns_txt = rendered["deploy/helm/eduoss/templates/namespace.yaml"]
    assert "pod-security.kubernetes.io/enforce: restricted" in ns_txt
    netpol_txt = rendered["deploy/helm/eduoss/templates/networkpolicies.yaml"]
    assert "default-deny-all" in netpol_txt and "allow-dns-egress" in netpol_txt
    ext_txt = rendered["deploy/helm/eduoss/templates/externalsecret.yaml"]
    assert "kind: ExternalSecret" in ext_txt
    assert "refreshPolicy: Periodic" in ext_txt
    workloads_txt = rendered["deploy/helm/eduoss/templates/workloads.yaml"]
    assert "readOnlyRootFilesystem: true" in workloads_txt
    assert "allowPrivilegeEscalation: false" in workloads_txt
    assert "automountServiceAccountToken: false" in workloads_txt
    assert "runtimeClassName:" in workloads_txt

    values = yaml.safe_load(rendered["deploy/helm/eduoss/values.yaml"])
    assert values["externalSecrets"]["apiVersion"] == "external-secrets.io/v1"
    assert values["workspaces"]["runtimeClassName"] == "kata"


def test_render_provision_iac_dry_run_and_check_cli(tmp_path: Path) -> None:
    # --check passes against committed defaults
    assert render_main(["--check"]) == 0

    # --dry-run does not write files to disk
    assert render_main(["--output-root", str(tmp_path), "--dry-run"]) == 0
    assert not (tmp_path / "deploy" / "cloud-init-cis.yaml").exists()

    # --check detects drift in tmp_path
    assert render_main(["--output-root", str(tmp_path)]) == 0
    assert render_main(["--output-root", str(tmp_path), "--check"]) == 0
    target = tmp_path / "deploy" / "cloud-init-cis.yaml"
    target.write_text("# drifted\n", encoding="utf-8")
    assert render_main(["--output-root", str(tmp_path), "--check"]) == 1


def test_setup_center_node_cross_platform_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    # macOS (Colima + FileVault + pf)
    cmd = build_colima_start_command(cpu=8, memory_gb=24, disk_gb=120)
    assert cmd[:3] == ["colima", "start", "--profile"] and "--vz-rosetta" in cmd
    pf = render_ollama_firewall_rules("darwin", port=11434)
    assert "block drop in proto tcp from any to any port 11434" in pf
    assert "pass in quick proto tcp from 172.16.0.0/12 to any port 11434" in pf
    assert "192.168.0.0/16" not in pf
    ok, msg = check_disk_encryption_status("darwin", cmd_runner=lambda _c: SimpleNamespace(stdout="FileVault is On.\n", stderr=""))
    assert ok is True and "On" in msg

    # macOS root/firewall-only guard never launches Colima under sudo
    from scripts import setup_center_node as scn

    colima_calls: list[list[str]] = []
    monkeypatch.setattr(scn, "check_disk_encryption_status", lambda *_a, **_kw: (True, "FileVault is On."))
    monkeypatch.setattr(scn, "is_running_as_root", lambda: True)
    monkeypatch.setattr(scn.subprocess, "run", lambda c, **_kw: colima_calls.append(c))
    assert scn.main(["--platform", "darwin"]) == 0
    assert colima_calls == []
    monkeypatch.setattr(scn, "is_running_as_root", lambda: False)
    assert scn.main(["--platform", "darwin", "--firewall-only"]) == 0
    assert colima_calls == []

    # Linux (LUKS + nftables)
    nft = render_ollama_firewall_rules("linux", port=11434)
    assert "nft" in nft and "tcp dport 11434 drop" in nft
    ok_luks, _ = check_disk_encryption_status("linux", cmd_runner=lambda _c: SimpleNamespace(stdout="disk\npart\ncrypt\n", stderr=""))
    assert ok_luks is True

    # Windows / WSL2 (.wslconfig + BitLocker + Defender Firewall)
    wsl = render_wslconfig(cpu=8, memory_gb=24)
    assert "processors=8" in wsl and "memory=24GB" in wsl
    win_fw = render_ollama_firewall_rules("windows", port=11434)
    assert "New-NetFirewallRule" in win_fw and "11434" in win_fw
    ok_bit, _ = check_disk_encryption_status("windows", cmd_runner=lambda _c: SimpleNamespace(stdout="Protection Status: Protection On\n", stderr=""))
    assert ok_bit is True
