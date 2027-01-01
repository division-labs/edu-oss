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
    """Read recommended VS Code / VSCodium extension IDs from ``extensions.json``.

    Args:
        extensions_path: Path to ``.vscode/extensions.json``.

    Returns:
        List of non-empty extension identifier strings.
    """
    # Parse JSON recommendations array and strip blank entries.
    payload = json.loads(extensions_path.read_text(encoding="utf-8"))
    recs = payload.get("recommendations", [])
    return [str(ext).strip() for ext in recs if str(ext).strip()]


def ensure_pgpass_entries(
    pgpass_path: Path | None = None,
    entries: tuple[tuple[str, str, str, str, str], ...] = DEFAULT_DEV_PGPASS_ENTRIES,
    *,
    dry_run: bool = False,
) -> dict[str, object]:
    r"""Idempotently add missing ``host:port:db:user:password`` lines to ``~/.pgpass`` (0600).

    Args:
        pgpass_path: Target ``.pgpass`` file path (defaults to ``~/.pgpass``).
        entries: Tuple of ``(host, port, db, user, password)`` credentials to ensure.
        dry_run: When ``True``, compute missing entries without modifying disk.

    Returns:
        Dictionary containing resolved ``path`` and ``added_users`` list.
    """
    # Index existing host:port:db:user keys so existing credentials are never duplicated.
    target = pgpass_path or (Path.home() / ".pgpass")
    existing_lines: list[str] = []
    # Track 4-tuples `(host, port, db, user)` already present in `.pgpass`.
    existing_keys: set[tuple[str, str, str, str]] = set()
    if target.is_file():
        # Preserve comments and existing lines verbatim while recording parsed keys.
        for raw_line in target.read_text(encoding="utf-8").splitlines():
            existing_lines.append(raw_line)
            # Ignore empty lines and comment lines when indexing keys.
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            # Split only first 4 colons so passwords containing colons remain intact.
            parts = stripped.split(":", 4)
            if len(parts) == 5:
                existing_keys.add((parts[0], parts[1], parts[2], parts[3]))

    # Append missing local-dev PgBouncer credentials for requested personas.
    added_users: list[str] = []
    for host, port, db, user, password in entries:
        key = (host, port, db, user)
        # Skip entries already present and format new `host:port:db:user:password` lines.
        if key not in existing_keys:
            existing_lines.append(f"{host}:{port}:{db}:{user}:{password}")
            existing_keys.add(key)
            added_users.append(user)

    # Persist updated `.pgpass` and enforce strict 0600 permissions required by libpq.
    if added_users and not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        # Write deduplicated `.pgpass` lines with trailing newline and 0600 permissions.
        target.write_text("\n".join(existing_lines) + "\n", encoding="utf-8")
        if os.name != "nt":
            os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)
    elif target.is_file() and not dry_run and os.name != "nt":
        # Tighten permissions even when no new users were added.
        os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)

    # Return resolved `.pgpass` path and newly appended usernames.
    return {"path": str(target), "added_users": added_users}


def find_vscode_cli() -> Path | None:
    """Locate VSCodium (``codium``), ``codium-server``, VS Code (``code``), or Remote-SSH CLI.

    Returns:
        Path to the discovered editor CLI executable, or ``None`` if unavailable.
    """
    # Check standard PATH names for VSCodium and VS Code executables first.
    for name in ("codium", "codium.cmd", "codium-server", "code", "code.cmd"):
        found = shutil.which(name)
        if found:
            return Path(found)

    # Probe standard macOS `.app` bundle CLI paths when not symlinked on PATH.
    for mac_cli in (
        Path("/Applications/VSCodium.app/Contents/Resources/app/bin/codium"),
        # Fall back to macOS VS Code bundle binary if VSCodium is absent.
        Path("/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code"),
    ):
        if mac_cli.is_file():
            return mac_cli

    # Probe standard Windows per-user and system-wide install directories.
    for env_key in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
        base = os.getenv(env_key, "").strip()
        # Skip unset environment roots cleanly.
        if not base:
            continue
        root = Path(base)
        # Check both VSCodium and VS Code standard Windows bin locations.
        for win_cli in (
            root / "Programs" / "VSCodium" / "bin" / "codium.cmd",
            root / "VSCodium" / "bin" / "codium.cmd",
            # Check Microsoft VS Code per-user and system installation paths.
            root / "Programs" / "Microsoft VS Code" / "bin" / "code.cmd",
            root / "Microsoft VS Code" / "bin" / "code.cmd",
        ):
            # Return first existing Windows CLI wrapper.
            if win_cli.is_file():
                return win_cli

    # Fall back to Remote-SSH / Open-Remote-SSH server CLI binaries when running headless.
    for glob_base, rel in (
        (Path.home() / ".vscodium-server", "bin/*/bin/remote-cli/codium"),
        # Also inspect VS Code server CLI paths and pick newest version if found.
        (Path.home() / ".vscode-server", "cli/servers/*/server/bin/remote-cli/code"),
    ):
        # Sort descending so the newest installed server CLI wins.
        remote_clis = sorted(glob_base.glob(rel), reverse=True)
        if remote_clis:
            return remote_clis[0]
    return None


