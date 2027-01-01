"""Dagster failure, academic calendar, intraday census, quarantine triage, and Frappe intake sensors."""

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import requests
from dagster import (
    DefaultSensorStatus,
    RunFailureSensorContext,
    RunRequest,
    SensorEvaluationContext,
    SkipReason,
    run_failure_sensor,
    sensor,
)

from orchestration.context import REPO_ROOT, _duckdb_path, _open_frappe_client
from orchestration.schedules import full_elt_job, intraday_bi_refresh_job
from frappe_client import render_ticket_brief_html, render_ticket_brief_text, resolve_steward_title
from frappe_webhook_router import build_quarantine_table_alert_map, route_quarantine_alert
from eduoss.core.secrets import get_secret
from eduoss.contracts.api import MlflowExperimentSpec
from eduoss.contracts.governance import resolve_classification_tags, resolve_domain_owner
from eduoss.core.clients import ensure_mlflow_experiment, resolve_reachable_mlflow_uri, connect_duckdb, get_http_session
from eduoss.core.urls import resolve_service_url, resolve_internal_service_url


@run_failure_sensor(
    default_status=DefaultSensorStatus.RUNNING,
)
def elt_failure_alert_sensor(context: RunFailureSensorContext) -> None:
    r"""Emit structured JSONL incident alert and webhook on scheduled job failure.

    Args:
        context: Dagster run-failure sensor context containing job and error details.
    """
    # Build structured JSONL failure payload with UTC timestamp and run metadata.
    alert = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "job_name": context.dagster_run.job_name,
        # Capture failed Dagster run ID and raw exception message.
        "run_id": context.dagster_run.run_id,
        "error": context.failure_event.message,
    }
    # Append alert line to both audit and log JSONL files for durability.
    line = json.dumps(alert) + "\n"
    for alert_dir in (REPO_ROOT / "data" / "audit", REPO_ROOT / "logs"):
        # Ensure target alert directory exists before appending JSONL entry.
        alert_dir.mkdir(parents=True, exist_ok=True)
        alert_file = alert_dir / "dagster_failure_alerts.jsonl"
        with alert_file.open("a", encoding="utf-8") as fh:
            fh.write(line)
    # Log failure summary to Dagster run logger.
    context.log.error(f"ELT FAILURE ALERT recorded to data/audit/dagster_failure_alerts.jsonl: {alert}")

    # Skip outbound email/webhook/Frappe alerts when shadow mode is active.
    alert_mode = os.getenv("ALERT_MODE", "live").strip().lower()
    if alert_mode == "shadow":
        context.log.info("ALERT_MODE=shadow active; skipping external webhook/SMTP/Frappe delivery.")
        return

    # Construct shared structured incident brief for SMTP, webhook, and Frappe alerts.
    run_id_str = str(alert["run_id"])
    job_name_str = str(alert["job_name"])
    # Truncate failure excerpt to 1500 chars for ticket and email payloads.
    err_str = str(alert["error"]).strip()[:1500]
    brief_kwargs: dict[str, Any] = {
        "summary": f"Scheduled job {job_name_str} failed on run {run_id_str[:8]} at {alert['timestamp_utc']}.",
        # Instruct operator on triage and re-run steps.
        "deliverable": (
            "Identify and resolve the failing step, then re-run the job so BI snapshots and "
            "Portal health status return to current."
        ),
        # Attach pipeline job name, short run ID, and UTC timestamp details.
        "details": (
            ("Pipeline job", job_name_str),
            ("Run ID", run_id_str[:8]),
            ("Timestamp (UTC)", str(alert["timestamp_utc"])),
        ),
        # Attach bounded failure log excerpt and deep links to Dagster + Cookbook.
        "code_label": "Failure excerpt",
        "code_excerpt": err_str,
        # Include deep links to the Dagster run log and Cookbook triage runbook.
        "links": (
            ("Dagster Run Log", resolve_service_url("dagster", f"/dagster/runs/{run_id_str}", context="ticket")),
            (
                "Cookbook Incident & Quarantine Triage",
                resolve_service_url("cookbook", "/cookbook/runbooks/incident-quarantine-and-drift-triage/", context="ticket"),
            ),
        ),
    }

    # Send optional multipart text/HTML SMTP alert when SMTP host and recipient exist.
    smtp_host = os.getenv("SMTP_HOST", os.getenv("EMAIL_SMTP_HOST", "")).strip()
    mail_to = os.getenv("ALERT_EMAIL_TO", os.getenv("EMAIL_INTAKE_ADDRESS", "")).strip()
    if smtp_host and mail_to:
        # Import smtplib lazily only when SMTP alerting is configured.
        import smtplib
        from email.message import EmailMessage

        # Resolve SMTP port, STARTTLS toggle, and optional auth credentials.
        smtp_port = int(os.getenv("SMTP_PORT", os.getenv("EMAIL_SMTP_PORT", "1025")) or "1025")
        use_tls = os.getenv("SMTP_USE_STARTTLS", os.getenv("EMAIL_SMTP_STARTTLS", "false")).strip().lower() in {"1", "true", "yes"}
        # Read optional SMTP username and secret password via runtime_secrets.
        smtp_user = os.getenv("SMTP_USER", "").strip()
        smtp_pw = get_secret("EMAIL_SMTP_PASSWORD", "")
        # Render email-context deep links for external mail clients.
        email_brief_kwargs = {
            **brief_kwargs,
            "links": (
                # Link Dagster Run Log using email URL context.
                ("Dagster Run Log", resolve_service_url("dagster", f"/dagster/runs/{run_id_str}", context="email")),
                (
                    "Cookbook Incident & Quarantine Triage",
                    resolve_service_url(
                        # Resolve email-context Cookbook runbook URL.
                        "cookbook",
                        "/cookbook/runbooks/incident-quarantine-and-drift-triage/",
                        context="email",
                    ),
                ),
            ),
        }
        # Populate EmailMessage headers and attach plain-text plus HTML bodies.
        msg = EmailMessage()
        msg["Subject"] = f"[edu-oss] Pipeline attention needed: {job_name_str} ({run_id_str[:8]})"
        msg["From"] = os.getenv("MAIL_FROM", mail_to)
        # Set recipient and attach multipart text + HTML incident brief.
        msg["To"] = mail_to
        msg.set_content(render_ticket_brief_text(**email_brief_kwargs))
        msg.add_alternative(render_ticket_brief_html(**email_brief_kwargs), subtype="html")
        try:
            # Open SMTP connection, upgrade with STARTTLS if enabled, and send alert.
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as client:
                if use_tls:
                    client.starttls()
                # Authenticate only when both SMTP user and password are configured.
                if smtp_user and smtp_pw:
                    client.login(smtp_user, smtp_pw)
                # Transmit multipart incident alert message over SMTP.
                client.send_message(msg)
        except (OSError, smtplib.SMTPException) as exc:
            context.log.warning(f"SMTP failure alert skipped ({exc}).")

    # Post compact incident notification to configured Slack/Teams webhook URL.
    webhook_url = os.getenv("ALERT_WEBHOOK_URL", "").strip()
    if webhook_url:
        try:
            # Deliver webhook JSON payload with bounded 400-char failure excerpt.
            get_http_session().post(
                webhook_url,
                # Format short Slack/Teams-compatible text payload with run ID.
                json={
                    "text": f"[edu-oss] Pipeline {job_name_str} (run {run_id_str[:8]}) needs review: {err_str[:400]}"
                },
                # Enforce 10-second webhook HTTP timeout.
                timeout=10,
            ).raise_for_status()
        except requests.RequestException as exc:
            context.log.warning(f"Failed to deliver alert webhook to {webhook_url}: {exc}")

    # Open urgent Frappe Helpdesk ticket assigned to IR Core Analytics stewards.
    frappe_url = resolve_internal_service_url("frappe")
    job_alert_code = f"JOB_FAILURE_{job_name_str.upper()}"
    routed_fail = route_quarantine_alert(job_alert_code, err_str or f"Job {job_name_str} failed.")
    try:
        client = _open_frappe_client(frappe_url, timeout=10)
        # Create Urgent Frappe HD Ticket summarizing the failed Dagster job.
        client.create_ticket(
            subject=f"[{routed_fail['priority']}] Dagster Failure: {job_name_str} ({run_id_str[:8]})",
            description=render_ticket_brief_html(**brief_kwargs),
            # Route failure severity and owning queue from intake_schemas.yaml.
            priority="Urgent" if routed_fail["priority"] == "P1_Critical" else "High",
            agent_group=str(routed_fail["queue"]),
            ticket_type="Dashboard Access or Bug",
            # Identify Dagster alert bot as ticket raiser.
            raised_by="dagster-alerts@eduoss.local",
        )
    except (requests.RequestException, ValueError) as exc:
        context.log.warning(f"Frappe failure ticket skipped ({exc}).")


