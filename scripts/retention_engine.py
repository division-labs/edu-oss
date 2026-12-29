"""Daily 7-day Kanban sweep, 365-day Frappe -> SQL/WORM archive, and Statutory Retention / Defensible Disposition Engine.

Grounded in FTC GLBA Safeguards Rule (16 CFR 314.4(c)(6)), HEA Title IV (34 CFR 668.24(e)(1)-(3)),
FERPA (34 CFR 99.10(e), 99.31(a)(6), 99.32(a)(2)), Common Rule (45 CFR 46.115(b)),
NIST SP 800-88 Rev. 2 (Clear & Cryptographic Erase), AACRAO, and FRCP Rule 37(e) Legal Holds.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.api_contracts import (
    ArchivedAttachmentRecord,
    ArchivedCommunicationRecord,
    ArchivedTicketRecord,
    DispositionCandidate,
    DispositionReviewManifest,
    LegalHoldSpec,
    RetentionPolicyConfig,
    RetentionPolicyRule,
    SanitizationCertificate,
    SanitizationMethod,
)

DEFAULT_RETENTION_POLICY_PATH = REPO_ROOT / "deploy" / "retention_policy.json"
DEFAULT_ITSM_ARCHIVE_DB = REPO_ROOT / "data" / "archive" / "itsm_archive.duckdb"
DEFAULT_ITSM_ARCHIVE_PARQUET_DIR = REPO_ROOT / "data" / "archive" / "itsm_parquet"
DEFAULT_CERT_LEDGER_PATH = REPO_ROOT / "data" / "audit" / "disposition_certificates.jsonl"
GENESIS_SHA256 = "0" * 64

NON_CLOSED_KANBAN_STATUSES = frozenset({"open", "in progress", "on hold", "qa", "replied"})


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _sha256_canonical(obj: object) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _parse_dt(raw: str | None) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    norm = text.replace(" ", "T")
    if norm.endswith("Z"):
        norm = norm[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError:
        try:
            d = date.fromisoformat(text[:10])
            return datetime(d.year, d.month, d.day, tzinfo=UTC)
        except ValueError:
            return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _derive_academic_year(dt: datetime | None, fallback_term: str = "") -> str:
    if dt is not None:
        yr = dt.year + 1 if dt.month >= 7 else dt.year
        return f"AY{yr - 1}-{str(yr)[-2:]}"
    digits = "".join(ch for ch in fallback_term if ch.isdigit())
    if len(digits) >= 4:
        yr = int(digits[:4])
        return f"AY{yr}-{str(yr + 1)[-2:]}"
    return "AY-UNSPEC"


def load_retention_policy(policy_path: Path | None = None) -> RetentionPolicyConfig:
    """Load and Pydantic-validate `retention_policy.json` (honoring `EDUOSS_BLUEPRINT_DIR` campus overlay)."""
    if policy_path is not None:
        path = policy_path
    else:
        bp_dir = os.getenv("EDUOSS_BLUEPRINT_DIR", "").strip()
        bp_candidate = Path(bp_dir) / "retention_policy.json" if bp_dir else None
        if bp_candidate is not None and bp_candidate.is_file():
            path = bp_candidate
        else:
            path = Path(os.getenv("EDUOSS_RETENTION_POLICY_PATH", str(DEFAULT_RETENTION_POLICY_PATH)))
    raw = json.loads(path.read_text(encoding="utf-8"))
    return RetentionPolicyConfig.model_validate(raw)


# ---------------------------------------------------------------------------
# Tier 1: Daily 7-Day Kanban Sweep (Closed -> Archived; Zero Kanban Drift)
# ---------------------------------------------------------------------------


def resolve_effective_closed_at(ticket: dict[str, Any]) -> datetime | None:
    """Determine effective continuous-closure timestamp, resetting whenever a ticket was reopened."""
    status = str(ticket.get("status") or "").strip().lower()
    if status != "closed":
        return None

    # If transition history is provided, find the most recent transition into Closed after any non-closed event.
    transitions = ticket.get("status_history") or ticket.get("transitions") or []
    if isinstance(transitions, list) and transitions:
        parsed_events: list[tuple[datetime, str]] = []
        for ev in transitions:
            if not isinstance(ev, dict):
                continue
            ev_dt = _parse_dt(str(ev.get("at") or ev.get("timestamp") or ev.get("creation") or ""))
            ev_st = str(ev.get("status") or ev.get("to_status") or "").strip().lower()
            if ev_dt is not None and ev_st:
                parsed_events.append((ev_dt, ev_st))
        if parsed_events:
            parsed_events.sort(key=lambda pair: pair[0])
            last_closed_dt: datetime | None = None
            for ev_dt, ev_st in parsed_events:
                if ev_st in NON_CLOSED_KANBAN_STATUSES:
                    last_closed_dt = None
                elif ev_st == "closed" and last_closed_dt is None:
                    last_closed_dt = ev_dt
            return last_closed_dt

    return _parse_dt(
        str(
            ticket.get("custom_closed_at")
            or ticket.get("resolution_date")
            or ticket.get("modified")
            or ""
        )
    )


def evaluate_kanban_sweep_candidates(
    tickets: Sequence[dict[str, Any]],
    *,
    sweep_after_days: int = 7,
    as_of_utc: datetime | None = None,
) -> list[dict[str, Any]]:
    """Return `Closed` tickets untouched for `>= sweep_after_days` without reopening."""
    now = as_of_utc or datetime.now(UTC)
    cutoff = now - timedelta(days=max(1, sweep_after_days))
    eligible: list[dict[str, Any]] = []
    for t in tickets:
        closed_at = resolve_effective_closed_at(t)
        if closed_at is None:
            continue
        if closed_at <= cutoff:
            eligible.append(
                {
                    "ticket_id": str(t.get("name") or t.get("ticket_id") or ""),
                    "subject": str(t.get("subject") or ""),
                    "closed_at_utc": closed_at.isoformat(),
                    "age_days": round((now - closed_at).total_seconds() / 86400.0, 2),
                }
            )
    return eligible


def sweep_closed_tickets_to_archived(
    tickets: Sequence[dict[str, Any]],
    *,
    update_ticket_status: Callable[[str, dict[str, Any]], None] | None = None,
    policy: RetentionPolicyConfig | None = None,
    as_of_utc: datetime | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Sweep `Closed` tickets untouched >= 7 days to warm `Archived` status (preserving 5-column Kanban)."""
    cfg = policy or load_retention_policy()
    now = as_of_utc or datetime.now(UTC)
    candidates = evaluate_kanban_sweep_candidates(
        tickets,
        sweep_after_days=cfg.kanban_sweep_after_days,
        as_of_utc=now,
    )
    swept_ids: list[str] = []
    if not dry_run and update_ticket_status is not None:
        for cand in candidates:
            tid = str(cand["ticket_id"])
            if not tid:
                continue
            update_ticket_status(
                tid,
                {
                    "status": "Archived",
                    "custom_closed_at": cand["closed_at_utc"][:19].replace("T", " "),
                },
            )
            swept_ids.append(tid)
    return {
        "as_of_utc": now.isoformat(),
        "sweep_after_days": cfg.kanban_sweep_after_days,
        "dry_run": dry_run,
        "eligible_count": len(candidates),
        "swept_count": len(swept_ids),
        "swept_ticket_ids": swept_ids,
        "candidates": candidates,
    }


