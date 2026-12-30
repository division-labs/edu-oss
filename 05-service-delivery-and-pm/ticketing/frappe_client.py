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

from kb_desk_loader import (
    STEWARD_DISPLAY_NAMES as STEWARD_DISPLAY_NAMES,
    ensure_tiptap_html as ensure_tiptap_html,
    humanize_steward_role as humanize_steward_role,
    render_ticket_brief_html as render_ticket_brief_html,
    render_ticket_brief_text as render_ticket_brief_text,
    render_tiptap_html as render_tiptap_html,
)
from runtime_secrets import get_secret
from structured_log import get_logger, log_event

FRAPPE_LOGGER = get_logger("eduoss.frappe")


def resolve_frappe_secret(key: str, default: str = "", *, require_in_prod: bool = False) -> str:
    """Resolve a Frappe secret via fail-closed `*_FILE` / env, refusing demo defaults in production."""
    eduoss_env = os.getenv("EDUOSS_ENV", "demo").strip().lower()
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
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = validate_frappe_base_url(base_url)
        self.timeout = timeout
        usr = username or os.getenv("FRAPPE_USER", "Administrator")
        pwd = password if password is not None else resolve_frappe_secret("FRAPPE_PASSWORD", "admin")
        self.session = session if session is not None else requests.Session()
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
        params: Mapping[str, str | int] | None = None,
    ) -> requests.Response:
        """Fetch a Frappe resource document or list without raising on 404."""
        path = f"{self.base_url}/api/resource/{doctype}" if name is None else f"{self.base_url}/api/resource/{doctype}/{name}"
        return self.session.get(path, params=params, timeout=min(self.timeout, 15))

    def post_resource(self, doctype: str, payload: Mapping[str, Any]) -> requests.Response:
        """Create a Frappe resource document and raise on non-2xx responses."""
        resp = self.session.post(
            f"{self.base_url}/api/resource/{doctype}",
            json=dict(payload),
            timeout=min(self.timeout, 15),
        )
        resp.raise_for_status()
        return resp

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

    def list_resource(
        self,
        doctype: str,
        *,
        filters: list[list[Any]] | None = None,
        fields: list[str] | None = None,
        limit_page_length: int | None = None,
    ) -> list[dict[str, Any]]:
        """Query Frappe resource records using optional JSON filters, fields, and page limits."""
        params: dict[str, str | int] = {}
        if filters is not None:
            params["filters"] = json.dumps(filters)
        if fields is not None:
            params["fields"] = json.dumps(fields)
        if limit_page_length is not None:
            params["limit_page_length"] = int(limit_page_length)
        resp = self.get_resource(doctype, params=params or None)
        resp.raise_for_status()
        data = resp.json().get("data", [])
        return [dict(item) for item in data if isinstance(item, dict)]

    def create_ticket(
        self,
        subject: str,
        description: str,
        *,
        priority: str = "Medium",
        agent_group: str = "",
        ticket_type: str = "Ad-Hoc Data Request",
        raised_by: str = "",
        extra: Mapping[str, Any] | None = None,
    ) -> str:
        """Create an `HD Ticket` in Frappe Helpdesk and return its assigned ticket identifier."""
        payload: dict[str, Any] = {
            "subject": subject[:140],
            "description": ensure_tiptap_html(description),
            "priority": priority,
            "ticket_type": ticket_type,
        }
        if agent_group:
            payload["agent_group"] = agent_group
        if raised_by:
            payload["raised_by"] = raised_by
        if extra:
            payload.update(extra)
        resp = self.post_resource("HD Ticket", payload)
        ticket_id = str(resp.json()["data"]["name"])
        log_event(
            FRAPPE_LOGGER,
            logging.INFO,
            "Frappe HD Ticket created",
            ticket_id=ticket_id,
            agent_group=agent_group,
            priority=priority,
        )
        return ticket_id

    def add_comment(
        self,
        doctype: str,
        name: str,
        content: str,
        *,
        comment_type: str = "Comment",
    ) -> requests.Response:
        """Attach a Frappe `Comment` document to `(doctype, name)`."""
        return self.post_resource(
            "Comment",
            {
                "comment_type": comment_type,
                "reference_doctype": doctype,
                "reference_name": name,
                "content": ensure_tiptap_html(content),
            },
        )
