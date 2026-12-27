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
    """Require HTTPS for external OpenMetadata hosts; allow HTTP only for loopback or internal service DNS."""
    cleaned = raw_host.strip().rstrip("/")
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "http" and host not in {"127.0.0.1", "localhost", "::1", "openmetadata-server"}:
        raise ValueError(
            f"Refusing plaintext HTTP OpenMetadata URL for non-local host {host!r}; configure https://."
        )
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported OpenMetadata URL scheme in {cleaned!r}; expected http or https.")
    return f"{cleaned}/api/v1"


OM_SESSION = requests.Session()
_OM_ADAPTER = HTTPAdapter(pool_connections=16, pool_maxsize=16)
OM_SESSION.mount("http://", _OM_ADAPTER)
OM_SESSION.mount("https://", _OM_ADAPTER)
OM_BASE = validate_om_base_url(os.getenv("OPENMETADATA_HOST", "http://127.0.0.1:8585"))


def resolve_om_bot_token() -> str:
    """Resolve OpenMetadata ingestion bot JWT from OM_BOT_JWT_TOKEN_FILE or OM_BOT_JWT_TOKEN."""
    return get_secret("OM_BOT_JWT_TOKEN", "")


def om_login(om_base: str | None = None) -> dict[str, str]:
    """Authenticate via OIDC/ingestion bot JWT when configured, falling back to basic auth in demo/dev."""
    base = om_base or OM_BASE
    bot_token = resolve_om_bot_token()
    if bot_token:
        return {"Authorization": f"Bearer {bot_token}", "Content-Type": "application/json"}
    auth_provider = os.getenv("OM_AUTH_PROVIDER", "basic").strip().lower()
    if auth_provider != "basic":
        raise RuntimeError(
            "OM_AUTH_PROVIDER != 'basic' requires OM_BOT_JWT_TOKEN (or OM_BOT_JWT_TOKEN_FILE) for automated sync."
        )
    om_pw = get_secret("OM_ADMIN_PASSWORD", "") or get_secret("OPENMETADATA_ADMIN_PASSWORD", "admin")
    pw_b64 = base64.b64encode(om_pw.encode("utf-8")).decode()
    explicit_email = os.getenv("OM_ADMIN_EMAIL", "").strip()
    principal_domain = os.getenv("OM_PRINCIPAL_DOMAIN", "").strip()
    candidates = [
        e
        for e in (
            explicit_email,
            "admin@open-metadata.org",
            f"admin@{principal_domain}" if principal_domain else "",
            "admin@localhost",
            "admin@eduoss.local",
        )
        if e
    ]
    last_resp: requests.Response | None = None
    for email in dict.fromkeys(candidates):
        resp = OM_SESSION.post(
            f"{base}/users/login",
            json={"email": email, "password": pw_b64},
            timeout=15,
        )
        if resp.ok:
            token = resp.json()["accessToken"]
            return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        last_resp = resp
    assert last_resp is not None
    last_resp.raise_for_status()
    raise RuntimeError("OpenMetadata login failed")


def harden_openmetadata_standup_admin(headers: dict[str, str], om_base: str | None = None) -> bool:
    """Deactivate/remove the default basic-auth admin@open-metadata.org user in OIDC standup mode."""
    base = om_base or OM_BASE
    env_mode = os.getenv("EDUOSS_ENV", "demo").strip().lower()
    sec_profile = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if env_mode == "production" else "demo").strip().lower()
    auth_provider = os.getenv("OM_AUTH_PROVIDER", "basic").strip().lower()
    if (env_mode != "production" and sec_profile != "standup") or auth_provider == "basic":
        return False
    resp = OM_SESSION.get(f"{base}/users/name/admin", headers=headers, timeout=15)
    if resp.status_code != 200:
        return False
    uid = resp.json().get("id")
    if not uid:
        return False
    del_resp = OM_SESSION.delete(f"{base}/users/{uid}", params={"hardDelete": "true"}, headers=headers, timeout=15)
    del_resp.raise_for_status()
    return True


def om_put(
    headers: dict[str, str],
    path: str,
    payload: Mapping[str, Any],
    om_base: str | None = None,
) -> dict[str, Any]:
    """Idempotent OpenMetadata PUT helper with contextual HTTP error reporting."""
    base = om_base or OM_BASE
    json_payload: dict[str, Any] = dict(payload)
    resp = OM_SESSION.put(f"{base}{path}", headers=headers, json=json_payload, timeout=20)
    if not resp.ok:
        raise requests.HTTPError(
            f"{resp.status_code} Error for PUT {base}{path}: {resp.text[:500]}",
            response=resp,
        )
    return resp.json() if resp.text.strip() else {}


def put_test_case_result(
    headers: dict[str, str],
    tc_fqn: str,
    payload: Mapping[str, Any],
    om_base: str | None = None,
) -> None:
    """Publish a Data Quality testCaseResult, ignoring idempotent 409 timestamp collisions."""
    base = om_base or OM_BASE
    json_payload: dict[str, Any] = dict(payload)
    resp = OM_SESSION.put(
        f"{base}/dataQuality/testCases/{tc_fqn}/testCaseResult",
        headers=headers,
        json=json_payload,
        timeout=15,
    )
    if resp.status_code == 409:
        return
    if not resp.ok:
        raise requests.HTTPError(
            f"{resp.status_code} Error for PUT testCaseResult ({tc_fqn}): {resp.text[:500]}",
            response=resp,
        )
