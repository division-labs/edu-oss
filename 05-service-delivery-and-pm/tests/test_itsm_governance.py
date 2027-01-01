"""Verification tests for Phase 5 ITSM schemas, Dagster quarantine routing, and Scrumban roadmap."""

from __future__ import annotations

import runpy
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_intake_schemas_complete_and_dual_track() -> None:
    router = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing" / "frappe_webhook_router.py"))
    cfg = router["load_intake_config"]()

    assert set(cfg["sla_tiers"].keys()) == {"P1_Critical", "P2_Urgent", "P3_Standard", "P4_Strategic"}
    form_ids = {f["id"] for f in cfg["intake_forms"]}
    assert form_ids == {
        "ad_hoc_data_request",
        "dashboard_access_or_bug",
        "external_institutional_survey",
        "campus_human_subjects_survey",
        "strategic_project_proposal",
    }

    ext_survey = next(f for f in cfg["intake_forms"] if f["id"] == "external_institutional_survey")
    campus_survey = next(f for f in cfg["intake_forms"] if f["id"] == "campus_human_subjects_survey")
    assert ext_survey["contact_cooldown_exempt"] is True
    assert "irb_protocol_verification" in campus_survey["automated_governance_checks"]


def test_quarantine_webhook_routing() -> None:
    router = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing" / "frappe_webhook_router.py"))
    route_fn = router["route_quarantine_alert"]
    tbl_map_fn = router["build_quarantine_table_alert_map"]
    schema_fn = router["load_intake_schema"]

    schema = schema_fn()
    assert schema.default_queue == "admin"

    census_ticket = route_fn("CENSUS_CONTROL_RECONCILIATION_VARIANCE", "Term 20253 delta = 3")
    assert census_ticket["priority"] == "P2_Urgent"
    assert census_ticket["assigned_steward"] == "IR_Director"
    assert census_ticket["dual_control_required"] is True

    fund_ticket = route_fn("UNMAPPED_FUND_CODE", "Unknown fund INST-NEW-9999")
    assert fund_ticket["priority"] == "P3_Standard"
    assert fund_ticket["assigned_steward"] == "Financial_Aid_Director"

    tbl_map = tbl_map_fn()
    assert tbl_map["quarantine_unmapped_programs"] == "UNMAPPED_PROGRAM_CODE"
    assert tbl_map["quarantine_orphan_aid"] == "UNMAPPED_FUND_CODE"
    assert tbl_map["quarantine_unmapped_cip_codes"] == "UNMAPPED_CIP_CODE"

    job_fail = route_fn("JOB_FAILURE_CUSTOM_TRANSFER_JOB", "DuckDB OOM")
    assert job_fail["priority"] == "P1_Critical" and job_fail["queue"] == "ir-core-analytics"
    assert "Dagster Job Failure" in job_fail["subject"]
    assert job_fail["runbook"] == "Dagster-Sensors.md"

    ml_drift = route_fn("ML_RETENTION_DRIFT", "PSI=0.31")
    assert ml_drift["priority"] == "P2_Urgent" and ml_drift["queue"] == "ir-core-analytics"
    assert "ML Drift Alert" in ml_drift["subject"]

    custom_steward = route_fn("CUSTOM_QUARANTINE_VIEW", "4 rows", fallback_steward="Financial_Aid_Director")
    assert custom_steward["assigned_steward"] == "Financial_Aid_Director"
    assert custom_steward["queue"] == "ir-steward-finaid"

    unknown_fallback = route_fn("COMPLETELY_UNMAPPED_ALERT", "1 row")
    assert unknown_fallback["assigned_steward"] == "admin" and unknown_fallback["queue"] == "admin"

    sensors_src = (REPO_ROOT / "02-elt-and-orchestration" / "orchestration" / "sensors.py").read_text(encoding="utf-8")
    assert '"ir-core-analytics"' not in sensors_src and "_known_alert_codes" not in sensors_src


def test_scrumban_roadmap_epics_stories_and_wip_limit() -> None:
    roadmap = (REPO_ROOT / "05-service-delivery-and-pm" / "roadmap" / "campus_source_onboarding_roadmap.md").read_text(
        encoding="utf-8"
    )
    assert "WIP Limit: 2/analyst" in roadmap
    for epic_num in range(1, 5):
        assert f"### Epic {epic_num}:" in roadmap
    for story_num in range(1, 17):
        assert f"{story_num}. **ONB-" in roadmap


def test_public_url_parity_and_prod_cookbook_route(monkeypatch: pytest.MonkeyPatch) -> None:
    import yaml

    prod_compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    cb_svc = prod_compose["services"]["cookbook"]
    assert cb_svc["build"]["dockerfile"] == "deploy/cookbook.Dockerfile"
    assert not cb_svc.get("ports")

    cookbook_dockerfile = (REPO_ROOT / "deploy/cookbook.Dockerfile").read_text(encoding="utf-8")
    assert "nginxinc/nginx-unprivileged:1.27-alpine" in cookbook_dockerfile

    caddy = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    assert "handle_path /cookbook/*" in caddy
    assert "reverse_proxy cookbook:8080" in caddy

    monkeypatch.setenv("COOKBOOK_PUBLIC_URL", "https://data.university.edu/cookbook")
    monkeypatch.setenv("DAGSTER_PUBLIC_URL", "https://data.university.edu/dagster")
    monkeypatch.setenv("OPENMETADATA_PUBLIC_URL", "https://data.university.edu/governance")
    monkeypatch.setenv("SUPERSET_PUBLIC_URL", "https://data.university.edu/superset")
    monkeypatch.setenv("FRAPPE_PUBLIC_URL", "https://data.university.edu/helpdesk")

    mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py"))
    urls = mod["resolve_public_urls"]()
    assert urls["cookbook"] == "https://data.university.edu/cookbook"
    assert urls["dagster"] == "https://data.university.edu/dagster"
    assert urls["openmetadata"] == "https://data.university.edu/governance"
    assert urls["superset"] == "https://data.university.edu/superset"
    assert urls["frappe"] == "https://data.university.edu/helpdesk"


