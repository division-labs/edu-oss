"""Dagster failure, academic calendar, intraday census, quarantine triage, and Frappe intake sensors."""

import json
import os
import runpy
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
    r"""Emit structured JSONL incident alert and optional webhook when any scheduled job fails."""
    alert = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "job_name": context.dagster_run.job_name,
        "run_id": context.dagster_run.run_id,
        "error": context.failure_event.message,
    }
    line = json.dumps(alert) + "\n"
    for alert_dir in (REPO_ROOT / "data" / "audit", REPO_ROOT / "logs"):
        alert_dir.mkdir(parents=True, exist_ok=True)
        alert_file = alert_dir / "dagster_failure_alerts.jsonl"
        with alert_file.open("a", encoding="utf-8") as fh:
            fh.write(line)
    context.log.error(f"ELT FAILURE ALERT recorded to data/audit/dagster_failure_alerts.jsonl: {alert}")

    alert_mode = os.getenv("ALERT_MODE", "live").strip().lower()
    if alert_mode == "shadow":
        context.log.info("ALERT_MODE=shadow active; skipping external webhook/SMTP/Frappe delivery.")
        return

    run_id_str = str(alert["run_id"])
    job_name_str = str(alert["job_name"])
    err_str = str(alert["error"]).strip()[:1500]
    brief_kwargs: dict[str, Any] = {
        "summary": f"Scheduled job {job_name_str} failed on run {run_id_str[:8]} at {alert['timestamp_utc']}.",
        "deliverable": (
            "Identify and resolve the failing step, then re-run the job so BI snapshots and "
            "Portal health status return to current."
        ),
        "details": (
            ("Pipeline job", job_name_str),
            ("Run ID", run_id_str[:8]),
            ("Timestamp (UTC)", str(alert["timestamp_utc"])),
        ),
        "code_label": "Failure excerpt",
        "code_excerpt": err_str,
        "links": (
            ("Dagster Run Log", resolve_service_url("dagster", f"/dagster/runs/{run_id_str}", context="ticket")),
            (
                "Cookbook Incident & Quarantine Triage",
                resolve_service_url("cookbook", "/cookbook/runbooks/incident-quarantine-and-drift-triage/", context="ticket"),
            ),
        ),
    }

    smtp_host = os.getenv("SMTP_HOST", os.getenv("EMAIL_SMTP_HOST", "")).strip()
    mail_to = os.getenv("ALERT_EMAIL_TO", os.getenv("EMAIL_INTAKE_ADDRESS", "")).strip()
    if smtp_host and mail_to:
        import smtplib
        from email.message import EmailMessage

        smtp_port = int(os.getenv("SMTP_PORT", os.getenv("EMAIL_SMTP_PORT", "1025")) or "1025")
        use_tls = os.getenv("SMTP_USE_STARTTLS", os.getenv("EMAIL_SMTP_STARTTLS", "false")).strip().lower() in {"1", "true", "yes"}
        smtp_user = os.getenv("SMTP_USER", "").strip()
        smtp_pw = get_secret("EMAIL_SMTP_PASSWORD", "")
        email_brief_kwargs = {
            **brief_kwargs,
            "links": (
                ("Dagster Run Log", resolve_service_url("dagster", f"/dagster/runs/{run_id_str}", context="email")),
                (
                    "Cookbook Incident & Quarantine Triage",
                    resolve_service_url(
                        "cookbook",
                        "/cookbook/runbooks/incident-quarantine-and-drift-triage/",
                        context="email",
                    ),
                ),
            ),
        }
        msg = EmailMessage()
        msg["Subject"] = f"[edu-oss] Pipeline attention needed: {job_name_str} ({run_id_str[:8]})"
        msg["From"] = os.getenv("MAIL_FROM", mail_to)
        msg["To"] = mail_to
        msg.set_content(render_ticket_brief_text(**email_brief_kwargs))
        msg.add_alternative(render_ticket_brief_html(**email_brief_kwargs), subtype="html")
        try:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as client:
                if use_tls:
                    client.starttls()
                if smtp_user and smtp_pw:
                    client.login(smtp_user, smtp_pw)
                client.send_message(msg)
        except (OSError, smtplib.SMTPException) as exc:
            context.log.warning(f"SMTP failure alert skipped ({exc}).")

    webhook_url = os.getenv("ALERT_WEBHOOK_URL", "").strip()
    if webhook_url:
        try:
            get_http_session().post(
                webhook_url,
                json={
                    "text": f"[edu-oss] Pipeline {job_name_str} (run {run_id_str[:8]}) needs review: {err_str[:400]}"
                },
                timeout=10,
            ).raise_for_status()
        except requests.RequestException as exc:
            context.log.warning(f"Failed to deliver alert webhook to {webhook_url}: {exc}")

    frappe_url = resolve_internal_service_url("frappe")
    job_alert_code = f"JOB_FAILURE_{job_name_str.upper()}"
    routed_fail = route_quarantine_alert(job_alert_code, err_str or f"Job {job_name_str} failed.")
    try:
        client = _open_frappe_client(frappe_url, timeout=10)
        client.create_ticket(
            subject=f"[{routed_fail['priority']}] Dagster Failure: {job_name_str} ({run_id_str[:8]})",
            description=render_ticket_brief_html(**brief_kwargs),
            priority="Urgent" if routed_fail["priority"] == "P1_Critical" else "High",
            agent_group=str(routed_fail["queue"]),
            ticket_type="Dashboard Access or Bug",
            raised_by="dagster-alerts@eduoss.local",
        )
    except (requests.RequestException, ValueError) as exc:
        context.log.warning(f"Frappe failure ticket skipped ({exc}).")


