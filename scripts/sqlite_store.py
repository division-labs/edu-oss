"""Pure-stdlib SQLite WAL store primitives, online backup, checkpointing, and store registry.

Provides one consistent connection, pragma, and operational lifecycle contract shared by all
console SQLite stores (`rbac_store`, `projects_store`, `cookbook_audit_store`, `cookbook_rag`)
so coordinated DR checkpoints and WAL compaction operate over one dynamic registry.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Literal

CheckpointMode = Literal["PASSIVE", "FULL", "RESTART", "TRUNCATE"]
SynchronousMode = Literal["OFF", "NORMAL", "FULL", "EXTRA"]
IsolationLevel = Literal["DEFERRED", "IMMEDIATE", "EXCLUSIVE"] | None

_VALID_CHECKPOINT_MODES: frozenset[str] = frozenset({"PASSIVE", "FULL", "RESTART", "TRUNCATE"})
_VALID_SYNCHRONOUS_MODES: frozenset[str] = frozenset({"OFF", "NORMAL", "FULL", "EXTRA"})

_REGISTRY_LOCK = threading.Lock()
_STORE_REGISTRY: dict[str, Path] = {}


def register_sqlite_store(name: str, db_path: Path | str) -> Path:
    """Register an active SQLite store path under a logical store identifier.

    Args:
        name: Logical store identifier (for example `rbac` or `cookbook_rag`).
        db_path: Filesystem path to the SQLite database file.

    Returns:
        Resolved canonical `Path` stored in the process-wide registry.
    """
    # Validate logical store name and normalize path before acquiring the registry lock.
    key = name.strip()
    if not key:
        raise ValueError("SQLite store name must be non-empty.")
    resolved = Path(db_path).resolve()
    # Update global registry atomically under `_REGISTRY_LOCK`.
    with _REGISTRY_LOCK:
        _STORE_REGISTRY[key] = resolved
    return resolved


def registered_sqlite_stores() -> dict[str, Path]:
    """Return a snapshot copy of all registered SQLite store names and resolved paths."""
    with _REGISTRY_LOCK:
        return dict(_STORE_REGISTRY)


def open_sqlite(
    db_path: Path | str,
    *,
    timeout: float = 15.0,
    busy_timeout_ms: int = 5000,
    isolation_level: IsolationLevel = "DEFERRED",
    foreign_keys: bool = True,
    wal: bool = True,
    synchronous: SynchronousMode | None = "NORMAL",
    read_only: bool = False,
    store_name: str | None = None,
) -> sqlite3.Connection:
    """Open a SQLite connection with WAL, busy timeout, foreign keys, and `:ro` safety.

    Args:
        db_path: Filesystem path or `:memory:` URI for the SQLite database.
        timeout: SQLite lock acquisition timeout in seconds.
        busy_timeout_ms: Per-connection `PRAGMA busy_timeout` in milliseconds.
        isolation_level: DB-API transaction isolation mode (`DEFERRED`, `IMMEDIATE`, `EXCLUSIVE`).
        foreign_keys: Whether to enforce `PRAGMA foreign_keys=ON` on writable connections.
        wal: Whether to enable `PRAGMA journal_mode=WAL` for file-backed stores.
        synchronous: Optional `PRAGMA synchronous` durability mode.
        read_only: If True, open via immutable/read-only URI and enable `PRAGMA query_only=ON`.
        store_name: Optional logical name to register in the global SQLite store registry.

    Returns:
        Configured `sqlite3.Connection` with `sqlite3.Row` row factory enabled.
    """
    path = Path(db_path)
    is_memory = str(path) == ":memory:" or str(db_path).startswith("file::memory:")
    if read_only:
        # Read-only mode requires an existing file-backed store and enforces `query_only=ON`.
        if is_memory:
            raise ValueError("Cannot open an in-memory SQLite store in read_only mode.")
        if not path.exists():
            raise FileNotFoundError(f"SQLite store not found: {path}")
        # Build a read-only file URI so SQLite never creates or mutates WAL files.
        uri = f"{path.resolve().as_uri()}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=timeout, isolation_level=None)
        # Configure row factory, busy timeout, and query-only pragma on read-only handle.
        con.row_factory = sqlite3.Row
        if busy_timeout_ms > 0:
            con.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
        # Enforce read-only query mode at the SQLite engine level.
        con.execute("PRAGMA query_only=ON")
        return con

    # Ensure parent directories exist and register named file-backed stores before opening.
    if not is_memory:
        path.parent.mkdir(parents=True, exist_ok=True)
        if store_name:
            register_sqlite_store(store_name, path)

    # Open read-write connection and enable WAL journaling for concurrent readers.
    con = sqlite3.connect(str(path), timeout=timeout, isolation_level=isolation_level)
    con.row_factory = sqlite3.Row
    if wal and not is_memory:
        con.execute("PRAGMA journal_mode=WAL")
    # Apply requested synchronous durability setting after validating against allowed modes.
    if synchronous is not None and not is_memory:
        sync_upper = str(synchronous).strip().upper()
        if sync_upper not in _VALID_SYNCHRONOUS_MODES:
            raise ValueError(f"Invalid SQLite synchronous mode: {synchronous!r}")
        # Apply validated PRAGMA synchronous durability mode.
        con.execute(f"PRAGMA synchronous={sync_upper}")
    # Enforce busy timeout and relational foreign-key constraints before returning.
    if busy_timeout_ms > 0:
        con.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    if foreign_keys:
        con.execute("PRAGMA foreign_keys=ON")
    # Return configured read-write SQLite connection.
    return con


def checkpoint_sqlite(
    db_path: Path | str,
    *,
    mode: CheckpointMode = "TRUNCATE",
    timeout: float = 15.0,
) -> tuple[int, int, int]:
    """Run `PRAGMA wal_checkpoint(<mode>)` and return checkpoint frame counts.

    Args:
        db_path: Filesystem path to the SQLite database file.
        mode: WAL checkpoint mode (`PASSIVE`, `FULL`, `RESTART`, or `TRUNCATE`).
        timeout: SQLite lock acquisition timeout in seconds.

    Returns:
        Tuple `(busy, log_frames, checkpointed_frames)` reported by SQLite.
    """
    # Validate checkpoint mode and ensure target SQLite store exists on disk.
    mode_upper = str(mode).strip().upper()
    if mode_upper not in _VALID_CHECKPOINT_MODES:
        raise ValueError(f"Invalid SQLite WAL checkpoint mode: {mode!r}")
    # Confirm target SQLite database exists before opening a checkpoint connection.
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"SQLite store not found: {path}")
    # Open short-lived connection and run WAL checkpoint inside a guaranteed close block.
    con = open_sqlite(path, timeout=timeout, isolation_level=None, wal=True)
    try:
        # Execute WAL checkpoint pragma and normalize null/tuple frame counts.
        row = con.execute(f"PRAGMA wal_checkpoint({mode_upper})").fetchone()
        if row is None:
            return (0, 0, 0)
        return (int(row[0]), int(row[1]), int(row[2]))
    finally:
        # Always close checkpoint connection to release WAL locks promptly.
        con.close()


def backup_sqlite_online(
    src_path: Path | str,
    dst_path: Path | str,
    *,
    pages: int = -1,
    timeout: float = 15.0,
) -> Path:
    """Perform a WAL-safe atomic online backup of a SQLite store via `Connection.backup`.

    Args:
        src_path: Source SQLite database path.
        dst_path: Destination SQLite snapshot path to replace atomically.
        pages: Number of pages per backup step (`-1` copies the entire database at once).
        timeout: SQLite lock acquisition timeout in seconds.

    Returns:
        Destination `Path` pointing to the atomically replaced SQLite backup file.
    """
    # Validate source exists and stage backup into a clean `.tmp` sibling file.
    src = Path(src_path)
    dst = Path(dst_path)
    if not src.exists():
        raise FileNotFoundError(f"Source SQLite store not found: {src}")
    # Prepare destination directory and remove any leftover partial `.tmp` file.
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_dst = dst.with_name(f"{dst.name}.tmp")
    if tmp_dst.exists():
        tmp_dst.unlink()

    # Open WAL-aware source and temporary destination connections for online page copy.
    src_con = open_sqlite(src, timeout=timeout, isolation_level=None, wal=True)
    dst_con = sqlite3.connect(str(tmp_dst), timeout=timeout)
    try:
        # Copy consistent pages from live WAL source into staging SQLite database.
        src_con.backup(dst_con, pages=pages)
        dst_con.commit()
    except Exception:
        # Clean up partial staging file on backup failure before re-raising.
        dst_con.close()
        if tmp_dst.exists():
            tmp_dst.unlink()
        raise
    else:
        # Close staging backup connection cleanly before POSIX rename.
        dst_con.close()
    finally:
        # Always release source connection regardless of backup outcome.
        src_con.close()

    # Restrict file permissions to owner-only on POSIX and atomically swap into place.
    if os.name != "nt":
        os.chmod(tmp_dst, 0o600)
    os.replace(tmp_dst, dst)
    return dst
