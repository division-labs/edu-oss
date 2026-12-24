"""Seed Frappe Helpdesk with edu-oss Domain Steward teams, realistic IR tickets, and KB articles."""

from __future__ import annotations

import json
import os
import runpy
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from dotenv import load_dotenv
from markdown_it import MarkdownIt
import requests

_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from frappe_client import SharedFrappeClient

load_dotenv()

MD_RENDERER = MarkdownIt("commonmark").enable("table")

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = str(_REPO_ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
from runtime_secrets import get_secret

FRAPPE_URL = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
FRAPPE_USER = os.getenv("FRAPPE_USER", "Administrator")
FRAPPE_PASSWORD = get_secret("FRAPPE_PASSWORD", "admin")
SUPERSET_URL = os.getenv("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
SUPERSET_USER = os.getenv("SUPERSET_USER", "admin")
SUPERSET_PASSWORD = get_secret("SUPERSET_PASSWORD", "admin")
DAGSTER_URL = os.getenv("DAGSTER_URL", "http://127.0.0.1:3000").rstrip("/")
OPENMETADATA_UI_URL = os.getenv("OPENMETADATA_HOST", "http://127.0.0.1:8585").rstrip("/")
EDUAI_URL = f"http://127.0.0.1:{os.getenv('IR_AI_PORT', '8502')}"
COOKBOOK_URL = os.getenv("COOKBOOK_URL", "http://127.0.0.1:3080").rstrip("/")


def resolve_public_urls() -> dict[str, str]:
    """Resolve browser-facing public URLs, falling back to internal/local URLs in dev.

    Returns:
        Dictionary mapping service keys (``frappe``, ``superset``, ``dagster``,
        ``openmetadata``, ``cookbook``, ``eduai``) to public base URLs.
    """
    # Read internal service base URLs first as dev/localhost fallbacks.
    frappe_base = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
    superset_base = os.getenv("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
    dagster_base = os.getenv("DAGSTER_URL", "http://127.0.0.1:3000").rstrip("/")
    # Resolve OpenMetadata, Zensical Cookbook, and EduAI internal base URLs.
    om_base = os.getenv("OPENMETADATA_HOST", "http://127.0.0.1:8585").rstrip("/")
    cookbook_base = os.getenv("COOKBOOK_URL", "http://127.0.0.1:3080").rstrip("/")
    eduai_base = f"http://127.0.0.1:{os.getenv('IR_AI_PORT', '8502')}".rstrip("/")
    # Prefer `*_PUBLIC_URL` overrides (Caddy subdomain/path URLs) when configured.
    return {
        "frappe": os.getenv("FRAPPE_PUBLIC_URL", frappe_base).rstrip("/"),
        "superset": os.getenv("SUPERSET_PUBLIC_URL", superset_base).rstrip("/"),
        "dagster": os.getenv("DAGSTER_PUBLIC_URL", dagster_base).rstrip("/"),
        # Public links for OpenMetadata, Cookbook, and EduAI embedded in tickets/hub.
        "openmetadata": os.getenv("OPENMETADATA_PUBLIC_URL", om_base).rstrip("/"),
        "cookbook": os.getenv("COOKBOOK_PUBLIC_URL", cookbook_base).rstrip("/"),
        "eduai": os.getenv("EDUAI_PUBLIC_URL", eduai_base).rstrip("/"),
    }


_PUBLIC_URLS = resolve_public_urls()
FRAPPE_PUBLIC_URL = _PUBLIC_URLS["frappe"]
SUPERSET_PUBLIC_URL = _PUBLIC_URLS["superset"]
DAGSTER_PUBLIC_URL = _PUBLIC_URLS["dagster"]
OPENMETADATA_PUBLIC_URL = _PUBLIC_URLS["openmetadata"]
COOKBOOK_PUBLIC_URL = _PUBLIC_URLS["cookbook"]
EDUAI_PUBLIC_URL = _PUBLIC_URLS["eduai"]


def _origin_for_prefixed_url(url: str, path_prefix: str) -> str:
    """Strip a single-host path prefix (e.g. ``/helpdesk``, ``/superset``) to obtain the root origin.

    Args:
        url: Full public URL possibly ending in ``path_prefix``.
        path_prefix: Reverse-proxy path suffix to strip when exact-matched.

    Returns:
        Normalized origin URL string without trailing slash or ``path_prefix``.
    """
    parsed = urlparse(url)
    if parsed.path.rstrip("/") == path_prefix and parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return url.rstrip("/")


FRAPPE_PUBLIC_ORIGIN = _origin_for_prefixed_url(FRAPPE_PUBLIC_URL, "/helpdesk")
SUPERSET_PUBLIC_ORIGIN = _origin_for_prefixed_url(SUPERSET_PUBLIC_URL, "/superset")

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.brand_tokens import BRAND_PALETTE, FONT_DISPLAY, FONT_SANS, KANBAN_STATUS_PILLS

SLA_TO_PRIORITY = {
    "P1_Critical": "Urgent",
    "P2_Urgent": "High",
    "P3_Standard": "Medium",
    "P4_Strategic": "Low",
}


class FrappeClient(SharedFrappeClient):
    """Domain-specific Frappe Helpdesk client extending SharedFrappeClient for seeding teams, tickets & UI."""

    def __init__(self, base_url: str, username: str, password: str) -> None:
        """Authenticate a persistent ``requests.Session`` against Frappe Helpdesk.

        Args:
            base_url: Frappe Helpdesk HTTP base URL.
            username: Service account username (e.g., ``"Administrator"``).
            password: Service account password.
        """
        super().__init__(base_url, username, password, timeout=30)

    def ensure_team(self, team_name: str, members: list[str] | None = None) -> None:
        """Create or update an ``HD Team`` queue with its assigned agent members.

        Args:
            team_name: Canonical Frappe ``HD Team`` name (e.g., ``"ir-core-analytics"``).
            members: Optional list of Frappe user emails assigned to the team.
        """
        # Format child table rows for Frappe `HD Team.users` field.
        users = [{"user": u} for u in (members or ["Administrator"])]
        # Query existing `HD Team` document matching `team_name`.
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Team",
            # Filter `HD Team` doctype by unique `team_name`.
            params={"filters": f'[["team_name","=","{team_name}"]]'},
            # Apply 15s HTTP timeout on team update.
            timeout=15,
        )
        r.raise_for_status()
        # Update existing HD Team in place via PUT, else create via POST.
        existing = r.json().get("data", [])
        if existing:
            self.session.put(
                # Update team name and member child table on existing `HD Team`.
                f"{self.base_url}/api/resource/HD Team/{existing[0]['name']}",
                json={"team_name": team_name, "users": users},
                # Enforce 15s timeout and check HTTP 2xx on creation.
                timeout=15,
            ).raise_for_status()
            return
        # Insert new `HD Team` document when not found.
        self.session.post(
            f"{self.base_url}/api/resource/HD Team",
            # Submit team display name and agent roster with a 15s HTTP timeout.
            json={"team_name": team_name, "users": users},
            timeout=15,
        ).raise_for_status()

    def ensure_ticket(
        self,
        subject: str,
        description: str,
        priority: str,
        agent_group: str,
        raised_by: str = "ir-steward@eduoss.local",
        status: str = "Open",
        ticket_type: str = "Ad-Hoc Data Request",
    ) -> str:
        """Idempotently upsert a seeded ``HD Ticket`` matching ``subject`` and ``description``.

        Args:
            subject: Ticket subject line.
            description: Ticket Markdown/plain-text body.
            priority: Frappe priority (``Urgent``, ``High``, ``Medium``, ``Low``).
            agent_group: Target ``HD Team`` queue name.
            raised_by: Requester email address.
            status: Desired workflow status (e.g., ``Open``, ``In Progress``, ``QA``).
            ticket_type: Frappe ``HD Ticket Type`` label.

        Returns:
            Frappe ``HD Ticket`` document name/ID string.
        """
        # Assemble complete `HD Ticket` creation payload.
        payload = {
            "subject": subject,
            "description": description,
            # Sync priority, queue, status, and ticket type without recreating.
            "priority": priority,
            # Target steward team, requester email, workflow state, and intake type.
            "agent_group": agent_group,
            "raised_by": raised_by,
            "status": status,
            # Update ticket type and enforce 15s HTTP timeout.
            "ticket_type": ticket_type,
        }
        # Query existing `HD Ticket` by exact subject to preserve idempotency.
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Ticket",
            # Filter exact subject and fetch description + raised_by for drift detection.
            params={
                "filters": f'[["subject","=","{subject}"]]',
                "fields": '["name","description","raised_by"]',
            },
            # Wait up to 15s for Frappe REST update.
            timeout=15,
        )
        # Parse existing tickets matching subject and update or replace stale record.
        r.raise_for_status()
        existing = r.json().get("data", [])
        if existing:
            tname = str(existing[0]["name"])
            # Update mutable workflow fields in place if description & requester match.
            if existing[0].get("description") == description and existing[0].get("raised_by") == raised_by:
                # Patch mutable ticket attributes (`priority`, `agent_group`, `status`, `ticket_type`).
                self.session.put(
                    # Target existing `HD Ticket` document by name.
                    f"{self.base_url}/api/resource/HD Ticket/{tname}",
                    # Build partial update dictionary for mutable ticket workflow fields.
                    json={
                        "priority": priority,
                        "agent_group": agent_group,
                        # Update workflow status column and ticket category without recreating the ticket.
                        "status": status,
                        "ticket_type": ticket_type,
                    },
                    timeout=15,
                ).raise_for_status()
                # Return preserved Frappe ticket ID after in-place update succeeds.
                return tname
            # Delete stale ticket when seeded description/requester changed across releases.
            self.session.delete(f"{self.base_url}/api/resource/HD Ticket/{tname}", timeout=15).raise_for_status()
        # Create new `HD Ticket` via POST; Frappe forces initial status `Open`, then PUTs target status.
        res = self.session.post(
            f"{self.base_url}/api/resource/HD Ticket",
            # Send full initial ticket payload with 15s timeout.
            json=payload,
            timeout=15,
        )
        res.raise_for_status()
        tname = str(res.json()["data"]["name"])
        # Transition newly created ticket to desired non-Open workflow column if needed.
        if status != "Open":
            self.session.put(
                f"{self.base_url}/api/resource/HD Ticket/{tname}",
                # Apply target workflow column (`In Progress`, `On Hold`, `QA`, `Closed`).
                json={"status": status},
                timeout=15,
            ).raise_for_status()
        return tname

    def ensure_ticket_assignment(self, ticket_id: str, assignee: str = "ir_analyst@eduoss.local") -> None:
        """Assign ``ticket_id`` to ``assignee`` via Frappe's ``assign_to.add`` RPC.

        Args:
            ticket_id: Target ``HD Ticket`` document name.
            assignee: Frappe user email to assign.
        """
        self.session.post(
            f"{self.base_url}/api/method/frappe.desk.form.assign_to.add",
            json={"doctype": "HD Ticket", "name": ticket_id, "assign_to": [assignee]},
            timeout=15,
        )

    def ensure_ticket_comment(
        self,
        ticket_id: str,
        content: str,
        commented_by: str = "ir_analyst@eduoss.local",
        is_pinned: int = 0,
    ) -> None:
        """Append an internal ``HD Ticket Comment`` if not already present.

        Args:
            ticket_id: Parent ``HD Ticket`` ID.
            content: Comment body text.
            commented_by: Author Frappe user email.
            is_pinned: ``1`` to pin comment in Helpdesk UI, else ``0``.
        """
        # Fetch existing comments and skip insert when matching 40-char prefix exists.
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Ticket Comment",
            # Filter existing internal comments belonging to `ticket_id`.
            params={
                "filters": f'[["reference_ticket","=","{ticket_id}"]]',
                "fields": '["name","content"]',
            },
            timeout=15,
        )
        # Avoid duplicate seeded comments across repeated `seed_frappe_helpdesk` runs.
        if r.ok and any(content[:40] in str(c.get("content", "")) for c in r.json().get("data", [])):
            return
        # Insert internal steward comment via `HD Ticket Comment` REST resource.
        self.session.post(
            f"{self.base_url}/api/resource/HD Ticket Comment",
            json={
                # Attach comment to parent ticket with author and optional pin flag.
                "reference_ticket": ticket_id,
                "commented_by": commented_by,
                "is_pinned": is_pinned,
                # Store Markdown/text comment content and enforce HTTP 2xx.
                "content": content,
            },
            timeout=15,
        ).raise_for_status()

    def ensure_ticket_reply(
        self,
        ticket_id: str,
        subject: str,
        content: str,
        sender: str = "ir_analyst@eduoss.local",
        sent_or_received: str = "Sent",
    ) -> None:
        """Append an outbound/inbound ``Communication`` email reply onto ``ticket_id``.

        Args:
            ticket_id: Parent ``HD Ticket`` ID.
            subject: Base ticket subject prefixed with ``Re: ``.
            content: Reply body text.
            sender: Sender email address.
            sent_or_received: ``"Sent"`` or ``"Received"``.
        """
        # Deduplicate replies against existing Communications on the ticket.
        r = self.session.get(
            f"{self.base_url}/api/resource/Communication",
            # Query Email/Communication records linked to `HD Ticket` `ticket_id`.
            params={
                "filters": f'[["reference_doctype","=","HD Ticket"],["reference_name","=","{ticket_id}"]]',
                "fields": '["name","content"]',
            },
            timeout=15,
        )
        # Skip insertion if the first 40 chars of `content` already exist.
        if r.ok and any(content[:40] in str(c.get("content", "")) for c in r.json().get("data", [])):
            return
        # Insert `Communication` email thread item linked to the `HD Ticket`.
        self.session.post(
            f"{self.base_url}/api/resource/Communication",
            json={
                # Mark as Email Communication thread on the parent HD Ticket.
                "communication_type": "Communication",
                "communication_medium": "Email",
                "subject": f"Re: {subject}",
                "content": content,
                # Track direction (`Sent`/`Received`), sender, and parent ticket ref.
                "sent_or_received": sent_or_received,
                "sender": sender,
                "reference_doctype": "HD Ticket",
                # Link Communication record to parent `ticket_id` document.
                "reference_name": ticket_id,
            },
            timeout=15,
        ).raise_for_status()

    def ensure_article_category(self, category_name: str) -> str:
        """Return existing ``HD Article Category`` ID or create a new one.

        Args:
            category_name: Knowledge Base category display name.

        Returns:
            Frappe ``HD Article Category`` document name/ID.
        """
        # Check whether the requested KB category already exists in Frappe.
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Article Category",
            # Filter category resource by exact `category_name`.
            params={"filters": f'[["category_name","=","{category_name}"]]'},
            timeout=15,
        )
        r.raise_for_status()
        # Return existing category document ID when already present.
        existing = r.json().get("data", [])
        if existing:
            return str(existing[0]["name"])
        # Create missing KB category and return its assigned document name.
        res = self.session.post(
            f"{self.base_url}/api/resource/HD Article Category",
            # Send minimal category payload with 15s timeout.
            json={"category_name": category_name},
            timeout=15,
        )
        res.raise_for_status()
        return str(res.json()["data"]["name"])

    def ensure_article(self, title: str, markdown_text: str, category: str) -> str:
        """Render Markdown to HTML and upsert a published ``HD Article`` in Frappe KB.

        Args:
            title: Knowledge Base article title.
            markdown_text: Source Markdown content rendered via ``MarkdownIt``.
            category: Parent ``HD Article Category`` document name.

        Returns:
            Frappe ``HD Article`` document name/ID string.
        """
        # Convert CommonMark + GFM tables into clean HTML for Frappe's rich-text KB viewer.
        html_content = MD_RENDERER.render(markdown_text)
        # Look up existing `HD Article` by exact title.
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Article",
            # Match `HD Article` title field exactly.
            params={"filters": f'[["title","=","{title}"]]'},
            timeout=15,
        )
        r.raise_for_status()
        # Update existing KB article HTML in place, else create a newly published article.
        existing = r.json().get("data", [])
        if existing:
            art_name = str(existing[0]["name"])
            # Overwrite HTML body, category, and ensure `Published` visibility.
            self.session.put(
                f"{self.base_url}/api/resource/HD Article/{art_name}",
                # Sync HTML body, category, and Published flag.
                json={"content": html_content, "category": category, "status": "Published"},
                timeout=15,
            ).raise_for_status()
            return art_name
        # Insert new `Published` KB article when title does not exist yet.
        res = self.session.post(
            f"{self.base_url}/api/resource/HD Article",
            json={
                # Article title, rendered HTML body, category link, and Published status.
                "title": title,
                "content": html_content,
                "category": category,
                # Publish immediately so portal requesters can view deflection guides.
                "status": "Published",
            },
            timeout=15,
        )
        res.raise_for_status()
        return str(res.json()["data"]["name"])

    def cleanup_upstream_defaults(self) -> None:
        """Remove upstream Frappe Helpdesk SaaS boilerplate items not part of edu-oss."""
        # Delete Frappe's stock sample ticket ("Welcome to Helpdesk") if present.
        for subject in ("Welcome to Helpdesk",):
            # Search stock tickets matching boilerplate subject string.
            r = self.session.get(
                f"{self.base_url}/api/resource/HD Ticket",
                params={"filters": f'[["subject","=","{subject}"]]'},
                # Enforce 15s HTTP timeout on category deletion.
                timeout=15,
            )
            # Remove every matching boilerplate ticket row returned by the query.
            if r.ok:
                for row in r.json().get("data", []):
                    self.session.delete(f"{self.base_url}/api/resource/HD Ticket/{row['name']}", timeout=15)

        # Clean orphaned Communication threads left from deleted welcome tickets.
        comm_resp = self.session.get(
            f"{self.base_url}/api/resource/Communication",
            # Match subject substring left by initial Frappe welcome mail.
            params={"filters": '[["subject","like","%Welcome to Helpdesk%"]]', "fields": '["name"]'},
            timeout=15,
        )
        if comm_resp.ok:
            # Delete each orphaned welcome Communication record.
            for row in comm_resp.json().get("data", []):
                self.session.delete(f"{self.base_url}/api/resource/Communication/{row['name']}", timeout=15)

        # Delete stock Frappe Intro article and retired SOP articles moved to Cookbook.
        for art_title in (
            "Introduction",
            "SOP-01: IPEDS Fall Enrollment Runbook",
            # Retired onboarding guide now hosted exclusively in Zensical Cookbook.
            "Onboarding: New Analytics Engineer (30-60-90 Days)",
        ):
            # Look up deprecated Saved Reply title.
            r = self.session.get(
                # Query articles still linked to this category ID.
                f"{self.base_url}/api/resource/HD Article",
                # Filter KB article by legacy/boilerplate title.
                params={"filters": f'[["title","=","{art_title}"]]'},
                timeout=15,
            )
            # Delete matching retired/boilerplate KB articles.
            if r.ok:
                for row in r.json().get("data", []):
                    self.session.delete(f"{self.base_url}/api/resource/HD Article/{row['name']}", timeout=15)

        # Remove legacy lowercase `edu-oss ...` Desk objects superseded by Title-Case `EduOSS ...`.
        for old_doctype, old_name in (
            ("Kanban Board", "edu-oss Triage Board"),
            ("Kanban Board", "EduOSS Triage Board"),
            ("Workspace", "edu-oss Hub"),
            # Legacy PM Dashboard & Kanban Script names replaced in v0.5.0.
            ("Dashboard", "edu-oss PM Dashboard"),
            ("Client Script", "edu-oss Kanban Layout Fix"),
        ):
            # Look up superseded Desk record before issuing DELETE.
            r_old = self.session.get(
                f"{self.base_url}/api/resource/{old_doctype}",
                # Query exact legacy doctype name before issuing DELETE.
                params={"filters": f'[["name","=","{old_name}"]]'},
                timeout=15,
            )
            # Delete superseded object only if it exists in MariaDB.
            if r_old.ok and r_old.json().get("data"):
                self.session.delete(f"{self.base_url}/api/resource/{old_doctype}/{old_name}", timeout=15)

        # Remove older ampersand-named Saved Reply superseded by `... and Cooldown Gate`.
        for sr_title in ("Campus Survey IRB & Cooldown Gate",):
            # Look up upstream SaaS team names unused in campus IR workflows.
            r = self.session.get(
                f"{self.base_url}/api/resource/HD Saved Reply",
                # Filter Saved Reply records by legacy ampersand title.
                params={"filters": f'[["name","=","{sr_title}"]]'},
                timeout=15,
            )
            # Delete matching deprecated Saved Reply if found.
            if r.ok:
                for row in r.json().get("data", []):
                    self.session.delete(f"{self.base_url}/api/resource/HD Saved Reply/{row['name']}", timeout=15)

        # Remove stock Frappe SaaS teams ("Billing", "Product Experts").
        for team_name in ("Billing", "Product Experts"):
            # Query upstream default ticket type name.
            r = self.session.get(
                f"{self.base_url}/api/resource/HD Team",
                # Filter `HD Team` by stock SaaS team name.
                params={"filters": f'[["team_name","=","{team_name}"]]'},
                timeout=15,
            )
            # Delete stock SaaS team record when present.
            if r.ok:
                for row in r.json().get("data", []):
                    self.session.delete(f"{self.base_url}/api/resource/HD Team/{row['name']}", timeout=15)

        # Delete stock Question/Bug/Incident ticket types replaced by IR intake types.
        for ttype in ("Question", "Bug", "Incident"):
            r = self.session.get(
                f"{self.base_url}/api/resource/HD Ticket Type",
                # Filter `HD Ticket Type` by stock boilerplate type name.
                params={"filters": f'[["name","=","{ttype}"]]'},
                timeout=15,
            )
            # Delete upstream ticket type when present.
            if r.ok and r.json().get("data"):
                self.session.delete(f"{self.base_url}/api/resource/HD Ticket Type/{ttype}", timeout=15)

        # Disable Frappe's `Unspecified` fallback ticket type (linked internally, cannot delete).
        unspec = self.session.get(
            # Disable `Unspecified` fallback ticket type in place.
            f"{self.base_url}/api/resource/HD Ticket Type/Unspecified",
            timeout=15,
        )
        # Flip `disabled=1` only if still active.
        if unspec.ok and not unspec.json().get("data", {}).get("disabled"):
            self.session.put(
                f"{self.base_url}/api/resource/HD Ticket Type/Unspecified",
                # Soft-disable Frappe's stock Unspecified type instead of deleting referenced rows.
                json={"disabled": 1},
                timeout=15,
            )

        # Prune any empty non-General KB categories left behind after article cleanup.
        for cat_row in self.session.get(
            f"{self.base_url}/api/resource/HD Article Category",
            # Fetch up to 50 KB categories to identify unused non-General folders.
            params={"fields": '["name","category_name"]', "limit_page_length": 50},
            timeout=15,
        ).json().get("data", []):
            if cat_row.get("category_name") != "General":
                # Check if any articles remain in this category before deleting it.
                arts = self.session.get(
                    f"{self.base_url}/api/resource/HD Article",
                    params={"filters": f'[["category","=","{cat_row["name"]}"]]'},
                    timeout=15,
                )
                # Delete non-General category only when zero articles reference it.
                if arts.ok and not arts.json().get("data"):
                    self.session.delete(
                        # Issue DELETE on empty non-General `HD Article Category`.
                        f"{self.base_url}/api/resource/HD Article Category/{cat_row['name']}",
                        timeout=15,
                    )

    def configure_sla_and_types(self) -> None:
        """Align Standard SLA, 5 concise IR workflow statuses, and 5 Ticket Types."""
        # Define 5 monochrome workflow statuses matching the Kanban board columns.
        status_specs = [
            {"label_agent": "Open", "order": 1, "category": "Open", "color": "Gray", "different_view": 0, "enabled": 1},
            {"label_agent": "In Progress", "order": 2, "category": "Open", "color": "Gray", "different_view": 0, "enabled": 1},
            {
                # Customers see `Awaiting Response` when agents place a ticket `On Hold`.
                "label_agent": "On Hold",
                "order": 3,
                "category": "Paused",
                "color": "Gray",
                # Enable customer-facing label override for paused tickets.
                "different_view": 1,
                "label_customer": "Awaiting Response",
                "enabled": 1,
            },
            # QA and Closed terminal/review columns.
            {"label_agent": "QA", "order": 4, "category": "Resolved", "color": "Gray", "different_view": 0, "enabled": 1},
            {"label_agent": "Closed", "order": 5, "category": "Resolved", "color": "Gray", "different_view": 0, "enabled": 1},
        ]
        for st in status_specs:
            # Upsert each `HD Ticket Status`, skipping no-op writes on `Closed`.
            sname = str(st["label_agent"])
            # Check if `HD Ticket Type` already exists before creating it.
            r = self.session.get(
                f"{self.base_url}/api/resource/HD Ticket Status",
                # Fetch current color/order to avoid unnecessary writes on `Closed`.
                params={"filters": f'[["name","=","{sname}"]]', "fields": '["name","color","order"]'},
                # Enforce 15s HTTP timeout on Standard SLA PUT.
                timeout=15,
            )
            r.raise_for_status()
            # Inspect returned rows; update in place when present.
            existing_rows = r.json().get("data", [])
            if existing_rows:
                # Only adjust color/order on stock `Closed` status to avoid validation errors.
                if sname == "Closed":
                    cur = existing_rows[0]
                    if cur.get("color") == st["color"] and cur.get("order") == st["order"]:
                        continue
                    # Update only color and order on protected `Closed` status.
                    update_payload = {"color": st["color"], "order": st["order"]}
                else:
                    update_payload = st
                # Apply status PUT update onto `HD Ticket Status`.
                self.session.put(
                    f"{self.base_url}/api/resource/HD Ticket Status/{sname}",
                    # Persist status color, order, and customer-view override.
                    json=update_payload,
                    timeout=15,
                ).raise_for_status()
            else:
                # Insert custom status (`In Progress`, `QA`) when absent.
                self.session.post(f"{self.base_url}/api/resource/HD Ticket Status", json=st, timeout=15).raise_for_status()

        # Migrate any legacy `Replied`/`Resolved` tickets to `On Hold`/`QA` and disable old statuses.
        for old_status, target_status in (("Replied", "On Hold"), ("Resolved", "QA")):
            # Fetch tickets still carrying the deprecated status string.
            tr = self.session.get(
                f"{self.base_url}/api/resource/HD Ticket",
                # Limit migration scan to 200 tickets per deprecated status.
                params={"filters": f'[["status","=","{old_status}"]]', "fields": '["name"]', "limit_page_length": 200},
                timeout=15,
            )
            # Reassign open tickets off deprecated status before disabling the status record.
            if tr.ok:
                for row in tr.json().get("data", []):
                    # Move each ticket to the replacement status column.
                    self.session.put(
                        f"{self.base_url}/api/resource/HD Ticket/{row['name']}",
                        json={"status": target_status},
                        timeout=15,
                    )
            # Look up the deprecated `HD Ticket Status` record to disable it.
            sr = self.session.get(
                f"{self.base_url}/api/resource/HD Ticket Status",
                params={"filters": f'[["name","=","{old_status}"]]'},
                timeout=15,
            )
            # Disable deprecated status once no tickets remain on it.
            if sr.ok and sr.json().get("data"):
                self.session.put(
                    # Disable legacy status in place without breaking historical links.
                    f"{self.base_url}/api/resource/HD Ticket Status/{old_status}",
                    json={"enabled": 0},
                    timeout=15,
                )

        # Configure 4-tier Standard SLA response/resolution targets and Mon-Fri 08:00-17:00 workdays.
        self.session.put(
            f"{self.base_url}/api/resource/HD Service Level Agreement/Standard",
            json={
                "priorities": [
                    # Urgent=1h/4h, High=4h/48h, Medium(default)=24h/7d, Low=72h/14d.
                    {"priority": "Urgent", "response_time": 3600, "resolution_time": 14400, "default_priority": 0},
                    {"priority": "High", "response_time": 14400, "resolution_time": 172800, "default_priority": 0},
                    # Medium is default priority (24h response, 7d resolution).
                    {"priority": "Medium", "response_time": 86400, "resolution_time": 604800, "default_priority": 1},
                    {"priority": "Low", "response_time": 259200, "resolution_time": 1209600, "default_priority": 0},
                ],
                # Standard campus business hours Monday through Friday 08:00-17:00.
                "support_and_resolution": [
                    # Apply 8am-5pm support window for every weekday.
                    {"workday": d, "start_time": "08:00:00", "end_time": "17:00:00"}
                    for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
                ],
            },
            timeout=15,
        ).raise_for_status()

        # Ensure the 5 IR-specific `HD Ticket Type` categories exist.
        ticket_types = [
            "Ad-Hoc Data Request",
            "Dashboard Access or Bug",
            # Distinguish external statutory surveys from IRB human-subjects surveys.
            "External Institutional Survey",
            "Campus Human-Subjects Survey",
            "Strategic Project Proposal",
        ]
        # Upsert each IR ticket type idempotently via exact-name lookup.
        for ttype in ticket_types:
            r = self.session.get(
                f"{self.base_url}/api/resource/HD Ticket Type",
                # Filter ticket types by exact name string.
                params={"filters": f'[["name","=","{ttype}"]]'},
                timeout=15,
            )
            r.raise_for_status()
            # Insert missing IR ticket type.
            if not r.json().get("data"):
                self.session.post(
                    f"{self.base_url}/api/resource/HD Ticket Type",
                    # Create ticket type document with 15s HTTP timeout.
                    json={"name": ttype},
                    timeout=15,
                ).raise_for_status()

    def ensure_survey_custom_fields(self) -> None:
        """Seed structured Campus Human-Subjects Survey intake fields on HD Ticket."""
        # Conditionally show IRB and survey window fields only when ticket_type matches human-subjects surveys.
        cond = "eval:doc.ticket_type=='Campus Human-Subjects Survey'"
        specs = [
            # Instrument code and IRB approval identifier fields.
            ("HD Ticket-custom_instrument_code", "custom_instrument_code", "Survey Instrument Code", "Data", "ticket_type"),
            ("HD Ticket-custom_irb_approval_number", "custom_irb_approval_number", "IRB Approval Number", "Data", "custom_instrument_code"),
            # Proposed launch start and end dates evaluated by Dagster's cooldown sensor.
            ("HD Ticket-custom_proposed_start_date", "custom_proposed_start_date", "Proposed Start Date", "Date", "custom_irb_approval_number"),
            ("HD Ticket-custom_proposed_end_date", "custom_proposed_end_date", "Proposed End Date", "Date", "custom_proposed_start_date"),
        ]
        # Upsert each Custom Field idempotently so repeated seeds update labels/conditions cleanly.
        for cf_name, fieldname, label, fieldtype, insert_after in specs:
            payload = {
                # Bind Custom Field to `HD Ticket` with field name and visible label.
                "dt": "HD Ticket",
                "fieldname": fieldname,
                "label": label,
                # Set field type, layout anchor, and conditional visibility formula.
                "fieldtype": fieldtype,
                "insert_after": insert_after,
                "depends_on": cond,
            }
            # Query Frappe Custom Field registry to decide between PUT (update) and POST (create).
            r = self.session.get(
                f"{self.base_url}/api/resource/Custom Field",
                params={"filters": f'[["name","=","{cf_name}"]]'},
                timeout=15,
            )
            # Fail fast on unexpected Frappe REST errors before mutating metadata.
            r.raise_for_status()
            # Apply idempotent upsert against Frappe's DocType Custom Field API.
            if r.json().get("data"):
                self.session.put(f"{self.base_url}/api/resource/Custom Field/{cf_name}", json=payload, timeout=15).raise_for_status()
            else:
                self.session.post(f"{self.base_url}/api/resource/Custom Field", json={"name": cf_name, **payload}, timeout=15).raise_for_status()

    def ensure_saved_reply(self, title: str, message: str) -> None:
        """Create or update an ``HD Saved Reply`` macro template by title.

        Args:
            title: Saved Reply template name.
            message: Pre-drafted response message body.
        """
        # Look up existing Saved Reply by name and update or insert idempotently.
        r = self.session.get(
            # Send Saved Reply payload and enforce HTTP 2xx.
            f"{self.base_url}/api/resource/HD Saved Reply",
            # Filter `HD Saved Reply` by exact template name.
            params={"filters": f'[["name","=","{title}"]]'},
            # Use 15s HTTP timeout on Saved Reply POST.
            timeout=15,
        )
        r.raise_for_status()
        # Update existing Saved Reply body in place via PUT.
        if r.json().get("data"):
            self.session.put(
                # Overwrite existing macro title and message body.
                f"{self.base_url}/api/resource/HD Saved Reply/{title}",
                # Send title + message body and enforce 15s HTTP timeout.
                json={"title": title, "message": message},
                timeout=15,
            ).raise_for_status()
            return
        # Insert new Saved Reply macro when not yet seeded.
        self.session.post(
            f"{self.base_url}/api/resource/HD Saved Reply",
            # Pass title and pre-drafted template text.
            json={"title": title, "message": message},
            timeout=15,
        ).raise_for_status()

    def ensure_pm_dashboard(self) -> None:
        """Create Number Cards and Dashboard Charts for ``/app/hd-ticket/view/dashboard``."""
        # Define three top-row KPI Number Cards summarizing open, urgent, and closed tickets.
        cards = [
            {
                # KPI 1: Open / In Progress / QA ticket count card.
                "name": "Open IR Work Items",
                "label": "Open IR Work Items",
                # Count active tickets in Open, In Progress, or QA workflow columns.
                "document_type": "HD Ticket",
                "function": "Count",
                "filters_json": '[["HD Ticket","status","in",["Open","In Progress","QA"],false]]',
                # Restrict card visibility to Helpdesk Desk roles; show daily delta stats.
                "is_public": 0,
                "show_percentage_stats": 1,
                "stats_time_interval": "Daily",
            },
            {
                # KPI 2: P1/P2 Urgent & High priority ticket count card.
                "name": "P1 & P2 Urgent Items",
                "label": "P1 & P2 Urgent Items",
                # Filter `HD Ticket` rows marked Urgent (P1) or High (P2) priority.
                "document_type": "HD Ticket",
                "function": "Count",
                "filters_json": '[["HD Ticket","priority","in",["Urgent","High"],false]]',
                # Keep card private to Desk agents and track daily count deltas.
                "is_public": 0,
                "show_percentage_stats": 1,
                "stats_time_interval": "Daily",
            },
            {
                # KPI 3: Closed ticket throughput count card.
                "name": "Resolved IR Items",
                "label": "Resolved IR Items",
                # Count completed `Closed` tickets for historical throughput tracking.
                "document_type": "HD Ticket",
                "function": "Count",
                "filters_json": '[["HD Ticket","status","=","Closed",false]]',
                # Private to Desk roles with daily percentage trend indicator.
                "is_public": 0,
                "show_percentage_stats": 1,
                "stats_time_interval": "Daily",
            },
        ]
        for card in cards:
            # Upsert each Frappe `Number Card` by name.
            r = self.session.get(
                f"{self.base_url}/api/resource/Number Card",
                # Match existing Number Card record by exact name.
                params={"filters": f'[["name","=","{card["name"]}"]]'},
                timeout=15,
            )
            r.raise_for_status()
            # Update existing Number Card via PUT, else insert via POST.
            if r.json().get("data"):
                self.session.put(f"{self.base_url}/api/resource/Number Card/{card['name']}", json=card, timeout=15).raise_for_status()
            else:
                self.session.post(f"{self.base_url}/api/resource/Number Card", json=card, timeout=15).raise_for_status()

        # Define four Okabe-Ito-colored Group-By `Dashboard Chart` widgets.
        charts = [
            ("Workload by Domain Steward Team", "agent_group", "Bar", "#0072B2"),
            ("Work Mix by Intake Type", "ticket_type", "Bar", "#009E73"),
            # Status pipeline and priority breakdown charts.
            ("Ticket Status Pipeline", "status", "Bar", "#E69F00"),
            ("Priority Distribution", "priority", "Pie", "#D55E00"),
        ]
        for cname, group_field, ctype, color in charts:
            # Query existing `Dashboard Chart` by chart name.
            r = self.session.get(
                f"{self.base_url}/api/resource/Dashboard Chart",
                # Filter `Dashboard Chart` by `chart_name`.
                params={"filters": f'[["chart_name","=","{cname}"]]'},
                timeout=15,
            )
            r.raise_for_status()
            # Assemble Group-By Count chart restricted to Helpdesk Agent/System roles.
            chart_payload = {
                "chart_name": cname,
                "chart_type": "Group By",
                "document_type": "HD Ticket",
                # Count tickets grouped by `group_field` using Bar or Pie layout.
                "group_by_type": "Count",
                "group_by_based_on": group_field,
                "type": ctype,
                "color": color,
                # Omit default filter expression; restrict chart visibility to Helpdesk roles.
                "filters_json": "[]",
                "is_public": 0,
                "roles": [{"role": "Agent"}, {"role": "Agent Manager"}, {"role": "System Manager"}],
                "timeseries": 0,
            }
            # Upsert `Dashboard Chart` in place via PUT or POST.
            if r.json().get("data"):
                self.session.put(
                    f"{self.base_url}/api/resource/Dashboard Chart/{cname}",
                    # Send complete updated chart JSON payload.
                    json=chart_payload,
                    timeout=15,
                ).raise_for_status()
            else:
                # Insert new `Dashboard Chart` on initial bootstrap.
                self.session.post(
                    f"{self.base_url}/api/resource/Dashboard Chart",
                    # Create new `Dashboard Chart` when absent.
                    json=chart_payload,
                    timeout=15,
                ).raise_for_status()

        # Build Editor.js block layout for the `EduOSS Hub` Desk Workspace.
        ws_name = "EduOSS Hub"
        ws_content = (
            '[{"id":"hdr1","type":"header","data":{"text":"<span class=\\"h4\\">EduOSS Platform &amp; Analytics Hub</span>","col":12}},'
            '{"id":"sc0","type":"shortcut","data":{"shortcut_name":"Platform Portal","col":4}},'
            '{"id":"sc1","type":"shortcut","data":{"shortcut_name":"Superset Analytics","col":4}},'
            '{"id":"sc2","type":"shortcut","data":{"shortcut_name":"EduAI Query Assistant","col":4}},'
            '{"id":"sc3","type":"shortcut","data":{"shortcut_name":"Dagster Orchestration","col":4}},'
            '{"id":"sc4","type":"shortcut","data":{"shortcut_name":"Triage Kanban Board","col":4}},'
            '{"id":"sc5","type":"shortcut","data":{"shortcut_name":"OpenMetadata Governance","col":4}},'
            '{"id":"sc6","type":"shortcut","data":{"shortcut_name":"Zensical Data Cookbook","col":4}},'
            '{"id":"nc1","type":"number_card","data":{"number_card_name":"Open IR Work Items","col":4}},'
            '{"id":"nc2","type":"number_card","data":{"number_card_name":"P1 & P2 Urgent Items","col":4}},'
            '{"id":"nc3","type":"number_card","data":{"number_card_name":"Resolved IR Items","col":4}},'
            '{"id":"ch1","type":"chart","data":{"chart_name":"Workload by Domain Steward Team","col":6}},'
            '{"id":"ch2","type":"chart","data":{"chart_name":"Work Mix by Intake Type","col":6}},'
            '{"id":"ch3","type":"chart","data":{"chart_name":"Ticket Status Pipeline","col":6}},'
            '{"id":"ch4","type":"chart","data":{"chart_name":"Priority Distribution","col":6}}]'
        )
        # Resolve root Portal and OpenMetadata shortcut URLs matching subdomain vs path mode.
        portal_shortcut_url = (
            # Strip `helpdesk.` subdomain in multi-subdomain mode; keep origin otherwise.
            f"{FRAPPE_PUBLIC_ORIGIN}/"
            if FRAPPE_PUBLIC_ORIGIN.endswith("localhost") or not FRAPPE_PUBLIC_ORIGIN.startswith("https://helpdesk.")
            # Preserve path-mode base URL when not on `https://helpdesk.*`.
            else FRAPPE_PUBLIC_ORIGIN.replace("https://helpdesk.", "https://", 1) + "/"
        )
        # Route OpenMetadata shortcut through Frappe SSO bridge when hosted under `/governance`.
        om_shortcut_url = (
            f"{FRAPPE_PUBLIC_ORIGIN}/sso/openmetadata"
            # Switch between `/sso/openmetadata` proxy path and standalone OpenMetadata URL.
            if OPENMETADATA_PUBLIC_URL.rstrip("/").endswith("/governance")
            else f"{OPENMETADATA_PUBLIC_URL}/"
        )
        # Assemble `Workspace` document binding shortcuts, Number Cards, and Charts.
        ws_payload = {
            "name": ws_name,
            "title": ws_name,
            # Display `EduOSS Hub` in Desk sidebar as a public workspace.
            "label": ws_name,
            "public": 1,
            # Place `EduOSS Hub` near top of Desk sidebar with Agent/System roles.
            "sequence_id": 2.0,
            "roles": [{"role": "Agent"}, {"role": "Agent Manager"}, {"role": "System Manager"}],
            # Bind Desk icon, Editor.js layout JSON, and external service shortcuts.
            "icon": "es-line-dashboard",
            "content": ws_content,
            "shortcuts": [
                # Cross-console links for Portal, Superset, EduAI, Dagster, Kanban, OM, Cookbook.
                {"label": "Platform Portal", "type": "URL", "url": portal_shortcut_url},
                {"label": "Superset Analytics", "type": "URL", "url": f"{SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/"},
                {"label": "EduAI Query Assistant", "type": "URL", "url": f"{EDUAI_PUBLIC_URL}/"},
                {"label": "Dagster Orchestration", "type": "URL", "url": f"{DAGSTER_PUBLIC_URL}/"},
                # Deep link to `EduOSS Triage Board` Kanban and governance consoles.
                {"label": "EduOSS Kanban", "type": "URL", "url": f"{FRAPPE_PUBLIC_ORIGIN}/kanban/"},
                {"label": "OpenMetadata Governance", "type": "URL", "url": om_shortcut_url},
                {"label": "Zensical Data Cookbook", "type": "URL", "url": f"{COOKBOOK_PUBLIC_URL}/"},
            ],
            "number_cards": [
                # Bind the three KPI Number Cards into Workspace metadata.
                {"number_card_name": "Open IR Work Items", "label": "Open IR Work Items"},
                {"number_card_name": "P1 & P2 Urgent Items", "label": "P1 & P2 Urgent Items"},
                {"number_card_name": "Resolved IR Items", "label": "Resolved IR Items"},
            ],
            "charts": [
                # Bind the four Group-By Dashboard Charts into Workspace metadata.
                {"chart_name": "Workload by Domain Steward Team", "label": "Workload by Domain Steward Team"},
                {"chart_name": "Work Mix by Intake Type", "label": "Work Mix by Intake Type"},
                # Bind status pipeline and priority distribution charts.
                {"chart_name": "Ticket Status Pipeline", "label": "Ticket Status Pipeline"},
                {"chart_name": "Priority Distribution", "label": "Priority Distribution"},
            ],
        }
        # Upsert `Workspace/EduOSS Hub` via PUT if existing, else POST.
        r = self.session.get(
            f"{self.base_url}/api/resource/Workspace",
            # Filter Desk Workspaces by exact `EduOSS Hub` name.
            params={"filters": f'[["name","=","{ws_name}"]]'},
            timeout=15,
        )
        r.raise_for_status()
        # Update existing Workspace or create it on first run.
        if r.json().get("data"):
            self.session.put(f"{self.base_url}/api/resource/Workspace/{ws_name}", json=ws_payload, timeout=15).raise_for_status()
        else:
            self.session.post(f"{self.base_url}/api/resource/Workspace", json=ws_payload, timeout=15).raise_for_status()

        # Upsert standalone `Dashboard/EduOSS PM Dashboard` linking the same cards/charts.
        dash_name = "EduOSS PM Dashboard"
        dash_payload = {
            "dashboard_name": dash_name,
            "module": "Helpdesk",
            # Set as default Helpdesk module dashboard (non-standard so editable).
            "is_default": 1,
            "is_standard": 0,
            # Top row KPI cards + 2x2 half-width chart grid.
            "cards": [
                {"card": "Open IR Work Items"},
                {"card": "P1 & P2 Urgent Items"},
                # Include closed-ticket counter card.
                {"card": "Resolved IR Items"},
            ],
            "charts": [
                # Render all four PM charts in 6-col (`Half`) widths.
                {"chart": "Workload by Domain Steward Team", "width": "Half"},
                {"chart": "Work Mix by Intake Type", "width": "Half"},
                # Bottom row: Status Pipeline and Priority Distribution.
                {"chart": "Ticket Status Pipeline", "width": "Half"},
                {"chart": "Priority Distribution", "width": "Half"},
            ],
        }
        # Query existing `Dashboard` record by name before PUT/POST.
        dr = self.session.get(
            f"{self.base_url}/api/resource/Dashboard",
            # Filter Helpdesk `Dashboard` resource by exact name.
            params={"filters": f'[["dashboard_name","=","{dash_name}"]]'},
            timeout=15,
        )
        dr.raise_for_status()
        # Update existing PM Dashboard or insert on initial bootstrap.
        if dr.json().get("data"):
            self.session.put(f"{self.base_url}/api/resource/Dashboard/{dash_name}", json=dash_payload, timeout=15).raise_for_status()
        else:
            self.session.post(f"{self.base_url}/api/resource/Dashboard", json=dash_payload, timeout=15).raise_for_status()

    def ensure_system_settings_and_light_theme(self) -> None:
        """Complete Frappe setup wizard (setting desktop:home_page=workspace) and enforce Light theme."""
        # Check `System Settings.setup_complete` before invoking setup_wizard RPC.
        ss_resp = self.session.get(
            # Disable complexity check in dev/demo so persona passwords work.
            f"{self.base_url}/api/resource/System Settings/System Settings",
            # Use 15s timeout on System Settings read.
            timeout=15,
        )
        ss_resp.raise_for_status()
        already_complete = bool(ss_resp.json().get("data", {}).get("setup_complete"))
        if not already_complete:
            # Temporarily clear `is_setup_complete` flags so `setup_complete` RPC does not reject.
            ia = self.session.get(
                # Fetch `Installed Applications` singleton before running setup_wizard.
                f"{self.base_url}/api/resource/Installed Applications/Installed Applications",
                # Enforce 15s timeout on `System Settings` update.
                timeout=15,
            )
            if ia.ok:
                # Iterate installed app rows and clear setup-complete flags.
                apps = ia.json().get("data", {}).get("installed_applications", [])
                for row in apps:
                    row["is_setup_complete"] = 0
                # Persist cleared app flags so setup wizard RPC runs cleanly.
                self.session.put(
                    f"{self.base_url}/api/resource/Installed Applications/Installed Applications",
                    # Write cleared `is_setup_complete=0` flags back before wizard RPC.
                    json={"installed_applications": apps},
                    timeout=15,
                ).raise_for_status()
            # Run Frappe's setup wizard RPC to initialize `desktop:home_page` & defaults.
            self.session.post(
                f"{self.base_url}/api/method/frappe.desk.page.setup_wizard.setup_wizard.setup_complete",
                # Supply English/US/Eastern/USD setup defaults as JSON string.
                json={
                    "args": json.dumps(
                        {
                            "language": "English",
                            "country": "United States",
                            # Pin campus Eastern timezone and USD currency.
                            "timezone": "America/New_York",
                            "currency": "USD",
                        }
                    )
                },
                # Allow 30s for Frappe setup wizard initialization RPC.
                timeout=30,
            ).raise_for_status()
        # Pin US/Eastern locale and disable onboarding tour banners.
        self.session.put(
            f"{self.base_url}/api/resource/System Settings/System Settings",
            # Enforce setup_complete=1, en/US/Eastern locale, and suppress tours.
            json={
                "setup_complete": 1,
                "language": "en",
                "country": "United States",
                # Set US Eastern timezone and disable onboarding tour modal.
                "time_zone": "America/New_York",
                "enable_onboarding": 0,
            },
            timeout=15,
        ).raise_for_status()
        # Re-mark all `Installed Applications` complete so Desk never loops back to wizard.
        ia = self.session.get(
            f"{self.base_url}/api/resource/Installed Applications/Installed Applications",
            timeout=15,
        )
        if ia.ok:
            # Restore `is_setup_complete=1` across every installed Frappe app.
            apps = ia.json().get("data", {}).get("installed_applications", [])
            for row in apps:
                row["is_setup_complete"] = 1
            # Persist updated `Installed Applications` child table.
            self.session.put(
                f"{self.base_url}/api/resource/Installed Applications/Installed Applications",
                # Write restored `is_setup_complete=1` array back to Frappe.
                json={"installed_applications": apps},
                timeout=15,
            ).raise_for_status()
        # Enforce Light theme on Administrator and relax demo-only password policy in dev.
        self.session.put(
            # Switch Administrator Desk UI away from dark mode.
            f"{self.base_url}/api/resource/User/Administrator",
            json={"desk_theme": "Light"},
            timeout=15,
        ).raise_for_status()
        # Allow short local demo passwords only outside `EDUOSS_ENV=production`.
        if not is_production_env():
            self.session.put(
                f"{self.base_url}/api/resource/System Settings/System Settings",
                # Relax Frappe password complexity only for non-production local demo credentials.
                json={"enable_password_policy": 0},
                timeout=15,
            ).raise_for_status()

    def ensure_persona_users(self) -> list[str]:
        r"""Provision campus persona accounts with role-scoped Helpdesk vs. Agent permissions.

        Returns:
            List of provisioned Frappe user email addresses.
        """
        # Define System Users (IR Analyst, Platform Admin) and Website Customers (Provost, Dean).
        personas = [
            {
                # IR Analyst Desk persona (`Agent` + `Agent Manager`).
                "email": "ir_analyst@eduoss.local",
                "first_name": "IR",
                "last_name": "Analyst",
                # Agent + Agent Manager grants Desk Kanban and ticket triage access.
                "user_type": "System User",
                "new_password": os.getenv("FRAPPE_DEMO_PASSWORD", "analyst"),
                "roles": [{"role": "Agent"}, {"role": "Agent Manager"}],
            },
            {
                # Platform Admin Desk persona (`System Manager`).
                "email": "admin@eduoss.local",
                "first_name": "Platform",
                "last_name": "Admin",
                # System Manager grants full Frappe Desk + Workspace configuration rights.
                "user_type": "System User",
                "new_password": os.getenv("FRAPPE_PASSWORD", "admin"),
                "roles": [{"role": "Agent"}, {"role": "Agent Manager"}, {"role": "System Manager"}],
            },
            {
                # Provost requester portal persona (`HD Customer`).
                "email": "provost_user@eduoss.local",
                "first_name": "Provost",
                "last_name": "Office",
                # Website User + HD Customer limits Provost to requester Helpdesk portal.
                "user_type": "Website User",
                "new_password": os.getenv("FRAPPE_PROVOST_PASSWORD", "provost"),
                "roles": [{"role": "HD Customer"}],
            },
            {
                # Engineering Dean requester portal persona (`HD Customer`).
                "email": "dean_eng_user@eduoss.local",
                "first_name": "Dean",
                "last_name": "Engineering",
                # Website User + HD Customer limits Dean to requester Helpdesk portal.
                "user_type": "Website User",
                "new_password": os.getenv("FRAPPE_DEAN_PASSWORD", "deaneng"),
                "roles": [{"role": "HD Customer"}],
            },
        ]
        # Track provisioned persona email addresses across the loop.
        seeded: list[str] = []
        for user in personas:
            # Upsert each persona User without sending outbound welcome emails.
            email = str(user["email"])
            payload: dict[str, Any] = {
                # Identify persona account by email and display name.
                "email": email,
                "first_name": user["first_name"],
                "last_name": user["last_name"],
                # Set System User vs Website User, enable silently, and force Light theme.
                "user_type": user["user_type"],
                "enabled": 1,
                "send_welcome_email": 0,
                # Apply Light theme, deterministic demo password, and role assignments.
                "desk_theme": "Light",
                "new_password": user["new_password"],
                "roles": user["roles"],
            }
            self.upsert_resource("User", email, payload)
            # Track seeded persona email before closing Helpdesk onboarding tours.
            seeded.append(email)
        # Dismiss Helpdesk onboarding checklist popups for all seeded accounts.
        self._ensure_helpdesk_polish()
        return seeded

    def _ensure_helpdesk_polish(self) -> None:
        """Mark Helpdesk onboarding complete for Administrator and demo personas."""
        # Skip Helpdesk onboarding modal on `HD Settings`.
        self.session.put(
            f"{self.base_url}/api/resource/HD Settings/HD Settings",
            # Bypass Helpdesk first-run setup modal.
            json={"setup_complete": 1, "initial_helpdesk_name_setup_skipped": 1},
            timeout=15,
        )
        # Mark all 10 stock Helpdesk onboarding steps complete in user JSON metadata.
        step_keys = (
            # Email, agent invite, SLA, first ticket, assignment, and reply steps.
            "setup_email_account",
            "invite_agents",
            # SLA, first ticket, assignment, and reply onboarding steps.
            "setup_sla",
            "create_first_ticket",
            "assign_to_agent",
            "reply_on_ticket",
            # Comment, KB article, contact invite, and customer portal tour steps.
            "comment_on_ticket",
            "first_article",
            "add_invite_contact",
            "explore_customer_portal",
        )
        # Serialize completed onboarding checklist JSON for `User.onboarding_status`.
        onb_json = json.dumps(
            {"helpdesk_onboarding_status": [{"name": k, "completed": True} for k in step_keys]}
        )
        # Apply completed checklist to Administrator only in prod, or all personas in dev/demo.
        uids = (
            ("Administrator",)
            if is_production_env()
            # Expand target list to all seeded demo personas in dev/demo mode.
            else (
                "Administrator",
                # Demo admin, IR analyst, and requester personas.
                "admin@eduoss.local",
                "ir_analyst@eduoss.local",
                # Provost and Engineering Dean Website User accounts.
                "provost_user@eduoss.local",
                "dean_eng_user@eduoss.local",
            )
        )
        for uid in uids:
            # Persist completed onboarding JSON onto each target User record.
            self.session.put(
                # Save `onboarding_status` JSON payload with 10s HTTP timeout.
                f"{self.base_url}/api/resource/User/{uid}",
                # Mark all 10 Helpdesk onboarding checklist items complete.
                json={"onboarding_status": onb_json},
                # Enforce 10s HTTP timeout per persona user update.
                timeout=10,
            )

    def ensure_kanban_board(self) -> None:
        """Expose list-view pill fields, upsert ``EduOSS Triage Board``, and inject CSS/JS."""
        # Mark `agent_group` and `ticket_type` as `in_list_view=1` so Kanban cards render them.
        for field_name in ("agent_group", "ticket_type"):
            ps_name = f"HD Ticket-{field_name}-in_list_view"
            # Build Property Setter payload enabling `in_list_view` on `HD Ticket`.
            ps_payload = {
                "doctype_or_field": "DocField",
                "doc_type": "HD Ticket",
                # Target field `in_list_view` check property set to `"1"`.
                "field_name": field_name,
                "property": "in_list_view",
                "property_type": "Check",
                "value": "1",
            }
            # Query existing Property Setter before PUT/POST.
            pr = self.session.get(
                # Filter `Property Setter` doctype by synthesized record name.
                f"{self.base_url}/api/resource/Property Setter",
                params={"filters": f'[["name","=","{ps_name}"]]'},
                timeout=15,
            )
            pr.raise_for_status()
            # Upsert Property Setter in place via PUT or POST.
            if pr.json().get("data"):
                self.session.put(f"{self.base_url}/api/resource/Property Setter/{ps_name}", json=ps_payload, timeout=15).raise_for_status()
            else:
                self.session.post(f"{self.base_url}/api/resource/Property Setter", json=ps_payload, timeout=15).raise_for_status()

        # Configure 5-column Kanban board tracking `HD Ticket.status` with uniform Gray headers.
        board_name = "EduOSS Kanban"
        board_payload = {
            "kanban_board_name": board_name,
            "reference_doctype": "HD Ticket",
            # Group Kanban columns by `HD Ticket.status` and hide raw field labels.
            "field_name": "status",
            "show_labels": 0,
            "fields": json.dumps(["priority", "agent_group", "ticket_type", "raised_by"]),
            "columns": [
                # Five uniform Gray workflow columns matching `configure_sla_and_types`.
                {"column_name": "Open", "indicator": "Gray"},
                {"column_name": "In Progress", "indicator": "Gray"},
                {"column_name": "On Hold", "indicator": "Gray"},
                # Review (`QA`) and terminal (`Closed`) columns.
                {"column_name": "QA", "indicator": "Gray"},
                {"column_name": "Closed", "indicator": "Gray"},
            ],
        }
        # Fetch existing Kanban Board by name and upsert via PUT or POST.
        r = self.session.get(
            f"{self.base_url}/api/resource/Kanban Board",
            # Match `Kanban Board` record by exact board title.
            params={"filters": f'[["kanban_board_name","=","{board_name}"]]'},
            timeout=15,
        )
        r.raise_for_status()
        # Update existing Kanban Board columns/fields in place or create on first seed.
        if r.json().get("data"):
            self.session.put(f"{self.base_url}/api/resource/Kanban Board/{board_name}", json=board_payload, timeout=15).raise_for_status()
        else:
            self.session.post(f"{self.base_url}/api/resource/Kanban Board", json=board_payload, timeout=15).raise_for_status()
        # Inject shared Client Script CSS/JS for Kanban layout, counts, and pastel pills.
        self._ensure_kanban_layout_script()

    def _ensure_kanban_layout_script(self) -> None:
        """Fix Desk navbar-height offset, locked Kanban columns, scroll fades, counts, text wrap, and pill tags."""
        # Adjust `--navbar-height` dynamically when Desk header.navbar is suppressed.
        no_navbar_css = (
            ":root { --navbar-height: 0px !important; } "
            ".page-head { top: 0px !important; } "
            ".form-tabs-list { top: 60px !important; } "
            ".kanban .kanban-column:not(.add-new-column) { height: calc(100vh - 95px) !important; max-height: calc(100vh - 95px) !important; } "
        )
        # Preserve extra vertical offset for Kanban columns when the Desk top navbar is visible.
        with_navbar_css = (
            ".kanban .kanban-column:not(.add-new-column) { height: calc(100vh - 148px) !important; max-height: calc(100vh - 148px) !important; } "
        )
        # Bind shared pastel status pill tokens from `scripts/brand_tokens.py`.
        p_urg = KANBAN_STATUS_PILLS["urgent"]
        p_high = KANBAN_STATUS_PILLS["high"]
        # Medium, Low, and Neutral pill color tuples.
        p_med = KANBAN_STATUS_PILLS["medium"]
        p_low = KANBAN_STATUS_PILLS["low"]
        p_neu = KANBAN_STATUS_PILLS["neutral"]
        # Compose shared Kanban column, scroll-mask, and priority-pill CSS rules.
        shared_kanban_css = (
            f".kanban {{ padding-top: 10px !important; gap: 12px !important; overflow-x: auto; font-family: {FONT_SANS} !important; -webkit-font-smoothing: antialiased; }} "
            f".kanban .kanban-column:not(.add-new-column) {{ position: relative !important; display: flex !important; flex-direction: column !important; flex: 1 1 0 !important; min-width: 190px !important; max-width: none !important; margin-right: 0 !important; padding: 11px 10px 8px !important; background: {BRAND_PALETTE['bg']} !important; border: 1px solid {BRAND_PALETTE['border']} !important; border-radius: 14px !important; }} "
            ".kanban .kanban-column.add-new-column, .kanban .kanban-column-header .kanban-actions { display: none !important; } "
            ".kanban .kanban-column-header, .kanban .add-card { flex-shrink: 0 !important; } "
            f".kanban .kanban-column-title {{ font-weight: 600 !important; letter-spacing: -0.01em !important; color: {BRAND_PALETTE['ink']} !important; }} "
            f".kanban .add-card {{ height: 30px !important; min-height: 30px !important; margin-bottom: 8px !important; border-radius: 10px !important; background: rgba(255, 255, 255, 0.78) !important; border: 1px solid {BRAND_PALETTE['border']} !important; color: {BRAND_PALETTE['muted']} !important; font-size: 12px !important; transition: background 0.15s ease, border-color 0.15s ease; }} "
            f".kanban .add-card:hover {{ background: {BRAND_PALETTE['surface']} !important; border-color: {BRAND_PALETTE['border_strong']} !important; color: {BRAND_PALETTE['ink']} !important; }} "
            ".kanban .kanban-column-title .eduoss-col-count { display: inline-flex; align-items: center; justify-content: center; margin-left: 6px; padding: 1px 8px; border-radius: 999px; background: rgba(255, 255, 255, 0.92); border: 1px solid rgba(15, 23, 42, 0.08); color: #4b5563; font-size: 11px; font-weight: 600; line-height: 1.45; } "
            ".kanban .kanban-cards { flex: 1 1 auto !important; height: auto !important; max-height: none !important; min-height: 0 !important; overflow-y: auto !important; margin-top: 0 !important; margin-bottom: 0 !important; padding-top: 6px !important; padding-bottom: 34px !important; scrollbar-width: none !important; } "
            ".kanban .kanban-cards::-webkit-scrollbar { display: none !important; } "
            ".kanban .kanban-column[data-scroll-top=\"0\"][data-scroll-bottom=\"1\"] .kanban-cards { -webkit-mask-image: linear-gradient(to bottom, #000 0%, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px)); mask-image: linear-gradient(to bottom, #000 0%, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px)); } "
            ".kanban .kanban-column[data-scroll-top=\"1\"][data-scroll-bottom=\"0\"] .kanban-cards { -webkit-mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 100%); mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 100%); } "
            ".kanban .kanban-column[data-scroll-top=\"1\"][data-scroll-bottom=\"1\"] .kanban-cards { -webkit-mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px)); mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px)); } "
            ".eduoss-scroll-btn { position: absolute; left: 50%; bottom: 8px; transform: translateX(-50%); width: 26px; height: 26px; border-radius: 999px; border: 1px solid rgba(15, 23, 42, 0.12); background: rgba(255, 255, 255, 0.9); backdrop-filter: blur(8px); -webkit-backdrop-filter: blur(8px); color: #4b5563; box-shadow: 0 2px 8px rgba(15, 23, 42, 0.08); display: none; align-items: center; justify-content: center; cursor: pointer; z-index: 4; padding: 0; transition: background-color 140ms ease, transform 140ms ease, color 140ms ease; } "
            ".eduoss-scroll-btn:hover { background: #ffffff; color: #111827; transform: translateX(-50%) translateY(1px); } "
            ".kanban .kanban-column[data-scroll-bottom=\"1\"] .eduoss-scroll-btn { display: inline-flex; } "
            f".page-head {{ min-height: 48px !important; background: #ffffff !important; border-bottom: 1px solid {BRAND_PALETTE['border']} !important; }} "
            f".page-head .title-text {{ font-family: {FONT_DISPLAY} !important; font-size: 16.5px !important; font-weight: 600 !important; letter-spacing: -0.02em !important; color: {BRAND_PALETTE['ink']} !important; }} "
            f".kanban-card {{ overflow: hidden !important; border-radius: 12px !important; border: 1px solid {BRAND_PALETTE['border']} !important; background: {BRAND_PALETTE['surface']} !important; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.025) !important; transition: transform 0.16s ease, box-shadow 0.16s ease, border-color 0.16s ease !important; }} "
            ".kanban-card:not(.add-card):hover { transform: translateY(-1px); border-color: rgba(15, 23, 42, 0.16) !important; box-shadow: 0 4px 12px rgba(15, 23, 42, 0.05) !important; } "
            ".kanban-card-wrapper, .kanban-card-body, .kanban-title-area { min-width: 0 !important; max-width: 100% !important; } "
            ".kanban-title-area { height: auto !important; min-height: 22px !important; margin-bottom: 6px !important; } "
            f".kanban-title-area a, .kanban-title-area a * {{ font-size: 12.2px !important; font-weight: 550 !important; color: {BRAND_PALETTE['ink']} !important; white-space: normal !important; overflow: visible !important; text-overflow: clip !important; overflow-wrap: anywhere !important; word-break: break-word !important; line-height: 1.35 !important; display: block !important; }} "
            ".kanban-card-doc { display: flex !important; flex-wrap: wrap !important; gap: 4px !important; margin-bottom: 8px !important; } "
            f".kanban-card-doc .text-truncate {{ display: inline-flex !important; align-items: center !important; gap: 3px !important; width: auto !important; max-width: 100% !important; padding: 1.5px 8px !important; border-radius: 999px !important; background: {p_neu.bg} !important; border: 1px solid {p_neu.border} !important; color: {p_neu.fg} !important; font-size: 10.5px !important; font-weight: 500 !important; line-height: 1.42 !important; white-space: nowrap !important; overflow: hidden !important; text-overflow: ellipsis !important; }} "
            ".kanban-card-doc .text-truncate::before { font-size: 10px !important; font-weight: 600 !important; opacity: 0.7 !important; flex-shrink: 0 !important; } "
            ".kanban-card-doc .text-truncate:has(a[data-doctype=\"HD Ticket Priority\"])::before { content: \"Priority:\"; } "
            ".kanban-card-doc .text-truncate:has(a[data-doctype=\"HD Team\"])::before { content: \"Team:\"; } "
            ".kanban-card-doc .text-truncate:has(a[data-doctype=\"HD Ticket Type\"])::before { content: \"Type:\"; } "
            ".kanban-card-doc .text-truncate:not(:has(a))::before { content: \"From:\"; } "
            f".kanban-card-doc .text-truncate:has(a[data-value=\"Urgent\"]) {{ background: {p_urg.bg} !important; border-color: {p_urg.border} !important; color: {p_urg.fg} !important; }} "
            f".kanban-card-doc .text-truncate:has(a[data-value=\"Urgent\"]) a {{ color: {p_urg.fg} !important; font-weight: 600 !important; }} "
            f".kanban-card-doc .text-truncate:has(a[data-value=\"High\"]) {{ background: {p_high.bg} !important; border-color: {p_high.border} !important; color: {p_high.fg} !important; }} "
            f".kanban-card-doc .text-truncate:has(a[data-value=\"High\"]) a {{ color: {p_high.fg} !important; font-weight: 600 !important; }} "
            f".kanban-card-doc .text-truncate:has(a[data-value=\"Medium\"]) {{ background: {p_med.bg} !important; border-color: {p_med.border} !important; color: {p_med.fg} !important; }} "
            f".kanban-card-doc .text-truncate:has(a[data-value=\"Medium\"]) a {{ color: {p_med.fg} !important; font-weight: 600 !important; }} "
            f".kanban-card-doc .text-truncate:has(a[data-value=\"Low\"]) {{ background: {p_low.bg} !important; border-color: {p_low.border} !important; color: {p_low.fg} !important; }} "
            f".kanban-card-doc .text-truncate:has(a[data-value=\"Low\"]) a {{ color: {p_low.fg} !important; font-weight: 600 !important; }} "
            ".kanban-card-doc .text-truncate span, .kanban-card-doc .text-truncate a { display: inline !important; color: inherit !important; font-size: 10.5px !important; white-space: nowrap !important; overflow: hidden !important; text-overflow: ellipsis !important; } "
            ".kanban-card .avatar-group.overlap .avatar { margin-left: 3px !important; }"
        )
        # JS helper syncing column card counts, scroll-fade masks, and scroll-down buttons.
        sync_scroll_js = (
            "  function ensureKanbanTitle() {\n"
            "    if (window.location.pathname.indexOf('/kanban/EduOSS') !== -1) {\n"
            "      document.querySelectorAll('.page-head .title-text').forEach(function(tt) {\n"
            "        if (tt.textContent !== 'EduOSS Kanban') tt.textContent = 'EduOSS Kanban';\n"
            "      });\n"
            "    }\n"
            "  }\n"
            "  function syncKanbanScroll() {\n"
            "    ensureKanbanTitle();\n"
            "    document.querySelectorAll('.kanban .kanban-column:not(.add-new-column)').forEach(function(col) {\n"
            "      var cards = col.querySelector('.kanban-cards');\n"
            "      var titleEl = col.querySelector('.kanban-column-title');\n"
            "      if (!cards) return;\n"
            "      var realCards = Array.from(cards.querySelectorAll('.kanban-card:not(.add-card)'));\n"
            "      var countText = String(realCards.length);\n"
            "      if (titleEl) {\n"
            "        var badge = titleEl.querySelector('.eduoss-col-count');\n"
            "        if (!badge) {\n"
            "          badge = document.createElement('span');\n"
            "          badge.className = 'eduoss-col-count';\n"
            "          titleEl.appendChild(badge);\n"
            "        }\n"
            "        if (badge.textContent !== countText) badge.textContent = countText;\n"
            "      }\n"
            "      var btn = col.querySelector('.eduoss-scroll-btn');\n"
            "      if (!btn) {\n"
            "        btn = document.createElement('button');\n"
            "        btn.type = 'button';\n"
            "        btn.className = 'eduoss-scroll-btn';\n"
            "        btn.title = 'Scroll down';\n"
            "        btn.innerHTML = '<svg width=\"13\" height=\"13\" viewBox=\"0 0 24 24\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"2.2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"><path d=\"m6 9 6 6 6-6\"/></svg>';\n"
            "        btn.addEventListener('click', function() { cards.scrollBy({ top: 180, behavior: 'smooth' }); });\n"
            "        col.appendChild(btn);\n"
            "      }\n"
            "      var cardsRect = cards.getBoundingClientRect();\n"
            "      var lastCard = realCards[realCards.length - 1];\n"
            "      var hasMoreBelow = lastCard ? (lastCard.getBoundingClientRect().bottom > cardsRect.bottom - 2) : false;\n"
            "      var topAttr = cards.scrollTop > 4 ? '1' : '0';\n"
            "      var botAttr = hasMoreBelow ? '1' : '0';\n"
            "      if (col.getAttribute('data-scroll-top') !== topAttr) col.setAttribute('data-scroll-top', topAttr);\n"
            "      if (col.getAttribute('data-scroll-bottom') !== botAttr) col.setAttribute('data-scroll-bottom', botAttr);\n"
            "      if (!cards.dataset.eduossScrollBound) {\n"
            "        cards.dataset.eduossScrollBound = '1';\n"
            "        cards.addEventListener('scroll', syncKanbanScroll, { passive: true });\n"
            "      }\n"
            "    });\n"
            "  }\n"
            "  function scheduleKanbanSync() {\n"
            "    if (window.__eduossKanbanRaf) return;\n"
            "    window.__eduossKanbanRaf = requestAnimationFrame(function() {\n"
            "      window.__eduossKanbanRaf = 0;\n"
            "      if (document.querySelector('.kanban .kanban-cards')) syncKanbanScroll();\n"
            "    });\n"
            "  }\n"
            "  window.__eduossSyncKanbanScroll = syncKanbanScroll;\n"
        )
        # Self-executing injector attaches `<style id="eduoss-kanban-fix">` and MutationObserver.
        script_injector = (
            "(function() {\n"
            "  let st = document.getElementById('eduoss-kanban-fix');\n"
            "  if (!st) {\n"
            "    st = document.createElement('style');\n"
            "    st.id = 'eduoss-kanban-fix';\n"
            "    document.head.appendChild(st);\n"
            "  }\n"
            "  const hasNavbar = !!document.querySelector('header.navbar');\n"
            f"  st.textContent = (hasNavbar ? {json.dumps(with_navbar_css)} : {json.dumps(no_navbar_css)}) + {json.dumps(shared_kanban_css)};\n"
            + sync_scroll_js
            # Run immediate + delayed sync passes as Frappe mounts Kanban cards async.
            + "  syncKanbanScroll();\n"
            "  setTimeout(syncKanbanScroll, 250);\n"
            "  setTimeout(syncKanbanScroll, 800);\n"
            "  if (!window.__eduossKanbanResizeBound) {\n"
            "    window.__eduossKanbanResizeBound = true;\n"
            "    window.addEventListener('resize', scheduleKanbanSync, { passive: true });\n"
            "  }\n"
            "  if (!window.__eduossKanbanObserver && document.body) {\n"
            "    window.__eduossKanbanObserver = new MutationObserver(function(mutations) {\n"
            "      for (var i = 0; i < mutations.length; i++) {\n"
            "        var m = mutations[i];\n"
            "        if (m.target && m.target.classList && (m.target.classList.contains('eduoss-col-count') || m.target.classList.contains('eduoss-scroll-btn'))) continue;\n"
            "        if (document.querySelector('.kanban .kanban-cards')) { scheduleKanbanSync(); break; }\n"
            "      }\n"
            "    });\n"
            "    window.__eduossKanbanObserver.observe(document.body, { childList: true, subtree: true });\n"
            "  }\n"
            "  if (window.frappe && frappe.router && frappe.router.on && !window.__eduossKanbanRouterBound) {\n"
            "    window.__eduossKanbanRouterBound = true;\n"
            "    frappe.router.on('change', function() {\n"
            "      setTimeout(scheduleKanbanSync, 100);\n"
            "      setTimeout(scheduleKanbanSync, 450);\n"
            "    });\n"
            "  }\n"
            "})();\n"
        )
        # Bind list-view `add_fields` and refresh hook for Kanban card metadata and scroll fade.
        list_script = (
            "frappe.listview_settings['HD Ticket'] = frappe.listview_settings['HD Ticket'] || {};\n"
            "frappe.listview_settings['HD Ticket'].add_fields = ['priority', 'agent_group', 'ticket_type', 'raised_by'];\n"
            "frappe.listview_settings['HD Ticket'].refresh = function() { if (window.__eduossSyncKanbanScroll) setTimeout(window.__eduossSyncKanbanScroll, 120); };\n"
            # Append shared style/scroll-observer IIFE after listview hook declarations.
            + script_injector
        )
        # Re-run the header/navbar layout injector on single-ticket Form view refreshes.
        form_script = "frappe.ui.form.on('HD Ticket', { refresh() { " + script_injector.replace("\n", " ") + " } });\n" + script_injector

        # Upsert both `List` and `Form` Client Scripts on `HD Ticket`.
        for cs_name, view_type, body in (
            ("EduOSS Kanban Layout Fix", "List", list_script),
            ("EduOSS Form Header Fix", "Form", form_script),
        ):
            # Look up Client Script by name before PUT or POST.
            r = self.session.get(
                f"{self.base_url}/api/resource/Client Script",
                # Match Client Script record by exact `cs_name`.
                params={"filters": f'[["name","=","{cs_name}"]]'},
                timeout=15,
            )
            r.raise_for_status()
            # Enable Client Script for `HD Ticket` in target Desk view (`List`/`Form`).
            payload = {"dt": "HD Ticket", "view": view_type, "enabled": 1, "script": body}
            if r.json().get("data"):
                self.session.put(f"{self.base_url}/api/resource/Client Script/{cs_name}", json=payload, timeout=15).raise_for_status()
            else:
                self.session.post(f"{self.base_url}/api/resource/Client Script", json={"name": cs_name, **payload}, timeout=15).raise_for_status()


