"""Shared REST authentication helpers for EduOSS Superset and OpenMetadata consoles."""

from __future__ import annotations

import base64
from collections.abc import Sequence

import requests

OPENMETADATA_DEFAULT_ADMIN_EMAILS: tuple[str, ...] = (
    "admin@open-metadata.org",
    "admin@localhost",
    "admin@eduoss.local",
)


def login_superset(
    base_url: str,
    username: str,
    password: str,
    *,
    session: requests.Session | None = None,
    timeout: int = 30,
    raise_for_status: bool = False,
) -> str:
    """Authenticate to Apache Superset ``/api/v1/security/login`` and return the JWT access token.

    Args:
        base_url: Superset HTTP base URL.
        username: Database auth username.
        password: Database auth password.
        session: Optional ``requests.Session`` to receive session cookies.
        timeout: Request timeout in seconds.
        raise_for_status: When ``True``, raise ``HTTPError`` on non-2xx responses.

    Returns:
        Bearer JWT access token string, or empty string when login fails and ``raise_for_status`` is ``False``.
    """
    # Use caller-supplied session when provided so Superset CSRF cookies stay bound.
    post = session.post if session is not None else requests.post
    # Submit DB-provider credentials with refresh token enabled.
    resp = post(
        f"{base_url.rstrip('/')}/api/v1/security/login",
        # Include `provider="db"` and `refresh=True` per Superset REST v1 login schema.
        json={
            "username": username,
            "password": password,
            "provider": "db",
            # Request refresh token alongside the short-lived Bearer access token.
            "refresh": True,
        },
        timeout=timeout,
    )
    # Propagate HTTP errors only when caller explicitly opts into strict mode.
    if raise_for_status:
        resp.raise_for_status()
    elif not resp.ok:
        return ""
    # Extract and normalize the JWT access token from the JSON envelope.
    return str(resp.json().get("access_token") or "")


def login_openmetadata(
    base_url: str,
    password: str,
    *,
    emails: Sequence[str] = OPENMETADATA_DEFAULT_ADMIN_EMAILS,
    session: requests.Session | None = None,
    timeout: int = 10,
) -> dict[str, object]:
    """Authenticate to OpenMetadata ``/api/v1/users/login`` across candidate admin emails.

    Args:
        base_url: OpenMetadata API base URL.
        password: Plaintext password (base64-encoded per OpenMetadata login spec).
        emails: Ordered candidate admin email addresses to try.
        session: Optional ``requests.Session`` for connection reuse.
        timeout: Request timeout in seconds.

    Returns:
        Parsed JSON token dictionary containing ``accessToken`` on success, or empty dict on failure.
    """
    # Encode password as ASCII base64 per OpenMetadata v1 basic-login contract.
    post = session.post if session is not None else requests.post
    pw_b64 = base64.b64encode(password.encode("utf-8")).decode("ascii")
    # Deduplicate candidate emails while preserving caller priority order.
    candidates = list(dict.fromkeys(e.strip() for e in emails if e and e.strip()))
    for email in candidates:
        # Attempt OpenMetadata basic-auth login with the base64-encoded password.
        resp = post(
            f"{base_url.rstrip('/')}/api/v1/users/login",
            json={"email": email, "password": pw_b64},
            timeout=timeout,
        )
        # Return immediately on the first candidate email that yields a JWT access token.
        if resp.ok:
            payload = resp.json()
            if isinstance(payload, dict) and payload.get("accessToken"):
                return dict(payload)
    # Return empty dict when no candidate admin account authenticated successfully.
    return {}
