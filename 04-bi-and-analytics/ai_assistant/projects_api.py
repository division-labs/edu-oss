"""UI-agnostic `/projects-api/*` REST handlers and Frappe/Cookbook/Calendar synergy bridge (#301)."""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qs, unquote, urlparse

import duckdb
from eduoss.core.clients import connect_duckdb
from pydantic import ValidationError
import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
_TICKETING_DIR = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
if _TICKETING_DIR not in sys.path:
    sys.path.insert(0, _TICKETING_DIR)

import cookbook_audit_store as _cookbook_audit_store
import projects_store as _projects_store
from eduoss.contracts.api import EffortScaleConfig, ReportWindowKind, format_validation_error
from eduoss.core.logging import log_event

_CHECKLIST_LINE_RE = re.compile(r"^(\s*(?:[-*]|\d+\.)\s+\[)([ xX])(\]\s+)(.+?)\s*$")
_DEFAULT_OFFICES: tuple[dict[str, str], ...] = (
    {"office_id": "all", "display_name": "All Offices"},
    {"office_id": "ir", "display_name": "Institutional Research"},
)


class _ProjectsRequestHandler(Protocol):
    """Minimal HTTP request handler protocol required by Projects API route dispatchers."""
    path: str
    headers: Any

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        status: int = HTTPStatus.OK,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        """Write raw response bytes with content type, status code, and optional headers.

        Args:
            body: Encoded response payload bytes.
            content_type: MIME content-type header value.
            status: HTTP status code (default `200 OK`).
            extra_headers: Optional additional response headers.
        """
        ...

    def _resolve_user_email(self) -> str: ...


@dataclass(frozen=True)
class ProjectsContext:
    """Explicit dependency container for `/projects/` & `/projects-api/*` handlers."""

    store: _projects_store.ProjectsStore
    cookbook_store: _cookbook_audit_store.DocumentAuditStore
    cookbook_source_dir: Path
    cookbook_edit_lock: threading.Lock
    bi_duckdb_path: Path
    frappe_url: str
    frappe_public_origin: str
    cookbook_public_url: str
    calendar_provider: Callable[[], dict[str, object]]
    logger: logging.Logger
    projects_ui_renderer: Callable[..., str] | None = None
    rbac_level_resolver: Callable[[str, str], str] | None = None


def _is_gitops_locked() -> bool:
    return os.getenv("EDUOSS_STATE_MODE", "ui_managed").strip().lower() == "gitops_locked"


def resolve_projects_access_level(ctx: ProjectsContext, email: str, role: str) -> str:
    """Resolve effective `/projects/` console access (`none`, `read`, `write_trigger`, or `admin`).

    Args:
        ctx: Shared Projects runtime context carrying optional custom RBAC policy hooks.
        email: Authenticated campus user email address.
        role: Primary platform role assigned by the identity proxy.

    Returns:
        Normalized access tier string governing read, mutation, and admin capabilities.
    """
    # Prefer a configured campus RBAC resolver when present so policy overrides work dynamically.
    if ctx.rbac_level_resolver is not None:
        lvl = str(ctx.rbac_level_resolver(email, role) or "none").strip().lower()
        if lvl in {"none", "read", "write_trigger", "admin"}:
            return lvl
    # Allow built-in platform admin unconditionally; resolve other callers via persisted RBAC store.
    if role == "admin":
        return "admin"
    try:
        from eduoss.authz.store import DEFAULT_RBAC_DB_PATH, RbacPolicyStore

        # Query the on-disk RBAC store when present to determine effective Projects console level.
        if DEFAULT_RBAC_DB_PATH.is_file():
            eff = RbacPolicyStore(DEFAULT_RBAC_DB_PATH).resolve_access_for_caller(email=email, role=role)
            # Extract and validate the resolved Projects console tier before returning.
            lvl = str(getattr(eff.permissions.consoles, "projects", "none") or "none").strip().lower()
            if lvl in {"none", "read", "write_trigger", "admin"}:
                return lvl
    except (OSError, ValueError, RuntimeError):
        # Fail closed to `"none"` if RBAC lookup raises an I/O or validation error.
        pass
    return "none"


def load_configured_offices() -> list[dict[str, str]]:
    """Load modular multi-office desks from `EDUOSS_OFFICES_JSON` (reusing `OfficeWorkspaceSpec`).

    Returns:
        Ordered list of office selector dictionaries containing `office_id` and `display_name`.
    """
    # Always start with the cross-campus aggregate view and deduplicate configured offices.
    out = [{"office_id": "all", "display_name": "All Offices"}]
    seen = {"all"}
    raw = os.getenv("EDUOSS_OFFICES_JSON", "").strip()
    # Parse optional JSON office descriptors from the environment while ignoring malformed entries.
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                # Inspect each JSON object and ignore non-dict placeholder entries.
                for item in parsed:
                    if not isinstance(item, dict):
                        continue
                    # Normalize each office slug and preserve first-seen display labels.
                    oid = str(item.get("office_id") or "").strip().lower()
                    name = str(item.get("display_name") or oid.upper()).strip()
                    if oid and oid not in seen:
                        # Register the unique desk so duplicate office IDs never crowd the selector.
                        seen.add(oid)
                        out.append({"office_id": oid, "display_name": name})
        except ValueError:
            pass
    # Guarantee Institutional Research exists as a default desk when no custom offices are declared.
    if len(out) == 1:
        out.append({"office_id": "ir", "display_name": "Institutional Research"})
    return out


def _safe_cookbook_file(source_dir: Path, rel_path: str) -> Path | None:
    # Reject empty strings, parent-directory traversals, and non-Markdown file targets.
    """Resolve a relative Cookbook Markdown path while blocking directory traversal escapes.

    Args:
        source_dir: Root directory containing Cookbook Markdown documentation pages.
        rel_path: User-supplied or link-stored relative path to a Markdown file.

    Returns:
        Resolved absolute `Path` inside `source_dir`, or `None` if invalid or outside root.
    """
    clean = rel_path.strip().lstrip("/")
    if not clean or ".." in Path(clean).parts or not clean.endswith(".md"):
        return None
    # Verify the resolved symlink-expanded target remains strictly underneath the Cookbook root.
    root = source_dir.resolve()
    cand = (root / clean).resolve()
    try:
        cand.relative_to(root)
    except ValueError:
        # Reject any symlink or path resolution that escapes the Cookbook root directory.
        return None
    return cand


def parse_cookbook_checklist(source_dir: Path, rel_path: str) -> list[dict[str, Any]]:
    """Extract `- [ ]` and `- [x]` checklist items with 0-based indices from a Cookbook Markdown file.

    Args:
        source_dir: Root directory containing Cookbook Markdown sources.
        rel_path: Relative path to the target SOP or runbook Markdown page.

    Returns:
        List of parsed checklist item dictionaries with `index`, `line_no`, `checked`, `text`, and `path`.
    """
    # Guard against missing or unsafe paths before opening the Markdown document.
    target = _safe_cookbook_file(source_dir, rel_path)
    if target is None or not target.is_file():
        return []
    items: list[dict[str, Any]] = []
    # Track fenced code blocks so sample Markdown snippets are never misread as actionable steps.
    in_fence = False
    idx = 0
    for line_no, raw_line in enumerate(target.read_text(encoding="utf-8").splitlines(), start=1):
        # Toggle fence tracking whenever a triple-backtick code block starts or ends.
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        # Skip lines inside fenced blocks and match bullet or numbered Markdown task checkboxes.
        if in_fence:
            continue
        m = _CHECKLIST_LINE_RE.match(raw_line)
        # Emit a structured checklist record when the line matches Markdown checkbox syntax.
        if m:
            items.append(
                {
                    # Capture sequential index and source line number for per-Epic state overrides.
                    "index": idx,
                    "line_no": line_no,
                    "checked": m.group(2).lower() == "x",
                    # Preserve clean step text and source file path for display and auditing.
                    "text": m.group(4).strip(),
                    "path": rel_path,
                }
            )
            idx += 1
    return items


def _resolve_allowed_offices(headers: Mapping[str, str], role: str) -> set[str] | None:
    """Return authorized office slugs from verified proxy headers, or `None` for unrestricted access.

    Args:
        headers: Incoming HTTP request headers forwarded by the reverse proxy.
        role: Effective platform role of the authenticated caller.

    Returns:
        Set of permitted lowercase office slugs, or `None` when the user may view all offices.
    """
    # Platform administrators can always inspect and manage every campus office desk.
    if role == "admin":
        return None
    # Read the proxy-injected office scope header and treat empty or `all` as unrestricted.
    raw = str(headers.get("X-Eduoss-Cookbook-Offices") or "").strip().lower()
    if not raw or raw == "all":
        return None
    # Split comma-delimited office claims and treat an explicit `all` token as unrestricted.
    parts = {tok.strip() for tok in raw.split(",") if tok.strip()}
    return None if ("all" in parts or not parts) else parts


def _sync_frappe_ticket_epic_id(frappe_url: str, ticket_ids: list[str], epic_id: str) -> None:
    """Perform best-effort two-way sync of `custom_epic_id` on Frappe `HD Ticket` records.

    Args:
        frappe_url: Internal base URL of the Frappe Helpdesk server.
        ticket_ids: Frappe ticket identifiers to attach or detach.
        epic_id: Target Projects Epic slug, or an empty string to unlink cleanly.
    """
    # Exit quietly when no tickets are supplied or Frappe synchronization is disabled.
    if not ticket_ids or not frappe_url or os.getenv("EDUOSS_DISABLE_FRAPPE_SYNC", "").strip().lower() in {"1", "true", "yes"}:
        return
    try:
        # Lazily import the shared Frappe client so lakehouse-only deployments remain decoupled.
        from frappe_client import SharedFrappeClient, resolve_frappe_secret

        user = os.getenv("FRAPPE_USER", "Administrator")
        pwd = resolve_frappe_secret("FRAPPE_PASSWORD", "admin")
        client = SharedFrappeClient(frappe_url, user, pwd, timeout=3)
        # Update each remote ticket while skipping local offline placeholder identifiers.
        for tid in ticket_ids:
            if str(tid).startswith("LOCAL-"):
                continue
            # Issue a short-timeout PUT updating only the `custom_epic_id` foreign key field.
            client.session.put(
                f"{client.base_url}/api/resource/HD Ticket/{tid}",
                json={"custom_epic_id": epic_id},
                timeout=3,
            )
    # Swallow transient network or auth errors so Projects UI workflows never block on Frappe.
    except (requests.RequestException, OSError, ValueError, ImportError):
        return


from eduoss.core.urls import resolve_service_url


def _resolve_public_url(origin: str, raw_url: str, fallback_path: str, *, service: str = "helpdesk") -> str:
    """Resolve relative console links through the shared `resolve_service_url` helper."""
    candidate = (raw_url or "").strip() or fallback_path
    return resolve_service_url(service, candidate, fallback_origin=origin)


def _browser_origin(public_origin: str) -> str:
    """Return an empty origin for reverse-proxied URLs so links stay portable across hostnames.

    Args:
        public_origin: Configured public origin URL for a companion campus service.

    Returns:
        Trimmed localhost origin when running directly on loopback, otherwise an empty string.
    """
    # Keep explicit localhost ports during local development while using same-origin relative paths in production.
    cleaned = (public_origin or "").strip().rstrip("/")
    if cleaned.startswith(("http://127.0.0.1:", "http://localhost:")):
        return cleaned
    return ""


