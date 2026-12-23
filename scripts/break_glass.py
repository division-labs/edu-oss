#!/usr/bin/env python3
"""SSH/local-operator break-glass recovery tool for IdP outages (`make break-glass`, #139)."""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import platform
import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def issue_break_glass_session(
    *,
    reason: str,
    ttl_minutes: int = 15,
    audit_path: Path | None = None,
    token_out_path: Path | None = None,
) -> dict[str, object]:
    r"""Generate a time-limited break-glass token hash and record an immutable audit ledger event.

    Args:
        reason: Incident or IdP outage justification (minimum 8 characters).
        ttl_minutes: Token validity window in minutes (``1``..``60``).
        audit_path: Optional override path for the JSONL audit ledger file.
        token_out_path: Optional file path to write the SHA-256 token metadata (mode ``0600``).

    Returns:
        Audit record dictionary enriched with plaintext ``break_glass_token`` and ``audit_file``.

    Raises:
        ValueError: If ``reason`` is shorter than 8 chars or ``ttl_minutes`` is outside ``1..60``.
    """
    # Validate mandatory incident justification length and bounded TTL window.
    if not reason.strip() or len(reason.strip()) < 8:
        raise ValueError("Break-glass recovery requires an explicit --reason (>= 8 chars) for CISO auditability.")
    if not (1 <= ttl_minutes <= 60):
        raise ValueError("ttl_minutes must be between 1 and 60.")

    # Mint 256-bit CSPRNG token and store ONLY its SHA-256 digest in the audit ledger.
    raw_token = secrets.token_urlsafe(32)
    token_sha256 = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    # Compute issuance/expiration UTC timestamps and local OS operator identity.
    now_utc = datetime.now(UTC)
    expires_utc = now_utc + timedelta(minutes=ttl_minutes)
    operator = getpass.getuser()

    # Append immutable JSONL audit record before returning plaintext token to operator.
    resolved_audit = audit_path or (REPO_ROOT / "data" / "exports" / "break_glass_audit.jsonl")
    resolved_audit.parent.mkdir(parents=True, exist_ok=True)
    # Build immutable JSONL audit record with reason and SHA-256 token digest.
    record = {
        "timestamp_utc": now_utc.isoformat(),
        # Store UTC expiration timestamp and operator username.
        "expires_at_utc": expires_utc.isoformat(),
        # Capture OS user, hostname, incident justification, and token SHA-256 hash.
        "operator": operator,
        "host": platform.node(),
        "reason": reason.strip(),
        # Record hashed token digest and `issued` lifecycle state.
        "token_sha256": token_sha256,
        "status": "issued",
    }
    # Append JSON line atomically onto break-glass ledger.
    with resolved_audit.open("a", encoding="utf-8") as fh:
        # Enforce owner-only `0600` permissions on POSIX hosts.
        if os.name != "nt":
            import fcntl

            # Acquire exclusive flock, enforce 0600 mode, flush JSON line, and unlock.
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                os.chmod(resolved_audit, 0o600)
                fh.write(json.dumps(record) + "\n")
                # Flush buffered ledger entry before releasing advisory flock.
                fh.flush()
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        else:
            fh.write(json.dumps(record) + "\n")

    # Optionally persist public token metadata (hash + expiry) with owner-only permissions.
    if token_out_path is not None:
        token_out_path.parent.mkdir(parents=True, exist_ok=True)
        # Serialize only the hash, expiry, and operator so the plaintext token is never written to disk.
        payload = (
            json.dumps(
                {
                    "token_sha256": token_sha256,
                    # Persist expiry and operator alongside the digest for verification scripts.
                    "expires_at_utc": expires_utc.isoformat(),
                    "operator": operator,
                },
                indent=2,
            )
            + "\n"
        )
        # Create `token_out_path` atomically with `0o600` mode on POSIX hosts.
        if os.name != "nt":
            # Open with O_CREAT|O_TRUNC|0o600 so token metadata is never world-readable.
            fd = os.open(token_out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as tfh:
                tfh.write(payload)
            os.chmod(token_out_path, 0o600)
        else:
            # Windows fallback writes owner-scoped file directly.
            token_out_path.write_text(payload, encoding="utf-8")

    # Return audit metadata plus one-time plaintext break-glass token.
    return {
        **record,
        "break_glass_token": raw_token,
        "audit_file": str(resolved_audit),
    }


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, enforce ``--confirm``, and print break-glass token details.

    Args:
        argv: Optional CLI argument vector (defaults to ``sys.argv[1:]``).

    Returns:
        Exit code ``0`` on issuance, or ``1`` if unconfirmed or invalid arguments.
    """
    # Require explicit `--confirm`, `--reason`, and bounded `--ttl-minutes` flags.
    parser = argparse.ArgumentParser(description="Issue an audited local break-glass emergency token.")
    parser.add_argument("--confirm", action="store_true", help="Confirm local break-glass activation")
    parser.add_argument("--reason", required=True, help="Incident / IdP outage justification (>= 8 chars)")
    # Parse bounded TTL flag (default 15 minutes) and evaluate CLI args.
    parser.add_argument("--ttl-minutes", type=int, default=15, help="Token validity window (1-60 minutes)")
    args = parser.parse_args(argv)
    # Refuse unconfirmed invocations to avoid accidental emergency token generation.
    if not args.confirm:
        print("Refusing break-glass issuance without --confirm.", file=sys.stderr)
        return 1
    # Issue audited break-glass session and exit non-zero on validation failure.
    try:
        res = issue_break_glass_session(reason=args.reason, ttl_minutes=args.ttl_minutes)
    except ValueError as exc:
        print(f"[break-glass] ERROR: {exc}", file=sys.stderr)
        return 1
    # Print one-time token and audit ledger path to operator terminal.
    print(f"[break-glass] Audited emergency session issued (expires {res['expires_at_utc']}):")
    print(f"  Operator : {res['operator']}")
    print(f"  Token    : {res['break_glass_token']}")
    # Display JSONL audit file location and exit cleanly.
    print(f"  Audit    : {res['audit_file']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
