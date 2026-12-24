"""Apache Superset configuration for edu-oss Phase 4 (Redis cache + FERPA RBAC)."""

from __future__ import annotations

import importlib
import os
from pathlib import Path
from typing import Any


def _resolve_secret(key: str, default: str = "") -> str:
    """Resolve a Superset configuration secret from ``<KEY>_FILE`` or env var.

    Args:
        key: Environment variable base name (e.g., ``"SUPERSET_SECRET_KEY"``).
        default: Fallback string returned when neither file nor env var is set.

    Returns:
        Resolved secret string value.
    """
    fp = os.getenv(f"{key}_FILE", "").strip()
    if fp and Path(fp).is_file():
        return Path(fp).read_text(encoding="utf-8").strip()
    return os.getenv(key, default)


SECRET_KEY = _resolve_secret("SUPERSET_SECRET_KEY", "change_me_superset_secret_key")

REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))

CACHE_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_DEFAULT_TIMEOUT": 3600,
    "CACHE_KEY_PREFIX": "eduoss_superset_",
    "CACHE_REDIS_HOST": REDIS_HOST,
    "CACHE_REDIS_PORT": REDIS_PORT,
    "CACHE_REDIS_DB": 0,
}

DATA_CACHE_CONFIG = {
    **CACHE_CONFIG,
    "CACHE_KEY_PREFIX": "eduoss_superset_data_",
    "CACHE_REDIS_DB": 1,
}

RATELIMIT_STORAGE_URI = f"redis://{REDIS_HOST}:{REDIS_PORT}/2"

if os.getenv("SUPERSET_SQLALCHEMY_DATABASE_URI", "").strip():
    SQLALCHEMY_DATABASE_URI = os.getenv("SUPERSET_SQLALCHEMY_DATABASE_URI", "").strip()

PUBLIC_ROLE_LIKE = None
ENABLE_PROXY_FIX = True
FAB_ADD_SECURITY_API = True
if os.getenv("SUPERSET_STATIC_ASSETS_PREFIX", "").strip():
    STATIC_ASSETS_PREFIX = os.getenv("SUPERSET_STATIC_ASSETS_PREFIX", "").strip()

EDUOSS_ENV = os.getenv("EDUOSS_ENV", "dev").strip().lower()
EDUOSS_SECURITY_PROFILE = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if EDUOSS_ENV == "production" else "demo").strip().lower()
OIDC_ISSUER_URL = os.getenv("OIDC_ISSUER_URL", "").rstrip("/")
OIDC_CLIENT_ID = (
    os.getenv("SUPERSET_OIDC_CLIENT_ID", "").strip()
    or os.getenv("OIDC_CLIENT_ID", "eduoss-superset").strip()
    or "eduoss-superset"
)
OIDC_CLIENT_SECRET = _resolve_secret("SUPERSET_OIDC_CLIENT_SECRET", "") or _resolve_secret("OIDC_CLIENT_SECRET", "")
OIDC_GROUP_CLAIM = os.getenv("OIDC_GROUP_CLAIM", "groups").strip() or "groups"