# ---------------------------------------------------------------------------
# Tier 2: 365-Day Frappe Warm Archive -> Cold SQL + MinIO WORM Parquet Archive
# ---------------------------------------------------------------------------


def _ensure_archive_tables(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("CREATE SCHEMA IF NOT EXISTS archive_itsm")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS archive_itsm.tickets (
            ticket_id VARCHAR PRIMARY KEY,
            subject VARCHAR,
            status VARCHAR,
            ticket_type VARCHAR,
            priority VARCHAR,
            agent_group VARCHAR,
            creation VARCHAR,
            first_responded_on VARCHAR,
            resolution_date VARCHAR,
            closed_at VARCHAR,
            total_hold_time DOUBLE,
            agreement_status VARCHAR,
            user_tags_json VARCHAR,
            effort_band VARCHAR,
            effort_scale_id VARCHAR,
            epic_id VARCHAR,
            work_category VARCHAR,
            owner_office VARCHAR,
            academic_term VARCHAR,
            academic_year VARCHAR,
            requesting_unit VARCHAR,
            active_business_days DOUBLE,
            wait_on_hold_days DOUBLE,
            hours_logged DOUBLE,
            retention_class VARCHAR,
            retain_until_fy VARCHAR,
            legal_hold BOOLEAN,
            archived_to_sql_at_utc VARCHAR,
            payload_sha256 VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS archive_itsm.communications (
            comm_id VARCHAR PRIMARY KEY,
            ticket_id VARCHAR,
            academic_year VARCHAR,
            term_code VARCHAR,
            sender_role VARCHAR,
            sent_at_utc VARCHAR,
            content_sha256 VARCHAR,
            content VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS archive_itsm.attachments (
            attachment_id VARCHAR PRIMARY KEY,
            ticket_id VARCHAR,
            academic_year VARCHAR,
            term_code VARCHAR,
            file_name VARCHAR,
            worm_object_key VARCHAR,
            size_bytes BIGINT,
            content_sha256 VARCHAR
        )
        """
    )


def _normalize_user_tags(raw: object) -> list[str]:
    if isinstance(raw, list):
        return [str(x).strip().lower() for x in raw if str(x).strip()]
    if isinstance(raw, str):
        return [p.strip().lower() for p in raw.split(",") if p.strip()]
    return []


def archive_warm_tickets_to_sql(
    tickets: Sequence[dict[str, Any]],
    *,
    communications_by_ticket: dict[str, list[dict[str, Any]]] | None = None,
    attachments_by_ticket: dict[str, list[dict[str, Any]]] | None = None,
    archive_db_path: Path | None = None,
    parquet_dir: Path | None = None,
    policy: RetentionPolicyConfig | None = None,
    as_of_utc: datetime | None = None,
    stamp_frappe_fn: Callable[[str, str], None] | None = None,
    upload_worm_fn: Callable[[str, bytes, str], None] | None = None,
) -> dict[str, Any]:
    """Sweep `Archived` tickets older than `frappe_warm_days` into DuckDB/Parquet `archive_itsm.*` with SHA-256 parity."""
    cfg = policy or load_retention_policy()
    now = as_of_utc or datetime.now(UTC)
    now_iso = now.isoformat()
    cutoff = now - timedelta(days=cfg.frappe_warm_days)
    db_path = archive_db_path or DEFAULT_ITSM_ARCHIVE_DB
    pq_root = parquet_dir or DEFAULT_ITSM_ARCHIVE_PARQUET_DIR
    db_path.parent.mkdir(parents=True, exist_ok=True)
    pq_root.mkdir(parents=True, exist_ok=True)

    comms_map = communications_by_ticket or {}
    att_map = attachments_by_ticket or {}

    archived_tickets: list[ArchivedTicketRecord] = []
    archived_comms: list[ArchivedCommunicationRecord] = []
    archived_atts: list[ArchivedAttachmentRecord] = []

    for raw in tickets:
        st = str(raw.get("status") or "").strip().lower()
        if st != "archived":
            continue
        if str(raw.get("custom_archived_to_sql_at") or "").strip():
            continue
        ref_dt = _parse_dt(
            str(
                raw.get("custom_closed_at")
                or raw.get("resolution_date")
                or raw.get("modified")
                or raw.get("creation")
                or ""
            )
        )
        if ref_dt is None or ref_dt > cutoff:
            continue

        tid = str(raw.get("name") or raw.get("ticket_id") or "").strip()
        if not tid:
            continue
        term_code = str(raw.get("custom_term_code") or raw.get("academic_term") or "").strip()
        ay = _derive_academic_year(ref_dt, term_code)
        payload_hash = _sha256_canonical(raw)
        rec = ArchivedTicketRecord(
            ticket_id=tid,
            subject=str(raw.get("subject") or "")[:300],
            status="Archived",
            ticket_type=str(raw.get("ticket_type") or ""),
            priority=str(raw.get("priority") or "Medium"),
            agent_group=str(raw.get("agent_group") or ""),
            creation=str(raw.get("creation") or ""),
            first_responded_on=str(raw.get("first_responded_on") or ""),
            resolution_date=str(raw.get("resolution_date") or ""),
            closed_at=str(raw.get("custom_closed_at") or raw.get("resolution_date") or ""),
            total_hold_time=max(0.0, float(raw.get("total_hold_time") or 0.0)),
            agreement_status=str(raw.get("agreement_status") or ""),
            user_tags=_normalize_user_tags(raw.get("_user_tags") or raw.get("user_tags")),
            effort_band=(str(raw.get("custom_effort_band") or raw.get("effort_band") or "").strip() or None),
            effort_scale_id=(str(raw.get("custom_effort_scale_id") or raw.get("effort_scale_id") or "").strip() or None),
            epic_id=str(raw.get("custom_epic_id") or raw.get("epic_id") or ""),
            work_category=str(raw.get("custom_work_category") or raw.get("work_category") or ""),
            owner_office=str(raw.get("owner_office") or ""),
            academic_term=term_code[:16],
            academic_year=ay,
            requesting_unit=str(raw.get("requesting_unit") or raw.get("raised_by") or "")[:120],
            active_business_days=max(0.0, float(raw.get("active_business_days") or 0.0)),
            wait_on_hold_days=max(0.0, float(raw.get("wait_on_hold_days") or 0.0)),
            hours_logged=(float(raw["hours_logged"]) if raw.get("hours_logged") is not None else None),
            retention_class=str(raw.get("custom_retention_class") or "general_helpdesk_tickets"),
            retain_until_fy=str(raw.get("custom_retain_until_fy") or ""),
            legal_hold=bool(raw.get("custom_legal_hold")),
            archived_to_sql_at_utc=now_iso,
            payload_sha256=payload_hash,
        )
        archived_tickets.append(rec)

        for idx, cm in enumerate(comms_map.get(tid) or []):
            content = str(cm.get("content") or "")
            archived_comms.append(
                ArchivedCommunicationRecord(
                    comm_id=str(cm.get("name") or cm.get("comm_id") or f"{tid}-c{idx + 1}"),
                    ticket_id=tid,
                    academic_year=ay,
                    term_code=term_code[:16],
                    sender_role=str(cm.get("sender_role") or cm.get("sender") or ""),
                    sent_at_utc=str(cm.get("creation") or cm.get("sent_at_utc") or ""),
                    content_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
                    content=content,
                )
            )

        for idx, att in enumerate(att_map.get(tid) or []):
            raw_bytes = att.get("bytes")
            blob = raw_bytes if isinstance(raw_bytes, bytes) else str(att.get("content") or "").encode("utf-8")
            sha = hashlib.sha256(blob).hexdigest()
            fname = str(att.get("file_name") or f"attachment-{idx + 1}.bin")
            obj_key = f"{ay}/{term_code or 'unassigned'}/{tid}/{fname}"
            if upload_worm_fn is not None:
                upload_worm_fn(obj_key, blob, sha)
            archived_atts.append(
                ArchivedAttachmentRecord(
                    attachment_id=str(att.get("name") or att.get("attachment_id") or f"{tid}-a{idx + 1}"),
                    ticket_id=tid,
                    academic_year=ay,
                    term_code=term_code[:16],
                    file_name=fname,
                    worm_object_key=obj_key,
                    size_bytes=len(blob),
                    content_sha256=sha,
                )
            )

    con = duckdb.connect(str(db_path))
    try:
        _ensure_archive_tables(con)
        for rec in archived_tickets:
            con.execute(
                """
                INSERT OR REPLACE INTO archive_itsm.tickets VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                [
                    rec.ticket_id,
                    rec.subject,
                    rec.status,
                    rec.ticket_type,
                    rec.priority,
                    rec.agent_group,
                    rec.creation,
                    rec.first_responded_on,
                    rec.resolution_date,
                    rec.closed_at,
                    rec.total_hold_time,
                    rec.agreement_status,
                    json.dumps(rec.user_tags),
                    rec.effort_band,
                    rec.effort_scale_id,
                    rec.epic_id,
                    rec.work_category,
                    rec.owner_office,
                    rec.academic_term,
                    rec.academic_year,
                    rec.requesting_unit,
                    rec.active_business_days,
                    rec.wait_on_hold_days,
                    rec.hours_logged,
                    rec.retention_class,
                    rec.retain_until_fy,
                    rec.legal_hold,
                    rec.archived_to_sql_at_utc,
                    rec.payload_sha256,
                ],
            )
        for cm in archived_comms:
            con.execute(
                "INSERT OR REPLACE INTO archive_itsm.communications VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    cm.comm_id,
                    cm.ticket_id,
                    cm.academic_year,
                    cm.term_code,
                    cm.sender_role,
                    cm.sent_at_utc,
                    cm.content_sha256,
                    cm.content,
                ],
            )
        for att in archived_atts:
            con.execute(
                "INSERT OR REPLACE INTO archive_itsm.attachments VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    att.attachment_id,
                    att.ticket_id,
                    att.academic_year,
                    att.term_code,
                    att.file_name,
                    att.worm_object_key,
                    att.size_bytes,
                    att.content_sha256,
                ],
            )

        # Verify exact row-count & SHA-256 parity in DuckDB before stamping Frappe
        stored_hashes: dict[str, str] = {}
        if archived_tickets:
            tids = [r.ticket_id for r in archived_tickets]
            placeholders = ", ".join(["?"] * len(tids))
            rows = con.execute(
                f"SELECT ticket_id, payload_sha256 FROM archive_itsm.tickets WHERE ticket_id IN ({placeholders})",
                tids,
            ).fetchall()
            stored_hashes = {str(r[0]): str(r[1]) for r in rows}

        parity_ok = len(stored_hashes) == len(archived_tickets) and all(
            stored_hashes.get(r.ticket_id) == r.payload_sha256 for r in archived_tickets
        )
        if not parity_ok:
            raise RuntimeError("ITSM SQL archive SHA-256 parity check failed; refusing to stamp Frappe.")

        # Export partitioned Parquet snapshot for MinIO WORM & off-ramp
        parquet_files: list[str] = []
        if archived_tickets:
            t_pq = pq_root / "tickets.parquet"
            con.execute(f"COPY archive_itsm.tickets TO '{t_pq.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)")
            parquet_files.append(str(t_pq))
        if archived_comms:
            c_pq = pq_root / "communications.parquet"
            con.execute(f"COPY archive_itsm.communications TO '{c_pq.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)")
            parquet_files.append(str(c_pq))
        if archived_atts:
            a_pq = pq_root / "attachments.parquet"
            con.execute(f"COPY archive_itsm.attachments TO '{a_pq.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)")
            parquet_files.append(str(a_pq))
    finally:
        con.close()

    if stamp_frappe_fn is not None:
        for rec in archived_tickets:
            stamp_frappe_fn(rec.ticket_id, now_iso)

    manifest_sha = _sha256_canonical(
        {
            "tickets": [r.model_dump() for r in archived_tickets],
            "communications": [c.comm_id for c in archived_comms],
            "attachments": [a.model_dump() for a in archived_atts],
        }
    )
    return {
        "archived_at_utc": now_iso,
        "frappe_warm_days": cfg.frappe_warm_days,
        "archived_ticket_count": len(archived_tickets),
        "archived_communication_count": len(archived_comms),
        "archived_attachment_count": len(archived_atts),
        "archived_ticket_ids": [r.ticket_id for r in archived_tickets],
        "parity_verified": True,
        "manifest_sha256": manifest_sha,
        "archive_db_path": str(db_path),
        "parquet_files": parquet_files,
        "worm_bucket": cfg.itsm_archive_bucket,
    }


