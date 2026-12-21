"""Pure-stdlib shared environment loading, venv resolution, and Docker container helpers."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.console_ui import StepProgress

ALL_PROD_PROFILES: tuple[str, ...] = (
    "demo-auth",
    "idp-mfa",
    "mail-demo",
    "admin",
    "ide",
    "ml",
    "gpu",
    "decider",
)


def resolve_duckdb_path(
    repo_root: Path,
    default_rel: str = "data/university_lakehouse.duckdb",
    env_var: str = "DUCKDB_PATH",
) -> Path:
    """Resolve DUCKDB_PATH relative to `repo_root` when not already absolute."""
    raw = os.getenv(env_var, "").strip() or default_rel
    p = Path(raw)
    return p if p.is_absolute() else (repo_root / p).resolve()


def parse_env_file(env_path: Path) -> dict[str, str]:
    """Parse a `.env` file using pure stdlib without requiring `python-dotenv`."""
    if not env_path.is_file():
        return {}
    parsed: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, val = stripped.split("=", 1)
        cleaned_key = key.strip()
        if cleaned_key:
            parsed[cleaned_key] = val.strip().strip('"').strip("'")
    return parsed


def load_env_defaults(env_path: Path) -> None:
    r"""Load `.env` via python-dotenv when installed, falling back to pure-stdlib parsing."""
    if not env_path.is_file():
        return
    try:
        from dotenv import load_dotenv
    except ImportError:
        for key, val in parse_env_file(env_path).items():
            os.environ.setdefault(key, val)
        return
    load_dotenv(env_path)


def venv_bin_dir(repo_root: Path) -> Path:
    r"""Return `.venv/Scripts` on Windows or `.venv/bin` on POSIX."""
    return repo_root / ".venv" / ("Scripts" if os.name == "nt" else "bin")


def venv_executable(name: str, repo_root: Path) -> Path:
    r"""Resolve an executable inside `.venv`, appending `.exe` on Windows when needed."""
    bin_dir = venv_bin_dir(repo_root)
    if os.name == "nt" and not name.lower().endswith(".exe"):
        exe = bin_dir / f"{name}.exe"
        if exe.is_file():
            return exe
    return bin_dir / name


def container_logs_tail(container: str, lines: int = 25) -> str:
    r"""Return the trailing log lines from a Docker container for error diagnostics."""
    res = subprocess.run(
        ["docker", "logs", "--tail", str(lines), container],
        capture_output=True,
        text=True,
        check=False,
    )
    out = (res.stdout + "\n" + res.stderr).strip()
    return f"\n--- {container} last {lines} log lines ---\n{out}" if out else ""


def wait_for_container_healthy(container: str, timeout_s: int = 180) -> None:
    """Poll `docker inspect` until a container reports `healthy` or `running`."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        res = subprocess.run(
            [
                "docker",
                "inspect",
                "--format",
                "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}",
                container,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        state = res.stdout.strip().lower()
        if state in {"healthy", "running"}:
            return
        if state in {"exited", "dead"}:
            raise RuntimeError(f"Container {container} stopped unexpectedly (state={state}).{container_logs_tail(container)}")
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for container {container} to become healthy.{container_logs_tail(container)}")


def wait_for_exited_zero(container: str, timeout_s: int = 420) -> None:
    """Poll an init container until it exits with status code 0."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        res = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Status}}:{{.State.ExitCode}}", container],
            capture_output=True,
            text=True,
            check=False,
        )
        raw = res.stdout.strip().lower()
        if raw == "exited:0":
            return
        if raw.startswith("exited:"):
            raise RuntimeError(f"Init container {container} failed ({raw}).{container_logs_tail(container)}")
        time.sleep(3)
    raise RuntimeError(f"Timed out waiting for init container {container}.{container_logs_tail(container)}")


def docker_exec(
    container: str,
    cmd: list[str],
    *,
    stdin_path: Path | None = None,
    stdin_text: str | None = None,
    check: bool = True,
    env_vars: dict[str, str] | None = None,
    ui: StepProgress | None = None,
) -> subprocess.CompletedProcess[str]:
    """Execute a command inside a running Docker container with optional stdin and StepProgress routing."""
    full = ["docker", "exec"]
    for key, val in (env_vars or {}).items():
        full.extend(["-e", f"{key}={val}"])
    payload: str | None = stdin_text
    if stdin_path is not None:
        payload = stdin_path.read_text(encoding="utf-8")
    if payload is not None:
        full.append("-i")
    full.extend([container, *cmd])
    if ui is not None:
        return ui.run(full, input_text=payload, check=check)
    return subprocess.run(full, input=payload, text=True, check=check)
