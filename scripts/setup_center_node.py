#!/usr/bin/env python3
"""Cross-platform Center Node host preparation helper (Linux, macOS, and Windows/WSL2)."""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Literal

TargetPlatform = Literal["auto", "darwin", "linux", "windows"]
PF_ANCHOR_PATH = Path("/etc/pf.anchors/com.eduoss.ollama")
DEFAULT_DOCKER_BRIDGE_CIDRS: tuple[str, ...] = ("127.0.0.0/8", "172.16.0.0/12")


def detect_target_platform(requested: TargetPlatform = "auto") -> Literal["darwin", "linux", "windows"]:
    """Resolve the active or explicitly requested host platform.

    Args:
        requested: Explicit target OS override or ``"auto"`` to inspect the current host.

    Returns:
        Normalized platform identifier (``"darwin"``, ``"linux"``, or ``"windows"``).
    """
    # Honor explicit operator platform overrides before probing the running OS kernel.
    if requested != "auto":
        return requested
    sys_name = platform.system().lower()
    # Map macOS and Windows explicitly before falling back to Linux.
    if sys_name == "darwin":
        return "darwin"
    if sys_name == "windows":
        return "windows"
    # Treat all remaining POSIX/Linux kernels as the Linux Center Node target.
    return "linux"


def build_colima_start_command(
    *,
    cpu: int = 8,
    memory_gb: int = 24,
    disk_gb: int = 120,
    profile: str = "default",
) -> list[str]:
    """Build a Colima startup command tuned for macOS Center Node workloads.

    Args:
        cpu: Desired vCPU ceiling (floored at ``4`` cores).
        memory_gb: Desired RAM ceiling in GiB (floored at ``12`` GiB).
        disk_gb: Desired VM disk size in GiB (floored at ``60`` GiB).
        profile: Named Colima profile to start.

    Returns:
        Subprocess argument vector for launching Colima with Apple Virtualization and Rosetta.
    """
    # Enforce minimum resource floors and enable Apple Virtualization (vz) with Rosetta support.
    return [
        "colima",
        "start",
        # Target the requested Colima profile name to isolate Center Node VMs.
        "--profile",
        profile,
        # Floor vCPU and memory allocations so the full container stack boots reliably.
        "--cpu",
        str(max(4, cpu)),
        "--memory",
        str(max(12, memory_gb)),
        # Floor virtual disk allocation so container layers and lakehouse volumes fit safely.
        "--disk",
        str(max(60, disk_gb)),
        # Enable native Apple Virtualization (vz) with Rosetta for x86_64 container images.
        "--vm-type",
        "vz",
        "--vz-rosetta",
    ]


def render_ollama_firewall_rules(
    target_os: Literal["darwin", "linux", "windows"],
    *,
    port: int = 11434,
    allowed_cidrs: tuple[str, ...] = DEFAULT_DOCKER_BRIDGE_CIDRS,
) -> str:
    """Render OS-appropriate host firewall rules locking Ollama port access to loopback & container bridges.

    Args:
        target_os: Target host operating system (``"darwin"``, ``"linux"``, or ``"windows"``).
        port: Host TCP port where Ollama listens (default ``11434``).
        allowed_cidrs: Trusted loopback and local container bridge CIDR blocks.

    Returns:
        Rendered ``pf``, PowerShell ``New-NetFirewallRule``, or ``nftables`` firewall policy text.
    """
    # Generate macOS pf anchor rules blocking external traffic while quick-passing trusted CIDRs.
    if target_os == "darwin":
        lines = [
            f"# EduOSS macOS pf anchor ({PF_ANCHOR_PATH}) — restrict host Ollama inference port",
            f"block drop in proto tcp from any to any port {port}",
        ]
        # Append stateful quick-pass rules for loopback and Docker/Colima bridge subnets.
        for cidr in allowed_cidrs:
            lines.append(f"pass in quick proto tcp from {cidr} to any port {port} keep state")
        return "\n".join(lines) + "\n"

    # Generate Windows Defender Firewall PowerShell rules pairing allow-list and default-block.
    if target_os == "windows":
        cidrs_csv = ",".join(allowed_cidrs)
        return (
            "# EduOSS Windows Defender Firewall rules — restrict host Ollama inference port\n"
            # Allow only local bridge CIDRs and explicitly block all remaining inbound peers.
            f"New-NetFirewallRule -DisplayName 'EduOSS Allow Ollama Local Bridges' -Direction Inbound -Protocol TCP -LocalPort {port} -RemoteAddress {cidrs_csv} -Action Allow\n"
            f"New-NetFirewallRule -DisplayName 'EduOSS Block External Ollama' -Direction Inbound -Protocol TCP -LocalPort {port} -RemoteAddress Any -Action Block\n"
        )

    # Generate Linux nftables input chain accepting trusted CIDRs and dropping all other probes.
    cidr_set = ", ".join(allowed_cidrs)
    return (
        "#!/usr/sbin/nft -f\n"
        "table inet eduoss_ollama_guard {\n"
        "  chain input {\n"
        # Accept packets from allowed loopback/bridge CIDRs before dropping external port traffic.
        "    type filter hook input priority 0; policy accept;\n"
        f"    ip saddr {{ {cidr_set} }} tcp dport {port} accept\n"
        f"    tcp dport {port} drop\n"
        "  }\n"
        "}\n"
    )