# ---------------------------------------------------------------------------
# Tier 3: Platform-Wide Statutory Retention & Defensible Disposition Engine
# ---------------------------------------------------------------------------


def _anchor_date_for_record(record: dict[str, Any], rule: RetentionPolicyRule) -> date:
    """Resolve statutory anchor date (`34 CFR 668.24(e)(1)-(2)` award year / last-attended, IRB completion, FY close)."""
    anchor = rule.retention_anchor
    if anchor == "last_attended_award_year_end":
        # Direct Loan / FFEL (`34 CFR 668.24(e)(2)(i)`): 3 years after end of award year student last attended (June 30).
        if record.get("last_attended_award_year_end"):
            return date.fromisoformat(str(record["last_attended_award_year_end"])[:10])
        last_att = _parse_dt(str(record.get("last_attended_date") or record.get("anchor_date") or ""))
        if last_att is not None:
            d = last_att.date()
            ay_end_yr = d.year + 1 if d.month >= 7 else d.year
            return date(ay_end_yr, 6, 30)
    if anchor == "award_year_end":
        if record.get("award_year_end"):
            return date.fromisoformat(str(record["award_year_end"])[:10])
        aw_dt = _parse_dt(str(record.get("award_date") or record.get("anchor_date") or ""))
        if aw_dt is not None:
            d = aw_dt.date()
            ay_end_yr = d.year + 1 if d.month >= 7 else d.year
            return date(ay_end_yr, 6, 30)
    if anchor == "final_financial_report" and record.get("final_financial_report_date"):
        return date.fromisoformat(str(record["final_financial_report_date"])[:10])
    if anchor == "agreement_expiration" and record.get("agreement_expiration_date"):
        return date.fromisoformat(str(record["agreement_expiration_date"])[:10])
    if anchor == "completion_date" and record.get("completion_date"):
        return date.fromisoformat(str(record["completion_date"])[:10])
    if anchor == "term_turnover" and record.get("census_freeze_date"):
        return date.fromisoformat(str(record["census_freeze_date"])[:10])

    raw_dt = _parse_dt(str(record.get("anchor_date") or record.get("fiscal_year_end") or record.get("last_used_at") or ""))
    if raw_dt is not None:
        return raw_dt.date()
    return datetime.now(UTC).date()


