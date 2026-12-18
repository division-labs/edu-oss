#!/usr/bin/env python3
"""Idempotent VS Code / Remote-SSH / code-server engineering workbench setup.

Reads `.vscode/extensions.json` and installs missing recommended extensions
(`chuckjonas.duckdb`, dbt, SQLFluff, Ruff, Python) when a VS Code / code-server
CLI is present. Analysts use the WhoDB web SQL portal (`:8085` / `/sql/`) for
full PostgreSQL + DuckDB exploration.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
EXTENSIONS_JSON = REPO_ROOT / ".vscode" / "extensions.json"


def load_recommended_extensions(extensions_path: Path = EXTENSIONS_JSON) -> list[str]:
    payload = json.loads(extensions_path.read_text(encoding="utf-8"))
    recs = payload.get("recommendations", [])
    return [str(ext).strip() for ext in recs if str(ext).strip()]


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

    installed_extensions: list[str] = []
    skipped_extensions: list[str] = []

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

    return {
        "cli": str(cli_path) if cli_path else None,
        "installed_extensions": installed_extensions,
        "skipped_extensions": skipped_extensions,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Install EduOSS VS Code workbench extensions.")
    parser.add_argument("--dry-run", action="store_true", help="Inspect environment and report planned actions")
    parser.add_argument("--soft", action="store_true", help="Warn instead of failing if CLI is unavailable")
    parser.add_argument("--skip-extensions", action="store_true", help="Skip extension installation")
    args = parser.parse_args()

    result = setup_workbench(dry_run=args.dry_run, soft=args.soft, skip_extensions=args.skip_extensions)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
