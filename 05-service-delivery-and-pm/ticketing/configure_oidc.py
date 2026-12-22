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
    """Resolve a credential from ``<KEY>_FILE`` Docker/systemd secret or environment.

    Args:
        key: Environment variable base name (e.g., ``"OIDC_CLIENT_SECRET"``).
        default: Fallback string returned when neither file nor env var is set.

    Returns:
        Stripped secret string.
    """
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
    """Fetch ``authorization_endpoint``, ``token_endpoint``, and ``userinfo_endpoint`` via OIDC Discovery.

    Args:
        issuer_url: HTTPS OIDC issuer base URL.
        timeout: HTTP GET timeout in seconds (defaults to ``10``).

    Returns:
        Mapping containing ``authorization_endpoint``, ``token_endpoint``, and
        ``userinfo_endpoint`` URLs.

    Raises:
        ValueError: If ``issuer_url`` does not start with ``https://``.
        requests.HTTPError: If discovery document retrieval fails.
    """
    # Reject non-HTTPS issuer URLs to prevent plaintext OIDC metadata spoofing.
    base = issuer_url.rstrip("/")
    if not base.startswith("https://"):
        raise ValueError("OIDC issuer_url must use https://")
    disc_url = f"{base}/.well-known/openid-configuration"
    # Fetch `.well-known/openid-configuration` JSON and extract OAuth2 endpoints.
    resp = requests.get(disc_url, timeout=timeout)
    resp.raise_for_status()
    doc = resp.json()
    return {
        # Standard OIDC Provider Metadata endpoint fields.
        "authorization_endpoint": str(doc["authorization_endpoint"]),
        "token_endpoint": str(doc["token_endpoint"]),
        "userinfo_endpoint": str(doc["userinfo_endpoint"]),
    }


def map_oidc_groups_to_frappe_roles(
    groups: list[str] | tuple[str, ...],
    group_role_map: dict[str, list[str]] | None = None,
) -> list[str]:
    """Resolve OIDC groups into deduplicated Frappe Helpdesk roles (defaulting to ``Customer``).

    Args:
        groups: OIDC group names asserted for the authenticated user.
        group_role_map: Optional override mapping lowercase group names to
            Frappe role lists.

    Returns:
        Deduplicated list of Frappe role names, defaulting to ``["Customer"]``.
    """
    # Normalize group-to-role map keys to lowercase and preserve role order.
    mapping = {k.strip().lower(): v for k, v in (group_role_map or DEFAULT_FRAPPE_GROUP_ROLE_MAP).items()}
    resolved: list[str] = []
    for grp in groups:
        # Deduplicate roles across multiple matching OIDC groups while preserving order.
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
    """Build a Frappe ``Social Login Key`` document for OIDC SSO.

    Supports three endpoint modes:
      1. Split-horizon Dex demo (browser hits ``https://<domain>/dex/auth`` while
         ``frappe-backend`` exchanges tokens over Docker internal ``http://dex:5556/dex``).
      2. OIDC Discovery (``.well-known/openid-configuration`` for Entra ID/Okta/Shibboleth).
      3. Standard Keycloak ``/protocol/openid-connect/*`` paths.

    Args:
        issuer_url: Public HTTPS OIDC issuer URL.
        client_id: OIDC client ID registered at the IdP.
        client_secret: OIDC client secret.
        internal_dex_url: Optional Docker-internal Dex URL for server-to-server
            token/userinfo requests bypassing container self-signed TLS.
        discovered_endpoints: Optional pre-fetched discovery endpoints dict.
        discover: Fetch ``.well-known/openid-configuration`` when ``True``.
        group_claim: Claim name requesting group memberships in OIDC scopes.

    Returns:
        Dictionary formatted for Frappe REST ``Social Login Key`` upsert.

    Raises:
        ValueError: If ``issuer_url`` does not start with ``https://``.
    """
    # Require HTTPS public issuer URL and optionally query `.well-known` discovery.
    base = issuer_url.rstrip("/")
    if not base.startswith("https://"):
        raise ValueError("OIDC issuer_url must use https://")
    endpoints = discovered_endpoints
    # Skip external HTTP discovery when split-horizon `internal_dex_url` is active.
    if endpoints is None and discover and not internal_dex_url:
        endpoints = fetch_oidc_discovery(base)

    if internal_dex_url:
        # Browser redirects go through public Caddy (/dex/auth), while Frappe's
        # backend token redemption talks directly to Dex on eduoss_data_internal.
        dex_internal = internal_dex_url.rstrip("/")
        auth_url = f"{base}/auth"
        # Use internal container DNS for token exchange and userinfo lookups.
        token_url = f"{dex_internal}/token"
        userinfo_url = f"{dex_internal}/userinfo"
    elif endpoints:
        # Use discovered endpoints from Entra ID / Okta / Shibboleth `.well-known`.
        auth_url = str(endpoints["authorization_endpoint"])
        token_url = str(endpoints["token_endpoint"])
        userinfo_url = str(endpoints["userinfo_endpoint"])
    else:
        # Default to Keycloak `/protocol/openid-connect/*` standard paths.
        auth_url = f"{base}/protocol/openid-connect/auth"
        token_url = f"{base}/protocol/openid-connect/token"
        userinfo_url = f"{base}/protocol/openid-connect/userinfo"

    # Assemble Frappe `Social Login Key` DocType JSON requesting `groups` scope.
    scopes = f"openid email profile {group_claim}".strip()
    return {
        # Enable `EduOSS OIDC` as an active Frappe Social Login Key.
        "doctype": "Social Login Key",
        "provider_name": "EduOSS OIDC",
        "enable_social_login": 1,
        # `Custom` provider enables configurable OAuth2 endpoints and `sub` mapping.
        "social_login_provider": "Custom",
        "client_id": client_id,
        "client_secret": client_secret,
        # Public issuer root and OAuth2 authorization/token/userinfo endpoints.
        "base_url": base,
        # Public authorize URL vs internal/discovered token & userinfo endpoints.
        "authorize_url": auth_url,
        "access_token_url": token_url,
        "api_endpoint": userinfo_url,
        # Static Frappe OAuth callback path for provider slug `eduoss_oidc`.
        "redirect_url": "/api/method/frappe.integrations.oauth2_logins.custom/eduoss_oidc",
        # Request authorization code flow with `openid email profile <group_claim>`.
        "auth_url_data": json.dumps({"response_type": "code", "scope": scopes}),
        "user_id_property": "sub",
    }