def _matching_holds(record: dict[str, Any], holds: Sequence[LegalHoldSpec]) -> list[str]:
    """Return all active hold IDs that suspend disposition (`FRCP 37(e)`, `34 CFR 99.10(e)`, `34 CFR 668.24(e)(3)`)."""
    matched: list[str] = []
    if bool(record.get("legal_hold") or record.get("custom_legal_hold")):
        matched.append("RECORD_LEGAL_HOLD_FLAG")
    if bool(record.get("pending_ferpa_inspection_request")):
        matched.append("FERPA_99_10_E_INSPECTION_HOLD")
    if bool(record.get("active_title_iv_audit")):
        matched.append("TITLE_IV_668_24_E_3_AUDIT_HOLD")

    rid = str(record.get("record_id") or "")
    rcls = str(record.get("record_class") or "")
    rterm = str(record.get("term_code") or "")
    roff = str(record.get("owner_office") or "")
    rcust = str(record.get("custodian") or record.get("subject_hash") or "")

    for hold in holds:
        if not hold.active:
            continue
        if hold.scope_record_ids and rid in hold.scope_record_ids:
            matched.append(hold.hold_id)
            continue
        if hold.scope_custodians and rcust and rcust in hold.scope_custodians:
            matched.append(hold.hold_id)
            continue
        if hold.scope_record_classes and rcls in hold.scope_record_classes:
            matched.append(hold.hold_id)
            continue
        if hold.scope_term_codes and rterm and rterm in hold.scope_term_codes:
            matched.append(hold.hold_id)
            continue
        if hold.scope_offices and roff and roff in hold.scope_offices:
            matched.append(hold.hold_id)
    return sorted(set(matched))


