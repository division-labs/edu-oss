"""Apache Superset configuration for edu-oss Phase 4 (Redis cache + FERPA RBAC)."""

from __future__ import annotations

import importlib
import os
from pathlib import Path
from typing import Any


def _resolve_secret(key: str, default: str = "") -> str:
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

EDUOSS_ENV = os.getenv("EDUOSS_ENV", "demo").strip().lower()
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
    # Keep built-in Alpha/Gamma out of custom EduOSS_* role mappings so `superset init` cannot
    # re-grant `all_database_access` (to Provost) or `can_csv` (to Deans) and every role stays
    # independently configurable via a future Portal Settings dialog.
    default_map = {
        "eduoss-admin": ["Admin"],
        "eduoss-provost": ["EduOSS_Provost"],
        "eduoss-ir-analyst": ["EduOSS_IR_Analyst"],
        "eduoss-dean-eng": ["EduOSS_Dean_ENG"],
    }
    raw_json = os.getenv("OIDC_ROLE_MAPPING_JSON", "").strip()
    if not raw_json:
        return default_map
    import json

    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError:
        return default_map
    if not isinstance(parsed, dict):
        return default_map
    merged = dict(default_map)
    for role_key, groups in parsed.items():
        if not isinstance(groups, list):
            continue
        target_roles = {
            "admin": ["Admin"],
            "provost": ["EduOSS_Provost"],
            "ir_analyst": ["EduOSS_IR_Analyst"],
            "dean_eng": ["EduOSS_Dean_ENG"],
        }.get(str(role_key).strip().lower())
        if target_roles:
            for grp in groups:
                g_str = str(grp).strip()
                if g_str:
                    merged[g_str] = target_roles
    return merged


def _build_oidc_security_manager() -> type[Any]:
    """Lazily construct a SupersetSecurityManager subclass extracting OIDC groups into role_keys."""
    superset_sec_mod = importlib.import_module("superset.security")
    base_cls: type[Any] = superset_sec_mod.SupersetSecurityManager

    class EduossOidcSecurityManager(base_cls):
        def oauth_user_info(
            self,
            provider: str,
            response: dict[str, object] | None = None,
        ) -> dict[str, object]:
            if provider != "eduoss_oidc":
                return dict(super().oauth_user_info(provider, response))
            remote = self.appbuilder.sm.oauth_remotes[provider]
            me: dict[str, object] = {}
            id_token_claims = (response or {}).get("userinfo") if isinstance(response, dict) else None
            if isinstance(id_token_claims, dict):
                me.update(id_token_claims)
            try:
                userinfo_resp = remote.userinfo()
                if isinstance(userinfo_resp, dict):
                    me.update(userinfo_resp)
            except (OSError, ValueError, KeyError, RuntimeError):
                import logging

                logging.getLogger(__name__).debug("Optional OIDC userinfo endpoint lookup skipped", exc_info=True)
            raw_groups = me.get(OIDC_GROUP_CLAIM) or me.get("groups") or []
            if isinstance(raw_groups, str):
                role_keys = [g.strip() for g in raw_groups.split(",") if g.strip()]
            elif isinstance(raw_groups, list):
                role_keys = [str(g).strip() for g in raw_groups if str(g).strip()]
            else:
                role_keys = []
            email = str(me.get("email") or "").strip()
            username = str(me.get("preferred_username") or email.split("@", 1)[0] or me.get("sub") or "oidc_user")
            return {
                "username": username,
                "email": email or f"{username}@localhost",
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
        from flask import request

        flask_login_mod = importlib.import_module("flask_login")
        current_user = flask_login_mod.current_user
        login_user = flask_login_mod.login_user

        @app.before_request
        def _auto_login_demo_proxy_user() -> None:
            if request.path.startswith("/api/") or request.path.startswith("/static/"):
                return
            ident = (
                request.headers.get("X-Auth-Request-Email")
                or request.headers.get("X-Auth-Request-Preferred-Username")
                or ""
            ).strip().lower()
            target_username = DEMO_PROXY_USER_MAP.get(ident)
            if not target_username:
                groups_hdr = request.headers.get("X-Auth-Request-Groups", "").strip().lower()
                for grp in [g.strip() for g in groups_hdr.replace(" ", ",").split(",") if g.strip()]:
                    mapped_roles = _load_role_mapping().get(grp)
                    if mapped_roles == ["Admin"]:
                        target_username = "admin"
                        break
                    if mapped_roles and "EduOSS_IR_Analyst" in mapped_roles:
                        target_username = "ir_analyst"
                        break
                    if mapped_roles and "EduOSS_Provost" in mapped_roles:
                        target_username = "provost_user"
                        break
                    if mapped_roles and "EduOSS_Dean_ENG" in mapped_roles:
                        target_username = "dean_eng_user"
                        break
            if not target_username:
                return
            if getattr(current_user, "is_authenticated", False) and getattr(current_user, "username", None) == target_username:
                return
            sm = app.appbuilder.sm
            user = sm.find_user(username=target_username)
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