def check_disk_encryption_status(
    target_os: Literal["darwin", "linux", "windows"],
    cmd_runner: Any = None,
) -> tuple[bool, str]:
    """Check host full-disk encryption status across macOS (FileVault), Linux (LUKS), or Windows (BitLocker).

    Args:
        target_os: Operating system whose native disk-encryption utility should be queried.
        cmd_runner: Optional subprocess runner callback for deterministic unit testing.

    Returns:
        Tuple ``(is_encrypted, diagnostic_message)`` reflecting host FDE compliance.
    """
    # Default to a non-raising subprocess wrapper when no test runner is injected.
    runner = cmd_runner or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, check=False))
    if target_os == "darwin":
        # Skip live macOS FileVault inspection when cross-rendering on another host OS.
        if platform.system() != "Darwin" and cmd_runner is None:
            return False, "FileVault check skipped (non-macOS host)."
        # Invoke macOS fdesetup to confirm FileVault full-disk encryption is active.
        res = runner(["fdesetup", "status"])
        out = (res.stdout or res.stderr or "").strip()
        return ("filevault is on" in out.lower()), out

    if target_os == "windows":
        # Skip live BitLocker inspection when cross-rendering on a non-Windows host.
        if platform.system() != "Windows" and cmd_runner is None:
            return False, "BitLocker check skipped (non-Windows host)."
        # Query BitLocker protection status on the primary C: system volume.
        res = runner(["manage-bde", "-status", "C:"])
        out = (res.stdout or res.stderr or "").strip()
        return ("protection on" in out.lower() or "fully encrypted" in out.lower()), out

    # Query Linux dm-crypt / LUKS block device types unless running on a non-Linux host.
    if platform.system() != "Linux" and cmd_runner is None:
        return False, "LUKS check skipped (non-Linux host)."
    # Inspect lsblk device types for at least one active dm-crypt encrypted volume.
    res = runner(["lsblk", "-no", "TYPE"])
    out = (res.stdout or res.stderr or "").strip()
    return ("crypt" in out.lower()), out or "no crypt volumes detected"


def render_wslconfig(*, cpu: int = 8, memory_gb: int = 24) -> str:
    """Render ``.wslconfig`` resource ceilings for Windows/WSL2 Docker Desktop Center Nodes.

    Args:
        cpu: Desired WSL2 processor ceiling (floored at ``4``).
        memory_gb: Desired WSL2 memory ceiling in GiB (floored at ``12``).

    Returns:
        INI-formatted ``.wslconfig`` content string with localhost forwarding enabled.
    """
    # Enforce minimum CPU/RAM floors and enable localhostForwarding for host-to-container access.
    return (
        "[wsl2]\n"
        f"processors={max(4, cpu)}\n"
        f"memory={max(12, memory_gb)}GB\n"
        "swap=4GB\n"
        "localhostForwarding=true\n"
    )


def is_running_as_root() -> bool:
    """Return True when executing with effective UID 0 on Unix hosts."""
    geteuid = getattr(os, "geteuid", None)
    return geteuid is not None and int(geteuid()) == 0