def evaluate_calendar_milestones(
    duckdb_path: Path,
    target_date: str | None = None,
) -> list[RunRequest] | SkipReason:
    """Inspect institutional calendar for census, midterm, EOT, and R2T4 milestones.

    Args:
        duckdb_path: Path to the DuckDB lakehouse database.
        target_date: Optional ``YYYY-MM-DD`` override date; defaults to today.

    Returns:
        List of Dagster ``RunRequest`` objects for matching milestones, or a
        ``SkipReason`` when none apply.
    """
    # Skip safely until DuckDB lakehouse file has been materialized.
    if not duckdb_path.exists():
        return SkipReason("Lakehouse DuckDB not initialized yet.")
    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        # Prefer dim_institutional_calendar when present; fall back to dim_academic_calendar.
        has_inst = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'main_gold' AND table_name = 'dim_institutional_calendar'"
        ).fetchone()
        # Choose calendar table and milestone column projection accordingly.
        use_inst = bool(has_inst and has_inst[0] > 0)
        tbl_name = "main_gold.dim_institutional_calendar" if use_inst else "main_gold.dim_academic_calendar"
        # Select R2T4 and campus-break flags directly when institutional calendar exists.
        cols = (
            "career_code, term_code, is_census_day, is_midterm_day, is_eot_day, "
            "is_r2t4_60pct_day, is_campus_break_or_closure, CAST(calendar_date AS VARCHAR) AS milestone_date"
            if use_inst
            # Synthesize FALSE placeholders when falling back to legacy `dim_academic_calendar`.
            else "career_code, term_code, is_census_day, is_midterm_day, is_eot_day, "
            "FALSE AS is_r2t4_60pct_day, FALSE AS is_campus_break_or_closure, CAST(calendar_date AS VARCHAR) AS milestone_date"
        )
        # Filter to rows matching any active milestone flag.
        cond = (
            "(is_census_day IS TRUE OR is_midterm_day IS TRUE OR is_eot_day IS TRUE OR is_r2t4_60pct_day IS TRUE)"
            if use_inst
            # Legacy dim_academic_calendar omits R2T4 60% milestone flag.
            else "(is_census_day IS TRUE OR is_midterm_day IS TRUE OR is_eot_day IS TRUE)"
        )
        if target_date is not None:
            # Query milestones for the caller-supplied target_date override.
            hits = con.execute(
                f"""
                SELECT {cols}
                FROM {tbl_name}
                WHERE calendar_date = CAST(? AS DATE)
                  AND {cond}
                ORDER BY term_code, career_code;
                """,
                # Bind explicit YYYY-MM-DD target_date override parameter.
                [target_date],
            ).fetchall()
        else:
            # Query milestones matching DuckDB CURRENT_DATE.
            hits = con.execute(
                f"""
                SELECT {cols}
                FROM {tbl_name}
                WHERE calendar_date = CURRENT_DATE
                  AND {cond}
                ORDER BY term_code, career_code;
                """
            ).fetchall()
    finally:
        # Close read-only DuckDB connection before grouping milestone hits.
        con.close()

    # Skip cleanly when no institutional or academic milestones match today.
    if not hits:
        return SkipReason("No career census, midterm, EOT, or R2T4 60% milestone scheduled for today.")

    # Group milestone hits by (milestone_type, term_code, date) across career codes.
    grouped: dict[tuple[str, str, str], tuple[list[str], bool]] = {}
    for career_code, term_code, is_census, is_midterm, is_eot, is_r2t4, is_brk, m_date in hits:
        # Check each milestone boolean flag for the current career/date row.
        for flag, m_type in (
            (is_census, "census"),
            # Map midterm, EOT, and R2T4 60% calendar flags to canonical milestone types.
            (is_midterm, "midterm"),
            (is_eot, "eot"),
            # Map R2T4 60% threshold date flag onto milestone grouping.
            (is_r2t4, "r2t4_60pct"),
        ):
            if flag:
                # Accumulate career codes and propagate campus break flag if true.
                bucket, _brk_flag = grouped.setdefault((m_type, str(term_code), str(m_date)), ([], False))
                bucket.append(str(career_code))
                # Mark grouped milestone request as falling on a campus break if any row is flagged.
                if is_brk:
                    grouped[(m_type, str(term_code), str(m_date))] = (bucket, True)

    # Emit one idempotent RunRequest per grouped milestone/term/date combination.
    requests_out: list[RunRequest] = []
    for (m_type, term_code, m_date), (careers, is_brk) in sorted(grouped.items()):
        careers_csv = ",".join(sorted(set(careers)))
        # Construct tagged Dagster RunRequest keyed by milestone, term, and date.
        requests_out.append(
            RunRequest(
                run_key=f"milestone:{m_type}:{term_code}:{m_date}",
                # Attach milestone, snapshot type, term, careers, and break tags.
                tags={
                    "eduoss/milestone": m_type,
                    "eduoss/snapshot_type": "eot" if m_type == "r2t4_60pct" else m_type,
                    "eduoss/term_code": term_code,
                    # Serialize sorted career CSV, milestone date, and campus break flag.
                    "eduoss/careers": careers_csv,
                    "eduoss/milestone_date": m_date,
                    "eduoss/campus_break": "true" if is_brk else "false",
                },
            )
        )
    return requests_out


