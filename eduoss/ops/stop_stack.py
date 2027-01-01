#!/usr/bin/env python3
"""Gracefully stop or tear down unified edu-oss Docker Compose stacks (prod and demo)."""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

from eduoss.core.env import ALL_PROD_PROFILES, cleanup_managed_user_workspaces, compose_cmd

PROD_PROFILES = ALL_PROD_PROFILES
COMPOSE_STACKS: tuple[tuple[str, tuple[str, ...], str | None], ...] = (
    ("deploy/docker-compose.prod.yml", PROD_PROFILES, None),
    ("deploy/docker-compose.prod.yml", PROD_PROFILES, "eduoss_demo"),
)


def stop_compose_stacks(action: str = "stop", remove_volumes: bool = False) -> None:
    """Run docker compose stop/down across unified edu-oss Compose stacks (prod and demo).

    Args:
        action: Docker Compose lifecycle subcommand (``"stop"`` or ``"down"``).
        remove_volumes: When ``True`` with ``action="down"``, pass ``-v`` to remove named volumes.
    """
    # Clean up dynamically spawned per-user Jupyter/workspace containers before tearing down stacks.
    cleanup_managed_user_workspaces(remove=(action == "down"))
    for rel_file, profiles, project_name in COMPOSE_STACKS:
        # Skip optional phase or demo Compose manifests that are not present in this checkout.
        compose_path = REPO_ROOT / rel_file
        if not compose_path.exists():
            continue
        # Build the compose command with matching profiles and project name for clean teardown.
        cmd = compose_cmd(REPO_ROOT, rel_file, profiles=profiles, project=project_name)
        cmd.append(action)
        if action == "down" and remove_volumes:
            # Append volume removal flag only during destructive reset runs.
            cmd.append("-v")
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def main(argv: list[str] | None = None) -> None:
    """Stop host processes and run Compose ``stop``, ``down``, or ``reset`` per CLI mode.

    Args:
        argv: Optional CLI argument list overriding ``sys.argv[1:]``.
    """
    # Parse optional lifecycle mode (stop, down, or reset).
    parser = argparse.ArgumentParser(description="Gracefully stop or tear down unified edu-oss Docker Compose stacks.")
    parser.add_argument("mode", nargs="?", default="stop", choices=("stop", "down", "reset"))
    # Dispatch validated lifecycle action (stop, down, or reset).
    args = parser.parse_args(argv)
    mode = args.mode
    if mode == "stop":
        # Pause containers in place without removing named volumes.
        stop_compose_stacks(action="stop")
        print("Paused unified edu-oss Docker Compose stacks (volumes preserved).")
    elif mode == "down":
        # Remove containers and networks while preserving stateful database/MinIO volumes.
        stop_compose_stacks(action="down", remove_volumes=False)
        print("All edu-oss Compose containers and networks removed (named database/MinIO volumes preserved).")
    elif mode == "reset":
        # Destructive teardown wiping containers, networks, and named volumes.
        stop_compose_stacks(action="down", remove_volumes=True)
        print("All Compose volumes removed.")


if __name__ == "__main__":
    main()