def _resolve_platform_link_url(link_type: str, raw_url: str) -> str:
    """Resolve platform links via the shared `scripts.service_urls.resolve_service_url` single source of truth."""
    return resolve_service_url(link_type, raw_url)


def _resolve_sop_checklist_items(
    cookbook_source_dir: Path,
    rel_path: str,
    sop_id: str = "",
) -> list[dict[str, Any]]:
    """Return checklist items from Cookbook Markdown checkboxes, falling back to `sop_specs.yaml` steps.

    Args:
        cookbook_source_dir: Root directory containing Cookbook Markdown runbooks.
        rel_path: Relative Markdown path bound to the Epic or SOP.
        sop_id: Optional canonical SOP identifier used when no Markdown checkboxes exist.

    Returns:
        Ordered list of checklist item dictionaries ready for UI rendering and SQLite overrides.
    """
    # Prefer live checkboxes parsed directly from the Cookbook Markdown page when present.
    items = parse_cookbook_checklist(cookbook_source_dir, rel_path)
    if items:
        return items
    # Fall back to the declarative SOP catalog so structured runbooks still expose actionable steps.
    norm_id = sop_id.strip().upper()
    catalog = _projects_store.load_sop_catalog()
    matched = next(
        (
            sp
            # Match either by normalized canonical SOP ID or exact Cookbook output path.
            for sp in catalog
            if (norm_id and str(sp.get("id") or "").upper() == norm_id)
            or (rel_path and str(sp.get("output_path") or "").strip() == rel_path.strip())
        ),
        None,
    )
    # Return empty when neither Markdown checkboxes nor a declarative SOP spec match.
    if matched is None:
        return []
    # Convert declarative SOP steps into the same checklist schema used by Markdown task lists.
    return [
        {
            "index": idx,
            "line_no": idx + 1,
            # Default catalog-derived steps to unchecked until overridden in SQLite.
            "checked": False,
            "text": f"{st.get('step_id', '')}: {st.get('title', '')}".strip(": "),
        }
        for idx, st in enumerate(matched.get("steps") or [])
    ]


def _build_enriched_sop_catalog(ctx: ProjectsContext) -> list[dict[str, Any]]:
    """Combine `sop_specs.yaml` runbooks with auto-discovered custom Cookbook checklist pages.

    Args:
        ctx: Shared Projects runtime context providing Cookbook paths and public URLs.

    Returns:
        Unified SOP catalog list with resolved Cookbook URLs and preview step metadata.
    """
    # Derive a browser-safe Cookbook origin and track already-indexed paths to prevent duplicates.
    browser_cb_origin = _browser_origin(
        ctx.cookbook_public_url[: -len("/cookbook")] if ctx.cookbook_public_url.endswith("/cookbook") else ctx.cookbook_public_url
    )
    catalog: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    # First ingest canonical runbooks defined in `sop_specs.yaml` with deep links to Cookbook pages.
    for sp in _projects_store.load_sop_catalog():
        rel = str(sp.get("output_path") or "").strip()
        if rel:
            seen_paths.add(rel)
        # Strip the `.md` suffix to align with MkDocs clean-URL routing in the Cookbook.
        slug = rel[:-3] if rel.endswith(".md") else rel
        catalog.append(
            {
                **sp,
                "source": "sop_spec",
                # Resolve the browser link through shared service tokens for reverse-proxy portability.
                "cookbook_url": resolve_service_url(
                    "cookbook_page",
                    f"/cookbook/{slug}/" if slug else "/cookbook/",
                    fallback_origin=browser_cb_origin,
                ),
            }
        )
    # Next scan the local Cookbook tree for practitioner-authored runbooks containing checkboxes.
    if ctx.cookbook_source_dir.is_dir():
        for md in sorted(ctx.cookbook_source_dir.rglob("*.md")):
            if md.name.startswith("_"):
                continue
            # Skip pages already loaded from `sop_specs.yaml` to avoid duplicate catalog cards.
            rel = md.relative_to(ctx.cookbook_source_dir).as_posix()
            if rel in seen_paths:
                continue
            # Inspect the directory prefix and front-matter header to recognize custom SOP pages.
            top_dir = rel.split("/", 1)[0].lower() if "/" in rel else ""
            raw_head = ""
            try:
                raw_head = md.read_text(encoding="utf-8", errors="ignore")[:1200]
            # Ignore unreadable files without failing catalog discovery for other campus pages.
            except OSError:
                continue
            # Skip non-SOP documentation pages or runbooks that lack executable checklist items.
            is_sop_dir = top_dir in {"runbooks", "sops", "onboarding", "cycles"}
            has_sop_meta = "sop_id:" in raw_head
            if not (is_sop_dir or has_sop_meta):
                continue
            # Only surface pages that contain at least one actionable Markdown task checkbox.
            checks = parse_cookbook_checklist(ctx.cookbook_source_dir, rel)
            if not checks:
                continue
            # Derive a human-readable runbook title from the leading H1 heading or filename stem.
            seen_paths.add(rel)
            title = md.stem.replace("-", " ").replace("_", " ").title()
            for line in raw_head.splitlines()[:25]:
                # Stop at the first top-level Markdown heading to capture the author's exact title.
                if line.startswith("# "):
                    title = line[2:].strip()
                    break
            # Append the discovered custom SOP entry using the shared catalog contract.
            slug = rel[:-3] if rel.endswith(".md") else rel
            catalog.append(
                {
                    "id": "",
                    # Populate path, title, and concise subtitle for the SOP Cycles launcher grid.
                    "output_path": rel,
                    "title": title,
                    "brief": f"Campus Cookbook checklist ({rel})",
                    # Default campus-authored checklists to the core IR analytics queue and medium priority.
                    "owner": "Campus Cookbook",
                    "cadence": "On demand / Recurring",
                    "frappe_queue": "ir-core-analytics",
                    "priority": "Medium",
                    # Include up to 12 preview steps and a browser-safe link to the source runbook.
                    "step_count": len(checks),
                    "steps": [{"step_id": f"#{c['index'] + 1}", "title": str(c["text"])[:80]} for c in checks[:12]],
                    "source": "cookbook_custom",
                    "cookbook_url": resolve_service_url("cookbook_page", f"/cookbook/{slug}/", fallback_origin=browser_cb_origin),
                }
            )
    # Return the combined list of declarative and custom Cookbook SOP runbooks.
    return catalog


def toggle_cookbook_checklist_item(
    ctx: ProjectsContext,
    epic_id: str,
    rel_path: str,
    item_index: int,
    *,
    checked: bool,
    actor_email: str,
    actor_role: str,
) -> list[dict[str, Any]]:
    """Toggle an Epic-scoped SOP checklist item in SQLite so Cookbook templates stay reusable.

    Args:
        ctx: Shared Projects runtime context containing the store and Cookbook directory.
        epic_id: Identifier of the Epic whose cycle checklist state is being updated.
        rel_path: Relative Cookbook Markdown path bound to the Epic.
        item_index: Zero-based index of the checklist item to toggle.
        checked: Desired completion boolean for the checklist step.
        actor_email: Authenticated user email recorded in the audit ledger.
        actor_role: Authenticated platform role recorded alongside the audit entry.

    Returns:
        Updated list of checklist items reflecting all persisted SQLite overrides for the Epic.
    """
    # Resolve the authoritative base checklist items and validate the requested index bounds.
    epic = ctx.store.get_epic(epic_id)
    sop_id = str(epic.get("sop_id") or "") if epic else ""
    base_items = _resolve_sop_checklist_items(ctx.cookbook_source_dir, rel_path, sop_id=sop_id)
    # Raise a clear error if the linked Cookbook page is missing or contains no checkboxes.
    if not base_items:
        raise FileNotFoundError(f"Cookbook page {rel_path!r} not found or has no checklist items.")
    # Guard against stale client indices before persisting the per-Epic completion override.
    if item_index < 0 or item_index >= len(base_items):
        raise IndexError(f"Checklist item index {item_index} out of range for {rel_path!r}.")
    item_text = str(base_items[item_index]["text"])
    # Write the toggled completion state to the per-Epic SQLite override table.
    ctx.store.set_checklist_item_state(
        epic_id,
        rel_path,
        # Record the toggled checkbox state along with actor attribution in SQLite.
        item_index,
        checked=checked,
        item_text=item_text,
        # Store actor identity and role so checklist changes remain audit-traceable.
        actor_email=actor_email,
        actor_role=actor_role,
    )
    # Rehydrate the full checklist with all stored overrides applied for immediate UI refresh.
    overrides = ctx.store.get_checklist_overrides(epic_id, rel_path)
    return [
        {**it, "checked": overrides.get(int(it["index"]), bool(it["checked"]))}
        for it in base_items
    ]


def _fetch_frappe_tickets_live(frappe_url: str) -> list[dict[str, Any]]:
    """Fetch live Frappe `HD Ticket` rows, returning an empty list when Helpdesk is offline.

    Args:
        frappe_url: Internal base URL of the Frappe Helpdesk instance.

    Returns:
        List of Frappe `HD Ticket` field dictionaries, or `[]` if unreachable or disabled.
    """
    # Short-circuit immediately when Helpdesk integration is disabled or unconfigured.
    if not frappe_url or os.getenv("EDUOSS_DISABLE_FRAPPE_SYNC", "").strip().lower() in {"1", "true", "yes"}:
        return []
    try:
        # Lazily import the shared Frappe REST client and resolve service credentials.
        from frappe_client import SharedFrappeClient, resolve_frappe_secret

        user = os.getenv("FRAPPE_USER", "Administrator")
        pwd = resolve_frappe_secret("FRAPPE_PASSWORD", "admin")
        client = SharedFrappeClient(frappe_url, user, pwd, timeout=3)
        # Request standard Helpdesk metadata alongside custom Epic scheduling and effort fields.
        fields = [
            "name",
            "subject",
            # Include status and priority for Kanban badge rendering and progress rollups.
            "status",
            "priority",
            # Queue routing and lifecycle timestamps power Work Report cycle-time calibration.
            "ticket_type",
            "agent_group",
            "creation",
            "modified",
            # Custom fields anchor tickets back to Projects Epics, Gantt windows, and effort bands.
            "custom_epic_id",
            "custom_start_date",
            "custom_due_date",
            # Effort band and work category enable institutional FTE allocation summaries.
            "custom_effort_band",
            "custom_work_category",
        ]
        # Fetch up to 200 recent tickets within a short timeout to keep Projects snappy.
        return client.list_resource("HD Ticket", fields=fields, limit_page_length=200)
    except (requests.RequestException, OSError, ValueError, ImportError):
        return []