def _fetch_superset_saved_query_urls() -> dict[str, str]:
    """Resolve live Superset SQL Lab Saved Query URLs by label (best-effort).

    Returns:
        Mapping from Saved Query label to Superset SQL Lab deep-link URL.
    """
    try:
        # Log in to Superset API with short 5s timeout (best-effort during seeding).
        sess = requests.Session()
        login = sess.post(
            f"{SUPERSET_URL}/api/v1/security/login",
            # Authenticate using Superset DB provider with 5s timeout.
            json={"username": SUPERSET_USER, "password": SUPERSET_PASSWORD, "provider": "db", "refresh": True},
            # Wait at most 5s so Superset outage never blocks Frappe seeding.
            timeout=5,
        )
        if not login.ok:
            return {}
        # Fetch up to 50 Saved Queries using the returned JWT access token.
        tok = login.json()["access_token"]
        r = sess.get(
            f"{SUPERSET_URL}/api/v1/saved_query/",
            # Supply Bearer JWT header and page size 50.
            headers={"Authorization": f"Bearer {tok}"},
            params={"q": "(page_size:50)"},
            timeout=5,
        )
        # Return empty lookup when Superset rejects or fails the Saved Query listing.
        if not r.ok:
            return {}
        # Map each Saved Query label to its public `/sqllab/?savedQueryId=<id>` URL.
        return {
            # Build deep link per Saved Query that has both label and primary key ID.
            str(item["label"]): f"{SUPERSET_PUBLIC_ORIGIN}/sqllab/?savedQueryId={item['id']}"
            # Iterate Superset saved_query result rows and keep labeled entries.
            for item in r.json().get("result", [])
            if item.get("label") and item.get("id")
        }
    except requests.RequestException:
        return {}


