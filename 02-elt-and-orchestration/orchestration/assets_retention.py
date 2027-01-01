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
    """Sweep ``Closed`` Frappe tickets untouched >= 7 days to warm ``Archived`` status.

    Args:
        context: Dagster asset execution context for structured logging.

    Returns:
        Summary dictionary reporting ``swept_count``, ``eligible_count``, and
        dry-run status.
    """
    from eduoss.governance.retention import load_retention_policy, sweep_closed_tickets_to_archived

    # Load retention policy and short-circuit safely when Frappe is unconfigured.
    policy = load_retention_policy()
    frappe_url = os.getenv("FRAPPE_URL", "").strip().rstrip("/")
    if not frappe_url:
        # Log dry-run status and return zero counts when Frappe URL is unset.
        context.log.info("FRAPPE_URL unset; returning dry-run empty Kanban sweep summary.")
        return {"swept_count": 0, "eligible_count": 0, "dry_run": True}

    # Ensure ticketing helpers are importable and open an authenticated Frappe client.
    ticketing_dir = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
    if ticketing_dir not in sys.path:
        sys.path.insert(0, ticketing_dir)
    from frappe_client import SharedFrappeClient, resolve_frappe_secret

    # Connect to Frappe Helpdesk using configured credentials.
    client = SharedFrappeClient(
        frappe_url,
        # Read Frappe username and secret password via shared secret resolver.
        os.getenv("FRAPPE_USER", "Administrator"),
        resolve_frappe_secret("FRAPPE_PASSWORD", "admin"),
        timeout=15,
    )
    # Fetch all Closed HD Tickets for inactivity threshold evaluation.
    rows = client.list_resource(
        "HD Ticket",
        # Request closure timestamps needed to compute inactivity days.
        fields=["name", "subject", "status", "modified", "resolution_date", "custom_closed_at"],
        filters=[["status", "=", "Closed"]],
        limit_page_length=500,
    )
    # Transition eligible tickets to Archived while preserving the 5 Kanban columns.
    summary = sweep_closed_tickets_to_archived(
        rows,
        # Apply status transition per ticket via Frappe REST PUT.
        update_ticket_status=lambda tid, patch: client.session.put(
            f"{client.base_url}/api/resource/HD Ticket/{tid}",
            # Pass status patch JSON and enforce 15s HTTP timeout.
            json=patch,
            timeout=15,
        ).raise_for_status(),
        policy=policy,
    )
    # Emit summary count of archived tickets and return result.
    context.log.info(f"Daily Kanban sweep moved {summary['swept_count']} ticket(s) to Archived.")
    return summary