def test_survey_calendar_guard_detects_cooldown_and_break_conflicts(tmp_path: Path) -> None:
    guard = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm/ticketing/survey_calendar_guard.py"))
    check_fn = guard["check_survey_window_conflicts"]
    missing_db = tmp_path / "no_warehouse.duckdb"

    # Overlaps CAMPUS_CLIMATE 30-day cooldown window (Jan 20 - Feb 10 + 30d -> Mar 12)
    res_cd = check_fn(
        "BELONGING_PULSE",
        "2026-02-20",
        "2026-03-05",
        cooldown_window_days=30,
        duckdb_path=missing_db,
    )
    assert res_cd["is_approved"] is False
    assert any(c["conflict_type"] == "SURVEY_COOLDOWN_COLLISION" for c in res_cd["conflicts"])

    # Overlaps floating NTH_WEEKDAY Thanksgiving break in 2026 (4th Thu Nov = Nov 26-29)
    res_brk = check_fn(
        "AUTUMN_CHECKIN",
        "2026-11-26",
        "2026-11-28",
        cooldown_window_days=30,
        duckdb_path=missing_db,
    )
    assert res_brk["is_approved"] is False
    assert any(c["conflict_type"] == "CAMPUS_BREAK_OVERLAP" for c in res_brk["conflicts"])

    # Overlaps TERM_RELATIVE SRV_FALL_FIRST_YEAR (Fall 2026 CENSUS+14..+32 + 30d cooldown) without DuckDB
    res_term_srv = check_fn(
        "FALL_CLIMATE_CHECK",
        "2026-10-12",
        "2026-10-20",
        cooldown_window_days=30,
        duckdb_path=missing_db,
    )
    assert res_term_srv["is_approved"] is False
    assert any(c["event_id"] == "SRV_FALL_FIRST_YEAR" and c["conflict_type"] == "SURVEY_COOLDOWN_COLLISION" for c in res_term_srv["conflicts"])

    # Overlaps TERM_RELATIVE BRK_SPRING_BREAK (Spring 2026 MIDTERM+5..+11) without DuckDB
    res_term_brk = check_fn(
        "SPRING_CHECK",
        "2026-03-11",
        "2026-03-13",
        cooldown_window_days=30,
        duckdb_path=missing_db,
    )
    assert res_term_brk["is_approved"] is False
    assert any(c["event_id"] == "BRK_SPRING_BREAK" and c["conflict_type"] == "CAMPUS_BREAK_OVERLAP" for c in res_term_brk["conflicts"])

    # Clean July window outside active surveys, 30-day cooldowns, and breaks
    res_ok = check_fn(
        "SUMMER_ORIENTATION",
        "2026-07-10",
        "2026-07-20",
        cooldown_window_days=30,
        duckdb_path=missing_db,
    )
    assert res_ok["is_approved"] is True
    assert res_ok["conflict_count"] == 0

    with pytest.raises(ValueError, match="cooldown_window_days >= 30"):
        check_fn("BAD_SURVEY", "2026-07-10", "2026-07-20", cooldown_window_days=14, duckdb_path=missing_db)


def test_build_cookbook_writes_every_editable_and_nav_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import re

    cb_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm/ticketing/build_cookbook.py"))
    # Redirect temporary staging write target into tmp_path while reading real repo sources
    tmp_cb = tmp_path / "cookbook"
    monkeypatch.setitem(cb_mod["__builtins__"] if isinstance(cb_mod["__builtins__"], dict) else {}, "__never__", None)
    orig_docs = cb_mod["_write_pages"].__globals__["DOCS_DIR"]
    orig_cb = cb_mod["_write_pages"].__globals__["COOKBOOK_DIR"]
    cb_mod["_write_pages"].__globals__["COOKBOOK_DIR"] = tmp_cb
    cb_mod["_write_pages"].__globals__["DOCS_DIR"] = tmp_cb / "docs"
    try:
        cb_mod["_write_pages"]()
        for rel in cb_mod["EDITABLE_COOKBOOK_PAGES"]:
            assert (tmp_cb / "docs" / rel).is_file(), f"Editable cookbook page missing from DOCS_DIR: {rel}"
        toml_txt = (tmp_cb / "zensical.toml").read_text(encoding="utf-8")
        for md_rel in re.findall(r'=\s*"([^"]+\.md)"', toml_txt):
            assert (tmp_cb / "docs" / md_rel).is_file(), f"Nav page missing from DOCS_DIR: {md_rel}"
    finally:
        cb_mod["_write_pages"].__globals__["COOKBOOK_DIR"] = orig_cb
        cb_mod["_write_pages"].__globals__["DOCS_DIR"] = orig_docs