def evaluate_statutory_deadline_alerts(
    duckdb_path: Path,
    target_date: str | None = None,
    within_days: int = 7,
) -> list[dict[str, object]]:
    """Return statutory filing windows closing within ``within_days``.

    Args:
        duckdb_path: Path to the DuckDB lakehouse database.
        target_date: Optional ``YYYY-MM-DD`` reference date; defaults to today.
        within_days: Lookahead horizon in days for upcoming statutory deadlines.

    Returns:
        List of dictionaries describing each upcoming statutory filing event.
    """
    # Return empty immediately if the lakehouse database is absent.
    if not duckdb_path.exists():
        return []
    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        # Verify fct_institutional_planning_events exists before querying deadlines.
        has_ev = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'main_gold' AND table_name = 'fct_institutional_planning_events'"
        ).fetchone()
        # Return empty list when planning events mart is not yet materialized.
        if not has_ev or has_ev[0] == 0:
            return []
        # Bind target_date parameter thrice for end_date comparison and days_remaining.
        ref_expr = "CAST(? AS DATE)" if target_date is not None else "CURRENT_DATE"
        params = [target_date] if target_date is not None else []
        # Query statutory filing windows closing within the configured lookahead days.
        rows = con.execute(
            f"""
            SELECT event_id, event_name, event_owner, CAST(end_date AS VARCHAR),
                   (end_date - {ref_expr}) AS days_remaining, accreditation_ref
            FROM main_gold.fct_institutional_planning_events
            WHERE event_category = 'STATUTORY_FILING'
              AND end_date >= {ref_expr}
              AND (end_date - {ref_expr}) <= ?
            ORDER BY end_date, event_id;
            """,
            # Supply three date parameters (when overridden) plus lookahead horizon.
            [*params, *params, *params, within_days],
        ).fetchall()
        # Normalize SQL result tuples into plain dictionaries for downstream consumers.
        return [
            {
                "event_id": r[0],
                "event_name": r[1],
                "event_owner": r[2],
                # Cast days_remaining to int and preserve accreditation reference.
                "end_date": r[3],
                "days_remaining": int(r[4]),
                "accreditation_ref": r[5],
            }
            # Convert each DuckDB result tuple into an event summary dict.
            for r in rows
        ]
    finally:
        # Close read-only DuckDB connection before returning statutory deadlines.
        con.close()


def evaluate_recurring_filing_epics(
    duckdb_path: Path,
    *,
    projects_db_path: Path | None = None,
    target_date: str | None = None,
    within_days: int = 30,
) -> list[dict[str, object]]:
    """Idempotently spawn T-30d Recurring Filing Epics from upcoming deadlines.

    Args:
        duckdb_path: Path to the DuckDB lakehouse database.
        projects_db_path: Optional override path for the Projects SQLite store.
        target_date: Optional ``YYYY-MM-DD`` reference date; defaults to today.
        within_days: Lookahead horizon in days for spawning recurring epics.

    Returns:
        List of newly created epic summary dictionaries.
    """
    # Query upcoming statutory deadlines within the configured lookahead window.
    upcoming = evaluate_statutory_deadline_alerts(duckdb_path, target_date=target_date, within_days=within_days)
    if not upcoming:
        return []
    # Add BI and AI assistant directories so ProjectsStore can be imported.
    bi_dir = str(REPO_ROOT / "04-bi-and-analytics")
    ai_dir = str(REPO_ROOT / "04-bi-and-analytics" / "ai_assistant")
    # Ensure ProjectsStore package paths are present on sys.path.
    for p in (bi_dir, ai_dir):
        if p not in sys.path:
            sys.path.insert(0, p)
    from ai_assistant.projects_store import ProjectsStore

    # Ensure one idempotent statutory_permanent epic exists per upcoming filing window.
    store = ProjectsStore(projects_db_path)
    spawned: list[dict[str, object]] = []
    for ev in upcoming:
        # Normalize event ID, name, and 10-character ISO closing date.
        ev_id = str(ev.get("event_id") or "statutory")
        ev_name = str(ev.get("event_name") or ev_id)
        end_dt = str(ev.get("end_date") or "")[:10]
        # Skip events lacking a valid closing date string.
        if not end_dt:
            continue
        # Select SOP-02 for state/NSC filings and SOP-01 for federal IPEDS filings.
        sop_id = "SOP-02" if any(k in ev_name.lower() for k in ("slds", "nsc", "state")) else "SOP-01"
        # Idempotently create or reuse statutory_permanent recurring epic for this cycle.
        epic, created = store.ensure_calendar_recurring_epic(
            cycle_code=ev_id,
            # Derive reporting year from ISO closing date and pass SOP playbook ID.
            term_code=end_dt[:4],
            window_open_date=end_dt,
            sop_id=sop_id,
        )
        # Track only newly spawned epics in the returned list.
        if created:
            spawned.append({"epic_id": epic["epic_id"], "event_name": ev_name, "sop_id": sop_id})
    return spawned


@sensor(job=full_elt_job)
def academic_calendar_milestone_sensor() -> list[RunRequest] | SkipReason:
    """Trigger snapshot builds and T-30d Recurring Filing Epics from milestones.

    Returns:
        List of milestone ``RunRequest`` objects or a ``SkipReason``.
    """
    try:
        evaluate_recurring_filing_epics(_duckdb_path())
    except (OSError, ValueError, ImportError, duckdb.Error):
        pass
    return evaluate_calendar_milestones(_duckdb_path())