def is_production_env() -> bool:
    r"""Return True when EDUOSS_ENV=production (skips demo users and synthetic tickets)."""
    return os.getenv("EDUOSS_ENV", "dev").strip().lower() == "production"


def main() -> None:
    """Bootstrap Frappe Helpdesk teams, SLAs, KB articles, Saved Replies, and demo tickets."""
    # Authenticate Frappe client, complete setup wizard, and enforce Light theme.
    client = FrappeClient(FRAPPE_URL, FRAPPE_USER, FRAPPE_PASSWORD)
    client.ensure_system_settings_and_light_theme()
    is_prod = is_production_env()

    # Provision demo persona users only in non-production environments.
    seeded_users = [] if is_prod else client.ensure_persona_users()
    team_members = ["Administrator"] if is_prod else ["Administrator", "ir_analyst@eduoss.local"]

    # Ensure the four Domain Steward agent teams exist with assigned members.
    teams = [
        "ir-core-analytics",
        # Registrar, Financial Aid, and Curriculum Domain Steward queues.
        "ir-steward-registrar",
        "ir-steward-finaid",
        "ir-steward-curriculum",
    ]
    # Upsert each Domain Steward queue and bind assigned agents.
    for t in teams:
        client.ensure_team(t, members=team_members)

    # Configure 5 workflow statuses, 4-tier SLAs, and 5 Ticket Types.
    client.configure_sla_and_types()

    # Publish core campus KB deflection articles under the `General` category.
    cat_name = client.ensure_article_category("General")
    kb_dir = REPO_ROOT / "05-service-delivery-and-pm" / "kb-sops"
    # Inline Markdown guide explaining EduAI self-service escalation to stewards.
    eduai_requester_md = (
        "# Using EduAI & Submitting Requests for Steward Verification\n\n"
        "Campus leaders and department staff can explore certified enrollment, retention, and course DFW metrics in plain English "
        f"using **EduAI** ([`{EDUAI_PUBLIC_URL}/`]({EDUAI_PUBLIC_URL}/)) before filing a custom data ticket.\n\n"
        "1. **Ask in Plain English:** Example: *\"How many students and credit hours did we have by campus in Fall 2025?\"*\n"
        "2. **Role-Scoped Safety:** Student-level PII (`L3`/`L4`) is blocked automatically, and small cells (`n < 10`) are masked.\n"
        "3. **Escalate to Your Domain Steward:** Click **Submit for verification** beneath any Sandbox Draft answer to create a "
        "Superset SQL Lab Saved Query and route a `P3_Standard` Helpdesk ticket directly to the owning Domain Steward.\n"
    )
    # Pair KB article titles with their backing Markdown files or EduAI guide.
    kb_sources: list[tuple[str, str]] = [
        # Ticket 1: P1 PgBouncer pool saturation incident in Open status.
        (
            "FAQ: Why Certified Census Differs from Live Banner",
            (kb_dir / "FAQ-Census-vs-Live-Data.md").read_text(encoding="utf-8"),
        ),
        # Ticket 2: P2 Dual-control census control total reconciliation variance.
        (
            "Policy: Data Request Prioritization & 4-Tier SLAs",
            # Read SLA prioritization policy Markdown from `05-service-delivery-and-pm/kb-sops/`.
            (kb_dir / "Policy-Data-Request-Prioritization.md").read_text(encoding="utf-8"),
        ),
        # Ticket 3: P2 External IPEDS Fall Enrollment & CDS sign-off in QA.
        (
            "Guide: Campus Data Literacy & 3-Tier BI Certification",
            (REPO_ROOT / "04-bi-and-analytics" / "Campus-Data-Literacy-Guide.md").read_text(encoding="utf-8"),
        ),
        # Ticket 4: Unmapped financial aid fund quarantine alert On Hold.
        (
            # Include inline EduAI self-service & verification escalation guide.
            "Guide: Using EduAI & Submitting Requests for Verification",
            eduai_requester_md,
        ),
    ]
    # Upsert all KB articles and build public article URLs for ticket cross-links.
    kb_ids: dict[str, str] = {}
    for title, raw_md in kb_sources:
        # Render Markdown to HTML and store article ID keyed by title.
        kb_ids[title] = client.ensure_article(title, raw_md, cat_name)
    kb_urls = {title: f"{FRAPPE_PUBLIC_ORIGIN}/helpdesk/kb/articles/{art_id}" for title, art_id in kb_ids.items()}

    # Resolve live Superset Saved Query deep-links (best-effort) for ticket bodies.
    sq_urls = _fetch_superset_saved_query_urls()
    sup_dash_url = f"{SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/"
    sq_census_audit = sq_urls.get("Census Control Totals & Pell Career Audit", f"{SUPERSET_PUBLIC_ORIGIN}/sqllab/")
    sq_census_hc = sq_urls.get("Official Census Headcount & SCH by Campus", f"{SUPERSET_PUBLIC_ORIGIN}/sqllab/")
    # Fallback to `/sqllab/` when Superset hasn't been bootstrapped yet.
    sq_retention = sq_urls.get("Fall-to-Fall FTFT Retention (FERPA Suppressed)", f"{SUPERSET_PUBLIC_ORIGIN}/sqllab/")
    sq_dfw = sq_urls.get("Gateway & Developmental Course DFW Bottlenecks", f"{SUPERSET_PUBLIC_ORIGIN}/sqllab/")
    sq_ntr = sq_urls.get("Net Tuition Revenue (Unfunded Discount vs Endowed Aid)", f"{SUPERSET_PUBLIC_ORIGIN}/sqllab/")

    # Seed 6 reusable Saved Reply macros linking requesters to Cookbook governance docs.
    client.ensure_saved_reply(
        # Explain 10th-day frozen census vs real-time Banner SIS delta.
        "Census vs Live Banner Delta",
        "Official IR dashboards use 10th-day frozen census snapshots (snapshot_type='census', snapshot_version=1), "
        f"whereas live SIS screens reflect real-time adds/drops. See Data Cookbook FAQ: {COOKBOOK_PUBLIC_URL}/guides/faq-census-vs-live-data/",
    )
    # Seed canonical Helpdesk Saved Replies for FERPA small-cell suppression and survey governance.
    client.ensure_saved_reply(
        "FERPA Small-Cell (n under 10) Suppression",
        "Per institutional FERPA policy, cells with 1-9 students (and complementary cells preventing back-calculation) "
        f"are masked as Suppressed (n < 10) in Gold marts and Superset exports. Policy: {COOKBOOK_PUBLIC_URL}/governance/data-classification-and-ferpa/",
    )
    # Seed Saved Reply explaining IRB protocol and 30-day contact cooldown prerequisites for campus surveys.
    client.ensure_saved_reply(
        "Campus Survey IRB and Cooldown Gate",
        "Campus/human-subjects surveys require an approved IRB protocol and pass a 30-day contact cooldown check in "
        "fct_survey_frame (excluding has_ferpa_directory_opt_out = true) before sample release.",
    )
    # Seed Saved Reply template explaining dual-control versioned census snapshot restatements.
    client.ensure_saved_reply(
        "Dual-Control Census Snapshot Restatement",
        "Formal changes to an official census partition require incrementing snapshot_version under dual-control approval "
        f"(Domain Steward + IR Director). Runbook: {COOKBOOK_PUBLIC_URL}/architecture/snapshot-and-restatement/",
    )
    # Seed Saved Reply explaining Title IV / GLBA L4_Restricted data boundaries for BI and EduAI.
    client.ensure_saved_reply(
        "Title IV and GLBA Restricted Data Boundary",
        "Student-level financial aid, SAI, and SSN attributes are L4_Restricted and blocked from Superset BI and EduAI. "
        f"Aggregate aid/NTR views are available on Tab 4 ({sup_dash_url}).",
    )
    # Add Saved Reply template for unmapped Program/CIP crosswalk triage.
    client.ensure_saved_reply(
        "Unmapped Program or CIP Crosswalk Triage",
        "Rows routed to main_quarantine.quarantine_unmapped_programs require updating seed_program_plan_crosswalk.csv "
        f"with the 6-digit CIP and IPEDS award level before re-running make dbt-build. Triage guide: {COOKBOOK_PUBLIC_URL}/runbooks/incident-quarantine-and-drift-triage/",
    )

    # Seed 14 realistic IR tickets (with assignments, comments, and replies) in non-prod only.
    created_tickets: list[str] = []
    if not is_prod:
        # Load `frappe_webhook_router.py` via `runpy` to generate canonical quarantine subjects.
        router_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing" / "frappe_webhook_router.py"))
        route_alert = router_mod["route_quarantine_alert"]

        # Route 4 representative quarantine/R2T4 anomalies through the production webhook router.
        q_census = route_alert(
            "CENSUS_CONTROL_RECONCILIATION_VARIANCE",
            "Term 20253 snapshot_version=1 shows +3 headcount delta vs. SIS control total; dual-control review required.",
        )
        # Route unmapped aid fund code alert to Financial Aid steward queue.
        q_fund = route_alert(
            "UNMAPPED_FUND_CODE",
            "Unmapped financial aid fund INST-NEW-9999 detected in sis_financial_aid_events; map in ref_aid_fund_codes.",
        )
        # Route unmapped academic program alert to Curriculum steward queue.
        q_prog = route_alert(
            "UNMAPPED_PROGRAM_CODE",
            "2 newly approved Data Science certificate stacks (CERT-DSCI-AI) landed in quarantine_unmapped_programs.",
        )
        # Route Title IV R2T4 unofficial withdrawal alert to Financial Aid steward queue.
        q_r2t4 = route_alert(
            "TITLE_IV_R2T4_OR_SAP_ALERT",
            "14 unofficial withdrawals (last_attendance_date before 60% term point) flagged for Title IV R2T4 review.",
        )

        # 14 realistic tickets spanning all 4 teams, all 5 types, all 4 priorities, and all 5 workflow columns
        ticket_specs = [
            # Ticket 5: P2 Title IV R2T4 unofficial withdrawal roster in QA.
            (
                "[P1_Critical] Registration Census Pipeline Outage — PgBouncer Pool Saturation",
                # Ticket 6: Resolved unmapped program crosswalk ticket (Closed).
                (
                    "Dagster @run_failure_sensor alerted on eduoss_daily_elt_job during 10th-day census window. "
                    "Investigating PgBouncer max_client_conn saturation on Server 1.\n\n"
                    f"- Dagster Automation: {DAGSTER_PUBLIC_URL}/automation\n"
                    # Link Cookbook triage guide and OpenMetadata quarantine table.
                    f"- Data Cookbook Triage Runbook: {COOKBOOK_PUBLIC_URL}/runbooks/incident-quarantine-and-drift-triage/\n"
                    f"- OpenMetadata Catalog (eduoss_sis_oltp): {OPENMETADATA_PUBLIC_URL}/"
                ),
                # Urgent P1 ticket routed to `ir-core-analytics` in Open column.
                "Urgent",
                "ir-core-analytics",
                "dagster-alerts@eduoss.local",
                "Open",
                # Initial PgBouncer diagnostic comment and recovery reply.
                "Dashboard Access or Bug",
                "Checked PgBouncer `SHOW POOLS` on :6432; raised `DEFAULT_POOL_SIZE` headroom and verified `dlt_sis_bronze.py` connection teardown.",
                "Confirmed transaction pooling recovered; monitoring overnight 03:30 AM Dagster run before closing.",
            ),
            # Ticket 7: Engineering Dean Census vs Live Banner deflection ticket (Closed).
            (
                q_census["subject"],
                # Ticket 8: NSSE Spring human-subjects survey IRB & 30d cooldown check (On Hold).
                (
                    f"Assigned Steward: {q_census['assigned_steward']} | Dual Control: {q_census['dual_control_required']} | "
                    # Embed SQL Lab census audit, restatement policy, and OpenMetadata links.
                    f"Runbook: {q_census['runbook']}\n\n{q_census['details']}\n\n"
                    f"- Superset SQL Lab (Census Control Audit): {sq_census_audit}\n"
                    f"- Data Cookbook Restatement Policy: {COOKBOOK_PUBLIC_URL}/architecture/snapshot-and-restatement/\n"
                    f"- OpenMetadata (mart_census_control_totals): {OPENMETADATA_PUBLIC_URL}/"
                ),
                # Map webhook SLA priority into Frappe priority enum; place `In Progress`.
                SLA_TO_PRIORITY[q_census["priority"]],
                q_census["queue"],
                "dagster-alerts@eduoss.local",
                "In Progress",
                # Attach dual-career investigation comment and reconciliation reply.
                "Ad-Hoc Data Request",
                "Identified 3 dual-career UG/GR students counted once under canonical_person_id vs twice in legacy Banner report.",
                "Prepared headcount_by_student_campus vs primary_plan reconciliation table for Registrar & IR Director sign-off.",
            ),
            # Ticket 9: Engineering Dean Superset RLS provisioning request (Closed).
            (
                "[P2_Urgent] External Institutional Survey: IPEDS Fall Enrollment (EF) & CDS Sign-Off",
                # Ticket 10: Gateway Calculus & Chemistry DFW spike investigation (In Progress).
                (
                    "Annual statutory IPEDS EF & Common Data Set filing using canonical snapshot_version=1. "
                    "Contact-cooldown exempt per Dual-Track Survey Governance; awaiting Provost sign-off.\n\n"
                    # Link Superset dashboard, Cookbook FAQ, and Frappe KB deflection article.
                    f"- Superset Certified Dashboard: {sup_dash_url}\n"
                    f"- Superset SQL Lab (Census Headcount & SCH): {sq_census_hc}\n"
                    f"- Data Cookbook SOP-01 (IPEDS Fall Enrollment): {COOKBOOK_PUBLIC_URL}/runbooks/sop-01-ipeds-fall-enrollment/\n"
                    f"- OpenMetadata (IPEDS_Census_and_Retention): {OPENMETADATA_PUBLIC_URL}/"
                ),
                # High priority Provost request in QA waiting for final attestation.
                "High",
                "ir-core-analytics",
                "provost_user@eduoss.local",
                "QA",
                # Attach EF1 key-value assertion comment and Provost sign-off reply.
                "External Institutional Survey",
                "Ran assert_census_control_reconciliation and exported EF1 key-value upload (mart_ipeds_ef_key_value_upload) with zero validation errors.",
                "Sent EF1 reconciliation summary and CDS Section B/C totals to Provost Office for final attestation.",
            ),
            # Ticket 11: EduAI Sandbox verification request for Pell retention equity gap (QA).
            (
                q_fund["subject"],
                # Ticket 12: Separate Endowed Aid from Unfunded Tuition Discount (In Progress).
                (
                    f"Assigned Steward: {q_fund['assigned_steward']} | Runbook: {q_fund['runbook']}\n\n{q_fund['details']}\n\n"
                    # Link Dagster sensors, Cookbook triage, and OpenMetadata aid quarantine.
                    f"- Dagster Quarantine & Drift Sensors: {DAGSTER_PUBLIC_URL}/automation\n"
                    f"- Data Cookbook Triage Runbook: {COOKBOOK_PUBLIC_URL}/runbooks/incident-quarantine-and-drift-triage/\n"
                    f"- OpenMetadata (quarantine_orphan_aid & ref_aid_fund_codes): {OPENMETADATA_PUBLIC_URL}/"
                ),
                # Routed to Financial Aid steward queue in `On Hold` awaiting fund mapping.
                SLA_TO_PRIORITY[q_fund["priority"]],
                q_fund["queue"],
                "dagster-alerts@eduoss.local",
                "On Hold",
                # Internal note waiting on Controller fund classification.
                "Ad-Hoc Data Request",
                "Awaiting Financial Aid Controller confirmation on whether INST-NEW-9999 maps to UNRESTRICTED_OP or RESTRICTED_ENDOW.",
                "",
            ),
            # Ticket 13: Strategic Slate CRM to Cloud Lakehouse migration project (Open).
            (
                q_r2t4["subject"],
                # Ticket 14: State SLDS 10-rule edit check & NSC automation proposal (Closed).
                (
                    f"Assigned Steward: {q_r2t4['assigned_steward']} | Runbook: {q_r2t4['runbook']}\n\n{q_r2t4['details']}\n\n"
                    # Link L4_Restricted governance policy and OpenMetadata aid view.
                    f"- Data Cookbook Governance Policy: {COOKBOOK_PUBLIC_URL}/governance/data-classification-and-ferpa/\n"
                    f"- OpenMetadata (sis_financial_aid_awards_vw): {OPENMETADATA_PUBLIC_URL}/"
                ),
                # Routed to Financial Aid steward queue in `QA`.
                SLA_TO_PRIORITY[q_r2t4["priority"]],
                q_r2t4["queue"],
                "dagster-alerts@eduoss.local",
                "QA",
                # Document secure PgBouncer `role_finaid_analyst` extraction & encrypted delivery.
                "Ad-Hoc Data Request",
                "Extracted L4_Restricted student list securely via role_finaid_analyst on PgBouncer; excluded from BI & EduAI.",
                "Delivered encrypted R2T4 roster to Financial Aid Director for 45-day Title IV return deadline.",
            ),
            # Quarantine triage ticket for unmapped program/CIP crosswalk rows.
            (
                q_prog["subject"],
                (
                    f"Assigned Steward: {q_prog['assigned_steward']} | Runbook: {q_prog['runbook']}\n\n{q_prog['details']}\n\n"
                    f"- Data Cookbook Triage Runbook: {COOKBOOK_PUBLIC_URL}/runbooks/incident-quarantine-and-drift-triage/\n"
                    f"- OpenMetadata (quarantine_unmapped_programs): {OPENMETADATA_PUBLIC_URL}/"
                ),
                # Routed to Curriculum steward queue and marked `Closed`.
                SLA_TO_PRIORITY[q_prog["priority"]],
                q_prog["queue"],
                "dagster-alerts@eduoss.local",
                "Closed",
                # Record CIP 11.0104 crosswalk addition and passing dbt assertion.
                "Ad-Hoc Data Request",
                "Added CERT-DSCI-AI (CIP 11.0104, IPEDS award level 2) to seed_program_plan_crosswalk.csv and verified assert_100pct_program_plan_crosswalk_coverage passes.",
                "Crosswalk merged and dbt build clean (0 quarantined rows).",
            ),
            # Deflected FAQ ticket reconciling frozen 10th-day census headcount vs. live Banner.
            (
                "[P3_Standard] Why does Fall 2025 Engineering Headcount differ from Live Banner?",
                (
                    "Engineering Dean's office noticed 18 fewer students in Superset Tab 1 than in today's Banner operational query.\n\n"
                    f"- Superset Certified Dashboard: {sup_dash_url}\n"
                    f"- Data Cookbook FAQ (Census vs Live Banner): {COOKBOOK_PUBLIC_URL}/guides/faq-census-vs-live-data/\n"
                    f"- KB Deflection Article: {kb_urls['FAQ: Why Certified Census Differs from Live Banner']}"
                ),
                # Medium P3 ticket raised by Engineering Dean and closed after FAQ reply.
                "Medium",
                "ir-steward-registrar",
                "dean_eng_user@eduoss.local",
                "Closed",
                # Record post-census late-add audit and Saved Reply response.
                "Ad-Hoc Data Request",
                "Verified all 18 records were late-adds processed after the 10th-day census freeze (`counts_in_census = false`).",
                "Replied with 'Census vs Live Banner Delta' Saved Reply and Data Cookbook FAQ link; Dean confirmed reconciliation.",
            ),
            # Campus human-subjects survey intake verifying IRB approval and FERPA opt-outs.
            (
                "[P3_Standard] Campus Survey Request: NSSE Spring Administration (IRB-2026-0412)",
                (
                    "Campus human-subjects survey request for First-Year & Senior cohorts. "
                    "Verified 30-day cooldown via ref_survey_instruments and FERPA opt-out exclusions in fct_survey_frame.\n\n"
                    f"- Data Cookbook Governance Policy: {COOKBOOK_PUBLIC_URL}/guides/policy-data-request-prioritization/\n"
                    f"- OpenMetadata (fct_survey_frame / fct_survey_responses): {OPENMETADATA_PUBLIC_URL}/\n"
                    f"- EduAI Assistant: {EDUAI_PUBLIC_URL}/"
                ),
                # Medium P3 survey request placed `On Hold` pending IRB schedule confirmation.
                "Medium",
                "ir-steward-registrar",
                "provost_user@eduoss.local",
                "On Hold",
                # Record IRB validation, 312 opt-out exclusions, and pending chair reply.
                "Campus Human-Subjects Survey",
                "Validated IRB-2026-0412 approval and confirmed 312 opt-out students (`has_ferpa_directory_opt_out = true`) are excluded in fct_survey_frame.",
                "Awaiting IRB Chair confirmation of final spring invitation window.",
            ),
            # Superset BI RBAC/RLS provisioning ticket for Engineering Dean college-scoped access.
            (
                "[P3_Standard] Enable Engineering Dean RLS Role in Superset BI",
                (
                    "Requesting scoped Superset dashboard access for Dean of Engineering (college_code = 'ENG') "
                    "with Finance NTR restricted.\n\n"
                    f"- Superset Certified Dashboard: {sup_dash_url}\n"
                    f"- Data Cookbook Data Literacy Guide: {COOKBOOK_PUBLIC_URL}/guides/campus-data-literacy/"
                ),
                # Medium P3 access request closed after `EduOSS_Dean_ENG` RLS validation.
                "Medium",
                "ir-steward-curriculum",
                "dean_eng_user@eduoss.local",
                "Closed",
                # Record RLS rule provisioning and live API verification against Tab 4.
                "Dashboard Access or Bug",
                "Provisioned EduOSS_Dean_ENG role + RLS_Dean_ENG_Retention / RLS_Dean_ENG_Bottlenecks in bootstrap_superset.py.",
                "Verified live API returns only ENG rows for dean_eng_user and blocks mart_net_tuition_aid.",
            ),
            # High-priority gateway course DFW investigation linking SQL Lab and glossary definitions.
            (
                "[P2_Urgent] Gateway Calculus & Chemistry DFW Spike Investigation (Fall 2025)",
                (
                    "Provost Student Success taskforce requested primary-component DFW breakdown for MATH-140 and CHEM-111 "
                    "to allocate Supplemental Instruction tutors.\n\n"
                    f"- Superset SQL Lab (Gateway DFW): {sq_dfw}\n"
                    f"- Data Cookbook Glossary (DFW Rate & amended_grade): {COOKBOOK_PUBLIC_URL}/governance/business-glossary-and-metrics/#dfw_rate\n"
                    f"- OpenMetadata (mart_course_bottlenecks): {OPENMETADATA_PUBLIC_URL}/"
                ),
                # High P2 request `In Progress` under Curriculum steward queue.
                "High",
                "ir-steward-curriculum",
                "provost_user@eduoss.local",
                "In Progress",
                # Document `amended_grade` coalescing and zero-credit lab exclusion.
                "Ad-Hoc Data Request",
                "Audited `effective_final_grade = COALESCE(amended_grade, final_grade)` and excluded zero-credit paired labs.",
                "Published Tab 3 Gateway Bottleneck brief; Provost Academic Affairs confirmed tutoring allocation.",
            ),
            # EduAI self-service verification ticket certifying Board-packet Pell retention numbers.
            (
                "[P3_Standard] EduAI Verification: Fall-to-Fall Retention Equity Gap by Pell Status",
                (
                    "Provost Office drafted a query via EduAI (:8502) comparing FTFT retention by college and entering Pell status. "
                    "Submitted for Domain Steward certification before Board packet inclusion.\n\n"
                    f"- Superset SQL Lab (FTFT Retention): {sq_retention}\n"
                    f"- Data Cookbook EduAI Verification Guide: {COOKBOOK_PUBLIC_URL}/guides/eduai-self-service-and-verification/\n"
                    f"- EduAI Assistant: {EDUAI_PUBLIC_URL}/"
                ),
                # Medium P3 verification request in `QA` column.
                "Medium",
                "ir-core-analytics",
                "provost_user@eduoss.local",
                "QA",
                # Record FERPA small-cell audit and Board packet clearance.
                "Ad-Hoc Data Request",
                "Verified EduAI SQL correctly applied `cohort_n_suppressed` and primary + complementary `n < 10` masking.",
                "Certified against `mart_ipeds_retention` (snapshot_version=1); cleared for Board packet.",
            ),
            # Finance & Provost review separating endowed scholarships from unfunded tuition discounting.
            (
                "[P3_Standard] Curriculum Proposal: Separate Endowed Aid from Unfunded Tuition Discount",
                (
                    "Budget & Provost offices reviewing donor-funded RESTRICTED_ENDOW scholarship growth vs UNRESTRICTED_OP discounting.\n\n"
                    # Link Net Tuition SQL Lab query and Cookbook NTR glossary anchor.
                    f"- Superset SQL Lab (Net Tuition Revenue): {sq_ntr}\n"
                    f"- Data Cookbook Glossary (Net Tuition Revenue): {COOKBOOK_PUBLIC_URL}/governance/business-glossary-and-metrics/#net_tuition_revenue"
                ),
                # Medium P3 finance review `In Progress` under Financial Aid steward queue.
                "Medium",
                "ir-steward-finaid",
                "provost_user@eduoss.local",
                "In Progress",
                # Record 14-char FDM fund-code separation and CFO reconciliation.
                "Ad-Hoc Data Request",
                "Confirmed `mart_net_tuition_aid` separates `UNRESTRICTED_OP` from `RESTRICTED_ENDOW` using 14-char FDM fund codes.",
                "Reconciled AY 2025 NTR totals with CFO Budget team; Tab 4 certified.",
            ),
            # Strategic P4 project proposal tracking Technolutions Slate CRM lakehouse integration.
            (
                "[P4_Strategic] New Integration: Technolutions Slate CRM to Cloud Lakehouse Migration",
                (
                    "12-week Scrumban roadmap approved (4 Epics, 16 stories, WIP Limit: 2/analyst). "
                    "HECVAT 4 & GLBA review scheduled with CISO in Weeks 1-2.\n\n"
                    # Link Frappe PM views, Superset admissions funnel, and OpenMetadata CRM lineage.
                    f"- Frappe PM Dashboard: {FRAPPE_PUBLIC_ORIGIN}/app/dashboard-view/EduOSS%20PM%20Dashboard\n"
                    f"- EduOSS Kanban: {FRAPPE_PUBLIC_ORIGIN}/kanban/\n"
                    f"- Superset CDS Funnel Tab: {sup_dash_url}\n"
                    f"- OpenMetadata (slate_crm_api): {OPENMETADATA_PUBLIC_URL}/"
                ),
                # Low P4 strategic roadmap ticket in `Open` status.
                "Low",
                "ir-core-analytics",
                "admissions-ops@eduoss.local",
                "Open",
                # Note HECVAT 4 rubric review and v2.0.0 milestone scope.
                "Strategic Project Proposal",
                "HECVAT 4 vendor rubric shared with CISO; Bronze contract mapping scoped under v2.0.0 Milestone M2.3.",
                "",
            ),
            # Strategic P4 statutory automation ticket covering State SLDS edit checks and NSC exchange.
            (
                "[P4_Strategic] State SLDS 10-Rule Edit Check & NSC StudentTracker Automation",
                (
                    "Automate monthly NSC StudentTracker 3.0 H1/D1/T1 exchange and strict-mode State SLDS edit-check receipts in Dagster.\n\n"
                    # Link Cookbook SOP-02 and Dagster automation page.
                    f"- Data Cookbook SOP-02 (SLDS & NSC): {COOKBOOK_PUBLIC_URL}/runbooks/sop-02-state-slds-and-nsc-exchange/\n"
                    f"- Dagster Automation: {DAGSTER_PUBLIC_URL}/automation"
                ),
                # Low P4 Phase 6 automation ticket marked `Closed`.
                "Low",
                "ir-steward-curriculum",
                "dean_eng_user@eduoss.local",
                "Closed",
                # Record strict-mode SLDS + OPEID parameterization completion.
                "Strategic Project Proposal",
                "Wired `SLDS_STRICT`, dynamic term resolution, and `INSTITUTION_OPEID` env parameterization into Phase 6 scripts.",
                "All 10 SLDS edit checks and NSC H1/D1/T1 audit passing in automated Dagster exports.",
            ),
        ]

        # Upsert all 14 demo tickets plus assignment, internal comment, and email reply.
        for subj, desc, prio, queue, raised_by, status, ttype, comment_txt, reply_txt in ticket_specs:
            tid = client.ensure_ticket(subj, desc, prio, queue, raised_by, status, ttype)
            created_tickets.append(tid)
            client.ensure_ticket_assignment(tid, "ir_analyst@eduoss.local")
            # Attach optional seeded internal steward comment and outbound email reply.
            if comment_txt:
                client.ensure_ticket_comment(tid, comment_txt, commented_by="ir_analyst@eduoss.local")
            if reply_txt:
                client.ensure_ticket_reply(tid, subj, reply_txt, sender="ir_analyst@eduoss.local")

    # Configure Kanban Board, Client Scripts, PM Dashboard, and strip stock defaults.
    client.ensure_survey_custom_fields()
    client.ensure_kanban_board()
    client.ensure_pm_dashboard()
    client.cleanup_upstream_defaults()

    # Print structured summary of seeded Frappe Helpdesk resources.
    print(
        f"Seeded Frappe Helpdesk: {len(teams)} teams, {len(seeded_users)} persona users, {len(created_tickets)} tickets ({created_tickets}), "
        f"{len(kb_ids)} KB articles, 4-Tier SLA, 5 Ticket Types, 6 Saved Replies, and Kanban Board."
    )


if __name__ == "__main__":
    main()
