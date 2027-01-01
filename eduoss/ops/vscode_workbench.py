#!/usr/bin/env python3
"""Idempotent VSCodium (Open-Remote-SSH) / Code - OSS / VS Code engineering workbench setup.

Reads `.vscode/extensions.json` and installs missing recommended extensions
(dbt, SQLFluff, Ruff, Python, plus `jeanp413.open-remote-ssh` for VSCodium)
when a `codium` / `codium-server` / `code` CLI is present, and provisions
local-dev `~/.pgpass` (`0600`) entries for PgBouncer (`:6432`) so CLI tools
(`psql`) authenticate without committing plaintext passwords to git.
Analysts and Admin/DBAs use Tabularis Web (`:8978` / `/dba/`) for browser-based
SQL and schema management (role-isolated between `tabularis` and `tabularis-analyst`).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
EXTENSIONS_JSON = REPO_ROOT / ".vscode" / "extensions.json"
DEFAULT_DEV_PGPASS_ENTRIES: tuple[tuple[str, str, str, str, str], ...] = (
    ("127.0.0.1", "6432", "sis_oltp", "ir_analyst_user", "test_analyst_pw"),
    ("127.0.0.1", "6432", "sis_oltp", "dean_eng_user", "test_eng_pw"),
)


def load_recommended_extensions(extensions_path: Path = EXTENSIONS_JSON) -> list[str]:
    payload = json.loads(extensions_path.read_text(encoding="utf-8"))
    recs = payload.get("recommendations", [])
    return [str(ext).strip() for ext in recs if str(ext).strip()]


def ensure_pgpass_entries(
    pgpass_path: Path | None = None,
    entries: tuple[tuple[str, str, str, str, str], ...] = DEFAULT_DEV_PGPASS_ENTRIES,
    *,
    dry_run: bool = False,
) -> dict[str, object]:
    r"""Idempotently add missing `host:port:db:user:password` lines to ~/.pgpass (0600)."""
    target = pgpass_path or (Path.home() / ".pgpass")
    existing_lines: list[str] = []
    existing_keys: set[tuple[str, str, str, str]] = set()
    if target.is_file():
        for raw_line in target.read_text(encoding="utf-8").splitlines():
            existing_lines.append(raw_line)
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            parts = stripped.split(":", 4)
            if len(parts) == 5:
                existing_keys.add((parts[0], parts[1], parts[2], parts[3]))

    added_users: list[str] = []
    for host, port, db, user, password in entries:
        key = (host, port, db, user)
        if key not in existing_keys:
            existing_lines.append(f"{host}:{port}:{db}:{user}:{password}")
            existing_keys.add(key)
            added_users.append(user)

    if added_users and not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(existing_lines) + "\n", encoding="utf-8")
        if os.name != "nt":
            os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)
    elif target.is_file() and not dry_run and os.name != "nt":
        os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)

    return {"path": str(target), "added_users": added_users}


def find_vscode_cli() -> Path | None:
    """Locate VSCodium (`codium`), `codium-server`, VS Code (`code`), or Remote-SSH CLI."""
    for name in ("codium", "codium.cmd", "codium-server", "code", "code.cmd"):
        found = shutil.which(name)
        if found:
            return Path(found)

    for mac_cli in (
        Path("/Applications/VSCodium.app/Contents/Resources/app/bin/codium"),
        Path("/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code"),
    ):
        if mac_cli.is_file():
            return mac_cli

    for env_key in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
        base = os.getenv(env_key, "").strip()
        if not base:
            continue
        root = Path(base)
        for win_cli in (
            root / "Programs" / "VSCodium" / "bin" / "codium.cmd",
            root / "VSCodium" / "bin" / "codium.cmd",
            root / "Programs" / "Microsoft VS Code" / "bin" / "code.cmd",
            root / "Microsoft VS Code" / "bin" / "code.cmd",
        ):
            if win_cli.is_file():
                return win_cli

    for glob_base, rel in (
        (Path.home() / ".vscodium-server", "bin/*/bin/remote-cli/codium"),
        (Path.home() / ".vscode-server", "cli/servers/*/server/bin/remote-cli/code"),
    ):
        remote_clis = sorted(glob_base.glob(rel), reverse=True)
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
    skip_pgpass: bool = False,
) -> dict[str, object]:
    recommendations = load_recommended_extensions()
    cli_path = None if skip_extensions else find_vscode_cli()
    if cli_path is not None and "codium" in cli_path.name.lower() and "jeanp413.open-remote-ssh" not in recommendations:
        recommendations.append("jeanp413.open-remote-ssh")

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

    pgpass_result = (
        {"path": None, "added_users": []}
        if skip_pgpass
        else ensure_pgpass_entries(dry_run=dry_run)
    )

    return {
        "cli": str(cli_path) if cli_path else None,
        "installed_extensions": installed_extensions,
        "skipped_extensions": skipped_extensions,
        "pgpass": pgpass_result,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install EduOSS VS Code workbench extensions and dev ~/.pgpass.")
    parser.add_argument("--dry-run", action="store_true", help="Inspect environment and report planned actions")
    parser.add_argument("--soft", action="store_true", help="Warn instead of failing if CLI is unavailable")
    parser.add_argument("--skip-extensions", action="store_true", help="Skip extension installation")
    parser.add_argument("--skip-pgpass", action="store_true", help="Skip writing local dev ~/.pgpass entries")
    args = parser.parse_args(argv)

    result = setup_workbench(
        dry_run=args.dry_run,
        soft=args.soft,
        skip_extensions=args.skip_extensions,
        skip_pgpass=args.skip_pgpass,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