def _create_frappe_linked_ticket(
    frappe_url: str,
    frappe_public_origin: str,
    *,
    epic: dict[str, Any],
    subject: str,
    description: str,
    priority: str,
    ticket_type: str,
    queue: str,
    raised_by: str,
    effort_band: str = "",
) -> tuple[str, str, bool]:
    """Create a pre-tagged `HD Ticket` in Frappe Helpdesk, falling back cleanly if offline.

    Args:
        frappe_url: Internal base URL of the Frappe Helpdesk server.
        frappe_public_origin: Browser-facing origin used to build ticket deep links.
        epic: Parent Projects Epic dictionary supplying dates, category, and identifier.
        subject: Concise ticket title shown in Frappe Helpdesk and Kanban.
        description: Full Markdown or plain-text ticket body including SOP checklist steps.
        priority: Helpdesk priority label such as `Medium` or `High`.
        ticket_type: Frappe ticket classification such as `Ad-Hoc Data Request`.
        queue: Target Helpdesk agent group routing the ticket to the right campus desk.
        raised_by: Authenticated email address of the practitioner initiating the ticket.
        effort_band: Optional effort sizing band copied into `custom_effort_band`.

    Returns:
        Tuple of `(ticket_id, ticket_url, live_synced)` where `live_synced` is `False` on fallback.
    """
    # Attempt live ticket creation whenever Frappe Helpdesk synchronization is enabled.
    if frappe_url and os.getenv("EDUOSS_DISABLE_FRAPPE_SYNC", "").strip().lower() not in {"1", "true", "yes"}:
        try:
            # Authenticate against Frappe using runtime-managed credentials.
            from frappe_client import SharedFrappeClient, resolve_frappe_secret

            user = os.getenv("FRAPPE_USER", "Administrator")
            pwd = resolve_frappe_secret("FRAPPE_PASSWORD", "admin")
            client = SharedFrappeClient(frappe_url, user, pwd, timeout=5)
            # Propagate Epic linkage, schedule window, and work category onto Frappe custom fields.
            extra: dict[str, Any] = {
                "custom_epic_id": epic["epic_id"],
                "custom_start_date": epic.get("start_date") or "",
                # Mirror target completion date and work category for Helpdesk reporting parity.
                "custom_due_date": epic.get("target_end_date") or "",
                "custom_work_category": epic.get("work_category") or "strategic_project",
            }
            # Attach the optional T-shirt or point effort band before creating the remote ticket.
            if effort_band:
                extra["custom_effort_band"] = effort_band
            # Submit the new HD Ticket payload with title and SOP checklist body.
            tid = client.create_ticket(
                subject=subject,
                description=description,
                # Route the ticket to the requested campus queue with caller attribution.
                priority=priority,
                agent_group=queue,
                ticket_type=ticket_type,
                # Attach requester email and custom Epic metadata fields.
                raised_by=raised_by,
                extra=extra,
            )
            # Return the live Frappe identifier and browser-ready Helpdesk ticket link.
            return tid, f"{frappe_public_origin.rstrip('/')}/helpdesk/tickets/{tid}", True
        except (requests.RequestException, OSError, ValueError, ImportError):
            pass
    # Synthesize a deterministic local placeholder ID so planning continues seamlessly offline.
    local_id = f"LOCAL-{epic['epic_id'][:8].upper()}-{abs(hash(subject)) % 9000 + 1000}"
    return local_id, f"{frappe_public_origin.rstrip('/')}/kanban/", False


def _sync_frappe_ticket_dates(frappe_url: str, ticket_ids: list[str], start_date: str, due_date: str) -> None:
    """Sync rescheduled Epic dates onto linked Frappe `HD Ticket` custom date fields.

    Args:
        frappe_url: Internal base URL of the Frappe Helpdesk server.
        ticket_ids: Linked Frappe ticket identifiers to update.
        start_date: Rescheduled ISO-8601 Epic start date (`YYYY-MM-DD`).
        due_date: Rescheduled ISO-8601 Epic target end date (`YYYY-MM-DD`).
    """
    # Skip remote synchronization when no tickets are linked or Frappe sync is turned off.
    if not ticket_ids or not frappe_url or os.getenv("EDUOSS_DISABLE_FRAPPE_SYNC", "").strip().lower() in {"1", "true", "yes"}:
        return
    try:
        # Build a short-timeout Frappe client so Gantt drag interactions stay responsive.
        from frappe_client import SharedFrappeClient, resolve_frappe_secret

        user = os.getenv("FRAPPE_USER", "Administrator")
        pwd = resolve_frappe_secret("FRAPPE_PASSWORD", "admin")
        client = SharedFrappeClient(frappe_url, user, pwd, timeout=3)
        # Push updated schedule bounds to each remote ticket while skipping local placeholders.
        for tid in ticket_ids:
            if str(tid).startswith("LOCAL-"):
                continue
            # Update only the custom date fields on Frappe so ticket status and assignee remain untouched.
            client.session.put(
                f"{client.base_url}/api/resource/HD Ticket/{tid}",
                json={"custom_start_date": start_date, "custom_due_date": due_date},
                timeout=3,
            )
    # Ignore transient remote failures because SQLite remains the authoritative schedule store.
    except (requests.RequestException, OSError, ValueError, ImportError):
        return


def load_calendar_milestones(ctx: ProjectsContext) -> list[dict[str, Any]]:
    """Fetch upcoming and active institutional calendar milestones for Gantt timeline pins.

    Args:
        ctx: Shared Projects runtime context providing the BI DuckDB path and calendar fallback.

    Returns:
        Chronologically sorted, deduplicated list of institutional milestone dictionaries.
    """
    milestones: list[dict[str, Any]] = []
    # Prefer the governed semantic institutional calendar table in DuckDB when available.
    if ctx.bi_duckdb_path.is_file():
        try:
            con = connect_duckdb(ctx.bi_duckdb_path, read_only=True)
            try:
                # Confirm the semantic calendar model has been materialized before querying rows.
                has_tbl = con.execute(
                    "SELECT COUNT(*) FROM information_schema.tables "
                    "WHERE table_schema = 'main_semantic' AND table_name = 'sem_institutional_calendar'"
                ).fetchone()
                # Query dated milestones only after confirming the semantic table exists.
                if has_tbl and int(has_tbl[0]) > 0:
                    # Query up to 40 dated campus milestones in chronological order.
                    rows = con.execute(
                        """
                        SELECT event_name, event_category, CAST(start_date AS VARCHAR),
                               CAST(end_date AS VARCHAR), term_code
                        FROM main_semantic.sem_institutional_calendar
                        WHERE start_date IS NOT NULL
                        ORDER BY start_date
                        LIMIT 40
                        """
                    ).fetchall()
                    # Normalize DuckDB rows into ISO date strings expected by the Gantt renderer.
                    for name, cat, s_dt, e_dt, term in rows:
                        milestones.append(
                            {
                                "name": str(name or ""),
                                "category": str(cat or "Academic"),
                                # Slice timestamps to `YYYY-MM-DD` and fall back to start date when end is null.
                                "start_date": str(s_dt or "")[:10],
                                "end_date": str(e_dt or s_dt or "")[:10],
                                "term_code": str(term or ""),
                            }
                        )
            finally:
                con.close()
        # Reset cleanly on DuckDB lock or schema errors so the calendar provider fallback can run.
        except (duckdb.Error, OSError, ValueError):
            milestones = []

    # Fall back to the runtime calendar provider when DuckDB has no calendar milestones yet.
    if not milestones:
        cal = ctx.calendar_provider()
        # Scan active, upcoming, and quarterly calendar buckets supplied by the portal provider.
        for key in ("active_events", "upcoming_events", "quarter_events"):
            raw = cal.get(key)
            if isinstance(raw, list):
                # Extract normalized milestone dicts from each event bucket with a valid start date.
                for ev in raw:
                    if not isinstance(ev, dict):
                        continue
                    s_dt = str(ev.get("start_date") or ev.get("date") or "")[:10]
                    # Append dated provider events with default Academic category when omitted.
                    if s_dt:
                        milestones.append(
                            {
                                "name": str(ev.get("event_name") or ev.get("name") or "Milestone"),
                                "category": str(ev.get("event_category") or ev.get("category") or "Academic"),
                                # Truncate date strings to ISO calendar day precision for timeline alignment.
                                "start_date": s_dt,
                                "end_date": str(ev.get("end_date") or s_dt)[:10],
                                "term_code": str(ev.get("term_code") or ""),
                            }
                        )
    # Deduplicate by (name, start_date) and ensure at least basic synthetic landmarks when DuckDB is empty.
    dedup: dict[tuple[str, str], dict[str, Any]] = {}
    for m in milestones:
        dedup[(m["name"], m["start_date"])] = m
    # Seed illustrative higher-ed statutory landmarks if both DuckDB and the calendar feed are empty.
    if not dedup:
        today = datetime.now(UTC).date()
        # Define baseline census, IPEDS filing, and survey cooldown sample milestones.
        for name, cat, delta in (
            ("10th-Day Census Freeze", "Statutory", 7),
            ("IPEDS EF / GR Filing Lock", "Statutory", 21),
            ("Campus Survey Cooldown Window", "Survey", 35),
        # Close the synthetic landmark tuple before generating dated entries.
        ):
            # Offset each synthetic landmark from today so new installs show realistic timeline pins.
            d_s = (today + timedelta(days=delta)).isoformat()
            dedup[(name, d_s)] = {
                "name": name,
                "category": cat,
                # Anchor single-day synthetic landmarks to the current academic year code.
                "start_date": d_s,
                "end_date": d_s,
                "term_code": f"AY{today.year}",
            }
    return sorted(dedup.values(), key=lambda x: (x["start_date"], x["name"]))


def _list_available_cookbook_pages(source_dir: Path) -> list[dict[str, str]]:
    """List bindable Cookbook Markdown pages, prioritizing SOPs and runbooks with checklists.

    Args:
        source_dir: Root directory containing Cookbook Markdown files.

    Returns:
        Up to 80 dictionaries containing relative `path` and human-readable `label` values.
    """
    # Return early if the Cookbook documentation directory has not been mounted.
    if not source_dir.is_dir():
        return []
    pages: list[dict[str, str]] = []
    # Walk Markdown files while excluding hidden or partial template files prefixed with `_`.
    for md in sorted(source_dir.rglob("*.md")):
        rel = str(md.relative_to(source_dir)).replace("\\", "/")
        if rel.startswith("_") or "/_" in rel:
            continue
        # Format folder hierarchy with spaced slashes for readable dropdown labels.
        pages.append({"path": rel, "label": rel.removesuffix(".md").replace("/", " / ")})
    return pages[:80]


def _list_statutory_vault_bundles() -> list[dict[str, Any]]:
    """Fetch local MinIO statutory filing vault manifests for compliance link discovery.

    Returns:
        List of vault bundle metadata dictionaries, or an empty list if unavailable.
    """
    try:
        # Lazily import the statutory vault helper so deployments without MinIO stay resilient.
        from eduoss.governance.statutory_vault import DEFAULT_VAULT_MIRROR_DIR, list_vault_bundles

        mirror_dir = Path(os.getenv("EDUOSS_STATUTORY_MIRROR_DIR", str(DEFAULT_VAULT_MIRROR_DIR)))
        # Enumerate archived statutory bundles from the configured mirror directory and bucket.
        return list_vault_bundles(mirror_dir, bucket=os.getenv("MINIO_BUCKET_STATUTORY", "lakehouse-statutory-filings"))
    except (OSError, ValueError, ImportError):
        return []


