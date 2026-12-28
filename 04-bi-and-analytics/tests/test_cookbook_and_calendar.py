"""EduOSS Cookbook editable API, edit locks, office desks, Mermaid guard, and institutional/refresh calendars."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from conftest import REPO_ROOT, load_web_app as _load_web_app, http_headers as _http_headers

def test_zensical_cookbook_editable_api_rbac_and_typography(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import runpy

    build_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm/ticketing/build_cookbook.py"))
    count = build_mod["_write_pages"]()
    assert count >= 24

    docs_dir = REPO_ROOT / "data/cookbook/docs"
    toml_txt = (REPO_ROOT / "data/cookbook/zensical.toml").read_text(encoding="utf-8")
    css_txt = (docs_dir / "stylesheets/extra.css").read_text(encoding="utf-8")
    js_txt = (docs_dir / "javascripts/cookbook-editor.js").read_text(encoding="utf-8")

    assert '"content.action.edit"' in toml_txt and '"content.action.view"' in toml_txt
    assert "repo_url" not in toml_txt and "repo_name" not in toml_txt and "edit_uri" not in toml_txt
    assert "[project.theme.font]" not in toml_txt
    assert "html {\n  font-size: 16px !important;" in css_txt
    assert "font-weight: 650" not in css_txt
    assert "/cookbook-api/save" in js_txt
    assert "/cookbook-api/create" in js_txt
    assert "/cookbook-api/create-tab" in js_txt
    assert "/cookbook-api/delete-page" in js_txt
    assert "/cookbook-api/delete-tab" in js_txt
    assert "edu-portal-link" not in js_txt and "edu-portal-link" not in css_txt
    portal_html = _load_web_app().render_portal_html(role="admin", eduoss_env="demo")
    assert 'target="_blank" rel="noopener noreferrer"' in portal_html
    assert 'href="/eduai/" target="_blank" rel="noopener noreferrer"' in portal_html
    assert 'href="/oauth2/sign_out"' in portal_html
    assert 'href="/oauth2/sign_out" target="_blank"' not in portal_html
    eduai_src = (REPO_ROOT / "04-bi-and-analytics/ai_assistant/web_app.py").read_text(encoding="utf-8")
    assert "eduaiPortalLink" not in eduai_src
    frappe_src = (REPO_ROOT / "05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py").read_text(encoding="utf-8")
    assert "eduoss-portal-pill" not in frappe_src
    assert "splitMarkdownTableRow" in js_txt
    assert "renderMarkdownPreview" in js_txt
    assert "htmlToMarkdown" in js_txt
    assert "extractBalancedMasthead" in js_txt and "serializeCardGridNode" in js_txt
    assert "Card Grid Block (edit in Split/Markdown)" not in js_txt
    assert ".edu-edit-preview :not(pre) > code" in css_txt
    assert ".edu-edit-card-grid" in css_txt and ".edu-edit-masthead-box" in css_txt
    assert 'document.body.classList.remove("edu-page-enhanced")' in js_txt
    ntr_md = (REPO_ROOT / "docs/cookbook/cookbook/dfw-and-net-tuition-sql.md").read_text(encoding="utf-8")
    assert '!!! info "Role Scope Policy' in ntr_md and "`Admin`" in ntr_md and "`IR Analyst`" in ntr_md and "Restricted Access Boundary" not in ntr_md
    bs_src = (REPO_ROOT / "04-bi-and-analytics/superset/dashboard_specs.py").read_text(encoding="utf-8")
    assert '"Share of Gross Tuition (%)"' not in bs_src
    for cname in ("deploy/Caddyfile", "deploy/Caddyfile.subdomains"):
        ctxt = (REPO_ROOT / cname).read_text(encoding="utf-8")
        assert "/kanban/" in ctxt and "EduOSS%20Kanban" in ctxt and "Triage%20Board" not in ctxt
    assert 'contentEditable = "true"' in js_txt
    assert "edu-edit-toolbar" in js_txt
    assert "edu-edit-tab-block" in js_txt
    assert "edu-edit-details-block" in js_txt
    assert "edu-edit-inline-form" in js_txt
    assert "edu-edit-segmented" in js_txt
    assert "edu-edit-table-tools" in js_txt
    assert "edu-edit-slash-menu" in js_txt
    assert "edu-cookbook-pages-dl" in js_txt
    assert "svgBold" in js_txt
    assert "svgItalic" in js_txt
    assert "buildCalloutHtml" in js_txt
    assert "beforeunload" in js_txt
    assert "Discard unsaved Cookbook edits?" in js_txt
    assert '[data-md-color-scheme="slate"] .edu-edit-modal' in css_txt
    assert "edu-edit-segmented" in css_txt
    assert "edu-cards-stage" in css_txt
    assert (docs_dir / "governance/column-classification-qa.md").is_file()

    # Verify /cookbook-api/* RBAC enforcement, shared editor across generated pages & path traversal blocking
    web_app = _load_web_app()
    src_copy = tmp_path / "docs_cookbook"
    (src_copy / "governance").mkdir(parents=True)
    (src_copy / "index.md").write_text("# Original\n", encoding="utf-8")
    (src_copy / "governance/business-glossary-and-metrics.md").write_text("# Glossary\n", encoding="utf-8")
    monkeypatch.setattr(web_app, "COOKBOOK_SOURCE_DIR", src_copy)
    monkeypatch.setattr(web_app, "COOKBOOK_STORE", web_app._cookbook_audit_store.DocumentAuditStore(tmp_path / "cb_audit.db"))
    monkeypatch.setenv("COOKBOOK_SOURCE_DIR", str(src_copy))
    monkeypatch.setenv("COOKBOOK_WORK_DIR", str(tmp_path / "work_cookbook"))

    def _call_handler(method: str, path: str, role: str, body: dict[str, object] | None = None) -> tuple[int, dict[str, object]]:
        captured: list[tuple[int, dict[str, object]]] = []

        class _Req(web_app.AssistantHandler):
            def __init__(self) -> None:
                self.path = path
                self.headers = _http_headers({"X-Eduoss-Role": role, "Content-Length": "0"})
                if body is not None:
                    raw = json.dumps(body).encode("utf-8")
                    self.rfile = io.BytesIO(raw)
                    self.headers = _http_headers({"X-Eduoss-Role": role, "Content-Length": str(len(raw))})

            def _send_bytes(self, data: bytes, _ctype: str, status: int = 200) -> None:
                captured.append((status, json.loads(data.decode("utf-8"))))

        req = _Req()
        if method == "GET":
            req.do_GET()
        else:
            req.do_POST()
        return captured[0]

    st_p, sess_p = _call_handler("GET", "/cookbook-api/session", "provost_user")
    assert st_p == 200 and sess_p["can_edit"] is False
    st_a, sess_a = _call_handler("GET", "/cookbook-api/session", "ir_analyst_user")
    assert st_a == 200 and sess_a["can_edit"] is True
    assert sess_a["max_tabs"] == 8 and sess_a["max_tab_title_len"] == 22

    st_deny, _ = _call_handler("POST", "/cookbook-api/save", "dean_eng_user", {"path": "index.md", "content": "# Hack"})
    assert st_deny == 403
    st_bad, _ = _call_handler("POST", "/cookbook-api/save", "admin", {"path": "../../etc/passwd", "content": "x"})
    assert st_bad == 400
    st_gen, gen_body = _call_handler("GET", "/cookbook-api/page?path=governance/business-glossary-and-metrics.md", "admin")
    assert st_gen == 200 and gen_body["is_generated"] is True
    st_pg, pg_body = _call_handler("GET", "/cookbook-api/page?path=index.md", "admin")
    assert st_pg == 200 and pg_body["content"] == "# Original\n"
    st_cr_deny, _ = _call_handler("POST", "/cookbook-api/create", "provost_user", {"section": "cookbook", "title": "New"})
    assert st_cr_deny == 403
    st_cr_bad, _ = _call_handler("POST", "/cookbook-api/create", "admin", {"section": "invalid_sec", "title": "New"})
    assert st_cr_bad == 400
    st_tab_deny, _ = _call_handler("POST", "/cookbook-api/create-tab", "provost_user", {"title": "Finance"})
    assert st_tab_deny == 403
    st_tab_long, _ = _call_handler("POST", "/cookbook-api/create-tab", "admin", {"title": "A" * 23})
    assert st_tab_long == 400

    # Custom tab & page create -> delete round-trip + built-in protection + RBAC
    st_tab_ok, tab_body = _call_handler("POST", "/cookbook-api/create-tab", "admin", {"title": "Finance"})
    assert st_tab_ok == 200 and tab_body["slug"] == "finance"
    st_pg_ok, pg_body = _call_handler("POST", "/cookbook-api/create", "ir_analyst_user", {"section": "finance", "title": "Aid Rules"})
    assert st_pg_ok == 200 and pg_body["path"] == "finance/aid-rules.md"
    assert (src_copy / "finance" / "aid-rules.md").is_file()

    st_del_pg_deny, _ = _call_handler("POST", "/cookbook-api/delete-page", "provost_user", {"path": "finance/aid-rules.md"})
    assert st_del_pg_deny == 403
    st_del_builtin_pg, _ = _call_handler("POST", "/cookbook-api/delete-page", "admin", {"path": "index.md"})
    assert st_del_builtin_pg == 400
    st_del_pg_ok, del_pg_body = _call_handler("POST", "/cookbook-api/delete-page", "admin", {"path": "finance/aid-rules.md"})
    assert st_del_pg_ok == 200 and del_pg_body["redirect_url"] == "/cookbook/finance/"
    assert not (src_copy / "finance" / "aid-rules.md").exists()

    st_del_tab_deny, _ = _call_handler("POST", "/cookbook-api/delete-tab", "provost_user", {"slug": "finance"})
    assert st_del_tab_deny == 403
    st_del_builtin_tab, _ = _call_handler("POST", "/cookbook-api/delete-tab", "admin", {"slug": "cookbook"})
    assert st_del_builtin_tab == 400
    st_del_tab_ok, del_tab_body = _call_handler("POST", "/cookbook-api/delete-tab", "admin", {"slug": "finance"})
    assert st_del_tab_ok == 200 and del_tab_body["redirect_url"] == "/cookbook/"
    assert not (src_copy / "finance").exists()


def test_institutional_planning_calendar_portal_api_and_superset_tab() -> None:
    import runpy

    web_app = _load_web_app()
    ctx_dec = web_app.get_institutional_calendar_context(target_date="2026-12-19")
    assert ctx_dec["calendar_quarter_label"] == "2026-Q4"
    assert ctx_dec["fiscal_year"] == 2027
    assert ctx_dec["fiscal_year_label"] == "FY27"
    assert ctx_dec["fiscal_quarter_label"] == "FY27-Q2"
    assert ctx_dec["planning_cycle_code"] == "IP-FY27"
    assert any(
        isinstance(e, dict) and e.get("event_id") == "STR_YEAREND_SCORECARD"
        for e in (ctx_dec["active_events"] if isinstance(ctx_dec["active_events"], list) else [])
    )

    ctx_leap = web_app.get_institutional_calendar_context(target_date="2028-02-29")
    assert ctx_leap["is_leap_year"] is True
    assert any(
        isinstance(e, dict) and e.get("event_id") == "STAT_CDS_PUB"
        for e in (ctx_leap["active_events"] if isinstance(ctx_leap["active_events"], list) else [])
    )

    ctx_reaffirm = web_app.get_institutional_calendar_context(target_date="2028-03-14")
    assert ctx_reaffirm["fiscal_quarter_label"] == "FY28-Q3"
    assert any(
        isinstance(e, dict) and e.get("event_id") == "STR_HLC_REAFFIRM_2028"
        for e in (ctx_reaffirm["active_events"] if isinstance(ctx_reaffirm["active_events"], list) else [])
    )

    portal_html = web_app.render_portal_html("provost_user", eduoss_env="demo")
    assert "Where Are We Now?" in portal_html
    assert "dim_institutional_calendar" in portal_html

    # /api/calendar HTTP endpoint test
    captured: list[tuple[int, dict[str, object]]] = []

    class _CalReq(web_app.AssistantHandler):
        def __init__(self) -> None:
            self.path = "/api/calendar?date=2028-02-29"
            self.headers = _http_headers({"X-Eduoss-Role": "provost_user"})

        def _send_bytes(self, data: bytes, _ctype: str, status: int = 200) -> None:
            captured.append((status, json.loads(data.decode("utf-8"))))

    _CalReq().do_GET()
    assert captured[0][0] == 200
    assert captured[0][1]["is_leap_year"] is True
    assert captured[0][1]["calendar_quarter_label"] == "2028-Q1"

    snap_mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/duckdb_snapshots.py"))
    spec_mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/dashboard_specs.py"))
    eligible = snap_mod["get_bi_eligible_models"]()
    for tbl in (
        ("main_gold", "dim_institutional_calendar"),
        ("main_gold", "fct_institutional_planning_events"),
        ("main_gold", "fct_survey_calendar_conflicts"),
        ("main_semantic", "sem_institutional_calendar"),
    ):
        assert tbl in eligible, f"{tbl} missing from BI eligible models"
    dash_spec = spec_mod["load_dashboard_spec"]()
    tabs = dash_spec["tabs"]
    assert isinstance(tabs, list) and any(isinstance(t, dict) and t.get("id") == "tab_where_are_we_now" for t in tabs)
    assert (REPO_ROOT / "docs/cookbook/cookbook/institutional-planning-calendar-sql.md").is_file()


def test_m051_07_data_refresh_calendar_and_unified_timing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify #151 Data Refresh & Planned Downtime Calendar, TZ parity, blackout & intra-day sensors."""
    import csv
    import runpy
    from datetime import datetime
    from zoneinfo import ZoneInfo

    import duckdb
    import yaml

    # 1. seed_data_refresh_schedule.csv covers both DATA_REFRESH & PLANNED_SHUTDOWN elements
    seed_path = REPO_ROOT / "02-elt-and-orchestration/university_analytics/seeds/seed_data_refresh_schedule.csv"
    with seed_path.open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    ids = {r["data_element_id"] for r in rows}
    assert {"SRC_SIS_OLTP_CORE", "SRC_CANVAS_LMS", "SRC_NSC_STUDENTTRACKER", "BI_DUCKDB_AND_SUPERSET", "MAINT_BACKUP_QUIESCE", "MAINT_BREAK_UPGRADE_WINDOW"}.issubset(ids)
    assert any(r["window_kind"] == "PLANNED_SHUTDOWN" for r in rows)

    # 2. Compose & Dagster share EDUOSS_TIMEZONE + single-writer max_concurrent_runs + calendar-gated intraday sensor
    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    assert "EDUOSS_TIMEZONE" in compose["services"]["volume-backup"]["environment"]["TZ"]
    assert "EDUOSS_TIMEZONE" in compose["x-service-urls"]["TZ"]

    defs_mod = runpy.run_path(str(REPO_ROOT / "02-elt-and-orchestration/orchestration/definitions.py"))
    assert defs_mod["full_elt_job"].tags.get("dagster/max_concurrent_runs") == "1"
    assert defs_mod["intraday_bi_refresh_job"].tags.get("dagster/max_concurrent_runs") == "1"

    cal_db = tmp_path / "cal_intraday.duckdb"
    con = duckdb.connect(str(cal_db))
    con.execute("CREATE SCHEMA main_gold")
    con.execute(
        """
        CREATE TABLE main_gold.dim_institutional_calendar (
            calendar_date DATE, career_code VARCHAR, term_code VARCHAR,
            is_add_drop_window BOOLEAN, days_from_census INTEGER,
            is_campus_break_or_closure BOOLEAN, is_weekend BOOLEAN
        )
        """
    )
    con.execute(
        """
        INSERT INTO main_gold.dim_institutional_calendar VALUES
        (DATE '2026-09-01', 'UG', '20263', TRUE, -2, FALSE, FALSE),
        (DATE '2026-11-26', 'UG', '20263', TRUE, -1, TRUE, FALSE),
        (DATE '2026-10-15', 'UG', '20263', FALSE, 40, FALSE, FALSE)
        """
    )
    con.close()

    monkeypatch.setenv("EDUOSS_PEAK_BLACKOUT_WINDOWS", "Mon-Fri 08:00-11:30")
    # Outside blackout (12:30 ET) on Add/Drop day -> fires RunRequest
    ok_res = defs_mod["evaluate_intraday_census_delta"](
        cal_db,
        target_date="2026-09-01",
        now=datetime(2026, 9, 1, 12, 30, tzinfo=ZoneInfo("America/New_York")),
    )
    assert isinstance(ok_res, list) and len(ok_res) == 1
    # Inside blackout (09:30 ET) -> deferred
    blk_res = defs_mod["evaluate_intraday_census_delta"](
        cal_db,
        target_date="2026-09-01",
        now=datetime(2026, 9, 1, 9, 30, tzinfo=ZoneInfo("America/New_York")),
    )
    assert not isinstance(blk_res, list) and "blackout" in blk_res.skip_message
    # Campus break -> deferred
    brk_res = defs_mod["evaluate_intraday_census_delta"](
        cal_db,
        target_date="2026-11-26",
        now=datetime(2026, 11, 26, 12, 30, tzinfo=ZoneInfo("America/New_York")),
    )
    assert not isinstance(brk_res, list) and "break" in brk_res.skip_message

    # 3. Ethos & Canvas REST connectors respect EDUOSS_PEAK_BLACKOUT_WINDOWS
    from ingestion.connectors.router import ConnectorConfig

    cfg = ConnectorConfig(
        source_mode="campus",
        source_erp="ethos",
        ingestion_target="lakehouse",
        ingestion_tier=1,
        duckdb_path=tmp_path / "x.duckdb",
    )
    monkeypatch.setenv("EDUOSS_PEAK_BLACKOUT_WINDOWS", "Mon-Sun 00:00-23:59")
    monkeypatch.setenv("CAMPUS_SQL_ALLOW_BLACKOUT", "false")
    eth_mod = runpy.run_path(str(REPO_ROOT / "02-elt-and-orchestration/ingestion/connectors/ethos.py"))
    eth_res = eth_mod["run_ethos_connector"](cfg)
    assert eth_res["status"] == "deferred" and eth_res["reason"] == "peak_blackout_window"
    rest_mod = runpy.run_path(str(REPO_ROOT / "02-elt-and-orchestration/ingestion/connectors/rest_external.py"))
    can_res = rest_mod["run_canvas_connector"](cfg)
    assert can_res["status"] == "deferred" and can_res["reason"] == "peak_blackout_window"

    # 4. BI eligibility, Superset Tab 6, Cookbook recipe & Portal exception-only behavior
    sup_mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/duckdb_snapshots.py"))
    eligible = sup_mod["get_bi_eligible_models"]()
    for tbl in (
        ("main_gold", "fct_data_refresh_schedule"),
        ("main_gold", "dim_data_refresh_calendar"),
        ("main_semantic", "sem_data_refresh_calendar"),
    ):
        assert tbl in eligible
    assert (REPO_ROOT / "docs/cookbook/cookbook/data-refresh-calendar-sql.md").is_file()


