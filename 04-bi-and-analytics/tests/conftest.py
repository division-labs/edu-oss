"""Shared test helpers and canonical paths for Phase 4 BI, Portal, Cookbook, and Hardening tests."""

from __future__ import annotations

import importlib.util
import sys
from http.client import HTTPMessage
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
DASHBOARD_PATH = REPO_ROOT / "04-bi-and-analytics/superset/institutional_analytics_dashboard.json"
WEB_APP_PATH = REPO_ROOT / "04-bi-and-analytics/ai_assistant/web_app.py"


def load_web_app() -> ModuleType:
    """Import and cache `04-bi-and-analytics/ai_assistant/web_app.py` once per test worker."""
    if "web_app" in sys.modules:
        return sys.modules["web_app"]
    spec = importlib.util.spec_from_file_location("web_app", WEB_APP_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["web_app"] = mod
    spec.loader.exec_module(mod)
    return mod


def http_headers(items: dict[str, str]) -> HTTPMessage:
    """Build an `http.client.HTTPMessage` header map for simulated handler calls."""
    msg = HTTPMessage()
    for key, val in items.items():
        msg[key] = val
    return msg
