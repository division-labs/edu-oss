#!/usr/bin/env python3
"""Cross-platform Apple Silicon Mac Mini Center Node helper (Colima + FileVault + pf Ollama lock)."""

from __future__ import annotations

import argparse
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

PF_ANCHOR_PATH = Path("/etc/pf.anchors/com.eduoss.ollama")
DEFAULT_DOCKER_BRIDGE_CIDRS: tuple[str, ...] = ("127.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")


def build_colima_start_command(
    *,
    cpu: int = 8,
    memory_gb: int = 24,
    disk_gb: int = 120,
    profile: str = "default",
) -> list[str]:
    """Build an explicit Colima startup command tuned for EduOSS Center Node workloads."""
    return [
        "colima",
        "start",
        "--profile",
        profile,
        "--cpu",
        str(max(4, cpu)),
        "--memory",
        str(max(12, memory_gb)),
        "--disk",
        str(max(60, disk_gb)),
        "--vm-type",
        "vz",
        "--vz-rosetta",
    ]


def render_pf_ollama_anchor(
    *,
    port: int = 11434,
    allowed_cidrs: tuple[str, ...] = DEFAULT_DOCKER_BRIDGE_CIDRS,
) -> str:
    """Render a macOS `pf` ruleset blocking external access to Ollama while allowing loopback & Docker bridges."""
    lines = [
        "# EduOSS Mac Mini Center Node pf anchor — restrict local Ollama inference port",
        f"block drop in proto tcp from any to any port {port}",
    ]
    for cidr in allowed_cidrs:
        lines.append(f"pass in quick proto tcp from {cidr} to any port {port} keep state")
    return "\n".join(lines) + "\n"


def check_filevault_enabled(cmd_runner: Any = None) -> tuple[bool, str]:
    """Verify macOS FileVault full-disk encryption status via `fdesetup status`."""
    if platform.system() != "Darwin" and cmd_runner is None:
        return False, "FileVault check applies to macOS hosts only."
    runner = cmd_runner or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, check=False))
    res = runner(["fdesetup", "status"])
    out = (res.stdout or res.stderr or "").strip()
    return ("filevault is on" in out.lower()), out


def main(argv: list[str] | None = None) -> int:
    """Prepare or inspect an Apple Silicon Mac Mini host for EduOSS Center Node testing."""
    parser = argparse.ArgumentParser(description="Configure Colima, verify FileVault, and lock Ollama :11434 via pf on macOS.")
    parser.add_argument("--cpu", type=int, default=8, help="Colima VM vCPU count (default: 8)")
    parser.add_argument("--memory", type=int, default=24, help="Colima VM RAM GiB (default: 24)")
    parser.add_argument("--disk", type=int, default=120, help="Colima VM disk GiB (default: 120)")
    parser.add_argument("--ollama-port", type=int, default=11434, help="Host Ollama port to restrict (default: 11434)")
    parser.add_argument("--dry-run", action="store_true", help="Print planned Colima command, FileVault status, and pf rules")
    args = parser.parse_args(argv)

    colima_cmd = build_colima_start_command(cpu=args.cpu, memory_gb=args.memory, disk_gb=args.disk)
    pf_rules = render_pf_ollama_anchor(port=args.ollama_port)
    fv_on, fv_msg = check_filevault_enabled()

    if args.dry_run:
        print(f"FileVault: enabled={fv_on} ({fv_msg})")
        print(f"Colima cmd: {' '.join(colima_cmd)}")
        print(f"pf anchor ({PF_ANCHOR_PATH}):\n{pf_rules}", end="")
        return 0

    if platform.system() != "Darwin":
        print("setup_mac_center_node.py is intended for macOS hosts (use Ansible CIS for Linux).", file=sys.stderr)
        return 1
    if not fv_on:
        print(f"WARNING: FileVault is not active ({fv_msg}). Enable FileVault before storing campus data.", file=sys.stderr)
    if shutil.which("colima"):
        subprocess.run(colima_cmd, check=True)
    else:
        print("Colima not found on PATH; install via `brew install colima`.", file=sys.stderr)
        return 1
    print(f"To enforce pf Ollama isolation on macOS, write the anchor to {PF_ANCHOR_PATH} and reload pfctl:")
    print(pf_rules, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
