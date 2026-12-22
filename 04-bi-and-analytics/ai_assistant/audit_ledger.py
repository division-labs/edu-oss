"""Tamper-evident SHA-256 hash-chained AI query audit ledger and rolling UI history."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path


def canonical_entry_hash(entry_without_sig: dict[str, object]) -> str:
    """Compute canonical SHA-256 hex digest over sorted compact JSON fields.

    Args:
        entry_without_sig: Audit record dictionary excluding ``entry_sha256``.

    Returns:
        Lowercase 64-char SHA-256 hex digest used to link the append-only log.
    """
    payload = json.dumps(entry_without_sig, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def last_audit_hash(audit_path: Path) -> str:
    """Return the latest SHA-256 entry signature in ``audit_path``, or ``"GENESIS"``.

    Args:
        audit_path: Path to the active JSONL audit log file.

    Returns:
        Latest ``entry_sha256`` string, legacy SHA-256 of the raw line, or
        ``"GENESIS"`` if the file does not exist or is empty.
    """
    # Return GENESIS sentinel if the audit log does not exist yet.
    if not audit_path.exists():
        return "GENESIS"
    # Read non-empty JSONL lines to inspect the most recent audit record.
    lines = [ln for ln in audit_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        return "GENESIS"
    try:
        # Prefer explicit `entry_sha256` signature emitted by hash-chained writes.
        last = dict(json.loads(lines[-1]))
        if isinstance(last.get("entry_sha256"), str):
            return str(last["entry_sha256"])
    # Ignore corrupt JSON tail lines and fall back to raw-line SHA-256 hashing.
    except json.JSONDecodeError:
        pass
    # Legacy pre-chaining lines link via raw UTF-8 SHA-256 digest.
    return hashlib.sha256(lines[-1].encode("utf-8")).hexdigest()


def rotate_audit_if_needed(
    audit_path: Path,
    *,
    max_bytes: int,
    retention_days: int,
    max_archives: int,
) -> str:
    """Rotate ``audit_path`` once it reaches ``max_bytes`` while preserving hash-chain continuity.

    Args:
        audit_path: Active JSONL audit log file path.
        max_bytes: Size threshold in bytes triggering atomic rotation.
        retention_days: Maximum age in days before archived JSONL logs are pruned.
        max_archives: Maximum count of rotated archive files retained on disk.

    Returns:
        Latest ``entry_sha256`` (or ``"GENESIS"``) carried forward as ``prev_sha256``
        for the next entry written after rotation.
    """
    # Skip rotation when file is missing or below the byte-size cap.
    if not audit_path.exists() or audit_path.stat().st_size < max_bytes:
        return last_audit_hash(audit_path)

    # Capture tail signature BEFORE `os.replace` so the new file chains seamlessly.
    prev_hash = last_audit_hash(audit_path)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    archive_path = audit_path.with_name(f"{audit_path.stem}.{stamp}{audit_path.suffix}")
    os.replace(audit_path, archive_path)

    # Prune rotated archives older than `retention_days` first.
    archives = sorted(audit_path.parent.glob(f"{audit_path.stem}.*{audit_path.suffix}"))
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    kept: list[Path] = []
    for arc in archives:
        # Compare archive file mtime in UTC against the retention cutoff timestamp.
        mtime = datetime.fromtimestamp(arc.stat().st_mtime, tz=UTC)
        if mtime < cutoff:
            arc.unlink(missing_ok=True)
        else:
            kept.append(arc)
    # Enforce hard archive count cap (`max_archives`) by deleting oldest survivors.
    if len(kept) > max_archives:
        for old_arc in kept[: len(kept) - max_archives]:
            old_arc.unlink(missing_ok=True)
    return prev_hash


def verify_audit_chain(audit_path: Path) -> tuple[bool, int]:
    """Verify SHA-256 hash chaining across rotated archives and the active audit log.

    Walks rotated ``ai_query_audit.<ts>.jsonl`` files in chronological order
    followed by the active ``audit_path``, asserting each entry's
    ``prev_sha256`` matches the prior entry's ``entry_sha256`` and recomputing
    the canonical JSON digest to detect any out-of-band tampering.

    Args:
        audit_path: Path to the active JSONL audit log file.

    Returns:
        Tuple ``(is_valid, verified_entry_count)``.
    """
    # Order rotated timestamped archives chronologically, then append active file.
    files = sorted(audit_path.parent.glob(f"{audit_path.stem}.*{audit_path.suffix}"))
    if audit_path.exists():
        files.append(audit_path)
    # Empty directory / uninitialized audit log trivially passes verification.
    if not files:
        return True, 0

    # Initialize hash-chain cursor at `"GENESIS"` before scanning chronological entries.
    expected_prev = "GENESIS"
    chain_started = False
    count = 0
    for fpath in files:
        # Walk every non-empty JSONL line across archives and active log.
        for ln in fpath.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            try:
                # Reject malformed JSON lines immediately as integrity failures.
                rec = dict(json.loads(ln))
            except json.JSONDecodeError:
                return False, count
            # Allow legacy unsigned prefix entries only before signed chaining begins.
            if "entry_sha256" not in rec and "prev_sha256" not in rec:
                if chain_started:
                    return False, count
                # Legacy lines advance chain via raw-line SHA-256 digest.
                expected_prev = hashlib.sha256(ln.encode("utf-8")).hexdigest()
                count += 1
                continue
            # Validate `prev_sha256` link and recompute canonical JSON SHA-256 signature.
            chain_started = True
            sig = rec.pop("entry_sha256", None)
            if rec.get("prev_sha256") != expected_prev:
                return False, count
            # Recompute canonical JSON SHA-256 and detect any field mutation.
            if sig != canonical_entry_hash(rec):
                return False, count
            # Advance expected link pointer to this verified entry's signature.
            expected_prev = str(sig)
            count += 1
    return True, count


def read_ledger(ledger_path: Path, limit: int = 20, role: str | None = None) -> list[dict[str, object]]:
    r"""Read recent UI ledger entries optionally filtered by role.

    Args:
        ledger_path: Path to the rolling UI history JSONL file.
        limit: Maximum number of most-recent entries returned (newest first).
        role: Optional RBAC role filter; returns all roles when ``None``.

    Returns:
        List of parsed ledger dicts ordered newest-first, capped at ``limit``.
    """
    if not ledger_path.exists():
        return []
    # Read non-empty lines and skip any partially-written/corrupt JSON lines.
    lines = [ln for ln in ledger_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    entries: list[dict[str, object]] = []
    for ln in lines:
        try:
            # Parse JSON object and apply optional per-role filter.
            item = dict(json.loads(ln))
        except json.JSONDecodeError:
            continue
        # Keep only entries matching the caller's role (or all entries if `role is None`).
        if role is None or item.get("role") == role:
            entries.append(item)
    # Return tail `limit` records reversed so UI displays newest queries first.
    return list(reversed(entries[-limit:]))


def append_ledger(
    entry: dict[str, object],
    *,
    ledger_path: Path,
    audit_path: Path,
    lock: threading.Lock,
    default_role: str,
    max_bytes: int,
    retention_days: int,
    max_archives: int,
) -> None:
    r"""Append an audited query entry to the hash-chained audit file and per-role UI ledger.

    Args:
        entry: Query metadata dictionary (role, question, sql, status, etc.).
        ledger_path: Rolling per-role UI history JSONL path.
        audit_path: Append-only SHA-256 hash-chained audit JSONL path.
        lock: Thread lock serializing file rotation and ledger rewrites.
        default_role: Fallback role name when ``entry`` omits ``"role"``.
        max_bytes: Audit log rotation size threshold in bytes.
        retention_days: Archive retention age in days.
        max_archives: Maximum rotated audit archives kept on disk.
    """
    role = str(entry.get("role", default_role))
    with lock:
        # Ensure parent directories exist and rotate audit log if size threshold reached.
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        # Rotate active log file if byte threshold reached and return tail hash.
        prev_hash = rotate_audit_if_needed(
            audit_path,
            max_bytes=max_bytes,
            # Pass configured retention window and archive count cap for rotation.
            retention_days=retention_days,
            max_archives=max_archives,
        )
        # Attach `prev_sha256` link and sign canonical payload with `entry_sha256`.
        audit_rec: dict[str, object] = {**entry, "prev_sha256": prev_hash}
        audit_rec["entry_sha256"] = canonical_entry_hash(audit_rec)
        # Append signed JSONL record to the append-only audit trail.
        with audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(audit_rec) + "\n")
        # Keep rolling UI history capped to 20 most-recent entries per role.
        all_entries = read_ledger(ledger_path, limit=200, role=None)
        same_role = [e for e in all_entries if e.get("role") == role][:19]
        # Preserve entries belonging to other roles untouched while trimming active role.
        other_roles = [e for e in all_entries if e.get("role") != role]
        # Reconstruct chronological order (`oldest -> newest`) before writing JSONL.
        trimmed = [*list(reversed(other_roles + same_role)), entry]
        ledger_path.write_text("\n".join(json.dumps(e) for e in trimmed) + "\n", encoding="utf-8")