def _merge_live_and_archived_tickets(live_tickets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Combine live Frappe tickets with cold `archive_itsm.tickets` so live rows take precedence.

    Args:
        live_tickets: Currently active Frappe `HD Ticket` rows fetched from Helpdesk.

    Returns:
        Deduplicated ticket list spanning both live Helpdesk state and archived historical tickets.
    """
    try:
        # Load cold ITSM archive rows used for multi-term Work Report calibration and trends.
        from eduoss.governance.retention import load_archived_tickets_for_work_report

        archived = load_archived_tickets_for_work_report()
    except (OSError, ValueError, ImportError):
        return live_tickets
    # Return live tickets untouched when no archived records exist.
    if not archived:
        return live_tickets
    seen = {str(t.get("name") or "") for t in live_tickets if t.get("name")}
    merged = list(live_tickets)
    # Append only archived tickets not already represented in the live Helpdesk snapshot.
    for row in archived:
        tid = str(row.get("name") or "")
        if tid and tid not in seen:
            # Track added IDs to guard against duplicate historical archive snapshots.
            seen.add(tid)
            merged.append(row)
    return merged


def build_projects_state_payload(
    ctx: ProjectsContext,
    *,
    owner_office: str = "all",
    access_level: str = "read",
    allowed_offices: set[str] | None = None,
) -> dict[str, Any]:
    """Assemble the hydrated `/projects-api/state` payload with live Frappe and Cookbook rollups.

    Args:
        ctx: Shared Projects runtime context containing stores, URLs, and calendar providers.
        owner_office: Requested office desk filter slug (or `all` for cross-campus view).
        access_level: Effective Projects access tier controlling edit flags and ticket link paths.
        allowed_offices: Optional office allowlist enforced by verified proxy headers.

    Returns:
        Complete JSON-serializable state dictionary consumed by the `/projects/` frontend.
    """
    # Seed starter epics on fresh installs and clamp office filters to the caller's authorized desks.
    ctx.store.seed_starter_epics()
    eff_office = owner_office
    if allowed_offices is not None and (eff_office == "all" or eff_office not in allowed_offices):
        eff_office = sorted(allowed_offices)[0]
    # Load matching epics and double-check per-office visibility for scoped campus roles.
    epics = ctx.store.list_epics(owner_office=eff_office)
    if allowed_offices is not None:
        epics = [e for e in epics if not e.get("owner_office") or str(e["owner_office"]).lower() in allowed_offices]
    # Fetch live Helpdesk tickets once and index them by ticket ID and `custom_epic_id`.
    live_tickets = _fetch_frappe_tickets_live(ctx.frappe_url)
    frappe_connected = bool(live_tickets)
    tickets_by_id = {str(t.get("name") or ""): t for t in live_tickets}
    tickets_by_epic: dict[str, list[dict[str, Any]]] = {}
    # Group live tickets by their normalized `custom_epic_id` foreign key for reverse discovery.
    for t in live_tickets:
        ceid = str(t.get("custom_epic_id") or "").strip().lower()
        if ceid:
            tickets_by_epic.setdefault(ceid, []).append(t)

    # Load institutional milestones and identify statutory or census freeze blackout dates.
    milestones = load_calendar_milestones(ctx)
    # Flag statutory, census, and freeze dates so derived effort schedules avoid campus blackouts.
    blackout_dates = {
        m["start_date"]
        for m in milestones
        if any(k in m["category"].lower() for k in ("statutory", "freeze", "census", "blackout"))
    }

    # Resolve role-appropriate ticket route prefixes and browser-safe companion service origins.
    enriched_epics: list[dict[str, Any]] = []
    tkt_prefix = "/helpdesk/tickets" if access_level in {"write_trigger", "admin"} else "/help/my-tickets"
    browser_frappe_origin = _browser_origin(ctx.frappe_public_origin)
    # Strip any trailing `/cookbook` mount segment before building relative browser links.
    browser_cookbook_origin = _browser_origin(
        ctx.cookbook_public_url[: -len("/cookbook")] if ctx.cookbook_public_url.endswith("/cookbook") else ctx.cookbook_public_url
    )
    # Hydrate every Epic with live Helpdesk ticket status, Cookbook checklists, and platform links.
    for ep in epics:
        eid = str(ep["epic_id"])
        linked_tickets: list[dict[str, Any]] = []
        # Track seen ticket IDs alongside hydrated Cookbook runbooks and external tool links.
        seen_tids: set[str] = set()
        cookbook_pages: list[dict[str, Any]] = []
        platform_links: list[dict[str, Any]] = []

        # Partition stored Epic links into Helpdesk tickets, Cookbook SOP pages, and external tools.
        for lk in ep.get("links") or []:
            lt = str(lk.get("link_type") or "")
            ref = str(lk.get("ref_id") or "")
            if lt in {"frappe_ticket", "external_ticket"}:
                # Reconcile stored ticket links against live Frappe records by ID or subject fallback.
                live = tickets_by_id.get(ref) or {}
                if not live and lt == "frappe_ticket" and frappe_connected:
                    lbl_low = str(lk.get("label") or "").strip().lower()
                    if lbl_low:
                        # Match renamed or migrated Helpdesk tickets by subject substring when IDs diverge.
                        for cand in live_tickets:
                            cand_subj = str(cand.get("subject") or "").strip().lower()
                            # Stop at the first matching ticket subject to keep link reconciliation deterministic.
                            if cand_subj and (lbl_low == cand_subj or lbl_low in cand_subj or cand_subj in lbl_low):
                                live = cand
                                break
                # Track both stored and resolved IDs so reverse `custom_epic_id` lookups do not duplicate rows.
                eff_ref = str(live.get("name") or ref) if live else ref
                seen_tids.add(ref)
                seen_tids.add(eff_ref)
                meta = lk.get("meta") if isinstance(lk.get("meta"), dict) else {}
                # Flag remote tickets that disappeared from Frappe while ignoring offline `LOCAL-` stubs.
                missing_in_frappe = (
                    lt == "frappe_ticket"
                    and frappe_connected
                    # Treat missing remote records as deleted only when not local placeholders.
                    and (not live)
                    and (not ref.startswith("LOCAL-"))
                )
                # Append the hydrated ticket summary dictionary for timeline and inspector display.
                linked_tickets.append(
                    {
                        # Combine stored link metadata with live Helpdesk subject and status fields.
                        "link_id": lk["link_id"],
                        "link_type": lt,
                        "ticket_id": eff_ref,
                        "subject": str(live.get("subject") or lk.get("label") or f"Ticket {eff_ref}"),
                        # Surface missing remote tickets clearly so operators can unlink stale records.
                        "status": (
                            "Missing in Frappe"
                            if missing_in_frappe
                            else str(live.get("status") or meta.get("status") or "Open")
                        ),
                        # Include triage priority, campus queue, and effort band for Work Report rollups.
                        "missing": missing_in_frappe,
                        "priority": str(live.get("priority") or meta.get("priority") or "Medium"),
                        "queue": str(live.get("agent_group") or meta.get("queue") or "ir-core-analytics"),
                        "effort_band": str(live.get("custom_effort_band") or meta.get("effort_band") or ""),
                        # Resolve browser-safe Helpdesk detail links for Frappe tickets.
                        "url": (
                            resolve_service_url("frappe_ticket", f"{tkt_prefix}/{eff_ref}", fallback_origin=browser_frappe_origin)
                            if lt == "frappe_ticket"
                            else str(lk.get("url") or "")
                        ),
                        # Provide a companion Kanban board link for live Helpdesk items.
                        "kanban_url": (
                            resolve_service_url("kanban", "/kanban/", fallback_origin=browser_frappe_origin)
                            if lt == "frappe_ticket"
                            else ""
                        ),
                    }
                )
            # Hydrate bound Cookbook runbook pages and overlay Epic-scoped checklist progress.
            elif lt == "cookbook_page":
                # Validate Cookbook Markdown availability and resolve its base checklist template.
                target_file = _safe_cookbook_file(ctx.cookbook_source_dir, ref)
                page_missing = target_file is None or not target_file.is_file()
                lk_meta = lk.get("meta") if isinstance(lk.get("meta"), dict) else {}
                link_sop_id = str(lk_meta.get("sop_id") or ep.get("sop_id") or "")
                # Overlay Epic-scoped SQLite checkbox completions onto the reusable SOP checklist.
                base_checks = _resolve_sop_checklist_items(ctx.cookbook_source_dir, ref, sop_id=link_sop_id)
                overrides = ctx.store.get_checklist_overrides(eid, ref)
                # Merge SQLite per-Epic checkbox overrides without modifying template Markdown files.
                checks = [
                    {**c, "checked": overrides.get(int(c["index"]), bool(c["checked"]))}
                    for c in base_checks
                ]
                # Emit the hydrated Cookbook page card with resolved URL and step progress counts.
                cookbook_pages.append(
                    {
                        # Include Cookbook navigation URL alongside checklist completion counts.
                        "link_id": lk["link_id"],
                        "path": ref,
                        "label": str(lk.get("label") or ref),
                        # Strip `.md` extensions to generate clean MkDocs page links.
                        "url": resolve_service_url(
                            "cookbook_page",
                            f"/cookbook/{ref[:-3]}/" if ref.endswith(".md") else f"/cookbook/{ref}/",
                            fallback_origin=browser_cookbook_origin,
                        ),
                        # Expose missing-page status and progress counters for the drill-down UI.
                        "missing": page_missing,
                        "items": checks,
                        "done": sum(1 for c in checks if c["checked"]),
                        "total": len(checks),
                    }
                )
            else:
                # Normalize non-ticket, non-Cookbook links (Superset, Airbyte, dbt, Vault) via shared tokens.
                platform_links.append({**lk, "url": _resolve_platform_link_url(lt, str(lk.get("url") or ""))})

        # Surface any Frappe tickets carrying `custom_epic_id == eid` not yet explicitly linked.
        for live in tickets_by_epic.get(eid, []):
            tid = str(live.get("name") or "")
            if tid and tid not in seen_tids:
                # Avoid duplicate cards by recording the discovered ticket ID before appending.
                seen_tids.add(tid)
                linked_tickets.append(
                    {
                        # Leave `link_id` empty to indicate dynamic discovery via `custom_epic_id`.
                        "link_id": "",
                        "ticket_id": tid,
                        "subject": str(live.get("subject") or f"Ticket {tid}"),
                        "status": str(live.get("status") or "Open"),
                        # Attach queue and effort sizing fields for the dynamically discovered ticket.
                        "priority": str(live.get("priority") or "Medium"),
                        "queue": str(live.get("agent_group") or "ir-core-analytics"),
                        "effort_band": str(live.get("custom_effort_band") or ""),
                        # Resolve browser-safe Helpdesk and Kanban URLs using shared brand tokens.
                        "url": resolve_service_url("frappe_ticket", f"{tkt_prefix}/{tid}", fallback_origin=browser_frappe_origin),
                        "kanban_url": resolve_service_url("kanban", "/kanban/", fallback_origin=browser_frappe_origin),
                    }
                )

        # Compute derived blackout-aware schedule windows and progress rollups for the Epic.
        all_checks = [it for pg in cookbook_pages for it in pg["items"]]
        scale = ctx.store.get_effort_scale(str(ep.get("effort_scale_id") or "default"))
        ep_out = dict(ep)
        # Estimate effort-driven end dates while respecting institutional blackout milestones.
        ep_out["derived_schedule"] = _projects_store.compute_derived_schedule(
            ep_out, scale, blackout_dates=blackout_dates
        )
        # Attach hydrated tickets, Cookbook checklists, platform links, and completion rollup stats.
        ep_out["tickets"] = linked_tickets
        ep_out["cookbook_pages"] = cookbook_pages
        ep_out["platform_links"] = platform_links
        ep_out["rollup"] = _projects_store.compute_epic_rollup(linked_tickets, all_checks, str(ep_out["status"]))
        # Query active collaborative edit lease status so concurrent editors see who holds the lock.
        lock_state = ctx.cookbook_store.get_lock_status(f"epic:{eid}", "")
        ep_out["edit_lock"] = (
            {
                # Expose holder email and remaining lease seconds when an edit lock is active.
                "locked": True,
                "holder": lock_state.get("holder", ""),
                "expires_in_s": lock_state.get("expires_in_s", 0),
            }
            # Return `None` when no practitioner currently holds an active edit lease.
            if lock_state.get("locked")
            else None
        )
        enriched_epics.append(ep_out)

    # Compute the multi-source Work Report combining live and archived ITSM tickets with Epics.
    scales = ctx.store.list_effort_scales()
    default_scale = ctx.store.get_effort_scale("default")
    # Build the serialized Work Report payload scoped to the selected campus office.
    work_report = _projects_store.compute_work_report(
        epics=enriched_epics,
        scale=default_scale,
        # Merge cold ITSM archive records so historical FTE and cycle-time trends stay intact.
        frappe_tickets=_merge_live_and_archived_tickets(live_tickets),
        owner_office=owner_office,
        milestones=milestones,
    ).model_dump()

    # Restrict the office switcher list to the caller's authorized campus desks.
    all_offices = load_configured_offices()
    # Fall back to all configured offices if an allowlist matches none of the declared entries.
    scoped_offices = (
        [o for o in all_offices if o["office_id"] in allowed_offices]
        # Keep the full campus office catalog for unrestricted roles.
        if allowed_offices is not None
        else all_offices
    ) or all_offices
    # Derive UI mutation capabilities and academic calendar zoom windows anchored to today.
    can_write = (access_level in {"write_trigger", "admin"}) and (not _is_gitops_locked())
    can_admin = (access_level == "admin") and (not _is_gitops_locked())
    today_dt = datetime.now(UTC).date()
    calendar_windows = _projects_store.compute_calendar_zoom_windows(today_dt, milestones)

    # Return the complete hydrated workspace payload consumed by `/projects/`.
    return {
        # Expose caller permissions, GitOps lock state, and office scoping metadata.
        "access_level": access_level,
        "can_write": can_write,
        "can_admin": can_admin,
        "gitops_locked": _is_gitops_locked(),
        # Provide active desk filter, calendar zoom windows, and hydrated roadmap entities.
        "owner_office": eff_office,
        "offices": scoped_offices,
        "today": today_dt.isoformat(),
        "calendar_windows": calendar_windows,
        # Deliver enriched Epics, campus milestones, effort scales, and controlled vocabularies.
        "epics": enriched_epics,
        "milestones": milestones,
        "scales": scales,
        "work_categories": dict(_projects_store.WORK_CATEGORY_LABELS),
        # Include valid governance tags, SOP cycle catalog, and bindable live Helpdesk tickets.
        "valid_tags": ctx.store.get_valid_tag_vocabulary(),
        "sop_catalog": _build_enriched_sop_catalog(ctx),
        "available_tickets": [
            {
                # Project up to 60 live Helpdesk tickets for the inspector link picker.
                "ticket_id": str(t.get("name") or ""),
                "subject": str(t.get("subject") or ""),
                "status": str(t.get("status") or "Open"),
                # Attach priority and browser-safe Helpdesk detail URL for each pickable ticket.
                "priority": str(t.get("priority") or "Medium"),
                "url": resolve_service_url("frappe_ticket", f"/helpdesk/tickets/{t.get('name')}", fallback_origin=browser_frappe_origin),
            }
            for t in live_tickets[:60]
            if t.get("name")
        ],
        # Supply bindable Cookbook pages, statutory vault bundles, and Work Report metrics.
        "available_cookbook_pages": _list_available_cookbook_pages(ctx.cookbook_source_dir),
        "vault_bundles": _list_statutory_vault_bundles(),
        "work_report": work_report,
        "frappe_connected": bool(live_tickets),
        # Resolve top-level navigation links for Kanban, Frappe Helpdesk, and the Campus Cookbook.
        "kanban_url": resolve_service_url("kanban", "/kanban/", fallback_origin=browser_frappe_origin),
        "helpdesk_url": resolve_service_url("helpdesk", "/helpdesk", fallback_origin=browser_frappe_origin),
        "cookbook_url": resolve_service_url("cookbook", "/cookbook/"),
    }


def _send_json(handler: _ProjectsRequestHandler, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
    handler._send_bytes(json.dumps(payload, default=str).encode("utf-8"), "application/json", status)


def _require_access(
    handler: _ProjectsRequestHandler,
    ctx: ProjectsContext,
    role: str,
    minimum: str,
) -> tuple[str, str] | None:
    # Resolve the authenticated campus principal and compare their tier rank against `minimum`.
    """Enforce minimum Projects RBAC access and GitOps lock mode, writing a 403 JSON error on denial.

    Args:
        handler: Active HTTP request handler used to resolve identity and emit error responses.
        ctx: Shared Projects runtime context containing optional RBAC policy hooks.
        role: Effective platform role assigned to the request.
        minimum: Required access tier (`read`, `write_trigger`, or `admin`).

    Returns:
        Tuple of `(email, access_level)` when authorized, or `None` after sending `403 Forbidden`.
    """
    email = handler._resolve_user_email() or role
    level = resolve_projects_access_level(ctx, email, role)
    rank = {"none": 0, "read": 1, "write_trigger": 2, "admin": 3}
    # Deny requests whose resolved RBAC level falls below the endpoint's minimum requirement.
    if rank.get(level, 0) < rank.get(minimum, 1):
        _send_json(handler, {"error": f"Projects '{minimum}' access required (current: {level})."}, HTTPStatus.FORBIDDEN)
        return None
    # Reject write and admin operations whenever GitOps lock mode enforces declarative-only state.
    if minimum in {"write_trigger", "admin"} and _is_gitops_locked():
        # Emit HTTP 403 explaining that UI writes are disabled under GitOps custody.
        _send_json(
            handler,
            {"error": "Projects mutations are locked under EDUOSS_STATE_MODE=gitops_locked."},
            HTTPStatus.FORBIDDEN,
        )
        # Halt route execution after writing the 403 response body.
        return None
    return email, level


def handle_projects_get(
    handler: _ProjectsRequestHandler,
    ctx: ProjectsContext,
    clean_path: str,
    role: str,
) -> bool:
    """Handle `GET /projects/` and `GET /projects-api/*` routes, returning `True` when matched.

    Args:
        handler: Active HTTP request handler used to read headers/query params and send responses.
        ctx: Shared Projects runtime context holding stores, renderers, and service URLs.
        clean_path: Normalized URL path stripped of query string parameters.
        role: Effective platform role assigned to the caller.

    Returns:
        `True` if the request path matched a Projects GET route, otherwise `False`.
    """
    # Serve the hydrated server-rendered `/projects/` workspace shell for authorized readers.
    if clean_path in {"/projects", "/projects/"}:
        auth = _require_access(handler, ctx, role, "read")
        if auth is None:
            return True
        # Unpack authenticated identity for the left-rail profile and RBAC capability flags.
        email, level = auth
        # Return 503 cleanly if the UI renderer was omitted in a headless API-only test harness.
        if ctx.projects_ui_renderer is None:
            _send_json(handler, {"error": "Projects UI renderer not configured."}, HTTPStatus.SERVICE_UNAVAILABLE)
            return True
        # Hydrate the initial workspace payload respecting proxy-enforced office scopes.
        allowed_off = _resolve_allowed_offices(handler.headers, role)
        state = build_projects_state_payload(ctx, owner_office="all", access_level=level, allowed_offices=allowed_off)
        # Render the standalone HTML5 workspace document with initial state embedded inline.
        html_doc = ctx.projects_ui_renderer(
            principal_email=email,
            role=role,
            access_level=level,
            # Point the close button back to the EduOSS Portal root.
            portal_href="/",
            initial_state=state,
        )
        handler._send_bytes(html_doc.encode("utf-8"), "text/html; charset=utf-8", HTTPStatus.OK)
        return True

    # Serve the live JSON state payload used by the frontend to refresh timelines and inspectors.
    if clean_path == "/projects-api/state":
        auth = _require_access(handler, ctx, role, "read")
        if auth is None:
            return True
        # Parse the requested campus office filter and enforce proxy-header desk scoping.
        _email, level = auth
        qs = parse_qs(urlparse(handler.path).query)
        office = (qs.get("office") or ["all"])[0].strip().lower() or "all"
        # Compute and return the office-filtered workspace JSON payload.
        allowed_off = _resolve_allowed_offices(handler.headers, role)
        _send_json(handler, build_projects_state_payload(ctx, owner_office=office, access_level=level, allowed_offices=allowed_off))
        return True

    # Export a full portable JSON snapshot of Projects epics, links, scales, and audit metadata.
    if clean_path == "/projects-api/export":
        auth = _require_access(handler, ctx, role, "read")
        if auth is None:
            return True
        # Seed defaults if empty and attach a download filename header for browser exports.
        ctx.store.seed_starter_epics()
        snap = ctx.store.export_snapshot()
        # Stream pretty-printed JSON with a browser attachment disposition header.
        handler._send_bytes(
            json.dumps(snap, indent=2, default=str).encode("utf-8"),
            "application/json",
            # Send HTTP 200 with a downloadable snapshot filename header.
            HTTPStatus.OK,
            extra_headers={"Content-Disposition": 'attachment; filename="eduoss-projects-export.json"'},
        )
        return True

    # Serve the institutional Work Report as JSON or downloadable CSV with small-bucket suppression.
    if clean_path in {"/projects-api/work-report", "/projects-api/work-report.csv"}:
        auth = _require_access(handler, ctx, role, "read")
        if auth is None:
            return True
        # Parse reporting office, aggregation window kind, and privacy threshold from query params.
        qs = parse_qs(urlparse(handler.path).query)
        office = (qs.get("office") or ["all"])[0].strip().lower() or "all"
        win_raw = (qs.get("window") or ["academic_term"])[0].strip().lower()
        valid_windows: dict[str, ReportWindowKind] = {
            # Whitelist supported higher-ed reporting windows before delegating to the store.
            "monthly": "monthly",
            "quarterly": "quarterly",
            "academic_term": "academic_term",
            # Support annual budget cycles and custom date ranges alongside academic terms.
            "fiscal_year": "fiscal_year",
            "custom": "custom",
        }
        # Normalize the display period label and clamp the small-bucket suppression threshold.
        window_kind: ReportWindowKind = valid_windows.get(win_raw, "academic_term")
        period_label = (qs.get("period") or [window_kind.replace("_", " ").title()])[0].strip() or "Current Term"
        threshold = int((qs.get("small_bucket_threshold") or ["3"])[0])
        ctx.store.seed_starter_epics()
        # Load epics, effort scales, live/archived Helpdesk tickets, and calendar milestones.
        epics = ctx.store.list_epics(owner_office=office)
        scale = ctx.store.get_effort_scale("default")
        live_tickets = _fetch_frappe_tickets_live(ctx.frappe_url)
        milestones = load_calendar_milestones(ctx)
        # Compute aggregated FTE distribution, requesting-unit counts, and effort band calibration.
        report = _projects_store.compute_work_report(
            epics=epics,
            scale=scale,
            frappe_tickets=_merge_live_and_archived_tickets(live_tickets),
            # Apply the selected reporting window, office filter, and bounded suppression threshold.
            window_kind=window_kind,
            period_label=period_label,
            owner_office=office,
            # Clamp small-bucket suppression between 0 and 50 to protect small campus units.
            small_bucket_threshold=max(0, min(threshold, 50)),
            milestones=milestones,
        )
        # Stream a flat CSV export when `.csv` is requested for leadership decks or spreadsheets.
        if clean_path.endswith(".csv"):
            import csv
            import io

            # Initialize an in-memory CSV buffer for structured Work Report sections.
            buf = io.StringIO()
            writer = csv.writer(buf)
            # Write FTE share by work category and unit request counts with suppression metadata.
            writer.writerow(["section", "key", "value", "detail"])
            for cat, fte in sorted(report.fte_share_by_category.items()):
                writer.writerow(["fte_by_category", cat, f"{fte:.2f}", report.period_label])
            # Emit per-unit request counts annotated with the active privacy threshold.
            for unit, cnt in sorted(report.tickets_by_requesting_unit.items()):
                writer.writerow(["epics_by_unit", unit, str(cnt), f"threshold>={report.small_bucket_threshold}"])
            # Append observed versus target active-day calibration metrics for every effort band.
            for cal in report.band_calibration:
                writer.writerow(
                    [
                        "band_calibration",
                        cal.band,
                        # Include sample count plus target and observed median/P85 active-day bounds.
                        str(cal.sized_item_count),
                        f"target={cal.target_min_days}-{cal.target_max_days}d obs_med={cal.observed_median_active_days}d obs_p85={cal.observed_p85_active_days}d",
                    ]
                )
            # Return the serialized CSV with an attachment filename for direct browser download.
            handler._send_bytes(
                buf.getvalue().encode("utf-8"),
                "text/csv; charset=utf-8",
                HTTPStatus.OK,
                # Trigger a named file download in the browser rather than inline plain text.
                extra_headers={"Content-Disposition": 'attachment; filename="eduoss-work-report.csv"'},
            )
            return True
        # Serialize the structured Pydantic Work Report model for JSON API consumers.
        _send_json(handler, report.model_dump())
        return True

    # Serve tamper-evident hash-chained audit history for a specific Epic.
    audit_m = re.fullmatch(r"/projects-api/epics/([^/]+)/audit", clean_path)
    if audit_m:
        # Require read access before exposing the Epic's hash-chained audit trail.
        auth = _require_access(handler, ctx, role, "read")
        if auth is None:
            return True
        # Verify full ledger integrity alongside the 30 most recent events for this Epic.
        epic_id = unquote(audit_m.group(1)).strip().lower()
        ok, total = ctx.store.verify_audit_chain()
        # Return the chain validity proof and bounded chronological audit trail.
        _send_json(
            handler,
            {
                "epic_id": epic_id,
                # Report overall hash-chain validity and total ledger entry count.
                "chain_valid": ok,
                "total_entries": total,
                "events": ctx.store.list_audit_events(entity_id=epic_id, limit=30),
            },
        )
        return True

    # Signal to the parent HTTP dispatcher that this path belongs to another service.
    return False


def handle_projects_mutation(
    handler: _ProjectsRequestHandler,
    ctx: ProjectsContext,
    method: str,
    clean_path: str,
    role: str,
    payload: dict[str, Any],
) -> bool:
    """Handle `POST`, `PUT`, `PATCH`, and `DELETE` requests on `/projects-api/*` routes.

    Args:
        handler: Active HTTP request handler used to read headers and send JSON responses.
        ctx: Shared Projects runtime context holding stores, locks, and Frappe settings.
        method: Uppercase HTTP verb (`POST`, `PUT`, `PATCH`, or `DELETE`).
        clean_path: Normalized URL path stripped of query string parameters.
        role: Effective platform role assigned to the caller.
        payload: Parsed JSON request body dictionary.

    Returns:
        `True` if the request targeted `/projects-api/*` and was handled, otherwise `False`.
    """
    # Ignore unrelated API namespaces so the parent HTTP router can dispatch them elsewhere.
    if not clean_path.startswith("/projects-api/"):
        return False

    # POST /projects-api/epics — create or update an Epic
    if method == "POST" and clean_path == "/projects-api/epics":
        auth = _require_access(handler, ctx, role, "write_trigger")
        if auth is None:
            return True
        # Extract optional upstream dependency slugs before validating and upserting the Epic.
        email, _level = auth
        deps_raw = payload.get("depends_on")
        deps = [str(d) for d in deps_raw] if isinstance(deps_raw, list) else None
        # Persist the Epic record and surface any schema or cycle validation failures.
        try:
            epic = ctx.store.upsert_epic(payload, actor_email=email, actor_role=role, depends_on=deps)
        except (ValidationError, ValueError) as exc:
            # Return field-level validation feedback so operators can correct form inputs inline.
            _send_json(handler, {"error": format_validation_error(exc)}, HTTPStatus.BAD_REQUEST)
            return True
        # Emit a structured audit log event and return the newly saved Epic with HTTP 201.
        log_event(ctx.logger, logging.INFO, "Projects Epic saved", epic_id=epic.get("epic_id"), actor=email)
        _send_json(handler, {"status": "ok", "epic": epic}, HTTPStatus.CREATED)
        return True

    # POST /projects-api/epics/from-sop — symmetrical SOP cycle launcher (Epic + deduplicated Frappe ticket + cycle_run)
    if method == "POST" and clean_path == "/projects-api/epics/from-sop":
        auth = _require_access(handler, ctx, role, "write_trigger")
        if auth is None:
            return True
        # Require either a canonical SOP ID or a Cookbook Markdown path to anchor the cycle.
        email, _level = auth
        sop_id = str(payload.get("sop_id") or "").strip()
        cookbook_path = str(payload.get("cookbook_path") or "").strip()
        # Reject requests that omit both SOP spec ID and Cookbook Markdown runbook path.
        if not sop_id and not cookbook_path:
            _send_json(handler, {"error": "sop_id or cookbook_path is required."}, HTTPStatus.BAD_REQUEST)
            return True
        # Normalize cycle/term labels and verify the target office falls within caller scope.
        cycle_label = str(payload.get("cycle_label") or payload.get("academic_term") or "").strip()
        academic_term = str(payload.get("academic_term") or cycle_label).strip()
        owner_office = str(payload.get("owner_office") or "").strip().lower()
        # Enforce proxy-injected office restrictions before spawning a campus SOP cycle.
        allowed_off = _resolve_allowed_offices(handler.headers, role)
        if allowed_off is not None and owner_office and owner_office not in allowed_off:
            _send_json(handler, {"error": f"Role cannot launch cycles for office {owner_office!r}."}, HTTPStatus.FORBIDDEN)
            return True
        # Look up enriched SOP metadata so title, queue, and priority seed the new Epic cleanly.
        catalog_map = {
            (str(sp.get("id") or "").upper() or str(sp.get("output_path") or "")): sp
            for sp in _build_enriched_sop_catalog(ctx)
        }
        matched_spec = catalog_map.get(sop_id.upper() if sop_id else cookbook_path, {})
        try:
            # Idempotently spawn or reuse the term-scoped Epic bound to this Cookbook runbook.
            epic = ctx.store.spawn_epic_from_sop(
                sop_id,
                cookbook_path=cookbook_path,
                cookbook_title=str(matched_spec.get("title") or payload.get("title") or ""),
                # Carry over term scheduling bounds and campus office ownership.
                cycle_label=cycle_label,
                academic_term=academic_term,
                owner_office=owner_office,
                start_date_s=str(payload.get("start_date") or ""),
                # Record caller attribution and default relative Cookbook mount prefix.
                target_end_date_s=str(payload.get("target_end_date") or ""),
                actor_email=email,
                actor_role=role,
                cookbook_public_url="/cookbook",
            )
        # Catch validation errors from `spawn_epic_from_sop` before ticket sync begins.
        except (ValidationError, ValueError) as exc:
            # Translate Pydantic or store value errors into concise HTTP 400 JSON feedback.
            _send_json(handler, {"error": format_validation_error(exc)}, HTTPStatus.BAD_REQUEST)
            return True

        # Determine whether a companion Frappe Helpdesk ticket should be linked or created.
        already_exists = bool(epic.get("already_exists"))
        spawn_ticket = payload.get("spawn_frappe_ticket", True) is not False
        out_path = str(matched_spec.get("output_path") or cookbook_path).strip()
        eff_cycle = cycle_label or academic_term or str(epic.get("academic_term") or "")
        # Initialize ticket sync flags before checking existing Cookbook cycle runs.
        linked_ticket_id = ""
        frappe_synced = False

        if spawn_ticket and not already_exists:
            # Deduplicate against Cookbook cycle runs so launching from either app shares one ticket.
            existing_run = ctx.cookbook_store.get_cycle_run(out_path, eff_cycle) if (out_path and eff_cycle) else None
            if existing_run is not None:
                linked_ticket_id = str(existing_run["frappe_ticket_id"])
                # Link the already-created cycle ticket onto the new Epic instead of duplicating it.
                ctx.store.add_link(
                    str(epic["epic_id"]),
                    link_type="frappe_ticket",
                    # Bind the pre-existing Helpdesk ticket directly onto the new Projects Epic.
                    ref_id=linked_ticket_id,
                    label=str(epic["title"]),
                    url=str(existing_run["frappe_ticket_url"]),
                    meta={"priority": str(matched_spec.get("priority") or "High"), "status": "Open", "queue": str(matched_spec.get("frappe_queue") or "ir-core-analytics")},
                    # Attribute the automated cross-link to the launching practitioner.
                    actor_email=email,
                    actor_role=role,
                )
                # Backfill `custom_epic_id` on the reused Helpdesk ticket for two-way navigation.
                _sync_frappe_ticket_epic_id(ctx.frappe_url, [linked_ticket_id], str(epic["epic_id"]))
                frappe_synced = True
            else:
                # Format the full SOP checklist into a Frappe Helpdesk ticket description.
                checks = _resolve_sop_checklist_items(ctx.cookbook_source_dir, out_path, sop_id=sop_id)
                desc_lines = [
                    f"SOP Cycle: {epic['title']}",
                    f"Cycle / Term: {eff_cycle}",
                    # Include Epic identifier, Cookbook path, and numbered checklist items.
                    f"Projects Epic: {epic['epic_id']}",
                    *([] if not out_path else [f"Cookbook SOP: {out_path}"]),
                    "",
                    # Append numbered unchecked Markdown tasks so Helpdesk assignees see every step.
                    "Checklist:",
                    *[f"{i + 1}. [ ] {c['text']}" for i, c in enumerate(checks)],
                ]
                # Create the companion ticket in Frappe Helpdesk with queue and priority from the SOP.
                tid, turl, live_ok = _create_frappe_linked_ticket(
                    ctx.frappe_url,
                    ctx.frappe_public_origin,
                    epic=epic,
                    # Tag the ticket subject with the cycle label for quick Helpdesk queue filtering.
                    subject=f"[Cycle: {eff_cycle}] {matched_spec.get('title') or epic['title']}"[:140],
                    description="\n".join(desc_lines),
                    priority=str(matched_spec.get("priority") or "High"),
                    ticket_type="Strategic Project Proposal",
                    # Route to the SOP owner queue and copy Epic effort sizing metadata.
                    queue=str(matched_spec.get("frappe_queue") or "ir-core-analytics"),
                    raised_by=email,
                    effort_band=str(epic.get("effort_band") or ""),
                )
                # Persist the link and record the cycle run whenever Frappe accepted the new ticket.
                linked_ticket_id = tid
                frappe_synced = live_ok
                if live_ok:
                    # Attach the newly minted Frappe ticket to the Epic's SQLite link list.
                    ctx.store.add_link(
                        str(epic["epic_id"]),
                        link_type="frappe_ticket",
                        # Store the live ticket ID, subject label, and Helpdesk deep link.
                        ref_id=tid,
                        label=f"[Cycle: {eff_cycle}] {matched_spec.get('title') or epic['title']}"[:140],
                        url=turl,
                        meta={
                            # Snapshot queue and priority metadata for resilient offline display.
                            "priority": str(matched_spec.get("priority") or "High"),
                            "status": "Open",
                            "queue": str(matched_spec.get("frappe_queue") or "ir-core-analytics"),
                        },
                        # Record actor provenance for the automated Helpdesk ticket linkage.
                        actor_email=email,
                        actor_role=role,
                    )
                    # Register the run in the Cookbook audit store so subsequent launches deduplicate.
                    if out_path and eff_cycle:
                        target_f = _safe_cookbook_file(ctx.cookbook_source_dir, out_path)
                        raw_txt = target_f.read_text(encoding="utf-8", errors="ignore") if (target_f and target_f.is_file()) else ""
                        # Persist the immutable cycle run ledger entry linking SOP template and ticket.
                        ctx.cookbook_store.record_cycle_run(
                            out_path,
                            # Record template SHA-256 checksum and checklist step count for provenance.
                            eff_cycle,
                            template_revision=0,
                            template_sha256=_cookbook_audit_store._sha256_text(raw_txt),
                            checklist_count=len(checks),
                            # Store the linked ticket reference and launching office attribution.
                            frappe_ticket_id=tid,
                            frappe_ticket_url=turl,
                            actor_email=email,
                            # Default office attribution to Institutional Research when unspecified.
                            actor_role=role,
                            office_id=owner_office or "ir",
                        )

        # Reload the hydrated Epic so newly attached ticket links appear in the response body.
        fresh_epic = ctx.store.get_epic(str(epic["epic_id"])) or epic
        _send_json(
            handler,
            {
                # Signal whether an existing cycle Epic was reused (`200`) or newly created (`201`).
                "status": "existing" if already_exists else "ok",
                "already_exists": already_exists,
                "epic": fresh_epic,
                # Expose the linked ticket ID only when Helpdesk synchronization succeeded.
                "ticket_id": linked_ticket_id if frappe_synced else "",
                "frappe_synced": frappe_synced,
            },
            HTTPStatus.OK if already_exists else HTTPStatus.CREATED,
        )
        return True

    # PUT /projects-api/epics/<id> or DELETE /projects-api/epics/<id>
    epic_m = re.fullmatch(r"/projects-api/epics/([^/]+)", clean_path)
    if epic_m:
        epic_id = unquote(epic_m.group(1)).strip().lower()
        if method in {"PUT", "PATCH"}:
            # Verify write access and confirm another practitioner does not hold an active edit lease.
            auth = _require_access(handler, ctx, role, "write_trigger")
            if auth is None:
                return True
            email, _level = auth
            # Check SQLite edit lease ownership before allowing concurrent updates to overwrite state.
            cur_lock = ctx.cookbook_store.get_lock_status(f"epic:{epic_id}", email)
            if cur_lock.get("locked") and str(cur_lock.get("holder") or "").lower() != email.lower():
                # Reject conflicting saves with 409 and remaining lease TTL for user clarity.
                _send_json(
                    handler,
                    {"error": f"Currently being edited by {cur_lock.get('holder')} ({cur_lock.get('expires_in_s', 0)}s remaining)."},
                    HTTPStatus.CONFLICT,
                )
                # Abort the conflicting update so the lock holder's unsaved edits remain protected.
                return True
            # Prevent scoped office users from reassigning Epics outside their authorized desks.
            allowed_off = _resolve_allowed_offices(handler.headers, role)
            target_off = str(payload.get("owner_office") or "").strip().lower()
            if allowed_off is not None and target_off and target_off not in allowed_off:
                # Reject unauthorized cross-office moves with HTTP 403 Forbidden.
                _send_json(handler, {"error": f"Office '{target_off}' is outside your authorized desks."}, HTTPStatus.FORBIDDEN)
                return True
            # Bind the path `epic_id` and extract optimistic-concurrency timestamp and dependencies.
            merged = dict(payload)
            merged["epic_id"] = epic_id
            deps_raw = merged.get("depends_on")
            deps = [str(d) for d in deps_raw] if isinstance(deps_raw, list) else None
            # Read the client's last-seen timestamp to detect out-of-band edits safely.
            exp_ts = str(merged.get("expected_updated_at") or "").strip()
            try:
                # Persist updates with optimistic concurrency validation against `expected_updated_at`.
                epic = ctx.store.upsert_epic(
                    merged,
                    actor_email=email,
                    actor_role=role,
                    # Supply optional dependency edges and optimistic concurrency guard.
                    depends_on=deps,
                    expected_updated_at=exp_ts,
                )
            except RuntimeError as exc:
                # Surface stale-write optimistic lock mismatches as HTTP 409 Conflict.
                _send_json(handler, {"error": str(exc)}, HTTPStatus.CONFLICT)
                return True
            except (ValidationError, ValueError) as exc:
                # Surface field validation errors with HTTP 400 so forms highlight invalid values.
                _send_json(handler, {"error": format_validation_error(exc)}, HTTPStatus.BAD_REQUEST)
                return True
            # Return the freshly persisted Epic record after successful update.
            _send_json(handler, {"status": "ok", "epic": epic})
            return True
        if method == "DELETE":
            # Enforce write permission before attempting soft or hard Epic removal.
            auth = _require_access(handler, ctx, role, "write_trigger")
            if auth is None:
                return True
            email, _level = auth
            try:
                # Delete the Epic and collect linked Frappe ticket IDs for clean unlinking.
                deleted, detached_tids = ctx.store.delete_epic(epic_id, actor_email=email, actor_role=role)
            except PermissionError as exc:
                _send_json(handler, {"error": str(exc)}, HTTPStatus.FORBIDDEN)
                return True
            # Return 404 cleanly if the requested Epic was already removed or never existed.
            if not deleted:
                _send_json(handler, {"error": f"Epic {epic_id!r} not found."}, HTTPStatus.NOT_FOUND)
                return True
            # Non-destructive Frappe cleanup: unlink custom_epic_id without deleting tickets.
            _sync_frappe_ticket_epic_id(ctx.frappe_url, detached_tids, "")
            _send_json(handler, {"status": "deleted", "epic_id": epic_id, "detached_tickets": detached_tids})
            return True

    # POST /projects-api/epics/<id>/lock — shared SQLite WAL edit lease (reusing cookbook_audit_store)
    lock_m = re.fullmatch(r"/projects-api/epics/([^/]+)/lock", clean_path)
    if lock_m and method == "POST":
        # Require write privileges before acquiring, renewing, or releasing an edit lease.
        auth = _require_access(handler, ctx, role, "write_trigger")
        if auth is None:
            return True
        # Parse lease action and clamp configured lock duration between 15s and 300s.
        email, level = auth
        epic_id = unquote(lock_m.group(1)).strip().lower()
        res_key = f"epic:{epic_id}"
        # Default unspecified lock requests to `acquire` and bound TTL safely.
        action = str(payload.get("action") or "acquire").strip().lower()
        ttl_s = max(15.0, min(float(os.getenv("EDUOSS_PROJECTS_LOCK_TTL_S", "60")), 300.0))
        # Release the edit lease when closing the inspector drawer (with admin force support).
        if action == "release":
            force = bool(payload.get("force")) and level == "admin"
            rel = ctx.cookbook_store.release_lock(res_key, email, force=force)
            # Confirm lease release back to the browser drawer lifecycle handler.
            _send_json(handler, {"status": "released", **rel})
            return True
        # Restrict force-takeover of another colleague's active lock strictly to platform admins.
        if action == "takeover":
            if level != "admin":
                _send_json(handler, {"error": "Only Admin can force-takeover another user's edit lock."}, HTTPStatus.FORBIDDEN)
                return True
            # Clear the existing holder's lease before immediately re-acquiring for the admin.
            ctx.cookbook_store.release_lock(res_key, email, force=True)
        # Acquire or renew the edit lease and return 409 if another editor currently holds it.
        acquired, info = ctx.cookbook_store.acquire_lock(res_key, email, ttl_s=ttl_s)
        _send_json(handler, {"acquired": acquired, **info}, HTTPStatus.OK if acquired else HTTPStatus.CONFLICT)
        return True

    # PATCH /projects-api/epics/<id>/schedule — drag-reschedule & edge-resize persistence
    sched_m = re.fullmatch(r"/projects-api/epics/([^/]+)/schedule", clean_path)
    if sched_m and method in {"PATCH", "PUT", "POST"}:
        # Enforce write access before persisting timeline drag-and-drop date changes.
        auth = _require_access(handler, ctx, role, "write_trigger")
        if auth is None:
            return True
        # Verify no competing edit lease blocks timeline drag-and-drop rescheduling.
        email, _level = auth
        epic_id = unquote(sched_m.group(1)).strip().lower()
        cur_lock = ctx.cookbook_store.get_lock_status(f"epic:{epic_id}", email)
        if cur_lock.get("locked") and str(cur_lock.get("holder") or "").lower() != email.lower():
            # Return HTTP 409 with holder details so the Gantt chart snaps back safely.
            _send_json(
                handler,
                {"error": f"Locked by {cur_lock.get('holder')} ({cur_lock.get('expires_in_s', 0)}s remaining)."},
                HTTPStatus.CONFLICT,
            )
            # Stop schedule persistence while another user owns the active edit lock.
            return True
        # Validate that both ISO start and target end dates were supplied by the Gantt control.
        start_s = str(payload.get("start_date") or "").strip()
        end_s = str(payload.get("target_end_date") or "").strip()
        if not start_s or not end_s:
            # Reject incomplete schedule payloads before mutating stored Epic windows.
            _send_json(handler, {"error": "start_date and target_end_date are required."}, HTTPStatus.BAD_REQUEST)
            return True
        try:
            # Persist the updated date span in SQLite and record an audit event.
            epic = ctx.store.update_schedule(
                epic_id,
                start_date=start_s,
                target_end_date=end_s,
                # Record caller attribution alongside the rescheduled Gantt window.
                actor_email=email,
                actor_role=role,
            )
        except KeyError as exc:
            # Return 404 when the Epic no longer exists or 400 when end_date precedes start_date.
            _send_json(handler, {"error": str(exc)}, HTTPStatus.NOT_FOUND)
            return True
        except ValueError as exc:
            # Return 400 for invalid ISO date strings or inverted date spans.
            _send_json(handler, {"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return True
        # Mirror rescheduled dates onto linked Frappe Helpdesk tickets on a best-effort basis.
        _sync_frappe_ticket_dates(ctx.frappe_url, list(epic.get("linked_ticket_ids") or []), start_s, end_s)
        _send_json(handler, {"status": "ok", "epic": epic})
        return True

    # POST /projects-api/epics/<id>/tickets — spawn linked Frappe HD Ticket
    tkt_m = re.fullmatch(r"/projects-api/epics/([^/]+)/tickets", clean_path)
    if tkt_m and method == "POST":
        # Require write privileges before spawning a linked Helpdesk work item.
        auth = _require_access(handler, ctx, role, "write_trigger")
        if auth is None:
            return True
        # Confirm the parent Epic exists before creating a child Helpdesk work item.
        email, _level = auth
        epic_id = unquote(tkt_m.group(1)).strip().lower()
        epic = ctx.store.get_epic(epic_id)
        # Abort with 404 if the referenced Epic ID cannot be found in SQLite.
        if epic is None:
            _send_json(handler, {"error": f"Epic {epic_id!r} not found."}, HTTPStatus.NOT_FOUND)
            return True
        # Truncate ticket subjects to Frappe's 140-character limit and require non-empty text.
        subject = str(payload.get("subject") or "").strip()[:140]
        if not subject:
            _send_json(handler, {"error": "Ticket subject is required."}, HTTPStatus.BAD_REQUEST)
            return True
        # Normalize Helpdesk triage attributes with sensible Institutional Research defaults.
        priority = str(payload.get("priority") or "Medium").strip()
        queue = str(payload.get("queue") or "ir-core-analytics").strip()
        ticket_type = str(payload.get("ticket_type") or "Ad-Hoc Data Request").strip()
        effort_band = str(payload.get("effort_band") or "").strip()
        # Fall back to a concise Epic back-reference when no custom description was entered.
        desc = (
            str(payload.get("description") or "").strip()
            or f"Linked to /projects/ Epic '{epic['title']}' ({epic_id})."
        )
        # Create the remote Helpdesk ticket (or offline fallback stub) pre-tagged to this Epic.
        tid, turl, live_synced = _create_frappe_linked_ticket(
            ctx.frappe_url,
            ctx.frappe_public_origin,
            # Supply parent Epic metadata and bounded Helpdesk ticket subject.
            epic=epic,
            subject=subject,
            # Pass queue, ticket type, caller email, and optional effort sizing band.
            description=desc,
            priority=priority,
            ticket_type=ticket_type,
            queue=queue,
            # Record requesting practitioner and effort sizing band on the remote ticket.
            raised_by=email,
            effort_band=effort_band,
        )
        # Attach the newly created ticket reference to the Epic's link table in SQLite.
        link = ctx.store.add_link(
            epic_id,
            link_type="frappe_ticket",
            # Bind the returned ticket identifier and concise display label.
            ref_id=tid,
            label=subject,
            # Persist Helpdesk link URL and snapshot metadata for fast roadmap rendering.
            url=turl,
            meta={"priority": priority, "status": "Open", "queue": queue, "effort_band": effort_band, "live_synced": live_synced},
            actor_email=email,
            actor_role=role,
        )
        # Return HTTP 201 with live-sync status so the UI can show whether Frappe accepted it.
        _send_json(
            handler,
            {"status": "created", "ticket_id": tid, "ticket_url": turl, "live_synced": live_synced, "link": link},
            # Use 201 Created to signal successful ticket spawning and link creation.
            HTTPStatus.CREATED,
        )
        return True

    # POST /projects-api/epics/<id>/links & DELETE /projects-api/epics/<id>/links/<link_id>
    lnk_m = re.fullmatch(r"/projects-api/epics/([^/]+)/links", clean_path)
    if lnk_m and method == "POST":
        # Require write privileges before attaching tickets, Cookbook pages, or tool URLs.
        auth = _require_access(handler, ctx, role, "write_trigger")
        if auth is None:
            return True
        # Parse target Epic ID, link type (ticket, Cookbook, dashboard, vault), and reference ID.
        email, _level = auth
        epic_id = unquote(lnk_m.group(1)).strip().lower()
        ltype = str(payload.get("link_type") or "").strip()
        ref_id = str(payload.get("ref_id") or "").strip()
        try:
            # Store the validated link record in SQLite with caller audit attribution.
            link = ctx.store.add_link(
                epic_id,
                link_type=ltype,
                # Record reference slug and trimmed display label for the inspector link chip.
                ref_id=ref_id,
                label=str(payload.get("label") or "").strip(),
                # Carry over optional URL and metadata payloads supplied by the link picker.
                url=str(payload.get("url") or "").strip(),
                meta=payload.get("meta") if isinstance(payload.get("meta"), dict) else None,
                # Attribute the new cross-platform link to the authenticated practitioner.
                actor_email=email,
                actor_role=role,
            )
        except KeyError as exc:
            # Return 404 for unknown Epics and 400 for malformed link types or references.
            _send_json(handler, {"error": str(exc)}, HTTPStatus.NOT_FOUND)
            return True
        except ValueError as exc:
            # Report unsupported link types or empty reference IDs cleanly.
            _send_json(handler, {"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return True
        # Mirror newly attached Frappe tickets back into Helpdesk `custom_epic_id`.
        if ltype == "frappe_ticket":
            _sync_frappe_ticket_epic_id(ctx.frappe_url, [ref_id], epic_id)
        _send_json(handler, {"status": "ok", "link": link}, HTTPStatus.CREATED)
        return True

    # Match link-deletion paths targeting a specific link UUID under an Epic.
    lnk_del_m = re.fullmatch(r"/projects-api/epics/([^/]+)/links/([^/]+)", clean_path)
    if lnk_del_m and method == "DELETE":
        # Enforce write access before removing a link association from the Epic.
        auth = _require_access(handler, ctx, role, "write_trigger")
        if auth is None:
            return True
        # Normalize path parameters before deleting the link record from SQLite.
        email, _level = auth
        epic_id = unquote(lnk_del_m.group(1)).strip().lower()
        # Remove the link in SQLite and return 404 when the requested `link_id` does not exist.
        link_id = unquote(lnk_del_m.group(2)).strip()
        removed = ctx.store.remove_link(epic_id, link_id, actor_email=email, actor_role=role)
        # Abort with 404 if the link was already removed or belongs to another Epic.
        if removed is None:
            _send_json(handler, {"error": "Link not found."}, HTTPStatus.NOT_FOUND)
            return True
        # Clear `custom_epic_id` on detached Frappe tickets without modifying ticket status.
        if removed.get("link_type") == "frappe_ticket":
            _sync_frappe_ticket_epic_id(ctx.frappe_url, [removed["ref_id"]], "")
        _send_json(handler, {"status": "deleted", "link_id": link_id})
        return True

    # POST /projects-api/epics/<id>/checklist/toggle — per-Epic Cookbook SOP checkbox state
    chk_m = re.fullmatch(r"/projects-api/epics/([^/]+)/checklist/toggle", clean_path)
    if chk_m and method == "POST":
        # Require write privileges before mutating per-Epic SOP checklist completions.
        auth = _require_access(handler, ctx, role, "write_trigger")
        if auth is None:
            return True
        # Validate Cookbook Markdown path and integer checkbox index from the toggle request.
        email, _level = auth
        epic_id = unquote(chk_m.group(1)).strip().lower()
        rel_path = str(payload.get("path") or "").strip()
        raw_idx = payload.get("index")
        # Reject requests missing a Cookbook path or non-integer 0-based checklist index.
        if not rel_path or not isinstance(raw_idx, int):
            _send_json(handler, {"error": "path and integer index are required."}, HTTPStatus.BAD_REQUEST)
            return True
        # Persist the Epic-scoped checkbox state in SQLite without mutating the source Markdown file.
        checked = bool(payload.get("checked"))
        try:
            # Delegate override persistence and rehydration to the shared toggle helper.
            items = toggle_cookbook_checklist_item(
                ctx,
                epic_id,
                rel_path,
                # Forward target checkbox index, desired boolean state, and audit actor fields.
                raw_idx,
                checked=checked,
                actor_email=email,
                actor_role=role,
            )
        # Map missing Cookbook files or invalid item indices to clean HTTP 404 errors.
        except (FileNotFoundError, IndexError, KeyError) as exc:
            _send_json(handler, {"error": str(exc)}, HTTPStatus.NOT_FOUND)
            return True
        # Return the updated checklist array and recomputed completion totals for instant UI sync.
        _send_json(
            handler,
            {
                # Echo status, Epic slug, and Cookbook path so the UI targets the right card.
                "status": "ok",
                "epic_id": epic_id,
                "path": rel_path,
                # Include hydrated items alongside `done` and `total` rollup counters.
                "items": items,
                "done": sum(1 for c in items if c["checked"]),
                "total": len(items),
            },
        )
        return True

    # PUT /projects-api/scales/<scale_id> — configure EffortScaleConfig & TimeTrackingMode
    scl_m = re.fullmatch(r"/projects-api/scales/([^/]+)", clean_path)
    if scl_m and method in {"PUT", "POST"}:
        # Restrict effort scale configuration changes strictly to platform administrators.
        auth = _require_access(handler, ctx, role, "admin")
        if auth is None:
            return True
        # Bind the URL `scale_id` so payload overrides cannot redirect admin writes elsewhere.
        email, _level = auth
        scale_id = unquote(scl_m.group(1)).strip().lower()
        merged = dict(payload)
        merged["scale_id"] = scale_id
        try:
            # Validate effort band definitions via Pydantic before persisting to SQLite.
            cfg = EffortScaleConfig.model_validate(merged)
            saved = ctx.store.save_effort_scale(cfg, actor_email=email, actor_role=role)
        except (ValidationError, ValueError) as exc:
            # Return clear schema error details when effort bands overlap or omit required fields.
            _send_json(handler, {"error": format_validation_error(exc)}, HTTPStatus.BAD_REQUEST)
            return True
        _send_json(handler, {"status": "ok", "scale": saved})
        return True

    # Fall back to 404 for unrecognized `/projects-api/*` endpoints.
    _send_json(handler, {"error": "Unknown Projects API route."}, HTTPStatus.NOT_FOUND)
    return True
