#!/usr/bin/env python3
"""Gracefully stop local Dagster (:3000) and EduAI (:8502) process groups and Docker Compose stacks."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PID_FILES = (REPO_ROOT / "logs" / "dagster.pid", REPO_ROOT / "logs" / "eduai.pid")
PROD_PROFILES = ("demo-auth", "admin", "ide", "gpu", "decider")
COMPOSE_STACKS: tuple[tuple[str, tuple[str, ...], str | None], ...] = (
    ("deploy/docker-compose.prod.yml", PROD_PROFILES, None),
    ("deploy/docker-compose.prod.yml", PROD_PROFILES, "eduoss_demo"),
    ("05-service-delivery-and-pm/ticketing/docker-compose.itsm.yml", ("itsm",), None),
    ("04-bi-and-analytics/superset/docker-compose.superset.yml", ("bi",), None),
    ("03-data-governance/openmetadata/docker-compose.yml", ("governance",), None),
    ("01-oltp-olap-and-dba/docker-compose.yml", ("phase1",), None),
)


def stop_host_processes() -> None:
    """Stop Dagster and EduAI via PID files (process group) and port listeners, escalating SIGTERM -> SIGKILL."""
    tracked_pgids: list[int] = []
    for pid_path in PID_FILES:
        if pid_path.exists():
            raw = pid_path.read_text(encoding="utf-8").strip()
            if raw.isdigit():
                tracked_pgids.append(int(raw))
            pid_path.unlink(missing_ok=True)

    for pgid in tracked_pgids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGTERM)

    for port in (3000, 8502):
        res = subprocess.run(["lsof", "-ti", f":{port}"], capture_output=True, text=True, check=False)
        for pid_str in res.stdout.split():
            if pid_str.isdigit():
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.kill(int(pid_str), signal.SIGTERM)

    deadline = time.time() + 5.0
    while tracked_pgids and time.time() < deadline:
        still_alive = False
        for pgid in tracked_pgids:
            try:
                os.killpg(pgid, 0)
                still_alive = True
            except (ProcessLookupError, PermissionError):
                pass
        if not still_alive:
            break
        time.sleep(0.25)

    for pgid in tracked_pgids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGKILL)


def stop_compose_stacks(action: str = "stop", remove_volumes: bool = False) -> None:
    """Run docker compose stop/down across all edu-oss Compose stacks (prod, demo, and phase profiles)."""
    for rel_file, profiles, project_name in COMPOSE_STACKS:
        compose_path = REPO_ROOT / rel_file
        if not compose_path.exists():
            continue
        cmd = ["docker", "compose", "-f", str(compose_path)]
        if project_name:
            cmd.extend(["-p", project_name])
        for profile in profiles:
            cmd.extend(["--profile", profile])
        cmd.append(action)
        if action == "down" and remove_volumes:
            cmd.append("-v")
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "stop"
    stop_host_processes()
    if mode == "stop":
        stop_compose_stacks(action="stop")
        print("Stopped host Dagster/EduAI processes and paused all Docker Compose stacks (volumes preserved).")
    elif mode == "down":
        stop_compose_stacks(action="down", remove_volumes=False)
        print("All edu-oss Compose containers and networks removed (named database/MinIO volumes preserved).")
    elif mode == "reset":
        stop_compose_stacks(action="down", remove_volumes=True)
        print("All Compose volumes removed.")
    else:
        raise SystemExit(f"Unknown mode: {mode}")


if __name__ == "__main__":
    main()
