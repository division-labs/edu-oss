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

# Regex patterns for Markdown structure parsing (headings, explicit anchors, code fences, task lists).
_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
_ANCHOR_SUFFIX_RE = re.compile(r"\s*\{#([a-zA-Z0-9_-]+)\}\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_CHECKLIST_RE = re.compile(r"^\s*[-*]\s+\[([ xX])\]\s+(.+?)\s*$")


def extract_markdown_checklist_items(markdown_text: str) -> list[dict[str, object]]:
    """Extract non-fenced Markdown task-list items (`- [ ]` / `- [x]`) with owning section titles.

    Args:
        markdown_text: Raw Markdown source text for a Cookbook SOP or onboarding page.

    Returns:
        Ordered list of ``{"section": str, "checked": bool, "text": str}`` dictionaries.
    """
    # Track active code-fence delimiters so example checklists inside ``` blocks are ignored.
    in_fence = False
    fence_char = ""
    current_section = "Checklist"
    items: list[dict[str, object]] = []
    # Scan every Markdown line sequentially, skipping fenced code examples.
    for line in markdown_text.splitlines():
        fm = _FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)[0]
            # Toggle fence state only when matching opening/closing delimiter characters.
            if not in_fence:
                in_fence = True
                fence_char = marker
            # Exit fenced mode when the closing delimiter matches the opening fence character.
            elif marker == fence_char:
                in_fence = False
                fence_char = ""
            # Skip delimiter lines themselves.
            continue
        if in_fence:
            continue
        # Record the nearest enclosing H2 heading so Frappe cycle tickets group steps cleanly.
        hm = _HEADING_RE.match(line)
        if hm:
            current_section = _ANCHOR_SUFFIX_RE.sub("", hm.group(1).strip()).strip() or "Checklist"
            continue
        # Match GitHub-flavored task-list syntax (`- [ ]` or `- [x]`).
        cm = _CHECKLIST_RE.match(line)
        if cm:
            items.append(
                {
                    # Capture enclosing section, checked boolean, and trimmed task label.
                    "section": current_section,
                    "checked": cm.group(1).lower() == "x",
                    "text": cm.group(2).strip(),
                }
            )
    return items


def _utc_now_iso(now_utc: datetime | None = None) -> str:
    """Return an ISO-8601 UTC timestamp string at second precision.

    Args:
        now_utc: Optional datetime override for deterministic unit tests.

    Returns:
        Second-precision ISO-8601 UTC string (e.g., ``2026-04-01T12:00:00+00:00``).
    """
    # Always normalize timestamps to second-precision ISO-8601 UTC for deterministic hashing.
    dt = datetime.now(UTC) if now_utc is None else now_utc.astimezone(UTC)
    return dt.isoformat(timespec="seconds")


def _sha256_text(text: str) -> str:
    """Return lowercase hexadecimal SHA-256 digest of UTF-8 encoded ``text``.

    Args:
        text: Input string to hash.

    Returns:
        64-character lowercase hex SHA-256 digest.
    """
    # Compute canonical UTF-8 SHA-256 content digest used for change detection and provenance.
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _slugify_heading(title: str) -> str:
    """Convert a Markdown heading into a lowercase URL-safe section slug.

    Args:
        title: Heading text stripped of leading ``##`` markers.

    Returns:
        Hyphenated lowercase slug defaulting to ``"section"`` when empty.
    """
    # Mirror Zensical/JS section-key slugification so backend and frontend keys always align.
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "section"


def parse_markdown_sections(markdown_text: str) -> list[tuple[str, str, str]]:
    """Extract `(section_key, title, normalized_body)` tuples for top-level `##` headings.

    Args:
        markdown_text: Raw Markdown document content.

    Returns:
        Ordered list of ``(unique_section_key, clean_title, normalized_markdown_body)`` tuples.
    """
    # Split Markdown source into lines and initialize fence/section state accumulators.
    lines = markdown_text.splitlines()
    # Ignore `##` lines inside fenced SQL, shell, or Mermaid code blocks.
    in_fence = False
    fence_char = ""
    sections: list[tuple[str, str, list[str]]] = []
    # Track current H2 section key, clean title, and accumulated Markdown lines.
    current_key = ""
    current_title = ""
    current_buf: list[str] = []

    for line in lines:
        # Detect opening/closing fenced code block delimiters before checking headings.
        fm = _FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)[0]
            # Enter fenced state on opening delimiter.
            if not in_fence:
                in_fence = True
                fence_char = marker
            # Close active fence only when the closing marker matches the opener.
            elif marker == fence_char:
                in_fence = False
                fence_char = ""
            # Preserve code-fence lines inside the current section body.
            if current_key:
                current_buf.append(line)
            continue

        # Detect top-level `##` section boundaries outside fenced code blocks.
        if not in_fence:
            hm = _HEADING_RE.match(line)
            if hm:
                # Flush the previous section before starting the new H2 card.
                if current_key:
                    sections.append((current_key, current_title, current_buf))
                raw_title = hm.group(1).strip()
                # Prefer explicit `{#slug}` anchors (e.g., Glossary terms) over generated slugs.
                am = _ANCHOR_SUFFIX_RE.search(raw_title)
                if am:
                    current_key = am.group(1).strip()
                    current_title = _ANCHOR_SUFFIX_RE.sub("", raw_title).strip()
                # Derive slug from heading text when no explicit `{#anchor}` is present.
                else:
                    current_title = raw_title
                    current_key = _slugify_heading(raw_title)
                # Start new section buffer seeded with its heading line.
                current_buf = [line]
                continue

        # Append body lines to the currently open H2 section.
        if current_key:
            current_buf.append(line)

    # Flush the trailing section at EOF.
    if current_key:
        sections.append((current_key, current_title, current_buf))

    # Disambiguate duplicate heading slugs with deterministic numeric suffixes (`slug-2`, etc.).
    seen: dict[str, int] = {}
    out: list[tuple[str, str, str]] = []
    for key, title, buf in sections:
        # Increment occurrence counter per slug to guarantee unique keys across the page.
        count = seen.get(key, 0) + 1
        seen[key] = count
        unique_key = key if count == 1 else f"{key}-{count}"
        # Emit trimmed normalized Markdown body for SHA-256 diffing.
        out.append((unique_key, title, "\n".join(buf).strip()))
    return out


