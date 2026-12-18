"""Seed Frappe Helpdesk with edu-oss Domain Steward teams, realistic IR tickets, and KB articles."""

from __future__ import annotations

import os
import runpy
from pathlib import Path

import requests
from dotenv import load_dotenv
from markdown_it import MarkdownIt

load_dotenv()

MD_RENDERER = MarkdownIt("commonmark").enable("table")

FRAPPE_URL = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
FRAPPE_USER = os.getenv("FRAPPE_USER", "Administrator")
FRAPPE_PASSWORD = os.getenv("FRAPPE_PASSWORD", "admin")
SUPERSET_URL = os.getenv("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
SUPERSET_USER = os.getenv("SUPERSET_USER", "admin")
SUPERSET_PASSWORD = os.getenv("SUPERSET_PASSWORD", "admin")
DAGSTER_URL = os.getenv("DAGSTER_URL", "http://127.0.0.1:3000").rstrip("/")
OPENMETADATA_UI_URL = os.getenv("OPENMETADATA_HOST", "http://127.0.0.1:8585").rstrip("/")
EDUAI_URL = f"http://127.0.0.1:{os.getenv('IR_AI_PORT', '8502')}"

REPO_ROOT = Path(__file__).resolve().parents[2]
SLA_TO_PRIORITY = {
    "P1_Critical": "Urgent",
    "P2_Urgent": "High",
    "P3_Standard": "Medium",
    "P4_Strategic": "Low",
}


class FrappeClient:
    """Minimal authenticated client for Frappe Helpdesk REST API."""

    def __init__(self, base_url: str, username: str, password: str) -> None:
        self.base_url = base_url
        self.session = requests.Session()
        resp = self.session.post(
            f"{self.base_url}/api/method/login",
            data={"usr": username, "pwd": password},
            timeout=30,
        )
        resp.raise_for_status()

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

    def ensure_article_category(self, category_name: str) -> str:
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Article Category",
            params={"filters": f'[["category_name","=","{category_name}"]]'},
            timeout=15,
        )
        r.raise_for_status()
        existing = r.json().get("data", [])
        if existing:
            return str(existing[0]["name"])
        res = self.session.post(
            f"{self.base_url}/api/resource/HD Article Category",
            json={"category_name": category_name},
            timeout=15,
        )
        res.raise_for_status()
        return str(res.json()["data"]["name"])

    def ensure_article(self, title: str, markdown_text: str, category: str) -> str:
        html_content = MD_RENDERER.render(markdown_text)
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Article",
            params={"filters": f'[["title","=","{title}"]]'},
            timeout=15,
        )
        r.raise_for_status()
        existing = r.json().get("data", [])
        if existing:
            art_name = str(existing[0]["name"])
            self.session.put(
                f"{self.base_url}/api/resource/HD Article/{art_name}",
                json={"content": html_content, "category": category, "status": "Published"},
                timeout=15,
            ).raise_for_status()
            return art_name
        res = self.session.post(
            f"{self.base_url}/api/resource/HD Article",
            json={
                "title": title,
                "content": html_content,
                "category": category,
                "status": "Published",
            },
            timeout=15,
        )
        res.raise_for_status()
        return str(res.json()["data"]["name"])

    def cleanup_upstream_defaults(self) -> None:
        """Remove upstream Frappe Helpdesk SaaS boilerplate items not part of edu-oss."""
        for subject in ("Welcome to Helpdesk",):
            r = self.session.get(
                f"{self.base_url}/api/resource/HD Ticket",
                params={"filters": f'[["subject","=","{subject}"]]'},
                timeout=15,
            )
            if r.ok:
                for row in r.json().get("data", []):
                    self.session.delete(f"{self.base_url}/api/resource/HD Ticket/{row['name']}", timeout=15)

        for art_title in ("Introduction",):
            r = self.session.get(
                f"{self.base_url}/api/resource/HD Article",
                params={"filters": f'[["title","=","{art_title}"]]'},
                timeout=15,
            )
            if r.ok:
                for row in r.json().get("data", []):
                    self.session.delete(f"{self.base_url}/api/resource/HD Article/{row['name']}", timeout=15)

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

        for cat_row in self.session.get(
            f"{self.base_url}/api/resource/HD Article Category",
            params={"fields": '["name","category_name"]', "limit_page_length": 50},
            timeout=15,
        ).json().get("data", []):
            if cat_row.get("category_name") != "General":
                arts = self.session.get(
                    f"{self.base_url}/api/resource/HD Article",
                    params={"filters": f'[["category","=","{cat_row["name"]}"]]'},
                    timeout=15,
                )
                if arts.ok and not arts.json().get("data"):
                    self.session.delete(
                        f"{self.base_url}/api/resource/HD Article Category/{cat_row['name']}",
                        timeout=15,
                    )

    def configure_sla_and_types(self) -> None:
        """Align Standard SLA to edu-oss 4-Tier SLA Matrix and register 5 Ticket Types."""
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

    def ensure_saved_reply(self, title: str, message: str) -> None:
        r = self.session.get(
            f"{self.base_url}/api/resource/HD Saved Reply",
            params={"filters": f'[["name","=","{title}"]]'},
            timeout=15,
        )
        r.raise_for_status()
        if r.json().get("data"):
            self.session.put(
                f"{self.base_url}/api/resource/HD Saved Reply/{title}",
                json={"title": title, "message": message},
                timeout=15,
            ).raise_for_status()
            return
        self.session.post(
            f"{self.base_url}/api/resource/HD Saved Reply",
            json={"title": title, "message": message},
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
                "filters_json": '[["HD Ticket","status","=","Open",false]]',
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
        ]
        for card in cards:
            r = self.session.get(
                f"{self.base_url}/api/resource/Number Card",
                params={"filters": f'[["name","=","{card["name"]}"]]'},
                timeout=15,
            )
            r.raise_for_status()
            if not r.json().get("data"):
                self.session.post(f"{self.base_url}/api/resource/Number Card", json=card, timeout=15).raise_for_status()

        charts = [
            ("Workload by Domain Steward Team", "agent_group", "Bar", "#0072B2"),
            ("Work Mix by Intake Type", "ticket_type", "Bar", "#009E73"),
            ("Ticket Status Pipeline", "status", "Bar", "#E69F00"),
            ("Priority Distribution", "priority", "Pie", "#D55E00"),
        ]
        for cname, group_field, ctype, color in charts:
            r = self.session.get(
                f"{self.base_url}/api/resource/Dashboard Chart",
                params={"filters": f'[["chart_name","=","{cname}"]]'},
                timeout=15,
            )
            r.raise_for_status()
            chart_payload = {
                "chart_name": cname,
                "chart_type": "Group By",
                "document_type": "HD Ticket",
                "group_by_type": "Count",
                "group_by_based_on": group_field,
                "type": ctype,
                "color": color,
                "filters_json": "[]",
                "is_public": 0,
                "roles": [{"role": "Agent"}, {"role": "Agent Manager"}, {"role": "System Manager"}],
                "timeseries": 0,
            }
            if r.json().get("data"):
                self.session.put(
                    f"{self.base_url}/api/resource/Dashboard Chart/{cname}",
                    json=chart_payload,
                    timeout=15,
                ).raise_for_status()
            else:
                self.session.post(
                    f"{self.base_url}/api/resource/Dashboard Chart",
                    json=chart_payload,
                    timeout=15,
                ).raise_for_status()

        ws_name = "edu-oss Hub"
        ws_content = (
            '[{"id":"hdr1","type":"header","data":{"text":"<span class=\\"h4\\">edu-oss Platform &amp; Analytics Hub</span>","col":12}},'
            '{"id":"sc1","type":"shortcut","data":{"shortcut_name":"Superset Analytics","col":4}},'
            '{"id":"sc2","type":"shortcut","data":{"shortcut_name":"EduAI Query Assistant","col":4}},'
            '{"id":"sc3","type":"shortcut","data":{"shortcut_name":"Dagster Orchestration","col":4}},'
            '{"id":"sc4","type":"shortcut","data":{"shortcut_name":"Triage Kanban Board","col":6}},'
            '{"id":"sc5","type":"shortcut","data":{"shortcut_name":"OpenMetadata Governance","col":6}},'
            '{"id":"nc1","type":"number_card","data":{"number_card_name":"Open IR Work Items","col":6}},'
            '{"id":"nc2","type":"number_card","data":{"number_card_name":"P1 & P2 Urgent Items","col":6}},'
            '{"id":"ch1","type":"chart","data":{"chart_name":"Workload by Domain Steward Team","col":6}},'
            '{"id":"ch2","type":"chart","data":{"chart_name":"Work Mix by Intake Type","col":6}},'
            '{"id":"ch3","type":"chart","data":{"chart_name":"Ticket Status Pipeline","col":6}},'
            '{"id":"ch4","type":"chart","data":{"chart_name":"Priority Distribution","col":6}}]'
        )
        ws_payload = {
            "name": ws_name,
            "title": ws_name,
            "label": ws_name,
            "public": 1,
            "roles": [{"role": "Agent"}, {"role": "Agent Manager"}, {"role": "System Manager"}],
            "icon": "dashboard",
            "content": ws_content,
            "shortcuts": [
                {"label": "Superset Analytics", "type": "URL", "url": f"{SUPERSET_URL}/superset/dashboard/eduoss-executive-command-center/"},
                {"label": "EduAI Query Assistant", "type": "URL", "url": f"{EDUAI_URL}/"},
                {"label": "Dagster Orchestration", "type": "URL", "url": f"{DAGSTER_URL}/"},
                {"label": "Triage Kanban Board", "type": "URL", "url": f"{FRAPPE_URL}/app/hd-ticket/view/kanban/edu-oss%20Triage%20Board"},
                {"label": "OpenMetadata Governance", "type": "URL", "url": f"{OPENMETADATA_UI_URL}/"},
            ],
            "number_cards": [
                {"number_card_name": "Open IR Work Items", "label": "Open IR Work Items"},
                {"number_card_name": "P1 & P2 Urgent Items", "label": "P1 & P2 Urgent Items"},
            ],
            "charts": [
                {"chart_name": "Workload by Domain Steward Team", "label": "Workload by Domain Steward Team"},
                {"chart_name": "Work Mix by Intake Type", "label": "Work Mix by Intake Type"},
                {"chart_name": "Ticket Status Pipeline", "label": "Ticket Status Pipeline"},
                {"chart_name": "Priority Distribution", "label": "Priority Distribution"},
            ],
        }
        r = self.session.get(
            f"{self.base_url}/api/resource/Workspace",
            params={"filters": f'[["name","=","{ws_name}"]]'},
            timeout=15,
        )
        r.raise_for_status()
        if r.json().get("data"):
            self.session.put(f"{self.base_url}/api/resource/Workspace/{ws_name}", json=ws_payload, timeout=15).raise_for_status()
        else:
            self.session.post(f"{self.base_url}/api/resource/Workspace", json=ws_payload, timeout=15).raise_for_status()

        dash_name = "edu-oss PM Dashboard"
        dash_payload = {
            "dashboard_name": dash_name,
            "module": "Helpdesk",
            "is_default": 1,
            "is_standard": 0,
            "cards": [
                {"card": "Open IR Work Items"},
                {"card": "P1 & P2 Urgent Items"},
            ],
            "charts": [
                {"chart": "Workload by Domain Steward Team", "width": "Half"},
                {"chart": "Work Mix by Intake Type", "width": "Half"},
                {"chart": "Ticket Status Pipeline", "width": "Half"},
                {"chart": "Priority Distribution", "width": "Half"},
            ],
        }
        dr = self.session.get(
            f"{self.base_url}/api/resource/Dashboard",
            params={"filters": f'[["dashboard_name","=","{dash_name}"]]'},
            timeout=15,
        )
        dr.raise_for_status()
        if dr.json().get("data"):
            self.session.put(f"{self.base_url}/api/resource/Dashboard/{dash_name}", json=dash_payload, timeout=15).raise_for_status()
        else:
            self.session.post(f"{self.base_url}/api/resource/Dashboard", json=dash_payload, timeout=15).raise_for_status()

    def ensure_persona_users(self) -> list[str]:
        r"""Provision campus persona accounts with role-scoped Helpdesk vs. Agent permissions."""
        personas = [
            {
                "email": "ir_analyst@eduoss.local",
                "first_name": "IR",
                "last_name": "Analyst",
                "user_type": "System User",
                "new_password": os.getenv("FRAPPE_DEMO_PASSWORD", "eduoss_demo_2026"),
                "roles": [{"role": "Agent"}, {"role": "Agent Manager"}],
            },
            {
                "email": "provost_user@eduoss.local",
                "first_name": "Provost",
                "last_name": "Office",
                "user_type": "Website User",
                "new_password": os.getenv("FRAPPE_DEMO_PASSWORD", "eduoss_demo_2026"),
                "roles": [{"role": "HD Customer"}],
            },
            {
                "email": "dean_eng_user@eduoss.local",
                "first_name": "Dean",
                "last_name": "Engineering",
                "user_type": "Website User",
                "new_password": os.getenv("FRAPPE_DEMO_PASSWORD", "eduoss_demo_2026"),
                "roles": [{"role": "HD Customer"}],
            },
            {
                "email": "dean_arts_user@eduoss.local",
                "first_name": "Dean",
                "last_name": "Arts",
                "user_type": "Website User",
                "new_password": os.getenv("FRAPPE_DEMO_PASSWORD", "eduoss_demo_2026"),
                "roles": [{"role": "HD Customer"}],
            },
        ]
        seeded: list[str] = []
        for user in personas:
            email = str(user["email"])
            r = self.session.get(
                f"{self.base_url}/api/resource/User",
                params={"filters": f'[["email","=","{email}"]]'},
                timeout=15,
            )
            r.raise_for_status()
            payload = {
                "email": email,
                "first_name": user["first_name"],
                "last_name": user["last_name"],
                "user_type": user["user_type"],
                "enabled": 1,
                "send_welcome_email": 0,
                "new_password": user["new_password"],
                "roles": user["roles"],
            }
            if r.json().get("data"):
                self.session.put(f"{self.base_url}/api/resource/User/{email}", json=payload, timeout=15).raise_for_status()
            else:
                self.session.post(f"{self.base_url}/api/resource/User", json=payload, timeout=15).raise_for_status()
            seeded.append(email)
        return seeded

    def ensure_kanban_board(self) -> None:
        board_name = "edu-oss Triage Board"
        r = self.session.get(
            f"{self.base_url}/api/resource/Kanban Board",
            params={"filters": f'[["kanban_board_name","=","{board_name}"]]'},
            timeout=15,
        )
        r.raise_for_status()
        if r.json().get("data"):
            return
        self.session.post(
            f"{self.base_url}/api/resource/Kanban Board",
            json={
                "kanban_board_name": board_name,
                "reference_doctype": "HD Ticket",
                "field_name": "status",
                "columns": [
                    {"column_name": "Open"},
                    {"column_name": "Replied"},
                    {"column_name": "Resolved"},
                    {"column_name": "Closed"},
                ],
            },
            timeout=15,
        ).raise_for_status()