def evaluate_intraday_census_delta(
    duckdb_path: Path,
    target_date: str | None = None,
    now: datetime | None = None,
) -> list[RunRequest] | SkipReason:
    """Gate intra-day BI delta refreshes to Add/Drop or Census +/-3 days.

    Args:
        duckdb_path: Path to the DuckDB lakehouse database.
        target_date: Optional ``YYYY-MM-DD`` calendar date override.
        now: Optional UTC timestamp override for blackout and run-key bucketing.

    Returns:
        Single-element ``RunRequest`` list when active, or a ``SkipReason``.
    """
    from ingestion.connectors.sql_sis import is_in_peak_blackout_window

    # Defer intra-day refreshes during configured ERP peak blackout windows.
    in_blackout, active_win = is_in_peak_blackout_window(now=now)
    if in_blackout:
        return SkipReason(f"Deferred intra-day census refresh during ERP blackout window ({active_win}).")
    # Exit cleanly when DuckDB lakehouse has not been created yet.
    if not duckdb_path.exists():
        return SkipReason("Lakehouse DuckDB not initialized yet.")

    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        # Ensure dim_institutional_calendar is materialized before querying flags.
        has_inst = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'main_gold' AND table_name = 'dim_institutional_calendar'"
        ).fetchone()
        # Skip until dim_institutional_calendar exists in main_gold.
        if not has_inst or has_inst[0] == 0:
            return SkipReason("dim_institutional_calendar not materialized yet.")
        # Fetch Add/Drop, census proximity, break, and weekend flags for target date.
        ref_expr = "CAST(? AS DATE)" if target_date is not None else "CURRENT_DATE"
        params = [target_date] if target_date is not None else []
        # Query UG calendar row first, falling back to ALL career code.
        row = con.execute(
            f"""
            SELECT CAST(calendar_date AS VARCHAR), term_code, is_add_drop_window,
                   days_from_census, is_campus_break_or_closure, is_weekend
            FROM main_gold.dim_institutional_calendar
            WHERE calendar_date = {ref_expr}
              AND career_code IN ('UG', 'ALL')
            ORDER BY CASE WHEN career_code = 'UG' THEN 0 ELSE 1 END
            LIMIT 1;
            """,
            # Bind optional target_date override parameter.
            params,
        ).fetchone()
    finally:
        con.close()

    # Skip when no calendar row exists or when today is a break/weekend.
    if not row:
        return SkipReason("No calendar row found for target date.")
    cal_dt, term_code, is_add_drop, days_from_census, is_break, is_wknd = row
    # Defer refreshes during campus closures, holidays, or weekends.
    if is_break or is_wknd:
        return SkipReason(f"Deferred intra-day census refresh on weekend/campus break ({cal_dt}).")
    # Trigger intra-day refresh only during Add/Drop or within +/-3 days of census.
    near_census = days_from_census is not None and abs(int(days_from_census)) <= 3
    if not (is_add_drop or near_census):
        return SkipReason(f"Outside Add/Drop or Census +/-3d window ({cal_dt}).")
    # Bucket run_key by UTC hour so intra-day refreshes stay deduplicated per hour.
    bucket_hr = (now or datetime.now(UTC)).strftime("%H")
    return [
        RunRequest(
            run_key=f"intraday-census:{cal_dt}:{bucket_hr}",
            # Tag run with trigger source, active term, and calendar date.
            tags={
                "eduoss/trigger": "intraday_census_calendar",
                "eduoss/term_code": str(term_code or ""),
                "eduoss/calendar_date": str(cal_dt),
            },
        )
    ]


@sensor(job=intraday_bi_refresh_job, minimum_interval_seconds=14400)
def intraday_census_calendar_sensor() -> list[RunRequest] | SkipReason:
    """Automatically schedule intra-day BI refreshes during Add/Drop & Census weeks outside breaks/blackouts."""
    return evaluate_intraday_census_delta(_duckdb_path())