def evaluate_disposition_manifest(
    records: Sequence[dict[str, Any]],
    *,
    policy: RetentionPolicyConfig | None = None,
    extra_holds: Sequence[LegalHoldSpec] | None = None,
    as_of_date: date | None = None,
) -> DispositionReviewManifest:
    """Evaluate platform records against `deploy/retention_policy.json` and active Legal Holds (`report_only` safe)."""
    cfg = policy or load_retention_policy()
    today = as_of_date or datetime.now(UTC).date()
    rules_by_cls = {r.record_class: r for r in cfg.rules}
    all_holds = [*cfg.active_holds, *(extra_holds or ())]

    candidates: list[DispositionCandidate] = []
    eligible_n = archival_n = held_n = retained_n = perm_n = 0

    for rec in records:
        rid = str(rec.get("record_id") or "").strip()
        rcls = str(rec.get("record_class") or "").strip()
        if not rid or not rcls:
            continue
        rule = rules_by_cls.get(rcls)
        if rule is None:
            raise ValueError(f"Unknown retention record_class {rcls!r} for record {rid!r}.")

        anchor_dt = _anchor_date_for_record(rec, rule)
        if rule.never_purge or rule.retention_anchor == "permanent":
            perm_n += 1
            candidates.append(
                DispositionCandidate(
                    record_id=rid,
                    record_class=rcls,
                    authority=rule.authority,
                    anchor_date=anchor_dt.isoformat(),
                    eligible_after_date="9999-12-31",
                    sanitization_method="protected_permanent",
                    status="protected_permanent",
                    reason="Protected permanent institutional/statutory record (never_purge=true).",
                )
            )
            continue

        eligible_after = anchor_dt + timedelta(days=rule.min_retention_days)
        hold_ids = _matching_holds(rec, all_holds)
        if hold_ids:
            held_n += 1
            candidates.append(
                DispositionCandidate(
                    record_id=rid,
                    record_class=rcls,
                    authority=rule.authority,
                    anchor_date=anchor_dt.isoformat(),
                    eligible_after_date=eligible_after.isoformat(),
                    sanitization_method=rule.sanitization_method,
                    status="held_suspended",
                    hold_ids=hold_ids,
                    reason=f"Disposition suspended by active hold(s): {', '.join(hold_ids)}.",
                )
            )
        elif today < eligible_after:
            retained_n += 1
            candidates.append(
                DispositionCandidate(
                    record_id=rid,
                    record_class=rcls,
                    authority=rule.authority,
                    anchor_date=anchor_dt.isoformat(),
                    eligible_after_date=eligible_after.isoformat(),
                    sanitization_method=rule.sanitization_method,
                    status="retained_within_floor",
                    reason=f"Within statutory retention floor until {eligible_after.isoformat()}.",
                )
            )
        elif rule.disposition_action == "archival_review":
            archival_n += 1
            candidates.append(
                DispositionCandidate(
                    record_id=rid,
                    record_class=rcls,
                    authority=rule.authority,
                    anchor_date=anchor_dt.isoformat(),
                    eligible_after_date=eligible_after.isoformat(),
                    sanitization_method=rule.sanitization_method,
                    status="pending_archival_review",
                    reason=(
                        f"Passed statutory floor ({eligible_after.isoformat()}); "
                        "routed for University Archives / Records Officer appraisal."
                    ),
                )
            )
        else:
            eligible_n += 1
            candidates.append(
                DispositionCandidate(
                    record_id=rid,
                    record_class=rcls,
                    authority=rule.authority,
                    anchor_date=anchor_dt.isoformat(),
                    eligible_after_date=eligible_after.isoformat(),
                    sanitization_method=rule.sanitization_method,
                    status="eligible_for_disposition",
                    reason=f"Passed statutory floor ({eligible_after.isoformat()}); eligible for {rule.sanitization_method}.",
                )
            )

    now_iso = _utc_now_iso()
    manifest_id = f"disp-{today.isoformat()}-{_sha256_canonical([c.record_id for c in candidates])[:8]}"
    manifest_sha = _sha256_canonical([c.model_dump() for c in candidates])
    return DispositionReviewManifest(
        manifest_id=manifest_id,
        generated_at_utc=now_iso,
        as_of_date=today.isoformat(),
        disposition_mode=cfg.disposition_mode,
        glba_annual_policy_review_due=cfg.glba_annual_review_required,
        eligible_count=eligible_n,
        archival_review_count=archival_n,
        held_count=held_n,
        retained_count=retained_n,
        protected_permanent_count=perm_n,
        candidates=candidates,
        manifest_sha256=manifest_sha,
    )


