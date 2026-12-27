"""Shared OpenMetadata 1.5.10 pooled HTTP session, TLS URL validation, and auth helpers (#221)."""

from __future__ import annotations

import base64
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter

REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = str(REPO_ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from runtime_secrets import get_secret


def validate_om_base_url(raw_host: str) -> str:
    """Require HTTPS for external OpenMetadata hosts; allow HTTP only for loopback or internal service DNS.

    Args:
        raw_host: Configured ``OPENMETADATA_HOST`` origin URL string.

    Returns:
        Validated OpenMetadata API v1 base URL ending in ``/api/v1``.

    Raises:
        ValueError: If ``raw_host`` uses an unsupported scheme or non-local plaintext HTTP.
    """
    # Strip trailing slashes and parse scheme + normalized hostname.
    cleaned = raw_host.strip().rstrip("/")
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    # Reject plaintext HTTP outside loopback or internal Compose service DNS.
    if parsed.scheme == "http" and host not in {"127.0.0.1", "localhost", "::1", "openmetadata-server"}:
        raise ValueError(
            f"Refusing plaintext HTTP OpenMetadata URL for non-local host {host!r}; configure https://."
        )
    # Require either http or https URL scheme before returning `/api/v1` base.
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported OpenMetadata URL scheme in {cleaned!r}; expected http or https.")
    return f"{cleaned}/api/v1"


# Mount shared connection-pooled HTTPAdapter for all OpenMetadata REST calls.
OM_SESSION = requests.Session()
_OM_ADAPTER = HTTPAdapter(pool_connections=16, pool_maxsize=16)
OM_SESSION.mount("http://", _OM_ADAPTER)
OM_SESSION.mount("https://", _OM_ADAPTER)
OM_BASE = validate_om_base_url(os.getenv("OPENMETADATA_HOST", "http://127.0.0.1:8585"))


def resolve_om_bot_token() -> str:
    """Resolve OpenMetadata ingestion bot JWT from ``OM_BOT_JWT_TOKEN_FILE`` or ``OM_BOT_JWT_TOKEN``.

    Returns:
        Bearer JWT token string, or empty string when unconfigured.
    """
    return get_secret("OM_BOT_JWT_TOKEN", "")


def om_login(om_base: str | None = None) -> dict[str, str]:
    """Authenticate via OIDC/ingestion bot JWT when configured, falling back to basic auth in demo/dev.

    Args:
        om_base: Optional override for the OpenMetadata ``/api/v1`` base URL.

    Returns:
        HTTP header dict containing ``Authorization: Bearer ...`` and ``Content-Type``.

    Raises:
        RuntimeError: If non-basic OIDC mode lacks a bot token or all login candidates fail.
    """
    # Prefer static ingestion-bot JWT over interactive password login when present.
    base = om_base or OM_BASE
    bot_token = resolve_om_bot_token()
    if bot_token:
        return {"Authorization": f"Bearer {bot_token}", "Content-Type": "application/json"}
    # Fail closed when non-basic auth provider lacks an ingestion bot JWT.
    auth_provider = os.getenv("OM_AUTH_PROVIDER", "basic").strip().lower()
    if auth_provider != "basic":
        raise RuntimeError(
            "OM_AUTH_PROVIDER != 'basic' requires OM_BOT_JWT_TOKEN (or OM_BOT_JWT_TOKEN_FILE) for automated sync."
        )
    # Base64-encode OpenMetadata admin password as required by `/users/login`.
    om_pw = get_secret("OM_ADMIN_PASSWORD", "") or get_secret("OPENMETADATA_ADMIN_PASSWORD", "admin")
    pw_b64 = base64.b64encode(om_pw.encode("utf-8")).decode()
    explicit_email = os.getenv("OM_ADMIN_EMAIL", "").strip()
    principal_domain = os.getenv("OM_PRINCIPAL_DOMAIN", "").strip()
    # Build deduplicated list of candidate admin principal emails.
    candidates = [
        e
        for e in (
            # Prioritize explicit `OM_ADMIN_EMAIL`, then default OpenMetadata admin principal.
            explicit_email,
            "admin@open-metadata.org",
            # Include custom principal domain and local deployment fallbacks.
            f"admin@{principal_domain}" if principal_domain else "",
            "admin@localhost",
            "admin@eduoss.local",
        )
        # Filter out blank env overrides before probing `/users/login`.
        if e
    ]
    # Probe each candidate email until OpenMetadata issues an accessToken.
    last_resp: requests.Response | None = None
    for email in dict.fromkeys(candidates):
        # Post base64-encoded credentials per OpenMetadata basic login contract.
        resp = OM_SESSION.post(
            f"{base}/users/login",
            json={"email": email, "password": pw_b64},
            timeout=15,
        )
        # Return Bearer headers on first successful authentication response.
        if resp.ok:
            token = resp.json()["accessToken"]
            return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        last_resp = resp
    # Raise the final HTTP failure if every admin email candidate failed.
    assert last_resp is not None
    last_resp.raise_for_status()
    raise RuntimeError("OpenMetadata login failed")


def harden_openmetadata_standup_admin(headers: dict[str, str], om_base: str | None = None) -> bool:
    """Deactivate/remove the default basic-auth ``admin@open-metadata.org`` user in OIDC standup mode.

    Args:
        headers: Authenticated OpenMetadata REST request headers.
        om_base: Optional override for the OpenMetadata ``/api/v1`` base URL.

    Returns:
        ``True`` if the legacy basic-auth admin user was hard-deleted, else ``False``.
    """
    # Skip removal outside OIDC standup/production mode.
    base = om_base or OM_BASE
    env_mode = os.getenv("EDUOSS_ENV", "demo").strip().lower()
    sec_profile = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if env_mode == "production" else "demo").strip().lower()
    auth_provider = os.getenv("OM_AUTH_PROVIDER", "basic").strip().lower()
    # Return early when still running in basic-auth or non-standup mode.
    if (env_mode != "production" and sec_profile != "standup") or auth_provider == "basic":
        return False
    # Look up legacy `admin` user record by name before issuing hardDelete.
    resp = OM_SESSION.get(f"{base}/users/name/admin", headers=headers, timeout=15)
    if resp.status_code != 200:
        return False
    # Extract user UUID and verify non-empty before hard-delete.
    uid = resp.json().get("id")
    if not uid:
        return False
    # Permanently remove the default basic-auth admin account.
    del_resp = OM_SESSION.delete(f"{base}/users/{uid}", params={"hardDelete": "true"}, headers=headers, timeout=15)
    del_resp.raise_for_status()
    return True