def test_m051_05_frappe_email_to_ticket_mailpit_and_campus_transition() -> None:
    """Verify #148 Frappe Email-to-Ticket, Mailpit demo sandbox, FERPA intake guard & standup rejection."""
    import yaml
    from pydantic import ValidationError

    # 1. configure_email.py dry-run resolves Mailpit POP3/SMTP and campus IMAP/STARTTLS/OAuth cleanly
    em_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm/ticketing/configure_email.py"))
    demo_res = em_mod["apply_frappe_email_config"](
        env_map={"EDUOSS_EMAIL_MODE": "mailpit_demo"},
        dry_run=True,
    )
    assert demo_res["dry_run"] is True and demo_res["mode"] == "mailpit_demo"
    assert demo_res["email_account"]["append_to"] == "HD Ticket"
    assert demo_res["email_account"]["email_id"] == "ir-helpdesk@eduoss.local"
    assert demo_res["email_account"]["incoming_port"] == "1110"
    assert demo_res["email_account"]["use_imap"] == 0

    campus_res = em_mod["apply_frappe_email_config"](
        env_map={
            "EDUOSS_EMAIL_MODE": "campus_relay",
            "EMAIL_INTAKE_ADDRESS": "ir-helpdesk@university.edu",
            "EMAIL_AUTH_METHOD": "OAuth",
            "EMAIL_CONNECTED_APP": "m365-exchange-oauth",
        },
        dry_run=True,
    )
    assert campus_res["email_account"]["use_imap"] == 1
    assert campus_res["email_account"]["incoming_port"] == "993"
    assert campus_res["email_account"]["smtp_port"] == "587"
    assert campus_res["email_account"]["connected_app"] == "m365-exchange-oauth"

    # 2. Inbound FERPA/PII & risky-attachment screening flags SSN/transcripts/CSVs
    safe_chk = em_mod["assess_inbound_email_ferpa_risk"](
        "Need Fall enrollment summary by campus",
        "Could IR provide aggregated Fall census counts?",
        ["summary.pdf"],
    )
    assert safe_chk["flagged"] is False
    risky_chk = em_mod["assess_inbound_email_ferpa_risk"](
        "Student transcript SSN lookup",
        "Please check student 123-45-6789 transcript.",
        ["roster.csv"],
    )
    assert risky_chk["flagged"] is True
    assert "ssn_pattern" in risky_chk["reasons"]
    assert "attachment_ext:.csv" in risky_chk["reasons"]
    assert "FERPA / GLBA INTAKE NOTICE" in risky_chk["warning_banner"]

    # 3. Compose mailpit --profile mail-demo & Caddy /mail/* Admin/Analyst RBAC
    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    mp = compose["services"]["mailpit"]
    assert mp["profiles"] == ["mail-demo"]
    assert "@sha256:" in mp["image"]
    assert mp["networks"] == ["eduoss_data_internal"]
    assert "MP_WEBROOT" in str(mp["command"]) or "/mail" in str(mp["command"])

    caddy = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    assert "handle /mail/*" in caddy and "reverse_proxy mailpit:8025" in caddy
    sub_caddy = (REPO_ROOT / "deploy/Caddyfile.subdomains").read_text(encoding="utf-8")
    assert "mail.{$EDUOSS_DOMAIN:eduoss.local}" in sub_caddy

    # 4. provision_schema & validate_env forbid mailpit_demo / mail-demo in production/standup
    prov_mod = runpy.run_path(str(REPO_ROOT / "eduoss/contracts/provision.py"))
    with pytest.raises(ValidationError, match="mailpit_demo"):
        prov_mod["EduossProvisionConfig"](
            mode="sandbox",
            security_profile="standup",
            runtime={"profiles": ["admin", "ide"]},
            identity={"allowed_email_domains": ["university.edu"]},
            email={"mode": "mailpit_demo"},
        )

    val_mod = runpy.run_path(str(REPO_ROOT / "eduoss/ops/validate_env.py"))
    with pytest.raises(ValidationError, match="mailpit_demo"):
        val_mod["validate_environment"](
            {
                "EDUOSS_ENV": "production",
                "EDUOSS_SECURITY_PROFILE": "standup",
                "EDUOSS_EMAIL_MODE": "mailpit_demo",
                "SIS_POSTGRES_PASSWORD": "Prod_Pg_Strong_Pass_2026!",
                "MINIO_ROOT_PASSWORD": "Prod_Minio_Strong_2026!",
                "SUPERSET_SECRET_KEY": "Prod_Superset_Key_2026!",
                "SUPERSET_PASSWORD": "Prod_Superset_Adm_2026!",
                "SUPERSET_DB_PASSWORD": "Prod_Superset_Db_2026!",
                "FRAPPE_PASSWORD": "Prod_Frappe_Adm_2026!",
                "OM_DB_PASSWORD": "Prod_OM_Mysql_Pw_2026!",
                "TABULARIS_WEB_PROXY_SECRET": "Prod_Tabularis_Proxy_Secret_2026!",
                "TABULARIS_SECRET_KEY": "Prod_Tabularis_Key_2026!",
                "BACKUP_GPG_PASSPHRASE": "Prod_Backup_Gpg_Pass_2026!",
                "OIDC_ISSUER_URL": "https://sso.university.edu/realms/eduoss",
                "OIDC_CLIENT_ID": "eduoss-portal",
                "OIDC_CLIENT_SECRET": "Prod_Oidc_Secret_2026!",
                "OAUTH2_PROXY_COOKIE_SECRET": "UHJvZF9Db29raWVfU2VjcmV0XzMyX0J5dGVzXzEyMzQ=",
            }
        )


