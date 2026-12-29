"""Focused unit and integration tests for #302 (7-day Kanban sweep, 365-day SQL archive, statutory retention & Legal Holds)."""

from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BI_DIR = REPO_ROOT / "04-bi-and-analytics"
AI_DIR = BI_DIR / "ai_assistant"
for _p in (str(REPO_ROOT), str(BI_DIR), str(AI_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scripts.api_contracts import LegalHoldSpec
from scripts.demo_stack import resolve_lan_hostname, sync_demo_localhost_redirect
from scripts.retention_engine import (
    archive_warm_tickets_to_sql,
    evaluate_disposition_manifest,
    execute_approved_disposition,
    load_retention_policy,
    sweep_closed_tickets_to_archived,
    verify_certificate_chain,
)


def test_kanban_five_columns_preserved_and_seven_day_sweep_resets_on_reopen() -> None:
    """Verify 5-column Kanban stability, Archived 6th status, 7-day sweep eligibility, and reopen clock reset."""
    seed_src = (REPO_ROOT / "05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py").read_text(encoding="utf-8")
    assert '{"label_agent": "Archived", "order": 6' in seed_src
    assert '"Ticket Archive"' in seed_src
    for cf in (
        "custom_closed_at",
        "custom_term_code",
        "custom_retention_class",
        "custom_retain_until_fy",
        "custom_legal_hold",
        "custom_archived_to_sql_at",
    ):
        assert cf in seed_src
    # Kanban board columns must stay strictly 5 columns (Archived excluded)
    kb_block = seed_src.split('board_name = "EduOSS Kanban"', 1)[1].split("self.upsert_resource", 1)[0]
    assert kb_block.count('"column_name":') == 5
    assert '"Archived"' not in kb_block

    now = datetime(2026, 12, 29, 7, 0, tzinfo=UTC)
    tickets: list[dict[str, Any]] = [
        # Closed 9 days ago -> sweeps to Archived
        {"name": "0010", "subject": "Old Closed", "status": "Closed", "custom_closed_at": (now - timedelta(days=9)).isoformat()},
        # Closed 4 days ago -> stays Closed
        {"name": "0011", "subject": "Recent Closed", "status": "Closed", "custom_closed_at": (now - timedelta(days=4)).isoformat()},
        # Closed 15 days ago, reopened 4 days ago, re-closed 2 days ago -> clock reset, must NOT sweep
        {
            "name": "0012",
            "subject": "Reopened Ticket",
            "status": "Closed",
            "status_history": [
                {"at": (now - timedelta(days=15)).isoformat(), "status": "Closed"},
                {"at": (now - timedelta(days=4)).isoformat(), "status": "In Progress"},
                {"at": (now - timedelta(days=2)).isoformat(), "status": "Closed"},
            ],
        },
        # Still Open -> ignored
        {"name": "0013", "subject": "Active Work", "status": "In Progress", "modified": (now - timedelta(days=20)).isoformat()},
    ]
    updated: dict[str, dict[str, Any]] = {}
    res = sweep_closed_tickets_to_archived(
        tickets,
        update_ticket_status=lambda tid, patch: updated.__setitem__(tid, patch),
        as_of_utc=now,
    )
    assert res["swept_ticket_ids"] == ["0010"]
    assert updated["0010"]["status"] == "Archived"


def test_365_day_sql_worm_archive_parity_and_projects_archived_rollup(tmp_path: Path) -> None:
    """Verify lossless 365-day SQL + Parquet archive with SHA-256 parity and /projects/ Archived completion rollup."""
    from ai_assistant.projects_store import ProjectsStore, compute_epic_rollup, compute_work_report

    now = datetime(2027, 12, 29, 7, 0, tzinfo=UTC)
    old_ts = (now - timedelta(days=400)).isoformat()
    recent_ts = (now - timedelta(days=120)).isoformat()

    tickets: list[dict[str, Any]] = [
        {
            "name": "0101",
            "subject": "FY26 IPEDS Fall Enrollment Sign-Off",
            "status": "Archived",
            "ticket_type": "External Institutional Survey",
            "priority": "High",
            "agent_group": "ir-steward-registrar",
            "creation": (now - timedelta(days=410)).isoformat(),
            "first_responded_on": (now - timedelta(days=409)).isoformat(),
            "resolution_date": old_ts,
            "custom_closed_at": old_ts,
            "total_hold_time": 12.5,
            "agreement_status": "Fulfilled",
            "_user_tags": "ipeds,statutory",
            "custom_effort_band": "M",
            "custom_effort_scale_id": "default",
            "custom_epic_id": "ep-fall-ipeds-slds",
            "custom_work_category": "statutory_reporting",
            "owner_office": "ir",
            "custom_term_code": "2026FA",
            "requesting_unit": "University Registrar",
            "active_business_days": 5.5,
            "wait_on_hold_days": 1.5,
            "hours_logged": 18.0,
            "custom_retention_class": "statutory_permanent",
            "custom_legal_hold": False,
        },
        # Only 120 days old -> remains warm in Frappe
        {"name": "0102", "subject": "Warm Archived Ticket", "status": "Archived", "custom_closed_at": recent_ts},
    ]
    worm_uploads: list[tuple[str, int, str]] = []
    res = archive_warm_tickets_to_sql(
        tickets,
        communications_by_ticket={"0101": [{"name": "c-1", "sender": "ir_analyst@eduoss.local", "content": "Signed off."}]},
        attachments_by_ticket={"0101": [{"name": "a-1", "file_name": "dcs_receipt.pdf", "bytes": b"%PDF-1.4 receipt"}]},
        archive_db_path=tmp_path / "itsm_archive.duckdb",
        parquet_dir=tmp_path / "parquet",
        as_of_utc=now,
        upload_worm_fn=lambda key, blob, sha: worm_uploads.append((key, len(blob), sha)),
    )
    assert res["parity_verified"] is True
    assert res["archived_ticket_ids"] == ["0101"]
    assert res["archived_communication_count"] == 1
    assert res["archived_attachment_count"] == 1
    assert len(worm_uploads) == 1 and worm_uploads[0][0].endswith("/0101/dcs_receipt.pdf")
    assert (tmp_path / "parquet" / "tickets.parquet").is_file()

    con = duckdb.connect(str(tmp_path / "itsm_archive.duckdb"), read_only=True)
    try:
        row = con.execute(
            "SELECT epic_id, work_category, effort_band, active_business_days, wait_on_hold_days, hours_logged "
            "FROM archive_itsm.tickets WHERE ticket_id = '0101'"
        ).fetchone()
    finally:
        con.close()
    assert row == ("ep-fall-ipeds-slds", "statutory_reporting", "M", 5.5, 1.5, 18.0)

    # /projects/ rollup and Work Report count Archived warm/cold tickets as completed
    rollup = compute_epic_rollup([{"status": "Archived"}, {"status": "Open"}], [], "active")
    assert rollup["pct"] == 50 and rollup["completed"] == 1
    store = ProjectsStore(tmp_path / "p.db")
    wr = compute_work_report(
        epics=[],
        scale=store.get_effort_scale("default"),
        frappe_tickets=[{"status": "Archived", "creation": "2026-12-05", "modified": "2026-12-10"}],
        window_kind="monthly",
        as_of_date=date(2026, 12, 29),
    )
    assert wr.frappe_flow.tickets_closed == 1


def test_statutory_retention_direct_loan_holds_and_dual_control_certificates(tmp_path: Path) -> None:
    """Verify Title IV Direct Loan last-attended floor, unconditional Legal Holds, report_only default, and cert chain."""
    policy = load_retention_policy()
    assert policy.kanban_sweep_after_days == 7
    assert policy.frappe_warm_days == 365
    assert policy.disposition_mode == "report_only"
    assert len(policy.rules) >= 9

    as_of = date(2027, 7, 1)
    records: list[dict[str, Any]] = [
        # Direct Loan where student last attended Spring 2025 -> award year ends 2025-06-30 -> retained until 2028-06-30!
        {
            "record_id": "dl-student-recent",
            "record_class": "financial_aid_direct_loans",
            "last_attended_date": "2025-05-10",
        },
        # Direct Loan where student last attended Spring 2023 -> award year ended 2023-06-30 -> eligible after 2026-06-30!
        {
            "record_id": "dl-student-expired",
            "record_class": "financial_aid_direct_loans",
            "last_attended_date": "2023-05-10",
        },
        # Expired ticket suspended by FERPA 34 CFR 99.10(e) inspection request
        {
            "record_id": "tkt-ferpa-hold",
            "record_class": "general_helpdesk_tickets",
            "anchor_date": "2022-06-30",
            "pending_ferpa_inspection_request": True,
        },
        # Expired ticket suspended by policy-level Legal Hold (FRCP 37(e))
        {
            "record_id": "tkt-lit-hold",
            "record_class": "general_helpdesk_tickets",
            "anchor_date": "2022-06-30",
            "term_code": "2022FA",
        },
        # Permanent statutory filing -> never_purge
        {
            "record_id": "ipeds-ef-2022",
            "record_class": "statutory_permanent",
            "anchor_date": "2022-10-15",
        },
    ]
    lit_hold = LegalHoldSpec(
        hold_id="HOLD-2027-01",
        hold_type="legal_hold",
        reason="Active litigation preservation order (FRCP 37(e))",
        issued_by="general.counsel@university.edu",
        issued_at_utc="2027-01-15T12:00:00+00:00",
        scope_term_codes=["2022FA"],
    )
    manifest = evaluate_disposition_manifest(records, policy=policy, extra_holds=[lit_hold], as_of_date=as_of)
    by_id = {c.record_id: c for c in manifest.candidates}
    assert by_id["dl-student-recent"].status == "retained_within_floor"
    assert by_id["dl-student-recent"].anchor_date == "2025-06-30"
    assert by_id["dl-student-expired"].status == "eligible_for_disposition"
    assert by_id["dl-student-expired"].sanitization_method == "crypto_erase"
    assert by_id["tkt-ferpa-hold"].status == "held_suspended"
    assert by_id["tkt-lit-hold"].status == "held_suspended" and "HOLD-2027-01" in by_id["tkt-lit-hold"].hold_ids
    assert by_id["ipeds-ef-2022"].status == "protected_permanent"

    ledger = tmp_path / "disposition_certificates.jsonl"
    # Default report_only mode blocks execution
    with pytest.raises(PermissionError, match="report_only"):
        execute_approved_disposition(
            manifest,
            approver_1="records.officer@university.edu",
            approver_2="ir.director@university.edu",
            policy=policy,
            ledger_path=ledger,
        )
    # Single/duplicate approver rejected even when authorized
    with pytest.raises(PermissionError, match="two distinct"):
        execute_approved_disposition(
            manifest,
            approver_1="ir.director@university.edu",
            approver_2="ir.director@university.edu",
            policy=policy,
            ledger_path=ledger,
            force_execute_mode=True,
        )

    purged: list[str] = []
    cert = execute_approved_disposition(
        manifest,
        approver_1="records.officer@university.edu",
        approver_2="ir.director@university.edu",
        policy=policy,
        purge_callback=lambda cand: purged.append(cand.record_id),
        ledger_path=ledger,
        force_execute_mode=True,
    )
    assert purged == ["dl-student-expired"]
    assert cert.held_skipped_count == 2
    assert cert.purged_record_ids == ["dl-student-expired"]
    ok, n = verify_certificate_chain(ledger)
    assert ok is True and n == 1

    # Tampering breaks SHA-256 verification
    row = json.loads(ledger.read_text(encoding="utf-8").strip())
    row["purged_record_ids"] = []
    ledger.write_text(json.dumps(row) + "\n", encoding="utf-8")
    ok_tampered, _ = verify_certificate_chain(ledger)
    assert ok_tampered is False


def test_generic_lan_host_and_localhost_caddy_redirect(tmp_path: Path) -> None:
    """Verify generic HOST=lan hostname normalization and automatic localhost -> https://<host> redirect."""
    lan = resolve_lan_hostname()
    assert lan == lan.lower()
    redir = sync_demo_localhost_redirect("dev-host.local", tls_dir=tmp_path)
    assert redir.is_file() and "redir https://dev-host.local{uri} temporary" in redir.read_text(encoding="utf-8")
    sync_demo_localhost_redirect("localhost", tls_dir=tmp_path)
    assert not redir.exists()
