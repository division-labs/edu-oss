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
