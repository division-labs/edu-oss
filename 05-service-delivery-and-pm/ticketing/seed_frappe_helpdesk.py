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

from frappe_client import SharedFrappeClient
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
    """Resolve browser-facing public URLs, falling back to internal/local URLs in dev."""
    frappe_base = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
    superset_base = os.getenv("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
    dagster_base = os.getenv("DAGSTER_URL", "http://127.0.0.1:3000").rstrip("/")
    om_base = os.getenv("OPENMETADATA_HOST", "http://127.0.0.1:8585").rstrip("/")
    cookbook_base = os.getenv("COOKBOOK_URL", "http://127.0.0.1:3080").rstrip("/")
    eduai_base = f"http://127.0.0.1:{os.getenv('IR_AI_PORT', '8502')}".rstrip("/")
    return {
        "frappe": os.getenv("FRAPPE_PUBLIC_URL", frappe_base).rstrip("/"),
        "superset": os.getenv("SUPERSET_PUBLIC_URL", superset_base).rstrip("/"),
        "dagster": os.getenv("DAGSTER_PUBLIC_URL", dagster_base).rstrip("/"),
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
        super().__init__(base_url, username, password, timeout=30)

    def ensure_team(self, team_name: str, members: list[str] | None = None) -> None:
        users = [{"user": u} for u in (members or ["Administrator"])]
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Team",
            params={"filters": f'[["team_name","=","{team_name}"]]'},
            timeout=15,
        )
        r.raise_for_status()
        existing = r.json().get("data", [])
        if existing:
            self.session.put(
                f"{self.base_url}/api/resource/HD Team/{existing[0]['name']}",
                json={"team_name": team_name, "users": users},
                timeout=15,
            ).raise_for_status()
            return
        self.session.post(
            f"{self.base_url}/api/resource/HD Team",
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
        payload = {
            "subject": subject,
            "description": description,
            "priority": priority,
            "agent_group": agent_group,
            "raised_by": raised_by,
            "status": status,
            "ticket_type": ticket_type,
        }
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Ticket",
            params={
                "filters": f'[["subject","=","{subject}"]]',
                "fields": '["name","description","raised_by"]',
            },
            timeout=15,
        )
        r.raise_for_status()
        existing = r.json().get("data", [])
        if existing:
            tname = str(existing[0]["name"])
            if existing[0].get("description") == description and existing[0].get("raised_by") == raised_by:
                self.session.put(
                    f"{self.base_url}/api/resource/HD Ticket/{tname}",
                    json={
                        "priority": priority,
                        "agent_group": agent_group,
                        "status": status,
                        "ticket_type": ticket_type,
                    },
                    timeout=15,
                ).raise_for_status()
                return tname
            self.session.delete(f"{self.base_url}/api/resource/HD Ticket/{tname}", timeout=15).raise_for_status()
        res = self.session.post(
            f"{self.base_url}/api/resource/HD Ticket",
            json=payload,
            timeout=15,
        )
        res.raise_for_status()
        tname = str(res.json()["data"]["name"])
        if status != "Open":
            self.session.put(
                f"{self.base_url}/api/resource/HD Ticket/{tname}",
                json={"status": status},
                timeout=15,
            ).raise_for_status()
        return tname

    def ensure_ticket_assignment(self, ticket_id: str, assignee: str = "ir_analyst@eduoss.local") -> None:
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
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Ticket Comment",
            params={
                "filters": f'[["reference_ticket","=","{ticket_id}"]]',
                "fields": '["name","content"]',
            },
            timeout=15,
        )
        if r.ok and any(content[:40] in str(c.get("content", "")) for c in r.json().get("data", [])):
            return
        self.session.post(
            f"{self.base_url}/api/resource/HD Ticket Comment",
            json={
                "reference_ticket": ticket_id,
                "commented_by": commented_by,
                "is_pinned": is_pinned,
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
        r = self.session.get(
            f"{self.base_url}/api/resource/Communication",
            params={
                "filters": f'[["reference_doctype","=","HD Ticket"],["reference_name","=","{ticket_id}"]]',
                "fields": '["name","content"]',
            },
            timeout=15,
        )
        if r.ok and any(content[:40] in str(c.get("content", "")) for c in r.json().get("data", [])):
            return
        self.session.post(
            f"{self.base_url}/api/resource/Communication",
            json={
                "communication_type": "Communication",
                "communication_medium": "Email",
                "subject": f"Re: {subject}",
                "content": content,
                "sent_or_received": sent_or_received,
                "sender": sender,
                "reference_doctype": "HD Ticket",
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
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Article Category",
            params={"filters": json.dumps([["category_name", "=", category_name]])},
            timeout=15,
        )
        r.raise_for_status()
        existing = r.json().get("data", [])
        payload: dict[str, Any] = {"category_name": category_name, "is_group": is_group}
        if parent_article_category:
            payload["parent_article_category"] = parent_article_category
        if existing:
            cat_id = str(existing[0]["name"])
            self.session.put(
                f"{self.base_url}/api/resource/HD Article Category/{cat_id}",
                json=payload,
                timeout=15,
            ).raise_for_status()
            return cat_id
        res = self.session.post(
            f"{self.base_url}/api/resource/HD Article Category",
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
        html_content = render_tiptap_html(markdown_text, placeholders=placeholders)
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Article",
            params={"filters": json.dumps([["title", "=", title]])},
            timeout=15,
        )
        r.raise_for_status()
        existing = r.json().get("data", [])
        payload = {
            "content": html_content,
            "category": category,
            "status": "Published",
            "visibility": visibility,
        }
        if existing:
            art_name = str(existing[0]["name"])
            if overwrite_existing:
                put_resp = self.session.put(
                    f"{self.base_url}/api/resource/HD Article/{art_name}",
                    json=payload,
                    timeout=15,
                )
                if put_resp.status_code == 417:
                    # Frappe v16 forbids moving the last article out of a non-General category;
                    # deleting the obsolete category moves its final article to General automatically.
                    cur_art = self.session.get(f"{self.base_url}/api/resource/HD Article/{art_name}", timeout=15)
                    old_cat = str((cur_art.json().get("data") or {}).get("category") or "") if cur_art.ok else ""
                    if old_cat and old_cat != category:
                        self.session.delete(f"{self.base_url}/api/resource/HD Article Category/{old_cat}", timeout=15)
                        put_resp = self.session.put(
                            f"{self.base_url}/api/resource/HD Article/{art_name}",
                            json=payload,
                            timeout=15,
                        )
                put_resp.raise_for_status()
            return art_name
        res = self.session.post(
            f"{self.base_url}/api/resource/HD Article",
            json={"title": title, **payload},
            timeout=15,
        )
        res.raise_for_status()
        return str(res.json()["data"]["name"])

    def rebuild_kb_search_index(self) -> None:
        """Build RediSearch KB index and pre-warm both Gunicorn workers for instant Customer Portal deflection."""
        try:
            idx_resp = self.session.post(f"{self.base_url}/api/method/helpdesk.search.build_index", timeout=30)
            if not idx_resp.ok:
                print(f"Warning: helpdesk.search.build_index returned {idx_resp.status_code}: {idx_resp.text[:200]}")
            else:
                for query in ("ferpa", "request"):
                    self.session.post(
                        f"{self.base_url}/api/method/helpdesk.api.article.search",
                        json={"query": query},
                        timeout=30,
                    )
        except requests.RequestException as exc:
            print(f"Warning: helpdesk.search.build_index skipped: {exc}")

    def cleanup_upstream_defaults(
        self,
        *,
        keep_categories: set[str] | None = None,
    ) -> None:
        """Remove upstream Frappe boilerplate and legacy Cookbook-duplicated KB items (#298)."""
        for subject in ("Welcome to Helpdesk",):
            r = self.session.get(
                f"{self.base_url}/api/resource/HD Ticket",
                params={"filters": f'[["subject","=","{subject}"]]'},
                timeout=15,
            )
            if r.ok:
                for row in r.json().get("data", []):
                    self.session.delete(f"{self.base_url}/api/resource/HD Ticket/{row['name']}", timeout=15)

        comm_resp = self.session.get(
            f"{self.base_url}/api/resource/Communication",
            params={"filters": '[["subject","like","%Welcome to Helpdesk%"]]', "fields": '["name"]'},
            timeout=15,
        )
        if comm_resp.ok:
            for row in comm_resp.json().get("data", []):
                self.session.delete(f"{self.base_url}/api/resource/Communication/{row['name']}", timeout=15)

        # Frappe Helpdesk v16 reserves "General" permanently and blocks deleting its last article.
        # Archive any undeletable "Introduction" boilerplate as Private so it stays out of portals.
        for art_title in RETIRED_KB_ARTICLE_TITLES:
            r = self.session.get(
                f"{self.base_url}/api/resource/HD Article",
                params={"filters": json.dumps([["title", "=", art_title]]), "fields": '["name","category"]'},
                timeout=15,
            )
            if r.ok:
                for row in r.json().get("data", []):
                    art_id = str(row["name"])
                    del_resp = self.session.delete(f"{self.base_url}/api/resource/HD Article/{art_id}", timeout=15)
                    if not del_resp.ok:
                        self.session.put(
                            f"{self.base_url}/api/resource/HD Article/{art_id}",
                            json={"status": "Archived", "visibility": "Private"},
                            timeout=15,
                        )

        for reply_title in RETIRED_SAVED_REPLY_TITLES:
            r = self.session.get(
                f"{self.base_url}/api/resource/HD Saved Reply",
                params={"filters": json.dumps([["name", "=", reply_title]])},
                timeout=15,
            )
            if r.ok:
                for row in r.json().get("data", []):
                    self.session.delete(
                        f"{self.base_url}/api/resource/HD Saved Reply/{url_quote(str(row['name']), safe='')}",
                        timeout=15,
                    )

        for team_name in ("Billing", "Product Experts"):
            r = self.session.get(
                f"{self.base_url}/api/resource/HD Team",
                params={"filters": f'[["team_name","=","{team_name}"]]'},
                timeout=15,
            )
            if r.ok:
                for row in r.json().get("data", []):
                    self.session.delete(f"{self.base_url}/api/resource/HD Team/{row['name']}", timeout=15)

        for ttype in ("Question", "Bug", "Incident"):
            r = self.session.get(
                f"{self.base_url}/api/resource/HD Ticket Type",
                params={"filters": f'[["name","=","{ttype}"]]'},
                timeout=15,
            )
            if r.ok and r.json().get("data"):
                self.session.delete(f"{self.base_url}/api/resource/HD Ticket Type/{ttype}", timeout=15)

        unspec = self.session.get(
            f"{self.base_url}/api/resource/HD Ticket Type/Unspecified",
            timeout=15,
        )
        if unspec.ok and not unspec.json().get("data", {}).get("disabled"):
            self.session.put(
                f"{self.base_url}/api/resource/HD Ticket Type/Unspecified",
                json={"disabled": 1},
                timeout=15,
            )

        protected_cats = keep_categories if keep_categories is not None else {"General"}
        for cat_row in self.session.get(
            f"{self.base_url}/api/resource/HD Article Category",
            params={"fields": '["name","category_name"]', "limit_page_length": 50},
            timeout=15,
        ).json().get("data", []):
            if str(cat_row.get("category_name") or "") not in protected_cats:
                arts = self.session.get(
                    f"{self.base_url}/api/resource/HD Article",
                    params={"filters": json.dumps([["category", "=", cat_row["name"]]])},
                    timeout=15,
                )
                if arts.ok and not arts.json().get("data"):
                    self.session.delete(
                        f"{self.base_url}/api/resource/HD Article Category/{cat_row['name']}",
                        timeout=15,
                    )

    def configure_sla_and_types(self) -> None:
        """Align Standard SLA, 5 concise IR workflow statuses, and 5 Ticket Types."""
        status_specs = [
            {"label_agent": "Open", "order": 1, "category": "Open", "color": "Gray", "different_view": 0, "enabled": 1},
            {"label_agent": "In Progress", "order": 2, "category": "Open", "color": "Gray", "different_view": 0, "enabled": 1},
            {
                "label_agent": "On Hold",
                "order": 3,
                "category": "Paused",
                "color": "Gray",
                "different_view": 1,
                "label_customer": "Awaiting Response",
                "enabled": 1,
            },
            {"label_agent": "QA", "order": 4, "category": "Resolved", "color": "Gray", "different_view": 0, "enabled": 1},
            {"label_agent": "Closed", "order": 5, "category": "Resolved", "color": "Gray", "different_view": 0, "enabled": 1},
            # Warm 7-day sweep destination; intentionally excluded from EduOSS Kanban's 5 columns.
            {"label_agent": "Archived", "order": 6, "category": "Resolved", "color": "Gray", "different_view": 0, "enabled": 1},
        ]
        for st in status_specs:
            sname = str(st["label_agent"])
            r = self.session.get(
                f"{self.base_url}/api/resource/HD Ticket Status",
                params={"filters": f'[["name","=","{sname}"]]', "fields": '["name","color","order"]'},
                timeout=15,
            )
            r.raise_for_status()
            existing_rows = r.json().get("data", [])
            if existing_rows:
                if sname == "Closed":
                    cur = existing_rows[0]
                    if cur.get("color") == st["color"] and cur.get("order") == st["order"]:
                        continue
                    update_payload = {"color": st["color"], "order": st["order"]}
                else:
                    update_payload = st
                self.session.put(
                    f"{self.base_url}/api/resource/HD Ticket Status/{sname}",
                    json=update_payload,
                    timeout=15,
                ).raise_for_status()
            else:
                self.session.post(f"{self.base_url}/api/resource/HD Ticket Status", json=st, timeout=15).raise_for_status()

        for old_status, target_status in (("Replied", "On Hold"), ("Resolved", "QA")):
            tr = self.session.get(
                f"{self.base_url}/api/resource/HD Ticket",
                params={"filters": f'[["status","=","{old_status}"]]', "fields": '["name"]', "limit_page_length": 200},
                timeout=15,
            )
            if tr.ok:
                for row in tr.json().get("data", []):
                    self.session.put(
                        f"{self.base_url}/api/resource/HD Ticket/{row['name']}",
                        json={"status": target_status},
                        timeout=15,
                    )
            sr = self.session.get(
                f"{self.base_url}/api/resource/HD Ticket Status",
                params={"filters": f'[["name","=","{old_status}"]]'},
                timeout=15,
            )
            if sr.ok and sr.json().get("data"):
                self.session.put(
                    f"{self.base_url}/api/resource/HD Ticket Status/{old_status}",
                    json={"enabled": 0},
                    timeout=15,
                )

        self.session.put(
            f"{self.base_url}/api/resource/HD Service Level Agreement/Standard",
            json={
                "priorities": [
                    {"priority": "Urgent", "response_time": 3600, "resolution_time": 14400, "default_priority": 0},
                    {"priority": "High", "response_time": 14400, "resolution_time": 172800, "default_priority": 0},
                    {"priority": "Medium", "response_time": 86400, "resolution_time": 604800, "default_priority": 1},
                    {"priority": "Low", "response_time": 259200, "resolution_time": 1209600, "default_priority": 0},
                ],
                "support_and_resolution": [
                    {"workday": d, "start_time": "08:00:00", "end_time": "17:00:00"}
                    for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
                ],
            },
            timeout=15,
        ).raise_for_status()

        ticket_types = [
            "Ad-Hoc Data Request",
            "Dashboard Access or Bug",
            "External Institutional Survey",
            "Campus Human-Subjects Survey",
            "Strategic Project Proposal",
        ]
        for ttype in ticket_types:
            r = self.session.get(
                f"{self.base_url}/api/resource/HD Ticket Type",
                params={"filters": f'[["name","=","{ttype}"]]'},
                timeout=15,
            )
            r.raise_for_status()
            if not r.json().get("data"):
                self.session.post(
                    f"{self.base_url}/api/resource/HD Ticket Type",
                    json={"name": ttype},
                    timeout=15,
                ).raise_for_status()

        self.session.put(
            f"{self.base_url}/api/resource/HD Settings/HD Settings",
            json={
                "default_priority": "Medium",
                "default_ticket_type": "Ad-Hoc Data Request",
                "default_ticket_status": "Open",
                "ticket_reopen_status": "Open",
            },
            timeout=15,
        ).raise_for_status()

    def ensure_survey_custom_fields(self) -> None:
        """Seed all 5 intake-schema Custom Fields, HD Ticket defaults, Default template & New Ticket UX script."""
        cond_adhoc = "eval:doc.ticket_type=='Ad-Hoc Data Request'"
        cond_bug = "eval:doc.ticket_type=='Dashboard Access or Bug'"
        cond_ext_srv = "eval:doc.ticket_type=='External Institutional Survey'"
        cond_campus_srv = "eval:doc.ticket_type=='Campus Human-Subjects Survey'"
        cond_proj = "eval:doc.ticket_type=='Strategic Project Proposal'"

        specs: list[tuple[str, str, str, str, str, str, str]] = [
            # 1. Ad-Hoc Data Request
            (
                "HD Ticket-custom_target_audience",
                "custom_target_audience",
                "Target Audience",
                "Select",
                "ticket_type",
                cond_adhoc,
                "Internal Department\nDean / Provost\nBoard / Executive\nExternal Public",
            ),
            (
                "HD Ticket-custom_external_public_release",
                "custom_external_public_release",
                "External Public Release (FERPA n < 10)",
                "Check",
                "custom_target_audience",
                cond_adhoc,
                "",
            ),
            (
                "HD Ticket-custom_hard_deadline",
                "custom_hard_deadline",
                "Requested Deadline",
                "Date",
                "custom_external_public_release",
                cond_adhoc,
                "",
            ),
            # 2. Dashboard Access or Bug
            (
                "HD Ticket-custom_dashboard_or_app",
                "custom_dashboard_or_app",
                "Dashboard or App Area",
                "Data",
                "custom_hard_deadline",
                cond_bug,
                "",
            ),
            (
                "HD Ticket-custom_requested_role",
                "custom_requested_role",
                "Requested Access Role",
                "Select",
                "custom_dashboard_or_app",
                cond_bug,
                "Provost\nDean (ENG)\nIR Analyst\nAdmin",
            ),
            # 3. External Institutional Survey
            (
                "HD Ticket-custom_external_survey_instrument",
                "custom_external_survey_instrument",
                "Statutory / External Survey",
                "Select",
                "custom_requested_role",
                cond_ext_srv,
                "IPEDS_EF\nIPEDS_GR\nCommon_Data_Set\nUS_News\nAccreditation_HLC_SACSCOC",
            ),
            (
                "HD Ticket-custom_snapshot_version",
                "custom_snapshot_version",
                "Target Census Snapshot Version",
                "Data",
                "custom_external_survey_instrument",
                cond_ext_srv,
                "",
            ),
            # 4. Campus Human-Subjects Survey
            (
                "HD Ticket-custom_instrument_code",
                "custom_instrument_code",
                "Survey Instrument Code",
                "Data",
                "custom_snapshot_version",
                cond_campus_srv,
                "",
            ),
            (
                "HD Ticket-custom_irb_approval_number",
                "custom_irb_approval_number",
                "IRB Approval Number",
                "Data",
                "custom_instrument_code",
                cond_campus_srv,
                "",
            ),
            (
                "HD Ticket-custom_proposed_start_date",
                "custom_proposed_start_date",
                "Proposed Start Date",
                "Date",
                "custom_irb_approval_number",
                cond_campus_srv,
                "",
            ),
            (
                "HD Ticket-custom_proposed_end_date",
                "custom_proposed_end_date",
                "Proposed End Date",
                "Date",
                "custom_proposed_start_date",
                cond_campus_srv,
                "",
            ),
            # 5. Strategic Project Proposal
            (
                "HD Ticket-custom_executive_sponsor",
                "custom_executive_sponsor",
                "Executive Sponsor",
                "Data",
                "custom_proposed_end_date",
                cond_proj,
                "",
            ),
            (
                "HD Ticket-custom_proposed_source_system",
                "custom_proposed_source_system",
                "Proposed Source System / Scope",
                "Data",
                "custom_executive_sponsor",
                cond_proj,
                "",
            ),
            (
                "HD Ticket-custom_hecvat_review_initiated",
                "custom_hecvat_review_initiated",
                "HECVAT 4 / GLBA Review Initiated",
                "Check",
                "custom_proposed_source_system",
                cond_proj,
                "",
            ),
            # 6. /projects/ Epics, Gantt Timeline & Opt-In Work Sizing Fields (#301)
            (
                "HD Ticket-custom_epic_id",
                "custom_epic_id",
                "Linked Project Epic ID",
                "Data",
                "custom_hecvat_review_initiated",
                "",
                "",
            ),
            (
                "HD Ticket-custom_start_date",
                "custom_start_date",
                "Planned Start Date",
                "Date",
                "custom_epic_id",
                "",
                "",
            ),
            (
                "HD Ticket-custom_due_date",
                "custom_due_date",
                "Planned Due Date",
                "Date",
                "custom_start_date",
                "",
                "",
            ),
            (
                "HD Ticket-custom_effort_band",
                "custom_effort_band",
                "Effort Band (Opt-In)",
                "Select",
                "custom_due_date",
                "",
                "\nXS\nS\nM\nL",
            ),
            (
                "HD Ticket-custom_work_category",
                "custom_work_category",
                "Work Category",
                "Select",
                "custom_effort_band",
                "",
                "\n" + "\n".join(WORK_CATEGORY_LABELS.keys()),
            ),
            # Tier 1-3 Retention, Warm Archive & Legal Hold fields
            ("HD Ticket-custom_closed_at", "custom_closed_at", "Closed At (UTC)", "Datetime", "custom_work_category", "", ""),
            ("HD Ticket-custom_term_code", "custom_term_code", "Academic Term Code", "Data", "custom_closed_at", "", ""),
            (
                "HD Ticket-custom_retention_class",
                "custom_retention_class",
                "Retention Class",
                "Select",
                "custom_term_code",
                "",
                "\ngeneral_helpdesk_tickets\nsurvey_frames_and_irb_records\nfinancial_aid_title_iv_grants\nfinancial_aid_direct_loans\nferpa_disclosures_and_foia\nstatutory_permanent",
            ),
            ("HD Ticket-custom_retain_until_fy", "custom_retain_until_fy", "Retain Until FY", "Data", "custom_retention_class", "", ""),
            ("HD Ticket-custom_legal_hold", "custom_legal_hold", "Legal / Audit Hold", "Check", "custom_retain_until_fy", "", ""),
            ("HD Ticket-custom_archived_to_sql_at", "custom_archived_to_sql_at", "Archived To SQL At (UTC)", "Datetime", "custom_legal_hold", "", ""),
        ]
        for cf_name, fieldname, label, fieldtype, insert_after, cond, options in specs:
            payload: dict[str, Any] = {
                "name": cf_name,
                "dt": "HD Ticket",
                "fieldname": fieldname,
                "label": label,
                "fieldtype": fieldtype,
                "insert_after": insert_after,
                "depends_on": cond,
            }
            if options:
                payload["options"] = options
            self.upsert_resource("Custom Field", cf_name, payload)

        for field_name, default_val in (
            ("status", "Open"),
            ("priority", "Medium"),
            ("ticket_type", "Ad-Hoc Data Request"),
        ):
            ps_name = f"HD Ticket-{field_name}-default"
            self.upsert_resource(
                "Property Setter",
                ps_name,
                {
                    "doctype_or_field": "DocField",
                    "doc_type": "HD Ticket",
                    "field_name": field_name,
                    "property": "default",
                    "property_type": "Text",
                    "value": default_val,
                },
            )

        template_payload = {
            "name": "Default",
            "template_name": "Default",
            "about": "Select a Ticket Type, enter a short Subject, and provide a detailed explanation (required to create a ticket).",
            "fields": [
                {
                    "fieldname": "ticket_type",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "Ad-Hoc Data Request",
                },
                {
                    "fieldname": "priority",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "Medium",
                },
                {
                    "fieldname": "agent_group",
                    "visible_to": "Agents",
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "Assign Domain Steward team",
                },
                {
                    "fieldname": "custom_target_audience",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                },
                {
                    "fieldname": "custom_external_public_release",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                },
                {
                    "fieldname": "custom_hard_deadline",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                },
                {
                    "fieldname": "custom_dashboard_or_app",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "e.g., Superset Exec Command Center / EduAI / Cookbook",
                },
                {
                    "fieldname": "custom_requested_role",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                },
                {
                    "fieldname": "custom_external_survey_instrument",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                },
                {
                    "fieldname": "custom_snapshot_version",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "e.g., 1",
                },
                {
                    "fieldname": "custom_instrument_code",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "e.g., NSSE-2026 or CAMPUS-BELONGING",
                },
                {
                    "fieldname": "custom_irb_approval_number",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "e.g., IRB-2026-0142",
                },
                {
                    "fieldname": "custom_proposed_start_date",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                },
                {
                    "fieldname": "custom_proposed_end_date",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                },
                {
                    "fieldname": "custom_executive_sponsor",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "e.g., Provost / VP Enrollment",
                },
                {
                    "fieldname": "custom_proposed_source_system",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                    "placeholder": "e.g., Technolutions Slate CRM",
                },
                {
                    "fieldname": "custom_hecvat_review_initiated",
                    "visible_to": "Everyone",
                    "editable_after_creation": 1,
                    "required": 0,
                },
            ],
        }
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
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Saved Reply",
            params={"filters": json.dumps([["name", "=", title]])},
            timeout=15,
        )
        r.raise_for_status()
        payload: dict[str, Any] = {"title": title, "message": message, "scope": scope}
        if scope == "Team" and teams:
            payload["teams"] = [{"team": team_name} for team_name in teams]
        if r.json().get("data"):
            if overwrite_existing:
                self.session.put(
                    f"{self.base_url}/api/resource/HD Saved Reply/{url_quote(title, safe='')}",
                    json=payload,
                    timeout=15,
                ).raise_for_status()
            return
        self.session.post(
            f"{self.base_url}/api/resource/HD Saved Reply",
            json=payload,
            timeout=15,
        ).raise_for_status()

    def ensure_pm_dashboard(self) -> None:
        """Create Number Cards and Dashboard Charts for /app/hd-ticket/view/dashboard."""
        cards = [
            {
                "name": "Open IR Work Items",
                "label": "Open IR Work Items",
                "document_type": "HD Ticket",
                "function": "Count",
                "filters_json": '[["HD Ticket","status","in",["Open","In Progress","QA"],false]]',
                "is_public": 0,
                "show_percentage_stats": 1,
                "stats_time_interval": "Daily",
            },
            {
                "name": "P1 & P2 Urgent Items",
                "label": "P1 & P2 Urgent Items",
                "document_type": "HD Ticket",
                "function": "Count",
                "filters_json": '[["HD Ticket","priority","in",["Urgent","High"],false]]',
                "is_public": 0,
                "show_percentage_stats": 1,
                "stats_time_interval": "Daily",
            },
            {
                "name": "Resolved IR Items",
                "label": "Resolved IR Items",
                "document_type": "HD Ticket",
                "function": "Count",
                "filters_json": '[["HD Ticket","status","=","Closed",false]]',
                "is_public": 0,
                "show_percentage_stats": 1,
                "stats_time_interval": "Daily",
            },
        ]
        for card in cards:
            card["currency"] = ""
            self.upsert_resource("Number Card", str(card["name"]), card)

        charts = [
            ("Workload by Domain Steward Team", "agent_group", "Bar", "#0072B2"),
            ("Work Mix by Intake Type", "ticket_type", "Bar", "#009E73"),
            ("Ticket Status Pipeline", "status", "Bar", "#E69F00"),
            ("Priority Distribution", "priority", "Pie", "#D55E00"),
        ]
        for cname, group_field, ctype, color in charts:
            chart_payload = {
                "chart_name": cname,
                "chart_type": "Group By",
                "document_type": "HD Ticket",
                "group_by_type": "Count",
                "group_by_based_on": group_field,
                "type": ctype,
                "color": color,
                "currency": "",
                "filters_json": "[]",
                "is_public": 0,
                "roles": [{"role": "Agent"}, {"role": "Agent Manager"}, {"role": "System Manager"}],
                "timeseries": 0,
            }
            self.upsert_resource("Dashboard Chart", cname, chart_payload)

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
        portal_shortcut_url = (
            f"{FRAPPE_PUBLIC_ORIGIN}/"
            if FRAPPE_PUBLIC_ORIGIN.endswith("localhost") or not FRAPPE_PUBLIC_ORIGIN.startswith("https://helpdesk.")
            else FRAPPE_PUBLIC_ORIGIN.replace("https://helpdesk.", "https://", 1) + "/"
        )
        om_shortcut_url = (
            f"{FRAPPE_PUBLIC_ORIGIN}/sso/openmetadata"
            if OPENMETADATA_PUBLIC_URL.rstrip("/").endswith("/governance")
            else f"{OPENMETADATA_PUBLIC_URL}/"
        )
        ws_payload = {
            "name": ws_name,
            "title": ws_name,
            "label": ws_name,
            "module": "Helpdesk",
            "type": "Workspace",
            "public": 1,
            "sequence_id": 2.0,
            "roles": [{"role": "Agent"}, {"role": "Agent Manager"}, {"role": "System Manager"}],
            "icon": "es-line-dashboard",
            "content": ws_content,
            "shortcuts": [
                {"label": "Platform Portal", "type": "URL", "url": portal_shortcut_url},
                {"label": "Superset Analytics", "type": "URL", "url": f"{SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/"},
                {"label": "EduAI Query Assistant", "type": "URL", "url": f"{EDUAI_PUBLIC_URL}/"},
                {"label": "Dagster Orchestration", "type": "URL", "url": f"{DAGSTER_PUBLIC_URL}/"},
                {"label": "EduOSS Kanban", "type": "URL", "url": f"{FRAPPE_PUBLIC_ORIGIN}/kanban/"},
                {"label": "OpenMetadata Governance", "type": "URL", "url": om_shortcut_url},
                {"label": "Zensical Data Cookbook", "type": "URL", "url": f"{COOKBOOK_PUBLIC_URL}/"},
                {
                    "label": "Ticket Archive",
                    "type": "DocType",
                    "link_to": "HD Ticket",
                    "doc_view": "List",
                    "stats_filter": '{"status":"Archived"}',
                },
            ],
            "number_cards": [
                {"number_card_name": "Open IR Work Items", "label": "Open IR Work Items"},
                {"number_card_name": "P1 & P2 Urgent Items", "label": "P1 & P2 Urgent Items"},
                {"number_card_name": "Resolved IR Items", "label": "Resolved IR Items"},
            ],
            "charts": [
                {"chart_name": "Workload by Domain Steward Team", "label": "Workload by Domain Steward Team"},
                {"chart_name": "Work Mix by Intake Type", "label": "Work Mix by Intake Type"},
                {"chart_name": "Ticket Status Pipeline", "label": "Ticket Status Pipeline"},
                {"chart_name": "Priority Distribution", "label": "Priority Distribution"},
            ],
        }
        self.upsert_resource("Workspace", ws_name, ws_payload)

        dash_name = "EduOSS PM Dashboard"
        dash_payload = {
            "dashboard_name": dash_name,
            "module": "Helpdesk",
            "is_default": 1,
            "is_standard": 0,
            "cards": [
                {"card": "Open IR Work Items"},
                {"card": "P1 & P2 Urgent Items"},
                {"card": "Resolved IR Items"},
            ],
            "charts": [
                {"chart": "Workload by Domain Steward Team", "width": "Half"},
                {"chart": "Work Mix by Intake Type", "width": "Half"},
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
        ss_resp = self.session.get(
            f"{self.base_url}/api/resource/System Settings/System Settings",
            timeout=15,
        )
        ss_resp.raise_for_status()
        already_complete = bool(ss_resp.json().get("data", {}).get("setup_complete"))
        if not already_complete:
            ia = self.session.get(
                f"{self.base_url}/api/resource/Installed Applications/Installed Applications",
                timeout=15,
            )
            if ia.ok:
                apps = ia.json().get("data", {}).get("installed_applications", [])
                for row in apps:
                    row["is_setup_complete"] = 0
                self.session.put(
                    f"{self.base_url}/api/resource/Installed Applications/Installed Applications",
                    json={"installed_applications": apps},
                    timeout=15,
                ).raise_for_status()
            self.session.post(
                f"{self.base_url}/api/method/frappe.desk.page.setup_wizard.setup_wizard.setup_complete",
                json={
                    "args": json.dumps(
                        {
                            "language": "English",
                            "country": "United States",
                            "timezone": "America/New_York",
                            "currency": "USD",
                        }
                    )
                },
                timeout=30,
            ).raise_for_status()
        self.session.put(
            f"{self.base_url}/api/resource/System Settings/System Settings",
            json={
                "setup_complete": 1,
                "language": "en",
                "country": "United States",
                "time_zone": "America/New_York",
                "enable_onboarding": 0,
            },
            timeout=15,
        ).raise_for_status()
        ia = self.session.get(
            f"{self.base_url}/api/resource/Installed Applications/Installed Applications",
            timeout=15,
        )
        if ia.ok:
            apps = ia.json().get("data", {}).get("installed_applications", [])
            for row in apps:
                row["is_setup_complete"] = 1
            self.session.put(
                f"{self.base_url}/api/resource/Installed Applications/Installed Applications",
                json={"installed_applications": apps},
                timeout=15,
            ).raise_for_status()
        self.session.put(
            f"{self.base_url}/api/resource/User/Administrator",
            json={"desk_theme": "Light"},
            timeout=15,
        ).raise_for_status()
        if not is_production_env():
            self.session.put(
                f"{self.base_url}/api/resource/System Settings/System Settings",
                json={"enable_password_policy": 0},
                timeout=15,
            ).raise_for_status()

    def ensure_persona_users(self) -> list[str]:
        r"""Provision campus persona accounts with role-scoped Helpdesk vs. Agent permissions."""
        personas = [
            {
                "email": "ir_analyst@eduoss.local",
                "first_name": "IR",
                "last_name": "Analyst",
                "user_type": "System User",
                "new_password": os.getenv("FRAPPE_DEMO_PASSWORD", "analyst"),
                "roles": [{"role": "Agent"}, {"role": "Agent Manager"}, {"role": "Workspace Manager"}],
            },
            {
                "email": "admin@eduoss.local",
                "first_name": "Platform",
                "last_name": "Admin",
                "user_type": "System User",
                "new_password": get_secret("FRAPPE_PASSWORD", "admin"),
                "roles": [{"role": "Agent"}, {"role": "Agent Manager"}, {"role": "System Manager"}, {"role": "Workspace Manager"}],
            },
            {
                "email": "provost_user@eduoss.local",
                "first_name": "Provost",
                "last_name": "Office",
                "user_type": "Website User",
                "new_password": os.getenv("FRAPPE_PROVOST_PASSWORD", "provost"),
                "roles": [{"role": "HD Customer"}],
            },
            {
                "email": "dean_eng_user@eduoss.local",
                "first_name": "Dean",
                "last_name": "Engineering",
                "user_type": "Website User",
                "new_password": os.getenv("FRAPPE_DEAN_PASSWORD", "deaneng"),
                "roles": [{"role": "HD Customer"}],
            },
        ]
        seeded: list[str] = []
        for user in personas:
            email = str(user["email"])
            payload: dict[str, Any] = {
                "email": email,
                "first_name": user["first_name"],
                "last_name": user["last_name"],
                "user_type": user["user_type"],
                "enabled": 1,
                "send_welcome_email": 0,
                "desk_theme": "Light",
                "new_password": user["new_password"],
                "roles": user["roles"],
            }
            self.upsert_resource("User", email, payload)
            seeded.append(email)
        self._ensure_helpdesk_polish()
        return seeded

    def _ensure_helpdesk_polish(self) -> None:
        """Mark Helpdesk onboarding complete and apply configurable EduOSS Help Center branding."""
        brand_name = os.getenv("EDUOSS_HELPDESK_BRAND_NAME", "EduOSS Helpdesk").strip() or "EduOSS Helpdesk"
        banner_title = os.getenv("EDUOSS_HELPDESK_BANNER_TITLE", "How can we help?").strip() or "How can we help?"
        banner_subtitle = (
            os.getenv(
                "EDUOSS_HELPDESK_BANNER_SUBTITLE",
                "Request guides, FERPA policies, and calendar windows.",
            ).strip()
            or "Request guides, FERPA policies, and calendar windows."
        )
        search_placeholder = (
            os.getenv(
                "EDUOSS_HELPDESK_SEARCH_PLACEHOLDER",
                "Search data requests, FERPA policy, or census windows...",
            ).strip()
            or "Search data requests, FERPA policy, or census windows..."
        )
        self.session.put(
            f"{self.base_url}/api/resource/HD Settings/HD Settings",
            json={
                "setup_complete": 1,
                "initial_helpdesk_name_setup_skipped": 1,
                "brand_name": brand_name,
                "banner_preset": "Soft Grain",
                "banner_title": banner_title,
                "banner_subtitle": banner_subtitle,
            },
            timeout=15,
        )
        # Override upstream SaaS search placeholder via native Frappe Translation (zero image fork).
        src_placeholder = "Search articles (e.g. billing, integration, or general)"
        tr_resp = self.session.get(
            f"{self.base_url}/api/resource/Translation",
            params={"filters": json.dumps([["language", "=", "en"], ["source_text", "=", src_placeholder]])},
            timeout=15,
        )
        if tr_resp.ok:
            existing_tr = tr_resp.json().get("data", [])
            tr_payload = {
                "language": "en",
                "source_text": src_placeholder,
                "translated_text": search_placeholder,
            }
            if existing_tr:
                self.session.put(
                    f"{self.base_url}/api/resource/Translation/{existing_tr[0]['name']}",
                    json=tr_payload,
                    timeout=15,
                )
            else:
                self.session.post(f"{self.base_url}/api/resource/Translation", json=tr_payload, timeout=15)
        step_keys = (
            "setup_email_account",
            "invite_agents",
            "setup_sla",
            "create_first_ticket",
            "assign_to_agent",
            "reply_on_ticket",
            "comment_on_ticket",
            "first_article",
            "add_invite_contact",
            "explore_customer_portal",
        )
        onb_json = json.dumps(
            {"helpdesk_onboarding_status": [{"name": k, "completed": True} for k in step_keys]}
        )
        uids = (
            ("Administrator",)
            if is_production_env()
            else (
                "Administrator",
                "admin@eduoss.local",
                "ir_analyst@eduoss.local",
                "provost_user@eduoss.local",
                "dean_eng_user@eduoss.local",
            )
        )
        for uid in uids:
            self.session.put(
                f"{self.base_url}/api/resource/User/{uid}",
                json={"onboarding_status": onb_json},
                timeout=10,
            )

    def ensure_kanban_board(self) -> None:
        for field_name in ("agent_group", "ticket_type"):
            ps_name = f"HD Ticket-{field_name}-in_list_view"
            ps_payload = {
                "doctype_or_field": "DocField",
                "doc_type": "HD Ticket",
                "field_name": field_name,
                "property": "in_list_view",
                "property_type": "Check",
                "value": "1",
            }
            self.upsert_resource("Property Setter", ps_name, ps_payload)

        board_name = "EduOSS Kanban"
        board_payload = {
            "kanban_board_name": board_name,
            "reference_doctype": "HD Ticket",
            "field_name": "status",
            "show_labels": 0,
            "fields": json.dumps(["priority", "agent_group", "ticket_type", "raised_by"]),
            "columns": [
                {"column_name": "Open", "indicator": "Gray"},
                {"column_name": "In Progress", "indicator": "Gray"},
                {"column_name": "On Hold", "indicator": "Gray"},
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
        p_med = KANBAN_STATUS_PILLS["medium"]
        p_low = KANBAN_STATUS_PILLS["low"]
        kanban_v2_css = (
            f".kn-board {{ gap: 8px !important; font-family: {FONT_SANS} !important; -webkit-font-smoothing: antialiased; }} "
            f".kn-board .kn-column {{ position: relative !important; flex: 1 1 0 !important; min-width: 175px !important; max-width: none !important; background: {BRAND_PALETTE['bg']} !important; border: 1px solid {BRAND_PALETTE['border']} !important; border-radius: 12px !important; }} "
            ".kn-board .kn-column-header { padding-left: 10px !important; padding-right: 4px !important; } "
            ".kn-board .kn-column-body { padding-left: 8px !important; padding-right: 8px !important; padding-bottom: 34px !important; scrollbar-width: none !important; } "
            ".kn-board .kn-column-body::-webkit-scrollbar { display: none !important; } "
            ".kn-board .kn-column[data-scroll-top=\"0\"][data-scroll-bottom=\"1\"] .kn-column-body { -webkit-mask-image: linear-gradient(to bottom, #000 0%, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px)); mask-image: linear-gradient(to bottom, #000 0%, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px)); } "
            ".kn-board .kn-column[data-scroll-top=\"1\"][data-scroll-bottom=\"0\"] .kn-column-body { -webkit-mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 100%); mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 100%); } "
            ".kn-board .kn-column[data-scroll-top=\"1\"][data-scroll-bottom=\"1\"] .kn-column-body { -webkit-mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px)); mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px)); } "
            ".eduoss-scroll-btn { position: absolute; left: 50%; bottom: 8px; transform: translateX(-50%); width: 26px; height: 26px; border-radius: 999px; border: 1px solid rgba(15, 23, 42, 0.12); background: rgba(255, 255, 255, 0.9); backdrop-filter: blur(8px); -webkit-backdrop-filter: blur(8px); color: #4b5563; box-shadow: 0 2px 8px rgba(15, 23, 42, 0.08); display: none; align-items: center; justify-content: center; cursor: pointer; z-index: 4; padding: 0; transition: background-color 140ms ease, transform 140ms ease, color 140ms ease; } "
            ".eduoss-scroll-btn:hover { background: #ffffff; color: #111827; transform: translateX(-50%) translateY(1px); } "
            ".kn-board .kn-column[data-scroll-bottom=\"1\"] .eduoss-scroll-btn { display: inline-flex; } "
            ".eduoss-top-btn.eduoss-top-btn--stage { position: absolute; left: 50%; top: 8px; transform: translateX(-50%); width: 26px; height: 26px; border-radius: 999px; border: 1px solid rgba(15, 23, 42, 0.12); background: rgba(255, 255, 255, 0.9); backdrop-filter: blur(8px); -webkit-backdrop-filter: blur(8px); color: #4b5563; box-shadow: 0 2px 8px rgba(15, 23, 42, 0.08); display: none; align-items: center; justify-content: center; cursor: pointer; z-index: 4; padding: 0; transition: background-color 140ms ease, transform 140ms ease, color 140ms ease; } "
            ".eduoss-top-btn.eduoss-top-btn--stage:hover { background: #ffffff; color: #111827; transform: translateX(-50%) translateY(-1px); } "
            ".kn-board .kn-column[data-scroll-top=\"1\"] .eduoss-top-btn.eduoss-top-btn--stage { display: inline-flex; } "
            f".kn-board .kn-card {{ padding: 10px !important; border-radius: 10px !important; border-color: {BRAND_PALETTE['border']} !important; transition: transform 0.14s ease, box-shadow 0.14s ease, border-color 0.14s ease !important; }} "
            ".kn-board .kn-card:hover { transform: translateY(-1px); border-color: rgba(15, 23, 42, 0.18) !important; box-shadow: 0 4px 10px rgba(15, 23, 42, 0.05) !important; } "
            ".kn-board .kn-card a[data-doctype=\"HD Ticket Priority\"] { display: inline-flex; align-items: center; padding: 1px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; line-height: 1.45; text-decoration: none !important; } "
            f".kn-board .kn-card a[data-doctype=\"HD Ticket Priority\"][data-value=\"Urgent\"] {{ background: {p_urg.bg}; border: 1px solid {p_urg.border}; color: {p_urg.fg} !important; }} "
            f".kn-board .kn-card a[data-doctype=\"HD Ticket Priority\"][data-value=\"High\"] {{ background: {p_high.bg}; border: 1px solid {p_high.border}; color: {p_high.fg} !important; }} "
            f".kn-board .kn-card a[data-doctype=\"HD Ticket Priority\"][data-value=\"Medium\"] {{ background: {p_med.bg}; border: 1px solid {p_med.border}; color: {p_med.fg} !important; }} "
            f".kn-board .kn-card a[data-doctype=\"HD Ticket Priority\"][data-value=\"Low\"] {{ background: {p_low.bg}; border: 1px solid {p_low.border}; color: {p_low.fg} !important; }}"
        )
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
        payload = {
            "name": "EduOSS Kanban Layout Fix",
            "dt": "HD Ticket",
            "view": "List",
            "enabled": 1,
            "script": list_script,
        }
        self.upsert_resource("Client Script", "EduOSS Kanban Layout Fix", payload)


def _fetch_superset_saved_query_urls() -> dict[str, str]:
    """Resolve live Superset SQL Lab Saved Query URLs by label (best-effort)."""
    try:
        sess = requests.Session()
        tok = login_superset(SUPERSET_URL, SUPERSET_USER, SUPERSET_PASSWORD, session=sess, timeout=5)
        if not tok:
            return {}
        r = sess.get(
            f"{SUPERSET_URL}/api/v1/saved_query/",
            headers={"Authorization": f"Bearer {tok}"},
            params={"q": "(page_size:50)"},
            timeout=5,
        )
        if not r.ok:
            return {}
        return {
            str(item["label"]): f"{SUPERSET_PUBLIC_ORIGIN}/sqllab/?savedQueryId={item['id']}"
            for item in r.json().get("result", [])
            if item.get("label") and item.get("id")
        }
    except requests.RequestException:
        return {}


def main() -> None:
    client = FrappeClient(FRAPPE_URL, FRAPPE_USER, FRAPPE_PASSWORD)
    client.ensure_system_settings_and_light_theme()
    is_prod = is_production_env()

    seeded_users = [] if is_prod else client.ensure_persona_users()
    team_members = ["Administrator"] if is_prod else ["Administrator", "ir_analyst@eduoss.local"]

    teams = [
        "ir-core-analytics",
        "ir-steward-registrar",
        "ir-steward-finaid",
        "ir-steward-curriculum",
    ]
    for t in teams:
        client.ensure_team(t, members=team_members)

    client.configure_sla_and_types()
    client.ensure_survey_custom_fields()
    client.ensure_kanban_board()
    client.ensure_pm_dashboard()

    blueprint_root = os.getenv("EDUOSS_BLUEPRINT_DIR", "").strip()
    kb_override_dir = (
        Path(blueprint_root) / "05-service-delivery-and-pm" / "ticketing" / "kb_templates"
        if blueprint_root
        else None
    )
    kb_bundle = load_kb_desk_bundle(
        REPO_ROOT / "05-service-delivery-and-pm" / "ticketing" / "kb_templates",
        override_dir=kb_override_dir,
    )
    # Respect dual-mode state ownership: preserve live Frappe UI edits under ui_managed default.
    state_mode = os.getenv("EDUOSS_STATE_MODE", "ui_managed").strip().lower()
    overwrite_kb = (state_mode == "gitops_locked") or (
        os.getenv("EDUOSS_FORCE_RESEED_KB", "").strip().lower() in {"1", "true", "yes"}
    )
    kb_placeholders = {
        "COOKBOOK_PUBLIC_URL": COOKBOOK_PUBLIC_URL,
        "SUPERSET_PUBLIC_URL": SUPERSET_PUBLIC_URL,
        "EDUAI_PUBLIC_URL": EDUAI_PUBLIC_URL,
        "FRAPPE_PUBLIC_ORIGIN": FRAPPE_PUBLIC_ORIGIN,
        "OPENMETADATA_PUBLIC_URL": OPENMETADATA_PUBLIC_URL,
        "PUBLIC_RECORDS_EMAIL": os.getenv("EDUOSS_PUBLIC_RECORDS_EMAIL", "").strip() or "[Public Records Contact Email]",
        "MEDIA_RELATIONS_EMAIL": os.getenv("EDUOSS_MEDIA_RELATIONS_EMAIL", "").strip() or "[Media Relations Contact]",
        "REGISTRAR_EMAIL": os.getenv("EDUOSS_REGISTRAR_EMAIL", "").strip() or "[Registrar Contact]",
        "FINAID_EMAIL": os.getenv("EDUOSS_FINAID_EMAIL", "").strip() or "[Financial Aid Contact]",
        "IRB_EMAIL": os.getenv("EDUOSS_IRB_EMAIL", "").strip() or "[IRB Office Contact]",
        "SECURE_TRANSFER_URL": (
            os.getenv("EDUOSS_SECURE_TRANSFER_URL", "").strip()
            or "[Approved Secure Transfer Link or Office Drop Folder]"
        ),
    }
    cat_ids: dict[str, str] = {}
    for cat in kb_bundle.categories:
        cat_ids[cat.slug] = client.ensure_article_category(cat.category_name)

    kb_ids: dict[str, str] = {}
    for art in kb_bundle.articles:
        kb_ids[art.title] = client.ensure_article(
            art.title,
            art.markdown_body,
            cat_ids[art.category_slug],
            visibility=art.visibility,
            placeholders=kb_placeholders,
            overwrite_existing=overwrite_kb,
        )
    kb_urls = {title: f"{FRAPPE_PUBLIC_ORIGIN}/help/articles/{art_id}" for title, art_id in kb_ids.items()}

    for reply in kb_bundle.saved_replies:
        client.ensure_saved_reply(
            reply.title,
            render_saved_reply_html(reply.markdown_body, placeholders=kb_placeholders),
            scope=reply.scope,
            teams=reply.teams,
            overwrite_existing=overwrite_kb,
        )

    for syn in kb_bundle.synonyms:
        client.upsert_resource(
            "HD Synonyms",
            syn.word,
            {"word": syn.word, "synonyms": [{"synonym": term} for term in syn.synonyms]},
        )

    keep_cat_names = {cat.category_name for cat in kb_bundle.categories}
    client.cleanup_upstream_defaults(keep_categories=keep_cat_names)
    client.rebuild_kb_search_index()

    sq_urls = _fetch_superset_saved_query_urls()
    sup_dash_url = f"{SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/"
    sq_census_audit = sq_urls.get("Census Control Totals & Pell Career Audit", f"{SUPERSET_PUBLIC_ORIGIN}/sqllab/")
    sq_census_hc = sq_urls.get("Official Census Headcount & SCH by Campus", f"{SUPERSET_PUBLIC_ORIGIN}/sqllab/")
    sq_retention = sq_urls.get("Fall-to-Fall FTFT Retention (FERPA Suppressed)", f"{SUPERSET_PUBLIC_ORIGIN}/sqllab/")
    sq_dfw = sq_urls.get("Gateway & Developmental Course DFW Bottlenecks", f"{SUPERSET_PUBLIC_ORIGIN}/sqllab/")
    sq_ntr = sq_urls.get("Net Tuition Revenue (Unfunded Discount vs Endowed Aid)", f"{SUPERSET_PUBLIC_ORIGIN}/sqllab/")

    created_tickets: list[str] = []
    if not is_prod:
        from frappe_webhook_router import route_quarantine_alert as route_alert

        q_census = route_alert(
            "CENSUS_CONTROL_RECONCILIATION_VARIANCE",
            "Term 20253 snapshot_version=1 shows +3 headcount delta vs. SIS control total; dual-control review required.",
        )
        q_fund = route_alert(
            "UNMAPPED_FUND_CODE",
            "Unmapped financial aid fund INST-NEW-9999 detected in sis_financial_aid_events; map in ref_aid_fund_codes.",
        )
        q_prog = route_alert(
            "UNMAPPED_PROGRAM_CODE",
            "2 newly approved Data Science certificate stacks (CERT-DSCI-AI) landed in quarantine_unmapped_programs.",
        )
        q_r2t4 = route_alert(
            "TITLE_IV_R2T4_OR_SAP_ALERT",
            "14 unofficial withdrawals (last_attendance_date before 60% term point) flagged for Title IV R2T4 review.",
        )

        # 14 realistic tickets spanning all 4 teams, all 5 types, all 4 priorities, and all 5 workflow columns
        ticket_specs = [
            (
                "[P1_Critical] Registration Census Pipeline Outage — PgBouncer Pool Saturation",
                (
                    "Dagster @run_failure_sensor alerted on eduoss_daily_elt_job during 10th-day census window. "
                    "Investigating PgBouncer max_client_conn saturation on Server 1.\n\n"
                    f"- Dagster Automation: {DAGSTER_PUBLIC_URL}/automation\n"
                    f"- Data Cookbook Triage Runbook: {COOKBOOK_PUBLIC_URL}/runbooks/incident-quarantine-and-drift-triage/\n"
                    f"- OpenMetadata Catalog (eduoss_sis_oltp): {OPENMETADATA_PUBLIC_URL}/"
                ),
                "Urgent",
                "ir-core-analytics",
                "dagster-alerts@eduoss.local",
                "Open",
                "Dashboard Access or Bug",
                "Checked PgBouncer `SHOW POOLS` on :6432; raised `DEFAULT_POOL_SIZE` headroom and verified `dlt_sis_bronze.py` connection teardown.",
                "Confirmed transaction pooling recovered; monitoring overnight 03:30 AM Dagster run before closing.",
            ),
            (
                q_census["subject"],
                (
                    f"Assigned Steward: {q_census['assigned_steward']} | Dual Control: {q_census['dual_control_required']} | "
                    f"Runbook: {q_census['runbook']}\n\n{q_census['details']}\n\n"
                    f"- Superset SQL Lab (Census Control Audit): {sq_census_audit}\n"
                    f"- Data Cookbook Restatement Policy: {COOKBOOK_PUBLIC_URL}/architecture/snapshot-and-restatement/\n"
                    f"- OpenMetadata (mart_census_control_totals): {OPENMETADATA_PUBLIC_URL}/"
                ),
                SLA_TO_PRIORITY[q_census["priority"]],
                q_census["queue"],
                "dagster-alerts@eduoss.local",
                "In Progress",
                "Ad-Hoc Data Request",
                "Identified 3 dual-career UG/GR students counted once under canonical_person_id vs twice in legacy Banner report.",
                "Prepared headcount_by_student_campus vs primary_plan reconciliation table for Registrar & IR Director sign-off.",
            ),
            (
                "[P2_Urgent] External Institutional Survey: IPEDS Fall Enrollment (EF) & CDS Sign-Off",
                (
                    "Annual statutory IPEDS EF & Common Data Set filing using canonical snapshot_version=1. "
                    "Contact-cooldown exempt per Dual-Track Survey Governance; awaiting Provost sign-off.\n\n"
                    f"- Superset Certified Dashboard: {sup_dash_url}\n"
                    f"- Superset SQL Lab (Census Headcount & SCH): {sq_census_hc}\n"
                    f"- Data Cookbook SOP-01 (IPEDS Fall Enrollment): {COOKBOOK_PUBLIC_URL}/runbooks/sop-01-ipeds-fall-enrollment/\n"
                    f"- OpenMetadata (IPEDS_Census_and_Retention): {OPENMETADATA_PUBLIC_URL}/"
                ),
                "High",
                "ir-core-analytics",
                "provost_user@eduoss.local",
                "QA",
                "External Institutional Survey",
                "Ran assert_census_control_reconciliation and exported EF1 key-value upload (mart_ipeds_ef_key_value_upload) with zero validation errors.",
                "Sent EF1 reconciliation summary and CDS Section B/C totals to Provost Office for final attestation.",
            ),
            (
                q_fund["subject"],
                (
                    f"Assigned Steward: {q_fund['assigned_steward']} | Runbook: {q_fund['runbook']}\n\n{q_fund['details']}\n\n"
                    f"- Dagster Quarantine & Drift Sensors: {DAGSTER_PUBLIC_URL}/automation\n"
                    f"- Data Cookbook Triage Runbook: {COOKBOOK_PUBLIC_URL}/runbooks/incident-quarantine-and-drift-triage/\n"
                    f"- OpenMetadata (quarantine_orphan_aid & ref_aid_fund_codes): {OPENMETADATA_PUBLIC_URL}/"
                ),
                SLA_TO_PRIORITY[q_fund["priority"]],
                q_fund["queue"],
                "dagster-alerts@eduoss.local",
                "On Hold",
                "Ad-Hoc Data Request",
                "Awaiting Financial Aid Controller confirmation on whether INST-NEW-9999 maps to UNRESTRICTED_OP or RESTRICTED_ENDOW.",
                "",
            ),
            (
                q_r2t4["subject"],
                (
                    f"Assigned Steward: {q_r2t4['assigned_steward']} | Runbook: {q_r2t4['runbook']}\n\n{q_r2t4['details']}\n\n"
                    f"- Data Cookbook Governance Policy: {COOKBOOK_PUBLIC_URL}/governance/data-classification-and-ferpa/\n"
                    f"- OpenMetadata (sis_financial_aid_awards_vw): {OPENMETADATA_PUBLIC_URL}/"
                ),
                SLA_TO_PRIORITY[q_r2t4["priority"]],
                q_r2t4["queue"],
                "dagster-alerts@eduoss.local",
                "QA",
                "Ad-Hoc Data Request",
                "Extracted L4_Restricted student list securely via role_finaid_analyst on PgBouncer; excluded from BI & EduAI.",
                "Delivered encrypted R2T4 roster to Financial Aid Director for 45-day Title IV return deadline.",
            ),
            (
                q_prog["subject"],
                (
                    f"Assigned Steward: {q_prog['assigned_steward']} | Runbook: {q_prog['runbook']}\n\n{q_prog['details']}\n\n"
                    f"- Data Cookbook Triage Runbook: {COOKBOOK_PUBLIC_URL}/runbooks/incident-quarantine-and-drift-triage/\n"
                    f"- OpenMetadata (quarantine_unmapped_programs): {OPENMETADATA_PUBLIC_URL}/"
                ),
                SLA_TO_PRIORITY[q_prog["priority"]],
                q_prog["queue"],
                "dagster-alerts@eduoss.local",
                "Closed",
                "Ad-Hoc Data Request",
                "Added CERT-DSCI-AI (CIP 11.0104, IPEDS award level 2) to seed_program_plan_crosswalk.csv and verified assert_100pct_program_plan_crosswalk_coverage passes.",
                "Crosswalk merged and dbt build clean (0 quarantined rows).",
            ),
            (
                "[P3_Standard] Why does Fall 2025 Engineering Headcount differ from Live Banner?",
                (
                    "Engineering Dean's office noticed 18 fewer students in Superset Tab 1 than in today's Banner operational query.\n\n"
                    f"- Superset Certified Dashboard: {sup_dash_url}\n"
                    f"- Data Cookbook FAQ (Census vs Live Banner): {COOKBOOK_PUBLIC_URL}/guides/faq-census-vs-live-data/\n"
                    f"- Requester Guide KB Article: {kb_urls['How to Submit an Effective Data Request']}"
                ),
                "Medium",
                "ir-steward-registrar",
                "dean_eng_user@eduoss.local",
                "Closed",
                "Ad-Hoc Data Request",
                "Verified all 18 records were late-adds processed after the 10th-day census freeze (`counts_in_census = false`).",
                "Replied with 'Self-Service Pointer (Superset, EduAI, Cookbook)' Saved Reply and Data Cookbook FAQ link; Dean confirmed reconciliation.",
            ),
            (
                "[P3_Standard] Campus Survey Request: NSSE Spring Administration (IRB-2026-0412)",
                (
                    "Campus human-subjects survey request for First-Year & Senior cohorts. "
                    "Verified 30-day cooldown via ref_survey_instruments and FERPA opt-out exclusions in fct_survey_frame.\n\n"
                    f"- Data Cookbook Governance Policy: {COOKBOOK_PUBLIC_URL}/guides/policy-data-request-prioritization/\n"
                    f"- OpenMetadata (fct_survey_frame / fct_survey_responses): {OPENMETADATA_PUBLIC_URL}/\n"
                    f"- EduAI Assistant: {EDUAI_PUBLIC_URL}/"
                ),
                "Medium",
                "ir-steward-registrar",
                "provost_user@eduoss.local",
                "On Hold",
                "Campus Human-Subjects Survey",
                "Validated IRB-2026-0412 approval and confirmed 312 opt-out students (`has_ferpa_directory_opt_out = true`) are excluded in fct_survey_frame.",
                "Awaiting IRB Chair confirmation of final spring invitation window.",
            ),
            (
                "[P3_Standard] Enable Engineering Dean RLS Role in Superset BI",
                (
                    "Requesting scoped Superset dashboard access for Dean of Engineering (college_code = 'ENG') "
                    "with Finance NTR restricted.\n\n"
                    f"- Superset Certified Dashboard: {sup_dash_url}\n"
                    f"- Data Cookbook Data Literacy Guide: {COOKBOOK_PUBLIC_URL}/guides/campus-data-literacy/"
                ),
                "Medium",
                "ir-steward-curriculum",
                "dean_eng_user@eduoss.local",
                "Closed",
                "Dashboard Access or Bug",
                "Provisioned EduOSS_Dean_ENG role + RLS_Dean_ENG_Retention / RLS_Dean_ENG_Bottlenecks in bootstrap_superset.py.",
                "Verified live API returns only ENG rows for dean_eng_user and blocks mart_net_tuition_aid.",
            ),
            (
                "[P2_Urgent] Gateway Calculus & Chemistry DFW Spike Investigation (Fall 2025)",
                (
                    "Provost Student Success taskforce requested primary-component DFW breakdown for MATH-140 and CHEM-111 "
                    "to allocate Supplemental Instruction tutors.\n\n"
                    f"- Superset SQL Lab (Gateway DFW): {sq_dfw}\n"
                    f"- Data Cookbook Glossary (DFW Rate & amended_grade): {COOKBOOK_PUBLIC_URL}/governance/business-glossary-and-metrics/#dfw_rate\n"
                    f"- OpenMetadata (mart_course_bottlenecks): {OPENMETADATA_PUBLIC_URL}/"
                ),
                "High",
                "ir-steward-curriculum",
                "provost_user@eduoss.local",
                "In Progress",
                "Ad-Hoc Data Request",
                "Audited `effective_final_grade = COALESCE(amended_grade, final_grade)` and excluded zero-credit paired labs.",
                "Published Tab 3 Gateway Bottleneck brief; Provost Academic Affairs confirmed tutoring allocation.",
            ),
            (
                "[P3_Standard] EduAI Verification: Fall-to-Fall Retention Equity Gap by Pell Status",
                (
                    "Provost Office drafted a query via EduAI (:8502) comparing FTFT retention by college and entering Pell status. "
                    "Submitted for Domain Steward certification before Board packet inclusion.\n\n"
                    f"- Superset SQL Lab (FTFT Retention): {sq_retention}\n"
                    f"- Data Cookbook EduAI Verification Guide: {COOKBOOK_PUBLIC_URL}/guides/eduai-self-service-and-verification/\n"
                    f"- EduAI Assistant: {EDUAI_PUBLIC_URL}/"
                ),
                "Medium",
                "ir-core-analytics",
                "provost_user@eduoss.local",
                "QA",
                "Ad-Hoc Data Request",
                "Verified EduAI SQL correctly applied `cohort_n_suppressed` and primary + complementary `n < 10` masking.",
                "Certified against `mart_ipeds_retention` (snapshot_version=1); cleared for Board packet.",
            ),
            (
                "[P3_Standard] Curriculum Proposal: Separate Endowed Aid from Unfunded Tuition Discount",
                (
                    "Budget & Provost offices reviewing donor-funded RESTRICTED_ENDOW scholarship growth vs UNRESTRICTED_OP discounting.\n\n"
                    f"- Superset SQL Lab (Net Tuition Revenue): {sq_ntr}\n"
                    f"- Data Cookbook Glossary (Net Tuition Revenue): {COOKBOOK_PUBLIC_URL}/governance/business-glossary-and-metrics/#net_tuition_revenue"
                ),
                "Medium",
                "ir-steward-finaid",
                "provost_user@eduoss.local",
                "In Progress",
                "Ad-Hoc Data Request",
                "Confirmed `mart_net_tuition_aid` separates `UNRESTRICTED_OP` from `RESTRICTED_ENDOW` using 14-char FDM fund codes.",
                "Reconciled AY 2025 NTR totals with CFO Budget team; Tab 4 certified.",
            ),
            (
                "[P4_Strategic] New Integration: Technolutions Slate CRM to Cloud Lakehouse Migration",
                (
                    "12-week Scrumban roadmap approved (4 Epics, 16 stories, WIP Limit: 2/analyst). "
                    "HECVAT 4 & GLBA review scheduled with CISO in Weeks 1-2.\n\n"
                    f"- Frappe PM Dashboard: {FRAPPE_PUBLIC_ORIGIN}/app/dashboard-view/EduOSS%20PM%20Dashboard\n"
                    f"- EduOSS Kanban: {FRAPPE_PUBLIC_ORIGIN}/kanban/\n"
                    f"- Superset CDS Funnel Tab: {sup_dash_url}\n"
                    f"- OpenMetadata (slate_crm_api): {OPENMETADATA_PUBLIC_URL}/"
                ),
                "Low",
                "ir-core-analytics",
                "admissions-ops@eduoss.local",
                "Open",
                "Strategic Project Proposal",
                "HECVAT 4 vendor rubric shared with CISO; Bronze contract mapping scoped under v2.0.0 Milestone M2.3.",
                "",
            ),
            (
                "[P4_Strategic] State SLDS 10-Rule Edit Check & NSC StudentTracker Automation",
                (
                    "Automate monthly NSC StudentTracker 3.0 H1/D1/T1 exchange and strict-mode State SLDS edit-check receipts in Dagster.\n\n"
                    f"- Data Cookbook SOP-02 (SLDS & NSC): {COOKBOOK_PUBLIC_URL}/runbooks/sop-02-state-slds-and-nsc-exchange/\n"
                    f"- Dagster Automation: {DAGSTER_PUBLIC_URL}/automation"
                ),
                "Low",
                "ir-steward-curriculum",
                "dean_eng_user@eduoss.local",
                "Closed",
                "Strategic Project Proposal",
                "Wired `SLDS_STRICT`, dynamic term resolution, and `INSTITUTION_OPEID` env parameterization into Phase 6 scripts.",
                "All 10 SLDS edit checks and NSC H1/D1/T1 audit passing in automated Dagster exports.",
            ),
            (
                "[P1_Compliance] Prior-Term IPEDS Spring Completions & 12-Month Enrollment Sign-Off",
                (
                    "Completed prior-term IPEDS Spring Collection upload and archived DCS confirmation receipt under "
                    "`lakehouse-statutory-filings`. Swept from Closed to warm Archived after 7 days untouched.\n\n"
                    f"- Data Cookbook SOP-01: {COOKBOOK_PUBLIC_URL}/runbooks/sop-01-ipeds-fall-enrollment/\n"
                    f"- Dagster Automation: {DAGSTER_PUBLIC_URL}/automation"
                ),
                "High",
                "ir-steward-registrar",
                "provost_user@eduoss.local",
                "Archived",
                "External Institutional Survey",
                "Archived DCS receipt and manifest SHA-256 in MinIO WORM bucket; swept off active Kanban after 7-day grace window.",
                "IPEDS Spring Completions and 12-Month Enrollment filings accepted by NCES DCS with zero edit errors.",
            ),
            (
                "[P3_AdHoc] Prior-Term College of Engineering Course Bottleneck & DFW Review",
                (
                    "Delivered prior-term gateway STEM DFW rate breakdown (with FERPA n < 10 suppression) for Dean's academic "
                    "planning retreat. Swept from Closed to warm Archived after 7 days untouched.\n\n"
                    f"- Superset Executive Dashboard: {sup_dash_url}"
                ),
                "Medium",
                "ir-steward-curriculum",
                "dean_eng_user@eduoss.local",
                "Archived",
                "Ad-Hoc Data Request",
                "Verified small-cell suppression across ENG gateway sections; swept to warm Ticket Archive after 7-day window.",
                "Delivered suppressed ENG gateway course DFW summary; available in Superset Tab 3.",
            ),
        ]

        _STARTER_EPIC_BY_SUBJECT_KEY: tuple[tuple[str, str], ...] = (
            ("IPEDS Fall Enrollment (EF)", "ep-fall-ipeds-slds"),
            ("CENSUS_CONTROL_RECONCILIATION_VARIANCE", "ep-fall-ipeds-slds"),
            ("IPEDS Spring Completions", "ep-fall-ipeds-slds"),
            ("Gateway Calculus & Chemistry DFW Spike", "ep-gateway-dfw-alert"),
            ("Enable Engineering Dean RLS Role", "ep-eng-program-review"),
            ("Engineering Course Bottleneck & DFW Review", "ep-eng-program-review"),
            ("Slate CRM to Cloud Lakehouse Migration", "ep-slate-crm-onboarding"),
        )

        for subj, desc, prio, queue, raised_by, status, ttype, comment_txt, reply_txt in ticket_specs:
            tid = client.ensure_ticket(subj, desc, prio, queue, raised_by, status, ttype)
            patch_fields: dict[str, str] = {}
            for marker, eid in _STARTER_EPIC_BY_SUBJECT_KEY:
                if marker in subj:
                    patch_fields["custom_epic_id"] = eid
                    break
            if status == "Archived":
                rcls = "statutory_permanent" if ttype == "External Institutional Survey" else "general_helpdesk_tickets"
                patch_fields.update(
                    {
                        "custom_retention_class": rcls,
                        "custom_closed_at": "2026-08-15 16:00:00",
                        "custom_archived_at": "2026-08-23 02:00:00",
                    }
                )
            if patch_fields:
                client.session.put(
                    f"{client.base_url}/api/resource/HD%20Ticket/{tid}",
                    json=patch_fields,
                    timeout=30,
                )
            created_tickets.append(tid)
            client.ensure_ticket_assignment(tid, "ir_analyst@eduoss.local")
            if comment_txt:
                client.ensure_ticket_comment(tid, comment_txt, commented_by="ir_analyst@eduoss.local")
            if reply_txt:
                client.ensure_ticket_reply(tid, subj, reply_txt, sender="ir_analyst@eduoss.local")

    client.cleanup_upstream_defaults(keep_categories=keep_cat_names)

    print(
        f"Seeded Frappe Helpdesk: {len(teams)} teams, {len(seeded_users)} persona users, {len(created_tickets)} tickets ({created_tickets}), "
        f"{len(kb_bundle.categories)} KB categories, {len(kb_ids)} KB articles, 4-Tier SLA, 5 Ticket Types, "
        f"{len(kb_bundle.saved_replies)} Saved Replies, and Kanban Board."
    )


if __name__ == "__main__":
    main()