def apply_frappe_oidc() -> None:
    """Register or update the ``EduOSS OIDC`` ``Social Login Key`` in Frappe Helpdesk."""
    # Activate OIDC login only in demo, sandbox, or production environments.
    env_mode = os.getenv("EDUOSS_ENV", "dev").strip().lower()
    if env_mode not in {"production", "demo", "sandbox"}:
        print("Skipping Frappe OIDC registration (EDUOSS_ENV not in {production, sandbox, demo}).")
        return

    # Resolve Frappe URL, OIDC issuer, client credentials, and split-horizon Dex override.
    frappe_url = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
    issuer_url = os.getenv("OIDC_ISSUER_URL", "").strip()
    client_id = os.getenv("OIDC_CLIENT_ID", "").strip()
    # Read OIDC client secret and group claim name from secret files or env.
    client_secret = _resolve_secret("OIDC_CLIENT_SECRET", "")
    # Route backend token redemption over Docker DNS (`http://dex:5556/dex`) in demo mode.
    group_claim = os.getenv("OIDC_GROUP_CLAIM", "groups").strip() or "groups"
    internal_dex = "http://dex:5556/dex" if env_mode == "demo" and issuer_url.rstrip("/").endswith("/dex") else None
    payload = build_frappe_oidc_payload(
        # Supply public issuer, client ID/secret, and internal Dex override.
        issuer_url,
        client_id,
        client_secret,
        # Use internal Dex URL in demo mode; otherwise run `.well-known` discovery.
        internal_dex_url=internal_dex,
        discover=(internal_dex is None),
        group_claim=group_claim,
    )

    # Log in to Frappe Helpdesk session and upsert `Social Login Key/eduoss_oidc`.
    sess = requests.Session()
    sess.post(
        f"{frappe_url}/api/method/login",
        # Submit Administrator credentials so `Social Login Key` writes succeed.
        data={"usr": os.getenv("FRAPPE_USER", "Administrator"), "pwd": _resolve_secret("FRAPPE_PASSWORD", "admin")},
        timeout=20,
    ).raise_for_status()
    # Update existing `eduoss_oidc` key in place via PUT, else create via POST.
    existing = sess.get(f"{frappe_url}/api/resource/Social Login Key/eduoss_oidc", timeout=15)
    if existing.status_code == 200:
        sess.put(f"{frappe_url}/api/resource/Social Login Key/eduoss_oidc", json=payload, timeout=15).raise_for_status()
    else:
        sess.post(f"{frappe_url}/api/resource/Social Login Key", json=payload, timeout=15).raise_for_status()
    # Ensure `admin@eduoss.local` System Manager exists in demo mode for OIDC mapping.
    if env_mode == "demo":
        chk = sess.get(f"{frappe_url}/api/resource/User/admin@eduoss.local", timeout=15)
        # Skip creation when seeded admin user already exists in MariaDB.
        if chk.status_code != 200:
            # Create `admin@eduoss.local` silently (`send_welcome_email=0`) with full desk roles.
            sess.post(
                f"{frappe_url}/api/resource/User",
                # Provision Frappe User record mapped to `admin@eduoss.local` email claim.
                json={
                    "email": "admin@eduoss.local",
                    "first_name": "Platform",
                    "last_name": "Admin",
                    # Provision System User with Agent, Agent Manager, and System Manager roles.
                    "user_type": "System User",
                    "enabled": 1,
                    "send_welcome_email": 0,
                    # Use clean Light desk theme and full Agent/System Manager roles.
                    "desk_theme": "Light",
                    "roles": [{"role": "Agent"}, {"role": "Agent Manager"}, {"role": "System Manager"}],
                },
                # Raise on HTTP errors during demo admin provisioning.
                timeout=15,
            ).raise_for_status()
    print("Configured Frappe Helpdesk Social Login Key: EduOSS OIDC")


if __name__ == "__main__":
    try:
        apply_frappe_oidc()
    except (ValueError, requests.RequestException) as exc:
        print(f"Frappe OIDC configuration failed: {exc}", file=sys.stderr)
        sys.exit(1)