def evaluate_quarantine_triage(
    duckdb_path: Path,
    cursor_raw: str | None = None,
    open_subjects: set[str] | None = None,
) -> tuple[str, list[dict[str, str]], str]:
    """Inspect quarantine views idempotently against cursor and open tickets.

    Args:
        duckdb_path: Path to the DuckDB lakehouse database.
        cursor_raw: Serialized JSON cursor holding previous quarantine counts.
        open_subjects: Set of currently open Frappe ticket subjects to deduplicate.

    Returns:
        Tuple ``(next_cursor_json, tickets_to_create, status_reason)``.
    """
    # Parse prior quarantine counts from serialized sensor cursor JSON.
    prev_counts: dict[str, int] = {}
    if cursor_raw:
        try:
            # Decode JSON object mapping quarantine rule code -> prior row count.
            loaded = json.loads(cursor_raw)
            if isinstance(loaded, dict):
                prev_counts = {str(k): int(v) for k, v in loaded.items()}
        # Ignore corrupted cursor strings and default to empty baseline counts.
        except (ValueError, TypeError):
            prev_counts = {}

    # Exit cleanly before opening DuckDB when lakehouse file does not exist yet.
    if not duckdb_path.exists():
        return json.dumps(prev_counts, sort_keys=True), [], "Lakehouse DuckDB not initialized yet."

    # Open the lakehouse DuckDB read-only and map canonical quarantine views to alert codes.
    con = connect_duckdb(duckdb_path, read_only=True)
    current_counts: dict[str, int] = {}
    table_by_code: dict[str, str] = {}
    # Load table-to-alert-code overrides dynamically from intake_schemas.yaml.
    known_alert_codes = build_quarantine_table_alert_map()
    try:
        from eduoss.contracts.governance import discover_quarantine_tables

        # Query every discovered quarantine table for non-zero row counts.
        for q_schema, q_table in discover_quarantine_tables(con):
            code = known_alert_codes.get(q_table.lower(), q_table.upper())
            try:
                # Record non-zero quarantine counts keyed by triage rule code.
                row = con.execute(f'SELECT COUNT(*) FROM "{q_schema}"."{q_table}";').fetchone()
                cnt = int(row[0]) if row else 0
                # Store non-zero row count and source quarantine table name.
                if cnt > 0:
                    current_counts[code] = cnt
                    table_by_code[code] = q_table
            # Skip any quarantine view that cannot be queried cleanly.
            except duckdb.Error:
                continue
    finally:
        con.close()

    # Serialize next cursor state and return early when all quarantine views are empty.
    next_cursor = json.dumps(current_counts, sort_keys=True)
    if not current_counts:
        return next_cursor, [], "Zero quarantined rows in main_quarantine."

    # Deduplicate new triage tickets against already-open Frappe subjects.
    existing = open_subjects or set()
    tickets_to_create: list[dict[str, str]] = []
    for code, cnt in sorted(current_counts.items()):
        # Skip rules whose counts have not changed or already have an open ticket.
        if prev_counts.get(code) == cnt:
            continue
        # Fall back to GovernanceManifest domain owner when no explicit rule matches.
        fallback_owner = resolve_domain_owner(table_name=table_by_code.get(code, ""))
        # Route alert code through intake_schemas.yaml with Domain Steward fallback.
        ticket = route_quarantine_alert(
            code,
            f"Detected {cnt} quarantined records in DuckDB main_quarantine.",
            # Pass Domain Steward fallback in case no explicit rule exists.
            fallback_steward=fallback_owner,
        )
        if ticket["subject"] in existing:
            continue
        # Resolve friendly steward title and render HTML ticket brief body.
        steward_name = str(ticket.get("steward_title") or resolve_steward_title(str(ticket.get("assigned_steward") or "")))
        # Build HTML description summarizing impact without exposing student PII.
        friendly_desc = render_ticket_brief_html(
            # Summarize quarantine impact without leaking student PII.
            summary=(
                f"Overnight data quality checks quarantined {cnt} unmapped record(s) under {code} "
                "so official dashboards and statutory marts remain unaffected."
            ),
            # Instruct steward to confirm authoritative crosswalk mapping.
            deliverable=(
                "Confirm the authoritative crosswalk mapping for the unmapped source code(s) and "
                "re-run the pipeline to clear the quarantine table."
            ),
            # Attach assigned steward, quarantined row count, and rule identifier.
            details=(
                ("Assigned steward", steward_name),
                ("Quarantined rows", str(cnt)),
                # Display quarantine rule identifier in ticket details table.
                ("Rule", code),
            ),
            links=(
                (
                    # Link Cookbook runbook, Dagster automation, and OpenMetadata catalog.
                    "Cookbook Incident & Quarantine Triage",
                    resolve_service_url("cookbook", "/cookbook/runbooks/incident-quarantine-and-drift-triage/", context="ticket"),
                ),
                # Link Dagster automation page and OpenMetadata governance portal.
                ("Dagster Automation", resolve_service_url("dagster", "/dagster/automation", context="ticket")),
                ("OpenMetadata Governance Catalog", resolve_service_url("governance", "/governance/", context="ticket")),
            ),
        )
        # Append normalized Frappe HD Ticket creation payload.
        tickets_to_create.append(
            {
                "subject": str(ticket["subject"]),
                "description": friendly_desc,
                "priority": "High" if ticket["priority"] == "P2_Urgent" else "Medium",
                # Route to steward queue and stamp Dagster alert sender address.
                "agent_group": str(ticket["queue"]),
                "raised_by": "dagster-alerts@eduoss.local",
            }
        )

    # Return updated cursor and ticket creation payloads (or skip summary).
    if not tickets_to_create:
        return next_cursor, [], f"Quarantine findings already ticketed/tracked: {sorted(current_counts.items())}"
    return next_cursor, tickets_to_create, f"Opened Frappe Helpdesk tickets for quarantine findings: {sorted(current_counts.items())}"


@sensor(minimum_interval_seconds=3600)
def frappe_quarantine_triage_sensor(context: SensorEvaluationContext) -> SkipReason:
    """Idempotently open Frappe steward tickets for new ``quarantine_*`` rows.

    Args:
        context: Dagster sensor evaluation context with persisted cursor state.

    Returns:
        ``SkipReason`` summarizing whether tickets were opened or skipped.
    """
    duckdb_path = _duckdb_path()
    frappe_url = resolve_internal_service_url("frappe")
    # Track open ticket subjects and Frappe client handle across probe and creation.
    open_subjects: set[str] = set()
    client: Any = None
    try:
        # Collect open HD Ticket subjects so duplicate quarantine tickets are avoided.
        client = _open_frappe_client(frappe_url, timeout=10)
        for item in client.list_resource("HD Ticket", fields=["subject", "status"], limit_page_length=500):
            # Ignore resolved/closed tickets so recurring findings can reopen if needed.
            if str(item.get("status", "")) not in {"Resolved", "Closed"} and item.get("subject"):
                open_subjects.add(str(item["subject"]))
    except (requests.RequestException, ValueError):
        client = None

    # Evaluate DuckDB quarantine tables against cursor and open ticket subjects.
    next_cursor, tickets_to_create, reason = evaluate_quarantine_triage(
        duckdb_path=duckdb_path,
        cursor_raw=context.cursor,
        # Deduplicate against open HD Ticket subjects fetched above.
        open_subjects=open_subjects,
    )
    # Persist updated cursor and return early when zero new tickets are needed.
    if not tickets_to_create:
        context.update_cursor(next_cursor)
        return SkipReason(reason)
    # Defer ticket creation when Frappe client could not connect.
    if client is None:
        return SkipReason(f"Pending quarantine tickets ({len(tickets_to_create)}); Frappe unreachable.")

    try:
        # Submit newly detected quarantine steward tickets to Frappe Helpdesk.
        for payload in tickets_to_create:
            client.post_resource("HD Ticket", payload)
    except requests.RequestException as exc:
        return SkipReason(f"Quarantine ticket creation failed ({exc}).")
    # Commit cursor only after Frappe ticket creation succeeds.
    context.update_cursor(next_cursor)
    return SkipReason(reason)


