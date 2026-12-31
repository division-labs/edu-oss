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
    """Register an active SQLite store path under a logical store identifier."""
    key = name.strip()
    if not key:
        raise ValueError("SQLite store name must be non-empty.")
    resolved = Path(db_path).resolve()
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
    """Open a SQLite connection with consistent WAL, busy timeout, foreign key, and `:ro` mount safety."""
    path = Path(db_path)
    is_memory = str(path) == ":memory:" or str(db_path).startswith("file::memory:")
    if read_only:
        if is_memory:
            raise ValueError("Cannot open an in-memory SQLite store in read_only mode.")
        if not path.exists():
            raise FileNotFoundError(f"SQLite store not found: {path}")
        uri = f"{path.resolve().as_uri()}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=timeout, isolation_level=None)
        con.row_factory = sqlite3.Row
        if busy_timeout_ms > 0:
            con.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
        con.execute("PRAGMA query_only=ON")
        return con

    if not is_memory:
        path.parent.mkdir(parents=True, exist_ok=True)
        if store_name:
            register_sqlite_store(store_name, path)

    con = sqlite3.connect(str(path), timeout=timeout, isolation_level=isolation_level)
    con.row_factory = sqlite3.Row
    if wal and not is_memory:
        con.execute("PRAGMA journal_mode=WAL")
    if synchronous is not None and not is_memory:
        sync_upper = str(synchronous).strip().upper()
        if sync_upper not in _VALID_SYNCHRONOUS_MODES:
            raise ValueError(f"Invalid SQLite synchronous mode: {synchronous!r}")
        con.execute(f"PRAGMA synchronous={sync_upper}")
    if busy_timeout_ms > 0:
        con.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    if foreign_keys:
        con.execute("PRAGMA foreign_keys=ON")
    return con


def checkpoint_sqlite(
    db_path: Path | str,
    *,
    mode: CheckpointMode = "TRUNCATE",
    timeout: float = 15.0,
) -> tuple[int, int, int]:
    """Run `PRAGMA wal_checkpoint(<mode>)` and return `(busy, log_frames, checkpointed_frames)`."""
    mode_upper = str(mode).strip().upper()
    if mode_upper not in _VALID_CHECKPOINT_MODES:
        raise ValueError(f"Invalid SQLite WAL checkpoint mode: {mode!r}")
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"SQLite store not found: {path}")
    con = open_sqlite(path, timeout=timeout, isolation_level=None, wal=True)
    try:
        row = con.execute(f"PRAGMA wal_checkpoint({mode_upper})").fetchone()
        if row is None:
            return (0, 0, 0)
        return (int(row[0]), int(row[1]), int(row[2]))
    finally:
        con.close()


def backup_sqlite_online(
    src_path: Path | str,
    dst_path: Path | str,
    *,
    pages: int = -1,
    timeout: float = 15.0,
) -> Path:
    """Perform a WAL-safe atomic online backup of a SQLite store via `sqlite3.Connection.backup`."""
    src = Path(src_path)
    dst = Path(dst_path)
    if not src.exists():
        raise FileNotFoundError(f"Source SQLite store not found: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_dst = dst.with_name(f"{dst.name}.tmp")
    if tmp_dst.exists():
        tmp_dst.unlink()

    src_con = open_sqlite(src, timeout=timeout, isolation_level=None, wal=True)
    dst_con = sqlite3.connect(str(tmp_dst), timeout=timeout)
    try:
        src_con.backup(dst_con, pages=pages)
        dst_con.commit()
    except Exception:
        dst_con.close()
        if tmp_dst.exists():
            tmp_dst.unlink()
        raise
    else:
        dst_con.close()
    finally:
        src_con.close()

    if os.name != "nt":
        os.chmod(tmp_dst, 0o600)
    os.replace(tmp_dst, dst)
    return dst