def _read_last_cert_hash(ledger_path: Path) -> str:
    if not ledger_path.is_file():
        return GENESIS_SHA256
    last = GENESIS_SHA256
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        last = str(row.get("entry_sha256") or last)
    return last


def execute_approved_disposition(
    manifest: DispositionReviewManifest,
    *,
    approver_1: str,
    approver_2: str,
    policy: RetentionPolicyConfig | None = None,
    purge_callback: Callable[[DispositionCandidate], None] | None = None,
    ledger_path: Path | None = None,
    force_execute_mode: bool = False,
    agreement_ref: str = "",
) -> SanitizationCertificate:
    """Execute verified disposition ONLY after dual-control sign-off and emit a hash-chained NIST SP 800-88 Certificate."""
    cfg = policy or load_retention_policy()
    if cfg.disposition_mode == "report_only" and not force_execute_mode:
        raise PermissionError(
            "Disposition policy is in 'report_only' mode (safe default). "
            "Switch to 'approved_execute' or explicitly authorize execution after dual-control review."
        )
    a1 = approver_1.strip().lower()
    a2 = approver_2.strip().lower()
    if cfg.require_dual_control_approval and (not a1 or not a2 or a1 == a2):
        raise PermissionError(
            "Dual-control disposition requires two distinct authorized approvers "
            "(e.g. Records Officer / General Counsel and IR Director)."
        )

    rules_by_cls = {r.record_class: r for r in cfg.rules}
    purged_ids: list[str] = []
    by_class: Counter[str] = Counter()
    methods: dict[str, SanitizationMethod] = {}
    held_skipped = 0
    needs_ext_attest = False

    for cand in manifest.candidates:
        if cand.status == "held_suspended":
            held_skipped += 1
            continue
        if cand.status != "eligible_for_disposition":
            continue
        if purge_callback is not None:
            purge_callback(cand)
        purged_ids.append(cand.record_id)
        by_class[cand.record_class] += 1
        methods[cand.record_class] = cand.sanitization_method
        rule = rules_by_cls.get(cand.record_class)
        if rule is not None and rule.external_attestation_required:
            needs_ext_attest = True

    target_ledger = ledger_path or DEFAULT_CERT_LEDGER_PATH
    target_ledger.parent.mkdir(parents=True, exist_ok=True)
    prev_sha = _read_last_cert_hash(target_ledger)
    now_iso = _utc_now_iso()
    cert_id = f"cert-{manifest.as_of_date}-{_sha256_canonical([manifest.manifest_id, now_iso])[:8]}"

    body_for_hash = {
        "certificate_id": cert_id,
        "manifest_id": manifest.manifest_id,
        "manifest_sha256": manifest.manifest_sha256,
        "executed_at_utc": now_iso,
        "approver_1": a1,
        "approver_2": a2,
        "purged_record_ids": purged_ids,
        "purged_by_class": dict(by_class),
        "sanitization_methods": methods,
        "held_skipped_count": held_skipped,
        "agreement_ref": agreement_ref.strip(),
        "external_attestation_required": needs_ext_attest,
        "prev_sha256": prev_sha,
    }
    entry_sha = _sha256_canonical(body_for_hash)
    cert = SanitizationCertificate(**body_for_hash, entry_sha256=entry_sha)

    with target_ledger.open("a", encoding="utf-8") as fh:
        fh.write(cert.model_dump_json() + "\n")
    return cert