def is_colima_running(cmd_runner: Any = None) -> bool:
    """Return True when Colima reports a running VM."""
    runner = cmd_runner or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, check=False))
    res = runner(["colima", "status"])
    return int(getattr(res, "returncode", 1)) == 0


def main(argv: list[str] | None = None) -> int:
    """Prepare or inspect any target Center Node host (Linux, macOS, or Windows/WSL2).

    Args:
        argv: Optional CLI argument vector (defaults to ``sys.argv[1:]``).

    Returns:
        ``0`` on success or dry-run output, or ``1`` if required macOS Colima binary is missing.
    """
    # Parse platform target, VM sizing ceilings, Ollama port, and dry-run toggle.
    parser = argparse.ArgumentParser(description="Prepare any target Center Node host (Linux, macOS, Windows/WSL2).")
    parser.add_argument("--platform", choices=("auto", "darwin", "linux", "windows"), default="auto", help="Target host OS")
    parser.add_argument("--cpu", type=int, default=8, help="Container VM vCPU ceiling (Colima / WSL2)")
    parser.add_argument("--memory", type=int, default=24, help="Container VM RAM GiB (Colima / WSL2)")
    # Register disk ceiling, Ollama firewall port, firewall-only toggle, and dry-run flag.
    parser.add_argument("--disk", type=int, default=120, help="Colima VM disk GiB (macOS)")
    parser.add_argument("--ollama-port", type=int, default=11434, help="Host Ollama port to restrict (default: 11434)")
    # Allow emitting firewall rules without touching container VM lifecycle.
    parser.add_argument("--firewall-only", action="store_true", help="Emit firewall rules without starting container VMs")
    parser.add_argument("--dry-run", action="store_true", help="Print planned host configuration without mutating system")
    args = parser.parse_args(argv)

    # Resolve effective host OS, inspect full-disk encryption, and render firewall rules.
    target_os = detect_target_platform(args.platform)
    enc_ok, enc_msg = check_disk_encryption_status(target_os)
    fw_rules = render_ollama_firewall_rules(target_os, port=args.ollama_port)

    if args.dry_run:
        # Print planned OS runtime configuration and firewall policy without modifying the host.
        print(f"Target OS: {target_os}")
        print(f"Disk encryption: enabled={enc_ok} ({enc_msg})")
        # Render platform-specific container VM runtime preview for macOS, Windows, or Linux.
        if target_os == "darwin":
            print(f"Colima cmd: {' '.join(build_colima_start_command(cpu=args.cpu, memory_gb=args.memory, disk_gb=args.disk))}")
        elif target_os == "windows":
            # Render the Windows/WSL2 memory and CPU config preview.
            print(f"WSL2 .wslconfig:\n{render_wslconfig(cpu=args.cpu, memory_gb=args.memory)}", end="")
        else:
            print("Linux runtime: verify Docker Engine / k3s + Ansible CIS playbook (`deploy/iac/ansible-cis/playbook.yml`)")
        print(f"Ollama firewall policy:\n{fw_rules}", end="")
        return 0

    # Warn if host full-disk encryption cannot be verified before starting local runtimes.
    if not enc_ok:
        print(f"WARNING: Host disk encryption check failed/unverified ({enc_msg}).", file=sys.stderr)
    # Start Colima on macOS only when unprivileged, not already running, and `--firewall-only` is unset.
    if target_os == "darwin" and not args.firewall_only:
        if is_running_as_root():
            # Lima refuses root execution; warn cleanly instead of failing with an opaque limactl error.
            print(
                "Skipping `colima start` while running as root (Lima disallows root); "
                # Guide operators to start Colima unprivileged or pass `--firewall-only`.
                "start Colima as your normal user or pass --firewall-only.",
                file=sys.stderr,
            )
        elif not shutil.which("colima"):
            # Abort cleanly when macOS Colima CLI is not installed on PATH.
            print("Colima not found on PATH; install via `brew install colima`.", file=sys.stderr)
            return 1
        elif not is_colima_running():
            # Launch Colima VM only when it is not already up.
            subprocess.run(build_colima_start_command(cpu=args.cpu, memory_gb=args.memory, disk_gb=args.disk), check=True)
    # Emit rendered firewall rules for operator application and return success.
    print(fw_rules, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