def test_m051_06_full_platform_domain_email_and_transition_standup(tmp_path: Path) -> None:
    """Verify #149 unified domain/subdomain URLs, platform SMTP relay, Mailpit purge & transition-standup."""
    import json

    prov_mod = runpy.run_path(str(REPO_ROOT / "eduoss/contracts/provision.py"))
    tr_mod = runpy.run_path(str(REPO_ROOT / "eduoss/ops/transition_standup.py"))

    # 1. Subdomain & path routing derive all *_PUBLIC_URL, OIDC callbacks, Tabularis CORS & platform SMTP relay cleanly
    cfg_sub = prov_mod["EduossProvisionConfig"](
        mode="production",
        security_profile="standup",
        source_mode="campus",
        domain="data.university.edu",
        ingress_mode="caddy_acme",
        tls_mode="ir-ops@university.edu",
        acme_email="ir-ops@university.edu",
        runtime={"profiles": ["admin", "ide", "ml"]},
        identity={
            "issuer_url": "https://sso.university.edu/realms/eduoss",
            "allowed_email_domains": ["university.edu"],
        },
        email={
            "mode": "campus_relay",
            "intake_address": "ir-helpdesk@university.edu",
            "smtp_host": "smtp.university.edu",
            "smtp_port": 587,
            "smtp_use_starttls": True,
        },
        network={"routing_mode": "subdomain"},
        campuses=[
            {
                "campus_code": "MAIN",
                "campus_name": "Main Campus",
                "ipeds_unitid": "204796",
                "opeid": "00309000",
                "is_main_campus": True,
            }
        ],
        systems=[
            {
                "system_id": "banner-sis",
                "system_role": "sis_erp",
                "vendor": "banner",
                "enabled": True,
            }
        ],
    )
    ov = prov_mod["provision_to_env_overrides"](cfg_sub)
    assert ov["SUPERSET_PUBLIC_URL"] == "https://superset.data.university.edu"
    assert ov["OAUTH2_PROXY_REDIRECT_URL"] == "https://auth.data.university.edu/oauth2/callback"
    assert ov["OAUTH2_PROXY_COOKIE_DOMAINS"] == ".data.university.edu"
    assert ov["OM_PRINCIPAL_DOMAIN"] == "university.edu"
    assert ov["SMTP_HOST"] == "smtp.university.edu" and ov["MAIL_FROM"] == "ir-helpdesk@university.edu"
    assert ov["ALERT_MODE"] == "live"

    # 2. Superset SMTP config & Dagster shadow/SMTP alert wiring
    sup_src = (REPO_ROOT / "04-bi-and-analytics/superset/superset_config.py").read_text(encoding="utf-8")
    assert "SMTP_MAIL_FROM" in sup_src and '"ALERT_REPORTS"' in sup_src
    dag_src = (REPO_ROOT / "02-elt-and-orchestration/orchestration/sensors.py").read_text(encoding="utf-8")
    assert "ALERT_MODE" in dag_src and "smtplib" in dag_src

    # 3. transition_standup dry-run + live env/checklist promotion + Mailpit purge
    cfg_path = tmp_path / "standup.provision.json"
    cfg_path.write_text(json.dumps(cfg_sub.model_dump(by_alias=True)), encoding="utf-8")
    dry = tr_mod["transition_standup"](config_path=cfg_path, repo_root=tmp_path, dry_run=True)
    assert dry["dry_run"] is True and dry["passed"] is True
    assert dry["domain"] == "data.university.edu"
    assert "https://superset.data.university.edu/oauth-authorized/eduoss_oidc" in dry["checklist"]["oidc_redirect_uris"]

    (tmp_path / "02-elt-and-orchestration/university_analytics/seeds").mkdir(parents=True)
    (tmp_path / "data/exports").mkdir(parents=True)
    env_file = tmp_path / ".env"
    env_file.write_text("SOURCE_MODE=synthetic\nEDUOSS_DOMAIN=localhost\n", encoding="utf-8")

    # Also test purge_synthetic_data invokes mailpit_purger cleanly
    init_mod = runpy.run_path(str(REPO_ROOT / "eduoss/ops/init_campus.py"))
    purge_res = init_mod["purge_synthetic_data"](
        repo_root=tmp_path,
        dry_run=True,
        pg_truncator=lambda _e, _d: "dry_run",
        minio_purger=lambda _e, _d: {"lakehouse-gold": 0},
        frappe_purger=lambda _e, _d: {"status": "dry_run", "deleted": 0},
        mailpit_purger=lambda _e, _d: {"status": "dry_run", "deleted": 3},
    )
    assert purge_res["mailpit_status"]["deleted"] == 3


def test_audit_cookbook_traversal_xss_atomic_swap_and_cooldown_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify #219 Cookbook manifests containment, href XSS filter, atomic site swap, and 30d cooldown boundary."""
    import json

    man_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm/ticketing/cookbook_builder/manifests.py"))
    tabs_f = tmp_path / "_custom_tabs.json"
    pages_f = tmp_path / "_custom_pages.json"
    pages_f.write_text(
        json.dumps(
            [
                {"section": "cookbook", "path": "cookbook/../../secret.md", "title": "Traversal"},
                {"section": "cookbook", "path": "cookbook/valid-note.md", "title": "Valid"},
            ]
        ),
        encoding="utf-8",
    )
    loaded = man_mod["load_custom_pages"](pages_f, tabs_f)
    assert [p["path"] for p in loaded] == ["cookbook/valid-note.md"]

    assets_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm/ticketing/cookbook_builder/assets.py"))
    rendered_js = assets_mod["render_editor_js"]({"cookbook/index.md"}, {"tabs": []})
    assert "function sanitizeHref(" in rendered_js
    assert "sanitizeHref(url)" in rendered_js

    site_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm/ticketing/cookbook_builder/site.py"))
    cb_dir = tmp_path / "cb"
    cb_dir.mkdir()
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    live_site = tmp_path / "live_site"
    live_site.mkdir()
    (live_site / "index.html").write_text("<html>old</html>", encoding="utf-8")

    monkeypatch.setattr(site_mod["subprocess"], "run", lambda *_a, **_kw: None)
    with pytest.raises(RuntimeError, match="index.html"):
        site_mod["build_cookbook_site"](
            write_pages_fn=lambda: 1,
            cookbook_dir=cb_dir,
            site_dir=live_site,
            cookbook_source_dir=src_dir,
            repo_root=tmp_path,
            urls={"cookbook": "https://localhost/cookbook"},
            force=True,
        )
    assert (live_site / "index.html").read_text(encoding="utf-8") == "<html>old</html>"

    # Exact 30-day post-survey cooldown boundary (ends 2026-02-10 -> cooldown through 2026-03-12)
    guard = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm/ticketing/survey_calendar_guard.py"))
    check_fn = guard["check_survey_window_conflicts"]
    missing_db = tmp_path / "none.duckdb"
    custom_seed = tmp_path / "events.csv"
    custom_seed.write_text(
        "event_id,event_category,event_name,event_owner,instrument_code,calendar_system,campus_code,career_code,"
        "rule_type,fixed_start_date,fixed_end_date,start_month,start_day,end_month,end_day,year_crosses,"
        "weekday_iso,nth_occurrence,duration_days,anchor_term_season,anchor_milestone,offset_start_days,"
        "offset_end_days,cooldown_days,effective_from_year,effective_to_year,is_active,accreditation_ref,notes\n"
        "SRV_TEST,SURVEY_IRB,Test Survey,IR_Director,SRV_TEST,*,*,*,FIXED_DATE,2026-01-20,2026-02-10,,,,,,,,,,,,,"
        "30,,,true,,\n",
        encoding="utf-8",
    )
    day30 = check_fn(
        "BOUNDARY_CHECK",
        "2026-03-12",
        "2026-03-15",
        cooldown_window_days=30,
        duckdb_path=missing_db,
        seed_path=custom_seed,
    )
    assert day30["is_approved"] is False
    day31 = check_fn(
        "BOUNDARY_CHECK",
        "2026-03-13",
        "2026-03-16",
        cooldown_window_days=30,
        duckdb_path=missing_db,
        seed_path=custom_seed,
    )
    assert day31["is_approved"] is True


