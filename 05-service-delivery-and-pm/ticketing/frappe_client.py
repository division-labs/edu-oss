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

from frappe_webhook_router import resolve_steward_title as resolve_steward_title
from kb_desk_loader import (
    ensure_tiptap_html as ensure_tiptap_html,
    render_ticket_brief_html as render_ticket_brief_html,
    render_ticket_brief_text as render_ticket_brief_text,
    render_tiptap_html as render_tiptap_html,
)
from runtime_secrets import get_secret
from structured_log import get_logger, log_event

FRAPPE_LOGGER = get_logger("eduoss.frappe")


def resolve_frappe_secret(key: str, default: str = "", *, require_in_prod: bool = False) -> str:
    """Resolve a Frappe secret via fail-closed ``*_FILE`` / env, refusing demo defaults in production.

    Args:
        key: Base environment variable name (also probes ``<key>_FILE``).
        default: Fallback value permitted only outside production/standup mode.
        require_in_prod: Force an error when empty even outside production/standup.

    Returns:
        Resolved secret string.

    Raises:
        ValueError: When required in production/standup or ``require_in_prod`` and empty.
    """
    # Detect production/standup profile so demo defaults cannot leak into production.
    eduoss_env = os.getenv("EDUOSS_ENV", "demo").strip().lower()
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
        # Authenticate against Frappe's standard session login endpoint.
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
        """Create a Frappe resource document and raise on non-2xx responses.

        Args:
            doctype: Target Frappe DocType name (e.g. ``"HD Ticket"`` or ``"Comment"``).
            payload: JSON-serializable field mapping for the new document.

        Returns:
            Successful ``requests.Response`` returned by Frappe's REST endpoint.
        """
        # Submit document payload via REST POST with bounded timeout.
        resp = self.session.post(
            f"{self.base_url}/api/resource/{doctype}",
            json=dict(payload),
            timeout=min(self.timeout, 15),
        )
        # Raise immediately on 4xx/5xx API failures before returning response.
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
        """Query Frappe resource records using optional JSON filters, fields, and page limits.

        Args:
            doctype: Target Frappe DocType name.
            filters: Optional Frappe filter clauses serialized as JSON.
            fields: Optional list of DocType column names to project.
            limit_page_length: Optional maximum row count requested per call.

        Returns:
            List of normalized resource record dictionaries.
        """
        # Build optional JSON query parameters for filters, field projection, and page size.
        params: dict[str, str | int] = {}
        if filters is not None:
            params["filters"] = json.dumps(filters)
        # Serialize requested column projection when supplied.
        if fields is not None:
            params["fields"] = json.dumps(fields)
        # Apply optional `limit_page_length` cap when supplied by caller.
        if limit_page_length is not None:
            params["limit_page_length"] = int(limit_page_length)
        # Fetch collection via `get_resource` and normalize dict records safely.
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
        """Create an ``HD Ticket`` in Frappe Helpdesk and return its assigned ticket identifier.

        Args:
            subject: Ticket title (automatically truncated to Frappe's 140-char limit).
            description: Detailed ticket description body.
            priority: Priority label (e.g. ``"Urgent"``, ``"High"``, ``"Medium"``).
            agent_group: Optional Frappe steward team / queue slug.
            ticket_type: Frappe ``HD Ticket Type`` category.
            raised_by: Optional requester email address.
            extra: Optional extra custom field mappings merged into the payload.

        Returns:
            Assigned Frappe ``HD Ticket`` document name string.
        """
        # Assemble core `HD Ticket` fields enforcing Frappe's 140-char subject limit.
        payload: dict[str, Any] = {
            "subject": subject[:140],
            # Normalize plain text or Markdown descriptions into Frappe TipTap HTML.
            "description": ensure_tiptap_html(description),
            "priority": priority,
            "ticket_type": ticket_type,
        }
        # Attach optional steward queue, requester email, and custom field overrides.
        if agent_group:
            payload["agent_group"] = agent_group
        if raised_by:
            payload["raised_by"] = raised_by
        # Merge optional custom fields (such as survey IRB metadata) into ticket payload.
        if extra:
            payload.update(extra)
        # Submit ticket via shared `post_resource` and extract assigned document name.
        resp = self.post_resource("HD Ticket", payload)
        ticket_id = str(resp.json()["data"]["name"])
        # Emit structured audit log recording ticket ID, owning queue, and priority.
        log_event(
            FRAPPE_LOGGER,
            logging.INFO,
            "Frappe HD Ticket created",
            # Bind ticket identifiers for SIEM/JSONL log correlation.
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
        """Attach a Frappe ``Comment`` document to ``(doctype, name)``.

        Args:
            doctype: Target reference DocType (e.g. ``"HD Ticket"``).
            name: Target document primary key.
            content: Comment text body to attach.
            comment_type: Frappe comment classification (defaults to ``"Comment"``).

        Returns:
            Successful ``requests.Response`` from Frappe's ``Comment`` REST endpoint.
        """
        # Post comment referencing `(doctype, name)` via shared `post_resource`.
        return self.post_resource(
            "Comment",
            {
                # Bind comment classification, target reference, and body content.
                "comment_type": comment_type,
                "reference_doctype": doctype,
                "reference_name": name,
                "content": ensure_tiptap_html(content),
            },
        )
