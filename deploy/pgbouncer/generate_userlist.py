#!/usr/bin/env python3
r"""Generate SCRAM-SHA-256 hashed PgBouncer userlist.txt entries (Issue #20)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from pathlib import Path


def format_scram_sha256(password: str, salt: bytes | None = None, iterations: int = 4096) -> str:
    r"""Build a PostgreSQL/PgBouncer compatible SCRAM-SHA-256 verifier string.

    Args:
        password: Raw plaintext password to derive the SCRAM verifier from.
        salt: Optional deterministic 16-byte salt (random CSPRNG when omitted).
        iterations: PBKDF2-HMAC-SHA256 iteration count (default ``4096``).

    Returns:
        PgBouncer-compatible ``SCRAM-SHA-256$<iter>:<salt>$<stored>:<server>`` string.

    Raises:
        ValueError: If ``password`` is empty.
    """
    if not password:
        raise ValueError("Password must be non-empty.")
    # Derive PBKDF2-HMAC-SHA256 salted password digest using CSPRNG or caller salt.
    salt_bytes = secrets.token_bytes(16) if salt is None else salt
    salted_pw = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_bytes, iterations, dklen=32)
    # Compute RFC 5802 ClientKey, StoredKey, and ServerKey digests from SaltedPassword.
    client_key = hmac.new(salted_pw, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted_pw, b"Server Key", hashlib.sha256).digest()

    # Base64-encode salt and key digests into PostgreSQL `userlist.txt` verifier format.
    b64_salt = base64.b64encode(salt_bytes).decode("ascii")
    b64_stored = base64.b64encode(stored_key).decode("ascii")
    b64_server = base64.b64encode(server_key).decode("ascii")
    return f"SCRAM-SHA-256${iterations}:{b64_salt}${b64_stored}:{b64_server}"


def render_userlist(users: dict[str, str]) -> str:
    r"""Render quoted PgBouncer ``userlist.txt`` lines using SCRAM-SHA-256 hashes (no plaintext).

    Args:
        users: Mapping of database role names to plaintext passwords.

    Returns:
        Newline-terminated PgBouncer ``userlist.txt`` file content.
    """
    # Format each `"username" "SCRAM-SHA-256$..."` line with zero plaintext secrets.
    lines: list[str] = []
    for username, password in users.items():
        # Derive randomized salted SCRAM verifier and quote both fields.
        verifier = format_scram_sha256(password)
        lines.append(f'"{username}" "{verifier}"')
    return "\n".join(lines) + "\n"


def main() -> int:
    """Read SIS DB credentials from secret file or env and print PgBouncer ``userlist.txt``.

    Returns:
        Process exit code ``0``.
    """
    # Prefer mounted Docker secret file over fallback env password when present.
    user = os.getenv("SIS_POSTGRES_USER", "sis_admin")
    eduoss_env = os.getenv("EDUOSS_ENV", "demo").strip().lower()
    pw_file = os.getenv("SIS_POSTGRES_PASSWORD_FILE", "").strip()
    # Fail closed if *_FILE points to a missing or empty secret file.
    if pw_file:
        p = Path(pw_file)
        if not p.is_file():
            raise FileNotFoundError(f"SIS_POSTGRES_PASSWORD_FILE points to missing file: {pw_file}")
        # Read stripped secret text and reject empty mounted files.
        pw = p.read_text(encoding="utf-8").strip()
        if not pw:
            raise ValueError(f"SIS_POSTGRES_PASSWORD_FILE is empty: {pw_file}")
    else:
        # Refuse empty passwords in production; allow dev default only in non-prod.
        default_pw = "" if eduoss_env == "production" else "change_me_local_oltp"
        pw = os.getenv("SIS_POSTGRES_PASSWORD", default_pw).strip()
        if not pw:
            raise ValueError("SIS_POSTGRES_PASSWORD or SIS_POSTGRES_PASSWORD_FILE must be non-empty.")
    # Write rendered userlist entry directly to stdout for entrypoint redirection.
    print(render_userlist({user: pw}), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