class DocumentAuditStore:
    """Thread- and process-safe SQLite WAL store for resource metadata, locks, and hash-chained edits."""

    def __init__(self, db_path: Path) -> None:
        """Initialize the SQLite WAL audit store bound to ``db_path``.

        Args:
            db_path: Filesystem path to the SQLite database file (created on first use).
        """
        # Guard multi-threaded HTTP handler writes with an in-process lock alongside SQLite WAL.
        self.db_path = db_path
        self._lock = threading.Lock()
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        """Open a configured SQLite WAL connection and ensure schema tables exist.

        Returns:
            Autocommit ``sqlite3.Connection`` with ``sqlite3.Row`` row factory enabled.
        """
        # Open an autocommit connection (`isolation_level=None`) so explicit `BEGIN IMMEDIATE`
        # transactions serialize concurrent writers safely without SQLite lock-upgrade deadlocks.
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        con.row_factory = sqlite3.Row
        # WAL allows concurrent readers (polling `/cookbook-api/lock`) while a writer commits.
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=5000")
        con.execute("PRAGMA foreign_keys=ON")
        # Lazily create tables and indexes once per store instance.
        if not self._initialized:
            self._init_schema(con)
            self._initialized = True
        return con

    def _init_schema(self, con: sqlite3.Connection) -> None:
        """Create idempotent relational tables and indexes for metadata, locks, audit, and cycles.

        Args:
            con: Open SQLite connection to initialize.
        """
        # Unified relational schema:
        # - `resource_meta`: tabs, pages, and per-section (`##`) create/modify/blame/revision state
        # - `resource_locks`: self-expiring exclusive edit leases across concurrent users/workers
        # - `audit_events`: tamper-evident SHA-256/SHA-384 hash-chained edit & cycle-run ledger
        # - `cycle_runs`: idempotent SOP template -> Frappe/Kanban ticket execution records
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
        """Serialize a ``resource_meta`` SQLite row into a JSON-ready dictionary.

        Args:
            row: SQLite row fetched from ``resource_meta``.
            include_actor: Whether to expose ``created_by`` / ``updated_by`` staff emails.

        Returns:
            Normalized metadata dictionary for API responses.
        """
        # Mask staff actor emails when callers request actor-free metadata snapshots.
        return {
            "resource_type": str(row["resource_type"]),
            "resource_key": str(row["resource_key"]),
            "office_id": str(row["office_id"]),
            # Include display title and initial creation provenance.
            "title": str(row["title"]),
            "created_at_utc": str(row["created_at_utc"]),
            "created_by": str(row["created_by"]) if include_actor else "",
            # Include latest modification timestamp, actor blame, and monotonic counters.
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
        """Return `(page_meta, section_meta_by_key)` for `page_path`.

        Args:
            page_path: Relative Markdown page path (e.g., ``runbooks/sop-01-ipeds-fall-enrollment.md``).
            include_actor: Whether to include staff ``created_by`` / ``updated_by`` blame fields.
            source_file: Optional source Markdown path used for initial ``mtime`` fallback.

        Returns:
            Tuple of ``(page_meta_or_none, sections_by_local_key)``.
        """
        # Query page-level and per-section metadata rows atomically under the store lock.
        with self._lock:
            con = self._connect()
            try:
                # Fetch page-level metadata row matching `page_path`.
                page_row = con.execute(
                    "SELECT * FROM resource_meta WHERE resource_type = 'page' AND resource_key = ?",
                    (page_path,),
                ).fetchone()
                # Fetch all child `##` section metadata rows belonging to `page_path`.
                sec_rows = con.execute(
                    "SELECT * FROM resource_meta WHERE resource_type = 'section' AND parent_key = ?",
                    (page_path,),
                ).fetchall()
            # Always close SQLite handle cleanly.
            finally:
                con.close()

        # Fall back to source file mtime for seeded built-in pages that have not yet been edited via UI.
        page_meta: dict[str, object] | None = None
        if page_row is not None:
            page_meta = self._format_meta_row(page_row, include_actor=include_actor)
        elif source_file is not None and source_file.is_file():
            # Synthesize baseline page metadata from filesystem modification timestamp.
            mtime_iso = datetime.fromtimestamp(source_file.stat().st_mtime, tz=UTC).isoformat(timespec="seconds")
            # Build default unedited page metadata dictionary.
            page_meta = {
                "resource_type": "page",
                "resource_key": page_path,
                "office_id": "",
                # Seed empty edit fields so unmodified built-in pages display created date only.
                "title": "",
                "created_at_utc": mtime_iso,
                "created_by": "",
                # Leave modification timestamps blank and revision counters at zero until first edit.
                "updated_at_utc": "",
                "updated_by": "",
                "revision": 0,
                "edit_count": 0,
            }

        # Strip the leading `<page_path>#` prefix so frontend cards can index directly by `data-section-key`.
        sections: dict[str, dict[str, object]] = {}
        for row in sec_rows:
            rkey = str(row["resource_key"])
            local_key = rkey.split("#", 1)[1] if "#" in rkey else rkey
            # Map each section key to its serialized metadata dictionary.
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
        """Return active lock state, monotonic revision, and subtle page/section timestamps.

        Args:
            resource_key: Relative Markdown page path to inspect.
            actor: Caller email or role identifier used for ``is_mine`` evaluation.
            now_epoch: Optional epoch seconds override for deterministic expiration tests.
            include_actor: Whether to expose active lock holder email (editors only).
            source_file: Optional source Markdown file for baseline ``mtime`` fallback.

        Returns:
            Dictionary describing lock state, revision, page/section metadata, and recent cycle runs.
        """
        # Resolve comparison timestamp and normalize caller identity before opening SQLite.
        ts = time.time() if now_epoch is None else now_epoch
        norm_actor = actor.strip().lower()
        with self._lock:
            con = self._connect()
            try:
                # Lazily prune expired leases inside an atomic write transaction so crashed tabs self-heal.
                con.execute("BEGIN IMMEDIATE")
                # Fetch active lock record (if any) for `resource_key`.
                row = con.execute(
                    "SELECT holder_email, expires_at_epoch FROM resource_locks WHERE resource_key = ?",
                    (resource_key,),
                ).fetchone()
                # Delete expired lock row immediately so another editor can claim the page.
                if row is not None and float(row["expires_at_epoch"]) <= ts:
                    con.execute("DELETE FROM resource_locks WHERE resource_key = ?", (resource_key,))
                    row = None
                # Read current page revision counter for client-side stale-view refresh detection.
                rev_row = con.execute(
                    "SELECT revision FROM resource_meta WHERE resource_type = 'page' AND resource_key = ?",
                    (resource_key,),
                ).fetchone()
                # Commit atomic lease pruning and revision read.
                con.execute("COMMIT")
            except Exception:
                # Roll back cleanly on unexpected SQLite errors before closing connection.
                con.execute("ROLLBACK")
                raise
            finally:
                con.close()

        # Bundle subtle page/section timestamps and recent cycle runs in the same response to avoid extra polls.
        revision = int(rev_row["revision"]) if rev_row is not None else 0
        # Load page + per-section metadata bundle using source file mtime fallback.
        page_meta, sections = self.get_resource_bundle(
            resource_key,
            include_actor=True,
            source_file=source_file,
        )
        # Fetch up to 3 most recent per-cycle Kanban runs for the header status pill.
        cycle_runs = self.list_cycle_runs(resource_key, limit=3)
        if row is None:
            return {
                # Report unlocked status with zero TTL alongside fresh page/section metadata.
                "path": resource_key,
                "locked": False,
                "holder": "",
                # Include revision, subtle timestamps, and recent SOP cycle runs.
                "is_mine": False,
                "expires_in_s": 0,
                "revision": revision,
                # Attach hydrated page metadata, section map, and cycle run list.
                "page_meta": page_meta,
                "sections": sections,
                "cycle_runs": cycle_runs,
            }
        # Expose active lock holder email only to authorized editors (`include_actor=True`).
        holder = str(row["holder_email"])
        exp = float(row["expires_at_epoch"])
        return {
            # Report active lease state with masked/unmasked holder based on `include_actor`.
            "path": resource_key,
            "locked": True,
            "holder": holder if include_actor else "",
            # Compute ownership flag, remaining seconds, and current page revision.
            "is_mine": bool(include_actor and norm_actor and holder.lower() == norm_actor),
            "expires_in_s": max(1, int(exp - ts)),
            "revision": revision,
            # Attach hydrated page metadata, section map, and cycle run list.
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
        """Acquire or renew an exclusive edit lock on `resource_key`.

        Args:
            resource_key: Relative Markdown page path to lock.
            actor: Editor email or role claiming the exclusive lease.
            ttl_s: Requested lease duration in seconds (enforced minimum 10s).
            now_epoch: Optional epoch seconds override for deterministic tests.

        Returns:
            Tuple of ``(acquired_bool, lock_status_payload)``.
        """
        # Resolve current clock, normalized editor identity, and ISO acquisition timestamp.
        ts = time.time() if now_epoch is None else now_epoch
        norm_actor = (actor or "editor").strip().lower()
        now_iso = _utc_now_iso()
        # Acquire write lock and run atomic `BEGIN IMMEDIATE` lease check/upsert.
        with self._lock:
            con = self._connect()
            try:
                # Atomically check, prune expired leases, and upsert the caller's lease.
                con.execute("BEGIN IMMEDIATE")
                # Fetch current lock row if held.
                row = con.execute(
                    "SELECT holder_email, expires_at_epoch FROM resource_locks WHERE resource_key = ?",
                    (resource_key,),
                ).fetchone()
                # Read current revision so client tracks edits occurring prior to lock acquisition.
                rev_row = con.execute(
                    "SELECT revision FROM resource_meta WHERE resource_type = 'page' AND resource_key = ?",
                    (resource_key,),
                ).fetchone()
                # Clear expired lease rows before evaluating contention.
                revision = int(rev_row["revision"]) if rev_row is not None else 0
                if row is not None and float(row["expires_at_epoch"]) <= ts:
                    con.execute("DELETE FROM resource_locks WHERE resource_key = ?", (resource_key,))
                    row = None
                # Reject concurrent acquisition by a different editor (caller surfaces HTTP 423 Locked).
                if row is not None and str(row["holder_email"]).lower() != norm_actor:
                    holder = str(row["holder_email"])
                    exp = float(row["expires_at_epoch"])
                    con.execute("COMMIT")
                    # Return contention payload identifying active lock holder and remaining TTL.
                    return False, {
                        "path": resource_key,
                        "locked": True,
                        "holder": holder,
                        # Signal non-ownership alongside remaining lease seconds and error message.
                        "is_mine": False,
                        "expires_in_s": max(1, int(exp - ts)),
                        "revision": revision,
                        "error": f"Page is currently being edited by {holder}.",
                    }
                # Enforce a 10s floor so aggressive config overrides cannot prematurely drop active editors.
                exp = ts + max(10.0, ttl_s)
                con.execute(
                    """
                    INSERT INTO resource_locks (resource_key, holder_email, acquired_at_utc, expires_at_epoch)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(resource_key) DO UPDATE SET
                        holder_email = excluded.holder_email,
                        expires_at_epoch = excluded.expires_at_epoch
                    """,
                    # Bind resource key, lease holder email, acquisition timestamp, and expiry epoch.
                    (resource_key, norm_actor, now_iso, exp),
                )
                # Commit updated lease atomically before releasing connection.
                con.execute("COMMIT")
            except Exception:
                # Roll back aborted lease transaction cleanly.
                con.execute("ROLLBACK")
                raise
            finally:
                con.close()

        # Return acquired lease confirmation with remaining TTL and revision number.
        return True, {
            "path": resource_key,
            "locked": True,
            "holder": norm_actor,
            # Confirm caller owns the active lease.
            "is_mine": True,
            "expires_in_s": max(1, int(exp - ts)),
            "revision": revision,
        }

    def release_lock(self, resource_key: str, actor: str, *, force: bool = False) -> dict[str, object]:
        """Release `resource_key` edit lock if owned by `actor` (or any holder when `force=True`).

        Args:
            resource_key: Relative Markdown page path to unlock.
            actor: Caller email or role attempting to release the lease.
            force: When ``True`` (Admin only), release regardless of lock owner.

        Returns:
            Dictionary reporting ``locked=False``, ``released`` boolean, and current ``revision``.
        """
        # Normalize caller identity and open an atomic write transaction to inspect and clear lock.
        norm_actor = (actor or "").strip().lower()
        released = False
        with self._lock:
            con = self._connect()
            try:
                # Start write transaction to prevent races between ownership check and delete.
                con.execute("BEGIN IMMEDIATE")
                # Fetch active lock holder for `resource_key`.
                row = con.execute(
                    "SELECT holder_email FROM resource_locks WHERE resource_key = ?",
                    (resource_key,),
                ).fetchone()
                # Fetch current revision so unlocking clients stay synchronized.
                rev_row = con.execute(
                    "SELECT revision FROM resource_meta WHERE resource_type = 'page' AND resource_key = ?",
                    (resource_key,),
                ).fetchone()
                # Default revision to 0 when the page has never been edited via UI.
                revision = int(rev_row["revision"]) if rev_row is not None else 0
                # Only the current lock owner (or an explicit admin force-unlock) may clear the lease.
                if row is not None and (force or str(row["holder_email"]).lower() == norm_actor):
                    con.execute("DELETE FROM resource_locks WHERE resource_key = ?", (resource_key,))
                    released = True
                # Commit lock release atomically.
                con.execute("COMMIT")
            except Exception:
                # Roll back on unexpected database error before propagating.
                con.execute("ROLLBACK")
                raise
            # Always close SQLite handle cleanly before returning payload.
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
        """Persist a hash-chained audit event and update resource + per-section timestamps atomically.

        Args:
            resource_type: Resource kind (``"tab"``, ``"page"``, or ``"section"``).
            resource_key: Unique slug or relative path identifying the resource.
            action: Mutation verb (``"create"``, ``"edit"``, ``"reset"``, ``"delete"``, etc.).
            actor_email: Staff email initiating the mutation.
            actor_role: Verified caller RBAC role.
            parent_key: Optional enclosing tab/page key.
            office_id: Optional institutional office workspace slug.
            title: Optional display title of the resource.
            content: Optional Markdown body used for SHA-256 hashing and per-section diffing.
            summary: Human-readable audit log summary.
            release_actor_lock: When ``True``, atomically release the caller's edit lock on commit.
            now_utc: Optional UTC datetime override for deterministic unit tests.

        Returns:
            Dictionary containing ``resource_type``, ``resource_key``, ``action``, ``revision``,
            ``created_at_utc``, and chained ``event_sha256``.
        """
        # Normalize timestamp, actor identity, and content SHA-256 digest before starting SQLite transaction.
        now_iso = _utc_now_iso(now_utc)
        norm_actor = (actor_email or actor_role or "editor").strip().lower()
        content_hash = _sha256_text(content) if content else ""
        byte_len = len(content.encode("utf-8")) if content else 0

        # Serialize write transaction across threads and worker processes via `BEGIN IMMEDIATE`.
        with self._lock:
            con = self._connect()
            try:
                con.execute("BEGIN IMMEDIATE")
                # Fetch prior metadata row (if any) to preserve creation provenance and prior content hash.
                prev_meta = con.execute(
                    "SELECT * FROM resource_meta WHERE resource_type = ? AND resource_key = ?",
                    (resource_type, resource_key),
                ).fetchone()
                # Record prior content digest (empty string on initial creation).
                prev_content_hash = str(prev_meta["content_sha256"]) if prev_meta is not None else ""

                # Handle deletions by purging resource metadata (cascading child sections/pages)
                # while keeping the immutable audit_events row below for forensic retention.
                if action.startswith("delete"):
                    con.execute(
                        "DELETE FROM resource_meta WHERE resource_type = ? AND resource_key = ?",
                        (resource_type, resource_key),
                    )
                    # Cascade-remove child section metadata when deleting a page.
                    if resource_type == "page":
                        con.execute(
                            "DELETE FROM resource_meta WHERE resource_type = 'section' AND parent_key = ?",
                            (resource_key,),
                        )
                    # Cascade-remove descendant pages and sections when deleting a custom tab.
                    elif resource_type == "tab":
                        # Match all descendant keys prefixed with `<tab_slug>/`.
                        prefix = f"{resource_key}/%"
                        con.execute(
                            "DELETE FROM resource_meta WHERE resource_type IN ('page', 'section') AND resource_key LIKE ?",
                            (prefix,),
                        )
                    # Increment revision monotonically even on delete events.
                    new_rev = int(prev_meta["revision"]) + 1 if prev_meta is not None else 1
                else:
                    # Preserve initial creation provenance on updates; bump revision and edit_count monotonically.
                    if prev_meta is None:
                        created_at = now_iso
                        created_by = norm_actor
                        new_rev = 1
                        # Leave `updated_at` blank on initial creation so UI shows `Created` only.
                        new_edits = 0 if action.startswith("create") else 1
                        updated_at = "" if action.startswith("create") else now_iso
                        updated_by = "" if action.startswith("create") else norm_actor
                    else:
                        # Retain original creator metadata while advancing revision and update blame.
                        created_at = str(prev_meta["created_at_utc"])
                        created_by = str(prev_meta["created_by"])
                        new_rev = int(prev_meta["revision"]) + 1
                        # Advance edit counter and record latest editor blame.
                        new_edits = int(prev_meta["edit_count"]) + 1
                        updated_at = now_iso
                        updated_by = norm_actor
                    # Upsert canonical `resource_meta` row preserving non-empty titles on partial updates.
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
                            # Bind resource identity, owning desk, title, and SHA-256 content digest.
                            resource_type,
                            resource_key,
                            parent_key,
                            office_id,
                            # Bind title, hash, and initial creation provenance.
                            title,
                            content_hash,
                            created_at,
                            created_by,
                            # Bind latest update blame and monotonic revision counters.
                            updated_at,
                            updated_by,
                            new_rev,
                            new_edits,
                        ),
                    )

                    # Diff individual H2 sections so unchanged cards retain their original timestamps.
                    if resource_type == "page" and content:
                        # Synchronize per-section SHA-256 digests within the same SQLite transaction.
                        self._sync_page_sections(
                            con,
                            page_path=resource_key,
                            office_id=office_id,
                            # Pass full Markdown content and editor blame for per-card SHA-256 diffing.
                            content=content,
                            actor_email=norm_actor,
                            now_iso=now_iso,
                            # Mark new sections as unedited on initial page creation.
                            is_initial_page_create=action.startswith("create"),
                        )

                # Release the publisher's page lock atomically inside the same commit so polling viewers refresh cleanly.
                if release_actor_lock:
                    # Query current lock owner inside the write transaction.
                    lrow = con.execute(
                        "SELECT holder_email FROM resource_locks WHERE resource_key = ?",
                        (resource_key,),
                    ).fetchone()
                    # Only clear the active lock if it still belongs to `norm_actor`.
                    if lrow is not None and str(lrow["holder_email"]).lower() == norm_actor:
                        con.execute("DELETE FROM resource_locks WHERE resource_key = ?", (resource_key,))

                # Chain each audit event to the previous row's digest using the shared `audit_ledger` helper.
                last_ev = con.execute("SELECT event_sha256 FROM audit_events ORDER BY id DESC LIMIT 1").fetchone()
                prev_ev_hash = str(last_ev["event_sha256"]) if last_ev is not None else "GENESIS"
                event_payload: dict[str, object] = {
                    # Record verb, verified staff identity, and payload byte size.
                    "action": action,
                    "actor_email": norm_actor,
                    "actor_role": actor_role,
                    "byte_length": byte_len,
                    # Bind new content digest, UTC timestamp, office desk, and previous content hash.
                    "content_sha256": content_hash,
                    "created_at_utc": now_iso,
                    "office_id": office_id,
                    "prev_content_sha256": prev_content_hash,
                    # Bind previous ledger hash, target resource key/type, and summary text.
                    "prev_event_sha256": prev_ev_hash,
                    "resource_key": resource_key,
                    "resource_type": resource_type,
                    "summary": summary,
                }
                # Compute tamper-evident hash chain link using active profile digest algorithm.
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
                        # Bind resource identifiers and mutation actor attributes.
                        resource_type,
                        resource_key,
                        office_id,
                        action,
                        # Bind verified actor email, role, timestamp, and prior content hash.
                        norm_actor,
                        actor_role,
                        now_iso,
                        prev_content_hash,
                        # Bind new content hash, size, summary, and chained ledger hashes.
                        content_hash,
                        byte_len,
                        summary,
                        # Bind predecessor hash and newly computed chain digest.
                        prev_ev_hash,
                        ev_hash,
                    ),
                )
                # Commit metadata, section diff, lock release, and audit event atomically.
                con.execute("COMMIT")
            except Exception:
                # Roll back entire atomic mutation on any SQLite failure.
                con.execute("ROLLBACK")
                raise
            finally:
                con.close()

        # Return concise confirmation dictionary with new revision and chained event hash.
        return {
            "resource_type": resource_type,
            "resource_key": resource_key,
            "action": action,
            # Include monotonic revision, UTC timestamp, and tamper-evident event digest.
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
        """Diff H2 sections in ``content`` against stored hashes so only edited cards update.

        Args:
            con: Active SQLite connection inside an open write transaction.
            page_path: Relative Markdown page path owning the sections.
            office_id: Institutional office workspace slug.
            content: Full Markdown page content.
            actor_email: Normalized staff email performing the mutation.
            now_iso: Second-precision ISO-8601 UTC timestamp.
            is_initial_page_create: Whether this sync accompanies initial page creation.
        """
        # Compare each parsed H2 section's SHA-256 against stored metadata so only edited cards advance.
        existing_rows = con.execute(
            "SELECT * FROM resource_meta WHERE resource_type = 'section' AND parent_key = ?",
            (page_path,),
        ).fetchall()
        # Index existing section rows by composite `<page_path>#<slug>` key.
        existing_map = {str(r["resource_key"]): r for r in existing_rows}
        parsed = parse_markdown_sections(content)
        active_keys: set[str] = set()

        for sec_key, sec_title, sec_body in parsed:
            # Compute composite section key and content hash for change detection.
            full_key = f"{page_path}#{sec_key}"
            active_keys.add(full_key)
            sec_hash = _sha256_text(sec_body)
            # Look up previously recorded hash for this section card.
            prev = existing_map.get(full_key)
            if prev is None:
                # Newly added section: seed created_at_utc; mark updated_at_utc only on edits to existing pages.
                con.execute(
                    """
                    INSERT INTO resource_meta (
                        resource_type, resource_key, parent_key, office_id, title,
                        content_sha256, created_at_utc, created_by, updated_at_utc, updated_by,
                        revision, edit_count
                    ) VALUES ('section', ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        # Bind composite section key, owning page, office desk, and heading title.
                        full_key,
                        page_path,
                        office_id,
                        sec_title,
                        # Bind content hash and creation provenance.
                        sec_hash,
                        now_iso,
                        actor_email,
                        # Populate modification blame only when adding a section to an existing page.
                        "" if is_initial_page_create else now_iso,
                        "" if is_initial_page_create else actor_email,
                        0 if is_initial_page_create else 1,
                    ),
                )
            elif str(prev["content_sha256"]) != sec_hash:
                # Section body changed: update blame, timestamp, revision, and edit_count.
                con.execute(
                    """
                    UPDATE resource_meta
                    SET title = ?, content_sha256 = ?, updated_at_utc = ?, updated_by = ?,
                        revision = revision + 1, edit_count = edit_count + 1
                    WHERE resource_type = 'section' AND resource_key = ?
                    """,
                    (sec_title, sec_hash, now_iso, actor_email, full_key),
                )

        # Remove metadata rows for headings that were deleted from the Markdown page.
        stale_keys = set(existing_map.keys()) - active_keys
        for stale in stale_keys:
            # Purge each deleted H2 heading row from `resource_meta`.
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
        """List recent Cookbook audit events optionally filtered by `resource_key` or `office_id`.

        Args:
            resource_key: Optional exact resource key filter.
            office_id: Optional institutional office desk filter.
            limit: Maximum number of most-recent rows to return (clamped to ``1..500``).

        Returns:
            List of serialized ``audit_events`` row dictionaries ordered newest-first.
        """
        # Build parameterized WHERE clauses safely (zero raw string interpolation of user inputs).
        clauses: list[str] = []
        params: list[object] = []
        # Apply optional exact `resource_key` filter when provided.
        if resource_key:
            clauses.append("resource_key = ?")
            params.append(resource_key)
        # Apply optional office filter when callers inspect a specific institutional desk.
        if office_id:
            clauses.append("office_id = ?")
            params.append(office_id)
        # Assemble WHERE clause and clamp caller-supplied row limit safely.
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(limit, 500)))
        with self._lock:
            con = self._connect()
            try:
                # Execute parameterized reverse-chronological query over `audit_events`.
                rows = con.execute(
                    f"SELECT * FROM audit_events {where_sql} ORDER BY id DESC LIMIT ?",
                    params,
                ).fetchall()
            # Always close SQLite handle before serializing rows.
            finally:
                con.close()
        return [dict(r) for r in rows]

    def verify_chain(self) -> tuple[bool, int]:
        """Verify tamper-evident SHA-256/SHA-384 chaining across all `audit_events`.

        Returns:
            Tuple of ``(chain_is_valid, verified_event_count)``.
        """
        # Load all ledger rows in insertion order under the store lock.
        with self._lock:
            con = self._connect()
            try:
                rows = con.execute("SELECT * FROM audit_events ORDER BY id ASC").fetchall()
            finally:
                con.close()
        # Walk events in strict insertion order from GENESIS, recomputing each canonical digest.
        expected_prev = "GENESIS"
        count = 0
        for r in rows:
            # Fail closed immediately if any row's predecessor hash diverges from chain state.
            if str(r["prev_event_sha256"]) != expected_prev:
                return False, count
            payload: dict[str, object] = {
                # Reconstruct canonical payload fields in exact signing schema.
                "action": str(r["action"]),
                "actor_email": str(r["actor_email"]),
                "actor_role": str(r["actor_role"]),
                "byte_length": int(r["byte_length"]),
                # Reconstruct content digest, timestamp, office, and predecessor content hash.
                "content_sha256": str(r["content_sha256"]),
                "created_at_utc": str(r["created_at_utc"]),
                "office_id": str(r["office_id"]),
                "prev_content_sha256": str(r["prev_content_sha256"]),
                # Reconstruct predecessor event hash, target identifiers, and summary.
                "prev_event_sha256": str(r["prev_event_sha256"]),
                "resource_key": str(r["resource_key"]),
                "resource_type": str(r["resource_type"]),
                "summary": str(r["summary"]),
            }
            # Detect SHA-384 (96 hex chars) vs SHA-256 (64 hex chars) to support PQC profile upgrades seamlessly.
            ev_sig = str(r["event_sha256"])
            sig_alg = "sha384" if len(ev_sig) == 96 else "sha256"
            if ev_sig != _audit_ledger.canonical_entry_hash(payload, alg=sig_alg):
                return False, count
            # Advance chain cursor and verified event counter.
            expected_prev = ev_sig
            count += 1
        return True, count

    def get_cycle_run(self, page_path: str, cycle_label: str) -> dict[str, object] | None:
        """Return an existing cycle run for `(page_path, cycle_label)` if present.

        Args:
            page_path: Relative Markdown path of the Cookbook SOP template.
            cycle_label: Institutional planning cycle identifier (case-insensitive).

        Returns:
            Matching ``cycle_runs`` row dictionary, or ``None`` if not yet started.
        """
        # Case-insensitive cycle lookup prevents duplicate Kanban tickets for `IP-FY27` vs `ip-fy27`.
        with self._lock:
            con = self._connect()
            try:
                # Query unique `(page_path, lower(cycle_label))` pair safely via bound parameters.
                row = con.execute(
                    "SELECT * FROM cycle_runs WHERE page_path = ? AND lower(cycle_label) = lower(?)",
                    (page_path, cycle_label.strip()),
                ).fetchone()
            # Close SQLite connection cleanly before returning row dictionary.
            finally:
                con.close()
        return dict(row) if row is not None else None

    def list_cycle_runs(self, page_path: str | None = None, *, limit: int = 10) -> list[dict[str, object]]:
        """List recent Cookbook SOP/Onboarding cycle runs optionally scoped to `page_path`.

        Args:
            page_path: Optional Cookbook page path filter; lists across all pages when ``None``.
            limit: Maximum rows returned (clamped to ``1..100``).

        Returns:
            List of ``cycle_runs`` dictionaries ordered newest-first.
        """
        # Clamp requested limit before querying `cycle_runs` under the store lock.
        lim = max(1, min(limit, 100))
        with self._lock:
            con = self._connect()
            try:
                # Scope query to a single Cookbook page when `page_path` is provided.
                if page_path:
                    # Fetch most recent cycle runs for `page_path`.
                    rows = con.execute(
                        "SELECT * FROM cycle_runs WHERE page_path = ? ORDER BY id DESC LIMIT ?",
                        (page_path, lim),
                    ).fetchall()
                else:
                    # Otherwise return recent cycle runs across all Cookbook templates.
                    rows = con.execute(
                        "SELECT * FROM cycle_runs ORDER BY id DESC LIMIT ?",
                        (lim,),
                    ).fetchall()
            # Always close SQLite handle cleanly.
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
        """Record an audited per-cycle Kanban execution run pinned to the Cookbook template SHA-256.

        Args:
            page_path: Relative Markdown path of the Cookbook SOP template.
            cycle_label: Institutional planning cycle identifier.
            template_revision: Monotonic SQLite revision of the SOP template.
            template_sha256: Exact SHA-256 digest of the SOP template Markdown.
            checklist_count: Number of extracted checklist items instantiated.
            frappe_ticket_id: Newly created Frappe Helpdesk ticket identifier.
            frappe_ticket_url: Public Helpdesk URL for the cycle ticket.
            actor_email: Staff email initiating the cycle run.
            actor_role: Verified caller RBAC role.
            office_id: Optional institutional office workspace slug.
            now_utc: Optional UTC datetime override for deterministic unit tests.

        Returns:
            Dictionary summarizing the recorded cycle run and chained ``event_sha256``.
        """
        # Pin the exact SOP template revision & SHA-256 inside both `cycle_runs` and `audit_events`
        # so accreditation auditors can verify which pre-approved checklist version backed a cycle.
        now_iso = _utc_now_iso(now_utc)
        norm_actor = (actor_email or actor_role or "editor").strip().lower()
        clean_cycle = cycle_label.strip()
        resource_key = f"{page_path}@{clean_cycle}"
        # Build human-readable provenance summary embedding template revision, item count, and ticket ID.
        summary = (
            f"Started cycle run '{clean_cycle}' for '{page_path}' "
            f"(rev={template_revision}, items={checklist_count}, ticket={frappe_ticket_id})"
        )
        # Open serialized SQLite write transaction for atomic cycle + audit persistence.
        with self._lock:
            con = self._connect()
            try:
                # Commit both the cycle_runs record and its hash-chained audit event atomically.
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
                        # Bind template path, cycle label, office, and pinned revision/digest.
                        page_path,
                        clean_cycle,
                        office_id,
                        template_revision,
                        # Bind template SHA-256, item count, and Frappe ticket reference.
                        template_sha256,
                        checklist_count,
                        frappe_ticket_id,
                        frappe_ticket_url,
                        # Bind initiating staff identity and UTC start timestamp.
                        norm_actor,
                        now_iso,
                    ),
                )
                # Read latest ledger digest to chain the `start_cycle_run` audit row.
                last_ev = con.execute("SELECT event_sha256 FROM audit_events ORDER BY id DESC LIMIT 1").fetchone()
                prev_ev_hash = str(last_ev["event_sha256"]) if last_ev is not None else "GENESIS"
                event_payload: dict[str, object] = {
                    # Record `start_cycle_run` verb, staff identity, and checklist step count.
                    "action": "start_cycle_run",
                    "actor_email": norm_actor,
                    "actor_role": actor_role,
                    "byte_length": checklist_count,
                    # Pin exact template SHA-256, UTC timestamp, and optional office desk.
                    "content_sha256": template_sha256,
                    "created_at_utc": now_iso,
                    "office_id": office_id,
                    "prev_content_sha256": "",
                    # Chain to previous ledger entry and bind `<page_path>@<cycle>` resource key.
                    "prev_event_sha256": prev_ev_hash,
                    "resource_key": resource_key,
                    "resource_type": "cycle_run",
                    "summary": summary,
                }
                # Sign canonical cycle-run audit event via shared `audit_ledger` helper.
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
                        # Bind `cycle_run` resource metadata and initiating staff identity.
                        "cycle_run",
                        resource_key,
                        office_id,
                        "start_cycle_run",
                        # Bind actor email, role, timestamp, and blank prior content digest.
                        norm_actor,
                        actor_role,
                        now_iso,
                        "",
                        # Bind template SHA-256, checklist count, summary, and chained hashes.
                        template_sha256,
                        checklist_count,
                        summary,
                        # Bind predecessor hash and newly computed chain digest.
                        prev_ev_hash,
                        ev_hash,
                    ),
                )
                # Commit cycle record and chained audit entry atomically.
                con.execute("COMMIT")
            except Exception:
                # Roll back entire transaction on SQLite write error.
                con.execute("ROLLBACK")
                raise
            finally:
                con.close()
        # Return full cycle-run confirmation including chained `event_sha256`.
        return {
            "page_path": page_path,
            "cycle_label": clean_cycle,
            "template_revision": template_revision,
            # Include pinned SHA-256, step count, and Frappe Helpdesk ticket links.
            "template_sha256": template_sha256,
            "checklist_count": checklist_count,
            "frappe_ticket_id": frappe_ticket_id,
            "frappe_ticket_url": frappe_ticket_url,
            # Include initiating staff email, UTC start timestamp, and audit digest.
            "started_by": norm_actor,
            "started_at_utc": now_iso,
            "event_sha256": ev_hash,
        }
