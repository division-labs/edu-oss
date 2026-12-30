"""SQLite WAL and SHA-256 hash-chained store and scheduling/reporting engine for `/projects/`."""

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
    """Convert an arbitrary Epic or cycle title into a URL-safe slug identifier.

    Args:
        raw: Unformatted display title or cycle key.
        prefix: Leading token used when the input yields an empty or non-alphanumeric slug.

    Returns:
        Lowercase hyphen-delimited identifier capped at 52 characters.
    """
    # Normalize text to lowercase ASCII alphanumerics and collapse punctuation runs.
    cleaned = _SLUG_CLEAN_RE.sub("-", raw.strip().lower()).strip("-")[:52]
    if not cleaned:
        return f"{prefix}-{uuid.uuid4().hex[:8]}"
    # Prefix slugs that start with punctuation so identifiers stay predictable in URLs.
    if not cleaned[0].isalnum():
        cleaned = f"{prefix}-{cleaned}"
    return cleaned


def _percentile(values: list[float], pct: float) -> float:
    """Compute a linearly interpolated percentile for cycle-time and wait-time distributions.

    Args:
        values: Observed numeric durations in hours or business days.
        pct: Target quantile in the closed interval [0.0, 1.0].

    Returns:
        Interpolated percentile rounded to two decimal places, or 0.0 when empty.
    """
    if not values:
        return 0.0
    # Sort observations so rank-based quantiles are deterministic regardless of input order.
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    # Locate the bracketing indices for linear interpolation between adjacent ranks.
    idx = (len(ordered) - 1) * pct
    lo = math.floor(idx)
    hi = math.ceil(idx)
    # Return immediately when the quantile lands directly on an observed data point.
    if lo == hi:
        return round(ordered[lo], 2)
    # Blend neighboring values proportionally to the fractional rank offset.
    val = ordered[lo] + (ordered[hi] - ordered[lo]) * (idx - lo)
    return round(val, 2)


def _add_business_days(start: date, business_days: int) -> date:
    """Advance a calendar date forward by a count of Monday-through-Friday workdays.

    Args:
        start: Anchor calendar date from which scheduling begins.
        business_days: Number of non-weekend working days to add.

    Returns:
        Target calendar date after counting the requested weekdays.
    """
    cur = start
    remaining = max(0, business_days)
    # Step one calendar day at a time and decrement only on weekdays (Mon=0 through Fri=4).
    while remaining > 0:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            remaining -= 1
    # Return the final weekday landing date once all business days are consumed.
    return cur


def _business_days_between(start_s: str, end_s: str) -> float:
    """Count Monday-through-Friday workdays separating two ISO-formatted date strings.

    Args:
        start_s: Inclusive start date or ISO timestamp string.
        end_s: Exclusive end date or ISO timestamp string.

    Returns:
        Elapsed weekday count as a float, or 0.0 for missing, invalid, or inverted ranges.
    """
    if not start_s or not end_s:
        return 0.0
    # Parse only the leading YYYY-MM-DD portion so full UTC timestamps are accepted cleanly.
    try:
        d0 = date.fromisoformat(start_s[:10])
        d1 = date.fromisoformat(end_s[:10])
    except ValueError:
        return 0.0
    # Guard against reversed or zero-length intervals before iterating.
    if d1 <= d0:
        return 0.0
    total = 0
    cur = d0
    # Tally each weekday between the start and end dates to measure active working span.
    while cur < d1:
        if cur.weekday() < 5:
            total += 1
        cur += timedelta(days=1)
    # Return elapsed weekdays as float to align with fractional day calculations.
    return float(total)


def load_sop_catalog() -> list[dict[str, Any]]:
    """Load declarative SOP runbook definitions via `cookbook_builder.metadata.load_sop_specs()`.

    Returns:
        Sorted list of SOP runbook dictionaries containing metadata and ordered checklist steps.
    """
    # Add the ticketing package root on demand so cookbook metadata resolves without packaging.
    ticketing_dir = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
    if ticketing_dir not in sys.path:
        sys.path.insert(0, ticketing_dir)
    # Gracefully return an empty catalog if SOP specs are unavailable in a minimal install.
    try:
        from cookbook_builder.metadata import load_sop_specs

        catalog = load_sop_specs()
    except (OSError, ValueError, ImportError):
        return []
    # Normalize each SOP spec and its regulatory checklist steps into JSON-friendly dicts.
    out: list[dict[str, Any]] = []
    for spec in sorted(catalog.sops, key=lambda s: s.id):
        steps = [
            {
                # Capture step identifiers and regulatory track tags for Cookbook linkage.
                "step_id": str(st.step_id),
                "title": str(st.title),
                "section": str(st.section),
                "regulatory_track": str(st.regulatory_track),
                # Preserve referenced dbt or analytics model names for lineage display.
                "model_refs": [str(m) for m in st.model_refs],
            }
            for st in spec.steps
        ]
        # Build the top-level runbook summary consumed by `/projects/` spawning workflows.
        out.append(
            {
                "id": str(spec.id),
                "title": str(spec.title or spec.id),
                "brief": str(spec.brief),
                # Include Cookbook destination path and default Frappe routing queue.
                "output_path": str(spec.output_path),
                "owner": str(spec.owner),
                "frappe_queue": str(spec.frappe_queue or "ir-core-analytics"),
                "priority": str(spec.priority or "Medium"),
                # Attach cadence and expanded step details for UI preview cards.
                "cadence": str(spec.cadence),
                "step_count": len(steps),
                "steps": steps,
            }
        )
    return out