def evaluate_intake_governance(
    tickets: list[dict[str, object]],
    *,
    attachments_by_ticket: dict[str, list[str]] | None = None,
    existing_comments_by_ticket: dict[str, list[str]] | None = None,
    duckdb_path: Path | None = None,
) -> list[dict[str, str]]:
    """Evaluate open Frappe HD Tickets for FERPA risk and survey cooldowns.

    Args:
        tickets: Open Frappe HD Ticket dictionaries to screen.
        attachments_by_ticket: Mapping of ticket ID to attached filenames.
        existing_comments_by_ticket: Mapping of ticket ID to prior comment bodies.
        duckdb_path: Optional DuckDB lakehouse path for calendar conflict checks.

    Returns:
        List of comment payloads ready to post on flagged tickets.
    """
    # Import FERPA PII risk and survey calendar guard helpers directly.
    from configure_email import assess_inbound_email_ferpa_risk
    from survey_calendar_guard import check_survey_window_conflicts

    assess_ferpa = assess_inbound_email_ferpa_risk
    check_survey = check_survey_window_conflicts

    # Normalize optional ticket attachment, comment, and DuckDB path inputs.
    att_map = attachments_by_ticket or {}
    cmt_map = existing_comments_by_ticket or {}
    db_path = duckdb_path or _duckdb_path()
    # Collect governance notice comments across all open HD Tickets.
    comments_to_post: list[dict[str, str]] = []

    for ticket in tickets:
        # Skip tickets missing identifiers or already in Resolved/Closed states.
        tname = str(ticket.get("name") or "").strip()
        if not tname:
            continue
        # Only screen active tickets outside Resolved/Closed states.
        status = str(ticket.get("status") or "").strip()
        if status in {"Resolved", "Closed"}:
            continue
        # Extract subject, body, and prior comment text for idempotent screening.
        subj = str(ticket.get("subject") or "")
        desc = str(ticket.get("description") or "")
        prior_blob = "\n".join(cmt_map.get(tname, []))

        # 1. Inbound email / ticket FERPA & bulk-attachment screening
        if "[FERPA / GLBA INTAKE NOTICE]" not in prior_blob:
            risk = assess_ferpa(subj, desc, att_map.get(tname, ()))
            # Emit FERPA/GLBA warning banner when risk assessment flags content.
            if bool(risk.get("flagged")) and str(risk.get("warning_banner") or ""):
                # Queue idempotent FERPA/GLBA intake notice comment.
                comments_to_post.append(
                    {
                        "ticket_name": tname,
                        "comment_type": "Comment",
                        "content": str(risk["warning_banner"]),
                    }
                )

        # 2. Structured Campus Human-Subjects Survey 30-day cooldown & calendar blackout check
        ttype = str(ticket.get("ticket_type") or "").strip()
        s_date = str(ticket.get("custom_proposed_start_date") or "").strip()
        e_date = str(ticket.get("custom_proposed_end_date") or "").strip()
        # Run cooldown check when survey type and both window dates are populated.
        if (
            ttype == "Campus Human-Subjects Survey"
            # Require non-empty start and end dates before running calendar check.
            and s_date
            and e_date
            and "[SURVEY COOLDOWN / CALENDAR NOTICE]" not in prior_blob
        ):
            # Normalize instrument code and evaluate survey cooldown/blackout conflicts.
            inst_code = str(ticket.get("custom_instrument_code") or "CAMPUS_SURVEY").strip() or "CAMPUS_SURVEY"
            try:
                # Check proposed survey window against institutional calendar & 30d cooldown.
                res = check_survey(inst_code, s_date, e_date, duckdb_path=db_path)
            except ValueError as exc:
                # Notify requester when proposed survey dates fail YYYY-MM-DD parsing.
                comments_to_post.append(
                    {
                        "ticket_name": tname,
                        "comment_type": "Comment",
                        # Render brief HTML explaining invalid survey window dates.
                        "content": render_ticket_brief_html(
                            # Summarize unparseable proposed survey dates.
                            summary=(
                                f"Automated survey calendar screening could not parse the proposed window "
                                f"({s_date} to {e_date}): {exc}."
                            ),
                            # Ask requester to provide ISO-8601 start/end dates.
                            deliverable="Reply with valid start and end dates in YYYY-MM-DD format so calendar screening can complete.",
                            closing="Reference: [SURVEY COOLDOWN / CALENDAR NOTICE]",
                        ),
                    }
                )
                continue
            # Extract detected calendar/cooldown conflicts and post warning if non-empty.
            conflicts = res.get("conflicts") or []
            if conflicts and isinstance(conflicts, list):
                # Format conflicting calendar events or cooldown windows for ticket brief.
                conflict_details = [
                    (
                        str(c.get("conflict_type") or "Calendar overlap").replace("_", " ").title(),
                        f"{c.get('event_name')} ({c.get('window')})",
                    )
                    # Filter to dict conflict records returned by survey_calendar_guard.
                    for c in conflicts
                    if isinstance(c, dict)
                ]
                # Queue survey cooldown/calendar conflict guidance comment with policy link.
                comments_to_post.append(
                    {
                        "ticket_name": tname,
                        "comment_type": "Comment",
                        # Render structured conflict brief referencing cooldown policy.
                        "content": render_ticket_brief_html(
                            summary=(
                                f"The proposed {inst_code} survey window ({s_date} to {e_date}) overlaps with an "
                                "existing campus event or 30-day student survey cooldown period."
                            ),
                            # Ask requester to confirm revised dates or request an exemption.
                            deliverable=(
                                "Confirm revised launch dates or note whether an institutional exemption is requested "
                                "for Registrar and IR review."
                            ),
                            details=conflict_details,
                            # Attach Cookbook survey governance policy deep link.
                            links=(
                                (
                                    # Link Cookbook survey governance and cooldown policy.
                                    "Survey Governance & Cooldown Policy",
                                    resolve_service_url("cookbook", "/cookbook/governance/survey-governance-and-cooldown/", context="ticket"),
                                ),
                            ),
                            closing="Reference: [SURVEY COOLDOWN / CALENDAR NOTICE]",
                        ),
                    }
                )

    return comments_to_post


