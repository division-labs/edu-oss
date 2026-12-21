"""Tamper-evident SHA-256 hash-chained AI query audit ledger and rolling UI history."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path


def canonical_entry_hash(entry_without_sig: dict[str, object]) -> str:
    """Compute canonical SHA-256 hex digest over sorted compact JSON fields."""
    payload = json.dumps(entry_without_sig, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def last_audit_hash(audit_path: Path) -> str:
    """Return the latest SHA-256 entry signature in `audit_path`, or `GENESIS`."""
    if not audit_path.exists():
        return "GENESIS"
    lines = [ln for ln in audit_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        return "GENESIS"
    try:
        last = dict(json.loads(lines[-1]))
        if isinstance(last.get("entry_sha256"), str):
            return str(last["entry_sha256"])
    except json.JSONDecodeError:
        pass
    return hashlib.sha256(lines[-1].encode("utf-8")).hexdigest()


def rotate_audit_if_needed(
    audit_path: Path,
    *,
    max_bytes: int,
    retention_days: int,
    max_archives: int,
) -> str:
    """Rotate `audit_path` once it reaches `max_bytes` while preserving hash-chain continuity."""
    if not audit_path.exists() or audit_path.stat().st_size < max_bytes:
        return last_audit_hash(audit_path)

    prev_hash = last_audit_hash(audit_path)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    archive_path = audit_path.with_name(f"{audit_path.stem}.{stamp}{audit_path.suffix}")
    os.replace(audit_path, archive_path)

    archives = sorted(audit_path.parent.glob(f"{audit_path.stem}.*{audit_path.suffix}"))
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    kept: list[Path] = []
    for arc in archives:
        mtime = datetime.fromtimestamp(arc.stat().st_mtime, tz=UTC)
        if mtime < cutoff:
            arc.unlink(missing_ok=True)
        else:
            kept.append(arc)
    if len(kept) > max_archives:
        for old_arc in kept[: len(kept) - max_archives]:
            old_arc.unlink(missing_ok=True)
    return prev_hash


def verify_audit_chain(audit_path: Path) -> tuple[bool, int]:
    """Verify SHA-256 hash chaining across rotated archives and the active audit log."""
    files = sorted(audit_path.parent.glob(f"{audit_path.stem}.*{audit_path.suffix}"))
    if audit_path.exists():
        files.append(audit_path)
    if not files:
        return True, 0

    expected_prev = "GENESIS"
    chain_started = False
    count = 0
    for fpath in files:
        for ln in fpath.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            try:
                rec = dict(json.loads(ln))
            except json.JSONDecodeError:
                return False, count
            if "entry_sha256" not in rec and "prev_sha256" not in rec:
                if chain_started:
                    return False, count
                expected_prev = hashlib.sha256(ln.encode("utf-8")).hexdigest()
                count += 1
                continue
            chain_started = True
            sig = rec.pop("entry_sha256", None)
            if rec.get("prev_sha256") != expected_prev:
                return False, count
            if sig != canonical_entry_hash(rec):
                return False, count
            expected_prev = str(sig)
            count += 1
    return True, count


def read_ledger(ledger_path: Path, limit: int = 20, role: str | None = None) -> list[dict[str, object]]:
    r"""Read recent UI ledger entries optionally filtered by role."""
    if not ledger_path.exists():
        return []
    lines = [ln for ln in ledger_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    entries: list[dict[str, object]] = []
    for ln in lines:
        try:
            item = dict(json.loads(ln))
        except json.JSONDecodeError:
            continue
        if role is None or item.get("role") == role:
            entries.append(item)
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
    r"""Append an audited query entry to the hash-chained audit file and per-role UI ledger."""
    role = str(entry.get("role", default_role))
    with lock:
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        prev_hash = rotate_audit_if_needed(
            audit_path,
            max_bytes=max_bytes,
            retention_days=retention_days,
            max_archives=max_archives,
        )
        audit_rec: dict[str, object] = {**entry, "prev_sha256": prev_hash}
        audit_rec["entry_sha256"] = canonical_entry_hash(audit_rec)
        with audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(audit_rec) + "\n")
        all_entries = read_ledger(ledger_path, limit=200, role=None)
        same_role = [e for e in all_entries if e.get("role") == role][:19]
        other_roles = [e for e in all_entries if e.get("role") != role]
        trimmed = [*list(reversed(other_roles + same_role)), entry]
        ledger_path.write_text("\n".join(json.dumps(e) for e in trimmed) + "\n", encoding="utf-8")