def om_put(
    headers: dict[str, str],
    path: str,
    payload: Mapping[str, Any],
    om_base: str | None = None,
) -> dict[str, Any]:
    """Idempotent OpenMetadata PUT helper with contextual HTTP error reporting.

    Args:
        headers: Authenticated OpenMetadata REST request headers.
        path: API sub-path relative to ``/api/v1`` (for example ``"/tables"``).
        payload: JSON-serializable entity payload mapping.
        om_base: Optional override for the OpenMetadata ``/api/v1`` base URL.

    Returns:
        Decoded JSON response dictionary (or empty dict when body is blank).

    Raises:
        requests.HTTPError: When OpenMetadata returns a non-2xx HTTP status.
    """
    # Execute pooled PUT request against target OpenMetadata endpoint.
    base = om_base or OM_BASE
    json_payload: dict[str, Any] = dict(payload)
    resp = OM_SESSION.put(f"{base}{path}", headers=headers, json=json_payload, timeout=20)
    # Surface truncated server diagnostics on HTTP error responses.
    if not resp.ok:
        raise requests.HTTPError(
            f"{resp.status_code} Error for PUT {base}{path}: {resp.text[:500]}",
            response=resp,
        )
    # Return empty dict for 204/empty-body PUT acknowledgements.
    return resp.json() if resp.text.strip() else {}


def put_test_case_result(
    headers: dict[str, str],
    tc_fqn: str,
    payload: Mapping[str, Any],
    om_base: str | None = None,
) -> None:
    """Publish a Data Quality ``testCaseResult``, ignoring idempotent 409 timestamp collisions.

    Args:
        headers: Authenticated OpenMetadata REST request headers.
        tc_fqn: Fully qualified OpenMetadata test case identifier.
        payload: Test case result payload containing ``timestamp`` and ``testCaseStatus``.
        om_base: Optional override for the OpenMetadata ``/api/v1`` base URL.

    Raises:
        requests.HTTPError: On non-409 failure responses from OpenMetadata.
    """
    # Submit testCaseResult payload for `tc_fqn`.
    base = om_base or OM_BASE
    json_payload: dict[str, Any] = dict(payload)
    # Issue idempotent PUT to attach the latest DQ result timestamp on the test case.
    resp = OM_SESSION.put(
        f"{base}/dataQuality/testCases/{tc_fqn}/testCaseResult",
        headers=headers,
        # Send JSON result payload with bounded timeout so DQ sync cannot stall.
        json=json_payload,
        timeout=15,
    )
    # Ignore 409 timestamp collisions on idempotent re-runs.
    if resp.status_code == 409:
        return
    # Raise contextual HTTP errors for non-conflict failures (e.g., 400/403/500).
    if not resp.ok:
        raise requests.HTTPError(
            f"{resp.status_code} Error for PUT testCaseResult ({tc_fqn}): {resp.text[:500]}",
            response=resp,
        )
