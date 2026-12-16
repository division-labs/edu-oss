"""Verification tests for Phase 5 ITSM schemas, Dagster quarantine routing, and Scrumban roadmap."""

from __future__ import annotations

import runpy
from pathlib import Path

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