@sensor(minimum_interval_seconds=300)
def frappe_intake_governance_sensor(context: SensorEvaluationContext) -> SkipReason:
    """Screen open Frappe HD Tickets for FERPA risk and survey cooldown conflicts.

    Args:
        context: Dagster sensor evaluation context.

    Returns:
        ``SkipReason`` reporting how many governance comments were posted.
    """
    frappe_url = resolve_internal_service_url("frappe")
    try:
        # Query open HD Tickets with survey date custom fields from Frappe.
        client = _open_frappe_client(frappe_url, timeout=10)
        tickets = client.list_resource(
            "HD Ticket",
            # Fetch minimal ticket fields plus survey window custom attributes.
            fields=[
                "name",
                # Include subject, body, status, and ticket type for triage routing.
                "subject",
                "description",
                "status",
                "ticket_type",
                # Include custom survey instrument and proposed window date fields.
                "custom_instrument_code",
                "custom_proposed_start_date",
                "custom_proposed_end_date",
            ],
            # Exclude Resolved/Closed tickets and cap page size at 200.
            filters=[["status", "not in", ["Resolved", "Closed"]]],
            limit_page_length=200,
        )
    except (requests.RequestException, ValueError) as exc:
        return SkipReason(f"Frappe unreachable for intake governance screening ({exc}).")

    # Skip cleanly when no open HD Tickets exist.
    if not tickets:
        return SkipReason("No open HD Tickets requiring intake governance screening.")

    # Fetch attachments and existing comments per ticket for idempotent screening.
    attachments_by_ticket: dict[str, list[str]] = {}
    comments_by_ticket: dict[str, list[str]] = {}
    for t in tickets:
        # Skip rows missing ticket name identifier.
        tname = str(t.get("name") or "")
        if not tname:
            continue
        try:
            # Query attached filenames on the HD Ticket.
            files = client.list_resource(
                "File",
                fields=["file_name"],
                # Filter Frappe File records attached to this HD Ticket.
                filters=[["attached_to_doctype", "=", "HD Ticket"], ["attached_to_name", "=", tname]],
            )
            attachments_by_ticket[tname] = [str(r.get("file_name") or "") for r in files if r.get("file_name")]
            # Query prior comments to prevent duplicate automated notices.
            comments = client.list_resource(
                "Comment",
                fields=["content"],
                # Filter Frappe Comment records referencing this HD Ticket.
                filters=[["reference_doctype", "=", "HD Ticket"], ["reference_name", "=", tname]],
            )
            comments_by_ticket[tname] = [str(r.get("content") or "") for r in comments if r.get("content")]
        except requests.RequestException:
            # Skip ticket attachments/comments cleanly on transient Frappe errors.
            continue

    # Evaluate screening rules and post any newly generated governance comments.
    to_post = evaluate_intake_governance(
        tickets,
        # Forward attachment filename lists, prior comments, and DuckDB path.
        attachments_by_ticket=attachments_by_ticket,
        existing_comments_by_ticket=comments_by_ticket,
        duckdb_path=_duckdb_path(),
    )
    # Return skip reason cleanly when no open tickets need automated notices.
    if not to_post:
        return SkipReason("All open HD Tickets cleared FERPA & survey cooldown intake screening.")

    # Post generated governance notice comments and track successful deliveries.
    posted = 0
    for item in to_post:
        # Best-effort post each comment and count successful deliveries.
        try:
            client.add_comment("HD Ticket", item["ticket_name"], item["content"])
            posted += 1
        except requests.RequestException:
            # Continue posting remaining notices if one Frappe call fails.
            continue
    return SkipReason(f"Posted {posted} Frappe intake governance notice comment(s).")


def evaluate_ml_retention_drift(
    drift_report: dict[str, Any],
    *,
    calibration_ece: float | None = None,
    psi_threshold: float = 0.20,
    ece_threshold: float = 0.08,
    tracking_uri: str | None = None,
    model_name: str = "student_retention_lifecycle_xgb",
) -> dict[str, Any]:
    """Evaluate PSI drift and calibration, log to MLflow, and build triage payload.

    Args:
        drift_report: Parsed drift status report containing ``max_psi`` and
            optional ``score_psi``.
        calibration_ece: Optional Expected Calibration Error metric.
        psi_threshold: Maximum allowed PSI before triggering a drift alert.
        ece_threshold: Maximum allowed calibration ECE before alerting.
        tracking_uri: Optional MLflow tracking server URI override.
        model_name: Registered MLflow model name being monitored.

    Returns:
        Decision dictionary containing alert flags, metrics, MLflow logging
        status, and Frappe ticket brief arguments.
    """
    # Extract PSI metrics and check both PSI and calibration ECE against thresholds.
    max_psi = float(drift_report.get("max_psi") or 0.0)
    score_psi_raw = drift_report.get("score_psi")
    score_psi = float(score_psi_raw) if isinstance(score_psi_raw, (int, float)) else None
    # Collect threshold violation messages explaining why promotion is blocked.
    reasons: list[str] = []
    if max_psi > psi_threshold:
        reasons.append(f"Population Stability Index exceeded threshold (max_psi={max_psi:.4f} > {psi_threshold:.2f})")
    if calibration_ece is not None and float(calibration_ece) > ece_threshold:
        # Flag ECE degradation when calibration error exceeds ece_threshold.
        reasons.append(
            f"Probability calibration degraded beyond threshold (ECE={float(calibration_ece):.4f} > {ece_threshold:.2f})"
        )

    # Probe MLflow reachability and log drift metrics plus champion-block tags.
    should_alert = bool(reasons)
    mlflow_logged = False
    uri = resolve_reachable_mlflow_uri(tracking_uri)
    # Log drift metrics to MLflow when a tracking server URI is reachable.
    if uri:
        try:
            # Import MLflow lazily so offline environments never require mlflow installed.
            import mlflow
            from mlflow.exceptions import MlflowException
        except ImportError:
            mlflow_logged = False
        else:
            try:
                # Ensure governed MLflow experiment exists with L2 sensitivity/FERPA tags.
                drift_sens, drift_ferpa = resolve_classification_tags(default_sensitivity_rank=2, default_privacy_rank=2)
                ensure_mlflow_experiment(
                    MlflowExperimentSpec(
                        name="eduoss-ml-drift-monitoring",
                        # Describe drift gate purpose and attach L2/T2 classification tags.
                        description="Feature/score PSI drift and ECE calibration monitoring gates blocking unfair or drifted @champion promotion.",
                        # Attach sensitivity, FERPA tier, family, and domain owner tags.
                        sensitivity_level=drift_sens,
                        ferpa_tier=drift_ferpa,
                        ml_family="drift_monitoring",
                        # Resolve ML domain owner tag from environment or default steward.
                        domain_owner=resolve_domain_owner(env_var="EDUOSS_ML_DOMAIN_OWNER"),
                    ),
                    tracking_uri=uri,
                )
                # Open MLflow drift-check run and log PSI/ECE metrics plus tags.
                with mlflow.start_run(run_name=f"drift-check-{model_name}"):
                    # Log max_psi and optional score_psi / calibration_ece metrics.
                    metrics: dict[str, float] = {"max_psi": max_psi}
                    if score_psi is not None:
                        metrics["score_psi"] = score_psi
                    # Include calibration ECE metric when supplied by caller.
                    if calibration_ece is not None:
                        metrics["calibration_ece"] = float(calibration_ece)
                    mlflow.log_metrics(metrics)
                    # Record model name and champion promotion block flags as run tags.
                    mlflow.set_tags(
                        {
                            "model_name": model_name,
                            # Record alert and @champion block booleans as lowercase strings.
                            "drift_alert": str(should_alert).lower(),
                            "champion_promotion_blocked": str(should_alert).lower(),
                        }
                    )
                # Mark MLflow logging successful once run exits cleanly.
                mlflow_logged = True
            except (OSError, RuntimeError, ValueError, requests.RequestException, MlflowException):
                mlflow_logged = False

    # Construct Frappe triage ticket subject and structured HTML brief kwargs.
    ticket_subject = f"[ML Drift] {model_name}: Champion promotion blocked (PSI={max_psi:.3f})"
    brief_kwargs: dict[str, Any] = {
        # Summarize drift trigger and blocked @champion promotion status.
        "summary": (
            f"Nightly drift evaluation flagged {model_name} and blocked @champion promotion. "
            + " ".join(reasons)
        ),
        # Provide clear remediation steps for ML and IR stewards.
        "deliverable": (
            "Inspect shifted input features and probability calibration in MLflow, retrain or recalibrate "
            "on fresh point-in-time cohort data, and verify PSI <= 0.20 before promoting @champion."
        ),
        # Attach model metrics and champion promotion decision table.
        "details": (
            ("Model", model_name),
            # Include PSI, optional score PSI, calibration ECE, and promotion status.
            ("Max PSI", f"{max_psi:.4f} (threshold {psi_threshold:.2f})"),
            ("Score PSI", f"{score_psi:.4f}" if score_psi is not None else "N/A"),
            ("Calibration ECE", f"{float(calibration_ece):.4f}" if calibration_ece is not None else "N/A"),
            # Display BLOCKED vs ALLOWED promotion state.
            ("Champion Promotion", "BLOCKED" if should_alert else "ALLOWED"),
        ),
        "links": (
            # Link MLflow model registry page and Cookbook drift triage runbook.
            ("MLflow Registry", resolve_service_url("mlflow", f"/mlflow/#/models/{model_name}", context="ticket")),
            (
                "Cookbook Incident & Drift Triage",
                resolve_service_url("cookbook", "/cookbook/runbooks/incident-quarantine-and-drift-triage/", context="ticket"),
            ),
        ),
    }
    # Return full drift evaluation decision payload.
    return {
        "model_name": model_name,
        "should_alert": should_alert,
        "champion_promotion_blocked": should_alert,
        # Include human-readable alert reasons and observed drift metrics.
        "reasons": reasons,
        "max_psi": max_psi,
        "score_psi": score_psi,
        # Include optional calibration ECE and MLflow logging result.
        "calibration_ece": calibration_ece,
        # Include MLflow logging status and Frappe ticket payload fields.
        "mlflow_logged": mlflow_logged,
        "ticket_subject": ticket_subject,
        "ticket_brief_kwargs": brief_kwargs,
    }


