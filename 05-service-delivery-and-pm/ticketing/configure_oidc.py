"""Configure Frappe Helpdesk native OIDC Social Login Key when EDUOSS_ENV=production (Issue #7)."""

from __future__ import annotations

import os
import sys

import requests
from dotenv import load_dotenv

load_dotenv()


def build_frappe_oidc_payload(
    issuer_url: str,
    client_id: str,
    client_secret: str,
    *,
    internal_dex_url: str | None = None,
) -> dict[str, object]:
    """Build a Frappe Social Login Key document from campus OIDC issuer metadata or embedded Dex."""
    base = issuer_url.rstrip("/")
    if not base.startswith("https://"):
        raise ValueError("OIDC issuer_url must use https://")
    if internal_dex_url:
        dex_internal = internal_dex_url.rstrip("/")
        auth_url = f"{base}/auth"
        token_url = f"{dex_internal}/token"
        userinfo_url = f"{dex_internal}/userinfo"
    else:
        auth_url = f"{base}/protocol/openid-connect/auth"
        token_url = f"{base}/protocol/openid-connect/token"
        userinfo_url = f"{base}/protocol/openid-connect/userinfo"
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
        "auth_url_data": '{"response_type": "code", "scope": "openid email profile"}',
        "user_id_property": "sub",
    }


def apply_frappe_oidc() -> None:
    env_mode = os.getenv("EDUOSS_ENV", "dev").strip().lower()
    if env_mode not in {"production", "demo"}:
        print("Skipping Frappe OIDC registration (EDUOSS_ENV not in {production, demo}).")
        return

    frappe_url = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
    issuer_url = os.getenv("OIDC_ISSUER_URL", "").strip()
    client_id = os.getenv("OIDC_CLIENT_ID", "").strip()
    client_secret = os.getenv("OIDC_CLIENT_SECRET", "").strip()
    internal_dex = "http://dex:5556/dex" if env_mode == "demo" and issuer_url.rstrip("/").endswith("/dex") else None
    payload = build_frappe_oidc_payload(
        issuer_url,
        client_id,
        client_secret,
        internal_dex_url=internal_dex,
    )

    sess = requests.Session()
    sess.post(
        f"{frappe_url}/api/method/login",
        data={"usr": os.getenv("FRAPPE_USER", "Administrator"), "pwd": os.getenv("FRAPPE_PASSWORD", "admin")},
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
