"""Frappe Kanban archival, SQL/WORM cold archival, and annual retention disposition Dagster assets."""

import os
import sys
from typing import Any

from eduoss.core.clients import connect_duckdb
from dagster import AssetExecutionContext, asset

from orchestration.context import REPO_ROOT


@asset(
    group_name="retention_and_archival",
    description="Daily 7-day Kanban sweep moving untouched Closed Frappe tickets to warm Archived status.",
)
def daily_kanban_archive_sweep(context: AssetExecutionContext) -> dict[str, Any]:
    """Sweep `Closed` Frappe tickets untouched >= 7 days to warm `Archived` status (preserving 5 Kanban columns)."""
    from eduoss.governance.retention import load_retention_policy, sweep_closed_tickets_to_archived

    policy = load_retention_policy()
    frappe_url = os.getenv("FRAPPE_URL", "").strip().rstrip("/")
    if not frappe_url:
        context.log.info("FRAPPE_URL unset; returning dry-run empty Kanban sweep summary.")
        return {"swept_count": 0, "eligible_count": 0, "dry_run": True}

    ticketing_dir = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
    if ticketing_dir not in sys.path:
        sys.path.insert(0, ticketing_dir)
    from frappe_client import SharedFrappeClient, resolve_frappe_secret

    client = SharedFrappeClient(
        frappe_url,
        os.getenv("FRAPPE_USER", "Administrator"),
        resolve_frappe_secret("FRAPPE_PASSWORD", "admin"),
        timeout=15,
    )
    rows = client.list_resource(
        "HD Ticket",
        fields=["name", "subject", "status", "modified", "resolution_date", "custom_closed_at"],
        filters=[["status", "=", "Closed"]],
        limit_page_length=500,
    )
    summary = sweep_closed_tickets_to_archived(
        rows,
        update_ticket_status=lambda tid, patch: client.session.put(
            f"{client.base_url}/api/resource/HD Ticket/{tid}",
            json=patch,
            timeout=15,
        ).raise_for_status(),
        policy=policy,
    )
    context.log.info(f"Daily Kanban sweep moved {summary['swept_count']} ticket(s) to Archived.")
    return summary


@asset(
    group_name="retention_and_archival",
    description="365-day Frappe warm Archive -> lossless DuckDB/Parquet SQL + MinIO WORM archive.",
)
def frappe_sql_archive_sweep(context: AssetExecutionContext) -> dict[str, Any]:
    """Sweep `Archived` Frappe tickets older than 365 days into `archive_itsm.*` with SHA-256 parity."""
    from eduoss.governance.retention import (
        archive_warm_tickets_to_sql,
        build_minio_worm_uploader,
        load_retention_policy,
    )

    policy = load_retention_policy()
    frappe_url = os.getenv("FRAPPE_URL", "").strip().rstrip("/")
    if not frappe_url:
        return {"archived_ticket_count": 0, "parity_verified": True}

    ticketing_dir = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
    if ticketing_dir not in sys.path:
        sys.path.insert(0, ticketing_dir)
    from frappe_client import SharedFrappeClient, resolve_frappe_secret

    client = SharedFrappeClient(
        frappe_url,
        os.getenv("FRAPPE_USER", "Administrator"),
        resolve_frappe_secret("FRAPPE_PASSWORD", "admin"),
        timeout=15,
    )
    rows = client.list_resource(
        "HD Ticket",
        fields=[
            "name",
            "subject",
            "status",
            "ticket_type",
            "priority",
            "agent_group",
            "creation",
            "first_responded_on",
            "resolution_date",
            "total_hold_time",
            "agreement_status",
            "_user_tags",
            "custom_closed_at",
            "custom_term_code",
            "custom_epic_id",
            "custom_effort_band",
            "custom_work_category",
            "custom_retention_class",
            "custom_retain_until_fy",
            "custom_legal_hold",
            "custom_archived_to_sql_at",
        ],
        filters=[["status", "=", "Archived"]],
        limit_page_length=500,
    )
    summary = archive_warm_tickets_to_sql(
        rows,
        policy=policy,
        upload_worm_fn=build_minio_worm_uploader(policy.itsm_archive_bucket),
        stamp_frappe_fn=lambda tid, ts: client.session.put(
            f"{client.base_url}/api/resource/HD Ticket/{tid}",
            json={"custom_archived_to_sql_at": ts[:19].replace("T", " ")},
            timeout=15,
        ).raise_for_status(),
    )
    context.log.info(f"Archived {summary['archived_ticket_count']} warm ticket(s) to archive_itsm.*.")
    return summary


@asset(
    group_name="retention_and_archival",
    description="Annual FY-close Statutory Retention & Defensible Disposition Review Manifest (`report_only` default).",
)
def annual_retention_disposition_review(context: AssetExecutionContext) -> dict[str, Any]:
    """Generate annual FY-close Disposition Review Manifest honoring Legal Holds & GLBA 16 CFR 314.4(c)(6)(ii)."""
    from eduoss.governance.retention import (
        DEFAULT_ITSM_ARCHIVE_DB,
        evaluate_disposition_manifest,
        load_retention_policy,
    )

    policy = load_retention_policy()
    records: list[dict[str, Any]] = []
    if DEFAULT_ITSM_ARCHIVE_DB.is_file():
        con = connect_duckdb(DEFAULT_ITSM_ARCHIVE_DB, read_only=True)
        try:
            rows = con.execute(
                "SELECT ticket_id, retention_class, closed_at, academic_term, owner_office, legal_hold FROM archive_itsm.tickets"
            ).fetchall()
            for tid, rcls, closed_at, term_c, office, lhold in rows:
                records.append(
                    {
                        "record_id": f"ticket:{tid}",
                        "record_class": str(rcls or "general_helpdesk_tickets"),
                        "anchor_date": str(closed_at or "")[:10],
                        "term_code": str(term_c or ""),
                        "owner_office": str(office or ""),
                        "legal_hold": bool(lhold),
                    }
                )
        finally:
            con.close()
    manifest = evaluate_disposition_manifest(records, policy=policy)
    out_dir = REPO_ROOT / "data" / "audit"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"disposition_review_{manifest.as_of_date}.json"
    out_path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    context.log.info(
        f"Disposition review manifest written to {out_path} "
        f"(eligible={manifest.eligible_count}, held={manifest.held_count}, mode={manifest.disposition_mode})."
    )
    return manifest.model_dump()
