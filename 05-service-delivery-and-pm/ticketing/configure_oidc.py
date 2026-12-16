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
) -> dict[str, object]:
    """Build a Frappe Social Login Key document from campus OIDC issuer metadata."""
    base = issuer_url.rstrip("/")
    if not base.startswith("https://"):
        raise ValueError("OIDC issuer_url must use https://")
    return {
        "doctype": "Social Login Key",
        "provider_name": "EduOSS OIDC",
        "enable_social_login": 1,
        "social_login_provider": "Custom",
        "client_id": client_id,
        "client_secret": client_secret,
        "base_url": base,
        "authorize_url": f"{base}/protocol/openid-connect/auth",
        "access_token_url": f"{base}/protocol/openid-connect/token",
        "api_endpoint": f"{base}/protocol/openid-connect/userinfo",
        "redirect_url": "/api/method/frappe.integrations.oauth2_logins.custom/eduoss_oidc",
        "auth_url_data": '{"scope": "openid email profile"}',
        "user_id_property": "sub",
    }


def apply_frappe_oidc() -> None:
    if os.getenv("EDUOSS_ENV", "dev").strip().lower() != "production":
        print("Skipping Frappe OIDC registration (EDUOSS_ENV != production).")
        return

    frappe_url = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
    issuer_url = os.getenv("OIDC_ISSUER_URL", "").strip()
    client_id = os.getenv("OIDC_CLIENT_ID", "").strip()
    client_secret = os.getenv("OIDC_CLIENT_SECRET", "").strip()
    payload = build_frappe_oidc_payload(issuer_url, client_id, client_secret)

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
    print("Configured Frappe Helpdesk Social Login Key: EduOSS OIDC")


if __name__ == "__main__":
    try:
        apply_frappe_oidc()
    except (ValueError, requests.RequestException) as exc:
        print(f"Frappe OIDC configuration failed: {exc}", file=sys.stderr)
        sys.exit(1)