@asset(
    group_name="retention_and_archival",
    description="365-day Frappe warm Archive -> lossless DuckDB/Parquet SQL + MinIO WORM archive.",
)
def frappe_sql_archive_sweep(context: AssetExecutionContext) -> dict[str, Any]:
    """Sweep warm ``Archived`` Frappe tickets > 365 days into ``archive_itsm.*``.

    Args:
        context: Dagster asset execution context for structured logging.

    Returns:
        Summary dictionary containing ``archived_ticket_count`` and
        ``parity_verified``.
    """
    from eduoss.governance.retention import (
        archive_warm_tickets_to_sql,
        build_minio_worm_uploader,
        load_retention_policy,
    )

    # Load retention policy and exit cleanly when Frappe integration is disabled.
    policy = load_retention_policy()
    frappe_url = os.getenv("FRAPPE_URL", "").strip().rstrip("/")
    if not frappe_url:
        return {"archived_ticket_count": 0, "parity_verified": True}

    # Add ticketing module directory to sys.path and instantiate Frappe client.
    ticketing_dir = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
    if ticketing_dir not in sys.path:
        sys.path.insert(0, ticketing_dir)
    from frappe_client import SharedFrappeClient, resolve_frappe_secret

    # Connect to Frappe Helpdesk with resolved credentials.
    client = SharedFrappeClient(
        frappe_url,
        # Read Frappe username and resolve password from runtime secrets.
        os.getenv("FRAPPE_USER", "Administrator"),
        resolve_frappe_secret("FRAPPE_PASSWORD", "admin"),
        timeout=15,
    )
    # Fetch warm Archived tickets with governance, retention, and hold metadata fields.
    rows = client.list_resource(
        "HD Ticket",
        fields=[
            "name",
            # Include subject and SLA lifecycle status/type attributes.
            "subject",
            # Include SLA lifecycle timestamps and assignment group attributes.
            "status",
            "ticket_type",
            "priority",
            "agent_group",
            # Include ticket creation timestamp.
            "creation",
            # Include first-response, resolution, and hold-duration metrics.
            "first_responded_on",
            "resolution_date",
            "total_hold_time",
            # Include SLA status and user tags.
            "agreement_status",
            "_user_tags",
            # Include custom academic term, epic, retention, and legal-hold fields.
            "custom_closed_at",
            "custom_term_code",
            "custom_epic_id",
            # Include effort band and work category fields.
            "custom_effort_band",
            "custom_work_category",
            # Include retention class, FY expiry, legal hold, and SQL-archive stamp.
            "custom_retention_class",
            "custom_retain_until_fy",
            "custom_legal_hold",
            "custom_archived_to_sql_at",
        ],
        # Query only tickets currently in warm Archived status.
        filters=[["status", "=", "Archived"]],
        limit_page_length=500,
    )
    # Persist cold SQL/Parquet records, upload to MinIO WORM, and stamp Frappe rows.
    summary = archive_warm_tickets_to_sql(
        rows,
        policy=policy,
        # Build MinIO WORM uploader targeting the configured ITSM archive bucket.
        upload_worm_fn=build_minio_worm_uploader(policy.itsm_archive_bucket),
        # Stamp Frappe ticket with normalized UTC SQL-archive timestamp.
        stamp_frappe_fn=lambda tid, ts: client.session.put(
            f"{client.base_url}/api/resource/HD Ticket/{tid}",
            # Format ISO timestamp for MariaDB/Frappe datetime column.
            json={"custom_archived_to_sql_at": ts[:19].replace("T", " ")},
            timeout=15,
        ).raise_for_status(),
    )
    # Log archived ticket count and return summary dict.
    context.log.info(f"Archived {summary['archived_ticket_count']} warm ticket(s) to archive_itsm.*.")
    return summary


@asset(
    group_name="retention_and_archival",
    description="Annual FY-close Statutory Retention & Defensible Disposition Review Manifest (`report_only` default).",
)
def annual_retention_disposition_review(context: AssetExecutionContext) -> dict[str, Any]:
    """Generate annual FY-close Disposition Review Manifest honoring Legal Holds.

    Args:
        context: Dagster asset execution context for structured logging.

    Returns:
        Serialized ``DispositionManifest`` payload dictionary.
    """
    from eduoss.governance.retention import (
        DEFAULT_ITSM_ARCHIVE_DB,
        evaluate_disposition_manifest,
        load_retention_policy,
    )

    # Load retention schedule and collect archived ticket records if archive DB exists.
    policy = load_retention_policy()
    records: list[dict[str, Any]] = []
    if DEFAULT_ITSM_ARCHIVE_DB.is_file():
        con = connect_duckdb(DEFAULT_ITSM_ARCHIVE_DB, read_only=True)
        try:
            # Read archived ticket retention metadata under read-only DuckDB connection.
            rows = con.execute(
                "SELECT ticket_id, retention_class, closed_at, academic_term, owner_office, legal_hold FROM archive_itsm.tickets"
            ).fetchall()
            for tid, rcls, closed_at, term_c, office, lhold in rows:
                # Normalize each row into the canonical retention evaluation input shape.
                records.append(
                    {
                        "record_id": f"ticket:{tid}",
                        "record_class": str(rcls or "general_helpdesk_tickets"),
                        "anchor_date": str(closed_at or "")[:10],
                        # Include academic term code alongside anchor date.
                        "term_code": str(term_c or ""),
                        # Preserve owning office and legal hold flag for disposition review.
                        "owner_office": str(office or ""),
                        "legal_hold": bool(lhold),
                    }
                )
        finally:
            con.close()
    # Evaluate retention windows and emit the dated JSON review manifest under data/audit.
    manifest = evaluate_disposition_manifest(records, policy=policy)
    out_dir = REPO_ROOT / "data" / "audit"
    out_dir.mkdir(parents=True, exist_ok=True)
    # Write serialized manifest JSON to data/audit and log disposition counts.
    out_path = out_dir / f"disposition_review_{manifest.as_of_date}.json"
    out_path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    # Log eligible/held counts and active disposition mode for audit telemetry.
    context.log.info(
        f"Disposition review manifest written to {out_path} "
        f"(eligible={manifest.eligible_count}, held={manifest.held_count}, mode={manifest.disposition_mode})."
    )
    return manifest.model_dump()
