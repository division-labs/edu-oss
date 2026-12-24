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
    """Resolve a Frappe secret via fail-closed ``*_FILE`` / env, refusing demo defaults in production.

    Args:
        key: Base environment variable name (also probes ``<key>_FILE``).
        default: Fallback value permitted only in dev/demo mode.
        require_in_prod: Force an error when empty even outside production/standup.

    Returns:
        Resolved secret string.

    Raises:
        ValueError: When required in production/standup or ``require_in_prod`` and empty.
    """
    # Detect production/standup profile so demo defaults cannot leak into production.
    eduoss_env = os.getenv("EDUOSS_ENV", "dev").strip().lower()
    sec_profile = os.getenv("EDUOSS_SECURITY_PROFILE", "demo").strip().lower()
    is_prod = eduoss_env == "production" or sec_profile == "standup"
    # Resolve secret via `runtime_secrets.get_secret` with fail-closed prod default.
    val = get_secret(key, "" if is_prod else default)
    if (is_prod or require_in_prod) and not val:
        raise ValueError(f"{key} or {key}_FILE is required in production/standup mode.")
    return val


def validate_frappe_base_url(raw_url: str) -> str:
    """Reject non-local plaintext HTTP Frappe URLs outside loopback or internal container DNS.

    Args:
        raw_url: Configured Frappe Helpdesk origin URL.

    Returns:
        Normalized origin URL without trailing slash.

    Raises:
        ValueError: When scheme is invalid or non-local plaintext HTTP is supplied.
    """
    # Normalize trailing slashes and inspect scheme + hostname.
    cleaned = raw_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    # Allow plaintext HTTP strictly on loopback or internal `frappe-frontend` DNS.
    if parsed.scheme == "http" and host not in {"127.0.0.1", "localhost", "::1", "frappe-frontend"}:
        raise ValueError(f"Refusing plaintext HTTP Frappe URL for non-local host {host!r}; use https://.")
    # Reject any scheme other than `http` or `https` before returning cleaned origin.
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
        """Initialize an authenticated Frappe session against ``base_url``.

        Args:
            base_url: Frappe Helpdesk origin URL.
            username: Optional Frappe username (defaults to ``FRAPPE_USER``).
            password: Optional Frappe password (defaults to ``FRAPPE_PASSWORD`` secret).
            timeout: HTTP request timeout in seconds.
        """
        # Validate base URL and resolve login credentials via secret helper.
        self.base_url = validate_frappe_base_url(base_url)
        self.timeout = timeout
        usr = username or os.getenv("FRAPPE_USER", "Administrator")
        # Resolve Frappe password from secret store or dev/demo fallback.
        pwd = password if password is not None else resolve_frappe_secret("FRAPPE_PASSWORD", "admin")
        self.session = session if session is not None else requests.Session()
        resp = self.session.post(
            f"{self.base_url}/api/method/login",
            data={"usr": usr, "pwd": pwd},
            timeout=timeout,
        )
        # Verify HTTP login succeeded and emit structured authentication event.
        resp.raise_for_status()
        log_event(FRAPPE_LOGGER, logging.INFO, "Frappe client authenticated", base_url=self.base_url)

    def get_resource(
        self,
        doctype: str,
        name: str | None = None,
        *,
        params: Mapping[str, str | int] | None = None,
    ) -> requests.Response:
        """Fetch a Frappe resource document or list without raising on 404.

        Args:
            doctype: Target Frappe DocType name.
            name: Optional document primary key; omit to query collection.
            params: Optional URL query parameters (such as ``filters`` or ``fields``).

        Returns:
            Raw ``requests.Response`` object from Frappe REST API.
        """
        # Build single-document or collection resource URL and execute GET.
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
        """Create or update a named Frappe resource idempotently.

        Args:
            doctype: Target Frappe DocType name.
            name: Target document name / primary key.
            payload: Field mapping to write via PUT or POST.

        Returns:
            Successful ``requests.Response`` after PUT/POST.
        """
        # Probe existing document to decide between PUT update and POST create.
        existing = self.get_resource(doctype, name)
        json_payload: dict[str, Any] = dict(payload)
        action = "update" if existing.status_code == 200 else "create"
        # Dispatch PUT on 200 OK or POST for new DocType records.
        if existing.status_code == 200:
            # Update existing Frappe record in place via resource PUT endpoint.
            resp = self.session.put(
                f"{self.base_url}/api/resource/{doctype}/{name}",
                json=json_payload,
                timeout=min(self.timeout, 15),
            )
        else:
            # Create new Frappe record when initial GET returned 404/non-200.
            resp = self.session.post(
                f"{self.base_url}/api/resource/{doctype}",
                json=json_payload,
                timeout=min(self.timeout, 15),
            )
        # Raise on API error and emit structured audit log on success.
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
            "description": description,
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
                "content": content,
            },
        )