def verify_certificate_chain(ledger_path: Path | None = None) -> tuple[bool, int]:
    """Verify unbroken SHA-256 hash chain across `disposition_certificates.jsonl`."""
    path = ledger_path or DEFAULT_CERT_LEDGER_PATH
    if not path.is_file():
        return True, 0
    expected_prev = GENESIS_SHA256
    count = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        if str(row.get("prev_sha256") or "") != expected_prev:
            return False, count
        check_body = {k: v for k, v in row.items() if k != "entry_sha256"}
        computed = _sha256_canonical(check_body)
        if computed != str(row.get("entry_sha256") or ""):
            return False, count
        expected_prev = computed
        count += 1
    return True, count


def load_archived_tickets_for_work_report(archive_db_path: Path | None = None) -> list[dict[str, Any]]:
    """Load cold `archive_itsm.tickets` rows into the canonical Work Report ticket dict shape."""
    db_path = archive_db_path or Path(os.getenv("EDUOSS_ITSM_ARCHIVE_DB", str(DEFAULT_ITSM_ARCHIVE_DB)))
    if not db_path.is_file():
        return []
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        has_tbl = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'archive_itsm' AND table_name = 'tickets'"
        ).fetchone()
        if not has_tbl or int(has_tbl[0]) == 0:
            return []
        rows = con.execute(
            """
            SELECT ticket_id, subject, status, ticket_type, priority, agent_group,
                   creation, resolution_date, user_tags_json, effort_band, epic_id,
                   work_category, owner_office, academic_term, requesting_unit,
                   active_business_days, wait_on_hold_days, hours_logged, agreement_status
            FROM archive_itsm.tickets
            """
        ).fetchall()
    except duckdb.Error:
        return []
    finally:
        con.close()

    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            tags = json.loads(str(r[8] or "[]"))
        except json.JSONDecodeError:
            tags = []
        out.append(
            {
                "name": str(r[0]),
                "subject": str(r[1] or ""),
                "status": str(r[2] or "Archived"),
                "ticket_type": str(r[3] or "Ad-Hoc Data Request"),
                "priority": str(r[4] or "Medium"),
                "agent_group": str(r[5] or ""),
                "creation": str(r[6] or ""),
                "modified": str(r[7] or r[6] or ""),
                "tags": tags if isinstance(tags, list) else [],
                "custom_effort_band": str(r[9] or ""),
                "custom_epic_id": str(r[10] or ""),
                "custom_work_category": str(r[11] or ""),
                "owner_office": str(r[12] or ""),
                "academic_term": str(r[13] or ""),
                "requesting_unit": str(r[14] or ""),
                "active_business_days": float(r[15] or 0.0),
                "hold_business_days": float(r[16] or 0.0),
                "hours_logged": float(r[17]) if r[17] is not None else None,
                "sla_met": (str(r[18] or "").lower() == "fulfilled") if r[18] else None,
            }
        )
    return out


