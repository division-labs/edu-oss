"""Focused unit and integration tests for 7-day Kanban sweep, 365-day SQL archive, statutory retention, and Legal Holds."""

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

from eduoss.contracts.api import LegalHoldSpec
from eduoss.ops.stack import resolve_lan_hostname, sync_demo_localhost_redirect
from eduoss.governance.retention import (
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


def test_synergies_blueprint_overlay_multiyear_work_report_and_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify campus blueprint overlay, cold archive -> Projects Work Report merge, and make audit ingestion."""
    from ai_assistant.projects_store import ProjectsStore, compute_work_report
    from eduoss.governance.compliance_audit import generate_compliance_report
    from eduoss.governance.retention import (
        load_archived_tickets_for_work_report,
        summarize_retention_audit_status,
    )

    # 1. Campus blueprint overlay overrides default policy cleanly without editing repo files
    bp_dir = tmp_path / "campus-blueprint"
    bp_dir.mkdir()
    base = load_retention_policy()
    overlay = base.model_copy(update={"kanban_sweep_after_days": 14})
    (bp_dir / "retention_policy.json").write_text(overlay.model_dump_json(indent=2), encoding="utf-8")
    monkeypatch.setenv("EDUOSS_BLUEPRINT_DIR", str(bp_dir))
    assert load_retention_policy().kanban_sweep_after_days == 14

    # 2. Cold archive_itsm.tickets seamlessly feeds multi-year Projects Work Reports
    archive_db = tmp_path / "itsm_archive.duckdb"
    summary = archive_warm_tickets_to_sql(
        [
            {
                "name": "HD-2024-9901",
                "subject": "Historical IPEDS Completions Pull",
                "status": "Archived",
                "ticket_type": "Compliance",
                "priority": "High",
                "agent_group": "IR_Analytics",
                "creation": "2024-08-10T09:00:00Z",
                "resolution_date": "2024-08-15T16:00:00Z",
                "custom_closed_at": "2024-08-15T16:00:00Z",
                "custom_effort_band": "M",
                "custom_epic_id": "EPIC-HIST-1",
                "custom_work_category": "statutory_reporting",
                "custom_owner_office": "ir_analytics",
                "custom_academic_term": "202430",
                "custom_requesting_unit": "Provost",
                "custom_active_business_days": 4.0,
                "custom_wait_on_hold_days": 1.0,
                "custom_hours_logged": 6.5,
                "agreement_status": "Fulfilled",
            }
        ],
        policy=base,
        as_of_utc=datetime(2026, 4, 15, tzinfo=UTC),
        archive_db_path=archive_db,
        parquet_dir=tmp_path / "parquet",
    )
    assert summary["archived_ticket_ids"] == ["HD-2024-9901"]
    cold_rows = load_archived_tickets_for_work_report(archive_db)
    assert len(cold_rows) == 1
    assert cold_rows[0]["name"] == "HD-2024-9901"

    store = ProjectsStore(tmp_path / "projects.db")
    report = compute_work_report(
        epics=[],
        scale=store.get_effort_scale("default"),
        frappe_tickets=cold_rows,
        window_kind="fiscal_year",
        as_of_date=date(2025, 6, 30),
    )
    assert report.frappe_flow.tickets_closed == 1
    assert report.frappe_flow.sla_attainment_pct == 100.0

    # 3. make audit ingests retention policy, cold SQL archive count, and verified certificate chain
    ledger = tmp_path / "certificates.jsonl"
    monkeypatch.setenv("EDUOSS_ITSM_ARCHIVE_DB", str(archive_db))
    monkeypatch.setenv("EDUOSS_SANITIZATION_LEDGER", str(ledger))
    audit_status = summarize_retention_audit_status(archive_db_path=archive_db, ledger_path=ledger)
    assert audit_status["status"] == "ok"
    assert audit_status["archived_sql_tickets"] == 1
    assert audit_status["certificate_chain_valid"] is True

    _, md_path, payload = generate_compliance_report(
        out_dir=tmp_path / "audit-out",
        audit_path=tmp_path / "eduai_audit.jsonl",
        bi_duckdb_path=tmp_path / "missing_bi.duckdb",
        verification_ledger_path=tmp_path / "v_ledger.jsonl",
    )
    assert "retention_and_disposition" in payload
    assert "Statutory Retention & Disposition" in md_path.read_text(encoding="utf-8")


def test_legal_compliance_invariants_zero_pii_archival_review_custodians_and_restore_replay(
    tmp_path: Path,
) -> None:
    """Verify Zero-PII certificates, archival_review, custodian holds, overdue hold review, and restore suppression."""
    from pydantic import ValidationError

    from eduoss.contracts.api import SanitizationCertificate
    from eduoss.governance.retention import (
        find_suppressed_records_after_restore,
        summarize_retention_audit_status,
    )

    policy = load_retention_policy()
    assert policy.policy_verified_as_of == "2026-12-23"

    # 1. Zero-PII guard blocks raw emails or SSNs from entering permanent Certificates of Destruction
    base_cert = {
        "certificate_id": "cert-2026-0001",
        "manifest_id": "disp-2026-0001",
        "manifest_sha256": "a" * 64,
        "executed_at_utc": "2026-12-29T00:00:00Z",
        "approver_1": "records_officer",
        "approver_2": "ir_director",
        "prev_sha256": "0" * 64,
        "entry_sha256": "b" * 64,
    }
    with pytest.raises(ValidationError, match="raw PII"):
        SanitizationCertificate(**base_cert, purged_record_ids=["student@university.edu"])
    with pytest.raises(ValidationError, match="raw PII"):
        SanitizationCertificate(**base_cert, purged_record_ids=["123-45-6789"])

    # 2. Released Legal Hold requires paired released_by + released_at_utc
    with pytest.raises(ValidationError, match="released_by and released_at_utc"):
        LegalHoldSpec(
            hold_id="HOLD-BAD",
            reason="Incomplete release metadata",
            issued_by="general_counsel",
            issued_at_utc="2025-01-01T00:00:00Z",
            released_by="general_counsel",
            active=False,
        )

    # 3. 2 CFR 200.334 -> pending_archival_review; 34 CFR 99.31(a)(6) -> external_attestation;
    #    34 CFR 106.45(b)(10) -> 7-year floor; custodian hold suspends targeted subject only
    custodian_hold = LegalHoldSpec(
        hold_id="HOLD-FERPA-CUST",
        hold_type="ferpa_inspection_request",
        reason="Active FERPA 34 CFR 99.10(e) inspection request",
        issued_by="registrar",
        issued_at_utc="2025-06-01T00:00:00Z",
        scope_custodians=["subj_sha256_991"],
        review_due_utc="2026-06-01T00:00:00Z",
        active=True,
    )
    manifest = evaluate_disposition_manifest(
        [
            {
                "record_id": "grant-ffr-2022",
                "record_class": "sponsored_research_uniform_guidance",
                "final_financial_report_date": "2022-09-30",
            },
            {
                "record_id": "nsc-mou-2026-q1",
                "record_class": "external_mou_and_ferpa_studies",
                "agreement_expiration_date": "2026-09-01",
            },
            {
                "record_id": "titleix-report-2023",
                "record_class": "clery_title_ix_and_safety_reporting",
                "fiscal_year_end": "2023-06-30",
            },
            {
                "record_id": "ticket-cust-held",
                "record_class": "general_helpdesk_tickets",
                "fiscal_year_end": "2020-06-30",
                "custodian": "subj_sha256_991",
            },
        ],
        policy=policy,
        extra_holds=[custodian_hold],
        as_of_date=date(2026, 12, 29),
    )
    by_id = {c.record_id: c for c in manifest.candidates}
    assert by_id["grant-ffr-2022"].status == "pending_archival_review"
    assert manifest.archival_review_count == 1
    assert by_id["nsc-mou-2026-q1"].status == "eligible_for_disposition"
    assert by_id["titleix-report-2023"].status == "retained_within_floor"
    assert by_id["ticket-cust-held"].status == "held_suspended"
    assert "HOLD-FERPA-CUST" in by_id["ticket-cust-held"].hold_ids

    # 4. Execute MOU disposition -> external_attestation_required=True & post-restore suppression flags it
    ledger = tmp_path / "mou_certs.jsonl"
    cert = execute_approved_disposition(
        manifest,
        approver_1="records_officer",
        approver_2="ir_director",
        policy=policy,
        ledger_path=ledger,
        force_execute_mode=True,
        agreement_ref="NSC-MOU-2026-01",
    )
    assert cert.external_attestation_required is True
    assert cert.agreement_ref == "NSC-MOU-2026-01"
    assert cert.purged_record_ids == ["nsc-mou-2026-q1"]
    assert find_suppressed_records_after_restore(["nsc-mou-2026-q1", "still-active-01"], ledger) == [
        "nsc-mou-2026-q1"
    ]

    # 5. Overdue Legal Hold review surfaces as an alert in make audit (Sedona Principle 12)
    policy_with_overdue = policy.model_copy(update={"active_holds": [custodian_hold]})
    overdue_policy_path = tmp_path / "overdue_policy.json"
    overdue_policy_path.write_text(policy_with_overdue.model_dump_json(indent=2), encoding="utf-8")
    audit = summarize_retention_audit_status(
        policy_path=overdue_policy_path,
        ledger_path=ledger,
        archive_db_path=tmp_path / "none.duckdb",
        as_of_utc=datetime(2026, 12, 29, tzinfo=UTC),
    )
    assert audit["overdue_hold_reviews"] == 1
    assert audit["status"] == "alert"

    # 6. MinIO WORM provisioning includes both statutory filings & ITSM archive buckets, and Frappe seed uses valid links
    from eduoss.ops.provisioners import MINIO_REQUIRED_BUCKETS, MINIO_VERSIONED_BUCKETS, MINIO_WORM_BUCKETS

    for bkt in ("lakehouse-statutory-filings", "lakehouse-itsm-archive"):
        assert bkt in MINIO_REQUIRED_BUCKETS
        assert bkt in MINIO_VERSIONED_BUCKETS
        assert bkt in MINIO_WORM_BUCKETS

    seed_txt = (REPO_ROOT / "05-service-delivery-and-pm" / "ticketing" / "seed_frappe_helpdesk.py").read_text(encoding="utf-8")
    assert '"link_to": "HD Ticket"' in seed_txt and '"stats_filter": \'{"status":"Archived"}\'' in seed_txt
    assert '"External Institutional Survey"' in seed_txt and '"Statutory Compliance"' not in seed_txt
    assert '"ir-steward-enrollment"' not in seed_txt


def test_dagster_container_pythonpath_job_isolation_and_oom_guard() -> None:
    """Pin Dagster container import parity, daily ELT job isolation, and DuckDB OOM headroom."""
    import os
    import subprocess
    import sys

    # 1. Dockerfile must include /app on PYTHONPATH alongside /app/02-elt-and-orchestration
    df_text = (REPO_ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert "PYTHONPATH=/app:/app/02-elt-and-orchestration" in df_text

    # 2. Subprocess simulating dagster-daemon (cwd=02-elt-and-orchestration, PYTHONPATH without REPO_ROOT)
    #    must resolve every `from scripts.*` op import, run daily_kanban_archive_sweep cleanly,
    #    and prove eduoss_daily_elt_job excludes all independently scheduled compliance/retention assets.
    elt_dir = REPO_ROOT / "02-elt-and-orchestration"
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"PYTHONPATH", "FRAPPE_URL", "FRAPPE_API_KEY", "FRAPPE_API_SECRET"}
    }
    env["PYTHONPATH"] = str(elt_dir)
    env["FRAPPE_URL"] = ""
    probe = """
import json
from dagster import build_asset_context
import orchestration.definitions as d

# Verify scripts.* imports used by Dagster ops resolve without REPO_ROOT in PYTHONPATH
from eduoss.governance.retention import load_retention_policy, sweep_closed_tickets_to_archived
from eduoss.governance.statutory_vault import build_platform_status_from_lakehouse, publish_statutory_filing_vault
from eduoss.governance.compliance_audit import generate_compliance_report

# Verify daily_kanban_archive_sweep executes cleanly in dry/unconfigured mode
res = d.daily_kanban_archive_sweep(build_asset_context())
assert res["swept_count"] == 0

# Verify job asset selections isolate daily ELT from independently scheduled retention & compliance assets
daily_job = d.defs.resolve_job_def("eduoss_daily_elt_job")
daily_keys = {k.to_user_string() for k in daily_job.asset_layer.executable_asset_keys}
excluded = {
    "quarterly_compliance_audit_report",
    "daily_kanban_archive_sweep",
    "frappe_sql_archive_sweep",
    "annual_retention_disposition_review",
}
overlap = sorted(daily_keys & excluded)
assert not overlap, f"eduoss_daily_elt_job must exclude scheduled compliance/retention assets: {overlap}"

for job_name, expected_key in (
    ("daily_kanban_archive_sweep_job", "daily_kanban_archive_sweep"),
    ("frappe_sql_archive_sweep_job", "frappe_sql_archive_sweep"),
    ("annual_retention_disposition_review_job", "annual_retention_disposition_review"),
    ("eduoss_quarterly_compliance_job", "quarterly_compliance_audit_report"),
):
    j = d.defs.resolve_job_def(job_name)
    keys = {k.to_user_string() for k in j.asset_layer.executable_asset_keys}
    assert keys == {expected_key}, f"{job_name} resolved unexpected asset keys: {keys}"

print(json.dumps({"ok": True, "daily_count": len(daily_keys)}))
"""
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(elt_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, f"Dagster container subprocess probe failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"

    # 3. Container hardening check enforces Dagster DuckDB mem_limit headroom and disk temp_directory
    from eduoss.ops.hardening import audit_compose_hardening

    assert audit_compose_hardening(REPO_ROOT) == []

    # 4. dbt profiles.yml targets stay aligned with VALID_EDUOSS_ENVS (demo / sandbox / production) + lint
    import yaml

    from eduoss.ops.validate_env import VALID_EDUOSS_ENVS

    profiles = yaml.safe_load(
        (REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "profiles.yml").read_text(encoding="utf-8")
    )
    outputs = profiles["university_analytics"]["outputs"]
    for env_name in VALID_EDUOSS_ENVS:
        assert env_name in outputs, f"profiles.yml missing EDUOSS_ENV target {env_name!r}"
    assert "lint" in outputs and "dev" not in outputs

