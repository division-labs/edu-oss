"""Unified SQLite WAL audit, revision, and edit-lock store for modular Cookbook documents."""

from __future__ import annotations

import hashlib
import re
import sqlite3
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import audit_ledger as _audit_ledger

_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
_ANCHOR_SUFFIX_RE = re.compile(r"\s*\{#([a-zA-Z0-9_-]+)\}\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_CHECKLIST_RE = re.compile(r"^\s*[-*]\s+\[([ xX])\]\s+(.+?)\s*$")


def extract_markdown_checklist_items(markdown_text: str) -> list[dict[str, object]]:
    """Extract non-fenced Markdown task-list items (`- [ ]` / `- [x]`) with owning section titles."""
    in_fence = False
    fence_char = ""
    current_section = "Checklist"
    items: list[dict[str, object]] = []
    for line in markdown_text.splitlines():
        fm = _FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)[0]
            if not in_fence:
                in_fence = True
                fence_char = marker
            elif marker == fence_char:
                in_fence = False
                fence_char = ""
            continue
        if in_fence:
            continue
        hm = _HEADING_RE.match(line)
        if hm:
            current_section = _ANCHOR_SUFFIX_RE.sub("", hm.group(1).strip()).strip() or "Checklist"
            continue
        cm = _CHECKLIST_RE.match(line)
        if cm:
            items.append(
                {
                    "section": current_section,
                    "checked": cm.group(1).lower() == "x",
                    "text": cm.group(2).strip(),
                }
            )
    return items


def _utc_now_iso(now_utc: datetime | None = None) -> str:
    dt = datetime.now(UTC) if now_utc is None else now_utc.astimezone(UTC)
    return dt.isoformat(timespec="seconds")


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _slugify_heading(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "section"


def parse_markdown_sections(markdown_text: str) -> list[tuple[str, str, str]]:
    """Extract `(section_key, title, normalized_body)` tuples for top-level `##` headings."""
    lines = markdown_text.splitlines()
    in_fence = False
    fence_char = ""
    sections: list[tuple[str, str, list[str]]] = []
    current_key = ""
    current_title = ""
    current_buf: list[str] = []

    for line in lines:
        fm = _FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)[0]
            if not in_fence:
                in_fence = True
                fence_char = marker
            elif marker == fence_char:
                in_fence = False
                fence_char = ""
            if current_key:
                current_buf.append(line)
            continue

        if not in_fence:
            hm = _HEADING_RE.match(line)
            if hm:
                if current_key:
                    sections.append((current_key, current_title, current_buf))
                raw_title = hm.group(1).strip()
                am = _ANCHOR_SUFFIX_RE.search(raw_title)
                if am:
                    current_key = am.group(1).strip()
                    current_title = _ANCHOR_SUFFIX_RE.sub("", raw_title).strip()
                else:
                    current_title = raw_title
                    current_key = _slugify_heading(raw_title)
                current_buf = [line]
                continue

        if current_key:
            current_buf.append(line)

    if current_key:
        sections.append((current_key, current_title, current_buf))

    seen: dict[str, int] = {}
    out: list[tuple[str, str, str]] = []
    for key, title, buf in sections:
        count = seen.get(key, 0) + 1
        seen[key] = count
        unique_key = key if count == 1 else f"{key}-{count}"
        out.append((unique_key, title, "\n".join(buf).strip()))
    return out