def evaluate_calendar_milestones(
    duckdb_path: Path,
    target_date: str | None = None,
) -> list[RunRequest] | SkipReason:
    """Inspect `dim_institutional_calendar` (or `dim_academic_calendar`) for census/midterm/EOT/R2T4 milestones and breaks."""
    if not duckdb_path.exists():
        return SkipReason("Lakehouse DuckDB not initialized yet.")
    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        has_inst = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'main_gold' AND table_name = 'dim_institutional_calendar'"
        ).fetchone()
        use_inst = bool(has_inst and has_inst[0] > 0)
        tbl_name = "main_gold.dim_institutional_calendar" if use_inst else "main_gold.dim_academic_calendar"
        cols = (
            "career_code, term_code, is_census_day, is_midterm_day, is_eot_day, "
            "is_r2t4_60pct_day, is_campus_break_or_closure, CAST(calendar_date AS VARCHAR) AS milestone_date"
            if use_inst
            else "career_code, term_code, is_census_day, is_midterm_day, is_eot_day, "
            "FALSE AS is_r2t4_60pct_day, FALSE AS is_campus_break_or_closure, CAST(calendar_date AS VARCHAR) AS milestone_date"
        )
        cond = (
            "(is_census_day IS TRUE OR is_midterm_day IS TRUE OR is_eot_day IS TRUE OR is_r2t4_60pct_day IS TRUE)"
            if use_inst
            else "(is_census_day IS TRUE OR is_midterm_day IS TRUE OR is_eot_day IS TRUE)"
        )
        if target_date is not None:
            hits = con.execute(
                f"""
                SELECT {cols}
                FROM {tbl_name}
                WHERE calendar_date = CAST(? AS DATE)
                  AND {cond}
                ORDER BY term_code, career_code;
                """,
                [target_date],
            ).fetchall()
        else:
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
        con.close()

    if not hits:
        return SkipReason("No career census, midterm, EOT, or R2T4 60% milestone scheduled for today.")

    grouped: dict[tuple[str, str, str], tuple[list[str], bool]] = {}
    for career_code, term_code, is_census, is_midterm, is_eot, is_r2t4, is_brk, m_date in hits:
        for flag, m_type in (
            (is_census, "census"),
            (is_midterm, "midterm"),
            (is_eot, "eot"),
            (is_r2t4, "r2t4_60pct"),
        ):
            if flag:
                bucket, _brk_flag = grouped.setdefault((m_type, str(term_code), str(m_date)), ([], False))
                bucket.append(str(career_code))
                if is_brk:
                    grouped[(m_type, str(term_code), str(m_date))] = (bucket, True)

    requests_out: list[RunRequest] = []
    for (m_type, term_code, m_date), (careers, is_brk) in sorted(grouped.items()):
        careers_csv = ",".join(sorted(set(careers)))
        requests_out.append(
            RunRequest(
                run_key=f"milestone:{m_type}:{term_code}:{m_date}",
                tags={
                    "eduoss/milestone": m_type,
                    "eduoss/snapshot_type": "eot" if m_type == "r2t4_60pct" else m_type,
                    "eduoss/term_code": term_code,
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
    """Return statutory filing windows closing within `within_days` of `target_date` (or CURRENT_DATE)."""
    if not duckdb_path.exists():
        return []
    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        has_ev = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'main_gold' AND table_name = 'fct_institutional_planning_events'"
        ).fetchone()
        if not has_ev or has_ev[0] == 0:
            return []
        ref_expr = "CAST(? AS DATE)" if target_date is not None else "CURRENT_DATE"
        params = [target_date] if target_date is not None else []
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
            [*params, *params, *params, within_days],
        ).fetchall()
        return [
            {
                "event_id": r[0],
                "event_name": r[1],
                "event_owner": r[2],
                "end_date": r[3],
                "days_remaining": int(r[4]),
                "accreditation_ref": r[5],
            }
            for r in rows
        ]
    finally:
        con.close()


def evaluate_recurring_filing_epics(
    duckdb_path: Path,
    *,
    projects_db_path: Path | None = None,
    target_date: str | None = None,
    within_days: int = 30,
) -> list[dict[str, object]]:
    """Idempotently spawn `T - 30d` Recurring Filing Epics (`statutory_permanent`) from upcoming statutory deadlines."""
    upcoming = evaluate_statutory_deadline_alerts(duckdb_path, target_date=target_date, within_days=within_days)
    if not upcoming:
        return []
    bi_dir = str(REPO_ROOT / "04-bi-and-analytics")
    ai_dir = str(REPO_ROOT / "04-bi-and-analytics" / "ai_assistant")
    for p in (bi_dir, ai_dir):
        if p not in sys.path:
            sys.path.insert(0, p)
    from ai_assistant.projects_store import ProjectsStore

    store = ProjectsStore(projects_db_path)
    spawned: list[dict[str, object]] = []
    for ev in upcoming:
        ev_id = str(ev.get("event_id") or "statutory")
        ev_name = str(ev.get("event_name") or ev_id)
        end_dt = str(ev.get("end_date") or "")[:10]
        if not end_dt:
            continue
        sop_id = "SOP-02" if any(k in ev_name.lower() for k in ("slds", "nsc", "state")) else "SOP-01"
        epic, created = store.ensure_calendar_recurring_epic(
            cycle_code=ev_id,
            term_code=end_dt[:4],
            window_open_date=end_dt,
            sop_id=sop_id,
        )
        if created:
            spawned.append({"epic_id": epic["epic_id"], "event_name": ev_name, "sop_id": sop_id})
    return spawned


@sensor(job=full_elt_job)
def academic_calendar_milestone_sensor() -> list[RunRequest] | SkipReason:
    """Trigger snapshot & reporting builds and idempotent T-30d Recurring Filing Epics from calendar milestones."""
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
    """Calendar-gate intra-day BI delta refreshes to Add/Drop or Census +/-3 days outside breaks/blackouts."""
    from ingestion.connectors.sql_sis import is_in_peak_blackout_window

    in_blackout, active_win = is_in_peak_blackout_window(now=now)
    if in_blackout:
        return SkipReason(f"Deferred intra-day census refresh during ERP blackout window ({active_win}).")
    if not duckdb_path.exists():
        return SkipReason("Lakehouse DuckDB not initialized yet.")

    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        has_inst = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'main_gold' AND table_name = 'dim_institutional_calendar'"
        ).fetchone()
        if not has_inst or has_inst[0] == 0:
            return SkipReason("dim_institutional_calendar not materialized yet.")
        ref_expr = "CAST(? AS DATE)" if target_date is not None else "CURRENT_DATE"
        params = [target_date] if target_date is not None else []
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
            params,
        ).fetchone()
    finally:
        con.close()

    if not row:
        return SkipReason("No calendar row found for target date.")
    cal_dt, term_code, is_add_drop, days_from_census, is_break, is_wknd = row
    if is_break or is_wknd:
        return SkipReason(f"Deferred intra-day census refresh on weekend/campus break ({cal_dt}).")
    near_census = days_from_census is not None and abs(int(days_from_census)) <= 3
    if not (is_add_drop or near_census):
        return SkipReason(f"Outside Add/Drop or Census +/-3d window ({cal_dt}).")
    bucket_hr = (now or datetime.now(UTC)).strftime("%H")
    return [
        RunRequest(
            run_key=f"intraday-census:{cal_dt}:{bucket_hr}",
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
    """Inspect quarantine views idempotently against cursor state and open Frappe ticket subjects."""
    prev_counts: dict[str, int] = {}
    if cursor_raw:
        try:
            loaded = json.loads(cursor_raw)
            if isinstance(loaded, dict):
                prev_counts = {str(k): int(v) for k, v in loaded.items()}
        except (ValueError, TypeError):
            prev_counts = {}

    if not duckdb_path.exists():
        return json.dumps(prev_counts, sort_keys=True), [], "Lakehouse DuckDB not initialized yet."

    con = connect_duckdb(duckdb_path, read_only=True)
    current_counts: dict[str, int] = {}
    table_by_code: dict[str, str] = {}
    known_alert_codes = build_quarantine_table_alert_map()
    try:
        from eduoss.contracts.governance import discover_quarantine_tables

        for q_schema, q_table in discover_quarantine_tables(con):
            code = known_alert_codes.get(q_table.lower(), q_table.upper())
            try:
                row = con.execute(f'SELECT COUNT(*) FROM "{q_schema}"."{q_table}";').fetchone()
                cnt = int(row[0]) if row else 0
                if cnt > 0:
                    current_counts[code] = cnt
                    table_by_code[code] = q_table
            except duckdb.Error:
                continue
    finally:
        con.close()

    next_cursor = json.dumps(current_counts, sort_keys=True)
    if not current_counts:
        return next_cursor, [], "Zero quarantined rows in main_quarantine."

    existing = open_subjects or set()
    tickets_to_create: list[dict[str, str]] = []
    for code, cnt in sorted(current_counts.items()):
        if prev_counts.get(code) == cnt:
            continue
        fallback_owner = resolve_domain_owner(table_name=table_by_code.get(code, ""))
        ticket = route_quarantine_alert(
            code,
            f"Detected {cnt} quarantined records in DuckDB main_quarantine.",
            fallback_steward=fallback_owner,
        )
        if ticket["subject"] in existing:
            continue
        steward_name = str(ticket.get("steward_title") or resolve_steward_title(str(ticket.get("assigned_steward") or "")))
        friendly_desc = render_ticket_brief_html(
            summary=(
                f"Overnight data quality checks quarantined {cnt} unmapped record(s) under {code} "
                "so official dashboards and statutory marts remain unaffected."
            ),
            deliverable=(
                "Confirm the authoritative crosswalk mapping for the unmapped source code(s) and "
                "re-run the pipeline to clear the quarantine table."
            ),
            details=(
                ("Assigned steward", steward_name),
                ("Quarantined rows", str(cnt)),
                ("Rule", code),
            ),
            links=(
                (
                    "Cookbook Incident & Quarantine Triage",
                    resolve_service_url("cookbook", "/cookbook/runbooks/incident-quarantine-and-drift-triage/", context="ticket"),
                ),
                ("Dagster Automation", resolve_service_url("dagster", "/dagster/automation", context="ticket")),
                ("OpenMetadata Governance Catalog", resolve_service_url("governance", "/governance/", context="ticket")),
            ),
        )
        tickets_to_create.append(
            {
                "subject": str(ticket["subject"]),
                "description": friendly_desc,
                "priority": "High" if ticket["priority"] == "P2_Urgent" else "Medium",
                "agent_group": str(ticket["queue"]),
                "raised_by": "dagster-alerts@eduoss.local",
            }
        )

    if not tickets_to_create:
        return next_cursor, [], f"Quarantine findings already ticketed/tracked: {sorted(current_counts.items())}"
    return next_cursor, tickets_to_create, f"Opened Frappe Helpdesk tickets for quarantine findings: {sorted(current_counts.items())}"


@sensor(minimum_interval_seconds=3600)
def frappe_quarantine_triage_sensor(context: SensorEvaluationContext) -> SkipReason:
    """Idempotently open Frappe Helpdesk steward tickets if dbt quarantine_* tables contain new rows."""
    duckdb_path = _duckdb_path()
    frappe_url = resolve_internal_service_url("frappe")
    open_subjects: set[str] = set()
    client: Any = None
    try:
        client = _open_frappe_client(frappe_url, timeout=10)
        for item in client.list_resource("HD Ticket", fields=["subject", "status"], limit_page_length=500):
            if str(item.get("status", "")) not in {"Resolved", "Closed"} and item.get("subject"):
                open_subjects.add(str(item["subject"]))
    except (requests.RequestException, ValueError):
        client = None

    next_cursor, tickets_to_create, reason = evaluate_quarantine_triage(
        duckdb_path=duckdb_path,
        cursor_raw=context.cursor,
        open_subjects=open_subjects,
    )
    if not tickets_to_create:
        context.update_cursor(next_cursor)
        return SkipReason(reason)
    if client is None:
        return SkipReason(f"Pending quarantine tickets ({len(tickets_to_create)}); Frappe unreachable.")

    try:
        for payload in tickets_to_create:
            client.post_resource("HD Ticket", payload)
    except requests.RequestException as exc:
        return SkipReason(f"Quarantine ticket creation failed ({exc}).")
    context.update_cursor(next_cursor)
    return SkipReason(reason)


def evaluate_intake_governance(
    tickets: list[dict[str, object]],
    *,
    attachments_by_ticket: dict[str, list[str]] | None = None,
    existing_comments_by_ticket: dict[str, list[str]] | None = None,
    duckdb_path: Path | None = None,
) -> list[dict[str, str]]:
    r"""Evaluate open Frappe HD Tickets for FERPA/GLBA intake risks and 30-day survey cooldown collisions."""
    email_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing" / "configure_email.py"))
    survey_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing" / "survey_calendar_guard.py"))
    assess_ferpa = email_mod["assess_inbound_email_ferpa_risk"]
    check_survey = survey_mod["check_survey_window_conflicts"]

    att_map = attachments_by_ticket or {}
    cmt_map = existing_comments_by_ticket or {}
    db_path = duckdb_path or _duckdb_path()
    comments_to_post: list[dict[str, str]] = []

    for ticket in tickets:
        tname = str(ticket.get("name") or "").strip()
        if not tname:
            continue
        status = str(ticket.get("status") or "").strip()
        if status in {"Resolved", "Closed"}:
            continue
        subj = str(ticket.get("subject") or "")
        desc = str(ticket.get("description") or "")
        prior_blob = "\n".join(cmt_map.get(tname, []))

        # 1. Inbound email / ticket FERPA & bulk-attachment screening
        if "[FERPA / GLBA INTAKE NOTICE]" not in prior_blob:
            risk = assess_ferpa(subj, desc, att_map.get(tname, ()))
            if bool(risk.get("flagged")) and str(risk.get("warning_banner") or ""):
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
        if (
            ttype == "Campus Human-Subjects Survey"
            and s_date
            and e_date
            and "[SURVEY COOLDOWN / CALENDAR NOTICE]" not in prior_blob
        ):
            inst_code = str(ticket.get("custom_instrument_code") or "CAMPUS_SURVEY").strip() or "CAMPUS_SURVEY"
            try:
                res = check_survey(inst_code, s_date, e_date, duckdb_path=db_path)
            except ValueError as exc:
                comments_to_post.append(
                    {
                        "ticket_name": tname,
                        "comment_type": "Comment",
                        "content": render_ticket_brief_html(
                            summary=(
                                f"Automated survey calendar screening could not parse the proposed window "
                                f"({s_date} to {e_date}): {exc}."
                            ),
                            deliverable="Reply with valid start and end dates in YYYY-MM-DD format so calendar screening can complete.",
                            closing="Reference: [SURVEY COOLDOWN / CALENDAR NOTICE]",
                        ),
                    }
                )
                continue
            conflicts = res.get("conflicts") or []
            if conflicts and isinstance(conflicts, list):
                conflict_details = [
                    (
                        str(c.get("conflict_type") or "Calendar overlap").replace("_", " ").title(),
                        f"{c.get('event_name')} ({c.get('window')})",
                    )
                    for c in conflicts
                    if isinstance(c, dict)
                ]
                comments_to_post.append(
                    {
                        "ticket_name": tname,
                        "comment_type": "Comment",
                        "content": render_ticket_brief_html(
                            summary=(
                                f"The proposed {inst_code} survey window ({s_date} to {e_date}) overlaps with an "
                                "existing campus event or 30-day student survey cooldown period."
                            ),
                            deliverable=(
                                "Confirm revised launch dates or note whether an institutional exemption is requested "
                                "for Registrar and IR review."
                            ),
                            details=conflict_details,
                            links=(
                                (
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
    """Screen open Frappe HD Tickets for FERPA intake risk and 30-day survey cooldown conflicts."""
    frappe_url = resolve_internal_service_url("frappe")
    try:
        client = _open_frappe_client(frappe_url, timeout=10)
        tickets = client.list_resource(
            "HD Ticket",
            fields=[
                "name",
                "subject",
                "description",
                "status",
                "ticket_type",
                "custom_instrument_code",
                "custom_proposed_start_date",
                "custom_proposed_end_date",
            ],
            filters=[["status", "not in", ["Resolved", "Closed"]]],
            limit_page_length=200,
        )
    except (requests.RequestException, ValueError) as exc:
        return SkipReason(f"Frappe unreachable for intake governance screening ({exc}).")

    if not tickets:
        return SkipReason("No open HD Tickets requiring intake governance screening.")

    attachments_by_ticket: dict[str, list[str]] = {}
    comments_by_ticket: dict[str, list[str]] = {}
    for t in tickets:
        tname = str(t.get("name") or "")
        if not tname:
            continue
        try:
            files = client.list_resource(
                "File",
                fields=["file_name"],
                filters=[["attached_to_doctype", "=", "HD Ticket"], ["attached_to_name", "=", tname]],
            )
            attachments_by_ticket[tname] = [str(r.get("file_name") or "") for r in files if r.get("file_name")]
            comments = client.list_resource(
                "Comment",
                fields=["content"],
                filters=[["reference_doctype", "=", "HD Ticket"], ["reference_name", "=", tname]],
            )
            comments_by_ticket[tname] = [str(r.get("content") or "") for r in comments if r.get("content")]
        except requests.RequestException:
            continue

    to_post = evaluate_intake_governance(
        tickets,
        attachments_by_ticket=attachments_by_ticket,
        existing_comments_by_ticket=comments_by_ticket,
        duckdb_path=_duckdb_path(),
    )
    if not to_post:
        return SkipReason("All open HD Tickets cleared FERPA & survey cooldown intake screening.")

    posted = 0
    for item in to_post:
        try:
            client.add_comment("HD Ticket", item["ticket_name"], item["content"])
            posted += 1
        except requests.RequestException:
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
    """Evaluate PSI drift & calibration degradation, log to MLflow if reachable, and build Frappe triage payload."""
    max_psi = float(drift_report.get("max_psi") or 0.0)
    score_psi_raw = drift_report.get("score_psi")
    score_psi = float(score_psi_raw) if isinstance(score_psi_raw, (int, float)) else None
    reasons: list[str] = []
    if max_psi > psi_threshold:
        reasons.append(f"Population Stability Index exceeded threshold (max_psi={max_psi:.4f} > {psi_threshold:.2f})")
    if calibration_ece is not None and float(calibration_ece) > ece_threshold:
        reasons.append(
            f"Probability calibration degraded beyond threshold (ECE={float(calibration_ece):.4f} > {ece_threshold:.2f})"
        )

    should_alert = bool(reasons)
    mlflow_logged = False
    uri = resolve_reachable_mlflow_uri(tracking_uri)
    if uri:
        try:
            import mlflow
            from mlflow.exceptions import MlflowException
        except ImportError:
            mlflow_logged = False
        else:
            try:
                drift_sens, drift_ferpa = resolve_classification_tags(default_sensitivity_rank=2, default_privacy_rank=2)
                ensure_mlflow_experiment(
                    MlflowExperimentSpec(
                        name="eduoss-ml-drift-monitoring",
                        description="Feature/score PSI drift and ECE calibration monitoring gates blocking unfair or drifted @champion promotion.",
                        sensitivity_level=drift_sens,
                        ferpa_tier=drift_ferpa,
                        ml_family="drift_monitoring",
                        domain_owner=resolve_domain_owner(env_var="EDUOSS_ML_DOMAIN_OWNER"),
                    ),
                    tracking_uri=uri,
                )
                with mlflow.start_run(run_name=f"drift-check-{model_name}"):
                    metrics: dict[str, float] = {"max_psi": max_psi}
                    if score_psi is not None:
                        metrics["score_psi"] = score_psi
                    if calibration_ece is not None:
                        metrics["calibration_ece"] = float(calibration_ece)
                    mlflow.log_metrics(metrics)
                    mlflow.set_tags(
                        {
                            "model_name": model_name,
                            "drift_alert": str(should_alert).lower(),
                            "champion_promotion_blocked": str(should_alert).lower(),
                        }
                    )
                mlflow_logged = True
            except (OSError, RuntimeError, ValueError, requests.RequestException, MlflowException):
                mlflow_logged = False

    ticket_subject = f"[ML Drift] {model_name}: Champion promotion blocked (PSI={max_psi:.3f})"
    brief_kwargs: dict[str, Any] = {
        "summary": (
            f"Nightly drift evaluation flagged {model_name} and blocked @champion promotion. "
            + " ".join(reasons)
        ),
        "deliverable": (
            "Inspect shifted input features and probability calibration in MLflow, retrain or recalibrate "
            "on fresh point-in-time cohort data, and verify PSI <= 0.20 before promoting @champion."
        ),
        "details": (
            ("Model", model_name),
            ("Max PSI", f"{max_psi:.4f} (threshold {psi_threshold:.2f})"),
            ("Score PSI", f"{score_psi:.4f}" if score_psi is not None else "N/A"),
            ("Calibration ECE", f"{float(calibration_ece):.4f}" if calibration_ece is not None else "N/A"),
            ("Champion Promotion", "BLOCKED" if should_alert else "ALLOWED"),
        ),
        "links": (
            ("MLflow Registry", resolve_service_url("mlflow", f"/mlflow/#/models/{model_name}", context="ticket")),
            (
                "Cookbook Incident & Drift Triage",
                resolve_service_url("cookbook", "/cookbook/runbooks/incident-quarantine-and-drift-triage/", context="ticket"),
            ),
        ),
    }
    return {
        "model_name": model_name,
        "should_alert": should_alert,
        "champion_promotion_blocked": should_alert,
        "reasons": reasons,
        "max_psi": max_psi,
        "score_psi": score_psi,
        "calibration_ece": calibration_ece,
        "mlflow_logged": mlflow_logged,
        "ticket_subject": ticket_subject,
        "ticket_brief_kwargs": brief_kwargs,
    }


@sensor(
    minimum_interval_seconds=86400,
    default_status=DefaultSensorStatus.STOPPED,
)
def ml_retention_drift_sensor(context: SensorEvaluationContext) -> SkipReason:
    """Nightly drift monitor logging PSI to MLflow and opening a Frappe triage ticket on PSI > 0.20."""
    status_path = Path(
        os.getenv("EDUOSS_ML_DRIFT_STATUS_PATH", str(REPO_ROOT / "data" / "exports" / "ml" / "retention_drift_status.json"))
    )
    if not status_path.is_file():
        return SkipReason(f"No retention drift status file at {status_path}; skipping nightly check.")

    try:
        payload = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return SkipReason(f"Unable to read retention drift status ({exc}).")

    if not isinstance(payload, dict):
        return SkipReason("Malformed retention drift status JSON.")

    cal_ece_raw = payload.get("calibration_ece")
    cal_ece = float(cal_ece_raw) if isinstance(cal_ece_raw, (int, float)) else None
    model_name = str(payload.get("model_name") or "student_retention_lifecycle_xgb")
    decision = evaluate_ml_retention_drift(
        payload,
        calibration_ece=cal_ece,
        model_name=model_name,
    )
    if not decision["should_alert"]:
        return SkipReason(f"Model {model_name} within PSI/calibration thresholds (max_psi={decision['max_psi']:.4f}).")

    frappe_url = resolve_internal_service_url("frappe")
    try:
        client = _open_frappe_client(frappe_url, timeout=10)
        existing = client.list_resource(
            "HD Ticket",
            fields=["name", "subject", "status"],
            filters=[["status", "not in", ["Resolved", "Closed"]], ["subject", "like", f"[ML Drift] {model_name}%"]],
            limit_page_length=10,
        )
        if existing:
            return SkipReason(f"Open ML drift triage ticket already exists for {model_name}: {existing[0].get('name')}.")
        html_body = render_ticket_brief_html(**decision["ticket_brief_kwargs"])
        routed_drift = route_quarantine_alert(
            "ML_RETENTION_DRIFT",
            f"ML drift detected for {model_name} (max_psi={decision['max_psi']:.4f}).",
        )
        client.create_ticket(
            subject=decision["ticket_subject"],
            description=html_body,
            priority="High",
            agent_group=str(routed_drift["queue"]),
            ticket_type="Dashboard Access or Bug",
            raised_by="dagster-alerts@eduoss.local",
        )
    except (requests.RequestException, ValueError, RuntimeError) as exc:
        context.log.warning(f"ML drift detected for {model_name} but Frappe ticket creation failed: {exc}")
        return SkipReason(f"ML drift detected (max_psi={decision['max_psi']:.4f}); Frappe unreachable ({exc}).")

    return SkipReason(f"Opened Frappe ML drift triage ticket for {model_name} (max_psi={decision['max_psi']:.4f}).")