def _load_role_mapping() -> dict[str, list[str]]:
    """Build OIDC group-to-Superset FAB role mapping merged with ``OIDC_ROLE_MAPPING_JSON``.

    Returns:
        Dictionary mapping IdP group names (e.g., ``"eduoss-provost"``) to
        Superset role lists.
    """
    # Keep built-in Gamma out of eduoss-dean-eng so `superset init` cannot re-grant `can_csv`;
    # EduOSS_Provost / EduOSS_IR_Analyst can similarly drop Alpha when centralized role toggles land.
    default_map = {
        # Map Keycloak/Okta group slugs to Superset Built-in + EduOSS RLS roles.
        "eduoss-admin": ["Admin"],
        "eduoss-provost": ["Alpha", "EduOSS_Provost"],
        # Map IR analysts to Alpha and Engineering Dean to Gamma + college RLS.
        "eduoss-ir-analyst": ["Alpha", "EduOSS_IR_Analyst"],
        "eduoss-dean-eng": ["EduOSS_Dean_ENG"],
    }
    raw_json = os.getenv("OIDC_ROLE_MAPPING_JSON", "").strip()
    # Skip JSON parsing when no campus-specific OIDC role override is configured.
    if not raw_json:
        return default_map
    # Lazy-import stdlib `json` only when a custom OIDC mapping string is provided.
    import json

    try:
        # Parse optional campus JSON override mapping role keys -> IdP group lists.
        parsed = json.loads(raw_json)
    except json.JSONDecodeError:
        return default_map
    # Ignore non-object JSON values and fall back to default role mapping.
    if not isinstance(parsed, dict):
        return default_map
    # Merge valid campus group overrides atop default `eduoss-*` group mappings.
    merged = dict(default_map)
    for role_key, groups in parsed.items():
        if not isinstance(groups, list):
            continue
        # Map canonical role keys (`admin`/`provost`/`ir_analyst`/`dean_eng`) to FAB roles.
        target_roles = {
            # Admin gets Superset Admin; Provost/Analyst get Alpha; Dean gets Gamma + RLS.
            "admin": ["Admin"],
            "provost": ["Alpha", "EduOSS_Provost"],
            "ir_analyst": ["Alpha", "EduOSS_IR_Analyst"],
            "dean_eng": ["EduOSS_Dean_ENG"],
        # Lookup normalized `role_key` in the canonical role map.
        }.get(str(role_key).strip().lower())
        # Bind each non-empty IdP group string to its resolved Superset role list.
        if target_roles:
            # Normalize group names and map each one to the resolved FAB role list.
            for grp in groups:
                g_str = str(grp).strip()
                # Ignore blank group entries in custom JSON lists.
                if g_str:
                    merged[g_str] = target_roles
    # Return merged group-to-Superset-role dictionary.
    return merged


def _build_oidc_security_manager() -> type[Any]:
    """Construct a ``SupersetSecurityManager`` subclass mapping OIDC groups to roles.

    Flask-AppBuilder's built-in ``AUTH_OAUTH`` extracts standard profile fields
    from OIDC providers, but does not automatically read custom ``groups``
    claims unless ``oauth_user_info`` returns ``role_keys`` matched against
    ``AUTH_ROLES_MAPPING``.

    Returns:
        Subclass of ``superset.security.SupersetSecurityManager`` imported lazily
        so unit tests can inspect ``superset_config.py`` without Superset installed.
    """
    superset_sec_mod = importlib.import_module("superset.security")
    base_cls: type[Any] = superset_sec_mod.SupersetSecurityManager

    class EduossOidcSecurityManager(base_cls):
        """Custom Superset security manager extracting OIDC group claims into ``role_keys``."""
        def oauth_user_info(
            self,
            provider: str,
            response: dict[str, object] | None = None,
        ) -> dict[str, object]:
            """Extract OIDC username, email, and ``role_keys`` from ID token / userinfo.

            Args:
                provider: Flask-AppBuilder OAuth provider name (expects ``"eduoss_oidc"``).
                response: Optional OAuth token/userinfo response dictionary.

            Returns:
                User-info dictionary consumed by ``AUTH_ROLES_MAPPING`` at login.
            """
            # Delegate unrelated OAuth providers to Superset's default handler.
            if provider != "eduoss_oidc":
                return dict(super().oauth_user_info(provider, response))
            remote = self.appbuilder.sm.oauth_remotes[provider]
            me: dict[str, object] = {}
            # Prefer claims already parsed from the ID token before hitting `/userinfo`.
            id_token_claims = (response or {}).get("userinfo") if isinstance(response, dict) else None
            if isinstance(id_token_claims, dict):
                me.update(id_token_claims)
            try:
                # Merge live OIDC `/userinfo` claims when the IdP exposes the endpoint.
                userinfo_resp = remote.userinfo()
                if isinstance(userinfo_resp, dict):
                    me.update(userinfo_resp)
            # Fall back to ID token claims if optional `/userinfo` call fails.
            except (OSError, ValueError, KeyError, RuntimeError):
                import logging

                # Log non-fatal userinfo fallback at debug level without blocking login.
                logging.getLogger(__name__).debug("Optional OIDC userinfo endpoint lookup skipped", exc_info=True)
            # Support both comma-delimited string claims and JSON arrays for OIDC groups.
            raw_groups = me.get(OIDC_GROUP_CLAIM) or me.get("groups") or []
            if isinstance(raw_groups, str):
                role_keys = [g.strip() for g in raw_groups.split(",") if g.strip()]
            # Split/strip list-typed group claims into clean non-empty role keys.
            elif isinstance(raw_groups, list):
                role_keys = [str(g).strip() for g in raw_groups if str(g).strip()]
            # Default to empty `role_keys` when claim is missing or unexpected type.
            else:
                role_keys = []
            # Resolve username from `preferred_username`, email local-part, or `sub`.
            email = str(me.get("email") or "").strip()
            username = str(me.get("preferred_username") or email.split("@", 1)[0] or me.get("sub") or "oidc_user")
            # Return normalized FAB user profile plus `role_keys` for role sync.
            return {
                # Required Flask-AppBuilder OAuth user fields matched against `AUTH_ROLES_MAPPING`.
                "username": username,
                "email": email or f"{username}@localhost",
                # Fall back to username/User when IdP omits `given_name`/`family_name`.
                "first_name": str(me.get("given_name") or username),
                "last_name": str(me.get("family_name") or "User"),
                "role_keys": role_keys,
            }

    return EduossOidcSecurityManager