class ProjectsStore:
    """SQLite WAL persistence layer with hash-chained audit history for `/projects/`."""

    def __init__(self, db_path: Path | None = None) -> None:
        """Initialize the SQLite WAL project store and ensure schema tables exist.

        Args:
            db_path: Optional override path for the SQLite database file.
        """
        # Resolve the database path from explicit argument, environment override, or repo default.
        self.db_path = (db_path or Path(os.getenv("EDUOSS_PROJECTS_DB", str(DEFAULT_PROJECTS_DB_PATH)))).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        """Open a SQLite connection configured with WAL journaling and foreign-key enforcement.

        Returns:
            Configured SQLite connection returning dictionary-like `sqlite3.Row` records.
        """
        # Use a 15-second lock timeout so concurrent dashboard requests wait cleanly for writers.
        con = sqlite3.connect(str(self.db_path), timeout=15.0)
        con.row_factory = sqlite3.Row
        # Enable WAL mode for concurrent reads alongside writes and enforce cascade constraints.
        con.execute("PRAGMA journal_mode=WAL;")
        con.execute("PRAGMA foreign_keys=ON;")
        return con

    def _init_schema(self) -> None:
        """Create project planning, checklist, dependency, and audit tables if absent."""
        with self._connect() as con:
            # Execute idempotent DDL covering Epics, dependencies, links, scales, and audit log.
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
                # Seed the standard S/M/L effort bands so new campuses can size work immediately.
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
        """Append a SHA-256 hash-chained mutation record inside an active transaction.

        Args:
            con: Active SQLite connection participating in the write transaction.
            actor_email: Authenticated practitioner email performing the change.
            actor_role: RBAC role label associated with the actor.
            entity_type: Domain entity category such as `epic` or `effort_scale`.
            entity_id: Identifier of the affected entity.
            action: Verb describing the mutation event.
            summary: Human-readable audit description displayed in the activity feed.
            payload: Structured metadata snapshot captured for forensic replay.

        Returns:
            Hexadecimal SHA-256 digest of the newly appended audit record.
        """
        # Chain every new audit entry to the previous digest, starting from GENESIS.
        prev_row = con.execute("SELECT entry_sha256 FROM projects_audit_log ORDER BY seq DESC LIMIT 1").fetchone()
        prev_hash = str(prev_row["entry_sha256"]) if prev_row else "GENESIS"
        ts = _utc_now_iso()
        payload_s = json.dumps(payload, sort_keys=True, default=str)
        # Canonicalize all audited fields with sorted keys so verification reproduces exact hashes.
        canonical = json.dumps(
            {
                "timestamp_utc": ts,
                "actor_email": actor_email,
                "actor_role": actor_role,
                # Bind entity coordinates and mutation details into the hash preimage.
                "entity_type": entity_type,
                "entity_id": entity_id,
                "action": action,
                "summary": summary,
                # Include serialized payload and predecessor digest to detect history tampering.
                "payload_json": payload_s,
                "prev_sha256": prev_hash,
            },
            sort_keys=True,
        )
        # Compute the tamper-evident digest and persist the immutable log row.
        entry_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        con.execute(
            """
            INSERT INTO projects_audit_log
              (timestamp_utc, actor_email, actor_role, entity_type, entity_id, action, summary, payload_json, prev_sha256, entry_sha256)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            # Bind timestamp, actor, entity, payload, and chain links in column order.
            (ts, actor_email, actor_role, entity_type, entity_id, action, summary, payload_s, prev_hash, entry_hash),
        )
        return entry_hash

    def verify_audit_chain(self) -> tuple[bool, int]:
        """Verify integrity of the SHA-256 hash-chained `projects_audit_log`.

        Returns:
            Tuple of `(is_valid, entry_count)` indicating chain integrity and row count.
        """
        # Read audit entries in strict insertion order to walk the chain from GENESIS.
        with self._connect() as con:
            rows = con.execute("SELECT * FROM projects_audit_log ORDER BY seq ASC").fetchall()
        expected_prev = "GENESIS"
        for row in rows:
            # Fail immediately if a row points to an unexpected predecessor digest.
            if str(row["prev_sha256"]) != expected_prev:
                return False, len(rows)
            # Reconstruct the canonical JSON preimage to test against the stored hash.
            canonical = json.dumps(
                {
                    "timestamp_utc": str(row["timestamp_utc"]),
                    "actor_email": str(row["actor_email"]),
                    "actor_role": str(row["actor_role"]),
                    # Re-hash entity metadata and payload exactly as recorded at write time.
                    "entity_type": str(row["entity_type"]),
                    "entity_id": str(row["entity_id"]),
                    "action": str(row["action"]),
                    "summary": str(row["summary"]),
                    # Confirm continuity with the validated prior entry hash.
                    "payload_json": str(row["payload_json"]),
                    "prev_sha256": expected_prev,
                },
                sort_keys=True,
            )
            # Compare recomputed digest to stored digest and advance the chain pointer.
            computed = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            if computed != str(row["entry_sha256"]):
                return False, len(rows)
            expected_prev = computed
        # Reaching the end without mismatches verifies full tamper-evident chain integrity.
        return True, len(rows)

    def get_effort_scale(self, scale_id: str = "default") -> EffortScaleConfig:
        """Fetch an EffortScaleConfig by ID, falling back to `default`.

        Args:
            scale_id: Configured scale identifier assigned to an Epic or office.

        Returns:
            Validated `EffortScaleConfig` model for schedule and calibration math.
        """
        # Look up the requested scale first, falling back to the campus default if missing.
        with self._connect() as con:
            row = con.execute("SELECT config_json FROM effort_scales WHERE scale_id = ?", (scale_id,)).fetchone()
            if row is None and scale_id != "default":
                row = con.execute("SELECT config_json FROM effort_scales WHERE scale_id = 'default'").fetchone()
        # Return an in-memory default configuration if the scales table was manually cleared.
        if row is None:
            return EffortScaleConfig(scale_id="default")
        return EffortScaleConfig.model_validate_json(str(row["config_json"]))

    def list_effort_scales(self) -> list[dict[str, Any]]:
        """List all configured EffortScaleConfig definitions with formatted band labels.

        Returns:
            List of serialized scale dictionaries enriched with UI band labels and audit stamps.
        """
        # Query all persisted effort scales sorted deterministically by scale identifier.
        with self._connect() as con:
            rows = con.execute("SELECT config_json, updated_by, updated_at_utc FROM effort_scales ORDER BY scale_id").fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            # Hydrate each scale through Pydantic so computed display labels stay consistent.
            cfg = EffortScaleConfig.model_validate_json(str(row["config_json"]))
            dump = cfg.model_dump()
            dump["band_labels"] = {b.band: b.display_label() for b in cfg.bands}
            # Attach last-modified provenance for governance transparency in the UI.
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
        """Persist a validated EffortScaleConfig and record a hash-chained audit entry.

        Args:
            scale: Validated effort band, conversion, and coordination buffer configuration.
            actor_email: Authenticated administrator email saving the scale.
            actor_role: RBAC role label of the saving practitioner.

        Returns:
            Serialized scale dictionary including formatted band display labels.
        """
        now = _utc_now_iso()
        # Upsert the JSON configuration and write an audit event inside the same transaction.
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
                # Serialize the Pydantic model directly so schema validation always holds on read.
                (scale.scale_id, scale.model_dump_json(), actor_email, now),
            )
            # Log the effort scale mode and time-tracking setting in the tamper-evident chain.
            self._append_audit(
                con,
                # Attribute the scale configuration change to the authenticated admin.
                actor_email=actor_email,
                actor_role=actor_role,
                entity_type="effort_scale",
                # Record the updated scale ID, summary, and full configuration snapshot.
                entity_id=scale.scale_id,
                action="save_scale",
                summary=f"Saved effort scale '{scale.scale_id}' ({scale.mode}, {scale.time_tracking_mode})",
                payload=scale.model_dump(),
            )
        # Return the saved payload decorated with human-readable band labels for the client.
        dump = scale.model_dump()
        dump["band_labels"] = {b.band: b.display_label() for b in scale.bands}
        return dump

    def _would_create_cycle(self, con: sqlite3.Connection, epic_id: str, new_deps: list[str]) -> bool:
        """Detect whether assigning dependencies to an Epic introduces a directed graph cycle.

        Args:
            con: Active SQLite connection used to inspect existing dependency edges.
            epic_id: Identifier of the Epic whose outgoing dependencies are being updated.
            new_deps: Candidate predecessor Epic IDs to assign.

        Returns:
            True if `epic_id` is reachable from any proposed predecessor, otherwise False.
        """
        # Build an adjacency list reflecting all current edges plus the proposed replacement edges.
        adj: dict[str, list[str]] = defaultdict(list)
        for r in con.execute("SELECT epic_id, depends_on_epic_id FROM epic_dependencies").fetchall():
            if str(r["epic_id"]) != epic_id:
                adj[str(r["epic_id"])].append(str(r["depends_on_epic_id"]))
        # Traverse dependencies depth-first from the proposed predecessors to detect back-edges.
        adj[epic_id] = list(new_deps)
        visited: set[str] = set()
        stack = list(new_deps)
        # Walk each reachable predecessor node iteratively to avoid recursion depth limits.
        while stack:
            cur = stack.pop()
            # Reaching the source Epic confirms a circular dependency that breaks Gantt ordering.
            if cur == epic_id:
                return True
            if cur in visited:
                continue
            # Mark node visited and enqueue its own upstream predecessors.
            visited.add(cur)
            stack.extend(adj.get(cur, []))
        return False

    def get_valid_tag_vocabulary(self) -> list[str]:
        """Return sorted valid Epic tags derived from canonical defaults, `sop_specs.yaml`, and Effort Scales.

        Returns:
            Alphabetically sorted list of lowercase allowed Epic tag strings.
        """
        # Start with baseline higher-ed governance and analytics tags.
        vocab: set[str] = set(BASE_VALID_TAGS)
        for scale in self.list_effort_scales():
            for band in scale.get("bands") or []:
                # Merge custom institutional tags defined on any Effort Scale band.
                for t in band.get("tags") or []:
                    norm = str(t).strip().lower()
                    if norm:
                        vocab.add(norm)
        # Include lowercase SOP runbook identifiers so statutory cycles can tag their SOP directly.
        for sp in load_sop_catalog():
            sid = str(sp.get("id") or "").strip().lower()
            if sid:
                vocab.add(sid)
        # Return alphabetically sorted tags for predictable dropdown rendering.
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
        """Validate via `EpicSpec`, persist Epic and optional dependencies, and append audit trail.

        Args:
            payload: Raw Epic attribute dictionary submitted by UI or automation.
            actor_email: Authenticated practitioner email performing the save.
            actor_role: RBAC role label of the caller.
            depends_on: Optional replacement list of predecessor Epic IDs.
            expected_updated_at: Optional optimistic-concurrency timestamp guard.

        Returns:
            Hydrated Epic dictionary including dependencies, links, and derived schedule.
        """
        # Generate a deterministic URL slug when creating a new Epic without an explicit ID.
        raw = dict(payload)
        if not str(raw.get("epic_id") or "").strip():
            raw["epic_id"] = _slugify(str(raw.get("title") or "epic"))
        # Normalize tags to lowercase and fall back to the default ad-hoc tag when empty.
        raw_tags = raw.get("tags")
        norm_tags = [str(t).strip().lower() for t in (raw_tags or []) if str(t).strip()] if isinstance(raw_tags, list) else []
        if not norm_tags:
            norm_tags = [DEFAULT_EPIC_TAG]
        # Reject unrecognized tags so reporting buckets remain controlled by campus scales and SOPs.
        valid_vocab = set(self.get_valid_tag_vocabulary())
        unknown = [t for t in norm_tags if t not in valid_vocab]
        # Surface actionable guidance so campuses add custom tags via Effort Scales.
        if unknown:
            raise ValueError(
                f"Unknown tag(s): {', '.join(unknown)}. Use a valid tag or add custom tags in Effort Scales."
            )

        # Validate core Epic fields through the shared Pydantic API contract before writing SQL.
        spec = EpicSpec.model_validate(
            {
                "epic_id": raw["epic_id"],
                "title": raw.get("title", ""),
                "work_category": raw.get("work_category", "strategic_project"),
                # Capture institutional ownership, requesting campus unit, and academic term.
                "owner_office": raw.get("owner_office", ""),
                "requesting_unit": raw.get("requesting_unit", ""),
                "initiative_id": raw.get("initiative_id", ""),
                "academic_term": raw.get("academic_term", ""),
                # Bind effort sizing scale, band, controlled tags, and FTE allocation.
                "effort_scale_id": raw.get("effort_scale_id", "default"),
                "effort_band": raw.get("effort_band", ""),
                "tags": norm_tags,
                "epic_fte": raw.get("epic_fte", 0.5),
                # Record planned schedule dates, workflow status, and statutory provenance.
                "start_date": raw.get("start_date", ""),
                "target_end_date": raw.get("target_end_date", ""),
                "status": raw.get("status", "planned"),
                "sop_id": raw.get("sop_id", ""),
                # Retain statutory manifest hash and linked Frappe ticket identifiers.
                "statutory_manifest_sha256": raw.get("statutory_manifest_sha256", ""),
                "linked_ticket_ids": raw.get("linked_ticket_ids", []),
            }
        )
        # Enforce chronological ordering and validate the coordination buffer tier.
        if spec.start_date and spec.target_end_date and spec.target_end_date < spec.start_date:
            raise ValueError("target_end_date cannot precede start_date.")
        # Normalize coordination_tier against the controlled internal/cross-office/vendor enum.
        coord_tier = str(raw.get("coordination_tier") or "internal").strip().lower()
        if coord_tier not in _VALID_COORD_TIERS:
            raise ValueError(f"Invalid coordination_tier {coord_tier!r}.")
        # Sanitize free-text fields, retention class, and non-negative logged hours.
        description = str(raw.get("description") or "").strip()[:2000]
        retention_class = str(raw.get("retention_class") or "operational_standard").strip()[:64]
        hours_logged = max(0.0, float(raw.get("hours_logged") or 0.0))
        # Capture one consistent UTC timestamp across the Epic row and its audit log entry.
        now = _utc_now_iso()

        with self._connect() as con:
            # Check existing row metadata for optimistic locking and statutory retention preservation.
            existing = con.execute(
                "SELECT created_by, created_at_utc, updated_at_utc, retention_class FROM epics WHERE epic_id = ?",
                (spec.epic_id,),
            ).fetchone()
            # Reject stale edits when another practitioner saved the Epic more recently.
            if existing and expected_updated_at and str(existing["updated_at_utc"]) != expected_updated_at:
                raise RuntimeError("Epic was modified by another user; refresh and retry.")
            # Preserve original creator timestamps and prevent downgrading statutory_permanent epics.
            action = "update_epic" if existing else "create_epic"
            created_by = str(existing["created_by"]) if existing else actor_email
            created_at = str(existing["created_at_utc"]) if existing else now
            # Lock statutory_permanent retention so regulatory filings cannot become deletable.
            if existing and str(existing["retention_class"]) == "statutory_permanent":
                retention_class = "statutory_permanent"

            # Upsert the Epic record atomically with all validated metadata columns.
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
                    # Bind identity and descriptive narrative fields.
                    spec.epic_id,
                    spec.title,
                    description,
                    spec.work_category,
                    # Bind office ownership, requesting campus unit, initiative, and term.
                    spec.owner_office,
                    spec.requesting_unit,
                    spec.initiative_id,
                    spec.academic_term,
                    # Bind sizing scale, effort band, serialized tag list, and FTE share.
                    spec.effort_scale_id,
                    spec.effort_band,
                    json.dumps(spec.tags),
                    spec.epic_fte,
                    # Bind coordination tier, schedule window, and current lifecycle status.
                    coord_tier,
                    spec.start_date,
                    spec.target_end_date,
                    spec.status,
                    # Bind statutory SOP provenance, retention tier, and logged effort hours.
                    spec.sop_id,
                    retention_class,
                    spec.statutory_manifest_sha256,
                    hours_logged,
                    # Bind audit creator metadata and UTC mutation timestamps.
                    created_by,
                    created_at,
                    now,
                ),
            )
            # Replace Epic predecessor edges only when callers pass an explicit depends_on list.
            if depends_on is not None:
                clean_deps = [d.strip().lower() for d in depends_on if d and d.strip().lower() != spec.epic_id]
                # Keep only dependencies pointing to existing epics and block cycles.
                valid_deps = [
                    d
                    for d in dict.fromkeys(clean_deps)
                    if con.execute("SELECT 1 FROM epics WHERE epic_id = ?", (d,)).fetchone() is not None
                ]
                # Abort before modifying edges if the updated dependency graph contains a cycle.
                if self._would_create_cycle(con, spec.epic_id, valid_deps):
                    raise ValueError("Dependency would create a cycle between Epics.")
                con.execute("DELETE FROM epic_dependencies WHERE epic_id = ?", (spec.epic_id,))
                # Reinsert validated predecessor edges in deduplicated order.
                for dep_id in valid_deps:
                    con.execute(
                        "INSERT OR IGNORE INTO epic_dependencies (epic_id, depends_on_epic_id) VALUES (?, ?)",
                        (spec.epic_id, dep_id),
                    )
            # Append a hash-chained audit record capturing the schedule and status snapshot.
            self._append_audit(
                con,
                # Attribute the Epic mutation to the authenticated practitioner and role.
                actor_email=actor_email,
                actor_role=actor_role,
                entity_type="epic",
                # Record Epic identifier, create/update verb, and concise activity summary.
                entity_id=spec.epic_id,
                action=action,
                summary=f"{'Updated' if existing else 'Created'} Epic '{spec.title}' ({spec.status})",
                payload={
                    # Store key timeline and sizing attributes for audit history inspection.
                    "title": spec.title,
                    "status": spec.status,
                    "start_date": spec.start_date,
                    "target_end_date": spec.target_end_date,
                    # Include effort band to track scope re-estimation over time.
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
        """Update an Epic's timeline dates cleanly for Gantt drag-reschedule and edge-resize.

        Args:
            epic_id: Identifier of the Epic being rescheduled.
            start_date: New ISO-8601 start date (`YYYY-MM-DD`).
            target_end_date: New ISO-8601 target completion date (`YYYY-MM-DD`).
            actor_email: Authenticated practitioner email performing the reschedule.
            actor_role: RBAC role label of the caller.

        Returns:
            Updated Epic dictionary with recalculated derived schedule fields.
        """
        # Parse and verify that the rescheduled window does not end before it begins.
        d0 = date.fromisoformat(start_date.strip())
        d1 = date.fromisoformat(target_end_date.strip())
        if d1 < d0:
            raise ValueError("target_end_date cannot precede start_date.")
        # Update only date bounds and timestamp so concurrent metadata edits stay untouched.
        now = _utc_now_iso()
        with self._connect() as con:
            # Verify the Epic exists and retrieve its title for the reschedule audit summary.
            row = con.execute("SELECT title FROM epics WHERE epic_id = ?", (epic_id,)).fetchone()
            if row is None:
                raise KeyError(f"Epic {epic_id!r} not found.")
            # Persist normalized ISO dates and update the optimistic-concurrency timestamp.
            con.execute(
                "UPDATE epics SET start_date = ?, target_end_date = ?, updated_at_utc = ? WHERE epic_id = ?",
                (d0.isoformat(), d1.isoformat(), now, epic_id),
            )
            # Record the timeline adjustment in the hash-chained audit history.
            self._append_audit(
                con,
                # Attribute the Gantt drag action to the signed-in practitioner.
                actor_email=actor_email,
                actor_role=actor_role,
                entity_type="epic",
                entity_id=epic_id,
                # Capture the updated date range for timeline change auditing.
                action="reschedule_epic",
                summary=f"Rescheduled '{row['title']}' to {d0.isoformat()} -> {d1.isoformat()}",
                payload={"start_date": d0.isoformat(), "target_end_date": d1.isoformat()},
            )
        return self.get_epic(epic_id) or {}

    def delete_epic(self, epic_id: str, *, actor_email: str = "system", actor_role: str = "admin") -> tuple[bool, list[str]]:
        """Delete a non-statutory Epic while blocking `statutory_permanent` hard-deletes.

        Args:
            epic_id: Identifier of the Epic to remove.
            actor_email: Authenticated practitioner email requesting deletion.
            actor_role: RBAC role label of the caller.

        Returns:
            Tuple of `(deleted, detached_ticket_ids)` listing any unlinked Frappe tickets.
        """
        with self._connect() as con:
            # Fetch retention classification before deleting to protect statutory compliance records.
            row = con.execute(
                "SELECT title, retention_class FROM epics WHERE epic_id = ?",
                (epic_id,),
            ).fetchone()
            # Return cleanly with no detached tickets when the target Epic does not exist.
            if row is None:
                return False, []
            # Block hard deletion of permanent IPEDS/SLDS records so audit lineage stays intact.
            if str(row["retention_class"]) == "statutory_permanent":
                raise PermissionError(
                    "Statutory permanent Epics cannot be hard-deleted; set status to 'archived' to preserve audit lineage."
                )
            # Collect linked Frappe ticket IDs before cascade deletion removes epic_links rows.
            linked_tids = [
                str(r["ref_id"])
                # Query only Frappe ticket references so callers can clear remote custom fields.
                for r in con.execute(
                    "SELECT ref_id FROM epic_links WHERE epic_id = ? AND link_type = 'frappe_ticket'",
                    (epic_id,),
                ).fetchall()
            ]
            # Remove the Epic row so SQLite foreign keys cascade linked edges and checklist state.
            con.execute("DELETE FROM epics WHERE epic_id = ?", (epic_id,))
            # Append a deletion record to the tamper-evident audit chain.
            self._append_audit(
                con,
                actor_email=actor_email,
                actor_role=actor_role,
                # Record the deleted Epic ID and detached ticket list in the audit chain.
                entity_type="epic",
                entity_id=epic_id,
                action="delete_epic",
                summary=f"Deleted Epic '{row['title']}'",
                # Preserve detached ticket references for downstream Frappe reconciliation.
                payload={"epic_id": epic_id, "detached_tickets": linked_tids},
            )
        return True, linked_tids

    def get_checklist_overrides(self, epic_id: str, page_path: str) -> dict[int, bool]:
        """Return per-Epic SOP checklist completion overrides.

        Keeps shared Cookbook Markdown templates clean across recurring institutional cycles.

        Args:
            epic_id: Identifier of the Epic owning the checklist state.
            page_path: Relative Cookbook Markdown path for the SOP checklist.

        Returns:
            Mapping from zero-based checklist item index to completion boolean.
        """
        # Read per-cycle checkbox overrides stored outside the shared Markdown SOP template.
        with self._connect() as con:
            # Scope lookup strictly by Epic ID and Cookbook page path.
            rows = con.execute(
                "SELECT item_index, checked FROM epic_checklist_state WHERE epic_id = ? AND page_path = ?",
                (epic_id, page_path),
            ).fetchall()
        # Convert integer SQLite booleans into Python bool values keyed by item index.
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
        """Persist per-Epic checklist item state in SQLite WAL and append to audit chain.

        Args:
            epic_id: Identifier of the Epic whose checklist step changed.
            page_path: Relative Cookbook Markdown path for the SOP page.
            item_index: Zero-based checkbox position within the SOP page.
            checked: Desired completion flag for the step.
            item_text: Optional step description snippet included in the audit summary.
            actor_email: Authenticated practitioner email toggling the step.
            actor_role: RBAC role label of the caller.
        """
        now = _utc_now_iso()
        with self._connect() as con:
            # Verify the parent Epic exists before writing checklist state.
            if con.execute("SELECT 1 FROM epics WHERE epic_id = ?", (epic_id,)).fetchone() is None:
                raise KeyError(f"Epic {epic_id!r} not found.")
            # Upsert the individual checkbox override without mutating static Cookbook docs.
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
            # Touch the parent Epic timestamp so UI polling detects checklist progress updates.
            con.execute("UPDATE epics SET updated_at_utc = ? WHERE epic_id = ?", (now, epic_id))
            # Append a checklist toggle entry to the hash-chained audit trail.
            self._append_audit(
                con,
                actor_email=actor_email,
                actor_role=actor_role,
                # Log which SOP step was toggled for statutory sign-off traceability.
                entity_type="epic_checklist",
                entity_id=epic_id,
                action="checklist_toggle",
                summary=f"{'Checked' if checked else 'Unchecked'} SOP step #{item_index + 1} ({item_text[:64]})",
                # Record exact page path, index, and state for compliance audit replay.
                payload={"page_path": page_path, "item_index": item_index, "checked": checked},
            )

    def export_snapshot(self) -> dict[str, Any]:
        """Emit lossless portable JSON snapshot of all Epics, scales, checklist state, and audit status.

        Returns:
            Versioned dictionary suitable for archival backup or campus migration exports.
        """
        # Verify the hash chain first so exported archives carry an integrity attestation.
        ok_chain, audit_count = self.verify_audit_chain()
        with self._connect() as con:
            checks = [
                {
                    # Serialize per-Epic checklist rows in deterministic primary-key order.
                    "epic_id": str(r["epic_id"]),
                    "page_path": str(r["page_path"]),
                    "item_index": int(r["item_index"]),
                    "checked": bool(r["checked"]),
                    # Preserve practitioner attribution for each completed SOP step.
                    "updated_by": str(r["updated_by"]),
                    "updated_at_utc": str(r["updated_at_utc"]),
                }
                for r in con.execute("SELECT * FROM epic_checklist_state ORDER BY epic_id, page_path, item_index").fetchall()
            ]
        # Assemble the complete portable bundle across scales, Epics, and checklist records.
        return {
            # Stamp export schema version, UTC timestamp, and hash-chain verification results.
            "schema_version": "1.0",
            "exported_at_utc": _utc_now_iso(),
            "audit_chain_valid": ok_chain,
            "audit_entry_count": audit_count,
            # Include hydrated scales, Epics, and checklist overrides for zero-loss backup.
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
        """Attach a Frappe ticket, Cookbook SOP page, or platform artifact link to an Epic.

        Args:
            epic_id: Identifier of the target Epic receiving the link.
            link_type: Controlled link category such as `frappe_ticket` or `superset`.
            ref_id: External artifact identifier or Cookbook relative path.
            label: Human-readable link title displayed in Epic detail drawers.
            url: Platform-relative or external URL pointing to the artifact.
            meta: Optional metadata dictionary (priority, SOP step IDs, status).
            actor_email: Authenticated practitioner email attaching the link.
            actor_role: RBAC role label of the caller.

        Returns:
            Dictionary describing the created or updated Epic link record.
        """
        # Validate link category and required external reference ID before opening SQLite.
        if link_type not in _VALID_LINK_TYPES:
            raise ValueError(f"Unsupported link_type {link_type!r}.")
        # Trim and cap ref_id length to prevent oversized keys in the unique link index.
        ref_clean = ref_id.strip()[:200]
        if not ref_clean:
            raise ValueError("ref_id is required.")
        # Prepare a fresh link identifier and canonical JSON metadata blob.
        now = _utc_now_iso()
        link_id = f"lnk-{uuid.uuid4().hex[:10]}"
        meta_s = json.dumps(meta or {}, sort_keys=True, default=str)
        with self._connect() as con:
            # Confirm the target Epic exists before inserting or updating its link table.
            if con.execute("SELECT 1 FROM epics WHERE epic_id = ?", (epic_id,)).fetchone() is None:
                raise KeyError(f"Epic {epic_id!r} not found.")
            # Check for an existing link matching the unique (epic_id, link_type, ref_id) key.
            existing = con.execute(
                "SELECT link_id FROM epic_links WHERE epic_id = ? AND link_type = ? AND ref_id = ?",
                (epic_id, link_type, ref_clean),
            ).fetchone()
            # Upsert cleanly by reusing the existing link_id when the same artifact is re-attached.
            if existing:
                link_id = str(existing["link_id"])
                # Refresh display label, destination URL, and metadata for the existing link.
                con.execute(
                    "UPDATE epic_links SET label = ?, url = ?, meta_json = ? WHERE link_id = ?",
                    (label.strip()[:200] or ref_clean, url.strip()[:500], meta_s, link_id),
                )
            else:
                # Insert a brand-new cross-platform artifact link row.
                con.execute(
                    """
                    INSERT INTO epic_links (link_id, epic_id, link_type, ref_id, label, url, meta_json, created_at_utc)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (link_id, epic_id, link_type, ref_clean, label.strip()[:200] or ref_clean, url.strip()[:500], meta_s, now),
                )
            # Record artifact linkage in the hash-chained audit trail.
            self._append_audit(
                con,
                actor_email=actor_email,
                actor_role=actor_role,
                # Capture linked platform type and artifact reference for lineage review.
                entity_type="epic_link",
                entity_id=epic_id,
                action="attach_link",
                summary=f"Linked {link_type} '{ref_clean}' to Epic '{epic_id}'",
                # Store link metadata snapshot inside the audit payload.
                payload={"link_type": link_type, "ref_id": ref_clean, "label": label},
            )
        # Return normalized link attributes to immediately update the UI card.
        return {
            # Expose link primary key and artifact coordinates back to callers.
            "link_id": link_id,
            "epic_id": epic_id,
            "link_type": link_type,
            "ref_id": ref_clean,
            # Fall back to ref_clean when callers omit a custom display label.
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
        """Detach a link from an Epic, record an audit entry, and return the removed link metadata.

        Args:
            epic_id: Identifier of the Epic owning the link.
            link_id: Unique primary key of the link row to remove.
            actor_email: Authenticated practitioner email removing the link.
            actor_role: RBAC role label of the caller.

        Returns:
            Dictionary of removed link attributes, or None when no matching link existed.
        """
        with self._connect() as con:
            # Verify the link belongs to the specified Epic before deleting it.
            row = con.execute(
                "SELECT link_type, ref_id FROM epic_links WHERE epic_id = ? AND link_id = ?",
                (epic_id, link_id),
            ).fetchone()
            # Return None cleanly when the link was already removed or belongs to another Epic.
            if row is None:
                return None
            # Delete the link row and log its removal in the hash-chained audit history.
            ltype, ref_id = str(row["link_type"]), str(row["ref_id"])
            con.execute("DELETE FROM epic_links WHERE link_id = ?", (link_id,))
            self._append_audit(
                con,
                # Attribute the unlink event to the authenticated practitioner.
                actor_email=actor_email,
                actor_role=actor_role,
                entity_type="epic_link",
                entity_id=epic_id,
                # Record detached artifact coordinates for downstream sync (such as Frappe).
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
        """Hydrate a SQLite `epics` row with dependencies, links, and derived schedule metrics.

        Args:
            row: Raw `sqlite3.Row` fetched from the `epics` table.
            deps: Ordered list of predecessor Epic IDs.
            links: Attached platform artifact and ticket link dictionaries.
            scale: Resolved `EffortScaleConfig` used to compute active and buffer days.

        Returns:
            Complete Epic payload dictionary ready for API responses and Work Reports.
        """
        # Parse stored JSON tag arrays safely and assemble core Epic metadata.
        tags = json.loads(str(row["tags_json"] or "[]"))
        epic_dict: dict[str, Any] = {
            # Populate primary slug identifier, display title, and narrative description.
            "epic_id": str(row["epic_id"]),
            "title": str(row["title"]),
            "description": str(row["description"]),
            # Include work category, institutional office, requester, and academic term.
            "work_category": str(row["work_category"]),
            "owner_office": str(row["owner_office"]),
            "requesting_unit": str(row["requesting_unit"]),
            "initiative_id": str(row["initiative_id"]),
            # Include effort scale assignment, selected band, and normalized tag list.
            "academic_term": str(row["academic_term"]),
            "effort_scale_id": str(row["effort_scale_id"]),
            "effort_band": str(row["effort_band"]),
            "tags": tags if isinstance(tags, list) else [],
            # Include FTE share, coordination buffer tier, and planned schedule dates.
            "epic_fte": float(row["epic_fte"]),
            "coordination_tier": str(row["coordination_tier"]),
            "start_date": str(row["start_date"]),
            "target_end_date": str(row["target_end_date"]),
            # Include lifecycle status, statutory SOP linkage, and retention provenance.
            "status": str(row["status"]),
            "sop_id": str(row["sop_id"]),
            "retention_class": str(row["retention_class"]),
            "statutory_manifest_sha256": str(row["statutory_manifest_sha256"]),
            # Include logged hours and creator/update audit timestamps.
            "hours_logged": float(row["hours_logged"]),
            "created_by": str(row["created_by"]),
            "created_at_utc": str(row["created_at_utc"]),
            "updated_at_utc": str(row["updated_at_utc"]),
            # Expose dependency edges, full link objects, and convenience Frappe ticket IDs.
            "depends_on": deps,
            "links": links,
            "linked_ticket_ids": [lk["ref_id"] for lk in links if lk["link_type"] == "frappe_ticket"],
        }
        # Attach derived schedule projections based on the Epic's assigned effort scale.
        epic_dict["derived_schedule"] = compute_derived_schedule(epic_dict, scale)
        return epic_dict

    def get_epic(self, epic_id: str) -> dict[str, Any] | None:
        """Fetch a single Epic with dependencies, links, and derived schedule.

        Args:
            epic_id: Primary slug identifier of the requested Epic.

        Returns:
            Hydrated Epic dictionary, or None when no matching Epic exists.
        """
        with self._connect() as con:
            # Look up the base Epic record and return early when absent.
            row = con.execute("SELECT * FROM epics WHERE epic_id = ?", (epic_id,)).fetchone()
            if row is None:
                return None
            # Load predecessor Epic IDs sorted alphabetically for stable Gantt rendering.
            deps = [
                str(r["depends_on_epic_id"])
                # Fetch only outgoing dependency edges belonging to this Epic.
                for r in con.execute(
                    "SELECT depends_on_epic_id FROM epic_dependencies WHERE epic_id = ? ORDER BY depends_on_epic_id",
                    (epic_id,),
                ).fetchall()
            ]
            # Load all attached tickets, SOP pages, and analytics platform links.
            links = [
                {
                    "link_id": str(r["link_id"]),
                    "epic_id": str(r["epic_id"]),
                    "link_type": str(r["link_type"]),
                    # Preserve external reference coordinates and display metadata.
                    "ref_id": str(r["ref_id"]),
                    "label": str(r["label"]),
                    "url": str(r["url"]),
                    "meta": json.loads(str(r["meta_json"] or "{}")),
                }
                # Order links by platform category and creation timestamp for consistent drawers.
                for r in con.execute(
                    "SELECT * FROM epic_links WHERE epic_id = ? ORDER BY link_type, created_at_utc",
                    (epic_id,),
                ).fetchall()
            ]
        # Resolve the Epic's assigned effort scale before computing derived schedule metrics.
        scale = self.get_effort_scale(str(row["effort_scale_id"] or "default"))
        return self._row_to_epic(row, deps, links, scale)

    def list_epics(self, *, owner_office: str = "") -> list[dict[str, Any]]:
        """List all Epics optionally scoped to `owner_office` and ordered by start date.

        Args:
            owner_office: Optional institutional office filter (`all` or empty returns all offices).

        Returns:
            List of hydrated Epic dictionaries including links, dependencies, and schedule math.
        """
        with self._connect() as con:
            # Filter by owner_office while still including campus-wide Epics with blank ownership.
            if owner_office and owner_office != "all":
                # Scope query to the requested office plus shared institutional Epics.
                rows = con.execute(
                    "SELECT * FROM epics WHERE owner_office = ? OR owner_office = '' ORDER BY start_date, title",
                    (owner_office.strip().lower(),),
                ).fetchall()
            else:
                # Return all institutional Epics ordered chronologically when viewing all offices.
                rows = con.execute("SELECT * FROM epics ORDER BY start_date, title").fetchall()
            # Preload dependency edges in one query to avoid N+1 SQLite reads.
            dep_map: dict[str, list[str]] = defaultdict(list)
            for r in con.execute("SELECT epic_id, depends_on_epic_id FROM epic_dependencies ORDER BY depends_on_epic_id").fetchall():
                dep_map[str(r["epic_id"])].append(str(r["depends_on_epic_id"]))
            # Preload all artifact and ticket links grouped by parent Epic ID.
            link_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for r in con.execute("SELECT * FROM epic_links ORDER BY link_type, created_at_utc").fetchall():
                link_map[str(r["epic_id"])].append(
                    {
                        # Hydrate each link record alongside its parsed JSON metadata blob.
                        "link_id": str(r["link_id"]),
                        "epic_id": str(r["epic_id"]),
                        "link_type": str(r["link_type"]),
                        "ref_id": str(r["ref_id"]),
                        # Preserve human-readable label, platform URL, and extra attributes.
                        "label": str(r["label"]),
                        "url": str(r["url"]),
                        "meta": json.loads(str(r["meta_json"] or "{}")),
                    }
                )
        # Cache EffortScaleConfig instances per scale_id while hydrating each Epic row.
        scales_cache: dict[str, EffortScaleConfig] = {}
        out: list[dict[str, Any]] = []
        for row in rows:
            sid = str(row["effort_scale_id"] or "default")
            # Fetch each distinct effort scale once per list call.
            if sid not in scales_cache:
                scales_cache[sid] = self.get_effort_scale(sid)
            # Combine preloaded dependencies, links, and scale into the hydrated Epic dict.
            eid = str(row["epic_id"])
            out.append(self._row_to_epic(row, dep_map.get(eid, []), link_map.get(eid, []), scales_cache[sid]))
        return out

    def list_audit_events(self, *, entity_id: str = "", limit: int = 30) -> list[dict[str, Any]]:
        """Return recent hash-chained audit entries optionally filtered to one Epic.

        Args:
            entity_id: Optional entity slug used to restrict results to a single Epic or scale.
            limit: Maximum number of most-recent entries to return (clamped to 1 through 200).

        Returns:
            List of audit event dictionaries ordered newest-first with truncated SHA-256 digests.
        """
        with self._connect() as con:
            # Query newest audit rows first, clamping page size to prevent unbounded responses.
            if entity_id:
                # Restrict history to events recorded for the selected Epic or effort scale.
                rows = con.execute(
                    "SELECT * FROM projects_audit_log WHERE entity_id = ? ORDER BY seq DESC LIMIT ?",
                    (entity_id, max(1, min(limit, 200))),
                ).fetchall()
            else:
                # Return global recent activity across all Epics and effort scales.
                rows = con.execute(
                    "SELECT * FROM projects_audit_log ORDER BY seq DESC LIMIT ?",
                    (max(1, min(limit, 200)),),
                ).fetchall()
        # Project audit rows with shortened 16-char hash previews for UI provenance badges.
        return [
            {
                "seq": int(r["seq"]),
                "timestamp_utc": str(r["timestamp_utc"]),
                "actor_email": str(r["actor_email"]),
                # Include actor role, affected entity coordinates, and action verb.
                "actor_role": str(r["actor_role"]),
                "entity_type": str(r["entity_type"]),
                "entity_id": str(r["entity_id"]),
                "action": str(r["action"]),
                # Surface concise summary text and hash prefix for audit trail inspection.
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
        """Instantiate an Epic from a `sop_specs.yaml` runbook or custom Cookbook checklist page.

        Args:
            sop_id: Canonical SOP identifier from `sop_specs.yaml` such as `SOP-01`.
            cookbook_path: Relative Markdown path when launching from a custom Cookbook page.
            cookbook_title: Optional override title for a custom Cookbook SOP launch.
            cycle_label: Term or reporting cycle label appended to the Epic slug and title.
            academic_term: Academic term label recorded on the spawned Epic.
            owner_office: Institutional office owning the recurring cycle.
            start_date_s: Optional ISO start date override (defaults to current UTC date).
            target_end_date_s: Optional ISO target completion date override.
            actor_email: Authenticated practitioner email triggering the SOP cycle.
            actor_role: RBAC role label of the caller.
            cookbook_public_url: Base public URL prefix used when linking the Cookbook runbook.

        Returns:
            Hydrated Epic dictionary decorated with an `already_exists` idempotency boolean.
        """
        spec: dict[str, Any] | None = None
        # Resolve the SOP definition either from the canonical catalog or a custom Cookbook page.
        if sop_id.strip():
            catalog = {item["id"].upper(): item for item in load_sop_catalog()}
            spec = catalog.get(sop_id.strip().upper())
            # Fail fast with available SOP IDs when the caller specifies an unknown runbook.
            if spec is None:
                raise ValueError(f"Unknown SOP spec {sop_id!r}; available: {', '.join(sorted(catalog))}.")
        elif cookbook_path.strip():
            # Synthesize an ad-hoc runbook spec from the custom Cookbook file path and stem.
            rel = cookbook_path.strip().lstrip("/")
            stem = Path(rel).stem
            spec = {
                "id": "",
                # Derive a readable default title and brief from the Cookbook page slug.
                "output_path": rel,
                "title": (cookbook_title or stem.replace("-", " ").replace("_", " ").title()).strip(),
                "brief": f"Recurring operational cycle launched from Cookbook SOP `{rel}`.",
                "owner": "Institutional Research",
                # Default custom Cookbook SOPs to the core IR analytics queue at Medium priority.
                "frappe_queue": "ir-core-analytics",
                "priority": "Medium",
                "steps": [],
            }
        else:
            raise ValueError("Either sop_id or cookbook_path is required.")

        # Compute deterministic cycle slug so repeated launches for the same term are idempotent.
        today = date.fromisoformat(start_date_s[:10]) if start_date_s else datetime.now(UTC).date()
        term_tag = (cycle_label or academic_term or f"AY{today.year}").strip()
        base_key = spec["id"] or Path(str(spec["output_path"])).stem
        slug = _slugify(f"{base_key}-{term_tag}")
        # Return existing cycle untouched when this SOP and term combination already exists.
        existing = self.get_epic(slug)
        if existing is not None:
            return {**existing, "already_exists": True}

        # Classify SOP-* runbooks as permanent statutory reporting cycles with 20-day default lead.
        is_statutory = str(spec["id"]).upper().startswith("SOP-")
        work_cat: WorkCategory = "statutory_reporting" if is_statutory else "governance_sops"
        retention = "statutory_permanent" if is_statutory else "operational_standard"
        # Respect explicit target end dates or default to 20/30 business days of runbook lead time.
        end_dt = (
            date.fromisoformat(target_end_date_s[:10])
            if target_end_date_s
            else _add_business_days(today, 20 if is_statutory else 30)
        )
        # Ensure target_end_date never lands earlier than start_date when overrides conflict.
        if end_dt < today:
            end_dt = _add_business_days(today, 10)
        title = f"{spec['title']} ({term_tag})" if term_tag else str(spec["title"])
        tags = ([spec["id"].lower()] if spec["id"] else []) + ["sop-cycle"] + (["statutory"] if is_statutory else [])

        # Persist the newly spawned Epic with SOP provenance and retention policy.
        epic = self.upsert_epic(
            {
                "epic_id": slug,
                "title": title[:160],
                "description": str(spec.get("brief") or ""),
                # Assign category, owning office, requesting unit, and term metadata.
                "work_category": work_cat,
                "owner_office": owner_office,
                "requesting_unit": str(spec.get("owner") or "Institutional Research"),
                "academic_term": (academic_term or term_tag)[:16],
                # Default statutory filings to Medium effort and cross-office coordination.
                "effort_band": "M" if is_statutory else "L",
                "tags": tags,
                "epic_fte": 0.5,
                "coordination_tier": "cross_office" if is_statutory else "internal",
                # Activate the cycle immediately with calculated window bounds and SOP ID.
                "start_date": today.isoformat(),
                "target_end_date": end_dt.isoformat(),
                "status": "active",
                "sop_id": str(spec["id"]),
                # Protect statutory cycles against hard deletion via statutory_permanent retention.
                "retention_class": retention,
            },
            actor_email=actor_email,
            actor_role=actor_role,
        )
        # Attach the Cookbook SOP Markdown page so practitioners can track live step checkboxes.
        out_path = str(spec.get("output_path") or "").strip()
        if out_path:
            # Strip trailing .md to build the published Cookbook route slug.
            page_slug = out_path[:-3] if out_path.endswith(".md") else out_path
            self.add_link(
                slug,
                # Store relative Markdown path as ref_id so checklist overrides match reliably.
                link_type="cookbook_page",
                ref_id=out_path,
                label=str(spec["title"]),
                url=f"{cookbook_public_url.rstrip('/')}/{page_slug}/",
                # Store step IDs alongside the link for SOP progress reconciliation.
                meta={"sop_id": spec["id"], "step_ids": [s["step_id"] for s in spec.get("steps", [])]},
                actor_email=actor_email,
                actor_role=actor_role,
            )
        # Reload the fully linked Epic so callers immediately receive the attached Cookbook link.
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
        """Idempotently spawn a `T - 30d` recurring filing Epic tagged `statutory_permanent`.

        Args:
            cycle_code: Institutional filing code such as `IPEDS-EF` or `SLDS-FALL`.
            term_code: Academic term code such as `202630` or `Fall-2026`.
            window_open_date: ISO date when the statutory submission portal opens.
            sop_id: Linked SOP runbook identifier (defaults to `SOP-01`).
            actor_email: Service account or practitioner email recorded in the audit chain.

        Returns:
            Tuple of `(epic_dict, created)` where `created` is False if the cycle already existed.
        """
        # Use a cycle-and-term slug so repeated Dagster sensor ticks never duplicate filings.
        slug = _slugify(f"{cycle_code}-{term_code}")
        existing = self.get_epic(slug)
        if existing is not None:
            return existing, False
        # Schedule prep work 30 days ahead of portal opening with a 14-day filing grace window.
        open_dt = date.fromisoformat(window_open_date[:10])
        start_dt = open_dt - timedelta(days=30)
        end_dt = open_dt + timedelta(days=14)
        catalog = {item["id"].upper(): item for item in load_sop_catalog()}
        # Look up matching SOP metadata and create the planned statutory Epic.
        spec = catalog.get(sop_id.upper())
        epic = self.upsert_epic(
            {
                "epic_id": slug,
                "title": f"{cycle_code.upper()} Filing Cycle ({term_code})",
                # Document the statutory submission opening date and IR/Registrar ownership.
                "description": f"Calendar-triggered T-30d statutory filing cycle opening {open_dt.isoformat()}.",
                "work_category": "statutory_reporting",
                "owner_office": "ir",
                "requesting_unit": "Institutional Research & Registrar",
                # Apply Medium effort sizing and statutory recurring tags for Work Reports.
                "academic_term": term_code[:16],
                "effort_band": "M",
                "tags": ["statutory", "recurring", sop_id.lower()],
                "epic_fte": 0.5,
                # Set cross-office coordination and permanent retention for regulatory filings.
                "coordination_tier": "cross_office",
                "start_date": start_dt.isoformat(),
                "target_end_date": end_dt.isoformat(),
                "status": "planned",
                # Bind the canonical SOP identifier and immutable statutory retention class.
                "sop_id": sop_id.upper(),
                "retention_class": "statutory_permanent",
            },
            actor_email=actor_email,
            actor_role="system",
        )
        # Attach the SOP Cookbook runbook automatically when defined in the catalog.
        if spec and spec.get("output_path"):
            out_path = str(spec["output_path"])
            page_slug = out_path[:-3] if out_path.endswith(".md") else out_path
            self.add_link(
                # Link the published Cookbook URL with statutory retention metadata.
                slug,
                link_type="cookbook_page",
                ref_id=out_path,
                label=str(spec["title"]),
                # Record statutory_permanent metadata alongside the SOP reference.
                url=f"/cookbook/{page_slug}/",
                meta={"sop_id": spec["id"], "retention_class": "statutory_permanent"},
                actor_email=actor_email,
                actor_role="system",
            )
        # Reload the persisted Epic so the newly attached Cookbook link appears in the result.
        return self.get_epic(slug) or epic, True

    def seed_starter_epics(self, *, force: bool = False) -> list[str]:
        """Seed realistic Higher-Ed demo Epics linked to Frappe, Cookbook, Superset, and MLflow.

        Skipped automatically in production environments unless `force=True` is passed.

        Args:
            force: When True, seed starter Epics even if production mode or existing Epics exist.

        Returns:
            List of seeded Epic slug identifiers, or an empty list when seeding is skipped.
        """
        # Guard production campuses and already-populated databases from demo data overwrites.
        if is_production_env() and not force:
            return []
        if not force and self.list_epics():
            return []

        # Anchor demo timelines around the current UTC date so Gantt bars stay visible.
        today = datetime.now(UTC).date()
        term_label = f"Fall {today.year}"
        seeded: list[str] = []

        # 1. Fall IPEDS & SLDS Statutory Cycle (linked to SOP-01, Frappe ticket 0003, Superset, and Statutory Vault)
        e1 = self.upsert_epic(
            {
                "epic_id": "ep-fall-ipeds-slds",
                "title": f"{term_label} IPEDS & SLDS Statutory Cycle",
                "description": "10th-day census reconciliation, unsuppressed NCES EF/GR uploads, State SLDS pipe-delimited extract, and MinIO statutory vault archival.",
                # Categorize as statutory reporting requested by Provost and Registrar.
                "work_category": "statutory_reporting",
                "owner_office": "ir",
                "requesting_unit": "Provost & University Registrar",
                "academic_term": term_label,
                # Model a Medium 0.75-FTE cross-office filing spanning census through upload.
                "effort_band": "M",
                "tags": ["ipeds", "slds", "statutory"],
                "epic_fte": 0.75,
                "coordination_tier": "cross_office",
                # Place the active statutory cycle straddling today with permanent retention.
                "start_date": (today - timedelta(days=12)).isoformat(),
                "target_end_date": (today + timedelta(days=26)).isoformat(),
                "status": "active",
                "sop_id": "SOP-01",
                # Mark as statutory_permanent to demonstrate hard-delete protection.
                "retention_class": "statutory_permanent",
            },
            actor_email="admin@eduoss.local",
            actor_role="admin",
        )
        # Record the seeded Epic ID and attach its SOP-01 Cookbook runbook link.
        seeded.append(e1["epic_id"])
        self.add_link(
            e1["epic_id"],
            # Enable live per-Epic step checkboxes against the IPEDS Fall Enrollment runbook.
            link_type="cookbook_page",
            ref_id="runbooks/sop-01-ipeds-fall-enrollment.md",
            # Point directly to the published IPEDS Fall Enrollment SOP page.
            label="SOP-01: IPEDS Fall Enrollment Runbook",
            url="/cookbook/runbooks/sop-01-ipeds-fall-enrollment/",
            meta={"sop_id": "SOP-01"},
        )
        # Attach the primary IPEDS sign-off Frappe ticket for rollup progress tracking.
        self.add_link(
            e1["epic_id"],
            link_type="frappe_ticket",
            ref_id="0003",
            # Surface QA ticket metadata so the Epic rollup bar reflects ticket status.
            label="[P2_Urgent] External Institutional Survey: IPEDS Fall Enrollment (EF) & CDS Sign-Off",
            url="/helpdesk/tickets/0003",
            meta={"priority": "High", "status": "QA"},
        )
        # Attach the census quarantine reconciliation alert ticket to the same Epic.
        self.add_link(
            e1["epic_id"],
            link_type="frappe_ticket",
            ref_id="0002",
            # Keep high-priority reconciliation work visible alongside the statutory filing.
            label="Automated Quarantine Alert: CENSUS_CONTROL_RECONCILIATION_VARIANCE",
            url="/helpdesk/tickets/0002",
            meta={"priority": "High", "status": "In Progress"},
        )
        # Link the certified Superset enrollment dashboard used for executive sign-off.
        self.add_link(
            e1["epic_id"],
            link_type="superset",
            ref_id="eduoss-executive-command-center",
            # Route reviewers straight to the certified enrollment command center.
            label="Superset: Certified Enrollment & Census",
            url="/superset/superset/dashboard/eduoss-executive-command-center/",
        )
        # Link the Dagster statutory export asset for lineage inspection.
        self.add_link(
            e1["epic_id"],
            link_type="dagster",
            ref_id="phase6_statutory_and_sem_exports",
            # Connect practitioners directly to the Phase 6 export pipeline asset.
            label="Dagster: phase6_statutory_and_sem_exports",
            url="/dagster/assets/phase6_statutory_and_sem_exports",
        )

        # 2. Gateway DFW Early-Alert Rollout (strategic ML, Superset, OpenMetadata, and MLflow)
        e2 = self.upsert_epic(
            {
                "epic_id": "ep-gateway-dfw-alert",
                "title": "Gateway DFW Early-Alert Rollout",
                "description": "Calibrate XGBoost gateway bottleneck model with TreeSHAP + Pell fairness audit and publish advising action brief for MATH-140 / CHEM-111.",
                # Classify as a strategic student-success initiative under IR ownership.
                "work_category": "strategic_project",
                "owner_office": "ir",
                "requesting_unit": "Provost Student Success",
                "academic_term": term_label,
                # Size as Large with cross-office advising coordination at 0.5 FTE.
                "effort_band": "L",
                "tags": ["dfw", "mlflow", "student-success"],
                "epic_fte": 0.5,
                "coordination_tier": "cross_office",
                # Span the active rollout window across the current term.
                "start_date": (today - timedelta(days=4)).isoformat(),
                "target_end_date": (today + timedelta(days=38)).isoformat(),
                "status": "active",
                "retention_class": "operational_standard",
            },
            # Attribute authoring to an IR analyst persona for realistic audit logs.
            actor_email="ir_analyst@eduoss.local",
            actor_role="ir_analyst_user",
        )
        seeded.append(e2["epic_id"])
        # Link the gateway bottleneck investigation ticket in Frappe Helpdesk.
        self.add_link(
            e2["epic_id"],
            link_type="frappe_ticket",
            ref_id="0010",
            # Reflect active investigation status for DFW spike analysis.
            label="[P2_Urgent] Gateway Calculus & Chemistry DFW Spike Investigation",
            url="/helpdesk/tickets/0010",
            meta={"priority": "High", "status": "In Progress"},
        )
        # Link the MLflow experiment registry entry for model fairness and SHAP artifacts.
        self.add_link(
            e2["epic_id"],
            link_type="mlflow",
            ref_id="gateway_dfw_risk_xgboost",
            # Route reviewers to the registered XGBoost gateway risk model.
            label="MLflow: gateway_dfw_risk_xgboost",
            url="/mlflow/",
        )
        # Link the OpenMetadata governance catalog entry for the bottleneck data mart.
        self.add_link(
            e2["epic_id"],
            link_type="openmetadata",
            ref_id="mart_course_bottlenecks",
            # Connect data stewards to column-level lineage and ownership metadata.
            label="OpenMetadata: mart_course_bottlenecks",
            url="/governance/",
        )

        # 3. Engineering Academic Program Review (depends on Fall IPEDS census freeze!)
        e3 = self.upsert_epic(
            {
                "epic_id": "ep-eng-program-review",
                "title": "Engineering Academic Program Review",
                "description": "5-year ABET & College of Engineering enrollment, retention equity, and graduation-rate evidence packet using frozen Fall census.",
                # Categorize as accreditation review requested by the College of Engineering.
                "work_category": "accreditation_review",
                "owner_office": "ir",
                "requesting_unit": "College of Engineering",
                "academic_term": term_label,
                # Size as Small internal analysis scheduled after census freeze completes.
                "effort_band": "S",
                "tags": ["program-review", "accreditation", "ad-hoc"],
                "epic_fte": 0.5,
                "coordination_tier": "internal",
                # Sequence start date downstream of the Fall IPEDS census window.
                "start_date": (today + timedelta(days=18)).isoformat(),
                "target_end_date": (today + timedelta(days=46)).isoformat(),
                "status": "planned",
                "retention_class": "operational_standard",
            },
            # Declare the explicit predecessor dependency on the Fall IPEDS census Epic.
            actor_email="ir_analyst@eduoss.local",
            actor_role="ir_analyst_user",
            depends_on=["ep-fall-ipeds-slds"],
        )
        seeded.append(e3["epic_id"])
        # Attach the completed Superset Dean RLS role ticket for Engineering reviewers.
        self.add_link(
            e3["epic_id"],
            link_type="frappe_ticket",
            ref_id="0009",
            # Include Closed status so rollup shows prerequisite access work is done.
            label="[P3_Standard] Enable Engineering Dean RLS Role in Superset BI",
            url="/helpdesk/tickets/0009",
            meta={"priority": "Medium", "status": "Closed"},
        )

        # 4. Slate CRM Source Onboarding (external vendor buffer and ONB-01 SOP)
        e4 = self.upsert_epic(
            {
                "epic_id": "ep-slate-crm-onboarding",
                "title": "Slate CRM Lakehouse Onboarding",
                "description": "Read-only Technolutions Slate CRM feed onboarding with HECVAT 4 security review, Bronze contract gate, and CDS funnel reconciliation.",
                # Categorize as an external source integration involving Enrollment Management and CISO.
                "work_category": "integrations_onboarding",
                "owner_office": "ir",
                "requesting_unit": "Enrollment Management & CISO",
                "academic_term": f"Spring {today.year + 1}",
                # Apply external_vendor coordination tier to illustrate vendor lead-time buffers.
                "effort_band": "L",
                "tags": ["connector", "hecvat", "onboarding"],
                "epic_fte": 0.5,
                "coordination_tier": "external_vendor",
                # Schedule onboarding in the upcoming term under the ONB-01 governance SOP.
                "start_date": (today + timedelta(days=28)).isoformat(),
                "target_end_date": (today + timedelta(days=82)).isoformat(),
                "status": "planned",
                "sop_id": "ONB-01",
                # Use operational_standard retention for non-statutory integration work.
                "retention_class": "operational_standard",
            },
            actor_email="admin@eduoss.local",
            actor_role="admin",
        )
        seeded.append(e4["epic_id"])
        # Attach the strategic Slate CRM integration intake ticket in Frappe Helpdesk.
        self.add_link(
            e4["epic_id"],
            link_type="frappe_ticket",
            ref_id="0013",
            # Track the open strategic migration request alongside the onboarding Epic.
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
    """Return exact Higher-Ed fiscal quarter bounds (`Q1: Jul-Sep` through `Q4: Apr-Jun`).

    Args:
        today: Reference calendar date used to locate the active July-to-June fiscal quarter.

    Returns:
        Tuple of `(quarter_start, quarter_end, fy_quarter_label)` such as `FY27-Q2`.
    """
    # Higher-ed fiscal years begin July 1, so Jul-Dec dates belong to next calendar year's FY.
    fy_num = today.year + 1 if today.month >= 7 else today.year
    fy_q = ((today.month - 7 + 12) % 12) // 3 + 1
    q_start_months = {1: (today.year, 7), 2: (today.year, 10), 3: (today.year, 1), 4: (today.year, 4)}
    q_yr, q_mo = q_start_months[fy_q]
    # Compute inclusive quarter end by stepping one day back from the next quarter's first day.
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
    """Compute calendar-anchored `month`, `quarter`, `term`, and `year` windows with rolling buffers.

    Args:
        today: Reference anchor date for the Gantt timeline viewport.
        milestones: Institutional academic calendar milestones with `term_code`, `start_date`, and `end_date`.
        lookback_days: Optional per-zoom lookback buffer overrides in calendar days.
        forward_days: Optional per-zoom minimum forward horizon overrides in calendar days.

    Returns:
        Mapping of zoom keys (`month`, `quarter`, `term`, `year`) to `start`, `end`, and `label` dicts.
    """
    # Merge optional caller overrides onto the institutional default viewport buffers.
    lb = {**DEFAULT_ZOOM_LOOKBACK_DAYS, **(lookback_days or {})}
    fw = {**DEFAULT_ZOOM_FORWARD_DAYS, **(forward_days or {})}

    # Build the monthly window covering the current calendar month plus a rolling forward horizon.
    m_start = today - timedelta(days=lb["month"])
    # Step to the first day of the next calendar month (wrapping December to January).
    m_next = (
        today.replace(year=today.year + 1, month=1, day=1)
        if today.month == 12
        else today.replace(month=today.month + 1, day=1)
    )
    # Extend the monthly viewport to whichever is later: month end or forward buffer.
    m_end = max(m_next - timedelta(days=1), today + timedelta(days=fw["month"]))

    # Anchor the quarterly zoom window to the campus July-to-June fiscal quarter.
    _, fq_end, fq_label = _fiscal_quarter_bounds(today)
    q_start = today - timedelta(days=lb["quarter"])
    q_end = max(fq_end, today + timedelta(days=fw["quarter"]))

    # Anchor the annual zoom window to the institutional fiscal year ending June 30.
    fy_start_yr = today.year if today.month >= 7 else today.year - 1
    fy_end = date(fy_start_yr + 1, 6, 30)
    y_start = today - timedelta(days=lb["year"])
    y_end = max(fy_end, today + timedelta(days=fw["year"]))

    # Identify the nearest upcoming academic term code from synced calendar milestones.
    term_dates: list[date] = []
    active_term_code = ""
    for ms in milestones:
        # Skip milestones with blank or invalid ISO start dates safely.
        try:
            sd = date.fromisoformat(str(ms.get("start_date") or "")[:10])
        except ValueError:
            continue
        # Stop at the first milestone on or after today carrying a non-empty term code.
        if sd >= today and str(ms.get("term_code") or "").strip():
            active_term_code = str(ms["term_code"]).strip()
            break
    # Collect all start and end dates for the active term so the Gantt covers the full term span.
    if active_term_code:
        for ms in milestones:
            if str(ms.get("term_code") or "").strip() == active_term_code:
                for k in ("start_date", "end_date"):
                    # Ignore blank or malformed milestone timestamps without aborting zoom math.
                    try:
                        term_dates.append(date.fromisoformat(str(ms.get(k) or "")[:10]))
                    except ValueError:
                        pass
    # Extend the term window through the latest term milestone or minimum forward buffer.
    t_start = today - timedelta(days=lb["term"])
    t_end = max(max(term_dates) if term_dates else today, today + timedelta(days=fw["term"]))

    # Emit ISO date bounds and human-readable labels for each Gantt zoom button.
    return {
        # Short-horizon monthly and fiscal-quarter planning windows.
        "month": {"start": m_start.isoformat(), "end": m_end.isoformat(), "label": today.strftime("%B %Y")},
        "quarter": {"start": q_start.isoformat(), "end": q_end.isoformat(), "label": fq_label},
        # Term-aligned and full fiscal-year strategic roadmap windows.
        "term": {"start": t_start.isoformat(), "end": t_end.isoformat(), "label": active_term_code or "Active Term"},
        "year": {"start": y_start.isoformat(), "end": y_end.isoformat(), "label": f"FY{str(fy_start_yr + 1)[-2:]}"},
    }


def compute_report_window_bounds(
    today: date,
    window_kind: ReportWindowKind,
    milestones: list[dict[str, Any]] | None = None,
) -> tuple[date, date, str]:
    """Resolve exact institutional reporting bounds (`Monthly`, `Quarterly`, `Term`, `Fiscal Year`).

    Args:
        today: Reference calendar date used to determine the active reporting period.
        window_kind: Selected Work Report aggregation cadence.
        milestones: Optional academic calendar milestones used to bound `academic_term` reports.

    Returns:
        Tuple of `(window_start, window_end, display_label)` for scoping Epics and tickets.
    """
    # Monthly reports span exact calendar month boundaries from day 1 through month end.
    if window_kind == "monthly":
        m_start = today.replace(day=1)
        # Advance to the first day of the following month while handling December rollover.
        m_next = (
            today.replace(year=today.year + 1, month=1, day=1)
            if today.month == 12
            else today.replace(month=today.month + 1, day=1)
        )
        # Subtract one day from the first of next month to handle varying month lengths and leap years.
        m_end = m_next - timedelta(days=1)
        return m_start, m_end, today.strftime("%B %Y")
    # Quarterly reports follow the July 1 through June 30 higher-ed fiscal calendar.
    if window_kind == "quarterly":
        return _fiscal_quarter_bounds(today)
    # Fiscal-year reports span July 1 of the starting year through June 30 of the following year.
    if window_kind == "fiscal_year":
        fy_start_yr = today.year if today.month >= 7 else today.year - 1
        return date(fy_start_yr, 7, 1), date(fy_start_yr + 1, 6, 30), f"FY{str(fy_start_yr + 1)[-2:]}"
    # Default term or custom views reuse the active academic term window derived from milestones.
    cw = compute_calendar_zoom_windows(today, milestones or [])
    t_win = cw["term"]
    return date.fromisoformat(t_win["start"]), date.fromisoformat(t_win["end"]), t_win["label"]


def compute_derived_schedule(
    epic: dict[str, Any],
    scale: EffortScaleConfig,
    *,
    blackout_dates: set[str] | None = None,
) -> dict[str, Any]:
    """Compute `active_days = effort_days / epic_fte + coordination_buffer` and projected end date.

    Args:
        epic: Epic attribute dictionary containing effort band, FTE share, and schedule dates.
        scale: Active `EffortScaleConfig` providing band durations and coordination buffers.
        blackout_dates: Optional set of ISO campus blackout dates (census freeze, holidays).

    Returns:
        Dictionary of derived duration estimates, projected completion date, and blackout overlap count.
    """
    # Resolve the selected effort band into normalized workdays, skipping math in dates-only mode.
    band_name = str(epic.get("effort_band") or "").strip()
    band_spec = next((b for b in scale.bands if b.band.lower() == band_name.lower()), None)
    effort_days = band_spec.normalized_days(scale.conversions) if (band_spec and scale.mode != "none") else 0.0
    # Floor FTE at 0.1 so partial allocations never cause division by zero or extreme projections.
    fte = max(0.1, float(epic.get("epic_fte") or 0.5))
    active_days = round(effort_days / fte, 1) if effort_days > 0 else 0.0

    # Add institutional coordination lead time based on internal, cross-office, or vendor scope.
    tier = str(epic.get("coordination_tier") or "internal")
    buf = scale.coordination_buffers
    # Select external vendor or cross-office buffer days before defaulting to internal handoffs.
    if tier == "external_vendor":
        buffer_days = buf.external_vendor_days
    elif tier == "cross_office":
        buffer_days = buf.cross_office_days
    else:
        # Use internal office turnaround buffer for single-team deliverables.
        buffer_days = buf.internal_days

    # Project completion date in business days from start_date when an effort band is assigned.
    total_business_days = int(math.ceil(active_days)) + int(buffer_days)
    projected_end = ""
    start_s = str(epic.get("start_date") or "").strip()
    if start_s and total_business_days > 0:
        # Ignore unparseable dates so incomplete drafts still render safely on the board.
        try:
            projected_end = _add_business_days(date.fromisoformat(start_s[:10]), total_business_days).isoformat()
        except ValueError:
            projected_end = ""

    # Count campus blackout days falling inside the planned window to warn about census/holiday risk.
    blackout_hits = 0
    if blackout_dates and start_s and str(epic.get("target_end_date") or ""):
        end_s = str(epic["target_end_date"])[:10]
        blackout_hits = sum(1 for d in blackout_dates if start_s[:10] <= d <= end_s)

    # Return formatted band label alongside active, buffer, and projected schedule metrics.
    return {
        # Display human-readable band label or dates-only indicator when sizing is disabled.
        "band_label": band_spec.display_label() if band_spec else ("Unsized" if scale.mode != "none" else "Dates only"),
        "effort_days": round(effort_days, 2),
        "active_days": active_days,
        "buffer_days": buffer_days,
        # Surface combined workday total, projected finish, and blackout conflict count.
        "total_business_days": total_business_days,
        "projected_end_date": projected_end,
        "blackout_overlap_days": blackout_hits,
    }


def compute_epic_rollup(
    ticket_items: list[dict[str, Any]],
    checklist_items: list[dict[str, Any]],
    status: str,
) -> dict[str, int]:
    """Compute live `% complete` rollup across linked Frappe tickets and Cookbook SOP checkboxes.

    Args:
        ticket_items: Linked Frappe ticket dictionaries carrying a `status` field.
        checklist_items: Linked SOP checklist item dictionaries carrying a `checked` flag.
        status: Fallback Epic workflow status used when no tickets or checklist items exist.

    Returns:
        Dictionary with completed counts, total counts, and clamped percentage (`0` to `100`).
    """
    # Count Frappe tickets in terminal or QA sign-off states as completed deliverables.
    t_total = len(ticket_items)
    t_done = sum(
        1 for t in ticket_items if str(t.get("status") or "").lower() in {"closed", "resolved", "qa", "archived"}
    )
    # Combine ticket progress with completed Cookbook SOP checklist steps.
    c_total = len(checklist_items)
    c_done = sum(1 for c in checklist_items if bool(c.get("checked")))
    total = t_total + c_total
    done = t_done + c_done
    # Derive percentage from linked artifacts, falling back to coarse Epic status when unlinked.
    if total > 0:
        pct = int(round((done / total) * 100))
    elif status == "completed":
        pct = 100
    # Treat active unlinked Epics as 25 percent underway and planned/other Epics as 0 percent.
    elif status == "active":
        pct = 25
    else:
        pct = 0
    # Return overall and per-source progress counts clamped to valid percentage bounds.
    return {
        "completed": done,
        "total": total,
        "pct": max(0, min(100, pct)),
        # Expose separate ticket and checklist tallies for tooltip breakdowns.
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
    """Compute zero-blame Office/Category/Tag executive Work Report scoped to a calendar window.

    Args:
        epics: Hydrated Epic dictionaries to aggregate by work category, unit, and band.
        scale: Active `EffortScaleConfig` supplying target workday ranges per effort band.
        frappe_tickets: Optional Frappe Helpdesk ticket payloads for flow and SLA metrics.
        window_kind: Institutional reporting cadence (`monthly`, `quarterly`, `academic_term`, `fiscal_year`, `custom`).
        period_label: Optional display label overriding the derived calendar period header.
        academic_term: Academic term label surfaced in the report header.
        owner_office: Institutional office scope (`all` or specific office code).
        kb_deflection_views: Self-service Cookbook/KB view count credited to ticket deflection.
        small_bucket_threshold: Minimum group size below which counts roll into `Other (grouped)`.
        milestones: Optional academic calendar milestones used for term window bounds.
        as_of_date: Optional reference date override for deterministic historical reporting.

    Returns:
        Validated `WorkReportSummary` containing FTE shares, flow percentiles, and band calibration.
    """
    # Resolve calendar bounds for the requested reporting cadence and build a readable header label.
    today_dt = as_of_date or datetime.now(UTC).date()
    w_start, w_end, default_period_lbl = compute_report_window_bounds(today_dt, window_kind, milestones)
    # Replace generic dropdown placeholder strings with exact calendar date ranges.
    eff_period_label = (
        period_label.strip()
        if period_label.strip() and period_label.strip() not in {"Monthly", "Quarterly", "Academic Term", "Fiscal Year", "Current Term"}
        else f"{default_period_lbl} ({w_start.strftime('%b')} {w_start.day} - {w_end.strftime('%b')} {w_end.day}, {w_end.year})"
    )

    def _overlaps(start_s: str, end_s: str) -> bool:
        """Return whether an item's date span intersects the active Work Report window.

        Args:
            start_s: Item start or creation ISO date string.
            end_s: Item end, due, or last-modified ISO date string.

        Returns:
            True when the item overlaps `[w_start, w_end]`, otherwise False.
        """
        # Parse optional start and end dates leniently so undated tickets do not crash reports.
        try:
            d0 = date.fromisoformat(start_s[:10]) if start_s else None
        except ValueError:
            d0 = None
        # Parse the end bound independently when only one endpoint is populated.
        try:
            d1 = date.fromisoformat(end_s[:10]) if end_s else None
        except ValueError:
            d1 = None
        # Exclude undated backlog items from tight monthly snapshots while retaining broader windows.
        if d0 is None and d1 is None:
            return window_kind != "monthly"
        # Collapse single-sided dates into point intervals and test closed-interval overlap.
        lo = d0 or d1
        hi = d1 or d0
        assert lo is not None and hi is not None
        return lo <= w_end and hi >= w_start

    # Scope Epics to those overlapping the active reporting period (or keep all in custom mode).
    scoped_epics = [
        ep
        # Match every Epic whose planned window intersects [w_start, w_end].
        for ep in epics
        if window_kind == "custom"
        or _overlaps(str(ep.get("start_date") or ""), str(ep.get("target_end_date") or ""))
    ]
    # Scope Frappe tickets using custom schedule dates first, falling back to creation/modified dates.
    raw_tickets = frappe_tickets or []
    tickets = [
        t
        # Prefer explicit custom schedule fields when populated on Frappe Helpdesk tickets.
        for t in raw_tickets
        if window_kind == "custom"
        or _overlaps(
            # Fall back to creation and last-modified timestamps for standard intake tickets.
            str(t.get("custom_start_date") or t.get("creation") or ""),
            str(t.get("custom_due_date") or t.get("modified") or t.get("creation") or ""),
        )
    ]
    # Initialize category FTE accumulators and requesting-unit demand counters.
    cat_fte: dict[WorkCategory, float] = {}
    unit_counts: Counter[str] = Counter()
    completed_epics = 0

    # Sum Epic FTE allocation by canonical work category and tally campus requester demand.
    valid_cats: dict[str, WorkCategory] = {k: k for k in WORK_CATEGORY_LABELS}
    for ep in scoped_epics:
        # Ignore unrecognized category keys so executive charts only plot canonical work buckets.
        cat_key = valid_cats.get(str(ep.get("work_category") or "strategic_project"))
        if cat_key is not None:
            cat_fte[cat_key] = round(cat_fte.get(cat_key, 0.0) + float(ep.get("epic_fte") or 0.0), 2)
        # Group blank requesting units explicitly as Unassigned for governance hygiene.
        unit = str(ep.get("requesting_unit") or "Unassigned").strip() or "Unassigned"
        unit_counts[unit] += 1
        if str(ep.get("status") or "") == "completed":
            completed_epics += 1

    # Explicit opt-in sizing accounting: never auto-assign bands to unsized tickets.
    sized = 0
    unsized = 0
    active_samples: list[float] = []
    hold_samples: list[float] = []
    # Collect response-time samples and categorical tallies across scoped Frappe tickets.
    first_resp_samples: list[float] = []
    by_type: Counter[str] = Counter()
    by_tag: Counter[str] = Counter()
    by_band: Counter[str] = Counter()
    # Track observed active and wait-on-hold durations per effort band for empirical calibration.
    band_active: dict[str, list[float]] = defaultdict(list)
    band_hold: dict[str, list[float]] = defaultdict(list)
    # Initialize throughput and SLA attainment counters across scoped tickets.
    closed_count = 0
    sla_met = 0
    sla_total = 0

    for t in tickets:
        # Tally closed, resolved, and archived tickets toward period throughput.
        t_status = str(t.get("status") or "").lower()
        if t_status in {"closed", "resolved", "archived"}:
            closed_count += 1
        # Default untyped helpdesk requests to Ad-Hoc Data Request for demand reporting.
        ttype = str(t.get("ticket_type") or "Ad-Hoc Data Request").strip() or "Ad-Hoc Data Request"
        by_type[ttype] += 1
        # Derive active working days from explicit timing fields or weekday span on finished tickets.
        band = str(t.get("custom_effort_band") or t.get("effort_band") or "").strip()
        act_days = float(t.get("active_business_days") or 0.0)
        if act_days <= 0.0 and t.get("creation") and t.get("modified") and t_status in {"closed", "resolved", "qa", "archived"}:
            act_days = max(0.5, _business_days_between(str(t["creation"]), str(t["modified"])))
        # Separate customer wait-on-hold time from active IR analyst cycle time.
        hold_days = float(t.get("hold_business_days") or (1.5 if t_status == "on hold" else 0.0))
        if act_days > 0:
            active_samples.append(act_days)
        # Record external wait samples separately so department bottlenecks are visible without blame.
        if hold_days > 0:
            hold_samples.append(hold_days)
        # Accumulate first-response latency when captured on the helpdesk ticket.
        if t.get("first_response_hours") is not None:
            first_resp_samples.append(max(0.0, float(t["first_response_hours"])))
        # Count SLA attainment only across tickets carrying an explicit boolean SLA verdict.
        if t.get("sla_met") is not None:
            sla_total += 1
            if bool(t["sla_met"]):
                sla_met += 1
        # Record band calibration samples only for explicitly sized tickets.
        if band:
            sized += 1
            by_band[band] += 1
            # Append active and hold durations into the ticket's effort band sample pools.
            if act_days > 0:
                band_active[band].append(act_days)
            if hold_days > 0:
                band_hold[band].append(hold_days)
        else:
            # Leave unsized tickets counted transparently rather than guessing a band.
            unsized += 1
        # Normalize ticket tags to lowercase for cross-tool portfolio reporting.
        for tg in t.get("tags") or []:
            tg_s = str(tg).strip().lower()
            if tg_s:
                by_tag[tg_s] += 1

    # Also fold explicit Epic tags and sizes so calibration stays informative when Frappe is offline.
    for ep in scoped_epics:
        for tg in ep.get("tags") or []:
            by_tag[str(tg).strip().lower()] += 1
        # Measure weekday span between planned Epic dates to calibrate band norms.
        b = str(ep.get("effort_band") or "").strip()
        if b:
            by_band[b] += 1
            # Add positive weekday spans to empirical band duration distributions.
            dur = _business_days_between(str(ep.get("start_date") or ""), str(ep.get("target_end_date") or ""))
            if dur > 0:
                band_active[b].append(dur)

    # Privacy-preserving bucket rollup for lean 2-FTE teams (`small_bucket_threshold`).
    def _mask_small_buckets(counts: Counter[str]) -> dict[str, int]:
        """Group small count buckets below `small_bucket_threshold` into `Other (grouped)`.

        Args:
            counts: Raw category or tag frequency counter.

        Returns:
            Dictionary with small cells suppressed into a combined `Other (grouped)` bucket.
        """
        # Skip suppression when the caller explicitly disables small-bucket masking.
        if small_bucket_threshold <= 0:
            return dict(counts)
        masked: dict[str, int] = {}
        other = 0
        # Roll low-count categories together to prevent individual analyst attribution.
        for k, v in counts.items():
            if v < small_bucket_threshold:
                other += v
            else:
                masked[k] = v
        # Append the rolled-up bucket only when at least one small cell was masked.
        if other > 0:
            masked["Other (grouped)"] = other
        return masked

    # Compare target band workday ranges against observed median and p85 delivery durations.
    calibrations: list[BandCalibrationStats] = []
    for band_spec in scale.bands:
        # Gather observed active and hold samples matched to this configured effort band.
        b_samples = band_active.get(band_spec.band, [])
        h_samples = band_hold.get(band_spec.band, [])
        calibrations.append(
            BandCalibrationStats(
                # Pair configured band metadata and target workday bounds with observed counts.
                band=band_spec.band,
                unit=band_spec.unit,
                sized_item_count=by_band.get(band_spec.band, 0),
                target_min_days=round(scale.conversions.to_work_days(band_spec.min_value, band_spec.unit), 2),
                # Attach median and 85th-percentile active/hold cycle times for capacity planning.
                target_max_days=round(scale.conversions.to_work_days(band_spec.max_value, band_spec.unit), 2),
                observed_median_active_days=_percentile(b_samples, 0.5),
                observed_p85_active_days=_percentile(b_samples, 0.85),
                observed_median_hold_days=_percentile(h_samples, 0.5),
                # Preserve configured tags associated with this effort band.
                tags=list(band_spec.tags),
            )
        )

    # Assemble privacy-masked Frappe flow metrics covering throughput, latency, and SLA attainment.
    flow = FrappeFlowMetrics(
        # Record total opened, closed, and opt-in sized vs. unsized ticket counts.
        tickets_opened=len(tickets),
        tickets_closed=closed_count,
        sized_ticket_count=sized,
        unsized_ticket_count=unsized,
        # Surface median and p85 response, active cycle, and external hold durations.
        median_first_response_hours=_percentile(first_resp_samples, 0.5),
        median_active_business_days=_percentile(active_samples, 0.5),
        p85_active_business_days=_percentile(active_samples, 0.85),
        median_wait_on_hold_days=_percentile(hold_samples, 0.5),
        # Compute SLA attainment percentage only when tickets include SLA flags.
        p85_wait_on_hold_days=_percentile(hold_samples, 0.85),
        sla_attainment_pct=round((sla_met / sla_total) * 100.0, 1) if sla_total > 0 else None,
        tickets_by_type=_mask_small_buckets(by_type),
        tickets_by_tag=_mask_small_buckets(by_tag),
        # Keep effort-band counts unmasked so sizing calibration aligns with scale tables.
        tickets_by_band=dict(by_band),
    )

    # Package the executive Work Report summary under the shared API contract model.
    return WorkReportSummary(
        # Populate period header, cadence window, term label, and office scope.
        period_label=eff_period_label,
        window_kind=window_kind,
        academic_term=academic_term,
        owner_office=owner_office or "all",
        # Include time-tracking configuration, masking threshold, and FTE mix by category.
        time_tracking_mode=scale.time_tracking_mode,
        small_bucket_threshold=small_bucket_threshold,
        fte_share_by_category=cat_fte,
        tickets_by_requesting_unit=_mask_small_buckets(unit_counts),
        # Attach flow metrics, empirical band calibration, KB deflection, and completed Epics.
        frappe_flow=flow,
        band_calibration=calibrations,
        kb_deflection_views=max(0, kb_deflection_views),
        completed_epics=completed_epics,
    )