@sensor(
    minimum_interval_seconds=86400,
    default_status=DefaultSensorStatus.STOPPED,
)
def ml_retention_drift_sensor(context: SensorEvaluationContext) -> SkipReason:
    """Log nightly retention PSI drift to MLflow and open a Frappe triage ticket.

    Args:
        context: Dagster sensor evaluation context for warning logging.

    Returns:
        ``SkipReason`` summarizing drift check outcome or ticket creation.
    """
    # Locate nightly retention drift status JSON and skip cleanly if absent.
    status_path = Path(
        os.getenv("EDUOSS_ML_DRIFT_STATUS_PATH", str(REPO_ROOT / "data" / "exports" / "ml" / "retention_drift_status.json"))
    )
    if not status_path.is_file():
        return SkipReason(f"No retention drift status file at {status_path}; skipping nightly check.")

    try:
        # Parse drift status JSON payload and guard against malformed structures.
        payload = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        # Skip gracefully if drift status file is unreadable or invalid JSON.
        return SkipReason(f"Unable to read retention drift status ({exc}).")

    if not isinstance(payload, dict):
        return SkipReason("Malformed retention drift status JSON.")

    # Extract optional calibration ECE and evaluate drift thresholds + MLflow logging.
    cal_ece_raw = payload.get("calibration_ece")
    cal_ece = float(cal_ece_raw) if isinstance(cal_ece_raw, (int, float)) else None
    model_name = str(payload.get("model_name") or "student_retention_lifecycle_xgb")
    # Run PSI/ECE evaluation and MLflow logging helper.
    decision = evaluate_ml_retention_drift(
        payload,
        # Forward calibration ECE and registered model name for threshold checks.
        calibration_ece=cal_ece,
        model_name=model_name,
    )
    if not decision["should_alert"]:
        return SkipReason(f"Model {model_name} within PSI/calibration thresholds (max_psi={decision['max_psi']:.4f}).")

    # Deduplicate against existing open ML drift tickets before creating a new one.
    frappe_url = resolve_internal_service_url("frappe")
    try:
        client = _open_frappe_client(frappe_url, timeout=10)
        # Search for open drift triage tickets targeting this model name.
        existing = client.list_resource(
            "HD Ticket",
            # Fetch minimal ticket identifiers to detect open duplicates.
            fields=["name", "subject", "status"],
            filters=[["status", "not in", ["Resolved", "Closed"]], ["subject", "like", f"[ML Drift] {model_name}%"]],
            limit_page_length=10,
        )
        # Skip creation when an open drift triage ticket already tracks this model.
        if existing:
            return SkipReason(f"Open ML drift triage ticket already exists for {model_name}: {existing[0].get('name')}.")
        # Render HTML triage brief and open a High-priority HD Ticket.
        html_body = render_ticket_brief_html(**decision["ticket_brief_kwargs"])
        # Resolve queue and steward routing for ML_RETENTION_DRIFT declaratively.
        routed_drift = route_quarantine_alert(
            "ML_RETENTION_DRIFT",
            f"ML drift detected for {model_name} (max_psi={decision['max_psi']:.4f}).",
        )
        # Open High-priority drift triage ticket on the routed steward queue.
        client.create_ticket(
            subject=decision["ticket_subject"],
            # Render HTML brief and assign High priority to ir-core-analytics.
            description=html_body,
            priority="High",
            agent_group=str(routed_drift["queue"]),
            ticket_type="Dashboard Access or Bug",
            # Stamp Dagster automated alerts sender address.
            raised_by="dagster-alerts@eduoss.local",
        )
    except (requests.RequestException, ValueError, RuntimeError) as exc:
        # Warn and skip when Frappe is unreachable during nightly drift check.
        context.log.warning(f"ML drift detected for {model_name} but Frappe ticket creation failed: {exc}")
        return SkipReason(f"ML drift detected (max_psi={decision['max_psi']:.4f}); Frappe unreachable ({exc}).")

    return SkipReason(f"Opened Frappe ML drift triage ticket for {model_name} (max_psi={decision['max_psi']:.4f}).")
