#!/usr/bin/env python3
"""Gracefully stop local Dagster (:3000) and EduAI (:8502) process groups and Docker Compose stacks."""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.runtime_env import ALL_PROD_PROFILES

PID_FILES = (REPO_ROOT / "logs" / "dagster.pid", REPO_ROOT / "logs" / "eduai.pid")
PROD_PROFILES = ALL_PROD_PROFILES
COMPOSE_STACKS: tuple[tuple[str, tuple[str, ...], str | None], ...] = (
    ("deploy/docker-compose.prod.yml", PROD_PROFILES, None),
    ("deploy/docker-compose.prod.yml", PROD_PROFILES, "eduoss_demo"),
    ("05-service-delivery-and-pm/ticketing/docker-compose.itsm.yml", ("itsm",), None),
    ("04-bi-and-analytics/superset/docker-compose.superset.yml", ("bi",), None),
    ("03-data-governance/openmetadata/docker-compose.yml", ("governance",), None),
    ("01-oltp-olap-and-dba/docker-compose.yml", ("phase1",), None),
)


def _stop_windows_port_listeners(ports: tuple[int, ...]) -> None:
    """Terminate host listeners on Windows via ``netstat -ano`` + ``taskkill``.

    Args:
        ports: TCP port numbers whose listening processes should be terminated.
    """
    # Parse `netstat -ano` output for LISTENING TCP sockets matching `ports`.
    res = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, check=False)
    port_tokens = {f":{p}" for p in ports}
    pids: set[int] = set()
    for line in res.stdout.splitlines():
        # Match listening local socket suffixes and collect valid numeric PIDs.
        parts = line.split()
        if len(parts) >= 5 and parts[3].upper() == "LISTENING":
            local_addr = parts[1]
            # Extract PID column when socket address ends in a target port.
            if any(local_addr.endswith(tok) for tok in port_tokens) and parts[-1].isdigit():
                pids.add(int(parts[-1]))
    # Force-terminate each discovered listener tree on Windows.
    for pid in pids:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def stop_host_processes() -> None:
    """Stop Dagster and EduAI via PID files and port listeners across POSIX and Windows."""
    # Read and unlink tracked PID files for local Dagster (:3000) and EduAI (:8502).
    tracked_pids: list[int] = []
    for pid_path in PID_FILES:
        if pid_path.exists():
            # Parse numeric PID/PGID and remove stale `.pid` file.
            raw = pid_path.read_text(encoding="utf-8").strip()
            if raw.isdigit():
                tracked_pids.append(int(raw))
            pid_path.unlink(missing_ok=True)

    # Dispatch Windows taskkill tree termination + port sweep when running on NT.
    if os.name == "nt":
        for pid in tracked_pids:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        # Sweep ports 3000/8502 for any detached child listeners.
        _stop_windows_port_listeners((3000, 8502))
        return

    # Send SIGTERM to each tracked process group on POSIX hosts.
    killpg_fn = getattr(os, "killpg", None)
    sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)

    # Signal entire process group where `os.killpg` is available, else PID.
    for pgid in tracked_pids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            # Prefer process-group SIGTERM so child workers also shut down cleanly.
            if killpg_fn is not None:
                killpg_fn(pgid, signal.SIGTERM)
            else:
                os.kill(pgid, signal.SIGTERM)

    # Sweep any orphaned listeners still bound to ports 3000 or 8502 via `lsof`.
    if shutil.which("lsof"):
        for port in (3000, 8502):
            # Resolve PIDs listening on `port` via `lsof -ti`.
            res = subprocess.run(["lsof", "-ti", f":{port}"], capture_output=True, text=True, check=False)
            # Send graceful SIGTERM to every numeric PID bound to `port`.
            for pid_str in res.stdout.split():
                if pid_str.isdigit():
                    # Ignore already-exited or non-owned listener PIDs cleanly.
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.kill(int(pid_str), signal.SIGTERM)

    # Wait up to 5 seconds for graceful shutdown before escalating to SIGKILL.
    deadline = time.time() + 5.0
    while tracked_pids and time.time() < deadline:
        still_alive = False
        for pgid in tracked_pids:
            # Probe process group existence with signal 0.
            try:
                if killpg_fn is not None:
                    killpg_fn(pgid, 0)
                else:
                    os.kill(pgid, 0)
                # Keep polling while at least one tracked group remains alive.
                still_alive = True
            except (ProcessLookupError, PermissionError):
                pass
        # Exit wait loop early once all tracked process groups have terminated.
        if not still_alive:
            break
        time.sleep(0.25)

    # Force-kill any stubborn process groups still alive after 5s grace period.
    for pgid in tracked_pids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            # Escalate to SIGKILL on process group (or PID fallback).
            if killpg_fn is not None:
                killpg_fn(pgid, sigkill)
            else:
                os.kill(pgid, sigkill)


def stop_compose_stacks(action: str = "stop", remove_volumes: bool = False) -> None:
    """Run ``docker compose stop/down`` across all edu-oss Compose stacks (prod, demo, and phase profiles).

    Args:
        action: Docker Compose subcommand (``"stop"`` or ``"down"``).
        remove_volumes: When ``True`` with ``action="down"``, pass ``-v`` to wipe volumes.
    """
    # Iterate prod, demo, and phase-specific Compose files in reverse dependency order.
    for rel_file, profiles, project_name in COMPOSE_STACKS:
        compose_path = REPO_ROOT / rel_file
        if not compose_path.exists():
            continue
        # Assemble base `docker compose -f <file>` command.
        cmd = ["docker", "compose", "-f", str(compose_path)]
        # Preserve isolated project namespace (e.g. `eduoss_demo`) and activate all profiles.
        if project_name:
            cmd.extend(["-p", project_name])
        for profile in profiles:
            cmd.extend(["--profile", profile])
        # Append Compose subcommand (`stop` or `down`) and optional `-v`.
        cmd.append(action)
        # Append `-v` only when explicitly tearing down with volume reset.
        if action == "down" and remove_volumes:
            cmd.append("-v")
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def main() -> None:
    """Stop host processes and run Compose ``stop``, ``down``, or ``reset`` per CLI mode."""
    # Parse optional positional action (`stop`, `down`, or `reset`).
    mode = sys.argv[1] if len(sys.argv) > 1 else "stop"
    stop_host_processes()
    if mode == "stop":
        # Pause containers in place without removing named volumes.
        stop_compose_stacks(action="stop")
        print("Stopped host Dagster/EduAI processes and paused all Docker Compose stacks (volumes preserved).")
    elif mode == "down":
        # Remove containers and networks while preserving stateful database/MinIO volumes.
        stop_compose_stacks(action="down", remove_volumes=False)
        print("All edu-oss Compose containers and networks removed (named database/MinIO volumes preserved).")
    elif mode == "reset":
        # Destructive teardown wiping containers, networks, and named volumes.
        stop_compose_stacks(action="down", remove_volumes=True)
        print("All Compose volumes removed.")
    else:
        raise SystemExit(f"Unknown mode: {mode}")


if __name__ == "__main__":
    main()