def test_frappe_hub_workspace_grid_and_workspace_manager_roles() -> None:
    """Verify EduOSS Hub separates shortcuts/KPIs/charts with col=12 headers and grants Workspace Manager."""
    import json

    src = (REPO_ROOT / "05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py").read_text(encoding="utf-8")
    assert '{"role": "Workspace Manager"}' in src
    start = src.index('ws_content = (')
    end = src.index('portal_shortcut_url =', start)
    ns: dict[str, str] = {}
    exec(src[start:end], {}, ns)
    blocks = json.loads(ns["ws_content"])
    types = [b["type"] for b in blocks]
    first_nc = types.index("number_card")
    first_ch = types.index("chart")
    assert blocks[first_nc - 1]["type"] == "header" and blocks[first_nc - 1]["data"]["col"] == 12
    assert blocks[first_ch - 1]["type"] == "header" and blocks[first_ch - 1]["data"]["col"] == 12
    assert sum(b["data"]["col"] for b in blocks if b["type"] == "number_card") == 12
    assert [b["data"]["col"] for b in blocks if b["type"] == "chart"] == [6, 6, 6, 6]

    # Page Brief drawer collapses only the leading header blockquote, never standalone admonitions
    page_rt = (
        REPO_ROOT / "05-service-delivery-and-pm/ticketing/cookbook_builder/templates/js/05_page_runtime.js"
    ).read_text(encoding="utf-8")
    assert 'nextSib.classList.contains("admonition")' not in page_rt
    assert "drawer.appendChild(firstLead);" in page_rt


def test_frappe_v16_portal_deflection_visibility_and_kanban_v2_invariants() -> None:
    """Pin Frappe Helpdesk v16.4.0 /help routing, RediSearch, KB visibility, and Kanban v2 5-column fit + fade."""
    import yaml

    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert services["frappe-redis-cache"]["image"] == "redis:8-alpine"
    assert services["frappe-frontend"]["environment"]["TRUST_UPSTREAM_FORWARDED_PROTO"] == "on"

    caddy = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    assert "path /help /help/* /helpdesk /helpdesk/*" in caddy

    sso_src = (REPO_ROOT / "04-bi-and-analytics/ai_assistant/sso_auth.py").read_text(encoding="utf-8")
    assert r"/(?:help|helpdesk|app|kanban|hub)" in sso_src

    seed_src = (REPO_ROOT / "05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py").read_text(encoding="utf-8")
    assert '"visibility": visibility' in seed_src
    assert '"parent_article_category"' in seed_src
    assert 'visibility: str = "Customers"' in seed_src
    assert "visibility=art.visibility" in seed_src
    assert ".kn-board .kn-column" in seed_src
    assert "min-width: 175px" in seed_src
    assert ".eduoss-scroll-btn" in seed_src
    assert 'data-scroll-bottom="1"' in seed_src or 'data-scroll-bottom=\\"1\\"' in seed_src
    assert ".kanban .kanban-cards" not in seed_src
    # Zero-state Frappe DB requires creating HD Ticket Types before linking default_ticket_type in HD Settings
    assert seed_src.index('api/resource/HD Ticket Type') < seed_src.index('"default_ticket_type": "Ad-Hoc Data Request"')


def test_cookbook_back_to_top_gutter_middle_overlay_unified() -> None:
    """Pin unified page-middle right-gutter chevron overlay across main and card Cookbook pages."""
    toml_tmpl = (
        REPO_ROOT / "05-service-delivery-and-pm/ticketing/cookbook_builder/templates/zensical.toml.tmpl"
    ).read_text(encoding="utf-8")
    assert '"navigation.top"' not in toml_tmpl

    cards_css = (
        REPO_ROOT / "05-service-delivery-and-pm/ticketing/cookbook_builder/templates/css/03_cards_and_search.css"
    ).read_text(encoding="utf-8")
    assert ".md-top {" in cards_css and "display: none !important;" in cards_css
    assert ".md-dialog {" in cards_css and "min-width: 0 !important;" in cards_css
    assert ".md-dialog__inner {" in cards_css and "text-align: center !important;" in cards_css
    assert ".eduoss-top-btn {" in cards_css
    assert ".eduoss-top-btn.eduoss-top-btn--stage {" in cards_css
    assert ".eduoss-top-btn.eduoss-top-btn--bottom {" in cards_css
    assert "bottom: 18px;" in cards_css

    page_rt = (
        REPO_ROOT / "05-service-delivery-and-pm/ticketing/cookbook_builder/templates/js/05_page_runtime.js"
    ).read_text(encoding="utf-8")
    assert "function mountGutterTopButton(" in page_rt
    assert 'btn.classList.add("eduoss-top-btn--stage")' in page_rt
    assert 'btn.classList.add("eduoss-top-btn--bottom")' in page_rt
    assert "mountGutterTopButton(article, { threshold: 180 })" in page_rt
    assert "mountGutterTopButton(stage, {" in page_rt
    assert "topBtn.style.top =" not in page_rt