if EDUOSS_ENV == "demo" and EDUOSS_SECURITY_PROFILE != "standup":
    DEMO_PROXY_USER_MAP = {
        "provost_user@eduoss.local": "provost_user",
        "provost_user": "provost_user",
        "dean_eng_user@eduoss.local": "dean_eng_user",
        "dean_eng_user": "dean_eng_user",
        "ir_analyst@eduoss.local": "ir_analyst",
        "ir_analyst": "ir_analyst",
        "admin@eduoss.local": "admin",
        "admin": "admin",
    }

    def FLASK_APP_MUTATOR(app: Any) -> None:
        """Attach a ``before_request`` hook auto-authenticating demo proxy persona headers.

        Args:
            app: Flask application instance created by Apache Superset.
        """
        # Import Flask and Flask-Login lazily inside Superset's app-factory callback.
        from flask import request

        flask_login_mod = importlib.import_module("flask_login")
        current_user = flask_login_mod.current_user
        login_user = flask_login_mod.login_user

        # Register per-request hook so demo proxy personas auto-authenticate into FAB.
        @app.before_request
        def _auto_login_demo_proxy_user() -> None:
            """Auto-login the mapped Superset demo user from ``oauth2-proxy`` headers."""
            # Skip auto-login on static assets and REST API endpoints.
            if request.path.startswith("/api/") or request.path.startswith("/static/"):
                return
            # Read forwarded identity from Caddy / oauth2-proxy headers.
            ident = (
                # Prefer email header, falling back to preferred-username claim.
                request.headers.get("X-Auth-Request-Email")
                or request.headers.get("X-Auth-Request-Preferred-Username")
                or ""
            ).strip().lower()
            # Resolve Superset local username from demo persona map; ignore unmapped traffic.
            target_username = DEMO_PROXY_USER_MAP.get(ident)
            # Fall back to OIDC group-header mapping when email is not in `DEMO_PROXY_USER_MAP`.
            if not target_username:
                groups_hdr = request.headers.get("X-Auth-Request-Groups", "").strip().lower()
                for grp in [g.strip() for g in groups_hdr.replace(" ", ",").split(",") if g.strip()]:
                    mapped_roles = _load_role_mapping().get(grp)
                    # Check highest-privilege Admin group first.
                    if mapped_roles == ["Admin"]:
                        target_username = "admin"
                        break
                    # Map IR analyst group to the Superset IR persona account.
                    if mapped_roles and "EduOSS_IR_Analyst" in mapped_roles:
                        target_username = "ir_analyst"
                        break
                    # Map Provost group to the campus-wide executive persona account.
                    if mapped_roles and "EduOSS_Provost" in mapped_roles:
                        target_username = "provost_user"
                        break
                    # Map Engineering Dean group to the college-RLS-scoped persona account.
                    if mapped_roles and "EduOSS_Dean_ENG" in mapped_roles:
                        target_username = "dean_eng_user"
                        break
            # Ignore unmapped proxy traffic rather than implicitly granting access.
            if not target_username:
                return
            # Avoid redundant DB lookups if Flask-Login already holds the matching user.
            if getattr(current_user, "is_authenticated", False) and getattr(current_user, "username", None) == target_username:
                return
            sm = app.appbuilder.sm
            user = sm.find_user(username=target_username)
            # Log in active Superset FAB user without persisting a remember cookie.
            if user is not None and getattr(user, "is_active", True):
                login_user(user, remember=False)


