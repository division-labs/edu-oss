"""Tamper-evident SHA-256 hash-chained AI query audit ledger and rolling UI history."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path


@contextlib.contextmanager
def _audit_file_lock(audit_path: Path, thread_lock: threading.Lock) -> Iterator[None]:
    """Serialize audit rotation, hashing, and appends across threads and worker processes."""
    lock_path = audit_path.with_name(f"{audit_path.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with thread_lock, lock_path.open("a+", encoding="utf-8") as lock_fh:
        if os.name != "nt":
            import fcntl

            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        else:
            yield


def _anchor_path(audit_path: Path) -> Path:
    return audit_path.with_name(f"{audit_path.stem}.anchor.json")


def _resolve_audit_hash_alg() -> str:
    """Resolve active audit hash algorithm via centralized `scripts/crypto_policy.py` (default: sha256)."""
    profile = os.getenv("EDUOSS_CRYPTO_PROFILE", "classical_modern").strip().lower() or "classical_modern"
    try:
        from crypto_policy import resolve_crypto_policy  # type: ignore[import-not-found]

        return str(resolve_crypto_policy(profile).audit_hash_algorithm)
    except (ImportError, ValueError):
        return "sha384" if profile in {"pqc_hybrid", "pqc_strict"} else "sha256"


def _digest_bytes(payload: bytes, alg: str | None = None) -> str:
    chosen = alg or _resolve_audit_hash_alg()
    if chosen == "sha384":
        return hashlib.sha384(payload).hexdigest()
    return hashlib.sha256(payload).hexdigest()


def canonical_entry_hash(entry_without_sig: dict[str, object], alg: str | None = None) -> str:
    """Compute canonical cryptographic hex digest over sorted compact JSON fields."""
    payload = json.dumps(entry_without_sig, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _digest_bytes(payload, alg=alg)


def last_audit_hash(audit_path: Path) -> str:
    """Return the latest SHA-256 entry signature in `audit_path`, or `GENESIS`."""
    if not audit_path.exists():
        return "GENESIS"
    lines = [ln for ln in audit_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        return "GENESIS"
    tail = lines[-1]
    try:
        last = json.loads(tail)
    except json.JSONDecodeError as exc:
        if tail.lstrip().startswith("{"):
            raise ValueError(f"Corrupt JSON tail in audit log {audit_path}") from exc
        return hashlib.sha256(tail.encode("utf-8")).hexdigest()
    if isinstance(last, dict) and isinstance(last.get("entry_sha256"), str):
        return str(last["entry_sha256"])
    return hashlib.sha256(tail.encode("utf-8")).hexdigest()


def _last_entry_hash_in_file(fpath: Path) -> str | None:
    lines = [ln for ln in fpath.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        return None
    tail = lines[-1]
    try:
        rec = json.loads(tail)
    except json.JSONDecodeError:
        return None
    if isinstance(rec, dict) and isinstance(rec.get("entry_sha256"), str):
        return str(rec["entry_sha256"])
    return hashlib.sha256(tail.encode("utf-8")).hexdigest()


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
    pruned_paths: list[Path] = []
    for arc in archives:
        mtime = datetime.fromtimestamp(arc.stat().st_mtime, tz=UTC)
        if mtime < cutoff:
            pruned_paths.append(arc)
        else:
            kept.append(arc)
    if len(kept) > max_archives:
        overflow = len(kept) - max_archives
        pruned_paths.extend(kept[:overflow])
        kept = kept[overflow:]

    # Record the final hash of the pruned prefix before unlinking so retained chain checks stay verifiable.
    last_pruned_hash: str | None = None
    for old_arc in pruned_paths:
        h = _last_entry_hash_in_file(old_arc)
        if h:
            last_pruned_hash = h
        old_arc.unlink(missing_ok=True)
    if last_pruned_hash is not None:
        _anchor_path(audit_path).write_text(
            json.dumps(
                {
                    "anchor_sha256": last_pruned_hash,
                    "pruned_at_utc": datetime.now(UTC).isoformat(),
                },
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
    return prev_hash


def verify_audit_chain(audit_path: Path) -> tuple[bool, int]:
    """Verify SHA-256 hash chaining across rotated archives and the active audit log."""
    files = sorted(audit_path.parent.glob(f"{audit_path.stem}.*{audit_path.suffix}"))
    if audit_path.exists():
        files.append(audit_path)
    if not files:
        return True, 0

    anchor_hash: str | None = None
    anchor_file = _anchor_path(audit_path)
    if anchor_file.is_file():
        try:
            anchor_obj = json.loads(anchor_file.read_text(encoding="utf-8"))
            if isinstance(anchor_obj, dict) and isinstance(anchor_obj.get("anchor_sha256"), str):
                anchor_hash = str(anchor_obj["anchor_sha256"])
        except json.JSONDecodeError:
            return False, 0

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
            sig = rec.pop("entry_sha256", None)
            if not chain_started and count == 0 and anchor_hash is not None and rec.get("prev_sha256") == anchor_hash:
                expected_prev = anchor_hash
            chain_started = True
            if rec.get("prev_sha256") != expected_prev:
                return False, count
            sig_str = str(sig or "")
            sig_alg = "sha384" if len(sig_str) == 96 else "sha256"
            if sig_str != canonical_entry_hash(rec, alg=sig_alg):
                return False, count
            expected_prev = sig_str
            count += 1
    return True, count


def read_ledger(
    ledger_path: Path,
    limit: int = 20,
    role: str | None = None,
    user_email: str | None = None,
) -> list[dict[str, object]]:
    r"""Read recent UI ledger entries optionally filtered by `(user_email, role)`."""
    if not ledger_path.exists():
        return []
    norm_email = user_email.strip().lower() if user_email else ""
    lines = [ln for ln in ledger_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    entries: list[dict[str, object]] = []
    for ln in lines:
        try:
            item = dict(json.loads(ln))
        except json.JSONDecodeError:
            continue
        if role is not None and item.get("role") != role:
            continue
        if norm_email:
            item_email = str(item.get("user_email") or "").strip().lower()
            if item_email != norm_email:
                continue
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
    r"""Append an audited query entry to the hash-chained audit file and per-(user, role) UI ledger."""
    role = str(entry.get("role", default_role))
    user_email = str(entry.get("user_email") or "").strip().lower()
    with _audit_file_lock(audit_path, lock):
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
        all_entries = read_ledger(ledger_path, limit=500, role=None)
        same_bucket = [
            e
            for e in all_entries
            if e.get("role") == role and str(e.get("user_email") or "").strip().lower() == user_email
        ][:19]
        other_buckets = [
            e
            for e in all_entries
            if not (e.get("role") == role and str(e.get("user_email") or "").strip().lower() == user_email)
        ]
        trimmed = [*list(reversed(other_buckets + same_bucket)), entry]
        ledger_path.write_text("\n".join(json.dumps(e) for e in trimmed) + "\n", encoding="utf-8")
