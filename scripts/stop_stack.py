#!/usr/bin/env python3
"""Gracefully stop or tear down unified edu-oss Docker Compose stacks (prod and demo)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.runtime_env import ALL_PROD_PROFILES, cleanup_managed_user_workspaces, compose_cmd

PROD_PROFILES = ALL_PROD_PROFILES
COMPOSE_STACKS: tuple[tuple[str, tuple[str, ...], str | None], ...] = (
    ("deploy/docker-compose.prod.yml", PROD_PROFILES, None),
    ("deploy/docker-compose.prod.yml", PROD_PROFILES, "eduoss_demo"),
)


def stop_compose_stacks(action: str = "stop", remove_volumes: bool = False) -> None:
    """Run docker compose stop/down across unified edu-oss Compose stacks (prod and demo)."""
    cleanup_managed_user_workspaces(remove=(action == "down"))
    for rel_file, profiles, project_name in COMPOSE_STACKS:
        compose_path = REPO_ROOT / rel_file
        if not compose_path.exists():
            continue
        cmd = compose_cmd(REPO_ROOT, rel_file, profiles=profiles, project=project_name)
        cmd.append(action)
        if action == "down" and remove_volumes:
            cmd.append("-v")
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "stop"
    if mode == "stop":
        stop_compose_stacks(action="stop")
        print("Paused unified edu-oss Docker Compose stacks (volumes preserved).")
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