def _installed_extensions(cli_path: Path) -> set[str]:
    """Return lowercase extension IDs currently installed in the target editor CLI.

    Args:
        cli_path: Path to ``codium`` or ``code`` CLI binary.

    Returns:
        Set of lowercase extension identifiers.
    """
    # Query `--list-extensions` and return empty set if the CLI errors out.
    proc = subprocess.run(
        [str(cli_path), "--list-extensions"],
        capture_output=True,
        # Decode stdout as text and treat non-zero exits as empty extension set.
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return set()
    # Normalize extension IDs to lowercase for case-insensitive matching.
    return {line.strip().lower() for line in proc.stdout.splitlines() if line.strip()}


def setup_workbench(
    *,
    dry_run: bool = False,
    soft: bool = False,
    skip_extensions: bool = False,
    skip_pgpass: bool = False,
) -> dict[str, object]:
    """Install recommended IDE extensions and configure local-dev ``~/.pgpass``.

    Args:
        dry_run: Inspect state and return planned changes without writing files.
        soft: Continue without raising when an extension installation fails.
        skip_extensions: Skip extension detection and installation.
        skip_pgpass: Skip ``~/.pgpass`` updates.

    Returns:
        Summary dictionary with CLI path, extension lists, and ``pgpass`` result.
    """
    # Load `.vscode/extensions.json` and add Open-Remote-SSH for VSCodium targets.
    recommendations = load_recommended_extensions()
    cli_path = None if skip_extensions else find_vscode_cli()
    if cli_path is not None and "codium" in cli_path.name.lower() and "jeanp413.open-remote-ssh" not in recommendations:
        recommendations.append("jeanp413.open-remote-ssh")

    # Install any missing recommended extensions sequentially via editor CLI.
    installed_extensions: list[str] = []
    skipped_extensions: list[str] = []

    # Compare desired extensions against already-installed set when an IDE CLI exists.
    if cli_path is not None:
        existing = _installed_extensions(cli_path)
        for ext in recommendations:
            # Skip already-installed extensions cleanly.
            if ext.lower() in existing:
                skipped_extensions.append(ext)
                continue
            # Invoke `--install-extension` unless dry-run mode is active.
            if not dry_run:
                proc = subprocess.run(
                    [str(cli_path), "--install-extension", ext],
                    capture_output=True,
                    # Capture output without raising immediately so `--soft` can tolerate errors.
                    text=True,
                    check=False,
                )
                # Propagate install failures unless `--soft` tolerance was requested.
                if proc.returncode != 0 and not soft:
                    raise RuntimeError(f"Failed installing VS Code extension {ext}: {proc.stderr.strip()}")
            installed_extensions.append(ext)

    # Provision local dev PgBouncer `.pgpass` entries unless skipped.
    pgpass_result = (
        {"path": None, "added_users": []}
        if skip_pgpass
        else ensure_pgpass_entries(dry_run=dry_run)
    )

    # Return structured summary of CLI discovery, extensions, and `.pgpass` changes.
    return {
        "cli": str(cli_path) if cli_path else None,
        "installed_extensions": installed_extensions,
        # Include previously installed extensions and `.pgpass` summary.
        "skipped_extensions": skipped_extensions,
        "pgpass": pgpass_result,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for configuring VSCodium/VS Code extensions and ``~/.pgpass``.

    Args:
        argv: Optional CLI argument list overriding ``sys.argv[1:]``.

    Returns:
        Exit status code ``0``.
    """
    # Parse workbench setup flags (`--dry-run`, `--soft`, skip toggles).
    parser = argparse.ArgumentParser(description="Install EduOSS VS Code workbench extensions and dev ~/.pgpass.")
    parser.add_argument("--dry-run", action="store_true", help="Inspect environment and report planned actions")
    parser.add_argument("--soft", action="store_true", help="Warn instead of failing if CLI is unavailable")
    # Support skipping extension installs or `~/.pgpass` provisioning independently.
    parser.add_argument("--skip-extensions", action="store_true", help="Skip extension installation")
    parser.add_argument("--skip-pgpass", action="store_true", help="Skip writing local dev ~/.pgpass entries")
    # Parse CLI arguments before executing workbench extension and pgpass setup.
    args = parser.parse_args(argv)

    result = setup_workbench(
        dry_run=args.dry_run,
        soft=args.soft,
        # Forward extension and `.pgpass` skip toggles.
        skip_extensions=args.skip_extensions,
        skip_pgpass=args.skip_pgpass,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