class DocumentAuditStore:
    """Thread- and process-safe SQLite WAL store for resource metadata, locks, and hash-chained edits."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=5000")
        con.execute("PRAGMA foreign_keys=ON")
        if not self._initialized:
            self._init_schema(con)
            self._initialized = True
        return con

    def _init_schema(self, con: sqlite3.Connection) -> None:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS resource_meta (
                resource_type TEXT NOT NULL,
                resource_key TEXT NOT NULL,
                parent_key TEXT NOT NULL DEFAULT '',
                office_id TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                content_sha256 TEXT NOT NULL DEFAULT '',
                created_at_utc TEXT NOT NULL,
                created_by TEXT NOT NULL DEFAULT '',
                updated_at_utc TEXT NOT NULL,
                updated_by TEXT NOT NULL DEFAULT '',
                revision INTEGER NOT NULL DEFAULT 0,
                edit_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (resource_type, resource_key)
            );
            CREATE INDEX IF NOT EXISTS idx_resource_meta_parent
                ON resource_meta (resource_type, parent_key);
            CREATE INDEX IF NOT EXISTS idx_resource_meta_office
                ON resource_meta (office_id, resource_type);

            CREATE TABLE IF NOT EXISTS resource_locks (
                resource_key TEXT PRIMARY KEY,
                holder_email TEXT NOT NULL,
                acquired_at_utc TEXT NOT NULL,
                expires_at_epoch REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS audit_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                resource_type TEXT NOT NULL,
                resource_key TEXT NOT NULL,
                office_id TEXT NOT NULL DEFAULT '',
                action TEXT NOT NULL,
                actor_email TEXT NOT NULL,
                actor_role TEXT NOT NULL,
                created_at_utc TEXT NOT NULL,
                prev_content_sha256 TEXT NOT NULL DEFAULT '',
                content_sha256 TEXT NOT NULL DEFAULT '',
                byte_length INTEGER NOT NULL DEFAULT 0,
                summary TEXT NOT NULL DEFAULT '',
                prev_event_sha256 TEXT NOT NULL,
                event_sha256 TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_audit_events_resource
                ON audit_events (resource_key, id DESC);

            CREATE TABLE IF NOT EXISTS cycle_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                page_path TEXT NOT NULL,
                cycle_label TEXT NOT NULL,
                office_id TEXT NOT NULL DEFAULT '',
                template_revision INTEGER NOT NULL DEFAULT 0,
                template_sha256 TEXT NOT NULL DEFAULT '',
                checklist_count INTEGER NOT NULL DEFAULT 0,
                frappe_ticket_id TEXT NOT NULL,
                frappe_ticket_url TEXT NOT NULL,
                started_by TEXT NOT NULL,
                started_at_utc TEXT NOT NULL,
                UNIQUE(page_path, cycle_label)
            );
            CREATE INDEX IF NOT EXISTS idx_cycle_runs_page
                ON cycle_runs (page_path, id DESC);
            """
        )

    def _format_meta_row(self, row: sqlite3.Row, *, include_actor: bool) -> dict[str, object]:
        return {
            "resource_type": str(row["resource_type"]),
            "resource_key": str(row["resource_key"]),
            "office_id": str(row["office_id"]),
            "title": str(row["title"]),
            "created_at_utc": str(row["created_at_utc"]),
            "created_by": str(row["created_by"]) if include_actor else "",
            "updated_at_utc": str(row["updated_at_utc"]),
            "updated_by": str(row["updated_by"]) if include_actor else "",
            "revision": int(row["revision"]),
            "edit_count": int(row["edit_count"]),
        }

    def get_resource_bundle(
        self,
        page_path: str,
        *,
        include_actor: bool = True,
        source_file: Path | None = None,
    ) -> tuple[dict[str, object] | None, dict[str, dict[str, object]]]:
        """Return `(page_meta, section_meta_by_key)` for `page_path`."""
        with self._lock:
            con = self._connect()
            try:
                page_row = con.execute(
                    "SELECT * FROM resource_meta WHERE resource_type = 'page' AND resource_key = ?",
                    (page_path,),
                ).fetchone()
                sec_rows = con.execute(
                    "SELECT * FROM resource_meta WHERE resource_type = 'section' AND parent_key = ?",
                    (page_path,),
                ).fetchall()
            finally:
                con.close()

        page_meta: dict[str, object] | None = None
        if page_row is not None:
            page_meta = self._format_meta_row(page_row, include_actor=include_actor)
        elif source_file is not None and source_file.is_file():
            mtime_iso = datetime.fromtimestamp(source_file.stat().st_mtime, tz=UTC).isoformat(timespec="seconds")
            page_meta = {
                "resource_type": "page",
                "resource_key": page_path,
                "office_id": "",
                "title": "",
                "created_at_utc": mtime_iso,
                "created_by": "",
                "updated_at_utc": "",
                "updated_by": "",
                "revision": 0,
                "edit_count": 0,
            }

        sections: dict[str, dict[str, object]] = {}
        for row in sec_rows:
            rkey = str(row["resource_key"])
            local_key = rkey.split("#", 1)[1] if "#" in rkey else rkey
            sections[local_key] = self._format_meta_row(row, include_actor=include_actor)
        return page_meta, sections

    def get_lock_status(
        self,
        resource_key: str,
        actor: str,
        *,
        now_epoch: float | None = None,
        include_actor: bool = True,
        source_file: Path | None = None,
    ) -> dict[str, object]:
        """Return active lock state, monotonic revision, and subtle page/section timestamps."""
        ts = time.time() if now_epoch is None else now_epoch
        norm_actor = actor.strip().lower()
        with self._lock:
            con = self._connect()
            try:
                con.execute("BEGIN IMMEDIATE")
                row = con.execute(
                    "SELECT holder_email, expires_at_epoch FROM resource_locks WHERE resource_key = ?",
                    (resource_key,),
                ).fetchone()
                if row is not None and float(row["expires_at_epoch"]) <= ts:
                    con.execute("DELETE FROM resource_locks WHERE resource_key = ?", (resource_key,))
                    row = None
                rev_row = con.execute(
                    "SELECT revision FROM resource_meta WHERE resource_type = 'page' AND resource_key = ?",
                    (resource_key,),
                ).fetchone()
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
            finally:
                con.close()

        revision = int(rev_row["revision"]) if rev_row is not None else 0
        page_meta, sections = self.get_resource_bundle(
            resource_key,
            include_actor=True,
            source_file=source_file,
        )
        cycle_runs = self.list_cycle_runs(resource_key, limit=3)
        if row is None:
            return {
                "path": resource_key,
                "locked": False,
                "holder": "",
                "is_mine": False,
                "expires_in_s": 0,
                "revision": revision,
                "page_meta": page_meta,
                "sections": sections,
                "cycle_runs": cycle_runs,
            }
        holder = str(row["holder_email"])
        exp = float(row["expires_at_epoch"])
        return {
            "path": resource_key,
            "locked": True,
            "holder": holder if include_actor else "",
            "is_mine": bool(include_actor and norm_actor and holder.lower() == norm_actor),
            "expires_in_s": max(1, int(exp - ts)),
            "revision": revision,
            "page_meta": page_meta,
            "sections": sections,
            "cycle_runs": cycle_runs,
        }

    def acquire_lock(
        self,
        resource_key: str,
        actor: str,
        *,
        ttl_s: float = 60.0,
        now_epoch: float | None = None,
    ) -> tuple[bool, dict[str, object]]:
        """Acquire or renew an exclusive edit lock on `resource_key`."""
        ts = time.time() if now_epoch is None else now_epoch
        norm_actor = (actor or "editor").strip().lower()
        now_iso = _utc_now_iso()
        with self._lock:
            con = self._connect()
            try:
                con.execute("BEGIN IMMEDIATE")
                row = con.execute(
                    "SELECT holder_email, expires_at_epoch FROM resource_locks WHERE resource_key = ?",
                    (resource_key,),
                ).fetchone()
                rev_row = con.execute(
                    "SELECT revision FROM resource_meta WHERE resource_type = 'page' AND resource_key = ?",
                    (resource_key,),
                ).fetchone()
                revision = int(rev_row["revision"]) if rev_row is not None else 0
                if row is not None and float(row["expires_at_epoch"]) <= ts:
                    con.execute("DELETE FROM resource_locks WHERE resource_key = ?", (resource_key,))
                    row = None
                if row is not None and str(row["holder_email"]).lower() != norm_actor:
                    holder = str(row["holder_email"])
                    exp = float(row["expires_at_epoch"])
                    con.execute("COMMIT")
                    return False, {
                        "path": resource_key,
                        "locked": True,
                        "holder": holder,
                        "is_mine": False,
                        "expires_in_s": max(1, int(exp - ts)),
                        "revision": revision,
                        "error": f"Page is currently being edited by {holder}.",
                    }
                exp = ts + max(10.0, ttl_s)
                con.execute(
                    """
                    INSERT INTO resource_locks (resource_key, holder_email, acquired_at_utc, expires_at_epoch)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(resource_key) DO UPDATE SET
                        holder_email = excluded.holder_email,
                        expires_at_epoch = excluded.expires_at_epoch
                    """,
                    (resource_key, norm_actor, now_iso, exp),
                )
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
            finally:
                con.close()

        return True, {
            "path": resource_key,
            "locked": True,
            "holder": norm_actor,
            "is_mine": True,
            "expires_in_s": max(1, int(exp - ts)),
            "revision": revision,
        }

    def release_lock(self, resource_key: str, actor: str, *, force: bool = False) -> dict[str, object]:
        """Release `resource_key` edit lock if owned by `actor` (or any holder when `force=True`)."""
        norm_actor = (actor or "").strip().lower()
        released = False
        with self._lock:
            con = self._connect()
            try:
                con.execute("BEGIN IMMEDIATE")
                row = con.execute(
                    "SELECT holder_email FROM resource_locks WHERE resource_key = ?",
                    (resource_key,),
                ).fetchone()
                rev_row = con.execute(
                    "SELECT revision FROM resource_meta WHERE resource_type = 'page' AND resource_key = ?",
                    (resource_key,),
                ).fetchone()
                revision = int(rev_row["revision"]) if rev_row is not None else 0
                if row is not None and (force or str(row["holder_email"]).lower() == norm_actor):
                    con.execute("DELETE FROM resource_locks WHERE resource_key = ?", (resource_key,))
                    released = True
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
            finally:
                con.close()
        return {"path": resource_key, "locked": False, "released": released, "revision": revision}

    def clear_locks(self) -> None:
        """Clear all active locks (used by test fixtures)."""
        with self._lock:
            con = self._connect()
            try:
                con.execute("DELETE FROM resource_locks")
            finally:
                con.close()

    def record_mutation(
        self,
        resource_type: str,
        resource_key: str,
        action: str,
        actor_email: str,
        actor_role: str,
        *,
        parent_key: str = "",
        office_id: str = "",
        title: str = "",
        content: str = "",
        summary: str = "",
        release_actor_lock: bool = False,
        now_utc: datetime | None = None,
    ) -> dict[str, object]:
        """Persist a hash-chained audit event and update resource + per-section timestamps atomically."""
        now_iso = _utc_now_iso(now_utc)
        norm_actor = (actor_email or actor_role or "editor").strip().lower()
        content_hash = _sha256_text(content) if content else ""
        byte_len = len(content.encode("utf-8")) if content else 0

        with self._lock:
            con = self._connect()
            try:
                con.execute("BEGIN IMMEDIATE")
                prev_meta = con.execute(
                    "SELECT * FROM resource_meta WHERE resource_type = ? AND resource_key = ?",
                    (resource_type, resource_key),
                ).fetchone()
                prev_content_hash = str(prev_meta["content_sha256"]) if prev_meta is not None else ""

                if action.startswith("delete"):
                    con.execute(
                        "DELETE FROM resource_meta WHERE resource_type = ? AND resource_key = ?",
                        (resource_type, resource_key),
                    )
                    if resource_type == "page":
                        con.execute(
                            "DELETE FROM resource_meta WHERE resource_type = 'section' AND parent_key = ?",
                            (resource_key,),
                        )
                    elif resource_type == "tab":
                        prefix = f"{resource_key}/%"
                        con.execute(
                            "DELETE FROM resource_meta WHERE resource_type IN ('page', 'section') AND resource_key LIKE ?",
                            (prefix,),
                        )
                    new_rev = int(prev_meta["revision"]) + 1 if prev_meta is not None else 1
                else:
                    if prev_meta is None:
                        created_at = now_iso
                        created_by = norm_actor
                        new_rev = 1
                        new_edits = 0 if action.startswith("create") else 1
                        updated_at = "" if action.startswith("create") else now_iso
                        updated_by = "" if action.startswith("create") else norm_actor
                    else:
                        created_at = str(prev_meta["created_at_utc"])
                        created_by = str(prev_meta["created_by"])
                        new_rev = int(prev_meta["revision"]) + 1
                        new_edits = int(prev_meta["edit_count"]) + 1
                        updated_at = now_iso
                        updated_by = norm_actor
                    con.execute(
                        """
                        INSERT INTO resource_meta (
                            resource_type, resource_key, parent_key, office_id, title,
                            content_sha256, created_at_utc, created_by, updated_at_utc, updated_by,
                            revision, edit_count
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(resource_type, resource_key) DO UPDATE SET
                            parent_key = excluded.parent_key,
                            office_id = excluded.office_id,
                            title = COALESCE(NULLIF(excluded.title, ''), resource_meta.title),
                            content_sha256 = excluded.content_sha256,
                            updated_at_utc = excluded.updated_at_utc,
                            updated_by = excluded.updated_by,
                            revision = excluded.revision,
                            edit_count = excluded.edit_count
                        """,
                        (
                            resource_type,
                            resource_key,
                            parent_key,
                            office_id,
                            title,
                            content_hash,
                            created_at,
                            created_by,
                            updated_at,
                            updated_by,
                            new_rev,
                            new_edits,
                        ),
                    )

                    if resource_type == "page" and content:
                        self._sync_page_sections(
                            con,
                            page_path=resource_key,
                            office_id=office_id,
                            content=content,
                            actor_email=norm_actor,
                            now_iso=now_iso,
                            is_initial_page_create=action.startswith("create"),
                        )

                if release_actor_lock:
                    lrow = con.execute(
                        "SELECT holder_email FROM resource_locks WHERE resource_key = ?",
                        (resource_key,),
                    ).fetchone()
                    if lrow is not None and str(lrow["holder_email"]).lower() == norm_actor:
                        con.execute("DELETE FROM resource_locks WHERE resource_key = ?", (resource_key,))

                last_ev = con.execute("SELECT event_sha256 FROM audit_events ORDER BY id DESC LIMIT 1").fetchone()
                prev_ev_hash = str(last_ev["event_sha256"]) if last_ev is not None else "GENESIS"
                event_payload: dict[str, object] = {
                    "action": action,
                    "actor_email": norm_actor,
                    "actor_role": actor_role,
                    "byte_length": byte_len,
                    "content_sha256": content_hash,
                    "created_at_utc": now_iso,
                    "office_id": office_id,
                    "prev_content_sha256": prev_content_hash,
                    "prev_event_sha256": prev_ev_hash,
                    "resource_key": resource_key,
                    "resource_type": resource_type,
                    "summary": summary,
                }
                ev_hash = _audit_ledger.canonical_entry_hash(event_payload)
                con.execute(
                    """
                    INSERT INTO audit_events (
                        resource_type, resource_key, office_id, action, actor_email, actor_role,
                        created_at_utc, prev_content_sha256, content_sha256, byte_length, summary,
                        prev_event_sha256, event_sha256
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        resource_type,
                        resource_key,
                        office_id,
                        action,
                        norm_actor,
                        actor_role,
                        now_iso,
                        prev_content_hash,
                        content_hash,
                        byte_len,
                        summary,
                        prev_ev_hash,
                        ev_hash,
                    ),
                )
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
            finally:
                con.close()

        return {
            "resource_type": resource_type,
            "resource_key": resource_key,
            "action": action,
            "revision": new_rev,
            "created_at_utc": now_iso,
            "event_sha256": ev_hash,
        }

    def _sync_page_sections(
        self,
        con: sqlite3.Connection,
        *,
        page_path: str,
        office_id: str,
        content: str,
        actor_email: str,
        now_iso: str,
        is_initial_page_create: bool,
    ) -> None:
        existing_rows = con.execute(
            "SELECT * FROM resource_meta WHERE resource_type = 'section' AND parent_key = ?",
            (page_path,),
        ).fetchall()
        existing_map = {str(r["resource_key"]): r for r in existing_rows}
        parsed = parse_markdown_sections(content)
        active_keys: set[str] = set()

        for sec_key, sec_title, sec_body in parsed:
            full_key = f"{page_path}#{sec_key}"
            active_keys.add(full_key)
            sec_hash = _sha256_text(sec_body)
            prev = existing_map.get(full_key)
            if prev is None:
                con.execute(
                    """
                    INSERT INTO resource_meta (
                        resource_type, resource_key, parent_key, office_id, title,
                        content_sha256, created_at_utc, created_by, updated_at_utc, updated_by,
                        revision, edit_count
                    ) VALUES ('section', ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        full_key,
                        page_path,
                        office_id,
                        sec_title,
                        sec_hash,
                        now_iso,
                        actor_email,
                        "" if is_initial_page_create else now_iso,
                        "" if is_initial_page_create else actor_email,
                        0 if is_initial_page_create else 1,
                    ),
                )
            elif str(prev["content_sha256"]) != sec_hash:
                con.execute(
                    """
                    UPDATE resource_meta
                    SET title = ?, content_sha256 = ?, updated_at_utc = ?, updated_by = ?,
                        revision = revision + 1, edit_count = edit_count + 1
                    WHERE resource_type = 'section' AND resource_key = ?
                    """,
                    (sec_title, sec_hash, now_iso, actor_email, full_key),
                )

        stale_keys = set(existing_map.keys()) - active_keys
        for stale in stale_keys:
            con.execute(
                "DELETE FROM resource_meta WHERE resource_type = 'section' AND resource_key = ?",
                (stale,),
            )

    def list_audit_events(
        self,
        resource_key: str | None = None,
        *,
        office_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        """List recent Cookbook audit events optionally filtered by `resource_key` or `office_id`."""
        clauses: list[str] = []
        params: list[object] = []
        if resource_key:
            clauses.append("resource_key = ?")
            params.append(resource_key)
        if office_id:
            clauses.append("office_id = ?")
            params.append(office_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(limit, 500)))
        with self._lock:
            con = self._connect()
            try:
                rows = con.execute(
                    f"SELECT * FROM audit_events {where_sql} ORDER BY id DESC LIMIT ?",
                    params,
                ).fetchall()
            finally:
                con.close()
        return [dict(r) for r in rows]

    def verify_chain(self) -> tuple[bool, int]:
        """Verify tamper-evident SHA-256/SHA-384 chaining across all `audit_events`."""
        with self._lock:
            con = self._connect()
            try:
                rows = con.execute("SELECT * FROM audit_events ORDER BY id ASC").fetchall()
            finally:
                con.close()
        expected_prev = "GENESIS"
        count = 0
        for r in rows:
            if str(r["prev_event_sha256"]) != expected_prev:
                return False, count
            payload: dict[str, object] = {
                "action": str(r["action"]),
                "actor_email": str(r["actor_email"]),
                "actor_role": str(r["actor_role"]),
                "byte_length": int(r["byte_length"]),
                "content_sha256": str(r["content_sha256"]),
                "created_at_utc": str(r["created_at_utc"]),
                "office_id": str(r["office_id"]),
                "prev_content_sha256": str(r["prev_content_sha256"]),
                "prev_event_sha256": str(r["prev_event_sha256"]),
                "resource_key": str(r["resource_key"]),
                "resource_type": str(r["resource_type"]),
                "summary": str(r["summary"]),
            }
            ev_sig = str(r["event_sha256"])
            sig_alg = "sha384" if len(ev_sig) == 96 else "sha256"
            if ev_sig != _audit_ledger.canonical_entry_hash(payload, alg=sig_alg):
                return False, count
            expected_prev = ev_sig
            count += 1
        return True, count

    def get_cycle_run(self, page_path: str, cycle_label: str) -> dict[str, object] | None:
        """Return an existing cycle run for `(page_path, cycle_label)` if present."""
        with self._lock:
            con = self._connect()
            try:
                row = con.execute(
                    "SELECT * FROM cycle_runs WHERE page_path = ? AND lower(cycle_label) = lower(?)",
                    (page_path, cycle_label.strip()),
                ).fetchone()
            finally:
                con.close()
        return dict(row) if row is not None else None

    def list_cycle_runs(self, page_path: str | None = None, *, limit: int = 10) -> list[dict[str, object]]:
        """List recent Cookbook SOP/Onboarding cycle runs optionally scoped to `page_path`."""
        lim = max(1, min(limit, 100))
        with self._lock:
            con = self._connect()
            try:
                if page_path:
                    rows = con.execute(
                        "SELECT * FROM cycle_runs WHERE page_path = ? ORDER BY id DESC LIMIT ?",
                        (page_path, lim),
                    ).fetchall()
                else:
                    rows = con.execute(
                        "SELECT * FROM cycle_runs ORDER BY id DESC LIMIT ?",
                        (lim,),
                    ).fetchall()
            finally:
                con.close()
        return [dict(r) for r in rows]

    def record_cycle_run(
        self,
        page_path: str,
        cycle_label: str,
        *,
        template_revision: int,
        template_sha256: str,
        checklist_count: int,
        frappe_ticket_id: str,
        frappe_ticket_url: str,
        actor_email: str,
        actor_role: str,
        office_id: str = "",
        now_utc: datetime | None = None,
    ) -> dict[str, object]:
        """Record an audited per-cycle Kanban execution run pinned to the Cookbook template SHA-256."""
        now_iso = _utc_now_iso(now_utc)
        norm_actor = (actor_email or actor_role or "editor").strip().lower()
        clean_cycle = cycle_label.strip()
        resource_key = f"{page_path}@{clean_cycle}"
        summary = (
            f"Started cycle run '{clean_cycle}' for '{page_path}' "
            f"(rev={template_revision}, items={checklist_count}, ticket={frappe_ticket_id})"
        )
        with self._lock:
            con = self._connect()
            try:
                con.execute("BEGIN IMMEDIATE")
                con.execute(
                    """
                    INSERT INTO cycle_runs (
                        page_path, cycle_label, office_id, template_revision, template_sha256,
                        checklist_count, frappe_ticket_id, frappe_ticket_url, started_by, started_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(page_path, cycle_label) DO UPDATE SET
                        frappe_ticket_id = excluded.frappe_ticket_id,
                        frappe_ticket_url = excluded.frappe_ticket_url
                    """,
                    (
                        page_path,
                        clean_cycle,
                        office_id,
                        template_revision,
                        template_sha256,
                        checklist_count,
                        frappe_ticket_id,
                        frappe_ticket_url,
                        norm_actor,
                        now_iso,
                    ),
                )
                last_ev = con.execute("SELECT event_sha256 FROM audit_events ORDER BY id DESC LIMIT 1").fetchone()
                prev_ev_hash = str(last_ev["event_sha256"]) if last_ev is not None else "GENESIS"
                event_payload: dict[str, object] = {
                    "action": "start_cycle_run",
                    "actor_email": norm_actor,
                    "actor_role": actor_role,
                    "byte_length": checklist_count,
                    "content_sha256": template_sha256,
                    "created_at_utc": now_iso,
                    "office_id": office_id,
                    "prev_content_sha256": "",
                    "prev_event_sha256": prev_ev_hash,
                    "resource_key": resource_key,
                    "resource_type": "cycle_run",
                    "summary": summary,
                }
                ev_hash = _audit_ledger.canonical_entry_hash(event_payload)
                con.execute(
                    """
                    INSERT INTO audit_events (
                        resource_type, resource_key, office_id, action, actor_email, actor_role,
                        created_at_utc, prev_content_sha256, content_sha256, byte_length, summary,
                        prev_event_sha256, event_sha256
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "cycle_run",
                        resource_key,
                        office_id,
                        "start_cycle_run",
                        norm_actor,
                        actor_role,
                        now_iso,
                        "",
                        template_sha256,
                        checklist_count,
                        summary,
                        prev_ev_hash,
                        ev_hash,
                    ),
                )
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
            finally:
                con.close()
        return {
            "page_path": page_path,
            "cycle_label": clean_cycle,
            "template_revision": template_revision,
            "template_sha256": template_sha256,
            "checklist_count": checklist_count,
            "frappe_ticket_id": frappe_ticket_id,
            "frappe_ticket_url": frappe_ticket_url,
            "started_by": norm_actor,
            "started_at_utc": now_iso,
            "event_sha256": ev_hash,
        }
