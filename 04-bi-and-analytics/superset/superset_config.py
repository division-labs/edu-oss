"""Apache Superset configuration for edu-oss Phase 4 (Redis cache + FERPA RBAC)."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from flask import Flask

SECRET_KEY = os.getenv("SUPERSET_SECRET_KEY", "change_me_superset_secret_key")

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
OIDC_ISSUER_URL = os.getenv("OIDC_ISSUER_URL", "").rstrip("/")
OIDC_CLIENT_ID = os.getenv("OIDC_CLIENT_ID", "eduoss-superset")
OIDC_CLIENT_SECRET = os.getenv("OIDC_CLIENT_SECRET", "")

if EDUOSS_ENV == "demo":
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

    def FLASK_APP_MUTATOR(app: Flask) -> None:
        from flask import request
        from flask_login import current_user, login_user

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
                return
            if getattr(current_user, "is_authenticated", False) and getattr(current_user, "username", None) == target_username:
                return
            sm = app.appbuilder.sm
            user = sm.find_user(username=target_username)
            if user is not None and getattr(user, "is_active", True):
                login_user(user, remember=False)


if EDUOSS_ENV == "production":
    AUTH_TYPE = 4  # flask_appbuilder.security.manager.AUTH_OAUTH
    AUTH_USER_REGISTRATION = True
    AUTH_USER_REGISTRATION_ROLE = "Gamma"
    AUTH_ROLES_SYNC_AT_LOGIN = True
    AUTH_ROLES_MAPPING = {
        "eduoss-admin": ["Admin"],
        "eduoss-provost": ["Alpha"],
        "eduoss-ir-analyst": ["Alpha"],
        "eduoss-dean-eng": ["Gamma"],
    }
    OAUTH_PROVIDERS = [
        {
            "name": "eduoss_oidc",
            "icon": "fa-university",
            "token_key": "access_token",
            "remote_app": {
                "client_id": OIDC_CLIENT_ID,
                "client_secret": OIDC_CLIENT_SECRET,
                "server_metadata_url": f"{OIDC_ISSUER_URL}/.well-known/openid-configuration",
                "client_kwargs": {"scope": "openid email profile groups"},
            },
        }
    ]

FEATURE_FLAGS = {
    "DASHBOARD_RBAC": True,
    "ENABLE_TEMPLATE_PROCESSING": True,
    "DASHBOARD_CROSS_FILTERS": True,
}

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