if EDUOSS_ENV == "production" or EDUOSS_SECURITY_PROFILE == "standup":
    AUTH_TYPE = 4  # flask_appbuilder.security.manager.AUTH_OAUTH
    AUTH_USER_REGISTRATION = True
    AUTH_USER_REGISTRATION_ROLE = "Gamma"
    AUTH_ROLES_SYNC_AT_LOGIN = True
    AUTH_ROLES_MAPPING = _load_role_mapping()
    OAUTH_PROVIDERS = [
        {
            "name": "eduoss_oidc",
            "icon": "fa-university",
            "token_key": "access_token",
            "remote_app": {
                "client_id": OIDC_CLIENT_ID,
                "client_secret": OIDC_CLIENT_SECRET,
                "server_metadata_url": f"{OIDC_ISSUER_URL}/.well-known/openid-configuration",
                "client_kwargs": {"scope": f"openid email profile {OIDC_GROUP_CLAIM}".strip()},
            },
        }
    ]
    try:
        CUSTOM_SECURITY_MANAGER = _build_oidc_security_manager()
    except ImportError:
        pass

FEATURE_FLAGS = {
    "DASHBOARD_RBAC": True,
    "ENABLE_TEMPLATE_PROCESSING": True,
    "DASHBOARD_CROSS_FILTERS": True,
    "ALERT_REPORTS": bool(os.getenv("SMTP_HOST", "").strip()),
}

_SMTP_HOST = os.getenv("SMTP_HOST", os.getenv("EMAIL_SMTP_HOST", "")).strip()
if _SMTP_HOST:
    SMTP_HOST = _SMTP_HOST
    SMTP_PORT = int(os.getenv("SMTP_PORT", os.getenv("EMAIL_SMTP_PORT", "587")) or "587")
    SMTP_STARTTLS = os.getenv("SMTP_USE_STARTTLS", os.getenv("EMAIL_SMTP_STARTTLS", "true")).strip().lower() in {"1", "true", "yes"}
    SMTP_SSL = False
    SMTP_USER = os.getenv("SMTP_USER", os.getenv("EMAIL_INTAKE_ADDRESS", "")).strip()
    SMTP_PASSWORD = _resolve_secret("EMAIL_SMTP_PASSWORD", _resolve_secret("SMTP_PASSWORD", ""))
    SMTP_MAIL_FROM = os.getenv("MAIL_FROM", os.getenv("EMAIL_INTAKE_ADDRESS", "ir-helpdesk@eduoss.local")).strip()

EXTRA_CATEGORICAL_COLOR_SCHEMES = [
    {
        "id": "okabeIto",
        "description": "Okabe-Ito Colorblind-Safe Palette (ADA Title II / WCAG 2.1 AA)",
        "label": "Okabe-Ito Colorblind-Safe",
        "isDefault": True,
        "colors": [
            "#0072B2",
            "#E69F00",
            "#009E73",
            "#CC79A7",
            "#D55E00",
            "#56B4E9",
            "#F0E442",
            "#000000",
        ],
    }
]