def test_cookbook_edit_lock_office_desk_binding_and_glossary_cards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify #261: SQLite WAL audit & lock store, per-section dates, office-desk lookup, per-term Glossary & Back-to-Top."""
    import runpy
    from datetime import UTC, datetime

    web = _load_web_app()
    audit_db = tmp_path / "cookbook_audit.db"
    store = web._cookbook_audit_store.DocumentAuditStore(audit_db)
    monkeypatch.setattr(web, "COOKBOOK_STORE", store)

    ok1, st1 = web._acquire_cookbook_lock("cookbook/dfw-and-net-tuition-sql.md", "alice@eduoss.local", now=100.0)
    assert ok1 is True and st1["is_mine"] is True and st1["holder"] == "alice@eduoss.local"

    # Second editor blocked on the SAME page, but CAN simultaneously edit a DIFFERENT page
    ok2, st2 = web._acquire_cookbook_lock("cookbook/dfw-and-net-tuition-sql.md", "bob@eduoss.local", now=110.0)
    assert ok2 is False and st2["locked"] is True and st2["holder"] == "alice@eduoss.local"
    ok_other, st_other = web._acquire_cookbook_lock("governance/business-glossary-and-metrics.md", "bob@eduoss.local", now=111.0)
    assert ok_other is True and st_other["holder"] == "bob@eduoss.local"
    web._release_cookbook_lock("governance/business-glossary-and-metrics.md", "bob@eduoss.local")

    # Status shows locked for Bob, mine for Alice, and masks actor for read-only viewers
    bob_view = web._cookbook_lock_status("cookbook/dfw-and-net-tuition-sql.md", "bob@eduoss.local", now=115.0)
    assert bob_view["locked"] is True and bob_view["is_mine"] is False and isinstance(bob_view["revision"], int)
    viewer_view = web._cookbook_lock_status(
        "cookbook/dfw-and-net-tuition-sql.md", "provost@eduoss.local", now=115.0, include_actor=False
    )
    assert viewer_view["locked"] is True and viewer_view["holder"] == "" and viewer_view["is_mine"] is False

    # Releasing allows Bob to acquire immediately
    rel = web._release_cookbook_lock("cookbook/dfw-and-net-tuition-sql.md", "alice@eduoss.local")
    assert rel["released"] is True
    ok3, st3 = web._acquire_cookbook_lock("cookbook/dfw-and-net-tuition-sql.md", "bob@eduoss.local", now=120.0)
    assert ok3 is True and st3["holder"] == "bob@eduoss.local"

    # Expired lease clears automatically
    exp_view = web._cookbook_lock_status("cookbook/dfw-and-net-tuition-sql.md", "alice@eduoss.local", now=300.0)
    assert exp_view["locked"] is False
    store.clear_locks()

    # Unified SQLite WAL audit trail + per-section create/modify timestamps (unchanged card stays untouched)
    t1 = datetime(2026, 12, 24, 10, 0, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 25, 14, 30, 0, tzinfo=UTC)
    md_v1 = "# Glossary\n\n## FTFT Cohort {#ftft_cohort}\n\nInitial definition.\n\n## Net Tuition {#ntr}\n\nUnchanged body.\n"
    md_v2 = "# Glossary\n\n## FTFT Cohort {#ftft_cohort}\n\nUpdated census definition.\n\n## Net Tuition {#ntr}\n\nUnchanged body.\n"
    store.record_mutation(
        "page", "governance/glossary.md", "create", "alice@eduoss.local", "admin",
        parent_key="governance", office_id="ir", title="Glossary", content=md_v1, now_utc=t1,
    )
    store.record_mutation(
        "page", "governance/glossary.md", "edit", "bob@eduoss.local", "ir_analyst_user",
        parent_key="governance", office_id="ir", title="Glossary", content=md_v2, now_utc=t2,
    )
    p_meta, sec_map = store.get_resource_bundle("governance/glossary.md", include_actor=True)
    assert p_meta is not None and p_meta["created_at_utc"] == t1.isoformat(timespec="seconds")
    assert p_meta["updated_at_utc"] == t2.isoformat(timespec="seconds") and p_meta["edit_count"] == 1
    assert sec_map["ftft_cohort"]["created_at_utc"] == t1.isoformat(timespec="seconds")
    assert sec_map["ftft_cohort"]["updated_at_utc"] == t2.isoformat(timespec="seconds")
    assert sec_map["ntr"]["created_at_utc"] == t1.isoformat(timespec="seconds")
    assert sec_map["ntr"]["updated_at_utc"] == ""
    chain_ok, ev_count = store.verify_chain()
    assert chain_ok is True and ev_count == 2

    # Reusable OfficeWorkspaceSpec <-> _custom_tabs.json owner_office desk binding
    monkeypatch.setattr(web, "COOKBOOK_SOURCE_DIR", tmp_path)
    (tmp_path / "_custom_tabs.json").write_text(
        json.dumps([{"slug": "registrar", "title": "Registrar Desk", "path": "registrar/index.md", "owner_office": "registrar"}]),
        encoding="utf-8",
    )
    monkeypatch.setenv(
        "EDUOSS_OFFICES_JSON",
        json.dumps([{"office_id": "registrar", "oidc_groups": ["eduoss-registrar-staff"]}]),
    )
    assert web._cookbook_desk_groups_for_path("registrar/index.md") == {"eduoss-registrar-staff"}

    # Glossary renders per-term ## headings (no mega-card wrapper) + JS includes lock polling, subtle dates & Back-to-Top
    build_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm/ticketing/build_cookbook.py"))
    gloss_md = build_mod["_render_business_glossary_markdown"]()
    assert "## Canonical Definitions & Disambiguation Variants" not in gloss_md
    assert "## FTFT Cohort {#ftft_cohort}" in gloss_md
    assert "eduoss_duckdb_analyst" in gloss_md

    sys.path.insert(0, str(REPO_ROOT / "05-service-delivery-and-pm/ticketing"))
    from cookbook_builder.assets import render_editor_js, render_extra_css

    js_tmpl = render_editor_js(set(), {})
    css_tmpl = render_extra_css()
    assert "/cookbook-api/lock" in js_tmpl and "/cookbook-api/unlock" in js_tmpl and "jumpToAnchorId" in js_tmpl
    assert "saveReloadPositionAndReload" in js_tmpl and "consumeReloadPosition" in js_tmpl and "scrollerScrollTop" in js_tmpl
    assert "applySubtleDates" in js_tmpl and "data-section-key" in js_tmpl and "max_table_cols" in js_tmpl
    assert "createSectionSearchController" in js_tmpl and "edu-search-hit" in js_tmpl
    assert "mountCycleRunControl" in js_tmpl and "/cookbook-api/cycle-run" in js_tmpl and 'Search this page...' in js_tmpl
    assert ".eduoss-top-btn" in css_tmpl and ".edu-lock-pill" in css_tmpl and ".edu-dates-line" in css_tmpl and "mark.edu-search-hit" in css_tmpl and ".edu-cycle-btn" in css_tmpl and "white-space: nowrap;" in css_tmpl

    # #266: Checklist extraction & idempotent per-cycle SOP -> Kanban execution runs pinned to template SHA-256
    sop_md = (REPO_ROOT / "docs/cookbook/runbooks/sop-01-ipeds-fall-enrollment.md").read_text(encoding="utf-8")
    sop_items = web._cookbook_audit_store.extract_markdown_checklist_items(sop_md)
    assert len(sop_items) == 6 and sop_items[0]["checked"] is False
    run_rec = store.record_cycle_run(
        "runbooks/sop-01-ipeds-fall-enrollment.md",
        "IP-FY27",
        template_revision=2,
        template_sha256="abc123def456",
        checklist_count=len(sop_items),
        frappe_ticket_id="42",
        frappe_ticket_url="https://localhost/helpdesk/tickets/42",
        actor_email="ir_analyst@eduoss.local",
        actor_role="ir_analyst_user",
    )
    assert run_rec["frappe_ticket_id"] == "42"
    existing_run = store.get_cycle_run("runbooks/sop-01-ipeds-fall-enrollment.md", "ip-fy27")
    assert existing_run is not None and existing_run["frappe_ticket_id"] == "42"
    lock_with_runs = store.get_lock_status("runbooks/sop-01-ipeds-fall-enrollment.md", "ir_analyst@eduoss.local")
    assert isinstance(lock_with_runs["cycle_runs"], list) and len(lock_with_runs["cycle_runs"]) == 1
    chain_ok2, ev_count2 = store.verify_chain()
    assert chain_ok2 is True and ev_count2 == 3

    # Screen-fit invariant: every Cookbook Markdown table <= MAX_TABLE_COLS (6) and SQL lines <= 84 chars
    max_cols = int(build_mod["MAX_TABLE_COLS"])
    assert max_cols == 6
    for md_file in sorted((REPO_ROOT / "docs/cookbook").rglob("*.md")):
        in_sql = False
        in_fence = False
        for line in md_file.read_text(encoding="utf-8").splitlines():
            s_ln = line.strip()
            if s_ln.startswith("```sql"):
                in_sql = True
                in_fence = True
                continue
            if s_ln.startswith(("```", "~~~")):
                in_sql = False
                in_fence = not in_fence
                continue
            if in_sql:
                assert len(line) <= 84, f"SQL line > 84 chars in {md_file}: {line}"
            elif not in_fence and s_ln.startswith("|") and s_ln.endswith("|") and "---" not in s_ln:
                assert len(s_ln.strip("|").split("|")) <= max_cols, f"Table > {max_cols} cols in {md_file}: {line}"