def build_minio_worm_uploader(bucket: str) -> Callable[[str, bytes, str], None] | None:
    """Return a best-effort MinIO S3 Object Lock WORM uploader when `MINIO_ENDPOINT` is configured."""
    endpoint = os.getenv("MINIO_ENDPOINT", "").strip()
    if not endpoint:
        return None
    try:
        import io
        from minio import Minio

        secure = os.getenv("MINIO_SECURE", "false").strip().lower() in {"1", "true", "yes"}
        client = Minio(
            endpoint.replace("https://", "").replace("http://", ""),
            access_key=os.getenv("MINIO_ROOT_USER", "minioadmin"),
            secret_key=os.getenv("MINIO_ROOT_PASSWORD", "change_me_local_minio"),
            secure=secure,
        )
        if not client.bucket_exists(bucket):
            client.make_bucket(bucket, object_lock=True)

        def _upload(object_key: str, data: bytes, sha256_hex: str) -> None:
            client.put_object(
                bucket,
                object_key,
                io.BytesIO(data),
                length=len(data),
                metadata={"x-amz-meta-sha256": sha256_hex},
            )

        return _upload
    except (ImportError, OSError, ValueError):
        return None


def find_suppressed_records_after_restore(
    restored_record_ids: Sequence[str],
    ledger_path: Path | None = None,
) -> list[str]:
    """Return restored record IDs that appear in verified SanitizationCertificates (prevents backup resurrection)."""
    path = ledger_path or DEFAULT_CERT_LEDGER_PATH
    if not path.is_file() or not restored_record_ids:
        return []
    chain_ok, _ = verify_certificate_chain(path)
    if not chain_ok:
        raise ValueError("Sanitization certificate ledger failed SHA-256 verification; refusing suppression replay.")
    purged: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        for rid in row.get("purged_record_ids") or []:
            purged.add(str(rid))
    return sorted({str(rid) for rid in restored_record_ids if str(rid) in purged})


def summarize_retention_audit_status(
    *,
    policy_path: Path | None = None,
    ledger_path: Path | None = None,
    archive_db_path: Path | None = None,
    as_of_utc: datetime | None = None,
) -> dict[str, Any]:
    """Return concise retention, Legal Hold, cold archive, and certificate-chain status for `make audit`."""
    policy = load_retention_policy(policy_path)
    chain_ok, cert_count = verify_certificate_chain(ledger_path)
    archived = load_archived_tickets_for_work_report(archive_db_path)
    now = as_of_utc or datetime.now(UTC)
    active_holds = [h for h in policy.active_holds if h.active]
    overdue_hold_reviews = 0
    for hold in active_holds:
        due = _parse_dt(hold.review_due_utc)
        if due is not None and due < now:
            overdue_hold_reviews += 1
    status = "ok" if (chain_ok and overdue_hold_reviews == 0) else "alert"
    return {
        "status": status,
        "policy_verified_as_of": policy.policy_verified_as_of,
        "disposition_mode": policy.disposition_mode,
        "kanban_sweep_after_days": policy.kanban_sweep_after_days,
        "frappe_warm_days": policy.frappe_warm_days,
        "rule_count": len(policy.rules),
        "active_legal_holds": len(active_holds),
        "overdue_hold_reviews": overdue_hold_reviews,
        "archived_sql_tickets": len(archived),
        "certificate_chain_valid": chain_ok,
        "certificate_count": cert_count,
    }
