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
    """Authenticate to Apache Superset `/api/v1/security/login` and return the JWT access token."""
    post = session.post if session is not None else requests.post
    resp = post(
        f"{base_url.rstrip('/')}/api/v1/security/login",
        json={
            "username": username,
            "password": password,
            "provider": "db",
            "refresh": True,
        },
        timeout=timeout,
    )
    if raise_for_status:
        resp.raise_for_status()
    elif not resp.ok:
        return ""
    return str(resp.json().get("access_token") or "")


def login_openmetadata(
    base_url: str,
    password: str,
    *,
    emails: Sequence[str] = OPENMETADATA_DEFAULT_ADMIN_EMAILS,
    session: requests.Session | None = None,
    timeout: int = 10,
) -> dict[str, object]:
    """Authenticate to OpenMetadata `/api/v1/users/login` across candidate admin emails."""
    post = session.post if session is not None else requests.post
    pw_b64 = base64.b64encode(password.encode("utf-8")).decode("ascii")
    candidates = list(dict.fromkeys(e.strip() for e in emails if e and e.strip()))
    for email in candidates:
        resp = post(
            f"{base_url.rstrip('/')}/api/v1/users/login",
            json={"email": email, "password": pw_b64},
            timeout=timeout,
        )
        if resp.ok:
            payload = resp.json()
            if isinstance(payload, dict) and payload.get("accessToken"):
                return dict(payload)
    return {}
