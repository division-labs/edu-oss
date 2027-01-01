"""Focused tests for `/projects/` Epics, Gantt, SOP cycles, Work Report, and RBAC (#301)."""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BI_DIR = REPO_ROOT / "04-bi-and-analytics"
AI_DIR = BI_DIR / "ai_assistant"
for _p in (str(REPO_ROOT), str(BI_DIR), str(AI_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def test_projects_store_crud_dependencies_audit_chain_and_sop_spawner(tmp_path: Path) -> None:
    """Verify SQLite WAL Epic CRUD, cycle rejection, hash-chained audit, SOP-01 spawner, and T-30d filing."""
    from datetime import date as _date

    from ai_assistant.projects_store import (
        ProjectsStore,
        compute_calendar_zoom_windows,
        compute_derived_schedule,
        compute_work_report,
    )

    # Calendar zoom windows use rolling lookbacks so late-term dates never lock backward to term start
    cw = compute_calendar_zoom_windows(
        _date(2026, 12, 29),
        [
            {"term_code": "2026FA", "start_date": "2026-08-15", "end_date": "2026-12-20"},
            {"term_code": "2027SP", "start_date": "2027-01-12", "end_date": "2027-05-15"},
        ],
    )
    assert cw["month"]["start"] == "2026-12-22" and cw["month"]["end"] >= "2027-01-28"
    assert cw["quarter"]["label"] == "FY27-Q2" and cw["quarter"]["start"] == "2026-12-15"
    assert cw["term"]["start"] == "2026-12-15" and cw["term"]["end"] >= "2027-05-15"
    assert cw["year"]["start"] == "2026-11-29" and cw["year"]["end"] >= "2027-11-29"

    store = ProjectsStore(tmp_path / "projects.db")

    # Work Report slices Epics and FTE cleanly across Month, Quarter, Term, and Fiscal Year windows
    sample_eps = [
        {"work_category": "statutory_reporting", "epic_fte": 0.75, "requesting_unit": "IR", "status": "active", "start_date": "2026-12-10", "target_end_date": "2026-12-28"},
        {"work_category": "strategic_project", "epic_fte": 0.5, "requesting_unit": "Provost", "status": "planned", "start_date": "2027-02-01", "target_end_date": "2027-03-15"},
    ]
    wr_mo = compute_work_report(epics=sample_eps, scale=store.get_effort_scale("default"), window_kind="monthly", as_of_date=_date(2026, 12, 29))
    wr_q = compute_work_report(epics=sample_eps, scale=store.get_effort_scale("default"), window_kind="quarterly", as_of_date=_date(2026, 12, 29))
    wr_fy = compute_work_report(epics=sample_eps, scale=store.get_effort_scale("default"), window_kind="fiscal_year", as_of_date=_date(2026, 12, 29))
    assert sum(wr_mo.fte_share_by_category.values()) == 0.75
    assert sum(wr_q.fte_share_by_category.values()) == 0.75 and "FY27-Q2" in wr_q.period_label
    assert sum(wr_fy.fte_share_by_category.values()) == 1.25

    seeded = store.seed_starter_epics(force=True)
    assert len(seeded) == 4
    ok_chain, n_entries = store.verify_audit_chain()
    assert ok_chain and n_entries >= 4

    # Cycle detection rejects circular Epic dependencies cleanly
    with pytest.raises(ValueError, match="cycle"):
        store.upsert_epic(
            {"epic_id": "ep-fall-ipeds-slds", "title": "Fall IPEDS"},
            depends_on=["ep-eng-program-review"],
        )

    # Reschedule persists cleanly and rejects inverted dates
    updated = store.update_schedule(
        "ep-fall-ipeds-slds",
        start_date="2026-09-01",
        target_end_date="2026-10-15",
        actor_email="ir_analyst@eduoss.local",
        actor_role="ir_analyst_user",
    )
    assert updated["start_date"] == "2026-09-01"
    assert updated["target_end_date"] == "2026-10-15"
    with pytest.raises(ValueError, match="precede"):
        store.update_schedule("ep-fall-ipeds-slds", start_date="2026-10-15", target_end_date="2026-09-01")

    # Derived schedule accounts for effort band / FTE + cross-office buffer
    scale = store.get_effort_scale("default")
    ds = compute_derived_schedule(
        {
            "effort_band": "M",
            "epic_fte": 0.5,
            "coordination_tier": "cross_office",
            "start_date": "2026-09-01",
            "target_end_date": "2026-10-15",
        },
        scale,
    )
    assert ds["active_days"] == 12.0  # 6d default M / 0.5 FTE
    assert ds["buffer_days"] == 10
    assert ds["total_business_days"] == 22

    # SOP-01 spawner links declarative sop_specs.yaml steps and Cookbook path
    sop_epic = store.spawn_epic_from_sop("SOP-01", cycle_label="Fall-2027", academic_term="Fall 2027")
    assert sop_epic["sop_id"] == "SOP-01"
    assert sop_epic["retention_class"] == "statutory_permanent"
    assert any(lk["link_type"] == "cookbook_page" for lk in sop_epic["links"])

    # T-30d recurring filing spawner is idempotent and tagged statutory_permanent
    rec1, created1 = store.ensure_calendar_recurring_epic(
        cycle_code="ipeds-ef", term_code="20273", window_open_date="2027-10-15", sop_id="SOP-01"
    )
    rec2, created2 = store.ensure_calendar_recurring_epic(
        cycle_code="ipeds-ef", term_code="20273", window_open_date="2027-10-15", sop_id="SOP-01"
    )
    assert created1 is True and created2 is False
    assert rec1["epic_id"] == rec2["epic_id"]
    assert rec1["retention_class"] == "statutory_permanent"

    # Zero-blame WorkReportSummary explicitly tracks sized vs. unsized tickets and masks small buckets
    report = compute_work_report(
        epics=store.list_epics(),
        scale=scale,
        frappe_tickets=[
            {"name": "1", "status": "Closed", "ticket_type": "Ad-Hoc Data Request", "custom_effort_band": "S", "active_business_days": 2.0},
            {"name": "2", "status": "Open", "ticket_type": "Ad-Hoc Data Request", "custom_effort_band": ""},
            {"name": "3", "status": "On Hold", "ticket_type": "Dashboard Access or Bug", "custom_effort_band": "", "hold_business_days": 3.0},
        ],
        small_bucket_threshold=2,
    )
    assert report.frappe_flow.sized_ticket_count == 1
    assert report.frappe_flow.unsized_ticket_count == 2
    assert "Other (grouped)" in report.frappe_flow.tickets_by_type
    ok_final, _ = store.verify_audit_chain()
    assert ok_final


def test_projects_http_api_rbac_checklist_sync_and_csv_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r"""Verify `/projects/`, `/projects-api/*` RBAC boundaries, Cookbook checkbox toggle, and CSV export."""
    monkeypatch.setenv("EDUOSS_PROJECTS_DB", str(tmp_path / "projects_http.db"))
    monkeypatch.setenv("EDUOSS_RBAC_DB", str(tmp_path / "rbac_http.db"))
    monkeypatch.setenv("EDUOSS_DISABLE_FRAPPE_SYNC", "1")
    monkeypatch.setenv("EDUOSS_STATE_MODE", "ui_managed")

    from ai_assistant import web_app

    cb_dir = tmp_path / "cookbook"
    (cb_dir / "runbooks").mkdir(parents=True)
    sop_file = cb_dir / "runbooks" / "sop-01-ipeds-fall-enrollment.md"
    sop_file.write_text(
        "# SOP-01\n\n- [ ] **1. Census Freeze:** Verify 10th-day freeze.\n- [x] **2. dbt Run:** Build marts.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(web_app, "COOKBOOK_SOURCE_DIR", cb_dir)

    handler_cls = next(
        v
        for v in vars(web_app).values()
        if isinstance(v, type) and issubclass(v, BaseHTTPRequestHandler) and v is not BaseHTTPRequestHandler
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    def _req(method: str, path: str, *, email: str, group: str, body: dict[str, object] | None = None) -> tuple[int, str]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"X-Auth-Request-Email": email, "X-Auth-Request-Groups": group}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = Request(f"{base}{path}", data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=10) as resp:
                return resp.status, resp.read().decode("utf-8")
        except HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    try:
        # 1. Admin loads /projects/ HTML and Portal lower-left corner trigger
        st, portal_html = _req("GET", "/portal", email="admin@eduoss.local", group="eduoss-admins")
        assert st == 200 and 'edu-corner-left' in portal_html and 'data-tip="Projects"' in portal_html

        st, proj_html = _req("GET", "/projects/", email="admin@eduoss.local", group="eduoss-admins")
        assert st == 200 and "settings-close" in proj_html and "SOP Cycles" in proj_html
        assert "gantt-handle" not in proj_html and "pointermove" not in proj_html
        from ai_assistant.settings_ui import render_settings_html
        from eduoss.core.brand_tokens import (
            WORKSPACE_SHELL_MAX_WIDTH,
            WORKSPACE_SHELL_TOP_OFFSET,
            WORKSPACE_WIDTH_TIERS,
        )

        sett_html = render_settings_html(
            principal_email="admin@eduoss.local",
            principal_roles=["admin"],
            is_admin=True,
            gitops_locked=False,
            allow_ui_l4_grant=True,
        )
        expected_pad = f"padding: {WORKSPACE_SHELL_TOP_OFFSET} 68px 16px 68px;"
        expected_w = f"--edu-stage-max: {WORKSPACE_SHELL_MAX_WIDTH};"
        assert expected_pad in proj_html and expected_pad in sett_html
        assert expected_w in proj_html and expected_w in sett_html
        assert "margin: 0 auto;" in proj_html and "margin: 0 auto;" in sett_html
        assert "container-type: inline-size;" in proj_html and "container-type: inline-size;" in sett_html
        assert 'class="va-inner"' in proj_html and 'class="va-inner"' in sett_html
        for _, tier_w in WORKSPACE_WIDTH_TIERS:
            assert f"--edu-stage-max: {tier_w};" in proj_html and f"--edu-stage-max: {tier_w};" in sett_html
        assert "@media (max-height: 920px)" in portal_html

        # 2. Provost & Dean are denied /projects/ by default (403 on GET & POST; Portal trigger hidden)
        st, prov_portal = _req("GET", "/portal", email="provost_user@eduoss.local", group="eduoss-provost")
        assert st == 200 and 'data-tip="Projects"' not in prov_portal
        st, _ = _req("GET", "/projects/", email="provost_user@eduoss.local", group="eduoss-provost")
        assert st == 403
        st, _ = _req("GET", "/projects-api/state", email="provost_user@eduoss.local", group="eduoss-provost")
        assert st == 403
        st, _ = _req(
            "POST",
            "/projects-api/epics",
            email="provost_user@eduoss.local",
            group="eduoss-provost",
            body={"title": "Unauthorized Epic"},
        )
        assert st == 403

        # 3. Analyst creates Epic, reschedules, spawns linked ticket, and toggles Cookbook SOP checkbox
        st, created_raw = _req(
            "POST",
            "/projects-api/epics",
            email="ir_analyst@eduoss.local",
            group="eduoss-analysts",
            body={
                "title": "Spring Accreditation Review",
                "work_category": "strategic_project",
                "academic_term": "Spring 2027",
                "initiative_id": "Accreditation 2028",
                "effort_band": "S",
                "start_date": "2027-01-10",
                "target_end_date": "2027-02-05",
            },
        )
        assert st == 201
        created_ep = json.loads(created_raw)["epic"]
        eid = created_ep["epic_id"]
        assert created_ep["tags"] == ["ad-hoc"]

        # Reject unknown Epic tags (400) until defined in Effort Scales
        st, _ = _req(
            "PUT",
            f"/projects-api/epics/{eid}",
            email="ir_analyst@eduoss.local",
            group="eduoss-analysts",
            body={"title": "Spring Accreditation Review", "tags": ["unregistered-tag"]},
        )
        assert st == 400
        # Admin adds custom tag in Effort Scales -> immediately becomes valid for Epics
        st, st_s = _req("GET", "/projects-api/state", email="admin@eduoss.local", group="eduoss-admins")
        sc0 = dict(json.loads(st_s)["scales"][0])
        sc0.pop("band_labels", None)
        sc0.pop("updated_by", None)
        sc0.pop("updated_at_utc", None)
        sc0["bands"][0]["tags"] = [*sc0["bands"][0]["tags"], "grant-funded"]
        st, _ = _req("PUT", "/projects-api/scales/default", email="admin@eduoss.local", group="eduoss-admins", body=sc0)
        assert st == 200
        st, _ = _req(
            "PUT",
            f"/projects-api/epics/{eid}",
            email="ir_analyst@eduoss.local",
            group="eduoss-analysts",
            body={"title": "Spring Accreditation Review", "tags": ["grant-funded", "accreditation"]},
        )
        assert st == 200

        st, _ = _req(
            "PATCH",
            f"/projects-api/epics/{eid}/schedule",
            email="ir_analyst@eduoss.local",
            group="eduoss-analysts",
            body={"start_date": "2027-01-15", "target_end_date": "2027-02-12"},
        )
        assert st == 200

        st, tkt_raw = _req(
            "POST",
            f"/projects-api/epics/{eid}/tickets",
            email="ir_analyst@eduoss.local",
            group="eduoss-analysts",
            body={"subject": "Draft HLC criterion 4 tables"},
        )
        assert st == 201 and json.loads(tkt_raw)["ticket_id"]

        st, chk_raw = _req(
            "POST",
            "/projects-api/epics/ep-fall-ipeds-slds/checklist/toggle",
            email="ir_analyst@eduoss.local",
            group="eduoss-analysts",
            body={"path": "runbooks/sop-01-ipeds-fall-enrollment.md", "index": 0, "checked": True},
        )
        assert st == 200 and json.loads(chk_raw)["done"] == 2
        # Shared Cookbook SOP template file stays clean & reusable across future cycles!
        assert "- [ ] **1. Census Freeze:**" in sop_file.read_text(encoding="utf-8")

        # Statutory permanent Epics cannot be hard-deleted (403); non-statutory Epics delete cleanly
        st, _ = _req("DELETE", "/projects-api/epics/ep-fall-ipeds-slds", email="admin@eduoss.local", group="eduoss-admins")
        assert st == 403

        # Shared edit-lock lease lifecycle: acquire, conflict for second user, Admin takeover, and release
        st, lk1 = _req("POST", f"/projects-api/epics/{eid}/lock", email="ir_analyst@eduoss.local", group="eduoss-analysts", body={"action": "acquire"})
        assert st == 200 and json.loads(lk1)["acquired"] is True
        st, _ = _req("POST", f"/projects-api/epics/{eid}/lock", email="admin@eduoss.local", group="eduoss-admins", body={"action": "acquire"})
        assert st == 409
        st, _ = _req("PUT", f"/projects-api/epics/{eid}", email="admin@eduoss.local", group="eduoss-admins", body={"title": "Blocked Edit"})
        assert st == 409
        st, lk_admin = _req("POST", f"/projects-api/epics/{eid}/lock", email="admin@eduoss.local", group="eduoss-admins", body={"action": "takeover"})
        assert st == 200 and json.loads(lk_admin)["acquired"] is True
        st, _ = _req("POST", f"/projects-api/epics/{eid}/lock", email="ir_analyst@eduoss.local", group="eduoss-analysts", body={"action": "takeover"})
        assert st == 403
        st, _ = _req("POST", f"/projects-api/epics/{eid}/lock", email="admin@eduoss.local", group="eduoss-admins", body={"action": "release"})
        assert st == 200

        # SOP-02 YAML-step checklist fallback + custom Cookbook checklist launch + idempotent dedupe
        st, sop2_raw = _req(
            "POST",
            "/projects-api/epics/from-sop",
            email="ir_analyst@eduoss.local",
            group="eduoss-analysts",
            body={"sop_id": "SOP-02", "cycle_label": "Fall 2027", "owner_office": "ir"},
        )
        assert st == 201 and json.loads(sop2_raw)["already_exists"] is False
        sop2_id = json.loads(sop2_raw)["epic"]["epic_id"]
        st, sop2_dup = _req(
            "POST",
            "/projects-api/epics/from-sop",
            email="ir_analyst@eduoss.local",
            group="eduoss-analysts",
            body={"sop_id": "SOP-02", "cycle_label": "Fall 2027", "owner_office": "ir"},
        )
        assert st == 200 and json.loads(sop2_dup)["already_exists"] is True
        st, st_body = _req("GET", "/projects-api/state?office=all", email="ir_analyst@eduoss.local", group="eduoss-analysts")
        state_parsed = json.loads(st_body)
        sop2_ep = next(e for e in state_parsed["epics"] if e["epic_id"] == sop2_id)
        assert sop2_ep["cookbook_pages"] and sop2_ep["cookbook_pages"][0]["total"] >= 1
        seeded_ipeds = next(e for e in state_parsed["epics"] if e["epic_id"] == "ep-fall-ipeds-slds")
        assert seeded_ipeds["tickets"][0]["url"].startswith(("http://", "https://"))
        assert "/helpdesk/tickets/" in seeded_ipeds["tickets"][0]["url"]

        # Optimistic concurrency returns 409 on stale expected_updated_at
        st, _ = _req(
            "PUT",
            f"/projects-api/epics/{eid}",
            email="ir_analyst@eduoss.local",
            group="eduoss-analysts",
            body={"title": "Stale Save", "expected_updated_at": "1999-01-01T00:00:00+00:00"},
        )
        assert st == 409

        # External ticket (ServiceNow/Jira) attach + detach and lossless export snapshot
        st, ext_raw = _req(
            "POST",
            f"/projects-api/epics/{eid}/links",
            email="ir_analyst@eduoss.local",
            group="eduoss-analysts",
            body={"link_type": "external_ticket", "ref_id": "INC0042", "label": "ServiceNow INC0042", "url": "https://servicenow.university.edu/INC0042"},
        )
        assert st == 201
        ext_link_id = json.loads(ext_raw)["link"]["link_id"]
        st, _ = _req("DELETE", f"/projects-api/epics/{eid}/links/{ext_link_id}", email="ir_analyst@eduoss.local", group="eduoss-analysts")
        assert st == 200
        st, exp_raw = _req("GET", "/projects-api/export", email="ir_analyst@eduoss.local", group="eduoss-analysts")
        assert st == 200 and json.loads(exp_raw)["audit_chain_valid"] is True
        st, _ = _req("DELETE", f"/projects-api/epics/{eid}", email="ir_analyst@eduoss.local", group="eduoss-analysts")
        assert st == 200

        # 4. Analyst cannot alter Effort Scales (Admin-only), Admin can; CSV Work Report downloads cleanly
        st, _ = _req(
            "PUT",
            "/projects-api/scales/default",
            email="ir_analyst@eduoss.local",
            group="eduoss-analysts",
            body={"mode": "none"},
        )
        assert st == 403

        st, csv_body = _req(
            "GET",
            "/projects-api/work-report.csv?window=academic_term",
            email="ir_analyst@eduoss.local",
            group="eduoss-analysts",
        )
        assert st == 200 and "section,key,value,detail" in csv_body
    finally:
        server.shutdown()


def test_projects_rbac_caddy_and_frappe_custom_field_wiring() -> None:
    """Pin composable RBAC `projects` console matrix, Caddy routes, and Frappe custom fields."""
    from eduoss.contracts.provision import ConsoleAccessMatrix, default_rbac_starter_templates

    assert "projects" in ConsoleAccessMatrix.model_fields
    roles = {r.role_id: r.permissions.consoles.projects for r in default_rbac_starter_templates()}
    assert roles["admin"] == "admin"
    assert roles["ir_analyst_user"] == "write_trigger"
    assert roles["provost_user"] == "none"
    assert roles["dean_eng_user"] == "none"

    caddy = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    assert "path /projects/ /projects-api/*" in caddy
    assert "import eduoss_pdp_auth console:projects:read" in caddy

    seed_src = (REPO_ROOT / "05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py").read_text(encoding="utf-8")
    for cf in ("custom_epic_id", "custom_start_date", "custom_due_date", "custom_effort_band", "custom_work_category"):
        assert cf in seed_src


def test_bidirectional_frappe_cookbook_and_subdomain_integration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify full bidirectional Projects <-> Frappe <-> Cookbook inputs/outputs with a real mock Frappe HTTP server."""
    from ai_assistant import cookbook_api, projects_api, web_app

    frappe_tickets: dict[str, dict[str, Any]] = {
        "0003": {
            "name": "0003",
            "subject": "IPEDS Fall Enrollment Sign-Off",
            "status": "Open",
            "priority": "High",
            "agent_group": "ir-steward-registrar",
            "creation": "2026-12-18 09:00:00",
            "modified": "2026-12-22 14:00:00",
            "custom_epic_id": "ep-fall-ipeds-slds",
        },
        "0099": {
            "name": "0099",
            "subject": "Direct Frappe/Kanban Ticket With custom_epic_id",
            "status": "Resolved",
            "priority": "Medium",
            "agent_group": "ir-core-analytics",
            "creation": "2026-12-19 10:00:00",
            "modified": "2026-12-21 15:00:00",
            "custom_epic_id": "ep-fall-ipeds-slds",
            "custom_effort_band": "S",
        },
    }
    frappe_mutations: list[tuple[str, str, dict[str, Any]]] = []
    next_tid = [100]

    class MockFrappeHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send(self, payload: dict[str, Any], code: int = 200) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path.startswith("/api/resource/HD%20Ticket") or self.path.startswith("/api/resource/HD Ticket"):
                self._send({"data": list(frappe_tickets.values())})
                return
            self._send({"data": []})

        def do_POST(self) -> None:
            n = int(self.headers.get("Content-Length") or "0")
            raw_b = self.rfile.read(n).decode("utf-8") if n else ""
            if self.path.startswith("/api/method/login"):
                self._send({"message": "Logged In"})
                return
            body = json.loads(raw_b) if raw_b.lstrip().startswith("{") else {}
            if self.path.startswith("/api/resource/HD%20Ticket") or self.path.startswith("/api/resource/HD Ticket"):
                tid = str(next_tid[0])
                next_tid[0] += 1
                rec = {
                    "name": tid,
                    "subject": body.get("subject", ""),
                    "status": "Open",
                    "priority": body.get("priority", "Medium"),
                    "agent_group": body.get("agent_group", "ir-core-analytics"),
                    "creation": "2026-12-29 10:00:00",
                    "modified": "2026-12-29 10:00:00",
                    **{k: v for k, v in body.items() if k.startswith("custom_")},
                }
                frappe_tickets[tid] = rec
                frappe_mutations.append(("POST", tid, body))
                self._send({"data": rec})
                return
            self._send({"message": "ok"})

        def do_PUT(self) -> None:
            n = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
            tid = self.path.rsplit("/", 1)[-1]
            frappe_mutations.append(("PUT", tid, body))
            if tid in frappe_tickets:
                frappe_tickets[tid].update(body)
            self._send({"data": frappe_tickets.get(tid, {"name": tid})})

    frappe_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockFrappeHandler)
    frappe_port = frappe_srv.server_address[1]
    threading.Thread(target=frappe_srv.serve_forever, daemon=True).start()
    frappe_base = f"http://127.0.0.1:{frappe_port}"

    monkeypatch.setenv("EDUOSS_PROJECTS_DB", str(tmp_path / "projects_bi.db"))
    monkeypatch.setenv("EDUOSS_DISABLE_FRAPPE_SYNC", "0")
    monkeypatch.setenv("EDUOSS_STATE_MODE", "ui_managed")
    monkeypatch.setattr(web_app, "FRAPPE_URL", frappe_base)
    monkeypatch.setattr(web_app, "FRAPPE_PUBLIC_ORIGIN", frappe_base)
    monkeypatch.setattr(web_app, "COOKBOOK_PUBLIC_URL", f"{frappe_base}/cookbook")

    cb_dir = tmp_path / "cookbook"
    (cb_dir / "runbooks").mkdir(parents=True)
    (cb_dir / "runbooks" / "sop-01-ipeds-fall-enrollment.md").write_text(
        "# SOP-01\n\n- [ ] **1. Census Freeze:** Verify freeze.\n- [ ] **2. Upload:** Submit DCS.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(web_app, "COOKBOOK_SOURCE_DIR", cb_dir)
    monkeypatch.setattr(web_app, "COOKBOOK_STORE", web_app._cookbook_audit_store.DocumentAuditStore(tmp_path / "cb_audit.db"))

    handler_cls = next(
        v
        for v in vars(web_app).values()
        if isinstance(v, type) and issubclass(v, BaseHTTPRequestHandler) and v is not BaseHTTPRequestHandler
    )
    app_srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    app_port = app_srv.server_address[1]
    threading.Thread(target=app_srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{app_port}"

    def _req(method: str, path: str, *, body: dict[str, object] | None = None) -> tuple[int, dict[str, Any]]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"X-Auth-Request-Email": "admin@eduoss.local", "X-Auth-Request-Groups": "eduoss-admins"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = Request(f"{base}{path}", data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    try:
        # 1. Input (Frappe -> Projects): direct Frappe ticket #0099 with custom_epic_id auto-surfaces + missing #0002 flagged
        st, state = _req("GET", "/projects-api/state?office=all")
        assert st == 200 and state["frappe_connected"] is True
        ipeds_ep = next(e for e in state["epics"] if e["epic_id"] == "ep-fall-ipeds-slds")
        t_by_id = {t["ticket_id"]: t for t in ipeds_ep["tickets"]}
        assert "0099" in t_by_id and t_by_id["0099"]["status"] == "Resolved"
        assert "0002" in t_by_id and t_by_id["0002"]["missing"] is True

        # 2. Output (Projects -> Frappe): spawn ticket carries custom fields; reschedule syncs dates; delete unlinks non-destructively
        st, created = _req(
            "POST",
            "/projects-api/epics",
            body={
                "title": "Bidirectional Sync Epic",
                "work_category": "strategic_project",
                "start_date": "2027-02-01",
                "target_end_date": "2027-02-20",
                "effort_band": "M",
            },
        )
        assert st == 201
        eid = created["epic"]["epic_id"]

        st, spawned = _req(
            "POST",
            f"/projects-api/epics/{eid}/tickets",
            body={"subject": "Verify Frappe 2-way custom fields", "effort_band": "S"},
        )
        assert st == 201 and spawned["live_synced"] is True
        tid = spawned["ticket_id"]
        assert frappe_tickets[tid]["custom_epic_id"] == eid
        assert frappe_tickets[tid]["custom_start_date"] == "2027-02-01"
        assert frappe_tickets[tid]["custom_due_date"] == "2027-02-20"
        assert frappe_tickets[tid]["custom_effort_band"] == "S"

        st, _ = _req(
            "PATCH",
            f"/projects-api/epics/{eid}/schedule",
            body={"start_date": "2027-02-05", "target_end_date": "2027-02-28"},
        )
        assert st == 200
        assert frappe_tickets[tid]["custom_start_date"] == "2027-02-05"
        assert frappe_tickets[tid]["custom_due_date"] == "2027-02-28"

        st, _ = _req("DELETE", f"/projects-api/epics/{eid}")
        assert st == 200
        assert frappe_tickets[tid]["custom_epic_id"] == ""  # ticket preserved in Frappe, cleanly unlinked

        # 3. Symmetrical SOP Cycle (Projects -> Frappe + Cookbook cycle_runs, deduped on repeat)
        st, cyc = _req(
            "POST",
            "/projects-api/epics/from-sop",
            body={"sop_id": "SOP-01", "cycle_label": "Fall 2028", "owner_office": "ir", "spawn_frappe_ticket": True},
        )
        assert st == 201 and cyc["frappe_synced"] is True and cyc["ticket_id"] in frappe_tickets
        cyc_tid = cyc["ticket_id"]
        assert frappe_tickets[cyc_tid]["custom_epic_id"] == cyc["epic"]["epic_id"]
        recorded_run = web_app.COOKBOOK_STORE.get_cycle_run("runbooks/sop-01-ipeds-fall-enrollment.md", "Fall 2028")
        assert recorded_run is not None and recorded_run["frappe_ticket_id"] == cyc_tid

        # Repeat launch must reuse existing cycle with zero duplicate Frappe tickets
        ticket_count_before = len(frappe_tickets)
        st, cyc2 = _req(
            "POST",
            "/projects-api/epics/from-sop",
            body={"sop_id": "SOP-01", "cycle_label": "Fall 2028", "owner_office": "ir", "spawn_frappe_ticket": True},
        )
        assert st == 200 and cyc2["already_exists"] is True and len(frappe_tickets) == ticket_count_before

        # 4. Incoming Cookbook cycle-run -> auto-spawns/links Projects Epic + stamps custom_epic_id on Frappe
        st, cb_run = _req(
            "POST",
            "/cookbook-api/cycle-run",
            body={"path": "runbooks/sop-01-ipeds-fall-enrollment.md", "cycle_label": "Fall 2029"},
        )
        assert st == 200 and cb_run["epic_id"] and cb_run["ticket_id"] in frappe_tickets
        assert frappe_tickets[cb_run["ticket_id"]]["custom_epic_id"] == cb_run["epic_id"]

        # 5. Incoming Dagster T-30d recurring filing spawner + gitops_locked custody enforcement
        from ai_assistant import projects_store as _pstore

        dag_ep, dag_created = _pstore.ProjectsStore().ensure_calendar_recurring_epic(
            cycle_code="ipeds-winter",
            term_code="Spring 2029",
            window_open_date="2029-01-10",
        )
        assert dag_created is True and dag_ep["retention_class"] == "statutory_permanent"
        _, dag_created2 = _pstore.ProjectsStore().ensure_calendar_recurring_epic(
            cycle_code="ipeds-winter",
            term_code="Spring 2029",
            window_open_date="2029-01-10",
        )
        assert dag_created2 is False

        monkeypatch.setenv("EDUOSS_STATE_MODE", "gitops_locked")
        st, _ = _req("POST", "/projects-api/epics", body={"title": "Blocked In GitOps Mode"})
        assert st == 403
        st, _ = _req("GET", "/projects-api/export")
        assert st == 200
        monkeypatch.setenv("EDUOSS_STATE_MODE", "ui_managed")

        # 6. Shared single-source-of-truth URL resolution parity (demo SSO bridge + subdomain + standup)
        from eduoss.core.urls import resolve_service_url

        monkeypatch.setenv("EDUOSS_ENV", "demo")
        monkeypatch.setenv("EDUOSS_SECURITY_PROFILE", "demo")
        monkeypatch.setenv("EDUOSS_PORTAL_MODE", "path")
        monkeypatch.delenv("EDUOSS_BASE_URL", raising=False)
        assert (
            resolve_service_url("frappe_ticket", "/helpdesk/tickets/0003", fallback_origin="https://demo.university.edu")
            == "https://demo.university.edu/sso/frappe?rd=/helpdesk/tickets/0003"
        )
        assert (
            resolve_service_url("kanban", "/kanban/", fallback_origin="https://demo.university.edu")
            == "https://demo.university.edu/sso/frappe?rd=/kanban/"
        )
        # /sso/* Portal-root bridges must never inherit service path suffixes from *_PUBLIC_URL env vars
        monkeypatch.setenv("FRAPPE_PUBLIC_URL", "https://demo.university.edu/helpdesk")
        monkeypatch.setenv("OPENMETADATA_PUBLIC_URL", "https://demo.university.edu/governance")
        monkeypatch.setenv("MINIO_PUBLIC_URL", "https://demo.university.edu/minio")
        assert resolve_service_url("helpdesk", "/sso/frappe") == "/sso/frappe"
        assert resolve_service_url("helpdesk", "/sso/frappe?rd=/kanban/") == "/sso/frappe?rd=/kanban/"
        assert resolve_service_url("governance", "/sso/openmetadata") == "/sso/openmetadata"
        assert resolve_service_url("minio", "/sso/minio") == "/sso/minio"
        # Path-mode browser links never leak https://localhost even if container env defaults to localhost
        monkeypatch.setenv("SUPERSET_PUBLIC_URL", "https://localhost/superset")
        monkeypatch.setenv("COOKBOOK_PUBLIC_URL", "https://localhost/cookbook")
        assert resolve_service_url("superset", "/superset/dashboard/x/") == "/superset/dashboard/x/"
        assert resolve_service_url("cookbook", "/cookbook/") == "/cookbook/"

        # Auto-incremented Frappe ticket IDs (e.g. #0019 instead of #0003) reconcile by subject with zero localhost leaks
        remapped_ctx = projects_api.ProjectsContext(
            store=_pstore.ProjectsStore(),
            cookbook_store=web_app.COOKBOOK_STORE,
            cookbook_source_dir=cb_dir,
            cookbook_edit_lock=web_app.COOKBOOK_EDIT_LOCK,
            bi_duckdb_path=web_app.BI_DUCKDB_PATH,
            frappe_url=frappe_base,
            frappe_public_origin="https://localhost",
            cookbook_public_url="https://localhost/cookbook",
            calendar_provider=web_app.get_institutional_calendar_context,
            logger=web_app.LOGGER,
        )
        remapped_tickets = [
            {
                "name": "0019",
                "subject": "[P2_Urgent] External Institutional Survey: IPEDS Fall Enrollment (EF) & CDS Sign-Off",
                "status": "QA",
                "priority": "High",
                "agent_group": "ir-steward-registrar",
                "custom_epic_id": "ep-fall-ipeds-slds",
            },
            {
                "name": "0031",
                "subject": "[P1_Compliance] Prior-Term IPEDS Spring Completions & 12-Month Enrollment Sign-Off",
                "status": "Archived",
                "priority": "High",
                "agent_group": "ir-steward-registrar",
                "custom_epic_id": "ep-fall-ipeds-slds",
            },
        ]
        monkeypatch.setattr(projects_api, "_fetch_frappe_tickets_live", lambda _url: remapped_tickets)
        hydrated = projects_api.build_projects_state_payload(remapped_ctx, access_level="admin")
        ipeds_ep = next(e for e in hydrated["epics"] if e["epic_id"] == "ep-fall-ipeds-slds")
        by_tid = {t["ticket_id"]: t for t in ipeds_ep["tickets"]}
        assert "0019" in by_tid and by_tid["0019"]["missing"] is False
        assert by_tid["0019"]["url"] == "/sso/frappe?rd=/helpdesk/tickets/0019"
        assert "0031" in by_tid and by_tid["0031"]["status"] == "Archived"
        all_browser_urls = [hydrated["kanban_url"], hydrated["helpdesk_url"], hydrated["cookbook_url"]]
        for ep_item in hydrated["epics"]:
            all_browser_urls.extend(t["url"] for t in ep_item["tickets"] if t.get("url"))
            all_browser_urls.extend(t["kanban_url"] for t in ep_item["tickets"] if t.get("kanban_url"))
            all_browser_urls.extend(c["url"] for c in ep_item["cookbook_pages"] if c.get("url"))
            all_browser_urls.extend(p["url"] for p in ep_item["platform_links"] if p.get("url"))
        assert all(u.startswith("/") and "localhost" not in u for u in all_browser_urls), all_browser_urls
        monkeypatch.setenv("EDUOSS_PORTAL_MODE", "subdomains")
        monkeypatch.setenv("EDUOSS_DOMAIN", "university.edu")
        assert projects_api._resolve_platform_link_url("superset", "/superset/dashboard/x/") == "https://superset.university.edu/superset/dashboard/x/"
        assert projects_api._resolve_platform_link_url("superset", "/sqllab/?savedQueryId=5") == "https://superset.university.edu/sqllab/?savedQueryId=5"
        assert projects_api._resolve_platform_link_url("dagster", "/dagster/assets/phase6") == "https://dagster.university.edu/assets/phase6"
        assert projects_api._resolve_platform_link_url("openmetadata", "/governance/table/foo") == "https://governance.university.edu/table/foo"
        assert callable(cookbook_api.handle_cookbook_post)
    finally:
        app_srv.shutdown()
        frappe_srv.shutdown()
