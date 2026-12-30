"""Seed Frappe Helpdesk with edu-oss Domain Steward teams, realistic IR tickets, and KB articles."""

from __future__ import annotations

from collections.abc import Mapping
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote as url_quote

from dotenv import load_dotenv
import requests

_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from frappe_client import (
    SharedFrappeClient,
    ensure_tiptap_html,
    render_ticket_brief_html,
)
from kb_desk_loader import (
    RETIRED_KB_ARTICLE_TITLES,
    RETIRED_SAVED_REPLY_TITLES,
    load_kb_desk_bundle,
    render_saved_reply_html,
    render_tiptap_html,
)

load_dotenv()

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = str(_REPO_ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
from service_urls import resolve_service_url
from runtime_env import (
    is_production_env as is_production_env,
    origin_for_prefixed_url as _origin_for_prefixed_url,
)
from runtime_secrets import get_secret
from service_clients import login_superset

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

FRAPPE_PUBLIC_ORIGIN = _origin_for_prefixed_url(FRAPPE_PUBLIC_URL, "/helpdesk")
SUPERSET_PUBLIC_ORIGIN = _origin_for_prefixed_url(SUPERSET_PUBLIC_URL, "/superset")

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.api_contracts import WORK_CATEGORY_LABELS
from scripts.brand_tokens import (
    BRAND_PALETTE,
    FONT_SANS,
    KANBAN_STATUS_PILLS,
    SCROLL_DOWN_CHEVRON_SVG,
    SCROLL_TOP_CHEVRONS_SVG,
)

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
        *,
        overwrite_existing: bool = False,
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
                "filters": json.dumps([["subject", "=", subject]]),
                "fields": '["name","description","raised_by","priority","agent_group","status","ticket_type"]',
            },
            # Wait up to 15s for Frappe REST update.
            timeout=15,
        )
        # Parse existing tickets matching subject and update in place when overwrite_existing is True.
        r.raise_for_status()
        existing = r.json().get("data", [])
        if existing:
            # Preserve existing ticket ID across upgrades; only PUT when overwrite_existing is True.
            tname = str(existing[0]["name"])
            if overwrite_existing:
                self.session.put(
                    # Target existing `HD Ticket` document by name.
                    f"{self.base_url}/api/resource/HD Ticket/{tname}",
                    json=payload,
                    timeout=15,
                ).raise_for_status()
            # Return the preserved ticket ID without deleting comments or epic bindings.
            return tname
        # Create a brand-new `HD Ticket` when no subject match exists.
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
                "filters": json.dumps([["reference_ticket", "=", ticket_id]]),
                "fields": '["name","content"]',
            },
            timeout=15,
        )
        # Normalize plain text or Markdown into clean TipTap HTML before posting.
        html_body = ensure_tiptap_html(content)
        # Skip duplicate insert when either raw text or rendered HTML prefix already exists.
        if r.ok and any(
            content[:40] in str(c.get("content", "")) or html_body[:60] in str(c.get("content", ""))
            # Compare against every existing comment record returned for this ticket.
            for c in r.json().get("data", [])
        ):
            return
        # Insert internal steward comment via `HD Ticket Comment` REST resource.
        self.session.post(
            f"{self.base_url}/api/resource/HD Ticket Comment",
            json={
                # Attach comment to parent ticket with author and optional pin flag.
                "reference_ticket": ticket_id,
                "commented_by": commented_by,
                "is_pinned": is_pinned,
                # Send normalized TipTap HTML content to Frappe REST endpoint.
                "content": html_body,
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
                "filters": json.dumps([["reference_doctype", "=", "HD Ticket"], ["reference_name", "=", ticket_id]]),
                "fields": '["name","content"]',
            },
            timeout=15,
        )
        # Normalize plain text or Markdown into clean TipTap HTML before posting.
        html_body = ensure_tiptap_html(content)
        # Skip duplicate insert when either raw text or rendered HTML prefix already exists.
        if r.ok and any(
            content[:40] in str(c.get("content", "")) or html_body[:60] in str(c.get("content", ""))
            # Compare against every existing email Communication returned for this ticket.
            for c in r.json().get("data", [])
        ):
            return
        # Insert `Communication` email thread item linked to the `HD Ticket`.
        self.session.post(
            f"{self.base_url}/api/resource/Communication",
            json={
                # Mark as Email Communication thread on the parent HD Ticket.
                "communication_type": "Communication",
                "communication_medium": "Email",
                "subject": f"Re: {subject}",
                # Send normalized TipTap HTML content to Frappe REST endpoint.
                "content": html_body,
                "sent_or_received": sent_or_received,
                "sender": sender,
                "reference_doctype": "HD Ticket",
                # Link Communication record to parent `ticket_id` document.
                "reference_name": ticket_id,
            },
            timeout=15,
        ).raise_for_status()

    def ensure_article_category(
        self,
        category_name: str,
        *,
        parent_article_category: str | None = None,
        is_group: int = 0,
    ) -> str:
        """Create or update an ``HD Article Category`` (including optional subcategory hierarchy).

        Args:
            category_name: Human-readable Knowledge Base category title.
            parent_article_category: Optional parent ``HD Article Category`` name for subcategories.
            is_group: ``1`` when this category serves as a parent container for subcategories.

        Returns:
            Frappe document name of the created or existing ``HD Article Category``.
        """
        # Query existing HD Article Category by human-readable category_name.
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Article Category",
            # Filter by exact category_name so repeated seeding stays idempotent.
            params={"filters": json.dumps([["category_name", "=", category_name]])},
            timeout=15,
        )
        r.raise_for_status()
        # Update existing category hierarchy/group flags in place or create a new category.
        existing = r.json().get("data", [])
        payload: dict[str, Any] = {"category_name": category_name, "is_group": is_group}
        # Attach optional parent category when building v16 KB subcategory trees.
        if parent_article_category:
            payload["parent_article_category"] = parent_article_category
        if existing:
            cat_id = str(existing[0]["name"])
            # Keep existing category synced with desired parent/group attributes.
            self.session.put(
                f"{self.base_url}/api/resource/HD Article Category/{cat_id}",
                # Submit updated category payload with 15s HTTP timeout.
                json=payload,
                timeout=15,
            ).raise_for_status()
            return cat_id
        # Insert a new HD Article Category record when none exists for `category_name`.
        res = self.session.post(
            f"{self.base_url}/api/resource/HD Article Category",
            # Submit initial category definition and return its assigned document name.
            json=payload,
            timeout=15,
        )
        res.raise_for_status()
        return str(res.json()["data"]["name"])

    def ensure_article(
        self,
        title: str,
        markdown_text: str,
        category: str,
        *,
        visibility: str = "Customers",
        placeholders: Mapping[str, str] | None = None,
        overwrite_existing: bool = True,
    ) -> str:
        """Create or update a published ``HD Article`` rendered from Markdown to TipTap HTML.

        Args:
            title: Article heading used as natural lookup key.
            markdown_text: Source Markdown body with optional template placeholders.
            category: Target ``HD Article Category`` document name.
            visibility: Frappe v16 visibility scope (``Customers`` or ``Private``).
            placeholders: Optional placeholder map expanded before HTML conversion.
            overwrite_existing: When ``False``, preserve existing live UI edits.

        Returns:
            Frappe document name of the created or existing ``HD Article``.
        """
        # Convert Markdown source into Frappe TipTap-compatible HTML and check for existing title.
        html_content = render_tiptap_html(markdown_text, placeholders=placeholders)
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Article",
            # Look up by exact article title to update in place or insert cleanly.
            params={"filters": json.dumps([["title", "=", title]])},
            timeout=15,
        )
        r.raise_for_status()
        # Build published article payload carrying explicit v16 visibility scope.
        existing = r.json().get("data", [])
        payload = {
            "content": html_content,
            "category": category,
            # Keep seeded articles Published with scoped Customer/Private visibility.
            "status": "Published",
            "visibility": visibility,
        }
        # Update existing article only when overwrite is allowed by custody mode.
        if existing:
            art_name = str(existing[0]["name"])
            if overwrite_existing:
                # Submit updated content, category, and visibility scope.
                put_resp = self.session.put(
                    f"{self.base_url}/api/resource/HD Article/{art_name}",
                    # Send TipTap HTML, category ID, and Customer/Private visibility.
                    json=payload,
                    timeout=15,
                )
                if put_resp.status_code == 417:
                    # Frappe v16 forbids moving the last article out of a non-General category.
                    # Deleting the obsolete category moves its final article to General automatically.
                    cur_art = self.session.get(f"{self.base_url}/api/resource/HD Article/{art_name}", timeout=15)
                    old_cat = str((cur_art.json().get("data") or {}).get("category") or "") if cur_art.ok else ""
                    if old_cat and old_cat != category:
                        # Remove the retired category first, then retry moving the article.
                        self.session.delete(f"{self.base_url}/api/resource/HD Article Category/{old_cat}", timeout=15)
                        put_resp = self.session.put(
                            f"{self.base_url}/api/resource/HD Article/{art_name}",
                            # Retry moving the article into the target category cleanly.
                            json=payload,
                            timeout=15,
                        )
                # Raise if the update still fails after category fallback handling.
                put_resp.raise_for_status()
            return art_name
        # Insert new `Published` KB article when title does not exist yet.
        res = self.session.post(
            f"{self.base_url}/api/resource/HD Article",
            # Merge article title into shared payload for initial POST creation.
            json={"title": title, **payload},
            timeout=15,
        )
        res.raise_for_status()
        return str(res.json()["data"]["name"])

    def rebuild_kb_search_index(self) -> None:
        """Build RediSearch KB index and pre-warm both Gunicorn workers for instant Customer Portal deflection."""
        # Trigger RediSearch FT.CREATE/indexing on frappe-redis-cache and warm TextBlob workers.
        try:
            idx_resp = self.session.post(f"{self.base_url}/api/method/helpdesk.search.build_index", timeout=30)
            # Log non-fatal warning when RediSearch index build returns non-2xx.
            if not idx_resp.ok:
                print(f"Warning: helpdesk.search.build_index returned {idx_resp.status_code}: {idx_resp.text[:200]}")
            else:
                # Warm both Gunicorn workers with representative Higher-Ed search queries.
                for query in ("ferpa", "request"):
                    self.session.post(
                        # Exercise the Customer Portal KB search endpoint directly.
                        f"{self.base_url}/api/method/helpdesk.api.article.search",
                        json={"query": query},
                        timeout=30,
                    )
        # Keep seeding non-fatal if Redis search indexing is momentarily unavailable.
        except requests.RequestException as exc:
            print(f"Warning: helpdesk.search.build_index skipped: {exc}")

    def cleanup_upstream_defaults(
        self,
        *,
        keep_categories: set[str] | None = None,
    ) -> None:
        """Remove upstream Frappe boilerplate and legacy Cookbook-duplicated KB items.

        Args:
            keep_categories: Category names preserved from empty-category deletion.
        """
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

        # Frappe Helpdesk v16 reserves "General" permanently and blocks deleting its last article.
        # Archive any undeletable "Introduction" boilerplate as Private so it stays out of portals.
        for art_title in RETIRED_KB_ARTICLE_TITLES:
            r = self.session.get(
                # Query articles still linked to this category ID.
                f"{self.base_url}/api/resource/HD Article",
                params={"filters": json.dumps([["title", "=", art_title]]), "fields": '["name","category"]'},
                timeout=15,
            )
            # Delete matching retired/boilerplate KB articles, archiving if Frappe refuses deletion.
            if r.ok:
                for row in r.json().get("data", []):
                    art_id = str(row["name"])
                    del_resp = self.session.delete(f"{self.base_url}/api/resource/HD Article/{art_id}", timeout=15)
                    # Fall back to Private Archived status when Frappe blocks hard delete.
                    if not del_resp.ok:
                        self.session.put(
                            # Hide retired article from Customer Portal search and listings.
                            f"{self.base_url}/api/resource/HD Article/{art_id}",
                            json={"status": "Archived", "visibility": "Private"},
                            timeout=15,
                        )

        # Remove retired legacy Saved Reply macros replaced by the Higher-Ed reply pack.
        for reply_title in RETIRED_SAVED_REPLY_TITLES:
            r = self.session.get(
                f"{self.base_url}/api/resource/HD Saved Reply",
                # Look up retired Saved Reply by exact document name.
                params={"filters": json.dumps([["name", "=", reply_title]])},
                timeout=15,
            )
            # Delete matching retired Saved Reply document cleanly.
            if r.ok:
                for row in r.json().get("data", []):
                    self.session.delete(
                        # URL-encode Saved Reply title containing spaces or punctuation.
                        f"{self.base_url}/api/resource/HD Saved Reply/{url_quote(str(row['name']), safe='')}",
                        timeout=15,
                    )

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

        # Preserve requested seeded KB categories and remove any unused leftover categories.
        protected_cats = keep_categories if keep_categories is not None else {"General"}
        for cat_row in self.session.get(
            f"{self.base_url}/api/resource/HD Article Category",
            # Fetch up to 50 KB categories to identify unused non-General folders.
            params={"fields": '["name","category_name"]', "limit_page_length": 50},
            timeout=15,
        ).json().get("data", []):
            # Skip protected categories before checking whether any articles remain linked.
            if str(cat_row.get("category_name") or "") not in protected_cats:
                arts = self.session.get(
                    # Query articles still assigned to this candidate unused category.
                    f"{self.base_url}/api/resource/HD Article",
                    params={"filters": json.dumps([["category", "=", cat_row["name"]]])},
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
            # Warm 7-day sweep destination; intentionally excluded from EduOSS Kanban's 5 columns.
            {"label_agent": "Archived", "order": 6, "category": "Resolved", "color": "Gray", "different_view": 0, "enabled": 1},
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

        # Register the 5 canonical IR intake ticket types before linking default_ticket_type in HD Settings.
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

        # Set HD Settings defaults once all 5 HD Ticket Types exist on zero-state sites.
        self.session.put(
            f"{self.base_url}/api/resource/HD Settings/HD Settings",
            json={
                "default_priority": "Medium",
                # Align default ticket type and status with higher-ed IR intake schemas.
                "default_ticket_type": "Ad-Hoc Data Request",
                "default_ticket_status": "Open",
                # Reopened tickets return to Open rather than legacy Replied status.
                "ticket_reopen_status": "Open",
            },
            timeout=15,
        ).raise_for_status()

    def ensure_survey_custom_fields(self) -> None:
        """Seed all 5 intake-schema Custom Fields, HD Ticket defaults, and Default ticket template."""
        # Build Frappe `depends_on` formulas scoping each intake schema to its Ticket Type.
        cond_adhoc = "eval:doc.ticket_type=='Ad-Hoc Data Request'"
        cond_bug = "eval:doc.ticket_type=='Dashboard Access or Bug'"
        cond_ext_srv = "eval:doc.ticket_type=='External Institutional Survey'"
        # Separate IRB campus human-subjects surveys from strategic project proposals.
        cond_campus_srv = "eval:doc.ticket_type=='Campus Human-Subjects Survey'"
        cond_proj = "eval:doc.ticket_type=='Strategic Project Proposal'"

        # Declare all 14 conditional HD Ticket custom fields chained in form display order.
        specs: list[tuple[str, str, str, str, str, str, str]] = [
            # 1. Ad-Hoc Data Request: audience tier, public-release flag, and requested deadline.
            (
                "HD Ticket-custom_target_audience",
                "custom_target_audience",
                "Target Audience",
                # Dropdown selecting internal vs. executive vs. public release scope.
                "Select",
                "ticket_type",
                cond_adhoc,
                "Internal Department\nDean / Provost\nBoard / Executive\nExternal Public",
            ),
            # Flag requests destined for external publication requiring FERPA n < 10 suppression.
            (
                "HD Ticket-custom_external_public_release",
                "custom_external_public_release",
                "External Public Release (FERPA n < 10)",
                # Boolean checkbox anchored directly after Target Audience.
                "Check",
                "custom_target_audience",
                cond_adhoc,
                "",
            ),
            # Capture hard governance or Board packet deadlines for SLA prioritization.
            (
                "HD Ticket-custom_hard_deadline",
                "custom_hard_deadline",
                "Requested Deadline",
                # Date picker anchored after the FERPA public-release checkbox.
                "Date",
                "custom_external_public_release",
                cond_adhoc,
                "",
            ),
            # 2. Dashboard Access or Bug: target BI/AI/Cookbook surface and requested role tier.
            (
                "HD Ticket-custom_dashboard_or_app",
                "custom_dashboard_or_app",
                "Dashboard or App Area",
                # Free-text identifier for the Superset dashboard, EduAI view, or Cookbook page.
                "Data",
                "custom_hard_deadline",
                cond_bug,
                "",
            ),
            # Capture requested RBAC/RLS persona tier for Superset or Helpdesk access requests.
            (
                "HD Ticket-custom_requested_role",
                "custom_requested_role",
                "Requested Access Role",
                # Select options aligned with EduOSS OIDC role tiers.
                "Select",
                "custom_dashboard_or_app",
                cond_bug,
                "Provost\nDean (ENG)\nIR Analyst\nAdmin",
            ),
            # 3. External Institutional Survey: statutory instrument selector and census snapshot version.
            (
                "HD Ticket-custom_external_survey_instrument",
                "custom_external_survey_instrument",
                "Statutory / External Survey",
                # Select federal, CDS, ranking, or regional accreditation instrument.
                "Select",
                "custom_requested_role",
                cond_ext_srv,
                "IPEDS_EF\nIPEDS_GR\nCommon_Data_Set\nUS_News\nAccreditation_HLC_SACSCOC",
            ),
            # Pin canonical census snapshot_version for reproducible statutory filings.
            (
                "HD Ticket-custom_snapshot_version",
                "custom_snapshot_version",
                "Target Census Snapshot Version",
                # Free-text snapshot version anchor (e.g., 1 or restated version).
                "Data",
                "custom_external_survey_instrument",
                cond_ext_srv,
                "",
            ),
            # 4. Campus Human-Subjects Survey: instrument code, IRB approval, and contact window.
            (
                "HD Ticket-custom_instrument_code",
                "custom_instrument_code",
                "Survey Instrument Code",
                # Matches ref_survey_instruments code used by 30-day cooldown guard.
                "Data",
                "custom_snapshot_version",
                cond_campus_srv,
                "",
            ),
            # Require IRB approval tracking identifier for human-subjects campus surveys.
            (
                "HD Ticket-custom_irb_approval_number",
                "custom_irb_approval_number",
                "IRB Approval Number",
                # Free-text IRB protocol identifier screened by Dagster intake sensor.
                "Data",
                "custom_instrument_code",
                cond_campus_srv,
                "",
            ),
            # Record proposed start date for 30-day survey fatigue cooldown conflict checks.
            (
                "HD Ticket-custom_proposed_start_date",
                "custom_proposed_start_date",
                "Proposed Start Date",
                # Date picker evaluated against academic calendar break/freeze windows.
                "Date",
                "custom_irb_approval_number",
                cond_campus_srv,
                "",
            ),
            # Record proposed survey administration close date.
            (
                "HD Ticket-custom_proposed_end_date",
                "custom_proposed_end_date",
                "Proposed End Date",
                # Date picker paired with start date for cooldown window calculation.
                "Date",
                "custom_proposed_start_date",
                cond_campus_srv,
                "",
            ),
            # 5. Strategic Project Proposal: executive sponsor, source scope, and HECVAT 4 review.
            (
                "HD Ticket-custom_executive_sponsor",
                "custom_executive_sponsor",
                "Executive Sponsor",
                # Cabinet-level sponsor endorsing multi-sprint strategic engineering work.
                "Data",
                "custom_proposed_end_date",
                cond_proj,
                "",
            ),
            # Capture upstream vendor/ERP/CRM system or major scope description.
            (
                "HD Ticket-custom_proposed_source_system",
                "custom_proposed_source_system",
                "Proposed Source System / Scope",
                # Free-text source system identifier (e.g., Slate CRM or Workday).
                "Data",
                "custom_executive_sponsor",
                cond_proj,
                "",
            ),
            # Track whether CISO HECVAT 4 / GLBA vendor security review has been initiated.
            (
                "HD Ticket-custom_hecvat_review_initiated",
                "custom_hecvat_review_initiated",
                "HECVAT 4 / GLBA Review Initiated",
                # Boolean checkbox gating vendor integration kickoff.
                "Check",
                "custom_proposed_source_system",
                cond_proj,
                "",
            ),
            # 6. /projects/ Epics, Gantt Timeline & Opt-In Work Sizing Fields
            (
                "HD Ticket-custom_epic_id",
                "custom_epic_id",
                "Linked Project Epic ID",
                # Native link back to /projects/ Epics without hardcoded ticket numbers.
                "Data",
                "custom_hecvat_review_initiated",
                "",
                "",
            ),
            (
                # Planned Epic start date synced from /projects/ schedule edits.
                "HD Ticket-custom_start_date",
                "custom_start_date",
                "Planned Start Date",
                "Date",
                # Anchor start date immediately after custom_epic_id.
                "custom_epic_id",
                "",
                "",
            ),
            (
                # Planned Epic target completion date synced from /projects/.
                "HD Ticket-custom_due_date",
                "custom_due_date",
                "Planned Due Date",
                "Date",
                # Anchor due date immediately after planned start date.
                "custom_start_date",
                "",
                "",
            ),
            (
                # Optional capacity effort band (XS/S/M/L) for calibration rollups.
                "HD Ticket-custom_effort_band",
                "custom_effort_band",
                "Effort Band (Opt-In)",
                "Select",
                # Allow analysts to optionally tag effort band size on tickets.
                "custom_due_date",
                "",
                "\nXS\nS\nM\nL",
            ),
            (
                # Governed Higher-Ed work category sourced directly from WORK_CATEGORY_LABELS.
                "HD Ticket-custom_work_category",
                "custom_work_category",
                "Work Category",
                "Select",
                # Populate select options from single-source API contract taxonomy.
                "custom_effort_band",
                "",
                "\n" + "\n".join(WORK_CATEGORY_LABELS.keys()),
            ),
            # Tier 1-3 Retention, Warm Archive & Legal Hold fields
            ("HD Ticket-custom_closed_at", "custom_closed_at", "Closed At (UTC)", "Datetime", "custom_work_category", "", ""),
            ("HD Ticket-custom_term_code", "custom_term_code", "Academic Term Code", "Data", "custom_closed_at", "", ""),
            (
                # Statutory retention class driving 365-day archival and annual disposition review.
                "HD Ticket-custom_retention_class",
                "custom_retention_class",
                "Retention Class",
                "Select",
                # Select options aligned with deploy/retention_policy.json record classes.
                "custom_term_code",
                "",
                "\ngeneral_helpdesk_tickets\nsurvey_frames_and_irb_records\nfinancial_aid_title_iv_grants\nfinancial_aid_direct_loans\nferpa_disclosures_and_foia\nstatutory_permanent",
            ),
            # Retain-until fiscal year marker, unconditional Legal Hold flag, and SQL archive timestamp.
            ("HD Ticket-custom_retain_until_fy", "custom_retain_until_fy", "Retain Until FY", "Data", "custom_retention_class", "", ""),
            ("HD Ticket-custom_legal_hold", "custom_legal_hold", "Legal / Audit Hold", "Check", "custom_retain_until_fy", "", ""),
            ("HD Ticket-custom_archived_to_sql_at", "custom_archived_to_sql_at", "Archived To SQL At (UTC)", "Datetime", "custom_legal_hold", "", ""),
        ]
        # Upsert each conditional Custom Field onto the HD Ticket DocType.
        for cf_name, fieldname, label, fieldtype, insert_after, cond, options in specs:
            # Build Custom Field document payload anchored to HD Ticket.
            payload: dict[str, Any] = {
                "name": cf_name,
                "dt": "HD Ticket",
                # Bind machine fieldname and human-readable label for portal/desk UI.
                "fieldname": fieldname,
                "label": label,
                # Set field type, layout anchor, and conditional visibility formula.
                "fieldtype": fieldtype,
                "insert_after": insert_after,
                "depends_on": cond,
            }
            # Attach newline-delimited Select options when declared for the field.
            if options:
                payload["options"] = options
            self.upsert_resource("Custom Field", cf_name, payload)

        # Configure HD Ticket Property Setters so Frappe v16 TicketFields propagates defaults natively.
        for field_name, default_val in (
            ("status", "Open"),
            ("priority", "Medium"),
            # Default Ticket Type to Ad-Hoc Data Request so its conditional fields appear immediately.
            ("ticket_type", "Ad-Hoc Data Request"),
        ):
            ps_name = f"HD Ticket-{field_name}-default"
            # Upsert DocField default Property Setter for status, priority, and ticket_type.
            self.upsert_resource(
                "Property Setter",
                ps_name,
                {
                    "doctype_or_field": "DocField",
                    # Bind Property Setter to HD Ticket field default property.
                    "doc_type": "HD Ticket",
                    "field_name": field_name,
                    "property": "default",
                    # Store literal default string value for new ticket initialization.
                    "property_type": "Text",
                    "value": default_val,
                },
            )

        # Author the Default HD Ticket Template exposing core + conditional fields to portal/desk forms.
        template_payload = {
            "name": "Default",
            "template_name": "Default",
            # Provide concise intake instructions directly above the form fields.
            "about": "Select a Ticket Type, enter a short Subject, and provide a detailed explanation (required to create a ticket).",
            "fields": [
                # Core intake fields: Ticket Type, Priority, and Agent-only Domain Steward Team.
                {
                    "fieldname": "ticket_type",
                    "visible_to": "Everyone",
                    # Allow updating intake type during triage and set placeholder hint.
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "Ad-Hoc Data Request",
                },
                # Priority field visible to both requesters and Helpdesk Agents.
                {
                    "fieldname": "priority",
                    "visible_to": "Everyone",
                    # Allow agents/requesters to view and refine SLA priority.
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "Medium",
                },
                # Domain Steward team selector restricted to Helpdesk Agents.
                {
                    "fieldname": "agent_group",
                    "visible_to": "Agents",
                    # Keep Domain Steward team assignment visible only to Helpdesk Agents.
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "Assign Domain Steward team",
                },
                # Schema 1: Ad-Hoc Data Request target audience dropdown.
                {
                    "fieldname": "custom_target_audience",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                },
                # Schema 1: FERPA n < 10 external public release checkbox.
                {
                    "fieldname": "custom_external_public_release",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                },
                # Schema 1: Requested hard deadline date picker.
                {
                    "fieldname": "custom_hard_deadline",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                },
                # Schema 2: Dashboard Access or Bug target BI/AI/Cookbook surface field.
                {
                    "fieldname": "custom_dashboard_or_app",
                    "visible_to": "Everyone",
                    # Provide example BI/AI/Cookbook surface names in placeholder.
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "e.g., Superset Exec Command Center / EduAI / Cookbook",
                },
                # Schema 2: Requested EduOSS access role tier dropdown.
                {
                    "fieldname": "custom_requested_role",
                    "visible_to": "Everyone",
                    # Allow editing requested access role after ticket triage.
                    "editable_after_creation": 1,
                    "required": 0,
                },
                # Schema 3: External Institutional Survey statutory instrument dropdown.
                {
                    "fieldname": "custom_external_survey_instrument",
                    "visible_to": "Everyone",
                    # Allow refining statutory survey classification during steward review.
                    "editable_after_creation": 1,
                    "required": 0,
                },
                # Schema 3: Target frozen census snapshot version field.
                {
                    "fieldname": "custom_snapshot_version",
                    "visible_to": "Everyone",
                    # Show canonical snapshot version example placeholder.
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "e.g., 1",
                },
                # Schema 4: Campus Human-Subjects Survey instrument code field.
                {
                    "fieldname": "custom_instrument_code",
                    "visible_to": "Everyone",
                    # Provide NSSE/campus instrument code format placeholder.
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "e.g., NSSE-2026 or CAMPUS-BELONGING",
                },
                # Schema 4: IRB protocol approval tracking number field.
                {
                    "fieldname": "custom_irb_approval_number",
                    "visible_to": "Everyone",
                    # Provide IRB approval format placeholder.
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "e.g., IRB-2026-0142",
                },
                # Schema 4: Proposed survey launch date for 30-day cooldown guard.
                {
                    "fieldname": "custom_proposed_start_date",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                },
                # Schema 4: Proposed survey end date for cooldown window checks.
                {
                    "fieldname": "custom_proposed_end_date",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                },
                # Schema 5: Strategic Project Proposal executive sponsor field.
                {
                    "fieldname": "custom_executive_sponsor",
                    "visible_to": "Everyone",
                    # Provide cabinet-level sponsor placeholder.
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "e.g., Provost / VP Enrollment",
                },
                # Schema 5: Proposed source ERP/CRM system or integration scope field.
                {
                    "fieldname": "custom_proposed_source_system",
                    "visible_to": "Everyone",
                    # Provide source integration example placeholder.
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "e.g., Technolutions Slate CRM",
                },
                # Schema 5: CISO HECVAT 4 / GLBA security review initiation checkbox.
                {
                    "fieldname": "custom_hecvat_review_initiated",
                    "visible_to": "Everyone",
                    # Track HECVAT 4 / GLBA status updates across project triage.
                    "editable_after_creation": 1,
                    "required": 0,
                },
            ],
        }
        # Persist the Default HD Ticket Template so both Customer and Agent forms render it.
        self.upsert_resource("HD Ticket Template", "Default", template_payload)

    def ensure_saved_reply(
        self,
        title: str,
        message: str,
        *,
        scope: str = "Global",
        teams: list[str] | None = None,
        overwrite_existing: bool = True,
    ) -> None:
        """Create or update a Frappe ``HD Saved Reply`` macro respecting dual-mode custody.

        Args:
            title: Saved Reply display title and document name.
            message: TipTap-safe HTML reply body.
            scope: Frappe scope (``Global`` or ``Team``).
            teams: Optional list of ``HD Team`` names when ``scope == "Team"``.
            overwrite_existing: When ``False``, preserve existing live UI edits.
        """
        # Look up existing Saved Reply by exact title before deciding POST vs. PUT.
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Saved Reply",
            # Match by document name so updates stay idempotent across re-seeds.
            params={"filters": json.dumps([["name", "=", title]])},
            timeout=15,
        )
        r.raise_for_status()
        # Assemble Saved Reply body and attach team rows when scoped to specific queues.
        payload: dict[str, Any] = {"title": title, "message": message, "scope": scope}
        if scope == "Team" and teams:
            payload["teams"] = [{"team": team_name} for team_name in teams]
        # Update existing Saved Reply only when overwrite is enabled by custody mode.
        if r.json().get("data"):
            if overwrite_existing:
                self.session.put(
                    # URL-encode Saved Reply title and apply updated HTML body.
                    f"{self.base_url}/api/resource/HD Saved Reply/{url_quote(title, safe='')}",
                    json=payload,
                    timeout=15,
                ).raise_for_status()
            # Return early once existing Saved Reply has been handled.
            return
        # Insert new Saved Reply macro when not yet seeded.
        self.session.post(
            # POST initial Saved Reply document to Frappe REST API.
            f"{self.base_url}/api/resource/HD Saved Reply",
            json=payload,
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
        # Clear currency on Count Number Cards and upsert each KPI widget idempotently.
        for card in cards:
            card["currency"] = ""
            self.upsert_resource("Number Card", str(card["name"]), card)

        # Define four Okabe-Ito-colored Group-By `Dashboard Chart` widgets.
        charts = [
            ("Workload by Domain Steward Team", "agent_group", "Bar", "#0072B2"),
            ("Work Mix by Intake Type", "ticket_type", "Bar", "#009E73"),
            # Status pipeline and priority breakdown charts.
            ("Ticket Status Pipeline", "status", "Bar", "#E69F00"),
            ("Priority Distribution", "priority", "Pie", "#D55E00"),
        ]
        # Build each Count chart payload with blank currency so Frappe renders ticket counts.
        for cname, group_field, ctype, color in charts:
            # Configure Group-By chart metadata anchored on the `HD Ticket` DocType.
            chart_payload = {
                "chart_name": cname,
                "chart_type": "Group By",
                "document_type": "HD Ticket",
                # Count tickets grouped by `group_field` using Bar or Pie layout.
                "group_by_type": "Count",
                "group_by_based_on": group_field,
                "type": ctype,
                "color": color,
                # Explicitly clear `currency` to suppress Frappe USD formatting on Pie/tooltip counts.
                "currency": "",
                "filters_json": "[]",
                "is_public": 0,
                # Restrict chart visibility to Desk operational roles (`Agent`, `System Manager`).
                "roles": [{"role": "Agent"}, {"role": "Agent Manager"}, {"role": "System Manager"}],
                "timeseries": 0,
            }
            # Upsert Dashboard Chart idempotently via inherited `SharedFrappeClient`.
            self.upsert_resource("Dashboard Chart", cname, chart_payload)

        # Build Editor.js block layout for the `EduOSS Hub` Desk Workspace.
        ws_name = "EduOSS Hub"
        ws_content = (
            '[{"id":"hdr1","type":"header","data":{"text":"<span class=\\"h4\\">EduOSS Platform &amp; Analytics Hub</span>","col":12}},'
            '{"id":"sc0","type":"shortcut","data":{"shortcut_name":"Platform Portal","col":4}},'
            '{"id":"sc1","type":"shortcut","data":{"shortcut_name":"Superset Analytics","col":4}},'
            '{"id":"sc2","type":"shortcut","data":{"shortcut_name":"EduAI Query Assistant","col":4}},'
            '{"id":"sc3","type":"shortcut","data":{"shortcut_name":"Dagster Orchestration","col":4}},'
            '{"id":"sc4","type":"shortcut","data":{"shortcut_name":"EduOSS Kanban","col":4}},'
            '{"id":"sc5","type":"shortcut","data":{"shortcut_name":"OpenMetadata Governance","col":4}},'
            '{"id":"sc6","type":"shortcut","data":{"shortcut_name":"Zensical Data Cookbook","col":4}},'
            '{"id":"sc7","type":"shortcut","data":{"shortcut_name":"Ticket Archive","col":4}},'
            '{"id":"hdr2","type":"header","data":{"text":"<span class=\\"h5\\">Live Operations KPIs</span>","col":12}},'
            '{"id":"nc1","type":"number_card","data":{"number_card_name":"Open IR Work Items","col":4}},'
            '{"id":"nc2","type":"number_card","data":{"number_card_name":"P1 & P2 Urgent Items","col":4}},'
            '{"id":"nc3","type":"number_card","data":{"number_card_name":"Resolved IR Items","col":4}},'
            '{"id":"hdr3","type":"header","data":{"text":"<span class=\\"h5\\">Workload &amp; Intake Analytics</span>","col":12}},'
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
            "module": "Helpdesk",
            "type": "Workspace",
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
                {
                    # Native Frappe DocType shortcut with live Archived ticket count badge.
                    "label": "Ticket Archive",
                    "type": "DocType",
                    "link_to": "HD Ticket",
                    # Open native HD Ticket List View filtered strictly to Status = Archived.
                    "doc_view": "List",
                    "stats_filter": '{"status":"Archived"}',
                },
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
        self.upsert_resource("Workspace", ws_name, ws_payload)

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
        self.upsert_resource("Dashboard", dash_name, dash_payload)
        self.clear_desk_cache()

    def clear_desk_cache(self) -> None:
        """Invalidate Frappe Desk bootinfo/workspace sidebar cache after seeding Workspaces."""
        try:
            self.session.post(f"{self.base_url}/api/method/frappe.sessions.clear", timeout=15)
        except requests.RequestException:
            pass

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
                "roles": [{"role": "Agent"}, {"role": "Agent Manager"}, {"role": "Workspace Manager"}],
            },
            {
                # Platform Admin Desk persona (`System Manager`).
                "email": "admin@eduoss.local",
                "first_name": "Platform",
                "last_name": "Admin",
                # System Manager grants full Frappe Desk + Workspace configuration rights.
                "user_type": "System User",
                "new_password": get_secret("FRAPPE_PASSWORD", "admin"),
                "roles": [{"role": "Agent"}, {"role": "Agent Manager"}, {"role": "System Manager"}, {"role": "Workspace Manager"}],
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
        """Mark Helpdesk onboarding complete and apply configurable EduOSS Help Center branding."""
        # Resolve customizable campus Help Center branding strings from environment variables.
        brand_name = os.getenv("EDUOSS_HELPDESK_BRAND_NAME", "EduOSS Helpdesk").strip() or "EduOSS Helpdesk"
        banner_title = os.getenv("EDUOSS_HELPDESK_BANNER_TITLE", "How can we help?").strip() or "How can we help?"
        # Default banner subtitle highlights Higher-Ed request guides and FERPA policies.
        banner_subtitle = (
            os.getenv(
                "EDUOSS_HELPDESK_BANNER_SUBTITLE",
                # Fall back to concise Higher-Ed guidance subtitle when env override is unset.
                "Request guides, FERPA policies, and calendar windows.",
            ).strip()
            or "Request guides, FERPA policies, and calendar windows."
        )
        # Resolve Help Center search bar placeholder replacing upstream SaaS copy.
        search_placeholder = (
            os.getenv(
                "EDUOSS_HELPDESK_SEARCH_PLACEHOLDER",
                # Fall back to Higher-Ed placeholder when campus override is unset.
                "Search data requests, FERPA policy, or census windows...",
            ).strip()
            or "Search data requests, FERPA policy, or census windows..."
        )
        # Persist HD Settings branding and mark first-run setup wizard complete.
        self.session.put(
            f"{self.base_url}/api/resource/HD Settings/HD Settings",
            json={
                # Mark Frappe onboarding wizard complete so agents land directly on Helpdesk.
                "setup_complete": 1,
                "initial_helpdesk_name_setup_skipped": 1,
                # Apply campus Helpdesk brand title, Soft Grain banner, and Higher-Ed subtitle.
                "brand_name": brand_name,
                "banner_preset": "Soft Grain",
                # Apply banner heading and concise Higher-Ed guidance subtitle.
                "banner_title": banner_title,
                "banner_subtitle": banner_subtitle,
            },
            timeout=15,
        )
        # Override upstream SaaS search placeholder via native Frappe Translation (zero image fork).
        src_placeholder = "Search articles (e.g. billing, integration, or general)"
        tr_resp = self.session.get(
            # Query existing English Translation rows matching the upstream placeholder string.
            f"{self.base_url}/api/resource/Translation",
            params={"filters": json.dumps([["language", "=", "en"], ["source_text", "=", src_placeholder]])},
            timeout=15,
        )
        # Upsert English Translation override when Frappe Translation endpoint responds cleanly.
        if tr_resp.ok:
            existing_tr = tr_resp.json().get("data", [])
            tr_payload = {
                # Map stock English placeholder text to campus-configured Higher-Ed copy.
                "language": "en",
                "source_text": src_placeholder,
                "translated_text": search_placeholder,
            }
            # Update existing Translation record in place or create a new override row.
            if existing_tr:
                self.session.put(
                    f"{self.base_url}/api/resource/Translation/{existing_tr[0]['name']}",
                    # Persist updated English Translation text on existing Frappe row.
                    json=tr_payload,
                    timeout=15,
                )
            else:
                self.session.post(f"{self.base_url}/api/resource/Translation", json=tr_payload, timeout=15)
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
            # Upsert each Property Setter idempotently via `SharedFrappeClient`.
            self.upsert_resource("Property Setter", ps_name, ps_payload)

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
        self.upsert_resource("Kanban Board", board_name, board_payload)
        self._ensure_kanban_layout_script()

    def _ensure_kanban_layout_script(self) -> None:
        """Apply Frappe v16 Kanban v2 styling: 5-column fit, priority pills, and scroll fade + arrow overlay."""
        p_urg = KANBAN_STATUS_PILLS["urgent"]
        p_high = KANBAN_STATUS_PILLS["high"]
        # Medium and Low pill color tuples from shared EduOSS brand tokens.
        p_med = KANBAN_STATUS_PILLS["medium"]
        p_low = KANBAN_STATUS_PILLS["low"]
        # Compose Kanban v2 CSS for 5-column 1280px fit, scroll fades, chevron button, and priority pills.
        kanban_v2_css = (
            f".kn-board {{ gap: 8px !important; font-family: {FONT_SANS} !important; -webkit-font-smoothing: antialiased; }} "
            f".kn-board .kn-column {{ position: relative !important; flex: 1 1 0 !important; min-width: 175px !important; max-width: none !important; background: {BRAND_PALETTE['bg']} !important; border: 1px solid {BRAND_PALETTE['border']} !important; border-radius: 12px !important; }} "
            ".kn-board .kn-column-header { padding-left: 10px !important; padding-right: 4px !important; } "
            ".kn-board .kn-column-body { padding-left: 8px !important; padding-right: 8px !important; padding-bottom: 34px !important; scrollbar-width: none !important; } "
            ".kn-board .kn-column-body::-webkit-scrollbar { display: none !important; } "
            # Apply smooth top/bottom gradient fade masks driven by data-scroll-top/bottom attributes.
            ".kn-board .kn-column[data-scroll-top=\"0\"][data-scroll-bottom=\"1\"] .kn-column-body { -webkit-mask-image: linear-gradient(to bottom, #000 0%, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px)); mask-image: linear-gradient(to bottom, #000 0%, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px)); } "
            ".kn-board .kn-column[data-scroll-top=\"1\"][data-scroll-bottom=\"0\"] .kn-column-body { -webkit-mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 100%); mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 100%); } "
            ".kn-board .kn-column[data-scroll-top=\"1\"][data-scroll-bottom=\"1\"] .kn-column-body { -webkit-mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px)); mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px)); } "
            ".eduoss-scroll-btn { position: absolute; left: 50%; bottom: 8px; transform: translateX(-50%); width: 26px; height: 26px; border-radius: 999px; border: 1px solid rgba(15, 23, 42, 0.12); background: rgba(255, 255, 255, 0.9); backdrop-filter: blur(8px); -webkit-backdrop-filter: blur(8px); color: #4b5563; box-shadow: 0 2px 8px rgba(15, 23, 42, 0.08); display: none; align-items: center; justify-content: center; cursor: pointer; z-index: 4; padding: 0; transition: background-color 140ms ease, transform 140ms ease, color 140ms ease; } "
            ".eduoss-scroll-btn:hover { background: #ffffff; color: #111827; transform: translateX(-50%) translateY(1px); } "
            # Reveal floating chevron button whenever more cards sit below the column viewport.
            ".kn-board .kn-column[data-scroll-bottom=\"1\"] .eduoss-scroll-btn { display: inline-flex; } "
            ".eduoss-top-btn.eduoss-top-btn--stage { position: absolute; left: 50%; top: 8px; transform: translateX(-50%); width: 26px; height: 26px; border-radius: 999px; border: 1px solid rgba(15, 23, 42, 0.12); background: rgba(255, 255, 255, 0.9); backdrop-filter: blur(8px); -webkit-backdrop-filter: blur(8px); color: #4b5563; box-shadow: 0 2px 8px rgba(15, 23, 42, 0.08); display: none; align-items: center; justify-content: center; cursor: pointer; z-index: 4; padding: 0; transition: background-color 140ms ease, transform 140ms ease, color 140ms ease; } "
            ".eduoss-top-btn.eduoss-top-btn--stage:hover { background: #ffffff; color: #111827; transform: translateX(-50%) translateY(-1px); } "
            ".kn-board .kn-column[data-scroll-top=\"1\"] .eduoss-top-btn.eduoss-top-btn--stage { display: inline-flex; } "
            f".kn-board .kn-card {{ padding: 10px !important; border-radius: 10px !important; border-color: {BRAND_PALETTE['border']} !important; transition: transform 0.14s ease, box-shadow 0.14s ease, border-color 0.14s ease !important; }} "
            ".kn-board .kn-card:hover { transform: translateY(-1px); border-color: rgba(15, 23, 42, 0.18) !important; box-shadow: 0 4px 10px rgba(15, 23, 42, 0.05) !important; } "
            ".kn-board .kn-card a[data-doctype=\"HD Ticket Priority\"] { display: inline-flex; align-items: center; padding: 1px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; line-height: 1.45; text-decoration: none !important; } "
            # Color-code Urgent, High, Medium, and Low priority badges on Kanban v2 cards.
            f".kn-board .kn-card a[data-doctype=\"HD Ticket Priority\"][data-value=\"Urgent\"] {{ background: {p_urg.bg}; border: 1px solid {p_urg.border}; color: {p_urg.fg} !important; }} "
            f".kn-board .kn-card a[data-doctype=\"HD Ticket Priority\"][data-value=\"High\"] {{ background: {p_high.bg}; border: 1px solid {p_high.border}; color: {p_high.fg} !important; }} "
            f".kn-board .kn-card a[data-doctype=\"HD Ticket Priority\"][data-value=\"Medium\"] {{ background: {p_med.bg}; border: 1px solid {p_med.border}; color: {p_med.fg} !important; }} "
            f".kn-board .kn-card a[data-doctype=\"HD Ticket Priority\"][data-value=\"Low\"] {{ background: {p_low.bg}; border: 1px solid {p_low.border}; color: {p_low.fg} !important; }}"
        )
        # JS helper syncing Kanban v2 scroll-fade masks and floating scroll-down buttons.
        sync_scroll_js = (
            "  function syncKanbanScroll() {\n"
            "    document.querySelectorAll('.kn-board .kn-column').forEach(function(col) {\n"
            "      var body = col.querySelector('.kn-column-body');\n"
            "      if (!body) return;\n"
            "      var btn = col.querySelector('.eduoss-scroll-btn');\n"
            "      if (!btn) {\n"
            "        btn = document.createElement('button');\n"
            "        btn.type = 'button';\n"
            "        btn.className = 'eduoss-scroll-btn';\n"
            "        btn.title = 'Scroll down';\n"
            "        btn.setAttribute('aria-label', 'Scroll column down');\n"
            f"        btn.innerHTML = '{SCROLL_DOWN_CHEVRON_SVG}';\n"
            "        btn.addEventListener('click', function() { body.scrollBy({ top: 180, behavior: 'smooth' }); });\n"
            "        col.appendChild(btn);\n"
            "      }\n"
            "      var topBtn = col.querySelector('.eduoss-top-btn--stage');\n"
            "      if (!topBtn) {\n"
            "        topBtn = document.createElement('button');\n"
            "        topBtn.type = 'button';\n"
            "        topBtn.className = 'eduoss-top-btn eduoss-top-btn--stage';\n"
            "        topBtn.title = 'Back to top';\n"
            "        topBtn.setAttribute('aria-label', 'Scroll column to top');\n"
            f"        topBtn.innerHTML = '{SCROLL_TOP_CHEVRONS_SVG}';\n"
            "        topBtn.addEventListener('click', function() { body.scrollTo({ top: 0, behavior: 'smooth' }); });\n"
            "        col.appendChild(topBtn);\n"
            "      }\n"
            "      var cards = body.querySelectorAll('.kn-card');\n"
            "      var bodyRect = body.getBoundingClientRect();\n"
            "      var lastCard = cards[cards.length - 1];\n"
            "      var hasMoreBelow = lastCard ? (lastCard.getBoundingClientRect().bottom > bodyRect.bottom - 2) : false;\n"
            "      var topAttr = body.scrollTop > 4 ? '1' : '0';\n"
            "      var botAttr = hasMoreBelow ? '1' : '0';\n"
            "      if (col.getAttribute('data-scroll-top') !== topAttr) col.setAttribute('data-scroll-top', topAttr);\n"
            "      if (col.getAttribute('data-scroll-bottom') !== botAttr) col.setAttribute('data-scroll-bottom', botAttr);\n"
            "      if (!body.dataset.eduossScrollBound) {\n"
            "        body.dataset.eduossScrollBound = '1';\n"
            "        body.addEventListener('scroll', syncKanbanScroll, { passive: true });\n"
            "      }\n"
            "    });\n"
            "  }\n"
            "  function scheduleKanbanSync() {\n"
            "    if (window.__eduossKanbanRaf) return;\n"
            "    window.__eduossKanbanRaf = requestAnimationFrame(function() {\n"
            "      window.__eduossKanbanRaf = 0;\n"
            "      if (document.querySelector('.kn-board .kn-column-body')) syncKanbanScroll();\n"
            "    });\n"
            "  }\n"
            "  window.__eduossSyncKanbanScroll = syncKanbanScroll;\n"
        )
        # Register List-view Client Script injecting Kanban v2 CSS and scroll-fade synchronization.
        list_script = (
            "frappe.listview_settings['HD Ticket'] = frappe.listview_settings['HD Ticket'] || {};\n"
            "frappe.listview_settings['HD Ticket'].add_fields = ['priority', 'agent_group', 'ticket_type', 'raised_by'];\n"
            "(function() {\n"
            "  let st = document.getElementById('eduoss-kanban-fix');\n"
            "  if (!st) {\n"
            "    st = document.createElement('style');\n"
            "    st.id = 'eduoss-kanban-fix';\n"
            "    document.head.appendChild(st);\n"
            "  }\n"
            f"  st.textContent = {json.dumps(kanban_v2_css)};\n"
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
            "        if (m.target && m.target.classList && (m.target.classList.contains('eduoss-scroll-btn') || m.target.classList.contains('eduoss-top-btn'))) continue;\n"
            "        if (document.querySelector('.kn-board .kn-column-body')) { scheduleKanbanSync(); break; }\n"
            "      }\n"
            "    });\n"
            "    window.__eduossKanbanObserver.observe(document.body, { childList: true, subtree: true });\n"
            "  }\n"
            "  if (window.frappe && frappe.router && frappe.router.on && !window.__eduossKanbanRouterBound) {\n"
            "    window.__eduossKanbanRouterBound = true;\n"
            "    frappe.router.on('change', function() {\n"
            "      setTimeout(scheduleKanbanSync, 150);\n"
            "      setTimeout(scheduleKanbanSync, 600);\n"
            "    });\n"
            "  }\n"
            "})();\n"
        )
        # Upsert the single HD Ticket List Client Script for Kanban v2 polish.
        payload = {
            "name": "EduOSS Kanban Layout Fix",
            "dt": "HD Ticket",
            # Target List view so the script runs across Kanban and List routes.
            "view": "List",
            "enabled": 1,
            "script": list_script,
        }
        self.upsert_resource("Client Script", "EduOSS Kanban Layout Fix", payload)


def _fetch_superset_saved_query_urls() -> dict[str, str]:
    """Resolve live Superset SQL Lab Saved Query URLs by label (best-effort).

    Returns:
        Mapping from Saved Query label to Superset SQL Lab deep-link URL.
    """
    try:
        # Log in to Superset API with short 5s timeout (best-effort during seeding).
        sess = requests.Session()
        tok = login_superset(SUPERSET_URL, SUPERSET_USER, SUPERSET_PASSWORD, session=sess, timeout=5)
        # Return empty lookup when Superset is unavailable or rejects login.
        if not tok:
            return {}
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
            str(item["label"]): resolve_service_url("superset", f"/sqllab/?savedQueryId={item['id']}", context="ticket")
            for item in r.json().get("result", [])
            # Continue building structured Frappe ticket payload and metadata fields.
            if item.get("label") and item.get("id")
        }
    except requests.RequestException:
        return {}


def resolve_kb_placeholders() -> dict[str, str]:
    """Build KB article and Saved Reply URL/contact placeholders via ``scripts/service_urls.py``.

    Returns:
        Mapping of template placeholder tokens to topology-aware URLs and campus contacts.
    """
    # Derive Frappe origin from ticket-context URL so KB links match active portal/link modes.
    frappe_help_url = resolve_service_url("helpdesk", "/helpdesk", context="ticket", use_demo_sso=False)
    frappe_origin = _origin_for_prefixed_url(frappe_help_url, "/helpdesk")
    return {
        # Resolve console base URLs via scripts/service_urls.py for path, subdomain, and demo SSO parity.
        "COOKBOOK_PUBLIC_URL": resolve_service_url("cookbook", "/cookbook", context="ticket").rstrip("/"),
        "SUPERSET_PUBLIC_URL": resolve_service_url("superset", "/superset", context="ticket").rstrip("/"),
        "EDUAI_PUBLIC_URL": resolve_service_url("eduai", "/eduai", context="ticket").rstrip("/"),
        "FRAPPE_PUBLIC_ORIGIN": "" if frappe_origin == "/helpdesk" else frappe_origin.rstrip("/"),
        # Route OpenMetadata to /sso/openmetadata in demo and /governance (or subdomain) in standup.
        "OPENMETADATA_PUBLIC_URL": resolve_service_url("governance", "/governance", context="ticket").rstrip("/"),
        "PUBLIC_RECORDS_EMAIL": os.getenv("EDUOSS_PUBLIC_RECORDS_EMAIL", "").strip() or "[Public Records Contact Email]",
        "MEDIA_RELATIONS_EMAIL": os.getenv("EDUOSS_MEDIA_RELATIONS_EMAIL", "").strip() or "[Media Relations Contact]",
        "REGISTRAR_EMAIL": os.getenv("EDUOSS_REGISTRAR_EMAIL", "").strip() or "[Registrar Contact]",
        # Populate campus steward and secure-transfer contact placeholders with safe defaults.
        "FINAID_EMAIL": os.getenv("EDUOSS_FINAID_EMAIL", "").strip() or "[Financial Aid Contact]",
        "IRB_EMAIL": os.getenv("EDUOSS_IRB_EMAIL", "").strip() or "[IRB Office Contact]",
        # Resolve optional secure-transfer drop URL for FERPA/GLBA handoff guidance.
        "SECURE_TRANSFER_URL": (
            os.getenv("EDUOSS_SECURE_TRANSFER_URL", "").strip()
            or "[Approved Secure Transfer Link or Office Drop Folder]"
        ),
    }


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
    client.ensure_survey_custom_fields()
    client.ensure_kanban_board()
    client.ensure_pm_dashboard()

    # Load Higher-Ed KB policy articles, Saved Replies, and synonyms (with optional campus overlay).
    blueprint_root = os.getenv("EDUOSS_BLUEPRINT_DIR", "").strip()
    kb_override_dir = (
        Path(blueprint_root) / "05-service-delivery-and-pm" / "ticketing" / "kb_templates"
        # Use campus override directory only when EDUOSS_BLUEPRINT_DIR is configured.
        if blueprint_root
        else None
    )
    # Merge core repository KB templates with any campus blueprint overrides.
    kb_bundle = load_kb_desk_bundle(
        REPO_ROOT / "05-service-delivery-and-pm" / "ticketing" / "kb_templates",
        override_dir=kb_override_dir,
    )
    # Respect dual-mode state ownership: preserve live Frappe UI edits under ui_managed default.
    state_mode = os.getenv("EDUOSS_STATE_MODE", "ui_managed").strip().lower()
    overwrite_kb = (state_mode == "gitops_locked") or (
        os.getenv("EDUOSS_FORCE_RESEED_KB", "").strip().lower() in {"1", "true", "yes"}
    )
    # Apply the same dual-mode non-clobbering guard to seeded demo tickets.
    overwrite_tickets = (state_mode == "gitops_locked") or (
        os.getenv("EDUOSS_FORCE_RESEED_DEMO", "").strip().lower() in {"1", "true", "yes"}
    )
    # Resolve topology-aware KB URL placeholders and upsert the 4 Helpdesk KB categories.
    kb_placeholders = resolve_kb_placeholders()
    cat_ids: dict[str, str] = {}
    for cat in kb_bundle.categories:
        cat_ids[cat.slug] = client.ensure_article_category(cat.category_name)

    # Seed published Higher-Ed KB articles and map titles to public Help Center URLs.
    kb_ids: dict[str, str] = {}
    for art in kb_bundle.articles:
        # Upsert each Markdown KB article into its resolved Frappe category.
        kb_ids[art.title] = client.ensure_article(
            art.title,
            art.markdown_body,
            # Resolve target category ID and apply custody-aware overwrite policy.
            cat_ids[art.category_slug],
            visibility=art.visibility,
            # Expand campus contact/URL placeholders and honor dual-mode custody flag.
            placeholders=kb_placeholders,
            overwrite_existing=overwrite_kb,
        )
    kb_urls = {title: f"/help/articles/{art_id}" for title, art_id in kb_ids.items()}

    # Seed 1-click Higher-Ed Saved Replies rendered as TipTap-safe HTML.
    for reply in kb_bundle.saved_replies:
        client.ensure_saved_reply(
            reply.title,
            render_saved_reply_html(reply.markdown_body, placeholders=kb_placeholders),
            # Preserve team scoping and dual-mode UI edit custody on Saved Replies.
            scope=reply.scope,
            teams=reply.teams,
            # Honor gitops_locked vs ui_managed overwrite policy cleanly.
            overwrite_existing=overwrite_kb,
        )

    # Seed Higher-Ed search synonyms for Customer Portal KB deflection.
    for syn in kb_bundle.synonyms:
        client.upsert_resource(
            "HD Synonyms",
            # Upsert keyword synonym group into Frappe Helpdesk search dictionary.
            syn.word,
            {"word": syn.word, "synonyms": [{"synonym": term} for term in syn.synonyms]},
        )

    # Clean up upstream boilerplate defaults while protecting active KB categories, then reindex search.
    keep_cat_names = {cat.category_name for cat in kb_bundle.categories}
    client.cleanup_upstream_defaults(keep_categories=keep_cat_names)
    client.rebuild_kb_search_index()

    # Resolve live Superset Saved Query deep-links (best-effort) for ticket bodies.
    sq_urls = _fetch_superset_saved_query_urls()
    sup_dash_url = resolve_service_url("superset", "/superset/dashboard/eduoss-executive-command-center/", context="ticket")
    sup_sqllab_fallback = resolve_service_url("superset", "/sqllab/", context="ticket")
    om_href = resolve_service_url("governance", "/governance/", context="ticket")
    # Resolve topology-aware links for Dagster, EduAI, and internal Frappe workspaces.
    dagster_auto_href = resolve_service_url("dagster", "/dagster/automation", context="ticket")
    eduai_href = resolve_service_url("eduai", "/eduai/", context="ticket")
    hub_href = resolve_service_url("hub", "/hub/", context="ticket", use_demo_sso=False)
    kanban_href = resolve_service_url("kanban", "/kanban/", context="ticket", use_demo_sso=False)
    # Map named Superset SQL Lab saved queries with safe fallback to `/sqllab/`.
    sq_census_audit = sq_urls.get("Census Control Totals & Pell Career Audit", sup_sqllab_fallback)
    sq_census_hc = sq_urls.get("Official Census Headcount & SCH by Campus", sup_sqllab_fallback)
    sq_retention = sq_urls.get("Fall-to-Fall FTFT Retention (FERPA Suppressed)", sup_sqllab_fallback)
    # Resolve DFW bottleneck and Net Tuition Revenue SQL Lab deep-links.
    sq_dfw = sq_urls.get("Gateway & Developmental Course DFW Bottlenecks", sup_sqllab_fallback)
    sq_ntr = sq_urls.get("Net Tuition Revenue (Unfunded Discount vs Endowed Aid)", sup_sqllab_fallback)

    def _cookbook_href(path: str) -> str:
        """Resolve a Cookbook page link in ticket context."""
        # Delegate to shared service_urls resolver for path/subdomain/email portability.
        return resolve_service_url("cookbook", path, context="ticket")

    # Seed realistic demo tickets only outside production/standup environments.
    created_tickets: list[str] = []
    if not is_prod:
        # Load `frappe_webhook_router.py` via `runpy` to generate canonical quarantine subjects.
        from frappe_webhook_router import route_quarantine_alert as route_alert

        # Route 4 representative quarantine/R2T4 anomalies through the production webhook router.
        q_census = route_alert(
            "CENSUS_CONTROL_RECONCILIATION_VARIANCE",
            "Fall 2025 census snapshot (v1) differs from the SIS control total by +3 headcount and needs dual-control review.",
        )
        # Route unmapped aid fund code alert to Financial Aid steward queue.
        q_fund = route_alert(
            "UNMAPPED_FUND_CODE",
            "Financial aid fund INST-NEW-9999 appeared in student aid events without a matching entry in the fund crosswalk.",
        )
        # Route unmapped academic program alert to Curriculum steward queue.
        q_prog = route_alert(
            "UNMAPPED_PROGRAM_CODE",
            "Two newly approved Data Science certificate stacks (CERT-DSCI-AI) were set aside in the program quarantine view pending mapping.",
        )
        # Route Title IV R2T4 unofficial withdrawal alert to Financial Aid steward queue.
        q_r2t4 = route_alert(
            "TITLE_IV_R2T4_OR_SAP_ALERT",
            "14 unofficial withdrawals with last attendance before the 60% term point were flagged for Title IV R2T4 review.",
        )

        # 14 realistic tickets spanning all 4 teams, all 5 types, all 4 priorities, and all 5 workflow columns
        ticket_specs = [
            # Ticket 5: P2 Title IV R2T4 unofficial withdrawal roster in QA.
            (
                "[P1_Critical] Registration Census Pipeline Outage — PgBouncer Pool Saturation",
                render_ticket_brief_html(
                    # Continue building structured Frappe ticket payload and metadata fields.
                    summary=(
                        "The overnight ELT job paused during the 10th-day census window after PgBouncer "
                        "reached its client connection limit on Server 1."
                    ),
                    # State the explicit deliverable required to close this ticket.
                    deliverable="Restore PgBouncer pool headroom and confirm the next nightly ELT run completes cleanly.",
                    # Attach structured steward and governance metadata pairs.
                    details=(
                        ("Pipeline job", "eduoss_daily_elt_job"),
                        ("Priority", "Critical (Census window)"),
                    ),
                    # List actionable troubleshooting or verification steps.
                    next_steps=(
                        "Check PgBouncer pool saturation on port 6432 and confirm clean connection teardown.",
                        "Re-run the overnight job and confirm the Portal health status returns to current.",
                    ),
                    # Provide root-relative links to related consoles and Cookbook runbooks.
                    links=(
                        ("Dagster Automation", dagster_auto_href),
                        ("Cookbook Quarantine & Incident Triage Runbook", _cookbook_href("/cookbook/runbooks/incident-quarantine-and-drift-triage/")),
                        ("OpenMetadata Catalog (SIS OLTP)", om_href),
                    ),
                ),
                # Urgent P1 ticket routed to `ir-core-analytics` in Open column.
                "Urgent",
                "ir-core-analytics",
                "dagster-alerts@eduoss.local",
                "Open",
                # Initial PgBouncer diagnostic comment and recovery reply.
                "Dashboard Access or Bug",
                "Checked PgBouncer pool metrics on port 6432, raised DEFAULT_POOL_SIZE headroom, and confirmed clean connection teardown.",
                "Transaction pooling has recovered. Monitoring tonight's 3:30 AM refresh before closing.",
            ),
            # Ticket 7: Engineering Dean Census vs Live Banner deflection ticket (Closed).
            (
                q_census["subject"],
                render_ticket_brief_html(
                    summary=str(q_census["details"]),
                    # State the explicit deliverable required to close this ticket.
                    deliverable=(
                        "Reconcile the 3-record variance and document either a late-drop explanation "
                        "or dual-control approval for a v2 census restatement."
                    ),
                    # Attach structured steward and governance metadata pairs.
                    details=(
                        ("Assigned steward", str(q_census["steward_title"])),
                        ("Approval required", "Dual control (University Registrar and Director of Institutional Research)"),
                        ("Reference guide", "Census vs. Live Data Guide"),
                    ),
                    # List actionable troubleshooting or verification steps.
                    next_steps=(
                        "Compare the frozen census cohort against live SIS registrations in Superset SQL Lab.",
                        "Confirm whether the 3 records reflect late retroactive drops or an upstream ETL defect.",
                        "If a material defect is confirmed, record a dual-control restatement to v2 per the Cookbook policy.",
                    ),
                    # Provide root-relative links to related consoles and Cookbook runbooks.
                    links=(
                        ("Superset SQL Lab: Census Control Audit", sq_census_audit),
                        ("Cookbook: Snapshot & Restatement Policy", _cookbook_href("/cookbook/architecture/snapshot-and-restatement/")),
                        ("OpenMetadata: Census Control Totals", om_href),
                    ),
                ),
                # Map webhook SLA priority into Frappe priority enum; place `In Progress`.
                SLA_TO_PRIORITY[q_census["priority"]],
                q_census["queue"],
                "dagster-alerts@eduoss.local",
                "In Progress",
                # Attach dual-career investigation comment and reconciliation reply.
                "Ad-Hoc Data Request",
                "Identified 3 dual-career UG/GR students counted once under canonical_person_id compared to twice in the legacy report.",
                "Prepared the campus-level and primary-plan reconciliation summary for Registrar and IR Director sign-off.",
            ),
            # Ticket 9: Engineering Dean Superset RLS provisioning request (Closed).
            (
                "[P2_Urgent] External Institutional Survey: IPEDS Fall Enrollment (EF) & CDS Sign-Off",
                render_ticket_brief_html(
                    # Continue building structured Frappe ticket payload and metadata fields.
                    summary=(
                        "Annual IPEDS Fall Enrollment (EF) and Common Data Set figures are ready from the "
                        "frozen official census snapshot (v1)."
                    ),
                    # State the explicit deliverable required to close this ticket.
                    deliverable="Provost Office sign-off and archival of the NCES DCS submission receipt in the Statutory Vault.",
                    # Attach structured steward and governance metadata pairs.
                    details=(
                        ("Filing scope", "IPEDS EF1 and Common Data Set Sections B & C"),
                        ("Survey track", "Statutory filing (exempt from campus survey cooldown)"),
                    ),
                    # Provide ticket-context links to related consoles and Cookbook runbooks.
                    links=(
                        ("Superset Certified Executive Dashboard", sup_dash_url),
                        ("Superset SQL Lab: Census Headcount & SCH", sq_census_hc),
                        # Link IPEDS SOP runbook and OpenMetadata census catalog.
                        ("Cookbook SOP-01: IPEDS Fall Enrollment", _cookbook_href("/cookbook/runbooks/sop-01-ipeds-fall-enrollment/")),
                        ("OpenMetadata: IPEDS Census & Retention", om_href),
                    ),
                ),
                # High priority Provost request in QA waiting for final attestation.
                "High",
                "ir-core-analytics",
                "provost_user@eduoss.local",
                "QA",
                # Attach EF1 key-value assertion comment and Provost sign-off reply.
                "External Institutional Survey",
                "Verified census control reconciliation and generated the EF1 key-value upload with zero validation errors.",
                "Shared the EF1 reconciliation summary and CDS Section B/C totals with the Provost Office for final attestation.",
            ),
            # Ticket 11: EduAI Sandbox verification request for Pell retention equity gap (QA).
            (
                q_fund["subject"],
                render_ticket_brief_html(
                    summary=str(q_fund["details"]),
                    # State the explicit deliverable required to close this ticket.
                    deliverable="Confirm whether INST-NEW-9999 maps to Unrestricted Operating or Restricted Endowed aid and update ref_aid_fund_codes.",
                    # Attach structured steward and governance metadata pairs.
                    details=(
                        ("Assigned steward", str(q_fund["steward_title"])),
                        ("Unmapped code", "INST-NEW-9999"),
                        ("Target crosswalk", "ref_aid_fund_codes"),
                    ),
                    # Provide root-relative links to related consoles and Cookbook runbooks.
                    links=(
                        ("Dagster Quarantine & Drift Sensors", dagster_auto_href),
                        ("Cookbook: Quarantine & Drift Triage Runbook", _cookbook_href("/cookbook/runbooks/incident-quarantine-and-drift-triage/")),
                        ("OpenMetadata: Financial Aid Crosswalk", om_href),
                    ),
                ),
                # Routed to Financial Aid steward queue in `On Hold` awaiting fund mapping.
                SLA_TO_PRIORITY[q_fund["priority"]],
                q_fund["queue"],
                "dagster-alerts@eduoss.local",
                "On Hold",
                # Internal note waiting on Controller fund classification.
                "Ad-Hoc Data Request",
                "Waiting on Financial Aid Controller confirmation on whether INST-NEW-9999 maps to UNRESTRICTED_OP or RESTRICTED_ENDOW.",
                "",
            ),
            # Ticket 13: Strategic Slate CRM to Cloud Lakehouse migration project (Open).
            (
                q_r2t4["subject"],
                render_ticket_brief_html(
                    summary=str(q_r2t4["details"]),
                    # State the explicit deliverable required to close this ticket.
                    deliverable="Review the 14 flagged student records via the restricted Financial Aid analyst role ahead of the federal 45-day R2T4 deadline.",
                    # Attach structured steward and governance metadata pairs.
                    details=(
                        ("Assigned steward", str(q_r2t4["steward_title"])),
                        ("Privacy tier", "L4 Restricted (excluded from BI and EduAI)"),
                    ),
                    # Provide root-relative links to related consoles and Cookbook runbooks.
                    links=(
                        ("Cookbook: Data Classification & FERPA Policy", _cookbook_href("/cookbook/governance/data-classification-and-ferpa/")),
                        ("OpenMetadata: Financial Aid Awards View", om_href),
                    ),
                ),
                # Routed to Financial Aid steward queue in `QA`.
                SLA_TO_PRIORITY[q_r2t4["priority"]],
                q_r2t4["queue"],
                "dagster-alerts@eduoss.local",
                "QA",
                # Document secure PgBouncer `role_finaid_analyst` extraction & encrypted delivery.
                "Ad-Hoc Data Request",
                "Extracted the restricted student roster through the Financial Aid analyst role and confirmed it remains excluded from BI and EduAI.",
                "Delivered the encrypted R2T4 roster to the Director of Financial Aid ahead of the 45-day Title IV return deadline.",
            ),
            # Quarantine triage ticket for unmapped program/CIP crosswalk rows.
            (
                q_prog["subject"],
                render_ticket_brief_html(
                    summary=str(q_prog["details"]),
                    # State the explicit deliverable required to close this ticket.
                    deliverable="Confirm the CIP code and IPEDS award level for CERT-DSCI-AI and update seed_program_plan_crosswalk.csv.",
                    # Attach structured steward and governance metadata pairs.
                    details=(
                        ("Assigned steward", str(q_prog["steward_title"])),
                        ("Program code", "CERT-DSCI-AI"),
                        ("Target crosswalk", "seed_program_plan_crosswalk.csv"),
                    ),
                    # Provide root-relative links to related consoles and Cookbook runbooks.
                    links=(
                        ("Cookbook: Quarantine & Drift Triage Runbook", _cookbook_href("/cookbook/runbooks/incident-quarantine-and-drift-triage/")),
                        ("OpenMetadata: Unmapped Programs Quarantine", om_href),
                    ),
                ),
                # Routed to Curriculum steward queue and marked `Closed`.
                SLA_TO_PRIORITY[q_prog["priority"]],
                q_prog["queue"],
                "dagster-alerts@eduoss.local",
                "Closed",
                # Record CIP 11.0104 crosswalk addition and passing dbt assertion.
                "Ad-Hoc Data Request",
                "Added CERT-DSCI-AI (CIP 11.0104, IPEDS award level 2) to the program crosswalk and verified 100% coverage.",
                "Crosswalk update merged and nightly dbt build completed with zero quarantined rows.",
            ),
            # Deflected FAQ ticket reconciling frozen 10th-day census headcount vs. live Banner.
            (
                "[P3_Standard] Why does Fall 2025 Engineering Headcount differ from Live Banner?",
                render_ticket_brief_html(
                    # Continue building structured Frappe ticket payload and metadata fields.
                    summary=(
                        "The College of Engineering reported 18 fewer students on Superset Tab 1 than in today's "
                        "live Banner operational query."
                    ),
                    # State the explicit deliverable required to close this ticket.
                    deliverable="Verify whether the 18 registrations occurred after the 10th-day census freeze and share the reconciliation explanation.",
                    # Provide root-relative links to related consoles and Cookbook runbooks.
                    links=(
                        ("Superset Certified Dashboard", sup_dash_url),
                        ("Cookbook FAQ: Census vs. Live Data", _cookbook_href("/cookbook/guides/faq-census-vs-live-data/")),
                        ("Helpdesk Requester Guide", kb_urls.get("How to Submit an Effective Data Request", "/help/")),
                    ),
                ),
                # Medium P3 ticket raised by Engineering Dean and closed after FAQ reply.
                "Medium",
                "ir-steward-registrar",
                "dean_eng_user@eduoss.local",
                "Closed",
                # Record post-census late-add audit and Saved Reply response.
                "Ad-Hoc Data Request",
                "Confirmed all 18 records were late registrations added after the 10th-day census freeze.",
                "Shared the Census vs. Live Data FAQ and self-service guide with the Dean's office. Reconciliation confirmed.",
            ),
            # Campus human-subjects survey intake verifying IRB approval and FERPA opt-outs.
            (
                "[P3_Standard] Campus Survey Request: NSSE Spring Administration (IRB-2026-0412)",
                render_ticket_brief_html(
                    # Continue building structured Frappe ticket payload and metadata fields.
                    summary=(
                        "Campus survey approval request for the Spring NSSE administration covering First-Year "
                        "and Senior cohorts under IRB-2026-0412."
                    ),
                    # State the explicit deliverable required to close this ticket.
                    deliverable="Confirm final spring launch dates after IRB Chair sign-off.",
                    # Attach structured steward and governance metadata pairs.
                    details=(
                        ("IRB protocol", "IRB-2026-0412"),
                        ("Governance checks", "30-day survey cooldown and FERPA directory opt-outs verified"),
                    ),
                    # Provide root-relative links to related consoles and Cookbook runbooks.
                    links=(
                        ("Cookbook: Data Request Prioritization Policy", _cookbook_href("/cookbook/guides/policy-data-request-prioritization/")),
                        ("OpenMetadata: Survey Frame & Responses", om_href),
                        ("EduAI Assistant", eduai_href),
                    ),
                ),
                # Medium P3 survey request placed `On Hold` pending IRB schedule confirmation.
                "Medium",
                "ir-steward-registrar",
                "provost_user@eduoss.local",
                "On Hold",
                # Record IRB validation, 312 opt-out exclusions, and pending chair reply.
                "Campus Human-Subjects Survey",
                "Validated IRB-2026-0412 approval and confirmed 312 FERPA opt-out students are excluded from the survey frame.",
                "Waiting on IRB Chair confirmation of the final spring invitation window.",
            ),
            # Superset BI RBAC/RLS provisioning ticket for Engineering Dean college-scoped access.
            (
                "[P3_Standard] Enable Engineering Dean RLS Role in Superset BI",
                render_ticket_brief_html(
                    # Continue building structured Frappe ticket payload and metadata fields.
                    summary=(
                        "Access request for college-scoped Superset dashboards for the Dean of Engineering "
                        "(College of Engineering rows only, with Finance Net Tuition restricted)."
                    ),
                    # State the explicit deliverable required to close this ticket.
                    deliverable="Provision EduOSS_Dean_ENG role and verify Engineering row-level security isolation.",
                    # Provide root-relative links to related consoles and Cookbook runbooks.
                    links=(
                        ("Superset Certified Dashboard", sup_dash_url),
                        ("Cookbook: Campus Data Literacy Guide", _cookbook_href("/cookbook/guides/campus-data-literacy/")),
                    ),
                ),
                # Medium P3 access request closed after `EduOSS_Dean_ENG` RLS validation.
                "Medium",
                "ir-steward-curriculum",
                "dean_eng_user@eduoss.local",
                "Closed",
                # Record RLS rule provisioning and live API verification against Tab 4.
                "Dashboard Access or Bug",
                "Provisioned the EduOSS_Dean_ENG role and college-scoped row-level security rules in Superset.",
                "Verified the Dean of Engineering sees only Engineering rows and cannot access restricted Finance tables.",
            ),
            # High-priority gateway course DFW investigation linking SQL Lab and glossary definitions.
            (
                "[P2_Urgent] Gateway Calculus & Chemistry DFW Spike Investigation (Fall 2025)",
                render_ticket_brief_html(
                    # Continue building structured Frappe ticket payload and metadata fields.
                    summary=(
                        "Provost Student Success taskforce requested a primary-component DFW breakdown for "
                        "MATH-140 and CHEM-111 to guide Supplemental Instruction tutor placement."
                    ),
                    # State the explicit deliverable required to close this ticket.
                    deliverable="Certified gateway DFW summary excluding zero-credit paired labs and incorporating amended grades.",
                    # Provide root-relative links to related consoles and Cookbook runbooks.
                    links=(
                        ("Superset SQL Lab: Gateway DFW Bottlenecks", sq_dfw),
                        ("Cookbook Glossary: DFW Rate", _cookbook_href("/cookbook/governance/business-glossary-and-metrics/#dfw_rate")),
                        ("OpenMetadata: Course Bottlenecks Mart", om_href),
                    ),
                ),
                # High P2 request `In Progress` under Curriculum steward queue.
                "High",
                "ir-steward-curriculum",
                "provost_user@eduoss.local",
                "In Progress",
                # Document `amended_grade` coalescing and zero-credit lab exclusion.
                "Ad-Hoc Data Request",
                "Verified amended grades are incorporated and zero-credit paired lab sections are excluded.",
                "Published the Tab 3 Gateway Bottleneck brief. Provost Academic Affairs confirmed tutoring allocation.",
            ),
            # EduAI self-service verification ticket certifying Board-packet Pell retention numbers.
            (
                "[P3_Standard] EduAI Verification: Fall-to-Fall Retention Equity Gap by Pell Status",
                render_ticket_brief_html(
                    # Continue building structured Frappe ticket payload and metadata fields.
                    summary=(
                        "Provost Office drafted a Fall-to-Fall retention comparison by college and entering "
                        "Pell status in EduAI and requested steward verification before Board packet inclusion."
                    ),
                    # State the explicit deliverable required to close this ticket.
                    deliverable="Confirm FERPA n < 10 suppression and official retention mart parity prior to Board distribution.",
                    # Provide root-relative links to related consoles and Cookbook runbooks.
                    links=(
                        ("Superset SQL Lab: FTFT Retention", sq_retention),
                        ("Cookbook: EduAI Self-Service & Verification Guide", _cookbook_href("/cookbook/guides/eduai-self-service-and-verification/")),
                        ("EduAI Assistant", eduai_href),
                    ),
                ),
                # Medium P3 verification request in `QA` column.
                "Medium",
                "ir-core-analytics",
                "provost_user@eduoss.local",
                "QA",
                # Record FERPA small-cell audit and Board packet clearance.
                "Ad-Hoc Data Request",
                "Confirmed the EduAI query applied primary and complementary FERPA n < 10 suppression properly.",
                "Certified against official retention marts (v1) and cleared for inclusion in the Board packet.",
            ),
            # Finance & Provost review separating endowed scholarships from unfunded tuition discounting.
            (
                "[P3_Standard] Curriculum Proposal: Separate Endowed Aid from Unfunded Tuition Discount",
                render_ticket_brief_html(
                    # Continue building structured Frappe ticket payload and metadata fields.
                    summary=(
                        "Budget and Provost offices requested separate reporting for donor-funded Restricted Endowed "
                        "scholarships versus Unrestricted Operating tuition discounting."
                    ),
                    # State the explicit deliverable required to close this ticket.
                    deliverable="Reconcile AY 2025 Net Tuition Revenue split by FDM fund classification and certify Tab 4.",
                    # Provide root-relative links to related consoles and Cookbook runbooks.
                    links=(
                        ("Superset SQL Lab: Net Tuition Revenue", sq_ntr),
                        ("Cookbook Glossary: Net Tuition Revenue", _cookbook_href("/cookbook/governance/business-glossary-and-metrics/#net_tuition_revenue")),
                    ),
                ),
                # Medium P3 finance review `In Progress` under Financial Aid steward queue.
                "Medium",
                "ir-steward-finaid",
                "provost_user@eduoss.local",
                "In Progress",
                # Record 14-char FDM fund-code separation and CFO reconciliation.
                "Ad-Hoc Data Request",
                "Confirmed mart_net_tuition_aid separates Unrestricted Operating from Restricted Endowed funds via FDM fund codes.",
                "Reconciled AY 2025 Net Tuition Revenue totals with the CFO Budget team and certified Tab 4.",
            ),
            # Strategic P4 project proposal tracking Technolutions Slate CRM lakehouse integration.
            (
                "[P4_Strategic] New Integration: Technolutions Slate CRM to Cloud Lakehouse Migration",
                render_ticket_brief_html(
                    # Continue building structured Frappe ticket payload and metadata fields.
                    summary=(
                        "Approved 12-week Slate CRM onboarding roadmap across 4 Epics with a WIP limit of "
                        "2 active items per analyst. HECVAT 4 and GLBA review with the CISO is scheduled for Weeks 1 and 2."
                    ),
                    # State the explicit deliverable required to close this ticket.
                    deliverable="Complete CISO HECVAT 4 review and finalize Bronze contract mapping for Slate CRM.",
                    # Provide ticket-context links to Hub, Kanban, Superset, and OpenMetadata.
                    links=(
                        ("EduOSS Hub", hub_href),
                        ("EduOSS Kanban Board", kanban_href),
                        # Link admissions funnel dashboard and Slate CRM governance metadata.
                        ("Superset Admissions Funnel", sup_dash_url),
                        ("OpenMetadata: Slate CRM API", om_href),
                    ),
                ),
                # Low P4 strategic roadmap ticket in `Open` status.
                "Low",
                "ir-core-analytics",
                "admissions-ops@eduoss.local",
                "Open",
                # Note HECVAT 4 rubric review and v2.0.0 milestone scope.
                "Strategic Project Proposal",
                "Shared the HECVAT 4 rubric with the CISO and scoped the Bronze contract mapping.",
                "",
            ),
            # Strategic P4 statutory automation ticket covering State SLDS edit checks and NSC exchange.
            (
                "[P4_Strategic] State SLDS 10-Rule Edit Check & NSC StudentTracker Automation",
                render_ticket_brief_html(
                    # Continue building structured Frappe ticket payload and metadata fields.
                    summary=(
                        "Automate monthly NSC StudentTracker 3.0 exchanges and strict-mode State SLDS "
                        "10-rule edit-check receipts inside Dagster."
                    ),
                    # State the explicit deliverable required to close this ticket.
                    deliverable="Passing automated Dagster exports with 10-rule SLDS validation and NSC H1/D1/T1 audit receipts.",
                    # Provide root-relative links to related consoles and Cookbook runbooks.
                    links=(
                        ("Cookbook SOP-02: State SLDS & NSC Exchange", _cookbook_href("/cookbook/runbooks/sop-02-state-slds-and-nsc-exchange/")),
                        ("Dagster Automation", dagster_auto_href),
                    ),
                ),
                # Low P4 Phase 6 automation ticket marked `Closed`.
                "Low",
                "ir-steward-curriculum",
                "dean_eng_user@eduoss.local",
                "Closed",
                # Record strict-mode SLDS + OPEID parameterization completion.
                "Strategic Project Proposal",
                "Wired strict SLDS validation, dynamic term resolution, and OPEID parameterization into the export pipeline.",
                "All 10 SLDS edit checks and NSC H1/D1/T1 validations are passing in automated Dagster exports.",
            ),
            (
                # Prior-term IPEDS statutory compliance ticket swept to warm Archived status.
                "[P1_Compliance] Prior-Term IPEDS Spring Completions & 12-Month Enrollment Sign-Off",
                render_ticket_brief_html(
                    # Continue building structured Frappe ticket payload and metadata fields.
                    summary=(
                        "Prior-term IPEDS Spring Collection filing is complete and its DCS confirmation receipt "
                        "is archived in the Statutory Vault. Moved from Closed to Archived after 7 days."
                    ),
                    # Provide root-relative links to related consoles and Cookbook runbooks.
                    links=(
                        ("Cookbook SOP-01: IPEDS Reporting", _cookbook_href("/cookbook/runbooks/sop-01-ipeds-fall-enrollment/")),
                        ("Dagster Automation", dagster_auto_href),
                    ),
                ),
                # High-priority Registrar steward queue ticket raised by Provost.
                "High",
                "ir-steward-registrar",
                "provost_user@eduoss.local",
                "Archived",
                # Classified as External Institutional Survey with permanent statutory retention.
                "External Institutional Survey",
                "Archived the DCS receipt and manifest SHA-256 in MinIO WORM storage and moved the ticket to Ticket Archive.",
                "IPEDS Spring Completions and 12-Month Enrollment filings were accepted by NCES DCS with zero edit errors.",
            ),
            (
                # Prior-term Engineering DFW review ticket swept to warm Archived status.
                "[P3_AdHoc] Prior-Term College of Engineering Course Bottleneck & DFW Review",
                render_ticket_brief_html(
                    # Continue building structured Frappe ticket payload and metadata fields.
                    summary=(
                        "Prior-term gateway STEM DFW breakdown (with FERPA n < 10 suppression) delivered for "
                        "the College of Engineering academic planning retreat. Moved to Ticket Archive after 7 days."
                    ),
                    # Provide root-relative links to related consoles and Cookbook runbooks.
                    links=(("Superset Executive Dashboard", sup_dash_url),),
                ),
                # Medium-priority Curriculum steward ticket raised by Engineering Dean.
                "Medium",
                "ir-steward-curriculum",
                "dean_eng_user@eduoss.local",
                "Archived",
                # Standard ad-hoc request retained under general_helpdesk_tickets schedule.
                "Ad-Hoc Data Request",
                "Verified small-cell suppression across Engineering gateway sections and archived the completed ticket.",
                "Delivered the suppressed Engineering gateway DFW summary. Results remain available on Superset Tab 3.",
            ),
        ]

        # Map canonical subject substrings to native Frappe custom_epic_id bindings for /projects/.
        _STARTER_EPIC_BY_SUBJECT_KEY: tuple[tuple[str, str], ...] = (
            ("IPEDS Fall Enrollment (EF)", "ep-fall-ipeds-slds"),
            ("CENSUS_CONTROL_RECONCILIATION_VARIANCE", "ep-fall-ipeds-slds"),
            ("IPEDS Spring Completions", "ep-fall-ipeds-slds"),
            # Gateway DFW, Engineering Program Review, and Slate onboarding Epic bindings.
            ("Gateway Calculus & Chemistry DFW Spike", "ep-gateway-dfw-alert"),
            ("Enable Engineering Dean RLS Role", "ep-eng-program-review"),
            ("Engineering Course Bottleneck & DFW Review", "ep-eng-program-review"),
            ("Slate CRM to Cloud Lakehouse Migration", "ep-slate-crm-onboarding"),
        )

        # Seed every demo ticket, stamping native custom_epic_id and warm-archive retention metadata.
        for subj, desc, prio, queue, raised_by, status, ttype, comment_txt, reply_txt in ticket_specs:
            # Upsert ticket non-destructively (PUT in place when overwrite_tickets is True).
            tid = client.ensure_ticket(
                subj,
                desc,
                # Supply SLA priority and owning Domain Steward queue.
                prio,
                queue,
                # Pass requester, workflow column, ticket type, and dual-mode overwrite flag.
                raised_by,
                status,
                # Preserve existing ticket IDs across re-seeds via overwrite_existing flag.
                ttype,
                overwrite_existing=overwrite_tickets,
            )
            patch_fields: dict[str, str] = {}
            # Bind native custom_epic_id whenever a seeded ticket matches a starter Epic.
            for marker, eid in _STARTER_EPIC_BY_SUBJECT_KEY:
                if marker in subj:
                    patch_fields["custom_epic_id"] = eid
                    break
            # Stamp retention class and prior-term close/archive timestamps on Archived demo tickets.
            if status == "Archived":
                rcls = "statutory_permanent" if ttype == "External Institutional Survey" else "general_helpdesk_tickets"
                patch_fields.update(
                    {
                        # Record prior-term closed/archived timestamps for warm Ticket Archive realism.
                        "custom_retention_class": rcls,
                        "custom_closed_at": "2026-08-15 16:00:00",
                        "custom_archived_to_sql_at": "2026-08-23 02:00:00",
                    }
                )
            # Apply custom field updates in one PUT call when any bindings or retention stamps exist.
            if patch_fields:
                client.session.put(
                    # Send custom_epic_id and retention metadata to the live HD Ticket record.
                    f"{client.base_url}/api/resource/HD%20Ticket/{tid}",
                    json=patch_fields,
                    timeout=30,
                )
            # Track seeded ticket ID and assign IR Analyst steward cleanly.
            created_tickets.append(tid)
            client.ensure_ticket_assignment(tid, "ir_analyst@eduoss.local")
            # Attach optional seeded internal steward comment and outbound email reply.
            if comment_txt:
                client.ensure_ticket_comment(tid, comment_txt, commented_by="ir_analyst@eduoss.local")
            if reply_txt:
                client.ensure_ticket_reply(tid, subj, reply_txt, sender="ir_analyst@eduoss.local")

    # Emit final provisioning summary counts for bootstrap logs.
    print(
        f"Seeded Frappe Helpdesk: {len(teams)} teams, {len(seeded_users)} persona users, {len(created_tickets)} tickets ({created_tickets}), "
        f"{len(kb_bundle.categories)} KB categories, {len(kb_ids)} KB articles, 4-Tier SLA, 5 Ticket Types, "
        f"{len(kb_bundle.saved_replies)} Saved Replies, and Kanban Board."
    )


if __name__ == "__main__":
    main()
