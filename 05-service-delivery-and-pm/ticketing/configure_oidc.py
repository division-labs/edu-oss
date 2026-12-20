"""Configure Frappe Helpdesk native OIDC Social Login Key with .well-known discovery & group sync (#139)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv()


def _resolve_secret(key: str, default: str = "") -> str:
    fp = os.getenv(f"{key}_FILE", "").strip()
    if fp and Path(fp).is_file():
        return Path(fp).read_text(encoding="utf-8").strip()
    return os.getenv(key, default).strip()

DEFAULT_FRAPPE_GROUP_ROLE_MAP: dict[str, list[str]] = {
    "eduoss-admin": ["System Manager", "Agent Manager", "Agent"],
    "eduoss-ir-analyst": ["Agent Manager", "Agent"],
    "eduoss-provost": ["Customer"],
    "eduoss-dean-eng": ["Customer"],
}


def fetch_oidc_discovery(issuer_url: str, *, timeout: int = 10) -> dict[str, str]:
    """Fetch authorization_endpoint, token_endpoint, and userinfo_endpoint via OIDC Discovery."""
    base = issuer_url.rstrip("/")
    if not base.startswith("https://"):
        raise ValueError("OIDC issuer_url must use https://")
    disc_url = f"{base}/.well-known/openid-configuration"
    resp = requests.get(disc_url, timeout=timeout)
    resp.raise_for_status()
    doc = resp.json()
    return {
        "authorization_endpoint": str(doc["authorization_endpoint"]),
        "token_endpoint": str(doc["token_endpoint"]),
        "userinfo_endpoint": str(doc["userinfo_endpoint"]),
    }


def map_oidc_groups_to_frappe_roles(
    groups: list[str] | tuple[str, ...],
    group_role_map: dict[str, list[str]] | None = None,
) -> list[str]:
    """Resolve OIDC groups into deduplicated Frappe Helpdesk roles (defaulting to Customer)."""
    mapping = {k.strip().lower(): v for k, v in (group_role_map or DEFAULT_FRAPPE_GROUP_ROLE_MAP).items()}
    resolved: list[str] = []
    for grp in groups:
        for role in mapping.get(str(grp).strip().lower(), []):
            if role not in resolved:
                resolved.append(role)
    return resolved or ["Customer"]


def build_frappe_oidc_payload(
    issuer_url: str,
    client_id: str,
    client_secret: str,
    *,
    internal_dex_url: str | None = None,
    discovered_endpoints: dict[str, str] | None = None,
    discover: bool = False,
    group_claim: str = "groups",
) -> dict[str, object]:
    """Build a Frappe Social Login Key document via .well-known/openid-configuration or explicit endpoints."""
    base = issuer_url.rstrip("/")
    if not base.startswith("https://"):
        raise ValueError("OIDC issuer_url must use https://")
    endpoints = discovered_endpoints
    if endpoints is None and discover and not internal_dex_url:
        endpoints = fetch_oidc_discovery(base)

    if internal_dex_url:
        dex_internal = internal_dex_url.rstrip("/")
        auth_url = f"{base}/auth"
        token_url = f"{dex_internal}/token"
        userinfo_url = f"{dex_internal}/userinfo"
    elif endpoints:
        auth_url = str(endpoints["authorization_endpoint"])
        token_url = str(endpoints["token_endpoint"])
        userinfo_url = str(endpoints["userinfo_endpoint"])
    else:
        auth_url = f"{base}/protocol/openid-connect/auth"
        token_url = f"{base}/protocol/openid-connect/token"
        userinfo_url = f"{base}/protocol/openid-connect/userinfo"

    scopes = f"openid email profile {group_claim}".strip()
    return {
        "doctype": "Social Login Key",
        "provider_name": "EduOSS OIDC",
        "enable_social_login": 1,
        "social_login_provider": "Custom",
        "client_id": client_id,
        "client_secret": client_secret,
        "base_url": base,
        "authorize_url": auth_url,
        "access_token_url": token_url,
        "api_endpoint": userinfo_url,
        "redirect_url": "/api/method/frappe.integrations.oauth2_logins.custom/eduoss_oidc",
        "auth_url_data": json.dumps({"response_type": "code", "scope": scopes}),
        "user_id_property": "sub",
    }


def apply_frappe_oidc() -> None:
    env_mode = os.getenv("EDUOSS_ENV", "dev").strip().lower()
    if env_mode not in {"production", "demo", "sandbox"}:
        print("Skipping Frappe OIDC registration (EDUOSS_ENV not in {production, sandbox, demo}).")
        return

    frappe_url = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
    issuer_url = os.getenv("OIDC_ISSUER_URL", "").strip()
    client_id = os.getenv("OIDC_CLIENT_ID", "").strip()
    client_secret = _resolve_secret("OIDC_CLIENT_SECRET", "")
    group_claim = os.getenv("OIDC_GROUP_CLAIM", "groups").strip() or "groups"
    internal_dex = "http://dex:5556/dex" if env_mode == "demo" and issuer_url.rstrip("/").endswith("/dex") else None
    payload = build_frappe_oidc_payload(
        issuer_url,
        client_id,
        client_secret,
        internal_dex_url=internal_dex,
        discover=(internal_dex is None),
        group_claim=group_claim,
    )

    sess = requests.Session()
    sess.post(
        f"{frappe_url}/api/method/login",
        data={"usr": os.getenv("FRAPPE_USER", "Administrator"), "pwd": _resolve_secret("FRAPPE_PASSWORD", "admin")},
        timeout=20,
    ).raise_for_status()
    existing = sess.get(f"{frappe_url}/api/resource/Social Login Key/eduoss_oidc", timeout=15)
    if existing.status_code == 200:
        sess.put(f"{frappe_url}/api/resource/Social Login Key/eduoss_oidc", json=payload, timeout=15).raise_for_status()
    else:
        sess.post(f"{frappe_url}/api/resource/Social Login Key", json=payload, timeout=15).raise_for_status()
    if env_mode == "demo":
        chk = sess.get(f"{frappe_url}/api/resource/User/admin@eduoss.local", timeout=15)
        if chk.status_code != 200:
            sess.post(
                f"{frappe_url}/api/resource/User",
                json={
                    "email": "admin@eduoss.local",
                    "first_name": "Platform",
                    "last_name": "Admin",
                    "user_type": "System User",
                    "enabled": 1,
                    "send_welcome_email": 0,
                    "desk_theme": "Light",
                    "roles": [{"role": "Agent"}, {"role": "Agent Manager"}, {"role": "System Manager"}],
                },
                timeout=15,
            ).raise_for_status()
    print("Configured Frappe Helpdesk Social Login Key: EduOSS OIDC")


if __name__ == "__main__":
    try:
        apply_frappe_oidc()
    except (ValueError, requests.RequestException) as exc:
        print(f"Frappe OIDC configuration failed: {exc}", file=sys.stderr)
        sys.exit(1)