def _fetch_superset_saved_query_urls() -> dict[str, str]:
    """Resolve live Superset SQL Lab Saved Query URLs by label (best-effort)."""
    try:
        sess = requests.Session()
        login = sess.post(
            f"{SUPERSET_URL}/api/v1/security/login",
            json={"username": SUPERSET_USER, "password": SUPERSET_PASSWORD, "provider": "db", "refresh": True},
            timeout=5,
        )
        if not login.ok:
            return {}
        tok = login.json()["access_token"]
        r = sess.get(
            f"{SUPERSET_URL}/api/v1/saved_query/",
            headers={"Authorization": f"Bearer {tok}"},
            params={"q": "(page_size:50)"},
            timeout=5,
        )
        if not r.ok:
            return {}
        return {
            str(item["label"]): f"{SUPERSET_URL}/sqllab/?savedQueryId={item['id']}"
            for item in r.json().get("result", [])
            if item.get("label") and item.get("id")
        }
    except requests.RequestException:
        return {}


def is_production_env() -> bool:
    """Return True when EDUOSS_ENV=production (skips demo users and synthetic tickets)."""
    return os.getenv("EDUOSS_ENV", "dev").strip().lower() == "production"


def main() -> None:
    client = FrappeClient(FRAPPE_URL, FRAPPE_USER, FRAPPE_PASSWORD)
    prod_mode = is_production_env()

    seeded_users = [] if prod_mode else client.ensure_persona_users()
    team_members = ["Administrator"] if prod_mode else ["Administrator", "ir_analyst@eduoss.local"]
    teams = [
        "ir-core-analytics",
        "ir-steward-registrar",
        "ir-steward-finaid",
        "ir-steward-curriculum",
    ]
    for t in teams:
        client.ensure_team(t, members=team_members)

    client.configure_sla_and_types()

    cat_name = client.ensure_article_category("General")
    wiki_dir = REPO_ROOT / "05-service-delivery-and-pm" / "kb-sops"
    kb_files = [
        ("FAQ: Why Certified Census Differs from Live Banner", "FAQ-Census-vs-Live-Data.md"),
        ("SOP-01: IPEDS Fall Enrollment Runbook", "SOP-01-IPEDS-Fall-Enrollment.md"),
        ("Policy: Data Request Prioritization & 4-Tier SLAs", "Policy-Data-Request-Prioritization.md"),
        ("Onboarding: New Analytics Engineer (30-60-90 Days)", "Onboarding-New-Analytics-Engineer.md"),
    ]
    kb_ids: dict[str, str] = {}
    for title, fname in kb_files:
        kb_ids[title] = client.ensure_article(title, (wiki_dir / fname).read_text(encoding="utf-8"), cat_name)
    kb_urls = {title: f"{FRAPPE_URL}/helpdesk/kb/articles/{art_id}" for title, art_id in kb_ids.items()}

    sq_urls = _fetch_superset_saved_query_urls()
    sup_dash_url = f"{SUPERSET_URL}/superset/dashboard/eduoss-executive-command-center/"
    sq_census_audit = sq_urls.get("Census Control Totals & Pell Career Audit", f"{SUPERSET_URL}/sqllab/")
    sq_census_hc = sq_urls.get("Official Census Headcount & SCH by Campus", f"{SUPERSET_URL}/sqllab/")

    router_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing" / "frappe_webhook_router.py"))
    route_alert = router_mod["route_quarantine_alert"]

    q_census = route_alert(
        "CENSUS_CONTROL_RECONCILIATION_VARIANCE",
        "Term 20253 snapshot_version=1 shows +3 headcount delta vs. SIS control total; dual-control review required.",
    )
    q_fund = route_alert(
        "UNMAPPED_FUND_CODE",
        "Unmapped financial aid fund INST-NEW-9999 detected in sis_financial_aid_events; map in ref_aid_fund_codes.",
    )

    if prod_mode:
        created_tickets: list[str] = []
    else:
        tickets = [
            (
                "[P1_Critical] Registration Census Pipeline Outage — PgBouncer Pool Saturation",
                (
                    "Dagster @run_failure_sensor alerted on eduoss_daily_elt_job during 10th-day census window. "
                    "Investigating PgBouncer max_client_conn saturation on Server 1.\n\n"
                    f"- Dagster Automation: {DAGSTER_URL}/automation\n"
                    f"- Dagster Asset Lineage: {DAGSTER_URL}/asset-groups\n"
                    f"- OpenMetadata Catalog (eduoss_sis_oltp): {OPENMETADATA_UI_URL}/"
                ),
                "Urgent",
                "ir-core-analytics",
                "dagster-alerts@eduoss.local",
                "Open",
                "Dashboard Access or Bug",
            ),
            (
                q_census["subject"],
                (
                    f"Assigned Steward: {q_census['assigned_steward']} | Dual Control: {q_census['dual_control_required']} | "
                    f"Runbook: {q_census['runbook']}\n\n{q_census['details']}\n\n"
                    f"- Superset SQL Lab (Census Control Audit): {sq_census_audit}\n"
                    f"- KB Runbook (FAQ Census vs Live): {kb_urls['FAQ: Why Certified Census Differs from Live Banner']}\n"
                    f"- OpenMetadata (mart_census_control_totals): {OPENMETADATA_UI_URL}/"
                ),
                SLA_TO_PRIORITY[q_census["priority"]],
                q_census["queue"],
                "dagster-alerts@eduoss.local",
                "Open",
                "Ad-Hoc Data Request",
            ),
            (
                "[P2_Urgent] External Institutional Survey: IPEDS Fall Enrollment (EF) & CDS Sign-Off",
                (
                    "Annual statutory IPEDS EF & Common Data Set filing using canonical snapshot_version=1. "
                    "Contact-cooldown exempt per Dual-Track Survey Governance; awaiting Provost sign-off.\n\n"
                    f"- Superset Certified Dashboard: {sup_dash_url}\n"
                    f"- Superset SQL Lab (Census Headcount & SCH): {sq_census_hc}\n"
                    f"- KB Runbook (SOP-01 IPEDS Fall Enrollment): {kb_urls['SOP-01: IPEDS Fall Enrollment Runbook']}\n"
                    f"- OpenMetadata (IPEDS_Census_and_Retention): {OPENMETADATA_UI_URL}/"
                ),
                "High",
                "ir-core-analytics",
                "provost_user@eduoss.local",
                "Open",
                "External Institutional Survey",
            ),
            (
                q_fund["subject"],
                (
                    f"Assigned Steward: {q_fund['assigned_steward']} | Runbook: {q_fund['runbook']}\n\n{q_fund['details']}\n\n"
                    f"- Dagster Quarantine & Drift Sensors: {DAGSTER_URL}/automation\n"
                    f"- KB Policy (Prioritization & SLAs): {kb_urls['Policy: Data Request Prioritization & 4-Tier SLAs']}\n"
                    f"- OpenMetadata (quarantine_orphan_aid & ref_aid_fund_codes): {OPENMETADATA_UI_URL}/"
                ),
                SLA_TO_PRIORITY[q_fund["priority"]],
                q_fund["queue"],
                "dagster-alerts@eduoss.local",
                "Open",
                "Ad-Hoc Data Request",
            ),
            (
                "[P3_Standard] Campus Survey Request: NSSE Spring Administration (IRB-2026-0412)",
                (
                    "Campus human-subjects survey request for First-Year & Senior cohorts. "
                    "Verified 30-day cooldown via ref_survey_instruments and FERPA opt-out exclusions in fct_survey_frame.\n\n"
                    f"- KB Policy (Prioritization & SLAs): {kb_urls['Policy: Data Request Prioritization & 4-Tier SLAs']}\n"
                    f"- OpenMetadata (fct_survey_frame / fct_survey_responses): {OPENMETADATA_UI_URL}/\n"
                    f"- EduAI Assistant: {EDUAI_URL}/"
                ),
                "Medium",
                "ir-steward-registrar",
                "student-affairs@eduoss.local",
                "Replied",
                "Campus Human-Subjects Survey",
            ),
            (
                "[P4_Strategic] New Integration: Technolutions Slate CRM to Cloud Lakehouse Migration",
                (
                    "12-week Scrumban roadmap approved (4 Epics, 16 stories, WIP Limit: 2/analyst). "
                    "HECVAT 4 & GLBA review scheduled with CISO in Weeks 1-2.\n\n"
                    f"- Frappe PM Dashboard: {FRAPPE_URL}/app/dashboard-view/edu-oss%20PM%20Dashboard\n"
                    f"- Frappe Triage Kanban: {FRAPPE_URL}/app/hd-ticket/view/kanban/edu-oss%20Triage%20Board\n"
                    f"- Superset CDS Funnel Tab: {sup_dash_url}\n"
                    f"- OpenMetadata (slate_crm_api): {OPENMETADATA_UI_URL}/"
                ),
                "Low",
                "ir-core-analytics",
                "admissions-ops@eduoss.local",
                "Open",
                "Strategic Project Proposal",
            ),
        ]
        created_tickets = [client.ensure_ticket(*row) for row in tickets]

    client.ensure_saved_reply(
        "Census vs Live Banner Delta",
        "Official IR dashboards use 10th-day frozen census snapshots (snapshot_type='census', snapshot_version=1), "
        f"whereas live SIS screens reflect real-time adds/drops. See KB article: {kb_urls['FAQ: Why Certified Census Differs from Live Banner']}",
    )
    client.ensure_saved_reply(
        "FERPA Small-Cell (n under 10) Suppression",
        "Per institutional FERPA policy, cells with 1-9 students (and complementary cells preventing back-calculation) "
        f"are masked as Suppressed (n < 10) in Gold marts and Superset exports. Policy: {kb_urls['Policy: Data Request Prioritization & 4-Tier SLAs']}",
    )
    client.ensure_saved_reply(
        "Campus Survey IRB & Cooldown Gate",
        "Campus/human-subjects surveys require IRB approval and a 30-day contact cooldown check in ref_survey_instruments "
        "and fct_survey_frame before sample release.",
    )
    client.ensure_kanban_board()
    client.ensure_pm_dashboard()
    client.cleanup_upstream_defaults()

    print(
        f"Seeded Frappe Helpdesk: {len(teams)} teams, {len(seeded_users)} persona users, {len(created_tickets)} tickets ({created_tickets}), "
        f"{len(kb_ids)} KB articles, 4-Tier SLA, 5 Ticket Types, 3 Saved Replies, and Kanban Board."
    )


if __name__ == "__main__":
    main()
