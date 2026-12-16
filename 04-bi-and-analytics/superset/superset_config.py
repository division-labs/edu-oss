"""Apache Superset configuration for edu-oss Phase 4 (Redis cache + FERPA RBAC)."""

from __future__ import annotations

import os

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

PUBLIC_ROLE_LIKE = None
ENABLE_PROXY_FIX = True
FAB_ADD_SECURITY_API = True

EDUOSS_ENV = os.getenv("EDUOSS_ENV", "dev").strip().lower()
OIDC_ISSUER_URL = os.getenv("OIDC_ISSUER_URL", "").rstrip("/")
OIDC_CLIENT_ID = os.getenv("OIDC_CLIENT_ID", "eduoss-superset")
OIDC_CLIENT_SECRET = os.getenv("OIDC_CLIENT_SECRET", "")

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
        "eduoss-dean-arts": ["Gamma"],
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
