"""Shared authenticated Frappe Helpdesk REST client & secret/TLS helpers (#221)."""

from __future__ import annotations

import json
import logging
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = str(_REPO_ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from runtime_secrets import get_secret
from structured_log import get_logger, log_event

FRAPPE_LOGGER = get_logger("eduoss.frappe")


def resolve_frappe_secret(key: str, default: str = "", *, require_in_prod: bool = False) -> str:
    """Resolve a Frappe secret via fail-closed `*_FILE` / env, refusing demo defaults in production."""
    eduoss_env = os.getenv("EDUOSS_ENV", "dev").strip().lower()
    sec_profile = os.getenv("EDUOSS_SECURITY_PROFILE", "demo").strip().lower()
    is_prod = eduoss_env == "production" or sec_profile == "standup"
    val = get_secret(key, "" if is_prod else default)
    if (is_prod or require_in_prod) and not val:
        raise ValueError(f"{key} or {key}_FILE is required in production/standup mode.")
    return val


def validate_frappe_base_url(raw_url: str) -> str:
    """Reject non-local plaintext HTTP Frappe URLs outside loopback or internal container DNS."""
    cleaned = raw_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "http" and host not in {"127.0.0.1", "localhost", "::1", "frappe-frontend"}:
        raise ValueError(f"Refusing plaintext HTTP Frappe URL for non-local host {host!r}; use https://.")
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported Frappe URL scheme in {cleaned!r}.")
    return cleaned


class SharedFrappeClient:
    """Reusable authenticated REST client for Frappe Helpdesk provisioning & config."""

    def __init__(
        self,
        base_url: str,
        username: str | None = None,
        password: str | None = None,
        *,
        timeout: int = 30,
    ) -> None:
        self.base_url = validate_frappe_base_url(base_url)
        self.timeout = timeout
        usr = username or os.getenv("FRAPPE_USER", "Administrator")
        pwd = password if password is not None else resolve_frappe_secret("FRAPPE_PASSWORD", "admin")
        self.session = requests.Session()
        resp = self.session.post(
            f"{self.base_url}/api/method/login",
            data={"usr": usr, "pwd": pwd},
            timeout=timeout,
        )
        resp.raise_for_status()
        log_event(FRAPPE_LOGGER, logging.INFO, "Frappe client authenticated", base_url=self.base_url)

    def get_resource(
        self,
        doctype: str,
        name: str | None = None,
        *,
        params: Mapping[str, str] | None = None,
    ) -> requests.Response:
        """Fetch a Frappe resource document or list without raising on 404."""
        path = f"{self.base_url}/api/resource/{doctype}" if name is None else f"{self.base_url}/api/resource/{doctype}/{name}"
        return self.session.get(path, params=params, timeout=min(self.timeout, 15))

    def upsert_resource(
        self,
        doctype: str,
        name: str,
        payload: Mapping[str, Any],
    ) -> requests.Response:
        """Create or update a named Frappe resource idempotently."""
        existing = self.get_resource(doctype, name)
        json_payload: dict[str, Any] = dict(payload)
        action = "update" if existing.status_code == 200 else "create"
        if existing.status_code == 200:
            resp = self.session.put(
                f"{self.base_url}/api/resource/{doctype}/{name}",
                json=json_payload,
                timeout=min(self.timeout, 15),
            )
        else:
            resp = self.session.post(
                f"{self.base_url}/api/resource/{doctype}",
                json=json_payload,
                timeout=min(self.timeout, 15),
            )
        resp.raise_for_status()
        log_event(FRAPPE_LOGGER, logging.INFO, "Frappe resource upserted", doctype=doctype, name=name, action=action)
        return resp

    def list_resource(self, doctype: str, *, filters: list[list[str]], fields: list[str] | None = None) -> list[dict[str, Any]]:
        """Query Frappe resource records using JSON filters."""
        params: dict[str, str] = {"filters": json.dumps(filters)}
        if fields is not None:
            params["fields"] = json.dumps(fields)
        resp = self.get_resource(doctype, params=params)
        resp.raise_for_status()
        data = resp.json().get("data", [])
        return [dict(item) for item in data if isinstance(item, dict)]
