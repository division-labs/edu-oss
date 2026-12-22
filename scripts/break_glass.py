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
    r"""Generate a time-limited break-glass token hash and record an immutable audit ledger event."""
    if not reason.strip() or len(reason.strip()) < 8:
        raise ValueError("Break-glass recovery requires an explicit --reason (>= 8 chars) for CISO auditability.")
    if not (1 <= ttl_minutes <= 60):
        raise ValueError("ttl_minutes must be between 1 and 60.")

    raw_token = secrets.token_urlsafe(32)
    token_sha256 = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    now_utc = datetime.now(UTC)
    expires_utc = now_utc + timedelta(minutes=ttl_minutes)
    operator = getpass.getuser()

    resolved_audit = audit_path or (REPO_ROOT / "data" / "exports" / "break_glass_audit.jsonl")
    resolved_audit.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp_utc": now_utc.isoformat(),
        "expires_at_utc": expires_utc.isoformat(),
        "operator": operator,
        "host": platform.node(),
        "reason": reason.strip(),
        "token_sha256": token_sha256,
        "status": "issued",
    }
    with resolved_audit.open("a", encoding="utf-8") as fh:
        if os.name != "nt":
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                os.chmod(resolved_audit, 0o600)
                fh.write(json.dumps(record) + "\n")
                fh.flush()
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        else:
            fh.write(json.dumps(record) + "\n")

    if token_out_path is not None:
        token_out_path.parent.mkdir(parents=True, exist_ok=True)
        payload = (
            json.dumps(
                {
                    "token_sha256": token_sha256,
                    "expires_at_utc": expires_utc.isoformat(),
                    "operator": operator,
                },
                indent=2,
            )
            + "\n"
        )
        if os.name != "nt":
            fd = os.open(token_out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as tfh:
                tfh.write(payload)
            os.chmod(token_out_path, 0o600)
        else:
            token_out_path.write_text(payload, encoding="utf-8")

    return {
        **record,
        "break_glass_token": raw_token,
        "audit_file": str(resolved_audit),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Issue an audited local break-glass emergency token.")
    parser.add_argument("--confirm", action="store_true", help="Confirm local break-glass activation")
    parser.add_argument("--reason", required=True, help="Incident / IdP outage justification (>= 8 chars)")
    parser.add_argument("--ttl-minutes", type=int, default=15, help="Token validity window (1-60 minutes)")
    args = parser.parse_args(argv)
    if not args.confirm:
        print("Refusing break-glass issuance without --confirm.", file=sys.stderr)
        return 1
    try:
        res = issue_break_glass_session(reason=args.reason, ttl_minutes=args.ttl_minutes)
    except ValueError as exc:
        print(f"[break-glass] ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"[break-glass] Audited emergency session issued (expires {res['expires_at_utc']}):")
    print(f"  Operator : {res['operator']}")
    print(f"  Token    : {res['break_glass_token']}")
    print(f"  Audit    : {res['audit_file']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
