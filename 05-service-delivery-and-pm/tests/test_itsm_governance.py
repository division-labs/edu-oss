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

    census_ticket = route_fn("CENSUS_CONTROL_RECONCILIATION_VARIANCE", "Term 20253 delta = 3")
    assert census_ticket["priority"] == "P2_Urgent"
    assert census_ticket["assigned_steward"] == "IR_Director"
    assert census_ticket["dual_control_required"] is True

    fund_ticket = route_fn("UNMAPPED_FUND_CODE", "Unknown fund INST-NEW-9999")
    assert fund_ticket["priority"] == "P3_Standard"
    assert fund_ticket["assigned_steward"] == "Financial_Aid_Director"


def test_scrumban_roadmap_epics_stories_and_wip_limit() -> None:
    roadmap = (REPO_ROOT / "05-service-delivery-and-pm" / "roadmap" / "slate_crm_migration_roadmap.md").read_text(
        encoding="utf-8"
    )
    assert "WIP Limit: 2/analyst" in roadmap
    for epic_num in range(1, 5):
        assert f"### Epic {epic_num}:" in roadmap
    for story_num in range(1, 17):
        assert f"{story_num}. **SLATE-" in roadmap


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

    # Clean August window outside active surveys, 30-day cooldowns, and breaks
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
