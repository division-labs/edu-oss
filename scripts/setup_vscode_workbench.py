#!/usr/bin/env python3
"""Idempotent VS Code / Remote-SSH / code-server analyst workbench setup.

Reads `.vscode/extensions.json`, installs missing recommended extensions when a
VS Code / code-server CLI is present, locates a compatible Node.js >= 22 binary,
writes SQLTools' `.node-runtime` file, and pre-installs `@duckdb/node-api`
so analysts see zero first-run popups.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
EXTENSIONS_JSON = REPO_ROOT / ".vscode" / "extensions.json"
DUCKDB_NODE_API_PKG = "@duckdb/node-api@1.5.6-r.2"
MIN_NODE_MAJOR = 22


def load_recommended_extensions(extensions_path: Path = EXTENSIONS_JSON) -> list[str]:
    payload = json.loads(extensions_path.read_text(encoding="utf-8"))
    recs = payload.get("recommendations", [])
    return [str(ext).strip() for ext in recs if str(ext).strip()]


def get_sqltools_data_dir(
    system_name: str | None = None,
    home: Path | None = None,
    env: dict[str, str] | None = None,
) -> Path:
    r"""Match SQLTools' `env-paths('vscode-sqltools', {suffix: null}).data` directory."""
    sys_name = system_name or platform.system()
    home_dir = home or Path.home()
    env_map = env if env is not None else dict(os.environ)

    if sys_name == "Darwin":
        return home_dir / "Library" / "Application Support" / "vscode-sqltools"
    if sys_name == "Windows":
        local_app = Path(env_map.get("LOCALAPPDATA") or (home_dir / "AppData" / "Local"))
        return local_app / "vscode-sqltools" / "Data"
    xdg_data = Path(env_map.get("XDG_DATA_HOME") or (home_dir / ".local" / "share"))
    return xdg_data / "vscode-sqltools"


def _parse_node_major(version_text: str) -> int | None:
    match = re.search(r"v?(\d+)\.\d+\.\d+", version_text.strip())
    return int(match.group(1)) if match else None


def find_node_runtime(min_major: int = MIN_NODE_MAJOR) -> Path | None:
    """Locate a Node.js binary >= min_major across PATH and standard install locations."""
    candidates: list[Path] = []
    for binary in ("node", "nodejs"):
        found = shutil.which(binary)
        if found:
            candidates.append(Path(found))

    candidates.extend(
        [
            Path("/opt/homebrew/bin/node"),
            Path("/usr/local/bin/node"),
            Path("/usr/bin/node"),
            Path("/usr/lib/code-server/lib/node"),
        ]
    )

    nvm_dir = Path(os.environ.get("NVM_DIR", Path.home() / ".nvm"))
    if nvm_dir.is_dir():
        candidates.extend(sorted(nvm_dir.glob("versions/node/*/bin/node"), reverse=True))

    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.expanduser()
        if resolved in seen or not resolved.is_file():
            continue
        seen.add(resolved)
        proc = subprocess.run(
            [str(resolved), "--version"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            major = _parse_node_major(proc.stdout)
            if major is not None and major >= min_major:
                return resolved
    return None


def find_vscode_cli() -> Path | None:
    """Locate VS Code (`code`), Remote-SSH server CLI, or `code-server`."""
    for name in ("code", "code-server"):
        found = shutil.which(name)
        if found:
            return Path(found)

    mac_code = Path("/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code")
    if mac_code.is_file():
        return mac_code

    remote_clis = sorted(
        (Path.home() / ".vscode-server").glob("cli/servers/*/server/bin/remote-cli/code"),
        reverse=True,
    )
    if remote_clis:
        return remote_clis[0]
    return None


def _installed_extensions(cli_path: Path) -> set[str]:
    proc = subprocess.run(
        [str(cli_path), "--list-extensions"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return set()
    return {line.strip().lower() for line in proc.stdout.splitlines() if line.strip()}


def setup_workbench(
    *,
    dry_run: bool = False,
    soft: bool = False,
    skip_extensions: bool = False,
) -> dict[str, object]:
    recommendations = load_recommended_extensions()
    cli_path = None if skip_extensions else find_vscode_cli()
    node_path = find_node_runtime()
    sqltools_dir = get_sqltools_data_dir()

    installed_extensions: list[str] = []
    skipped_extensions: list[str] = []
    node_runtime_written = False
    duckdb_node_api_installed = False

    if cli_path is not None:
        existing = _installed_extensions(cli_path)
        for ext in recommendations:
            if ext.lower() in existing:
                skipped_extensions.append(ext)
                continue
            if not dry_run:
                proc = subprocess.run(
                    [str(cli_path), "--install-extension", ext],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if proc.returncode != 0 and not soft:
                    raise RuntimeError(f"Failed installing VS Code extension {ext}: {proc.stderr.strip()}")
            installed_extensions.append(ext)

    if node_path is not None:
        runtime_file = sqltools_dir / ".node-runtime"
        if not dry_run:
            sqltools_dir.mkdir(parents=True, exist_ok=True)
            runtime_file.write_text(str(node_path), encoding="utf-8")
        node_runtime_written = True

        npm_path = node_path.parent / ("npm.cmd" if platform.system() == "Windows" else "npm")
        if not npm_path.is_file():
            which_npm = shutil.which("npm")
            npm_path = Path(which_npm) if which_npm else npm_path

        duckdb_pkg_dir = sqltools_dir / "node_modules" / "@duckdb" / "node-api"
        if npm_path.is_file() and not duckdb_pkg_dir.is_dir():
            if not dry_run:
                env = os.environ.copy()
                env["PATH"] = f"{node_path.parent}{os.pathsep}{env.get('PATH', '')}"
                proc = subprocess.run(
                    [str(npm_path), "install", "--prefix", str(sqltools_dir), "--no-audit", "--no-fund", DUCKDB_NODE_API_PKG],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if proc.returncode != 0 and not soft:
                    raise RuntimeError(f"Failed installing {DUCKDB_NODE_API_PKG}: {proc.stderr.strip()}")
            duckdb_node_api_installed = True
        elif duckdb_pkg_dir.is_dir():
            duckdb_node_api_installed = True
    elif not soft and not dry_run:
        print(
            "INFO: Node.js >= 22 not found; install Node.js >= 22 on this host to enable SQLTools DuckDB queries.",
            file=sys.stderr,
        )

    return {
        "cli": str(cli_path) if cli_path else None,
        "node": str(node_path) if node_path else None,
        "sqltools_dir": str(sqltools_dir),
        "installed_extensions": installed_extensions,
        "skipped_extensions": skipped_extensions,
        "node_runtime_written": node_runtime_written,
        "duckdb_node_api_installed": duckdb_node_api_installed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Provision EduOSS VS Code extensions and SQLTools DuckDB runtime.")
    parser.add_argument("--dry-run", action="store_true", help="Inspect environment and report planned actions")
    parser.add_argument("--soft", action="store_true", help="Warn instead of failing if CLI/npm are unavailable")
    parser.add_argument("--skip-extensions", action="store_true", help="Only configure SQLTools Node runtime & DuckDB API")
    args = parser.parse_args()

    result = setup_workbench(dry_run=args.dry_run, soft=args.soft, skip_extensions=args.skip_extensions)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