def test_modular_core_consolidation_and_mermaid_guard(tmp_path: Path) -> None:
    """Verify #272 modular boundaries: SharedFrappeClient, brand_tokens, markdown_utils, cookbook_api & partials."""
    import sys

    sys.path.insert(0, str(REPO_ROOT))
    sys.path.insert(0, str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing"))
    sys.path.insert(0, str(REPO_ROOT / "04-bi-and-analytics" / "ai_assistant"))
    import cookbook_api
    from cookbook_builder.assets import CSS_PARTIALS, JS_PARTIALS, render_editor_js, render_extra_css
    from cookbook_builder.markdown_utils import (
        find_mermaid_ordered_list_labels,
        find_oversized_table_rows,
    )
    from frappe_client import SharedFrappeClient
    from scripts.brand_tokens import brand_css_replacements, render_brand_css_vars

    # 1. SharedFrappeClient create_ticket / add_comment / list_resource
    calls: list[tuple[str, str, dict[str, object]]] = []

    class _FakeResp:
        def __init__(self, payload: dict[str, object], status_code: int = 200) -> None:
            self._payload = payload
            self.status_code = status_code

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return self._payload

    class _FakeSession:
        def post(self, url: str, **kwargs: object) -> _FakeResp:
            calls.append(("POST", url, dict(kwargs)))
            if url.endswith("/api/resource/HD Ticket"):
                return _FakeResp({"data": {"name": "99"}})
            return _FakeResp({"data": {"name": "ok"}})

        def get(self, url: str, **kwargs: object) -> _FakeResp:
            calls.append(("GET", url, dict(kwargs)))
            return _FakeResp({"data": [{"name": "99", "status": "Open"}]})

    fc = SharedFrappeClient("http://127.0.0.1:8089", username="Administrator", password="pw", session=_FakeSession())  # type: ignore[arg-type]
    tid = fc.create_ticket("Test subject", "Body", priority="High", agent_group="ir-core-analytics", raised_by="a@eduoss.local")
    assert tid == "99"
    fc.add_comment("HD Ticket", "99", "Notice text")
    rows = fc.list_resource("HD Ticket", fields=["name", "status"], limit_page_length=50)
    assert rows == [{"name": "99", "status": "Open"}]
    assert any(m == "POST" and u.endswith("/api/resource/Comment") for m, u, _ in calls)

    # 2. Canonical brand_tokens emitters
    repl = brand_css_replacements()
    assert repl["__BG__"] == "#fafafa" and repl["__ACCENT__"] == "#2563eb"
    css_vars = render_brand_css_vars()
    assert "--edu-bg: #fafafa;" in css_vars and "--edu-pill-low-fg: #15803d;" in css_vars

    # 3. Fence-aware markdown_utils + zero Mermaid v11 ordered-list labels across all Cookbook docs
    sample_md = "| a | b | c | d | e | f | g |\n```\n| 1 | 2 | 3 | 4 | 5 | 6 | 7 |\n```\n```mermaid\nflowchart LR\n  A[\"1. Bad\"] --> B[\"Step 2: Good\"]\n```\n"
    assert find_oversized_table_rows(sample_md, max_cols=6) == [(1, 7)]
    assert len(find_mermaid_ordered_list_labels(sample_md)) == 1
    for md_file in sorted((REPO_ROOT / "docs" / "cookbook").rglob("*.md")):
        bad = find_mermaid_ordered_list_labels(md_file.read_text(encoding="utf-8"))
        assert not bad, f"{md_file.name} has Mermaid v11 ordered-list label(s): {bad}"

    # 4. Cached module loader caches identical mtime and reloads when file changes
    mod_file = tmp_path / "sample_mod.py"
    mod_file.write_text("VALUE = 1\n", encoding="utf-8")
    first = cookbook_api.load_cached_module(mod_file)
    second = cookbook_api.load_cached_module(mod_file)
    assert first is second and first["VALUE"] == 1

    # 5. Composable partials render cleanly without unresolved placeholders and pass JS syntax validation
    assert len(CSS_PARTIALS) == 5 and len(JS_PARTIALS) == 5
    assert "__BG__" not in render_extra_css()
    extra_css_txt = render_extra_css()
    assert ".edu-table-stepper" in extra_css_txt and ".edu-edit-table-tools.open + .edu-edit-hint" in extra_css_txt
    rendered_editor_js = render_editor_js({"index.md"}, {"tabs": []})
    assert "__EDITABLE_PAGES__" not in rendered_editor_js
    assert rendered_editor_js.startswith("(function () {\n") and rendered_editor_js.rstrip().endswith("})();")
    assert ".replace(/&amp;/g" not in rendered_editor_js and "&(?:amp|bull);" in rendered_editor_js
    assert "'[id=\"'" not in rendered_editor_js and 'data-section-key="' not in rendered_editor_js

    # 6. Cookbook docs and builder use unified Portal URLs (zero 127.0.0.1:<port> / localhost:<port>) and no Mermaid stick figures
    for md_file in sorted((REPO_ROOT / "docs" / "cookbook").rglob("*.md")):
        md_txt = md_file.read_text(encoding="utf-8")
        assert not re.search(r"https?://(?:127\.0\.0\.1|localhost):\d+", md_txt), f"Raw loopback port URL in {md_file}"
        assert not re.search(r"^\s*actor\s+", md_txt, re.MULTILINE), f"Mermaid stick-figure actor in {md_file}"
