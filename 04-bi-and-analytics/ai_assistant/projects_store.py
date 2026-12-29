"""SQLite WAL + SHA-256 hash-chained store and scheduling/reporting engine for `/projects/` (#301)."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import uuid
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.api_contracts import (
    WORK_CATEGORY_LABELS,
    BandCalibrationStats,
    EffortScaleConfig,
    EpicSpec,
    FrappeFlowMetrics,
    ReportWindowKind,
    WorkCategory,
    WorkReportSummary,
    default_effort_bands,
)
from scripts.runtime_env import is_production_env

DEFAULT_PROJECTS_DB_PATH = REPO_ROOT / "data" / "audit" / "projects_plan.db"
CoordinationTier = Literal["internal", "cross_office", "external_vendor"]
LinkType = Literal[
    "frappe_ticket",
    "external_ticket",
    "cookbook_page",
    "superset",
    "dagster",
    "openmetadata",
    "mlflow",
    "statutory_vault",
]
_VALID_LINK_TYPES: frozenset[str] = frozenset(
    {"frappe_ticket", "external_ticket", "cookbook_page", "superset", "dagster", "openmetadata", "mlflow", "statutory_vault"}
)
_VALID_COORD_TIERS: frozenset[str] = frozenset({"internal", "cross_office", "external_vendor"})
_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _slugify(raw: str, prefix: str = "ep") -> str:
    cleaned = _SLUG_CLEAN_RE.sub("-", raw.strip().lower()).strip("-")[:52]
    if not cleaned:
        return f"{prefix}-{uuid.uuid4().hex[:8]}"
    if not cleaned[0].isalnum():
        cleaned = f"{prefix}-{cleaned}"
    return cleaned


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    idx = (len(ordered) - 1) * pct
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(ordered[lo], 2)
    val = ordered[lo] + (ordered[hi] - ordered[lo]) * (idx - lo)
    return round(val, 2)


def _add_business_days(start: date, business_days: int) -> date:
    cur = start
    remaining = max(0, business_days)
    while remaining > 0:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            remaining -= 1
    return cur


def _business_days_between(start_s: str, end_s: str) -> float:
    if not start_s or not end_s:
        return 0.0
    try:
        d0 = date.fromisoformat(start_s[:10])
        d1 = date.fromisoformat(end_s[:10])
    except ValueError:
        return 0.0
    if d1 <= d0:
        return 0.0
    total = 0
    cur = d0
    while cur < d1:
        if cur.weekday() < 5:
            total += 1
        cur += timedelta(days=1)
    return float(total)


def load_sop_catalog() -> list[dict[str, Any]]:
    """Load declarative SOP runbook definitions via `cookbook_builder.metadata.load_sop_specs()`."""
    ticketing_dir = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
    if ticketing_dir not in sys.path:
        sys.path.insert(0, ticketing_dir)
    try:
        from cookbook_builder.metadata import load_sop_specs

        catalog = load_sop_specs()
    except (OSError, ValueError, ImportError):
        return []
    out: list[dict[str, Any]] = []
    for spec in sorted(catalog.sops, key=lambda s: s.id):
        steps = [
            {
                "step_id": str(st.step_id),
                "title": str(st.title),
                "section": str(st.section),
                "regulatory_track": str(st.regulatory_track),
                "model_refs": [str(m) for m in st.model_refs],
            }
            for st in spec.steps
        ]
        out.append(
            {
                "id": str(spec.id),
                "title": str(spec.title or spec.id),
                "brief": str(spec.brief),
                "output_path": str(spec.output_path),
                "owner": str(spec.owner),
                "frappe_queue": str(spec.frappe_queue or "ir-core-analytics"),
                "priority": str(spec.priority or "Medium"),
                "cadence": str(spec.cadence),
                "step_count": len(steps),
                "steps": steps,
            }
        )
    return out


class ProjectsStore:
    """SQLite WAL persistence layer with hash-chained audit history for `/projects/`."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = (db_path or Path(os.getenv("EDUOSS_PROJECTS_DB", str(DEFAULT_PROJECTS_DB_PATH)))).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=15.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL;")
        con.execute("PRAGMA foreign_keys=ON;")
        return con

    def _init_schema(self) -> None:
        with self._connect() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS epics (
                    epic_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    work_category TEXT NOT NULL DEFAULT 'strategic_project',
                    owner_office TEXT NOT NULL DEFAULT '',
                    requesting_unit TEXT NOT NULL DEFAULT '',
                    initiative_id TEXT NOT NULL DEFAULT '',
                    academic_term TEXT NOT NULL DEFAULT '',
                    effort_scale_id TEXT NOT NULL DEFAULT 'default',
                    effort_band TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    epic_fte REAL NOT NULL DEFAULT 0.5,
                    coordination_tier TEXT NOT NULL DEFAULT 'internal',
                    start_date TEXT NOT NULL DEFAULT '',
                    target_end_date TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'planned',
                    sop_id TEXT NOT NULL DEFAULT '',
                    retention_class TEXT NOT NULL DEFAULT 'operational_standard',
                    statutory_manifest_sha256 TEXT NOT NULL DEFAULT '',
                    hours_logged REAL NOT NULL DEFAULT 0.0,
                    created_by TEXT NOT NULL DEFAULT 'system',
                    created_at_utc TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS epic_dependencies (
                    epic_id TEXT NOT NULL REFERENCES epics(epic_id) ON DELETE CASCADE,
                    depends_on_epic_id TEXT NOT NULL REFERENCES epics(epic_id) ON DELETE CASCADE,
                    PRIMARY KEY (epic_id, depends_on_epic_id)
                );

                CREATE TABLE IF NOT EXISTS epic_links (
                    link_id TEXT PRIMARY KEY,
                    epic_id TEXT NOT NULL REFERENCES epics(epic_id) ON DELETE CASCADE,
                    link_type TEXT NOT NULL,
                    ref_id TEXT NOT NULL,
                    label TEXT NOT NULL DEFAULT '',
                    url TEXT NOT NULL DEFAULT '',
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    created_at_utc TEXT NOT NULL,
                    UNIQUE (epic_id, link_type, ref_id)
                );

                CREATE TABLE IF NOT EXISTS effort_scales (
                    scale_id TEXT PRIMARY KEY,
                    config_json TEXT NOT NULL,
                    updated_by TEXT NOT NULL DEFAULT 'system',
                    updated_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS fte_blocks (
                    block_id TEXT PRIMARY KEY,
                    period_label TEXT NOT NULL,
                    epic_id TEXT NOT NULL DEFAULT '',
                    owner_office TEXT NOT NULL DEFAULT '',
                    work_category TEXT NOT NULL DEFAULT 'strategic_project',
                    fte_pct REAL NOT NULL DEFAULT 0.0,
                    hours_logged REAL NOT NULL DEFAULT 0.0,
                    updated_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS epic_checklist_state (
                    epic_id TEXT NOT NULL REFERENCES epics(epic_id) ON DELETE CASCADE,
                    page_path TEXT NOT NULL,
                    item_index INTEGER NOT NULL,
                    checked INTEGER NOT NULL DEFAULT 0,
                    updated_by TEXT NOT NULL DEFAULT 'system',
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY (epic_id, page_path, item_index)
                );

                CREATE TABLE IF NOT EXISTS projects_audit_log (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp_utc TEXT NOT NULL,
                    actor_email TEXT NOT NULL,
                    actor_role TEXT NOT NULL,
                    entity_type TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    prev_sha256 TEXT NOT NULL,
                    entry_sha256 TEXT NOT NULL
                );
                """
            )
            # Ensure default EffortScaleConfig exists.
            cur = con.execute("SELECT 1 FROM effort_scales WHERE scale_id = 'default'").fetchone()
            if cur is None:
                default_scale = EffortScaleConfig(scale_id="default", bands=default_effort_bands())
                con.execute(
                    "INSERT INTO effort_scales (scale_id, config_json, updated_by, updated_at_utc) VALUES (?, ?, ?, ?)",
                    ("default", default_scale.model_dump_json(), "system", _utc_now_iso()),
                )

    def _append_audit(
        self,
        con: sqlite3.Connection,
        *,
        actor_email: str,
        actor_role: str,
        entity_type: str,
        entity_id: str,
        action: str,
        summary: str,
        payload: dict[str, Any],
    ) -> str:
        prev_row = con.execute("SELECT entry_sha256 FROM projects_audit_log ORDER BY seq DESC LIMIT 1").fetchone()
        prev_hash = str(prev_row["entry_sha256"]) if prev_row else "GENESIS"
        ts = _utc_now_iso()
        payload_s = json.dumps(payload, sort_keys=True, default=str)
        canonical = json.dumps(
            {
                "timestamp_utc": ts,
                "actor_email": actor_email,
                "actor_role": actor_role,
                "entity_type": entity_type,
                "entity_id": entity_id,
                "action": action,
                "summary": summary,
                "payload_json": payload_s,
                "prev_sha256": prev_hash,
            },
            sort_keys=True,
        )
        entry_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        con.execute(
            """
            INSERT INTO projects_audit_log
              (timestamp_utc, actor_email, actor_role, entity_type, entity_id, action, summary, payload_json, prev_sha256, entry_sha256)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (ts, actor_email, actor_role, entity_type, entity_id, action, summary, payload_s, prev_hash, entry_hash),
        )
        return entry_hash

    def verify_audit_chain(self) -> tuple[bool, int]:
        """Verify integrity of the SHA-256 hash-chained `projects_audit_log`."""
        with self._connect() as con:
            rows = con.execute("SELECT * FROM projects_audit_log ORDER BY seq ASC").fetchall()
        expected_prev = "GENESIS"
        for row in rows:
            if str(row["prev_sha256"]) != expected_prev:
                return False, len(rows)
            canonical = json.dumps(
                {
                    "timestamp_utc": str(row["timestamp_utc"]),
                    "actor_email": str(row["actor_email"]),
                    "actor_role": str(row["actor_role"]),
                    "entity_type": str(row["entity_type"]),
                    "entity_id": str(row["entity_id"]),
                    "action": str(row["action"]),
                    "summary": str(row["summary"]),
                    "payload_json": str(row["payload_json"]),
                    "prev_sha256": expected_prev,
                },
                sort_keys=True,
            )
            computed = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            if computed != str(row["entry_sha256"]):
                return False, len(rows)
            expected_prev = computed
        return True, len(rows)

    def get_effort_scale(self, scale_id: str = "default") -> EffortScaleConfig:
        """Fetch an EffortScaleConfig by ID, falling back to `default`."""
        with self._connect() as con:
            row = con.execute("SELECT config_json FROM effort_scales WHERE scale_id = ?", (scale_id,)).fetchone()
            if row is None and scale_id != "default":
                row = con.execute("SELECT config_json FROM effort_scales WHERE scale_id = 'default'").fetchone()
        if row is None:
            return EffortScaleConfig(scale_id="default")
        return EffortScaleConfig.model_validate_json(str(row["config_json"]))

    def list_effort_scales(self) -> list[dict[str, Any]]:
        """List all configured EffortScaleConfig definitions with formatted band labels."""
        with self._connect() as con:
            rows = con.execute("SELECT config_json, updated_by, updated_at_utc FROM effort_scales ORDER BY scale_id").fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            cfg = EffortScaleConfig.model_validate_json(str(row["config_json"]))
            dump = cfg.model_dump()
            dump["band_labels"] = {b.band: b.display_label() for b in cfg.bands}
            dump["updated_by"] = str(row["updated_by"])
            dump["updated_at_utc"] = str(row["updated_at_utc"])
            out.append(dump)
        return out

    def save_effort_scale(
        self,
        scale: EffortScaleConfig,
        *,
        actor_email: str = "system",
        actor_role: str = "admin",
    ) -> dict[str, Any]:
        """Persist a validated EffortScaleConfig and record a hash-chained audit entry."""
        now = _utc_now_iso()
        with self._connect() as con:
            con.execute(
                """
                INSERT INTO effort_scales (scale_id, config_json, updated_by, updated_at_utc)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(scale_id) DO UPDATE SET
                    config_json = excluded.config_json,
                    updated_by = excluded.updated_by,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (scale.scale_id, scale.model_dump_json(), actor_email, now),
            )
            self._append_audit(
                con,
                actor_email=actor_email,
                actor_role=actor_role,
                entity_type="effort_scale",
                entity_id=scale.scale_id,
                action="save_scale",
                summary=f"Saved effort scale '{scale.scale_id}' ({scale.mode}, {scale.time_tracking_mode})",
                payload=scale.model_dump(),
            )
        dump = scale.model_dump()
        dump["band_labels"] = {b.band: b.display_label() for b in scale.bands}
        return dump

    def _would_create_cycle(self, con: sqlite3.Connection, epic_id: str, new_deps: list[str]) -> bool:
        # Check if epic_id is reachable from any node in new_deps via existing dependencies.
        adj: dict[str, list[str]] = defaultdict(list)
        for r in con.execute("SELECT epic_id, depends_on_epic_id FROM epic_dependencies").fetchall():
            if str(r["epic_id"]) != epic_id:
                adj[str(r["epic_id"])].append(str(r["depends_on_epic_id"]))
        adj[epic_id] = list(new_deps)
        visited: set[str] = set()
        stack = list(new_deps)
        while stack:
            cur = stack.pop()
            if cur == epic_id:
                return True
            if cur in visited:
                continue
            visited.add(cur)
            stack.extend(adj.get(cur, []))
        return False

    def get_valid_tag_vocabulary(self) -> list[str]:
        """Return sorted valid Epic tags derived from canonical defaults, `sop_specs.yaml`, and Effort Scales."""
        vocab: set[str] = set(BASE_VALID_TAGS)
        for scale in self.list_effort_scales():
            for band in scale.get("bands") or []:
                for t in band.get("tags") or []:
                    norm = str(t).strip().lower()
                    if norm:
                        vocab.add(norm)
        for sp in load_sop_catalog():
            sid = str(sp.get("id") or "").strip().lower()
            if sid:
                vocab.add(sid)
        return sorted(vocab)

    def upsert_epic(
        self,
        payload: dict[str, Any],
        *,
        actor_email: str = "system",
        actor_role: str = "admin",
        depends_on: list[str] | None = None,
        expected_updated_at: str = "",
    ) -> dict[str, Any]:
        """Validate via `EpicSpec`, persist Epic + optional dependencies, and append audit trail."""
        raw = dict(payload)
        if not str(raw.get("epic_id") or "").strip():
            raw["epic_id"] = _slugify(str(raw.get("title") or "epic"))
        raw_tags = raw.get("tags")
        norm_tags = [str(t).strip().lower() for t in (raw_tags or []) if str(t).strip()] if isinstance(raw_tags, list) else []
        if not norm_tags:
            norm_tags = [DEFAULT_EPIC_TAG]
        valid_vocab = set(self.get_valid_tag_vocabulary())
        unknown = [t for t in norm_tags if t not in valid_vocab]
        if unknown:
            raise ValueError(
                f"Unknown tag(s): {', '.join(unknown)}. Use a valid tag or add custom tags in Effort Scales."
            )

        spec = EpicSpec.model_validate(
            {
                "epic_id": raw["epic_id"],
                "title": raw.get("title", ""),
                "work_category": raw.get("work_category", "strategic_project"),
                "owner_office": raw.get("owner_office", ""),
                "requesting_unit": raw.get("requesting_unit", ""),
                "initiative_id": raw.get("initiative_id", ""),
                "academic_term": raw.get("academic_term", ""),
                "effort_scale_id": raw.get("effort_scale_id", "default"),
                "effort_band": raw.get("effort_band", ""),
                "tags": norm_tags,
                "epic_fte": raw.get("epic_fte", 0.5),
                "start_date": raw.get("start_date", ""),
                "target_end_date": raw.get("target_end_date", ""),
                "status": raw.get("status", "planned"),
                "sop_id": raw.get("sop_id", ""),
                "statutory_manifest_sha256": raw.get("statutory_manifest_sha256", ""),
                "linked_ticket_ids": raw.get("linked_ticket_ids", []),
            }
        )
        if spec.start_date and spec.target_end_date and spec.target_end_date < spec.start_date:
            raise ValueError("target_end_date cannot precede start_date.")
        coord_tier = str(raw.get("coordination_tier") or "internal").strip().lower()
        if coord_tier not in _VALID_COORD_TIERS:
            raise ValueError(f"Invalid coordination_tier {coord_tier!r}.")
        description = str(raw.get("description") or "").strip()[:2000]
        retention_class = str(raw.get("retention_class") or "operational_standard").strip()[:64]
        hours_logged = max(0.0, float(raw.get("hours_logged") or 0.0))
        now = _utc_now_iso()

        with self._connect() as con:
            existing = con.execute(
                "SELECT created_by, created_at_utc, updated_at_utc, retention_class FROM epics WHERE epic_id = ?",
                (spec.epic_id,),
            ).fetchone()
            if existing and expected_updated_at and str(existing["updated_at_utc"]) != expected_updated_at:
                raise RuntimeError("Epic was modified by another user; refresh and retry.")
            action = "update_epic" if existing else "create_epic"
            created_by = str(existing["created_by"]) if existing else actor_email
            created_at = str(existing["created_at_utc"]) if existing else now
            if existing and str(existing["retention_class"]) == "statutory_permanent":
                retention_class = "statutory_permanent"

            con.execute(
                """
                INSERT INTO epics (
                    epic_id, title, description, work_category, owner_office, requesting_unit,
                    initiative_id, academic_term, effort_scale_id, effort_band, tags_json,
                    epic_fte, coordination_tier, start_date, target_end_date, status, sop_id,
                    retention_class, statutory_manifest_sha256, hours_logged,
                    created_by, created_at_utc, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(epic_id) DO UPDATE SET
                    title = excluded.title,
                    description = excluded.description,
                    work_category = excluded.work_category,
                    owner_office = excluded.owner_office,
                    requesting_unit = excluded.requesting_unit,
                    initiative_id = excluded.initiative_id,
                    academic_term = excluded.academic_term,
                    effort_scale_id = excluded.effort_scale_id,
                    effort_band = excluded.effort_band,
                    tags_json = excluded.tags_json,
                    epic_fte = excluded.epic_fte,
                    coordination_tier = excluded.coordination_tier,
                    start_date = excluded.start_date,
                    target_end_date = excluded.target_end_date,
                    status = excluded.status,
                    sop_id = excluded.sop_id,
                    retention_class = excluded.retention_class,
                    statutory_manifest_sha256 = excluded.statutory_manifest_sha256,
                    hours_logged = excluded.hours_logged,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    spec.epic_id,
                    spec.title,
                    description,
                    spec.work_category,
                    spec.owner_office,
                    spec.requesting_unit,
                    spec.initiative_id,
                    spec.academic_term,
                    spec.effort_scale_id,
                    spec.effort_band,
                    json.dumps(spec.tags),
                    spec.epic_fte,
                    coord_tier,
                    spec.start_date,
                    spec.target_end_date,
                    spec.status,
                    spec.sop_id,
                    retention_class,
                    spec.statutory_manifest_sha256,
                    hours_logged,
                    created_by,
                    created_at,
                    now,
                ),
            )
            if depends_on is not None:
                clean_deps = [d.strip().lower() for d in depends_on if d and d.strip().lower() != spec.epic_id]
                # Keep only dependencies pointing to existing epics and block cycles.
                valid_deps = [
                    d
                    for d in dict.fromkeys(clean_deps)
                    if con.execute("SELECT 1 FROM epics WHERE epic_id = ?", (d,)).fetchone() is not None
                ]
                if self._would_create_cycle(con, spec.epic_id, valid_deps):
                    raise ValueError("Dependency would create a cycle between Epics.")
                con.execute("DELETE FROM epic_dependencies WHERE epic_id = ?", (spec.epic_id,))
                for dep_id in valid_deps:
                    con.execute(
                        "INSERT OR IGNORE INTO epic_dependencies (epic_id, depends_on_epic_id) VALUES (?, ?)",
                        (spec.epic_id, dep_id),
                    )
            self._append_audit(
                con,
                actor_email=actor_email,
                actor_role=actor_role,
                entity_type="epic",
                entity_id=spec.epic_id,
                action=action,
                summary=f"{'Updated' if existing else 'Created'} Epic '{spec.title}' ({spec.status})",
                payload={
                    "title": spec.title,
                    "status": spec.status,
                    "start_date": spec.start_date,
                    "target_end_date": spec.target_end_date,
                    "effort_band": spec.effort_band,
                },
            )
        return self.get_epic(spec.epic_id) or {}

    def update_schedule(
        self,
        epic_id: str,
        *,
        start_date: str,
        target_end_date: str,
        actor_email: str = "system",
        actor_role: str = "admin",
    ) -> dict[str, Any]:
        """Update an Epic's timeline dates cleanly (used by Gantt drag-reschedule and edge-resize)."""
        d0 = date.fromisoformat(start_date.strip())
        d1 = date.fromisoformat(target_end_date.strip())
        if d1 < d0:
            raise ValueError("target_end_date cannot precede start_date.")
        now = _utc_now_iso()
        with self._connect() as con:
            row = con.execute("SELECT title FROM epics WHERE epic_id = ?", (epic_id,)).fetchone()
            if row is None:
                raise KeyError(f"Epic {epic_id!r} not found.")
            con.execute(
                "UPDATE epics SET start_date = ?, target_end_date = ?, updated_at_utc = ? WHERE epic_id = ?",
                (d0.isoformat(), d1.isoformat(), now, epic_id),
            )
            self._append_audit(
                con,
                actor_email=actor_email,
                actor_role=actor_role,
                entity_type="epic",
                entity_id=epic_id,
                action="reschedule_epic",
                summary=f"Rescheduled '{row['title']}' to {d0.isoformat()} -> {d1.isoformat()}",
                payload={"start_date": d0.isoformat(), "target_end_date": d1.isoformat()},
            )
        return self.get_epic(epic_id) or {}

    def delete_epic(self, epic_id: str, *, actor_email: str = "system", actor_role: str = "admin") -> tuple[bool, list[str]]:
        """Delete a non-statutory Epic (blocking `statutory_permanent` hard-deletes) and return detached ticket IDs."""
        with self._connect() as con:
            row = con.execute(
                "SELECT title, retention_class FROM epics WHERE epic_id = ?",
                (epic_id,),
            ).fetchone()
            if row is None:
                return False, []
            if str(row["retention_class"]) == "statutory_permanent":
                raise PermissionError(
                    "Statutory permanent Epics cannot be hard-deleted; set status to 'archived' to preserve audit lineage."
                )
            linked_tids = [
                str(r["ref_id"])
                for r in con.execute(
                    "SELECT ref_id FROM epic_links WHERE epic_id = ? AND link_type = 'frappe_ticket'",
                    (epic_id,),
                ).fetchall()
            ]
            con.execute("DELETE FROM epics WHERE epic_id = ?", (epic_id,))
            self._append_audit(
                con,
                actor_email=actor_email,
                actor_role=actor_role,
                entity_type="epic",
                entity_id=epic_id,
                action="delete_epic",
                summary=f"Deleted Epic '{row['title']}'",
                payload={"epic_id": epic_id, "detached_tickets": linked_tids},
            )
        return True, linked_tids

    def get_checklist_overrides(self, epic_id: str, page_path: str) -> dict[int, bool]:
        """Return per-Epic SOP checklist completion overrides (keeping Cookbook Markdown templates clean across cycles)."""
        with self._connect() as con:
            rows = con.execute(
                "SELECT item_index, checked FROM epic_checklist_state WHERE epic_id = ? AND page_path = ?",
                (epic_id, page_path),
            ).fetchall()
        return {int(r["item_index"]): bool(r["checked"]) for r in rows}

    def set_checklist_item_state(
        self,
        epic_id: str,
        page_path: str,
        item_index: int,
        *,
        checked: bool,
        item_text: str = "",
        actor_email: str = "system",
        actor_role: str = "admin",
    ) -> None:
        """Persist per-Epic checklist item state in SQLite WAL and append to tamper-evident audit chain."""
        now = _utc_now_iso()
        with self._connect() as con:
            if con.execute("SELECT 1 FROM epics WHERE epic_id = ?", (epic_id,)).fetchone() is None:
                raise KeyError(f"Epic {epic_id!r} not found.")
            con.execute(
                """
                INSERT INTO epic_checklist_state (epic_id, page_path, item_index, checked, updated_by, updated_at_utc)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(epic_id, page_path, item_index) DO UPDATE SET
                    checked = excluded.checked,
                    updated_by = excluded.updated_by,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (epic_id, page_path, int(item_index), 1 if checked else 0, actor_email, now),
            )
            con.execute("UPDATE epics SET updated_at_utc = ? WHERE epic_id = ?", (now, epic_id))
            self._append_audit(
                con,
                actor_email=actor_email,
                actor_role=actor_role,
                entity_type="epic_checklist",
                entity_id=epic_id,
                action="checklist_toggle",
                summary=f"{'Checked' if checked else 'Unchecked'} SOP step #{item_index + 1} ({item_text[:64]})",
                payload={"page_path": page_path, "item_index": item_index, "checked": checked},
            )

    def export_snapshot(self) -> dict[str, Any]:
        """Emit lossless portable JSON snapshot of all Epics, scales, checklist state, and audit chain status (#349/#350)."""
        ok_chain, audit_count = self.verify_audit_chain()
        with self._connect() as con:
            checks = [
                {
                    "epic_id": str(r["epic_id"]),
                    "page_path": str(r["page_path"]),
                    "item_index": int(r["item_index"]),
                    "checked": bool(r["checked"]),
                    "updated_by": str(r["updated_by"]),
                    "updated_at_utc": str(r["updated_at_utc"]),
                }
                for r in con.execute("SELECT * FROM epic_checklist_state ORDER BY epic_id, page_path, item_index").fetchall()
            ]
        return {
            "schema_version": "1.0",
            "exported_at_utc": _utc_now_iso(),
            "audit_chain_valid": ok_chain,
            "audit_entry_count": audit_count,
            "scales": self.list_effort_scales(),
            "epics": self.list_epics(),
            "checklist_state": checks,
        }

    def add_link(
        self,
        epic_id: str,
        *,
        link_type: str,
        ref_id: str,
        label: str = "",
        url: str = "",
        meta: dict[str, Any] | None = None,
        actor_email: str = "system",
        actor_role: str = "admin",
    ) -> dict[str, Any]:
        """Attach a Frappe ticket, Cookbook SOP page, or platform artifact link to an Epic."""
        if link_type not in _VALID_LINK_TYPES:
            raise ValueError(f"Unsupported link_type {link_type!r}.")
        ref_clean = ref_id.strip()[:200]
        if not ref_clean:
            raise ValueError("ref_id is required.")
        now = _utc_now_iso()
        link_id = f"lnk-{uuid.uuid4().hex[:10]}"
        meta_s = json.dumps(meta or {}, sort_keys=True, default=str)
        with self._connect() as con:
            if con.execute("SELECT 1 FROM epics WHERE epic_id = ?", (epic_id,)).fetchone() is None:
                raise KeyError(f"Epic {epic_id!r} not found.")
            existing = con.execute(
                "SELECT link_id FROM epic_links WHERE epic_id = ? AND link_type = ? AND ref_id = ?",
                (epic_id, link_type, ref_clean),
            ).fetchone()
            if existing:
                link_id = str(existing["link_id"])
                con.execute(
                    "UPDATE epic_links SET label = ?, url = ?, meta_json = ? WHERE link_id = ?",
                    (label.strip()[:200] or ref_clean, url.strip()[:500], meta_s, link_id),
                )
            else:
                con.execute(
                    """
                    INSERT INTO epic_links (link_id, epic_id, link_type, ref_id, label, url, meta_json, created_at_utc)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (link_id, epic_id, link_type, ref_clean, label.strip()[:200] or ref_clean, url.strip()[:500], meta_s, now),
                )
            self._append_audit(
                con,
                actor_email=actor_email,
                actor_role=actor_role,
                entity_type="epic_link",
                entity_id=epic_id,
                action="attach_link",
                summary=f"Linked {link_type} '{ref_clean}' to Epic '{epic_id}'",
                payload={"link_type": link_type, "ref_id": ref_clean, "label": label},
            )
        return {
            "link_id": link_id,
            "epic_id": epic_id,
            "link_type": link_type,
            "ref_id": ref_clean,
            "label": label.strip()[:200] or ref_clean,
            "url": url.strip()[:500],
            "meta": meta or {},
        }

    def remove_link(
        self,
        epic_id: str,
        link_id: str,
        *,
        actor_email: str = "system",
        actor_role: str = "admin",
    ) -> dict[str, str] | None:
        """Detach a link from an Epic, record an audit entry, and return the removed link metadata."""
        with self._connect() as con:
            row = con.execute(
                "SELECT link_type, ref_id FROM epic_links WHERE epic_id = ? AND link_id = ?",
                (epic_id, link_id),
            ).fetchone()
            if row is None:
                return None
            ltype, ref_id = str(row["link_type"]), str(row["ref_id"])
            con.execute("DELETE FROM epic_links WHERE link_id = ?", (link_id,))
            self._append_audit(
                con,
                actor_email=actor_email,
                actor_role=actor_role,
                entity_type="epic_link",
                entity_id=epic_id,
                action="remove_link",
                summary=f"Removed {ltype} '{ref_id}' from Epic '{epic_id}'",
                payload={"link_id": link_id, "link_type": ltype, "ref_id": ref_id},
            )
        return {"link_id": link_id, "link_type": ltype, "ref_id": ref_id}

    def _row_to_epic(
        self,
        row: sqlite3.Row,
        deps: list[str],
        links: list[dict[str, Any]],
        scale: EffortScaleConfig,
    ) -> dict[str, Any]:
        tags = json.loads(str(row["tags_json"] or "[]"))
        epic_dict: dict[str, Any] = {
            "epic_id": str(row["epic_id"]),
            "title": str(row["title"]),
            "description": str(row["description"]),
            "work_category": str(row["work_category"]),
            "owner_office": str(row["owner_office"]),
            "requesting_unit": str(row["requesting_unit"]),
            "initiative_id": str(row["initiative_id"]),
            "academic_term": str(row["academic_term"]),
            "effort_scale_id": str(row["effort_scale_id"]),
            "effort_band": str(row["effort_band"]),
            "tags": tags if isinstance(tags, list) else [],
            "epic_fte": float(row["epic_fte"]),
            "coordination_tier": str(row["coordination_tier"]),
            "start_date": str(row["start_date"]),
            "target_end_date": str(row["target_end_date"]),
            "status": str(row["status"]),
            "sop_id": str(row["sop_id"]),
            "retention_class": str(row["retention_class"]),
            "statutory_manifest_sha256": str(row["statutory_manifest_sha256"]),
            "hours_logged": float(row["hours_logged"]),
            "created_by": str(row["created_by"]),
            "created_at_utc": str(row["created_at_utc"]),
            "updated_at_utc": str(row["updated_at_utc"]),
            "depends_on": deps,
            "links": links,
            "linked_ticket_ids": [lk["ref_id"] for lk in links if lk["link_type"] == "frappe_ticket"],
        }
        epic_dict["derived_schedule"] = compute_derived_schedule(epic_dict, scale)
        return epic_dict

    def get_epic(self, epic_id: str) -> dict[str, Any] | None:
        """Fetch a single Epic with dependencies, links, and derived schedule."""
        with self._connect() as con:
            row = con.execute("SELECT * FROM epics WHERE epic_id = ?", (epic_id,)).fetchone()
            if row is None:
                return None
            deps = [
                str(r["depends_on_epic_id"])
                for r in con.execute(
                    "SELECT depends_on_epic_id FROM epic_dependencies WHERE epic_id = ? ORDER BY depends_on_epic_id",
                    (epic_id,),
                ).fetchall()
            ]
            links = [
                {
                    "link_id": str(r["link_id"]),
                    "epic_id": str(r["epic_id"]),
                    "link_type": str(r["link_type"]),
                    "ref_id": str(r["ref_id"]),
                    "label": str(r["label"]),
                    "url": str(r["url"]),
                    "meta": json.loads(str(r["meta_json"] or "{}")),
                }
                for r in con.execute(
                    "SELECT * FROM epic_links WHERE epic_id = ? ORDER BY link_type, created_at_utc",
                    (epic_id,),
                ).fetchall()
            ]
        scale = self.get_effort_scale(str(row["effort_scale_id"] or "default"))
        return self._row_to_epic(row, deps, links, scale)

    def list_epics(self, *, owner_office: str = "") -> list[dict[str, Any]]:
        """List all Epics (optionally scoped to `owner_office`) ordered by start date."""
        with self._connect() as con:
            if owner_office and owner_office != "all":
                rows = con.execute(
                    "SELECT * FROM epics WHERE owner_office = ? OR owner_office = '' ORDER BY start_date, title",
                    (owner_office.strip().lower(),),
                ).fetchall()
            else:
                rows = con.execute("SELECT * FROM epics ORDER BY start_date, title").fetchall()
            dep_map: dict[str, list[str]] = defaultdict(list)
            for r in con.execute("SELECT epic_id, depends_on_epic_id FROM epic_dependencies ORDER BY depends_on_epic_id").fetchall():
                dep_map[str(r["epic_id"])].append(str(r["depends_on_epic_id"]))
            link_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for r in con.execute("SELECT * FROM epic_links ORDER BY link_type, created_at_utc").fetchall():
                link_map[str(r["epic_id"])].append(
                    {
                        "link_id": str(r["link_id"]),
                        "epic_id": str(r["epic_id"]),
                        "link_type": str(r["link_type"]),
                        "ref_id": str(r["ref_id"]),
                        "label": str(r["label"]),
                        "url": str(r["url"]),
                        "meta": json.loads(str(r["meta_json"] or "{}")),
                    }
                )
        scales_cache: dict[str, EffortScaleConfig] = {}
        out: list[dict[str, Any]] = []
        for row in rows:
            sid = str(row["effort_scale_id"] or "default")
            if sid not in scales_cache:
                scales_cache[sid] = self.get_effort_scale(sid)
            eid = str(row["epic_id"])
            out.append(self._row_to_epic(row, dep_map.get(eid, []), link_map.get(eid, []), scales_cache[sid]))
        return out

    def list_audit_events(self, *, entity_id: str = "", limit: int = 30) -> list[dict[str, Any]]:
        """Return recent hash-chained audit entries (optionally filtered to one Epic)."""
        with self._connect() as con:
            if entity_id:
                rows = con.execute(
                    "SELECT * FROM projects_audit_log WHERE entity_id = ? ORDER BY seq DESC LIMIT ?",
                    (entity_id, max(1, min(limit, 200))),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM projects_audit_log ORDER BY seq DESC LIMIT ?",
                    (max(1, min(limit, 200)),),
                ).fetchall()
        return [
            {
                "seq": int(r["seq"]),
                "timestamp_utc": str(r["timestamp_utc"]),
                "actor_email": str(r["actor_email"]),
                "actor_role": str(r["actor_role"]),
                "entity_type": str(r["entity_type"]),
                "entity_id": str(r["entity_id"]),
                "action": str(r["action"]),
                "summary": str(r["summary"]),
                "entry_sha256": str(r["entry_sha256"])[:16],
            }
            for r in rows
        ]

    def spawn_epic_from_sop(
        self,
        sop_id: str = "",
        *,
        cookbook_path: str = "",
        cookbook_title: str = "",
        cycle_label: str = "",
        academic_term: str = "",
        owner_office: str = "",
        start_date_s: str = "",
        target_end_date_s: str = "",
        actor_email: str = "system",
        actor_role: str = "ir_analyst_user",
        cookbook_public_url: str = "/cookbook",
    ) -> dict[str, Any]:
        """Instantiate an Epic from a `sop_specs.yaml` runbook or custom Cookbook checklist page."""
        spec: dict[str, Any] | None = None
        if sop_id.strip():
            catalog = {item["id"].upper(): item for item in load_sop_catalog()}
            spec = catalog.get(sop_id.strip().upper())
            if spec is None:
                raise ValueError(f"Unknown SOP spec {sop_id!r}; available: {', '.join(sorted(catalog))}.")
        elif cookbook_path.strip():
            rel = cookbook_path.strip().lstrip("/")
            stem = Path(rel).stem
            spec = {
                "id": "",
                "output_path": rel,
                "title": (cookbook_title or stem.replace("-", " ").replace("_", " ").title()).strip(),
                "brief": f"Recurring operational cycle launched from Cookbook SOP `{rel}`.",
                "owner": "Institutional Research",
                "frappe_queue": "ir-core-analytics",
                "priority": "Medium",
                "steps": [],
            }
        else:
            raise ValueError("Either sop_id or cookbook_path is required.")

        today = date.fromisoformat(start_date_s[:10]) if start_date_s else datetime.now(UTC).date()
        term_tag = (cycle_label or academic_term or f"AY{today.year}").strip()
        base_key = spec["id"] or Path(str(spec["output_path"])).stem
        slug = _slugify(f"{base_key}-{term_tag}")
        existing = self.get_epic(slug)
        if existing is not None:
            return {**existing, "already_exists": True}

        is_statutory = str(spec["id"]).upper().startswith("SOP-")
        work_cat: WorkCategory = "statutory_reporting" if is_statutory else "governance_sops"
        retention = "statutory_permanent" if is_statutory else "operational_standard"
        end_dt = (
            date.fromisoformat(target_end_date_s[:10])
            if target_end_date_s
            else _add_business_days(today, 20 if is_statutory else 30)
        )
        if end_dt < today:
            end_dt = _add_business_days(today, 10)
        title = f"{spec['title']} ({term_tag})" if term_tag else str(spec["title"])
        tags = ([spec["id"].lower()] if spec["id"] else []) + ["sop-cycle"] + (["statutory"] if is_statutory else [])

        epic = self.upsert_epic(
            {
                "epic_id": slug,
                "title": title[:160],
                "description": str(spec.get("brief") or ""),
                "work_category": work_cat,
                "owner_office": owner_office,
                "requesting_unit": str(spec.get("owner") or "Institutional Research"),
                "academic_term": (academic_term or term_tag)[:16],
                "effort_band": "M" if is_statutory else "L",
                "tags": tags,
                "epic_fte": 0.5,
                "coordination_tier": "cross_office" if is_statutory else "internal",
                "start_date": today.isoformat(),
                "target_end_date": end_dt.isoformat(),
                "status": "active",
                "sop_id": str(spec["id"]),
                "retention_class": retention,
            },
            actor_email=actor_email,
            actor_role=actor_role,
        )
        out_path = str(spec.get("output_path") or "").strip()
        if out_path:
            page_slug = out_path[:-3] if out_path.endswith(".md") else out_path
            self.add_link(
                slug,
                link_type="cookbook_page",
                ref_id=out_path,
                label=str(spec["title"]),
                url=f"{cookbook_public_url.rstrip('/')}/{page_slug}/",
                meta={"sop_id": spec["id"], "step_ids": [s["step_id"] for s in spec.get("steps", [])]},
                actor_email=actor_email,
                actor_role=actor_role,
            )
        out_epic = self.get_epic(slug) or epic
        return {**out_epic, "already_exists": False}

    def ensure_calendar_recurring_epic(
        self,
        *,
        cycle_code: str,
        term_code: str,
        window_open_date: str,
        sop_id: str = "SOP-01",
        actor_email: str = "dagster-sensor@eduoss.local",
    ) -> tuple[dict[str, Any], bool]:
        """Idempotently spawn a `T - 30d` Recurring Filing Epic tagged `statutory_permanent` (#301 / #302)."""
        slug = _slugify(f"{cycle_code}-{term_code}")
        existing = self.get_epic(slug)
        if existing is not None:
            return existing, False
        open_dt = date.fromisoformat(window_open_date[:10])
        start_dt = open_dt - timedelta(days=30)
        end_dt = open_dt + timedelta(days=14)
        catalog = {item["id"].upper(): item for item in load_sop_catalog()}
        spec = catalog.get(sop_id.upper())
        epic = self.upsert_epic(
            {
                "epic_id": slug,
                "title": f"{cycle_code.upper()} Filing Cycle ({term_code})",
                "description": f"Calendar-triggered T-30d statutory filing cycle opening {open_dt.isoformat()}.",
                "work_category": "statutory_reporting",
                "owner_office": "ir",
                "requesting_unit": "Institutional Research & Registrar",
                "academic_term": term_code[:16],
                "effort_band": "M",
                "tags": ["statutory", "recurring", sop_id.lower()],
                "epic_fte": 0.5,
                "coordination_tier": "cross_office",
                "start_date": start_dt.isoformat(),
                "target_end_date": end_dt.isoformat(),
                "status": "planned",
                "sop_id": sop_id.upper(),
                "retention_class": "statutory_permanent",
            },
            actor_email=actor_email,
            actor_role="system",
        )
        if spec and spec.get("output_path"):
            out_path = str(spec["output_path"])
            page_slug = out_path[:-3] if out_path.endswith(".md") else out_path
            self.add_link(
                slug,
                link_type="cookbook_page",
                ref_id=out_path,
                label=str(spec["title"]),
                url=f"/cookbook/{page_slug}/",
                meta={"sop_id": spec["id"], "retention_class": "statutory_permanent"},
                actor_email=actor_email,
                actor_role="system",
            )
        return self.get_epic(slug) or epic, True

    def seed_starter_epics(self, *, force: bool = False) -> list[str]:
        """Seed realistic Higher-Ed demo Epics linked to Frappe, Cookbook, Superset, and MLflow (skipped in prod)."""
        if is_production_env() and not force:
            return []
        if not force and self.list_epics():
            return []

        today = datetime.now(UTC).date()
        term_label = f"Fall {today.year}"
        seeded: list[str] = []

        # 1. Fall IPEDS & SLDS Statutory Cycle (linked to SOP-01 + Frappe ticket 0003 + Superset + Statutory Vault)
        e1 = self.upsert_epic(
            {
                "epic_id": "ep-fall-ipeds-slds",
                "title": f"{term_label} IPEDS & SLDS Statutory Cycle",
                "description": "10th-day census reconciliation, unsuppressed NCES EF/GR uploads, State SLDS pipe-delimited extract, and MinIO statutory vault archival.",
                "work_category": "statutory_reporting",
                "owner_office": "ir",
                "requesting_unit": "Provost & University Registrar",
                "academic_term": term_label,
                "effort_band": "M",
                "tags": ["ipeds", "slds", "statutory"],
                "epic_fte": 0.75,
                "coordination_tier": "cross_office",
                "start_date": (today - timedelta(days=12)).isoformat(),
                "target_end_date": (today + timedelta(days=26)).isoformat(),
                "status": "active",
                "sop_id": "SOP-01",
                "retention_class": "statutory_permanent",
            },
            actor_email="admin@eduoss.local",
            actor_role="admin",
        )
        seeded.append(e1["epic_id"])
        self.add_link(
            e1["epic_id"],
            link_type="cookbook_page",
            ref_id="runbooks/sop-01-ipeds-fall-enrollment.md",
            label="SOP-01: IPEDS Fall Enrollment Runbook",
            url="/cookbook/runbooks/sop-01-ipeds-fall-enrollment/",
            meta={"sop_id": "SOP-01"},
        )
        self.add_link(
            e1["epic_id"],
            link_type="frappe_ticket",
            ref_id="0003",
            label="[P2_Urgent] External Institutional Survey: IPEDS Fall Enrollment (EF) & CDS Sign-Off",
            url="/helpdesk/tickets/0003",
            meta={"priority": "High", "status": "QA"},
        )
        self.add_link(
            e1["epic_id"],
            link_type="frappe_ticket",
            ref_id="0002",
            label="Automated Quarantine Alert: CENSUS_CONTROL_RECONCILIATION_VARIANCE",
            url="/helpdesk/tickets/0002",
            meta={"priority": "High", "status": "In Progress"},
        )
        self.add_link(
            e1["epic_id"],
            link_type="superset",
            ref_id="eduoss-executive-command-center",
            label="Superset: Certified Enrollment & Census",
            url="/superset/superset/dashboard/eduoss-executive-command-center/",
        )
        self.add_link(
            e1["epic_id"],
            link_type="dagster",
            ref_id="phase6_statutory_and_sem_exports",
            label="Dagster: phase6_statutory_and_sem_exports",
            url="/dagster/assets/phase6_statutory_and_sem_exports",
        )

        # 2. Gateway DFW Early-Alert Rollout (strategic ML + Superset + OpenMetadata + MLflow)
        e2 = self.upsert_epic(
            {
                "epic_id": "ep-gateway-dfw-alert",
                "title": "Gateway DFW Early-Alert Rollout",
                "description": "Calibrate XGBoost gateway bottleneck model with TreeSHAP + Pell fairness audit and publish advising action brief for MATH-140 / CHEM-111.",
                "work_category": "strategic_project",
                "owner_office": "ir",
                "requesting_unit": "Provost Student Success",
                "academic_term": term_label,
                "effort_band": "L",
                "tags": ["dfw", "mlflow", "student-success"],
                "epic_fte": 0.5,
                "coordination_tier": "cross_office",
                "start_date": (today - timedelta(days=4)).isoformat(),
                "target_end_date": (today + timedelta(days=38)).isoformat(),
                "status": "active",
                "retention_class": "operational_standard",
            },
            actor_email="ir_analyst@eduoss.local",
            actor_role="ir_analyst_user",
        )
        seeded.append(e2["epic_id"])
        self.add_link(
            e2["epic_id"],
            link_type="frappe_ticket",
            ref_id="0010",
            label="[P2_Urgent] Gateway Calculus & Chemistry DFW Spike Investigation",
            url="/helpdesk/tickets/0010",
            meta={"priority": "High", "status": "In Progress"},
        )
        self.add_link(
            e2["epic_id"],
            link_type="mlflow",
            ref_id="gateway_dfw_risk_xgboost",
            label="MLflow: gateway_dfw_risk_xgboost",
            url="/mlflow/",
        )
        self.add_link(
            e2["epic_id"],
            link_type="openmetadata",
            ref_id="mart_course_bottlenecks",
            label="OpenMetadata: mart_course_bottlenecks",
            url="/governance/",
        )

        # 3. Engineering Academic Program Review (depends on Fall IPEDS census freeze!)
        e3 = self.upsert_epic(
            {
                "epic_id": "ep-eng-program-review",
                "title": "Engineering Academic Program Review",
                "description": "5-year ABET & College of Engineering enrollment, retention equity, and graduation-rate evidence packet using frozen Fall census.",
                "work_category": "accreditation_review",
                "owner_office": "ir",
                "requesting_unit": "College of Engineering",
                "academic_term": term_label,
                "effort_band": "S",
                "tags": ["program-review", "accreditation", "ad-hoc"],
                "epic_fte": 0.5,
                "coordination_tier": "internal",
                "start_date": (today + timedelta(days=18)).isoformat(),
                "target_end_date": (today + timedelta(days=46)).isoformat(),
                "status": "planned",
                "retention_class": "operational_standard",
            },
            actor_email="ir_analyst@eduoss.local",
            actor_role="ir_analyst_user",
            depends_on=["ep-fall-ipeds-slds"],
        )
        seeded.append(e3["epic_id"])
        self.add_link(
            e3["epic_id"],
            link_type="frappe_ticket",
            ref_id="0009",
            label="[P3_Standard] Enable Engineering Dean RLS Role in Superset BI",
            url="/helpdesk/tickets/0009",
            meta={"priority": "Medium", "status": "Closed"},
        )

        # 4. Slate CRM Source Onboarding (external vendor buffer + ONB-01 SOP)
        e4 = self.upsert_epic(
            {
                "epic_id": "ep-slate-crm-onboarding",
                "title": "Slate CRM Lakehouse Onboarding",
                "description": "Read-only Technolutions Slate CRM feed onboarding with HECVAT 4 security review, Bronze contract gate, and CDS funnel reconciliation.",
                "work_category": "integrations_onboarding",
                "owner_office": "ir",
                "requesting_unit": "Enrollment Management & CISO",
                "academic_term": f"Spring {today.year + 1}",
                "effort_band": "L",
                "tags": ["connector", "hecvat", "onboarding"],
                "epic_fte": 0.5,
                "coordination_tier": "external_vendor",
                "start_date": (today + timedelta(days=28)).isoformat(),
                "target_end_date": (today + timedelta(days=82)).isoformat(),
                "status": "planned",
                "sop_id": "ONB-01",
                "retention_class": "operational_standard",
            },
            actor_email="admin@eduoss.local",
            actor_role="admin",
        )
        seeded.append(e4["epic_id"])
        self.add_link(
            e4["epic_id"],
            link_type="frappe_ticket",
            ref_id="0013",
            label="[P4_Strategic] New Integration: Technolutions Slate CRM to Cloud Lakehouse Migration",
            url="/helpdesk/tickets/0013",
            meta={"priority": "Low", "status": "Open"},
        )
        return seeded


DEFAULT_EPIC_TAG = "ad-hoc"
BASE_VALID_TAGS: frozenset[str] = frozenset(
    {
        "ad-hoc",
        "statutory",
        "strategic",
        "governance",
        "data-quality",
        "recurring",
        "sop-cycle",
        "ipeds",
        "slds",
        "nsc",
        "cds",
        "ferpa",
        "hecvat",
        "accreditation",
        "program-review",
        "student-success",
        "enrollment",
        "financial-aid",
        "onboarding",
        "connector",
        "mlflow",
        "dfw",
    }
)
DEFAULT_ZOOM_LOOKBACK_DAYS: dict[str, int] = {"month": 7, "quarter": 14, "term": 14, "year": 30}
DEFAULT_ZOOM_FORWARD_DAYS: dict[str, int] = {"month": 30, "quarter": 90, "term": 105, "year": 335}


def _fiscal_quarter_bounds(today: date) -> tuple[date, date, str]:
    """Return exact Higher-Ed fiscal quarter bounds (`Q1: Jul-Sep`, `Q2: Oct-Dec`, `Q3: Jan-Mar`, `Q4: Apr-Jun`)."""
    fy_num = today.year + 1 if today.month >= 7 else today.year
    fy_q = ((today.month - 7 + 12) % 12) // 3 + 1
    q_start_months = {1: (today.year, 7), 2: (today.year, 10), 3: (today.year, 1), 4: (today.year, 4)}
    q_yr, q_mo = q_start_months[fy_q]
    q_start = date(q_yr, q_mo, 1)
    end_mo = q_mo + 3
    q_end = (date(q_yr + 1, 1, 1) if end_mo > 12 else date(q_yr, end_mo, 1)) - timedelta(days=1)
    return q_start, q_end, f"FY{str(fy_num)[-2:]}-Q{fy_q}"


def compute_calendar_zoom_windows(
    today: date,
    milestones: list[dict[str, Any]],
    *,
    lookback_days: dict[str, int] | None = None,
    forward_days: dict[str, int] | None = None,
) -> dict[str, dict[str, str]]:
    """Compute calendar-anchored `month`, `quarter`, `term`, and `year` windows with rolling lookback buffers."""
    lb = {**DEFAULT_ZOOM_LOOKBACK_DAYS, **(lookback_days or {})}
    fw = {**DEFAULT_ZOOM_FORWARD_DAYS, **(forward_days or {})}

    m_start = today - timedelta(days=lb["month"])
    m_next = (
        today.replace(year=today.year + 1, month=1, day=1)
        if today.month == 12
        else today.replace(month=today.month + 1, day=1)
    )
    m_end = max(m_next - timedelta(days=1), today + timedelta(days=fw["month"]))

    _, fq_end, fq_label = _fiscal_quarter_bounds(today)
    q_start = today - timedelta(days=lb["quarter"])
    q_end = max(fq_end, today + timedelta(days=fw["quarter"]))

    fy_start_yr = today.year if today.month >= 7 else today.year - 1
    fy_end = date(fy_start_yr + 1, 6, 30)
    y_start = today - timedelta(days=lb["year"])
    y_end = max(fy_end, today + timedelta(days=fw["year"]))

    term_dates: list[date] = []
    active_term_code = ""
    for ms in milestones:
        try:
            sd = date.fromisoformat(str(ms.get("start_date") or "")[:10])
        except ValueError:
            continue
        if sd >= today and str(ms.get("term_code") or "").strip():
            active_term_code = str(ms["term_code"]).strip()
            break
    if active_term_code:
        for ms in milestones:
            if str(ms.get("term_code") or "").strip() == active_term_code:
                for k in ("start_date", "end_date"):
                    try:
                        term_dates.append(date.fromisoformat(str(ms.get(k) or "")[:10]))
                    except ValueError:
                        pass
    t_start = today - timedelta(days=lb["term"])
    t_end = max(max(term_dates) if term_dates else today, today + timedelta(days=fw["term"]))

    return {
        "month": {"start": m_start.isoformat(), "end": m_end.isoformat(), "label": today.strftime("%B %Y")},
        "quarter": {"start": q_start.isoformat(), "end": q_end.isoformat(), "label": fq_label},
        "term": {"start": t_start.isoformat(), "end": t_end.isoformat(), "label": active_term_code or "Active Term"},
        "year": {"start": y_start.isoformat(), "end": y_end.isoformat(), "label": f"FY{str(fy_start_yr + 1)[-2:]}"},
    }


def compute_report_window_bounds(
    today: date,
    window_kind: ReportWindowKind,
    milestones: list[dict[str, Any]] | None = None,
) -> tuple[date, date, str]:
    """Resolve exact institutional reporting bounds (`Monthly`, `Quarterly`, `Term`, `Fiscal Year`) for Work Reports."""
    if window_kind == "monthly":
        m_start = today.replace(day=1)
        m_next = (
            today.replace(year=today.year + 1, month=1, day=1)
            if today.month == 12
            else today.replace(month=today.month + 1, day=1)
        )
        m_end = m_next - timedelta(days=1)
        return m_start, m_end, today.strftime("%B %Y")
    if window_kind == "quarterly":
        return _fiscal_quarter_bounds(today)
    if window_kind == "fiscal_year":
        fy_start_yr = today.year if today.month >= 7 else today.year - 1
        return date(fy_start_yr, 7, 1), date(fy_start_yr + 1, 6, 30), f"FY{str(fy_start_yr + 1)[-2:]}"
    cw = compute_calendar_zoom_windows(today, milestones or [])
    t_win = cw["term"]
    return date.fromisoformat(t_win["start"]), date.fromisoformat(t_win["end"]), t_win["label"]


def compute_derived_schedule(
    epic: dict[str, Any],
    scale: EffortScaleConfig,
    *,
    blackout_dates: set[str] | None = None,
) -> dict[str, Any]:
    """Compute `active_days = effort_days / epic_fte + coordination_buffer` and projected end date."""
    band_name = str(epic.get("effort_band") or "").strip()
    band_spec = next((b for b in scale.bands if b.band.lower() == band_name.lower()), None)
    effort_days = band_spec.normalized_days(scale.conversions) if (band_spec and scale.mode != "none") else 0.0
    fte = max(0.1, float(epic.get("epic_fte") or 0.5))
    active_days = round(effort_days / fte, 1) if effort_days > 0 else 0.0

    tier = str(epic.get("coordination_tier") or "internal")
    buf = scale.coordination_buffers
    if tier == "external_vendor":
        buffer_days = buf.external_vendor_days
    elif tier == "cross_office":
        buffer_days = buf.cross_office_days
    else:
        buffer_days = buf.internal_days

    total_business_days = int(math.ceil(active_days)) + int(buffer_days)
    projected_end = ""
    start_s = str(epic.get("start_date") or "").strip()
    if start_s and total_business_days > 0:
        try:
            projected_end = _add_business_days(date.fromisoformat(start_s[:10]), total_business_days).isoformat()
        except ValueError:
            projected_end = ""

    blackout_hits = 0
    if blackout_dates and start_s and str(epic.get("target_end_date") or ""):
        end_s = str(epic["target_end_date"])[:10]
        blackout_hits = sum(1 for d in blackout_dates if start_s[:10] <= d <= end_s)

    return {
        "band_label": band_spec.display_label() if band_spec else ("Unsized" if scale.mode != "none" else "Dates only"),
        "effort_days": round(effort_days, 2),
        "active_days": active_days,
        "buffer_days": buffer_days,
        "total_business_days": total_business_days,
        "projected_end_date": projected_end,
        "blackout_overlap_days": blackout_hits,
    }


def compute_epic_rollup(
    ticket_items: list[dict[str, Any]],
    checklist_items: list[dict[str, Any]],
    status: str,
) -> dict[str, int]:
    """Compute live `% complete` rollup across linked Frappe tickets and Cookbook SOP checkboxes."""
    t_total = len(ticket_items)
    t_done = sum(
        1 for t in ticket_items if str(t.get("status") or "").lower() in {"closed", "resolved", "qa", "archived"}
    )
    c_total = len(checklist_items)
    c_done = sum(1 for c in checklist_items if bool(c.get("checked")))
    total = t_total + c_total
    done = t_done + c_done
    if total > 0:
        pct = int(round((done / total) * 100))
    elif status == "completed":
        pct = 100
    elif status == "active":
        pct = 25
    else:
        pct = 0
    return {
        "completed": done,
        "total": total,
        "pct": max(0, min(100, pct)),
        "ticket_done": t_done,
        "ticket_total": t_total,
        "check_done": c_done,
        "check_total": c_total,
    }


def compute_work_report(
    *,
    epics: list[dict[str, Any]],
    scale: EffortScaleConfig,
    frappe_tickets: list[dict[str, Any]] | None = None,
    window_kind: ReportWindowKind = "academic_term",
    period_label: str = "",
    academic_term: str = "",
    owner_office: str = "all",
    kb_deflection_views: int = 0,
    small_bucket_threshold: int = 3,
    milestones: list[dict[str, Any]] | None = None,
    as_of_date: date | None = None,
) -> WorkReportSummary:
    """Compute zero-blame Office/Category/Tag executive Work Report scoped to the selected calendar window."""
    today_dt = as_of_date or datetime.now(UTC).date()
    w_start, w_end, default_period_lbl = compute_report_window_bounds(today_dt, window_kind, milestones)
    eff_period_label = (
        period_label.strip()
        if period_label.strip() and period_label.strip() not in {"Monthly", "Quarterly", "Academic Term", "Fiscal Year", "Current Term"}
        else f"{default_period_lbl} ({w_start.strftime('%b')} {w_start.day} - {w_end.strftime('%b')} {w_end.day}, {w_end.year})"
    )

    def _overlaps(start_s: str, end_s: str) -> bool:
        try:
            d0 = date.fromisoformat(start_s[:10]) if start_s else None
        except ValueError:
            d0 = None
        try:
            d1 = date.fromisoformat(end_s[:10]) if end_s else None
        except ValueError:
            d1 = None
        if d0 is None and d1 is None:
            return window_kind != "monthly"
        lo = d0 or d1
        hi = d1 or d0
        assert lo is not None and hi is not None
        return lo <= w_end and hi >= w_start

    scoped_epics = [
        ep
        for ep in epics
        if window_kind == "custom"
        or _overlaps(str(ep.get("start_date") or ""), str(ep.get("target_end_date") or ""))
    ]
    raw_tickets = frappe_tickets or []
    tickets = [
        t
        for t in raw_tickets
        if window_kind == "custom"
        or _overlaps(
            str(t.get("custom_start_date") or t.get("creation") or ""),
            str(t.get("custom_due_date") or t.get("modified") or t.get("creation") or ""),
        )
    ]
    cat_fte: dict[WorkCategory, float] = {}
    unit_counts: Counter[str] = Counter()
    completed_epics = 0

    valid_cats: dict[str, WorkCategory] = {k: k for k in WORK_CATEGORY_LABELS}
    for ep in scoped_epics:
        cat_key = valid_cats.get(str(ep.get("work_category") or "strategic_project"))
        if cat_key is not None:
            cat_fte[cat_key] = round(cat_fte.get(cat_key, 0.0) + float(ep.get("epic_fte") or 0.0), 2)
        unit = str(ep.get("requesting_unit") or "Unassigned").strip() or "Unassigned"
        unit_counts[unit] += 1
        if str(ep.get("status") or "") == "completed":
            completed_epics += 1

    # Explicit opt-in sizing accounting: never auto-assign bands to unsized tickets.
    sized = 0
    unsized = 0
    active_samples: list[float] = []
    hold_samples: list[float] = []
    first_resp_samples: list[float] = []
    by_type: Counter[str] = Counter()
    by_tag: Counter[str] = Counter()
    by_band: Counter[str] = Counter()
    band_active: dict[str, list[float]] = defaultdict(list)
    band_hold: dict[str, list[float]] = defaultdict(list)
    closed_count = 0
    sla_met = 0
    sla_total = 0

    for t in tickets:
        t_status = str(t.get("status") or "").lower()
        if t_status in {"closed", "resolved", "archived"}:
            closed_count += 1
        ttype = str(t.get("ticket_type") or "Ad-Hoc Data Request").strip() or "Ad-Hoc Data Request"
        by_type[ttype] += 1
        band = str(t.get("custom_effort_band") or t.get("effort_band") or "").strip()
        act_days = float(t.get("active_business_days") or 0.0)
        if act_days <= 0.0 and t.get("creation") and t.get("modified") and t_status in {"closed", "resolved", "qa", "archived"}:
            act_days = max(0.5, _business_days_between(str(t["creation"]), str(t["modified"])))
        hold_days = float(t.get("hold_business_days") or (1.5 if t_status == "on hold" else 0.0))
        if act_days > 0:
            active_samples.append(act_days)
        if hold_days > 0:
            hold_samples.append(hold_days)
        if t.get("first_response_hours") is not None:
            first_resp_samples.append(max(0.0, float(t["first_response_hours"])))
        if t.get("sla_met") is not None:
            sla_total += 1
            if bool(t["sla_met"]):
                sla_met += 1
        if band:
            sized += 1
            by_band[band] += 1
            if act_days > 0:
                band_active[band].append(act_days)
            if hold_days > 0:
                band_hold[band].append(hold_days)
        else:
            unsized += 1
        for tg in t.get("tags") or []:
            tg_s = str(tg).strip().lower()
            if tg_s:
                by_tag[tg_s] += 1

    # Also fold explicit Epic tags & sizes so calibration stays informative even when Frappe is offline.
    for ep in scoped_epics:
        for tg in ep.get("tags") or []:
            by_tag[str(tg).strip().lower()] += 1
        b = str(ep.get("effort_band") or "").strip()
        if b:
            by_band[b] += 1
            dur = _business_days_between(str(ep.get("start_date") or ""), str(ep.get("target_end_date") or ""))
            if dur > 0:
                band_active[b].append(dur)

    # Privacy-preserving bucket rollup for lean 2-FTE teams (`small_bucket_threshold`).
    def _mask_small_buckets(counts: Counter[str]) -> dict[str, int]:
        if small_bucket_threshold <= 0:
            return dict(counts)
        masked: dict[str, int] = {}
        other = 0
        for k, v in counts.items():
            if v < small_bucket_threshold:
                other += v
            else:
                masked[k] = v
        if other > 0:
            masked["Other (grouped)"] = other
        return masked

    calibrations: list[BandCalibrationStats] = []
    for band_spec in scale.bands:
        b_samples = band_active.get(band_spec.band, [])
        h_samples = band_hold.get(band_spec.band, [])
        calibrations.append(
            BandCalibrationStats(
                band=band_spec.band,
                unit=band_spec.unit,
                sized_item_count=by_band.get(band_spec.band, 0),
                target_min_days=round(scale.conversions.to_work_days(band_spec.min_value, band_spec.unit), 2),
                target_max_days=round(scale.conversions.to_work_days(band_spec.max_value, band_spec.unit), 2),
                observed_median_active_days=_percentile(b_samples, 0.5),
                observed_p85_active_days=_percentile(b_samples, 0.85),
                observed_median_hold_days=_percentile(h_samples, 0.5),
                tags=list(band_spec.tags),
            )
        )

    flow = FrappeFlowMetrics(
        tickets_opened=len(tickets),
        tickets_closed=closed_count,
        sized_ticket_count=sized,
        unsized_ticket_count=unsized,
        median_first_response_hours=_percentile(first_resp_samples, 0.5),
        median_active_business_days=_percentile(active_samples, 0.5),
        p85_active_business_days=_percentile(active_samples, 0.85),
        median_wait_on_hold_days=_percentile(hold_samples, 0.5),
        p85_wait_on_hold_days=_percentile(hold_samples, 0.85),
        sla_attainment_pct=round((sla_met / sla_total) * 100.0, 1) if sla_total > 0 else None,
        tickets_by_type=_mask_small_buckets(by_type),
        tickets_by_tag=_mask_small_buckets(by_tag),
        tickets_by_band=dict(by_band),
    )

    return WorkReportSummary(
        period_label=eff_period_label,
        window_kind=window_kind,
        academic_term=academic_term,
        owner_office=owner_office or "all",
        time_tracking_mode=scale.time_tracking_mode,
        small_bucket_threshold=small_bucket_threshold,
        fte_share_by_category=cat_fte,
        tickets_by_requesting_unit=_mask_small_buckets(unit_counts),
        frappe_flow=flow,
        band_calibration=calibrations,
        kb_deflection_views=max(0, kb_deflection_views),
        completed_epics=completed_epics,
    )