def test_helpdesk_kb_templates_schema_tiptap_html_and_saved_reply_parity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify #298 4-category Helpdesk KB desk, TipTap HTML rendering, overrides, and Saved Reply parity."""
    import re
    import sys

    ticketing_dir = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
    if ticketing_dir not in sys.path:
        sys.path.insert(0, ticketing_dir)

    from kb_desk_loader import (
        RETIRED_KB_ARTICLE_TITLES,
        RETIRED_SAVED_REPLY_TITLES,
        load_kb_desk_bundle,
        render_saved_reply_html,
        render_tiptap_html,
    )

    bundle = load_kb_desk_bundle()
    assert len(bundle.categories) == 4
    cat_slugs = [c.slug for c in bundle.categories]
    assert cat_slugs == [
        "requester-guide",
        "external-legal",
        "templates-campus",
        "templates-compliance-external",
    ]
    assert len(bundle.articles) == 15

    # Ensure zero legacy duplicated Cookbook titles remain in the active KB bundle
    active_titles = {a.title for a in bundle.articles}
    assert active_titles.isdisjoint(set(RETIRED_KB_ARTICLE_TITLES))

    placeholders = {
        "COOKBOOK_PUBLIC_URL": "https://demo.university.edu/cookbook",
        "SUPERSET_PUBLIC_URL": "https://demo.university.edu/superset",
        "EDUAI_PUBLIC_URL": "https://demo.university.edu/eduai",
        "FRAPPE_PUBLIC_ORIGIN": "https://demo.university.edu",
        "OPENMETADATA_PUBLIC_URL": "https://demo.university.edu/governance",
        "PUBLIC_RECORDS_EMAIL": "records@university.edu",
        "MEDIA_RELATIONS_EMAIL": "media@university.edu",
        "REGISTRAR_EMAIL": "registrar@university.edu",
        "FINAID_EMAIL": "finaid@university.edu",
        "IRB_EMAIL": "irb@university.edu",
        "SECURE_TRANSFER_URL": "https://transfer.university.edu/ir-drop",
    }

    template_cat_slugs = {c.slug for c in bundle.categories if c.is_response_template_category}
    for art in bundle.articles:
        rendered = render_tiptap_html(art.markdown_body, placeholders=placeholders)
        assert "`" not in rendered, f"Raw backtick leaked into TipTap HTML for {art.title!r}"
        assert "{{" not in rendered, f"Unresolved template token in {art.title!r}"
        assert ";" not in art.markdown_body, f"Semicolon found in KB article {art.title!r}"
        if "<table" in rendered:
            # Verify TipTap-safe <p> wrapping inside table cells and <code> rendering
            assert re.search(r"<td\b[^>]*><p>", rendered)
            assert re.search(r"<th\b[^>]*><p>", rendered)
        if art.category_slug in template_cat_slugs:
            assert art.saved_replies, f"Template article {art.title!r} missing Saved Reply mirror"
        # Strict deflection boundary: only Category 1 (requester-guide) is visible to Customers;
        # internal legal/external triage and response templates stay strictly Private (agents-only).
        if art.category_slug == "requester-guide":
            assert art.visibility == "Customers", f"Campus guide {art.title!r} must be Customers-visible"
        else:
            assert art.visibility == "Private", f"Internal note/template {art.title!r} must be Private (agents-only)"

    # Verify inline backticks inside Markdown tables convert cleanly to <code> without raw backticks
    table_sample = "| Tier | Basis |\n| :--- | :--- |\n| `P1_Critical` | `34 CFR § 99.31(a)(1)` |\n"
    table_html = render_tiptap_html(table_sample)
    assert "`" not in table_html
    assert re.search(r"<td\b[^>]*><p><code>P1_Critical</code></p></td>", table_html)
    assert re.search(r"<td\b[^>]*><p><code>34 CFR § 99\.31\(a\)\(1\)</code></p></td>", table_html)

    # Verify per-file campus override_dir replaces one file and appends local articles without copying all 15
    ov_dir = tmp_path / "kb_templates" / "02_external_legal"
    ov_dir.mkdir(parents=True)
    (ov_dir / "public-records-foia-legal-and-subpoena-triage.md").write_text(
        "---\n"
        'title: "Public Records (FOIA / Sunshine Laws), Legal & Subpoena Triage"\n'
        "order: 1\n"
        'visibility: "Customers"\n'
        "---\n\n"
        "Local state public records statute override for `records@university.edu` with 3-day acknowledgment.\n",
        encoding="utf-8",
    )
    (ov_dir / "campus-board-briefing-protocol.md").write_text(
        "---\n"
        'title: "Board of Trustees Briefing Request Protocol"\n'
        "order: 9\n"
        'visibility: "Customers"\n'
        "---\n\n"
        "Route Board of Trustees packet requests through the Office of the President at least 5 business days ahead.\n",
        encoding="utf-8",
    )
    ov_bundle = load_kb_desk_bundle(override_dir=tmp_path / "kb_templates")
    assert len(ov_bundle.articles) == 16
    foia_art = next(a for a in ov_bundle.articles if "FOIA" in a.title)
    assert "3-day acknowledgment" in foia_art.markdown_body
    assert any(a.title == "Board of Trustees Briefing Request Protocol" for a in ov_bundle.articles)

    # Verify all 13 Saved Replies (5 campus + 8 compliance/steward/external including 4 external routing)
    assert len(bundle.saved_replies) == 13
    assert len(bundle.synonyms) >= 7
    assert any(s.word == "ferpa" and "privacy" in s.synonyms for s in bundle.synonyms)
    reply_titles = [sr.title for sr in bundle.saved_replies]
    assert len(reply_titles) == len(set(reply_titles))
    assert set(reply_titles).isdisjoint(set(RETIRED_SAVED_REPLY_TITLES))
    for sr in bundle.saved_replies:
        assert re.search(r"\[[^\]\n]+\]", sr.markdown_body), f"Saved Reply {sr.title!r} missing [Placeholder]"
        assert ";" not in sr.markdown_body, f"Semicolon found in Saved Reply {sr.title!r}"
        assert "**" not in sr.markdown_body, f"Bold markdown found in email Saved Reply {sr.title!r}"
        sr_html = render_saved_reply_html(sr.markdown_body, placeholders=placeholders)
        assert "`" not in sr_html, f"Raw backtick leaked in Saved Reply {sr.title!r}"
        assert "{{" not in sr_html, f"Unresolved placeholder token in Saved Reply {sr.title!r}"
        assert "<p>" in sr_html

    # Verify seeder delegates KB + Saved Reply syncing, retires legacy articles, and honors ui_managed mode
    seed_src = (REPO_ROOT / "05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py").read_text(encoding="utf-8")
    assert "load_kb_desk_bundle" in seed_src
    assert "render_tiptap_html" in seed_src
    assert "render_saved_reply_html" in seed_src
    assert "RETIRED_KB_ARTICLE_TITLES" in seed_src
    assert "RETIRED_SAVED_REPLY_TITLES" in seed_src
    assert "EDUOSS_STATE_MODE" in seed_src
    assert "overwrite_existing=overwrite_kb" in seed_src

    # Verify live behavioral non-clobbering: overwrite_existing=False skips PUT when article/reply exists
    import seed_frappe_helpdesk as sfh

    class _FakeResp:
        status_code = 200
        ok = True

        def __init__(self, payload: dict[str, object]) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return self._payload

    calls: list[tuple[str, str]] = []

    class _FakeSession:
        def get(self, url: str, **_kwargs: object) -> _FakeResp:
            calls.append(("GET", url))
            return _FakeResp({"data": [{"name": "existing-id"}]})

        def put(self, url: str, **_kwargs: object) -> _FakeResp:
            calls.append(("PUT", url))
            return _FakeResp({"data": {"name": "existing-id"}})

        def post(self, url: str, **_kwargs: object) -> _FakeResp:
            calls.append(("POST", url))
            return _FakeResp({"data": {"name": "new-id"}})

        def delete(self, url: str, **_kwargs: object) -> _FakeResp:
            calls.append(("DELETE", url))
            return _FakeResp({"data": {"name": "existing-id"}})

    fc = object.__new__(sfh.FrappeClient)
    fc.base_url = "http://frappe.local"
    fc.session = _FakeSession()  # type: ignore[assignment]
    assert fc.ensure_article("T", "Body", "cat-1", overwrite_existing=False) == "existing-id"
    fc.ensure_saved_reply("R", "<p>Body</p>", overwrite_existing=False)
    assert fc.ensure_ticket("Subj", "<p>Body</p>", "Medium", "ir-core-analytics", overwrite_existing=False) == "existing-id"
    assert not any(m in {"PUT", "DELETE"} for m, _ in calls), "ui_managed mode must never PUT/DELETE existing KB, Saved Reply, or Ticket"
    fc.ensure_article("T", "Body", "cat-1", overwrite_existing=True)
    fc.ensure_saved_reply("R", "<p>Body</p>", overwrite_existing=True)
    assert fc.ensure_ticket("Subj", "<p>Updated</p>", "High", "ir-core-analytics", overwrite_existing=True) == "existing-id"
    assert sum(1 for m, _ in calls if m == "PUT") == 3, "gitops_locked mode must PUT-sync KB, Saved Reply, and Ticket in place"
    assert not any(m == "DELETE" for m, _ in calls), "ensure_ticket must never DELETE existing tickets"

    # Verify resolve_kb_placeholders() routes consistently via eduoss/core/urls.py across demo, prod path, and subdomains
    monkeypatch.setenv("EDUOSS_ENV", "demo")
    monkeypatch.setenv("EDUOSS_SECURITY_PROFILE", "demo")
    monkeypatch.setenv("EDUOSS_DOMAIN", "localhost")
    monkeypatch.setenv("EDUOSS_PORTAL_MODE", "path")
    monkeypatch.setenv("EDUOSS_LINK_MODE", "auto")
    demo_ph = sfh.resolve_kb_placeholders()
    assert demo_ph["COOKBOOK_PUBLIC_URL"] == "/cookbook"
    assert demo_ph["OPENMETADATA_PUBLIC_URL"] == "/sso/openmetadata"

    monkeypatch.setenv("EDUOSS_ENV", "production")
    monkeypatch.setenv("EDUOSS_SECURITY_PROFILE", "standup")
    monkeypatch.setenv("EDUOSS_DOMAIN", "data.university.edu")
    prod_path_ph = sfh.resolve_kb_placeholders()
    assert prod_path_ph["COOKBOOK_PUBLIC_URL"] == "https://data.university.edu/cookbook"
    assert prod_path_ph["OPENMETADATA_PUBLIC_URL"] == "https://data.university.edu/governance"

    monkeypatch.setenv("EDUOSS_PORTAL_MODE", "subdomains")
    prod_sub_ph = sfh.resolve_kb_placeholders()
    assert prod_sub_ph["COOKBOOK_PUBLIC_URL"] == "https://cookbook.data.university.edu"
    assert prod_sub_ph["OPENMETADATA_PUBLIC_URL"] == "https://governance.data.university.edu"

    # Verify zero-fork Frappe Helpdesk brand CSS drop-in stays in exact parity with eduoss/core/brand_tokens.py
    from eduoss.core.brand_tokens import render_frappe_help_brand_css

    frappe_brand_conf = (REPO_ROOT / "deploy/frappe-brand.conf").read_text(encoding="utf-8")
    assert render_frappe_help_brand_css() in frappe_brand_conf
    compose_txt = (REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "./frappe-brand.conf:/etc/nginx/sites-enabled/eduoss-brand.conf:ro" in compose_txt


def test_friendly_tiptap_ticket_brief_and_zero_pipe_wall_regression() -> None:
    """Verify shared TipTap process brief formatter, declarative intake steward titles, and root-relative links."""
    import sys

    sys.path.insert(0, str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing"))
    import configure_email
    from frappe_client import (
        ensure_tiptap_html,
        render_ticket_brief_html,
        render_ticket_brief_text,
        resolve_steward_title,
    )

    assert resolve_steward_title("IR_Director") == "Director of Institutional Research"
    assert resolve_steward_title("Financial_Aid_Director") == "Director of Financial Aid"
    assert resolve_steward_title("Custom_Dean_Office") == "Custom Dean Office"

    html_out = render_ticket_brief_html(
        summary="Fall 2025 census snapshot differs by +3 headcount.",
        deliverable="Reconcile the 3-record variance and document dual-control sign-off.",
        details=(("Assigned steward", "Director of Institutional Research"),),
        next_steps=("Compare against live SIS totals in Superset SQL Lab.",),
        links=(("Superset SQL Lab", "/sqllab/?savedQueryId=5"),),
    )
    assert "<p>Fall 2025 census snapshot differs by +3 headcount.</p>" in html_out
    assert "<p>Deliverable: Reconcile the 3-record variance and document dual-control sign-off.</p>" in html_out
    assert "<ol>" in html_out and "<ul>" in html_out
    assert 'href="/sqllab/?savedQueryId=5"' in html_out
    assert ";" not in html_out

    txt_out = render_ticket_brief_text(
        summary="Scheduled job eduoss_daily_elt_job failed on run abc12345.",
        deliverable="Resolve the failing step and re-run.",
        details=(("Run ID", "abc12345"),),
        next_steps=("Check Dagster logs.",),
        links=(("Dagster Run Log", "https://data.university.edu/dagster/runs/abc12345"),),
    )
    assert "Deliverable: Resolve the failing step and re-run." in txt_out
    assert "1. Check Dagster logs." in txt_out

    assert ensure_tiptap_html("Plain update text.") == "<p>Plain update text.</p>"
    assert ensure_tiptap_html("<p>Already HTML</p>") == "<p>Already HTML</p>"

    ferpa_res = configure_email.assess_inbound_email_ferpa_risk("Roster", "SSN 123-45-6789", ["roster.csv"])
    assert ferpa_res["flagged"] is True
    banner_html = str(ferpa_res["warning_banner"])
    assert "Deliverable:" in banner_html and "[FERPA / GLBA INTAKE NOTICE]" in banner_html

    seed_src = (REPO_ROOT / "05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py").read_text(encoding="utf-8")
    assert "Assigned Steward: {q_census" not in seed_src
    assert "/superset/sqllab/" not in seed_src, "Superset SQL Lab lives at /sqllab/, not /superset/sqllab/"
    assert '"/sqllab/?savedQueryId=' in seed_src
    assert 'resolve_service_url("governance", "/governance/", context="ticket")' in seed_src
    assert '"/governance/"' not in seed_src.replace('resolve_service_url("governance", "/governance/", context="ticket")', "")
    assert "render_ticket_brief_html" in seed_src

    # Verify resolve_service_url() matrix across browser, ticket (demo/sandbox/prod + relative override), subdomain, and email contexts
    from eduoss.core.urls import resolve_service_url

    # 1. Demo path mode (localhost / LAN stays root-relative by default under auto)
    assert (
        resolve_service_url("superset", "/sqllab/?savedQueryId=5", context="ticket", subdomain_mode=False, domain="localhost", use_demo_sso=True)
        == "/sqllab/?savedQueryId=5"
    )
    assert (
        resolve_service_url(
            "superset",
            "/superset/dashboard/eduoss-executive-command-center/",
            context="ticket",
            subdomain_mode=False,
            domain="localhost",
            use_demo_sso=True,
        )
        == "/superset/dashboard/eduoss-executive-command-center/"
    )
    assert (
        resolve_service_url("governance", "/governance/", context="ticket", subdomain_mode=False, domain="localhost", use_demo_sso=True)
        == "/sso/openmetadata"
    )
    assert (
        resolve_service_url(
            "cookbook",
            "/cookbook/architecture/snapshot-and-restatement/",
            context="ticket",
            subdomain_mode=False,
            domain="localhost",
            use_demo_sso=True,
        )
        == "/cookbook/architecture/snapshot-and-restatement/"
    )

    # 2. Sandbox / Production path mode (absolute by default on real campus domains, configurable to relative)
    assert (
        resolve_service_url("governance", "/governance/", context="ticket", subdomain_mode=False, domain="data.university.edu", use_demo_sso=False)
        == "https://data.university.edu/governance/"
    )
    assert (
        resolve_service_url(
            "superset",
            "/sqllab/?savedQueryId=5",
            context="ticket",
            subdomain_mode=False,
            domain="data-sandbox.university.edu",
            use_demo_sso=False,
        )
        == "https://data-sandbox.university.edu/sqllab/?savedQueryId=5"
    )
    assert (
        resolve_service_url(
            "governance",
            "/governance/",
            context="ticket",
            link_mode="relative",
            subdomain_mode=False,
            domain="data.university.edu",
            use_demo_sso=False,
        )
        == "/governance/"
    )
    assert (
        resolve_service_url(
            "dagster",
            "/dagster/runs/run-1",
            context="email",
            subdomain_mode=False,
            domain="localhost",
            use_demo_sso=True,
        )
        == "https://localhost/dagster/runs/run-1"
    )

    # 3. Sandbox / Production subdomain mode (matches Caddyfile.subdomains exactly)
    assert (
        resolve_service_url("superset", "/sqllab/?savedQueryId=5", context="ticket", subdomain_mode=True, domain="data.university.edu", use_demo_sso=False)
        == "https://superset.data.university.edu/sqllab/?savedQueryId=5"
    )
    assert (
        resolve_service_url(
            "superset",
            "/superset/dashboard/eduoss-executive-command-center/",
            context="ticket",
            subdomain_mode=True,
            domain="data.university.edu",
            use_demo_sso=False,
        )
        == "https://superset.data.university.edu/superset/dashboard/eduoss-executive-command-center/"
    )
    assert (
        resolve_service_url("governance", "/governance/", context="ticket", subdomain_mode=True, domain="data.university.edu", use_demo_sso=False)
        == "https://governance.data.university.edu/"
    )
    assert (
        resolve_service_url(
            "cookbook",
            "/cookbook/architecture/snapshot-and-restatement/",
            context="ticket",
            subdomain_mode=True,
            domain="data.university.edu",
            use_demo_sso=False,
        )
        == "https://cookbook.data.university.edu/architecture/snapshot-and-restatement/"
    )
    assert (
        resolve_service_url(
            "dagster",
            "/dagster/runs/run-1",
            context="email",
            subdomain_mode=True,
            domain="data.university.edu",
            use_demo_sso=False,
        )
        == "https://dagster.data.university.edu/runs/run-1"
    )

    # 4. Verify Caddyfile path-mode routes expose /sqllab* directly to Superset
    caddyfile = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    assert "/sqllab*" in caddyfile
    for producer in (
        "02-elt-and-orchestration/orchestration/sensors.py",
        "04-bi-and-analytics/ai_assistant/web_app.py",
        "05-service-delivery-and-pm/ticketing/configure_email.py",
    ):
        src = (REPO_ROOT / producer).read_text(encoding="utf-8")
        assert "/superset/sqllab/" not in src
        assert '"/governance/"' not in src.replace('resolve_service_url("governance", "/governance/", context="ticket")', "")
