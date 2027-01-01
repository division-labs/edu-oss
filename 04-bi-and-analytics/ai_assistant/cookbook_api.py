"""Modular Cookbook CMS HTTP API handlers, lock/audit helpers, and Frappe cycle-run bridge."""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import os
import re
import shutil
import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import Any, Protocol, TypeVar
from urllib.parse import parse_qs, urlparse

import requests

import cookbook_audit_store as _cookbook_audit_store

_REPO_ROOT = Path(__file__).resolve().parents[2]
_TICKETING_DIR = str(_REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
if _TICKETING_DIR not in sys.path:
    sys.path.insert(0, _TICKETING_DIR)
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from cookbook_builder.markdown_utils import find_oversized_table_rows
from cookbook_builder.metadata import (
    CookbookFrontmatter,
    attach_yaml_frontmatter,
    extract_cycle_checklist_items,
    resolve_page_metadata,
    split_yaml_frontmatter,
)
from frappe_client import SharedFrappeClient
from pydantic import BaseModel, ValidationError
from eduoss.contracts.api import (
    CookbookCreatePageRequest,
    CookbookCreateTabRequest,
    CookbookCycleRunRequest,
    CookbookDeleteTabRequest,
    CookbookPathRequest,
    CookbookSaveRequest,
    CookbookUnlockRequest,
    CustomTabSpec,
    format_validation_error,
)
from eduoss.core.logging import log_event

_TModel = TypeVar("_TModel", bound=BaseModel)


def _validate_payload(
    handler: _CookbookRequestHandler,
    model_cls: type[_TModel],
    payload: dict[str, object],
) -> _TModel | None:
    """Validate an incoming Cookbook JSON payload with Pydantic v2, returning 400 on failure.

    Args:
        handler: Active HTTP request handler used to emit error responses.
        model_cls: Target Pydantic v2 model class for validation.
        payload: Raw parsed JSON request body dictionary.

    Returns:
        Validated Pydantic model instance on success, or ``None`` after sending HTTP 400.
    """
    # Parse and validate payload fields against the strict Pydantic contract.
    try:
        return model_cls.model_validate(payload)
    except ValidationError as exc:
        # Format the first validation failure into a single-line HTTP 400 JSON error.
        handler._send_bytes(
            json.dumps({"error": format_validation_error(exc)}).encode("utf-8"),
            "application/json",
            HTTPStatus.BAD_REQUEST,
        )
        # Signal caller to abort request processing after returning HTTP 400.
        return None

_MODULE_CACHE: dict[tuple[str, int], dict[str, Any]] = {}
_MODULE_CACHE_LOCK = threading.Lock()


class _CookbookRequestHandler(Protocol):
    """Minimal HTTP request-handler protocol required by Cookbook CMS route handlers."""

    path: str

    def _resolve_user_email(self) -> str:
        """Return verified caller email address from OIDC/session headers.

        Returns:
            Normalized email string, or empty string when anonymous.
        """
        ...

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        status: int = HTTPStatus.OK,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        """Write an HTTP response with status, content type, and optional extra headers.

        Args:
            body: Encoded response payload bytes.
            content_type: MIME content-type header value.
            status: HTTP status code (defaults to 200 OK).
            extra_headers: Optional extra HTTP response headers.
        """
        ...


@dataclass(frozen=True)
class CookbookContext:
    """Explicit dependency container for Cookbook CMS endpoints (zero hidden module globals)."""

    source_dir: Path
    store: _cookbook_audit_store.DocumentAuditStore
    edit_lock: threading.Lock
    edit_roles: frozenset[str]
    lock_ttl_s: float
    mod_path: Path
    frappe_url: str
    frappe_public_origin: str
    cookbook_public_url: str
    role_emails: Mapping[str, str]
    logger: logging.Logger
    calendar_provider: Callable[[], dict[str, object]]
    submit_cycle_fn: Callable[..., tuple[str, str]] | None = None


def load_cached_module(mod_path: Path) -> dict[str, Any]:
    """Load a hyphenated-path Python module via ``load_python_module`` with ``(path, mtime_ns)`` caching.

    Args:
        mod_path: Filesystem path to the Python module to execute and cache.

    Returns:
        Module global namespace dictionary returned by ``load_python_module``.
    """
    from eduoss.core.env import load_python_module

    # Compute cache key from resolved path and nanosecond mtime for automatic invalidation.
    resolved = mod_path.resolve()
    mtime_ns = resolved.stat().st_mtime_ns
    cache_key = (str(resolved), mtime_ns)
    # Return cached namespace immediately when file has not changed on disk.
    with _MODULE_CACHE_LOCK:
        cached = _MODULE_CACHE.get(cache_key)
        if cached is not None:
            return cached
    # Execute module once on cache miss using a deterministic path-mtime module name.
    cache_slug = hashlib.sha256(f"{resolved}:{mtime_ns}".encode("utf-8")).hexdigest()[:12]
    loaded = vars(load_python_module(f"_eduoss_cached_{cache_slug}", resolved))
    # Store loaded module globals safely under the module cache lock.
    with _MODULE_CACHE_LOCK:
        _MODULE_CACHE[cache_key] = loaded
    return loaded


def resolve_cookbook_target(source_dir: Path, rel_path: str) -> Path | None:
    """Resolve ``rel_path`` strictly inside ``source_dir``, returning ``None`` on traversal or empty path.

    Args:
        source_dir: Root directory containing Cookbook Markdown sources.
        rel_path: Caller-supplied relative Markdown path.

    Returns:
        Resolved ``Path`` strictly below ``source_dir``, or ``None`` if invalid.
    """
    # Reject empty paths and resolve both root and target canonically.
    if not rel_path:
        return None
    root_resolved = source_dir.resolve()
    target = (source_dir / rel_path).resolve()
    # Guard against path traversal (`../`) or referencing the root directory itself.
    if not target.is_relative_to(root_resolved) or target == root_resolved:
        return None
    return target


def office_id_for_path(source_dir: Path, rel_path: str) -> str:
    """Resolve optional ``owner_office`` desk identifier from ``_custom_tabs.json`` for ``rel_path``.

    Args:
        source_dir: Root directory containing Cookbook Markdown sources and manifests.
        rel_path: Relative Markdown page path.

    Returns:
        Normalized lowercase office identifier, or empty string when unbound.
    """
    # Extract the top-level Cookbook tab slug from `rel_path`.
    section = rel_path.strip("/").split("/", 1)[0]
    if not section:
        return ""
    # Locate custom tabs manifest binding custom desks to institutional offices.
    tabs_file = source_dir / "_custom_tabs.json"
    if not tabs_file.is_file():
        return ""
    # Parse manifest JSON defensively so malformed manifests fail closed to unbound.
    try:
        tabs = json.loads(tabs_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    # Match tab slug and return its normalized lowercase `owner_office` if present.
    if isinstance(tabs, list):
        for item in tabs:
            if not isinstance(item, dict):
                continue
            # Validate manifest row via `CustomTabSpec` so malformed entries fail closed.
            try:
                spec = CustomTabSpec.model_validate(item)
            except ValidationError:
                continue
            # Return office slug when the validated tab matches the requested section.
            if spec.slug == section:
                return spec.owner_office
    # Default to unbound when no custom tab matches `section`.
    return ""


def desk_groups_for_path(source_dir: Path, rel_path: str, *, offices_json: str) -> set[str]:
    """Resolve optional office-desk OIDC groups from ``_custom_tabs.json`` + ``EDUOSS_OFFICES_JSON``.

    Args:
        source_dir: Root directory containing Cookbook Markdown sources.
        rel_path: Relative Markdown page path.
        offices_json: Raw JSON string from ``EDUOSS_OFFICES_JSON``.

    Returns:
        Set of lowercase OIDC group slugs authorized for the owning office desk.
    """
    # Resolve owning office slug first and exit early if unbound or unconfigured.
    owner_office = office_id_for_path(source_dir, rel_path)
    if not owner_office or not offices_json.strip():
        return set()
    # Parse declarative office workspace specs safely.
    try:
        offices = json.loads(offices_json)
    except json.JSONDecodeError:
        return set()
    # Collect normalized OIDC group slugs for the matching institutional office.
    groups: set[str] = set()
    if isinstance(offices, list):
        for off in offices:
            # Add non-empty OIDC group names for matching `office_id`.
            if isinstance(off, dict) and str(off.get("office_id") or "").strip().lower() == owner_office:
                groups.update(str(g).strip().lower() for g in (off.get("oidc_groups") or []) if str(g).strip())
    return groups


def submit_cookbook_cycle_to_frappe(
    page_path: str,
    page_title: str,
    cycle_label: str,
    items: list[dict[str, object]],
    *,
    template_sha256: str,
    template_revision: int,
    actor_email: str,
    role: str,
    frappe_url: str,
    frappe_public_origin: str,
    cookbook_public_url: str,
    role_emails: Mapping[str, str],
    frappe_queue: str | None = None,
    priority: str | None = None,
    sop_id: str | None = None,
) -> tuple[str, str]:
    """Instantiate a tracked Frappe HD Ticket / EduOSS Kanban card from a Cookbook SOP checklist.

    Args:
        page_path: Relative Markdown path of the Cookbook SOP template.
        page_title: Human-readable H1 title of the template page.
        cycle_label: Institutional planning cycle identifier.
        items: Extracted checklist step dictionaries.
        template_sha256: Exact SHA-256 digest pinning the SOP template version.
        template_revision: Monotonic SQLite page revision number.
        actor_email: Verified OIDC staff email initiating the cycle run.
        role: Verified caller RBAC role.
        frappe_url: Internal Frappe Helpdesk base URL.
        frappe_public_origin: Public HTTPS origin for Helpdesk & Kanban links.
        cookbook_public_url: Public HTTPS base URL for Cookbook links.
        role_emails: Fallback mapping of EduOSS RBAC roles to Frappe user emails.

    Returns:
        Tuple of ``(frappe_ticket_id, public_ticket_url)``.
    """
    # Authenticate to Frappe Helpdesk via shared fail-closed `SharedFrappeClient`.
    client = SharedFrappeClient(frappe_url, timeout=10)

    # Resolve Frappe queue, priority, and SOP spec ID from typed frontmatter/SOP metadata.
    resolved_meta = resolve_page_metadata(page_path, f"# {page_title}\n")
    queue = (frappe_queue or "").strip() or resolved_meta.frappe_queue
    eff_priority = (priority or "").strip() or resolved_meta.priority
    eff_sop_id = (sop_id or "").strip() or resolved_meta.sop_id

    # Compute public Cookbook URL matching Zensical's directory-URL scheme.
    slug = page_path[:-3] if page_path.endswith(".md") else page_path
    if slug == "index":
        cookbook_url = f"{cookbook_public_url}/"
    # Strip trailing `/index` segments for clean directory links.
    elif slug.endswith("/index"):
        cookbook_url = f"{cookbook_public_url}/{slug[:-len('index')]}"
    else:
        cookbook_url = f"{cookbook_public_url}/{slug}/"

    # Import shared TipTap brief formatter to structure the SOP cycle ticket body.
    from frappe_client import render_ticket_brief_html

    detail_items: list[tuple[str, str]] = [
        ("SOP template", f"{page_title} ({page_path})"),
        ("Cycle", cycle_label),
    ]
    # Include SOP identifier and template provenance for reproducible audits.
    if eff_sop_id:
        detail_items.append(("SOP ID", eff_sop_id))
    detail_items.append(("Template version", f"revision {template_revision} ({template_sha256[:12]})"))

    # Flatten checklist items with section and step_id prefixes for numbered TipTap HTML.
    step_items: list[str] = []
    for item in items:
        sec = str(item.get("section") or "").strip()
        step_id = str(item.get("step_id") or "").strip()
        # Preserve completion prefix and optional section/step context on each item.
        mark = "[Done] " if item.get("checked") else ""
        prefix_parts = [p for p in (sec, step_id) if p]
        prefix = f"({' / '.join(prefix_parts)}) " if prefix_parts else ""
        step_items.append(f"{mark}{prefix}{item.get('text', '')}")

    # Render deliverable-first TipTap HTML with root-relative Cookbook and Kanban links.
    kanban_url = f"{frappe_public_origin}/kanban/" if frappe_public_origin else "/kanban/"
    description = render_ticket_brief_html(
        summary=f"Scheduled SOP cycle ticket for {page_title} ({cycle_label}).",
        deliverable="Complete the checklist items below and record any required sign-offs before closing the cycle.",
        # Pass structured provenance metadata, checklist steps, and deep links.
        details=detail_items,
        next_steps=step_items,
        links=(
            # Continue building structured Frappe ticket payload and metadata fields.
            (f"Cookbook SOP: {page_title}", cookbook_url),
            ("Frappe Kanban Board", kanban_url),
        ),
    )

    # Create Kanban-eligible `Strategic Project Proposal` ticket via `SharedFrappeClient`.
    raised_by = actor_email or role_emails.get(role, f"{role}@eduoss.local")
    ticket_id = client.create_ticket(
        subject=f"[Cycle: {cycle_label}] {page_title}",
        # Send rendered TipTap HTML alongside resolved priority and steward queue.
        description=description,
        priority=eff_priority,
        # Continue building structured Frappe ticket payload and metadata fields.
        agent_group=queue,
        ticket_type="Strategic Project Proposal",
        raised_by=raised_by,
    )
    # Return assigned ticket ID alongside its public Helpdesk URL.
    return ticket_id, f"{frappe_public_origin}/helpdesk/tickets/{ticket_id}"


def _is_cookbook_gitops_locked() -> bool:
    """Return whether Cookbook editing is disabled by GitOps custody lock flags.

    Returns:
        ``True`` if either ``EDUOSS_COOKBOOK_MODE`` or ``EDUOSS_RBAC_MODE`` is ``gitops_locked``.
    """
    # Treat either Cookbook-specific or global RBAC GitOps lock mode as read-only.
    return (
        os.getenv("EDUOSS_COOKBOOK_MODE", "").strip().lower() == "gitops_locked"
        or os.getenv("EDUOSS_RBAC_MODE", "").strip().lower() == "gitops_locked"
    )


def _header_cookbook_offices(handler: _CookbookRequestHandler) -> set[str] | None:
    """Extract normalized Cookbook office desk grants from PDP request headers.

    Args:
        handler: Active HTTP request handler exposing ``headers``.

    Returns:
        Set of lowercased office slugs (possibly ``{"all"}``), or ``None`` when header is absent.
    """
    # Return None when the handler exposes no headers mapping or the grant header is empty.
    hdrs = getattr(handler, "headers", None)
    if hdrs is None:
        return None
    # Read comma-delimited office tokens injected by the authz-pdp sidecar.
    raw = str(hdrs.get("X-Eduoss-Cookbook-Offices") or "").strip()
    if not raw:
        return None
    # Normalize each non-empty desk slug to lowercase for case-insensitive matching.
    return {tok.strip().lower() for tok in raw.split(",") if tok.strip()}


def _require_editor(
    handler: _CookbookRequestHandler,
    ctx: CookbookContext,
    role: str,
    message: str,
    *,
    rel_path: str = "",
) -> bool:
    """Enforce GitOps lock, office-scoped PDP grants, and role-based Cookbook write access.

    Args:
        handler: Active HTTP request handler used to emit ``403 Forbidden`` errors.
        ctx: Cookbook CMS dependency context containing source root and edit roles.
        role: Resolved RBAC role slug for the calling principal.
        message: Fallback error message returned when role-based editing is denied.
        rel_path: Optional page path used to verify owning office desk membership.

    Returns:
        ``True`` when the caller is authorized to mutate Cookbook content, else ``False``.
    """
    # Reject all interactive UI writes when GitOps custody mode is enforced.
    if _is_cookbook_gitops_locked():
        handler._send_bytes(
            # Instruct operators to submit Cookbook updates through a Git PR instead.
            json.dumps(
                {"error": "Cookbook editing is disabled in gitops_locked mode; submit changes via Git PR."}
            ).encode("utf-8"),
            # Return JSON HTTP 403 Forbidden and halt the mutation handler.
            "application/json",
            HTTPStatus.FORBIDDEN,
        )
        return False
    # Resolve PDP-injected office desk grants and the target page's owning office.
    offices = _header_cookbook_offices(handler)
    owner_office = office_id_for_path(ctx.source_dir, rel_path) if rel_path else ""
    if offices is not None:
        # Allow mutation immediately when principal holds wildcard or matching desk grant.
        if "all" in offices or (owner_office and owner_office in offices):
            return True
        if owner_office:
            # Deny writes to pages owned by an office outside the principal's desk scope.
            handler._send_bytes(
                json.dumps(
                    {"error": f"Cookbook desk '{owner_office}' is not granted to your active role."}
                ).encode("utf-8"),
                # Emit JSON HTTP 403 Forbidden naming the denied desk.
                "application/json",
                HTTPStatus.FORBIDDEN,
            )
            return False
    # Fall back to legacy static edit-role allowlist when no PDP desk restriction applies.
    if role in ctx.edit_roles:
        return True
    handler._send_bytes(json.dumps({"error": message}).encode("utf-8"), "application/json", HTTPStatus.FORBIDDEN)
    return False


def handle_cookbook_get(
    handler: _CookbookRequestHandler,
    ctx: CookbookContext,
    clean_path: str,
    role: str,
) -> bool:
    """Handle Cookbook CMS ``GET /cookbook-api/*`` routes; return ``True`` if handled.

    Args:
        handler: Active HTTP request handler for query parsing and response writes.
        ctx: Cookbook CMS dependency context containing store, source root, and builder path.
        clean_path: Query-stripped URL path being dispatched.
        role: Resolved RBAC role slug for the calling principal.

    Returns:
        ``True`` if ``clean_path`` matched a Cookbook GET endpoint, otherwise ``False``.
    """
    # Return session role, edit eligibility, GitOps lock status, desk grants, and tab metadata.
    if clean_path == "/cookbook-api/session":
        build_mod = load_cached_module(ctx.mod_path)
        tabs_info = build_mod["get_cookbook_tab_summary"]()
        gitops_locked = _is_cookbook_gitops_locked()
        # Combine GitOps lock state with role/office grants to determine live editability.
        offices = _header_cookbook_offices(handler)
        can_edit = (not gitops_locked) and (role in ctx.edit_roles or bool(offices))
        handler._send_bytes(
            # Serialize session flags alongside dynamic Cookbook tab summary fields.
            json.dumps(
                {
                    "role": role,
                    "can_edit": can_edit,
                    # Expose GitOps lock status and sorted office desk grants to the editor UI.
                    "gitops_locked": gitops_locked,
                    "cookbook_offices": sorted(offices) if offices is not None else [],
                    **tabs_info,
                }
            ).encode("utf-8"),
            # Send UTF-8 JSON response and mark the session route handled.
            "application/json",
        )
        return True

    # Report active optimistic edit-lock state for a specific Cookbook page path.
    if clean_path == "/cookbook-api/lock":
        qs = parse_qs(urlparse(handler.path).query)
        rel_path = (qs.get("path") or [""])[0].strip()
        actor = handler._resolve_user_email() or role
        # Resolve target source path and query lock status with role-gated holder visibility.
        source_file = resolve_cookbook_target(ctx.source_dir, rel_path) if rel_path else None
        status_obj = ctx.store.get_lock_status(
            rel_path,
            actor,
            # Reveal lock holder identity only to principals with edit privileges.
            include_actor=(role in ctx.edit_roles),
            source_file=source_file,
        )
        handler._send_bytes(json.dumps(status_obj).encode("utf-8"), "application/json")
        return True

    # Serve tamper-evident hash-chained Cookbook audit history to authorized editors.
    if clean_path == "/cookbook-api/audit":
        if role not in ctx.edit_roles:
            # Reject non-editor callers from reading Cookbook mutation audit trails.
            handler._send_bytes(
                b'{"error":"Cookbook audit log requires Admin or IR Analyst role."}',
                "application/json",
                # Return HTTP 403 Forbidden and terminate request dispatch.
                HTTPStatus.FORBIDDEN,
            )
            return True
        # Parse optional path, office, and limit query filters with safe defaults.
        qs = parse_qs(urlparse(handler.path).query)
        rel_path = (qs.get("path") or [""])[0].strip() or None
        office_id = (qs.get("office") or [""])[0].strip().lower() or None
        try:
            # Coerce requested audit event page size, falling back to 50 on invalid integers.
            limit = int((qs.get("limit") or ["50"])[0])
        except ValueError:
            limit = 50
        # Fetch filtered audit rows and verify cryptographic chain integrity before returning.
        events = ctx.store.list_audit_events(rel_path, office_id=office_id, limit=limit)
        chain_ok, total_events = ctx.store.verify_chain()
        # Serialize audit list alongside chain validity status.
        handler._send_bytes(
            json.dumps({"events": events, "chain_valid": chain_ok, "total_events": total_events}).encode("utf-8"),
            "application/json",
        )
        return True

    # List recent Frappe/Kanban cycle runs and default planning cycle label for a page.
    if clean_path == "/cookbook-api/cycle-runs":
        qs = parse_qs(urlparse(handler.path).query)
        rel_path = (qs.get("path") or [""])[0].strip() or None
        cal = ctx.calendar_provider()
        # Derive active planning cycle label from institutional calendar or current UTC year.
        default_cycle = str(cal.get("planning_cycle_code") or cal.get("fiscal_year_label") or datetime.now(UTC).strftime("%Y"))
        runs = ctx.store.list_cycle_runs(rel_path, limit=20)
        handler._send_bytes(
            # Return cycle run records alongside the public Kanban deep-link origin.
            json.dumps(
                {
                    "path": rel_path or "",
                    "default_cycle": default_cycle,
                    # Provide Kanban base URL so UI can link directly to created tickets.
                    "kanban_url": f"{ctx.frappe_public_origin}/kanban/",
                    "runs": runs,
                }
            ).encode("utf-8"),
            # Return JSON cycle-run payload and complete route handling.
            "application/json",
        )
        return True

    # Return editable Markdown body, parsed YAML frontmatter, and page metadata for the editor.
    if clean_path == "/cookbook-api/page":
        if role not in ctx.edit_roles:
            # Deny raw page source retrieval to read-only roles.
            handler._send_bytes(
                b'{"error":"Cookbook editing requires Admin or IR Analyst role."}',
                "application/json",
                # Respond with HTTP 403 Forbidden and stop processing.
                HTTPStatus.FORBIDDEN,
            )
            return True
        # Parse target page path and check whether another user currently holds its edit lock.
        qs = parse_qs(urlparse(handler.path).query)
        rel_path = (qs.get("path") or [""])[0].strip()
        actor = handler._resolve_user_email() or role
        # Query current optimistic lock holder before loading editable Markdown source.
        lock_st = ctx.store.get_lock_status(rel_path, actor)
        if lock_st["locked"] and not lock_st["is_mine"]:
            # Return HTTP 423 Locked when another editor holds an active lease on this page.
            handler._send_bytes(
                json.dumps({**lock_st, "error": f"Page is currently locked by {lock_st['holder']}."}).encode("utf-8"),
                "application/json",
                # Use WebDAV 423 Locked status to signal active collaborative edit lease.
                HTTPStatus.LOCKED,
            )
            return True
        # Confirm the requested relative path belongs to the editable Cookbook page allowlist.
        build_mod = load_cached_module(ctx.mod_path)
        editable = set(build_mod["get_editable_cookbook_pages"]())
        if rel_path not in editable:
            # Block editing of auto-generated or non-allowlisted Cookbook pages.
            handler._send_bytes(b'{"error":"Page is generated or not editable."}', "application/json", HTTPStatus.BAD_REQUEST)
            return True
        # Safely resolve target file inside source_dir and ensure it exists on disk.
        target = resolve_cookbook_target(ctx.source_dir, rel_path)
        if target is None or not target.is_file():
            # Return HTTP 404 when the requested Markdown source file does not exist.
            handler._send_bytes(b'{"error":"Cookbook source page not found."}', "application/json", HTTPStatus.NOT_FOUND)
            return True
        # Read raw Markdown, split typed YAML frontmatter, and resolve effective metadata.
        generated_pages = set(build_mod.get("GENERATED_COOKBOOK_PAGES", ()))
        raw_page = target.read_text(encoding="utf-8")
        fm_model, _raw_fm, body_md = split_yaml_frontmatter(raw_page)
        page_meta = resolve_page_metadata(rel_path, raw_page)
        # Send body markdown, normalized frontmatter dict, and resolved governance metadata.
        handler._send_bytes(
            json.dumps(
                {
                    "path": rel_path,
                    "content": body_md,
                    # Serialize validated frontmatter fields when present, omitting null keys.
                    "frontmatter": fm_model.model_dump(exclude_none=True) if fm_model is not None else {},
                    "metadata": page_meta.to_dict(),
                    "is_generated": rel_path in generated_pages,
                }
            ).encode("utf-8"),
            # Deliver JSON page payload to the live Cookbook editor.
            "application/json",
        )
        return True

    # Signal caller that the GET path did not match any Cookbook API route.
    return False


def _handle_create_tab(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    """Create a custom Cookbook top-level tab, scaffold its landing page, and rebuild site.

    Args:
        handler: Active HTTP request handler.
        ctx: Cookbook CMS dependency context.
        role: Verified caller RBAC role.
        payload: Parsed JSON request body containing ``title`` and optional ``owner_office``.
    """
    # Enforce editor RBAC and validate tab title against max length and slot budget.
    if not _require_editor(handler, ctx, role, "Cookbook tab creation requires Admin or IR Analyst role."):
        return
    # Validate request payload against `CookbookCreateTabRequest` and normalize tab title.
    req = _validate_payload(handler, CookbookCreateTabRequest, payload)
    if req is None:
        return
    # Extract normalized title and load Cookbook slot/length limits from builder module.
    title = req.title
    build_mod = load_cached_module(ctx.mod_path)
    max_len = int(build_mod["MAX_TAB_TITLE_LEN"])
    max_tabs = int(build_mod["MAX_TAB_SLOTS"])
    # Reject empty or overly long tab titles before mutating manifests.
    if not title or len(title) > max_len:
        handler._send_bytes(
            json.dumps({"error": f"Tab title must be 1-{max_len} characters."}).encode("utf-8"),
            # Return HTTP 400 Bad Request on invalid title length.
            "application/json",
            HTTPStatus.BAD_REQUEST,
        )
        return
    # Derive URL-safe slug and validate target `index.md` containment inside `source_dir`.
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "custom-tab"
    rel_path = f"{slug}/index.md"
    target = resolve_cookbook_target(ctx.source_dir, rel_path)
    # Reject path traversal outside `source_dir`.
    if target is None:
        handler._send_bytes(b'{"error":"Invalid cookbook tab path."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    # Serialize manifest mutation, Markdown scaffolding, and Zensical rebuild under `edit_lock`.
    with ctx.edit_lock:
        tabs_summary = build_mod["get_cookbook_tab_summary"]()
        if int(tabs_summary["tab_count"]) >= max_tabs:
            # Reject tab creation once all top-bar slots are occupied.
            handler._send_bytes(
                json.dumps({"error": f"Maximum of {max_tabs} Cookbook tab slots reached."}).encode("utf-8"),
                "application/json",
                # Return HTTP 400 Bad Request when tab budget is exhausted.
                HTTPStatus.BAD_REQUEST,
            )
            return
        # Load existing custom tabs and guard against built-in or duplicate slugs.
        tabs_file = ctx.source_dir / "_custom_tabs.json"
        existing_raw = json.loads(tabs_file.read_text(encoding="utf-8")) if tabs_file.is_file() else []
        tab_list = [x for x in (existing_raw if isinstance(existing_raw, list) else []) if isinstance(x, dict)]
        # Reject duplicate or reserved built-in tab slugs cleanly.
        if slug in build_mod["ALLOWED_CUSTOM_SECTIONS"] or any(x.get("slug") == slug for x in tab_list):
            handler._send_bytes(b'{"error":"A Cookbook tab with that name already exists."}', "application/json", HTTPStatus.BAD_REQUEST)
            return
        # Validate and append new tab manifest record (with optional `owner_office` desk binding).
        owner_office = req.owner_office
        validated_tab = CustomTabSpec(slug=slug, title=title, owner_office=owner_office)
        # Build serialized manifest entry with optional office-desk scope binding.
        tab_entry: dict[str, str] = {"slug": validated_tab.slug, "title": validated_tab.title, "path": rel_path}
        if validated_tab.owner_office:
            tab_entry["owner_office"] = validated_tab.owner_office
        # Persist updated `_custom_tabs.json` manifest to disk.
        tab_list.append(tab_entry)
        tabs_file.parent.mkdir(parents=True, exist_ok=True)
        tabs_file.write_text(json.dumps(tab_list, indent=2) + "\n", encoding="utf-8")
        # Scaffold starter YAML frontmatter (`owner_office`-aware) and initial tab landing page.
        starter_fm = CookbookFrontmatter(
            brief=f"Certified recipes, governance rules, and runbooks for {title}.",
            owner=owner_office or "Institutional Research",
            # Bind optional modular office desk owner alongside default Frappe triage routing.
            owner_office=owner_office,
            frappe_queue="ir-core-analytics",
            # Default custom tab priority and annual governance review cadence.
            priority="Medium",
            review_cycle="annual",
        )
        # Attach validated frontmatter header around the starter Markdown body.
        initial_md = attach_yaml_frontmatter(
            f"# {title}\n\n## Overview\n\nAdd certified recipes, governance rules, or runbooks for **{title}** here.\n",
            starter_fm,
        )
        # Create tab index file only if it does not already exist on disk.
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(initial_md, encoding="utf-8")
        # Trigger full static Cookbook rebuild so the new tab renders in top navigation.
        build_mod["main"]()
        # Record tab creation inside the tamper-evident SQLite audit store.
        actor = handler._resolve_user_email() or role
        ctx.store.record_mutation(
            # Record tab slug and creation verb.
            "tab",
            slug,
            "create_tab",
            # Attribute tab creation to verified actor email, role, and office desk.
            actor,
            role,
            office_id=owner_office,
            # Store display title and human-readable audit summary.
            title=title,
            summary=f"Created Cookbook tab '{title}'",
        )
        # Record initial landing-page creation so timestamps and section hashes initialize immediately.
        ctx.store.record_mutation(
            "page",
            rel_path,
            "create",
            # Bind landing page to its parent tab slug and optional office desk.
            actor,
            role,
            parent_key=slug,
            office_id=owner_office,
            # Persist initial title and Markdown bytes for SHA-256 provenance.
            title=title,
            content=target.read_text(encoding="utf-8"),
            summary=f"Created tab index page '{rel_path}'",
        )
    # Emit structured audit log and return created tab URL.
    log_event(ctx.logger, logging.INFO, "Cookbook tab created", slug=slug, path=rel_path, role=role)
    handler._send_bytes(
        json.dumps({"status": "created", "slug": slug, "path": rel_path, "url": f"/cookbook/{slug}/"}).encode("utf-8"),
        "application/json",
    )


def _handle_create_page(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    """Create a custom Cookbook Markdown page inside an allowed section and rebuild the site.

    Args:
        handler: Active HTTP request handler.
        ctx: Cookbook CMS dependency context.
        role: Verified caller RBAC role.
        payload: Parsed JSON request body containing ``section`` and ``title``.
    """
    # Enforce editor RBAC and validate target section slug and title.
    if not _require_editor(handler, ctx, role, "Cookbook page creation requires Admin or IR Analyst role."):
        return
    # Validate section slug and title via `CookbookCreatePageRequest`.
    req = _validate_payload(handler, CookbookCreatePageRequest, payload)
    if req is None:
        return
    # Extract normalized section slug, title, and cached builder module.
    sec = req.section.lower()
    title = req.title
    build_mod = load_cached_module(ctx.mod_path)
    # Verify target section exists among built-in or custom Cookbook sections.
    allowed_sections = build_mod["get_allowed_sections"]()
    if sec not in allowed_sections or not title:
        handler._send_bytes(b'{"error":"Invalid section or empty title."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    # Derive safe Markdown path under `source_dir` and guard against traversal.
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "custom-page"
    rel_path = f"{sec}/{slug}.md"
    target = resolve_cookbook_target(ctx.source_dir, rel_path)
    # Reject invalid or traversing Cookbook page paths.
    if target is None:
        handler._send_bytes(b'{"error":"Invalid cookbook path."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    # Register page in `_custom_pages.json`, scaffold starter Markdown, and rebuild under lock.
    with ctx.edit_lock:
        manifest_file = ctx.source_dir / "_custom_pages.json"
        existing_raw = json.loads(manifest_file.read_text(encoding="utf-8")) if manifest_file.is_file() else []
        custom_list = [x for x in (existing_raw if isinstance(existing_raw, list) else []) if isinstance(x, dict)]
        # Append new custom page entry idempotently when not already listed.
        if not any(x.get("path") == rel_path for x in custom_list):
            custom_list.append({"section": sec, "path": rel_path, "title": title})
            manifest_file.parent.mkdir(parents=True, exist_ok=True)
            manifest_file.write_text(json.dumps(custom_list, indent=2) + "\n", encoding="utf-8")
        # Write starter Markdown file with validated YAML frontmatter on first creation.
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            # Inherit owning office desk from `_custom_tabs.json` for starter page metadata.
            desk_office = office_id_for_path(ctx.source_dir, rel_path)
            starter_fm = CookbookFrontmatter(
                brief=f"Institutional documentation and certified recipes for {title}.",
                owner=desk_office or "Institutional Research",
                # Populate office desk binding and default Frappe routing metadata.
                owner_office=desk_office,
                frappe_queue="ir-core-analytics",
                # Default custom page priority and annual review cadence.
                priority="Medium",
                review_cycle="annual",
            )
            # Write frontmatter-wrapped H1 and Overview section template to disk.
            target.write_text(
                attach_yaml_frontmatter(
                    f"# {title}\n\n## Overview\n\nAdd your institutional documentation or SQL recipes here.\n",
                    # Prefix new page body with validated starter YAML frontmatter.
                    starter_fm,
                ),
                encoding="utf-8",
            )
        # Rebuild static Cookbook bundle and record page creation in SQLite audit store.
        build_mod["main"]()
        actor = handler._resolve_user_email() or role
        # Persist page creation metadata and initial section hashes.
        ctx.store.record_mutation(
            "page",
            rel_path,
            # Record creation verb, actor identity, and enclosing section slug.
            "create",
            actor,
            role,
            parent_key=sec,
            # Attach optional owning office desk, title, and initial Markdown digest.
            office_id=office_id_for_path(ctx.source_dir, rel_path),
            title=title,
            content=target.read_text(encoding="utf-8"),
            summary=f"Created page '{title}' in '{sec}'",
        )
    # Emit structured log entry and respond with created relative page path.
    log_event(ctx.logger, logging.INFO, "Cookbook page created", path=rel_path, role=role)
    handler._send_bytes(json.dumps({"status": "created", "path": rel_path}).encode("utf-8"), "application/json")


def _handle_delete_page(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    """Delete a user-created custom Cookbook page and rebuild the static site.

    Args:
        handler: Active HTTP request handler.
        ctx: Cookbook CMS dependency context.
        role: Verified caller RBAC role.
        payload: Parsed JSON request body containing ``path``.
    """
    # Enforce editor RBAC and verify containment of target Markdown path.
    if not _require_editor(handler, ctx, role, "Cookbook page deletion requires Admin or IR Analyst role."):
        return
    # Validate target page path contract before resolving under `source_dir`.
    req = _validate_payload(handler, CookbookPathRequest, payload)
    if req is None:
        return
    # Resolve relative path strictly within `source_dir`.
    rel_path = req.path
    target = resolve_cookbook_target(ctx.source_dir, rel_path)
    # Reject traversing or empty page paths with HTTP 400.
    if target is None:
        handler._send_bytes(b'{"error":"Invalid cookbook page path."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    # Load cached build module and section landing redirect URLs.
    build_mod = load_cached_module(ctx.mod_path)
    section_home_urls = {
        "cookbook": "/cookbook/cookbook/",
        "governance": "/cookbook/governance/business-glossary-and-metrics/",
        # Fallback landing pages for built-in runbooks and guides sections.
        "runbooks": "/cookbook/architecture/dual-server-lakehouse/",
        "guides": "/cookbook/guides/campus-data-literacy/",
    }
    # Prune `_custom_pages.json`, unlink source file, and rebuild under `edit_lock`.
    with ctx.edit_lock:
        manifest_file = ctx.source_dir / "_custom_pages.json"
        existing_raw = json.loads(manifest_file.read_text(encoding="utf-8")) if manifest_file.is_file() else []
        custom_list = [x for x in (existing_raw if isinstance(existing_raw, list) else []) if isinstance(x, dict)]
        # Refuse deleting built-in Cookbook pages absent from `_custom_pages.json`.
        matched = [x for x in custom_list if x.get("path") == rel_path]
        if not matched:
            handler._send_bytes(b'{"error":"Only custom Cookbook pages can be deleted."}', "application/json", HTTPStatus.BAD_REQUEST)
            return
        # Persist remaining custom pages, unlink Markdown file, and rebuild site.
        sec = str(matched[0].get("section", "")).strip()
        remaining = [x for x in custom_list if x.get("path") != rel_path]
        manifest_file.write_text(json.dumps(remaining, indent=2) + "\n", encoding="utf-8")
        # Unlink deleted custom Markdown source file when present on disk.
        if target.is_file():
            target.unlink()
        # Rebuild static site and append deletion event to hash-chained audit DB.
        build_mod["main"]()
        actor = handler._resolve_user_email() or role
        # Persist tamper-evident page deletion record in SQLite.
        ctx.store.record_mutation(
            "page",
            rel_path,
            # Record deletion verb, actor identity, and enclosing section/office metadata.
            "delete",
            actor,
            role,
            parent_key=sec,
            # Tag deletion with optional owning office desk and summary text.
            office_id=office_id_for_path(ctx.source_dir, rel_path),
            summary=f"Deleted custom page '{rel_path}'",
        )
    # Compute safe post-delete redirect URL inside the parent section and respond.
    redirect_url = section_home_urls.get(sec, f"/cookbook/{sec}/" if sec else "/cookbook/")
    log_event(ctx.logger, logging.INFO, "Cookbook page deleted", path=rel_path, role=role)
    handler._send_bytes(json.dumps({"status": "deleted", "path": rel_path, "redirect_url": redirect_url}).encode("utf-8"), "application/json")


def _handle_delete_tab(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    """Delete a user-created custom Cookbook tab, its child pages, and rebuild the site.

    Args:
        handler: Active HTTP request handler.
        ctx: Cookbook CMS dependency context.
        role: Verified caller RBAC role.
        payload: Parsed JSON request body containing ``slug``.
    """
    # Enforce editor RBAC and reject deletion of built-in Cookbook tabs.
    if not _require_editor(handler, ctx, role, "Cookbook tab deletion requires Admin or IR Analyst role."):
        return
    # Validate custom tab slug contract and check against reserved built-in tab allowlist.
    req = _validate_payload(handler, CookbookDeleteTabRequest, payload)
    if req is None:
        return
    # Load cached builder constants to protect built-in tabs from deletion.
    slug = req.slug
    build_mod = load_cached_module(ctx.mod_path)
    # Reject attempts to delete built-in Cookbook sections.
    if not slug or slug in build_mod["ALLOWED_CUSTOM_SECTIONS"]:
        handler._send_bytes(b'{"error":"Built-in Cookbook tabs cannot be deleted."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    # Verify tab folder path stays strictly inside `source_dir`.
    target_dir = resolve_cookbook_target(ctx.source_dir, slug)
    if target_dir is None:
        handler._send_bytes(b'{"error":"Invalid cookbook tab slug."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    # Cascade-prune manifests, remove source folder, and rebuild site under lock.
    with ctx.edit_lock:
        tabs_file = ctx.source_dir / "_custom_tabs.json"
        existing_raw = json.loads(tabs_file.read_text(encoding="utf-8")) if tabs_file.is_file() else []
        tab_list = [x for x in (existing_raw if isinstance(existing_raw, list) else []) if isinstance(x, dict)]
        # Return HTTP 404 when the requested custom tab slug does not exist.
        if not any(x.get("slug") == slug for x in tab_list):
            handler._send_bytes(b'{"error":"Custom Cookbook tab not found."}', "application/json", HTTPStatus.NOT_FOUND)
            return
        # Persist pruned `_custom_tabs.json` excluding `slug`.
        tabs_file.write_text(
            json.dumps([x for x in tab_list if x.get("slug") != slug], indent=2) + "\n",
            encoding="utf-8",
        )
        # Cascade-remove any custom pages belonging to the deleted tab section.
        manifest_file = ctx.source_dir / "_custom_pages.json"
        if manifest_file.is_file():
            pages_raw = json.loads(manifest_file.read_text(encoding="utf-8"))
            # Filter out custom pages whose `section` equals deleted `slug`.
            if isinstance(pages_raw, list):
                kept = [x for x in pages_raw if isinstance(x, dict) and x.get("section") != slug]
                manifest_file.write_text(json.dumps(kept, indent=2) + "\n", encoding="utf-8")
        # Remove tab directory if present and rebuild static Cookbook HTML.
        if target_dir.is_dir():
            shutil.rmtree(target_dir)
        build_mod["main"]()
        # Append tab deletion event to SQLite audit store (cascading child metadata).
        actor = handler._resolve_user_email() or role
        ctx.store.record_mutation(
            # Record tab slug and deletion action verb.
            "tab",
            slug,
            "delete_tab",
            # Attribute deletion to verified actor email and RBAC role.
            actor,
            role,
            summary=f"Deleted custom tab '{slug}'",
        )
    # Emit structured audit log and redirect browser back to Cookbook Home.
    log_event(ctx.logger, logging.INFO, "Cookbook tab deleted", slug=slug, role=role)
    handler._send_bytes(json.dumps({"status": "deleted", "slug": slug, "redirect_url": "/cookbook/"}).encode("utf-8"), "application/json")


def _handle_reset(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    """Regenerate a deterministic generated Cookbook Markdown page from live metadata.

    Args:
        handler: Active HTTP request handler.
        ctx: Cookbook CMS dependency context.
        role: Verified caller RBAC role.
        payload: Parsed JSON request body containing ``path``.
    """
    # Enforce editor RBAC and verify target is a deterministic generated page.
    if not _require_editor(handler, ctx, role, "Cookbook reset requires Admin or IR Analyst role."):
        return
    # Validate target page path before resetting generated file on disk.
    req = _validate_payload(handler, CookbookPathRequest, payload)
    if req is None:
        return
    # Load generated-page allowlist from the cached Cookbook builder module.
    rel_path = req.path
    build_mod = load_cached_module(ctx.mod_path)
    generated_pages = set(build_mod.get("GENERATED_COOKBOOK_PAGES", ()))
    # Reject manual pages that have no deterministic generator backing.
    if rel_path not in generated_pages:
        handler._send_bytes(b'{"error":"Only generated pages support reset."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    # Verify target path containment inside `source_dir`.
    target = resolve_cookbook_target(ctx.source_dir, rel_path)
    if target is None:
        handler._send_bytes(b'{"error":"Invalid cookbook path."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    # Remove local override, regenerate from live governance metadata, and record audit event.
    with ctx.edit_lock:
        if target.is_file():
            target.unlink()
        # Rebuild static site and read freshly regenerated Markdown text.
        build_mod["main"]()
        refreshed = target.read_text(encoding="utf-8") if target.is_file() else ""
        # Persist reset mutation and resync per-section hashes in SQLite.
        actor = handler._resolve_user_email() or role
        ctx.store.record_mutation(
            "page",
            rel_path,
            # Record reset verb, actor identity, and refreshed Markdown provenance.
            "reset",
            actor,
            role,
            parent_key=rel_path.split("/", 1)[0] if "/" in rel_path else "",
            # Associate reset with owning office desk and regenerated Markdown body.
            office_id=office_id_for_path(ctx.source_dir, rel_path),
            content=refreshed,
            summary=f"Reset generated page '{rel_path}'",
        )
    # Return freshly regenerated Markdown content so the editor refreshes in place.
    handler._send_bytes(json.dumps({"status": "reset", "path": rel_path, "content": refreshed}).encode("utf-8"), "application/json")


def _handle_lock(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    """Acquire or renew an optimistic edit lock on a Cookbook Markdown page.

    Args:
        handler: Active HTTP request handler.
        ctx: Cookbook CMS dependency context.
        role: Resolved RBAC role slug for the calling principal.
        payload: Parsed JSON request body containing ``path``.
    """
    # Validate target page path contract and enforce GitOps/office/role editor authorization.
    req = _validate_payload(handler, CookbookPathRequest, payload)
    if req is None:
        return
    # Check role, desk ownership, and GitOps lock before issuing an edit lease.
    rel_path = req.path
    if not _require_editor(handler, ctx, role, "Cookbook editing requires Admin or IR Analyst role.", rel_path=rel_path):
        return
    # Reject lock requests without a non-empty relative page path.
    if not rel_path:
        handler._send_bytes(b'{"error":"path is required."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    # Acquire or refresh the actor's lease and return 200 OK or 423 Locked.
    actor = handler._resolve_user_email() or role
    ok, lock_info = ctx.store.acquire_lock(rel_path, actor, ttl_s=ctx.lock_ttl_s)
    # Write lock acquisition status JSON with 200 OK on success or 423 Locked on conflict.
    handler._send_bytes(
        json.dumps(lock_info).encode("utf-8"),
        "application/json",
        HTTPStatus.OK if ok else HTTPStatus.LOCKED,
    )


def _handle_unlock(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    """Release an optimistic edit lock held by the caller (or force-release as admin).

    Args:
        handler: Active HTTP request handler.
        ctx: Cookbook CMS dependency context.
        role: Resolved RBAC role slug for the calling principal.
        payload: Parsed JSON request body containing ``path`` and optional ``force``.
    """
    # Validate unlock payload and enforce editor permissions for the target page.
    req = _validate_payload(handler, CookbookUnlockRequest, payload)
    if req is None:
        return
    # Verify editor authorization on `rel_path` before releasing lock state.
    rel_path = req.path
    if not _require_editor(handler, ctx, role, "Cookbook editing requires Admin or IR Analyst role.", rel_path=rel_path):
        return
    # Release actor lock (allowing force override exclusively for admin principals).
    actor = handler._resolve_user_email() or role
    res = ctx.store.release_lock(rel_path, actor, force=(role == "admin" and req.force))
    handler._send_bytes(json.dumps(res).encode("utf-8"), "application/json")


def _handle_save(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    """Validate, persist, rebuild, and audit edits to a Cookbook Markdown page.

    Args:
        handler: Active HTTP request handler.
        ctx: Cookbook CMS dependency context.
        role: Resolved RBAC role slug for the calling principal.
        payload: Parsed JSON request body containing ``path`` and ``content``.
    """
    # Validate save payload via `CookbookSaveRequest` and authorize editor scope.
    req = _validate_payload(handler, CookbookSaveRequest, payload)
    if req is None:
        return
    # Verify role, office desk scope, and GitOps lock for the target page.
    rel_path = req.path
    if not _require_editor(handler, ctx, role, "Cookbook editing requires Admin or IR Analyst role.", rel_path=rel_path):
        return
    # Extract validated Markdown content and check active optimistic lock state.
    new_content = req.content
    actor = handler._resolve_user_email() or role
    lock_st = ctx.store.get_lock_status(rel_path, actor)
    # Reject writes with HTTP 423 when another editor holds an active lock lease.
    if lock_st["locked"] and not lock_st["is_mine"]:
        handler._send_bytes(
            # Surface current lock holder in HTTP 423 response payload.
            json.dumps({**lock_st, "error": f"Page is currently locked by {lock_st['holder']}."}).encode("utf-8"),
            "application/json",
            HTTPStatus.LOCKED,
        )
        return
    # Enforce maximum Markdown table column width so Cookbook tables stay readable.
    build_mod = load_cached_module(ctx.mod_path)
    max_table_cols = int(build_mod.get("MAX_TABLE_COLS", 6))
    if find_oversized_table_rows(new_content, max_cols=max_table_cols):
        handler._send_bytes(
            # Return actionable column-limit error before mutating any file on disk.
            json.dumps(
                {"error": f"Cookbook tables are limited to {max_table_cols} columns so content fits cleanly on screen."}
            ).encode("utf-8"),
            # Reject oversized table submissions with HTTP 400 Bad Request.
            "application/json",
            HTTPStatus.BAD_REQUEST,
        )
        return
    # Confirm the target path is an editable Cookbook page and safely within source_dir.
    editable = set(build_mod["get_editable_cookbook_pages"]())
    if rel_path not in editable:
        handler._send_bytes(b'{"error":"Page is generated or not editable."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    # Resolve absolute source file path, guarding against path traversal.
    target = resolve_cookbook_target(ctx.source_dir, rel_path)
    if target is None:
        handler._send_bytes(b'{"error":"Invalid cookbook path."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    # Validate any YAML frontmatter block against typed Cookbook schemas before saving.
    try:
        new_fm, _new_raw_fm, _new_body = split_yaml_frontmatter(new_content)
    except (ValueError, ValidationError) as exc:
        # Return validation diagnostics so the editor can correct malformed frontmatter.
        handler._send_bytes(
            json.dumps({"error": f"Invalid YAML frontmatter: {exc}"}).encode("utf-8"),
            # Respond with HTTP 400 Bad Request for invalid frontmatter schemas.
            "application/json",
            HTTPStatus.BAD_REQUEST,
        )
        return
    # Serialize file write, static site rebuild, and audit log append under edit_lock.
    with ctx.edit_lock:
        content_to_write = new_content
        # Preserve existing raw YAML frontmatter when editor submitted body-only Markdown.
        if new_fm is None and target.is_file():
            try:
                _old_fm, old_raw_fm, _old_body = split_yaml_frontmatter(target.read_text(encoding="utf-8"))
                if old_raw_fm:
                    # Re-attach preserved frontmatter header above the updated Markdown body.
                    content_to_write = attach_yaml_frontmatter(new_content, old_raw_fm)
            except (ValueError, ValidationError):
                pass
        # Write updated Markdown source and trigger full Cookbook static site rebuild.
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content_to_write, encoding="utf-8")
        build_mod["main"]()
        # Append tamper-evident edit audit event and release the caller's edit lock.
        ctx.store.record_mutation(
            "page",
            rel_path,
            "edit",
            # Record actor identity, role, parent section, and owning office metadata.
            actor,
            role,
            parent_key=rel_path.split("/", 1)[0] if "/" in rel_path else "",
            office_id=office_id_for_path(ctx.source_dir, rel_path),
            # Store published content snapshot and release the actor's optimistic lease.
            content=content_to_write,
            summary=f"Published edits to '{rel_path}'",
            release_actor_lock=True,
        )
    # Emit structured publish log event and confirm publication to the client.
    log_event(ctx.logger, logging.INFO, "Cookbook page published", path=rel_path, role=role)
    handler._send_bytes(json.dumps({"status": "published", "path": rel_path}).encode("utf-8"), "application/json")


def _handle_cycle_run(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    """Instantiate an idempotent Frappe/Kanban cycle run ticket from a Cookbook checklist page.

    Args:
        handler: Active HTTP request handler.
        ctx: Cookbook CMS dependency context.
        role: Verified caller RBAC role.
        payload: Parsed JSON request body containing ``path`` and optional ``cycle_label``.
    """
    # Enforce editor RBAC and resolve target Markdown source page safely.
    if not _require_editor(handler, ctx, role, "Starting a Cookbook cycle run requires Admin or IR Analyst role."):
        return
    # Validate cycle-run request payload before checking Cookbook Markdown source under `source_dir`.
    req = _validate_payload(handler, CookbookCycleRunRequest, payload)
    if req is None:
        return
    # Resolve SOP Markdown file strictly inside `source_dir`.
    rel_path = req.path
    target = resolve_cookbook_target(ctx.source_dir, rel_path)
    # Return HTTP 404 when the requested SOP page does not exist.
    if target is None or not target.is_file():
        handler._send_bytes(b'{"error":"Cookbook page not found."}', "application/json", HTTPStatus.NOT_FOUND)
        return
    # Extract non-fenced checklist items and reject pages without tasks.
    raw_md = target.read_text(encoding="utf-8")
    resolved_meta = resolve_page_metadata(rel_path, raw_md)
    items = extract_cycle_checklist_items(rel_path, raw_md)
    if not items:
        # Reject pages without a Markdown task checklist cleanly with HTTP 400.
        handler._send_bytes(
            b'{"error":"This Cookbook page does not contain a task checklist to instantiate."}',
            # Reject non-checklist pages with HTTP 400 Bad Request.
            "application/json",
            HTTPStatus.BAD_REQUEST,
        )
        return
    # Default `cycle_label` to active institutional planning cycle when omitted.
    cal = ctx.calendar_provider()
    default_cycle = str(cal.get("planning_cycle_code") or cal.get("fiscal_year_label") or datetime.now(UTC).strftime("%Y"))
    # Normalize whitespace and enforce a 48-character upper bound on `cycle_label`.
    cycle_label = re.sub(r"\s+", " ", str(payload.get("cycle_label") or default_cycle).strip())[:48]
    if not cycle_label:
        handler._send_bytes(b'{"error":"cycle_label is required."}', "application/json", HTTPStatus.BAD_REQUEST)
        return

    # Return existing cycle ticket idempotently when `(rel_path, cycle_label)` already ran.
    existing = ctx.store.get_cycle_run(rel_path, cycle_label)
    if existing is not None:
        handler._send_bytes(
            json.dumps(
                {
                    # Signal idempotent hit on an already-started cycle ticket.
                    "status": "existing",
                    "already_exists": True,
                    "cycle_label": existing["cycle_label"],
                    # Return existing Frappe ticket and EduOSS Kanban links.
                    "ticket_id": existing["frappe_ticket_id"],
                    "ticket_url": existing["frappe_ticket_url"],
                    "kanban_url": f"{ctx.frappe_public_origin}/kanban/",
                    # Include pinned checklist count, revision, and SHA-256 digest.
                    "checklist_count": existing["checklist_count"],
                    "template_revision": existing["template_revision"],
                    "template_sha256": existing["template_sha256"],
                    # Attach typed SOP ID, Frappe routing metadata, and stable step identifiers.
                    "sop_id": resolved_meta.sop_id,
                    "frappe_queue": resolved_meta.frappe_queue,
                    # Expose ticket priority and ordered step IDs for downstream UI/Kanban sync.
                    "priority": resolved_meta.priority,
                    "step_ids": [str(it["step_id"]) for it in items if it.get("step_id")],
                }
            ).encode("utf-8"),
            # Deliver JSON response for immediate pill link rendering.
            "application/json",
        )
        return

    # Use resolved typed title, current SQLite revision, and exact Markdown SHA-256 digest.
    page_title = resolved_meta.title
    page_meta, _ = ctx.store.get_resource_bundle(rel_path, include_actor=False, source_file=target)
    # Resolve numeric template revision and SHA-256 provenance digest.
    rev = int(str(page_meta.get("revision", 0))) if page_meta is not None else 0
    tpl_sha = _cookbook_audit_store._sha256_text(raw_md)
    actor = handler._resolve_user_email() or role
    # Create live Frappe `HD Ticket` via injected test hook or default `SharedFrappeClient` helper.
    try:
        if ctx.submit_cycle_fn is not None:
            # Forward typed metadata kwargs only when accepted by the injected callable signature.
            sig = inspect.signature(ctx.submit_cycle_fn)
            extra_kw: dict[str, object] = {}
            # Inspect candidate typed metadata keyword arguments against hook signature.
            for k, v in (
                ("frappe_queue", resolved_meta.frappe_queue),
                # Include priority and canonical SOP spec ID when accepted by caller hook.
                ("priority", resolved_meta.priority),
                ("sop_id", resolved_meta.sop_id),
            ):
                # Support both explicit named parameters and `**kwargs` test stubs cleanly.
                if k in sig.parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
                    extra_kw[k] = v
            # Delegate to injected cycle-submission callable (supports test stubs cleanly).
            ticket_id, ticket_url = ctx.submit_cycle_fn(
                rel_path,
                page_title,
                cycle_label,
                # Forward extracted checklist items and template revision/SHA-256 provenance.
                items,
                template_sha256=tpl_sha,
                template_revision=rev,
                # Attribute ticket creation to verified caller email and RBAC role.
                actor_email=actor,
                role=role,
                **extra_kw,
            )
        else:
            # Submit directly via module-level Frappe bridge when no custom hook is bound.
            ticket_id, ticket_url = submit_cookbook_cycle_to_frappe(
                rel_path,
                page_title,
                cycle_label,
                # Forward checklist steps and immutable template provenance.
                items,
                template_sha256=tpl_sha,
                template_revision=rev,
                # Forward verified actor identity and active Frappe/Cookbook origins.
                actor_email=actor,
                role=role,
                frappe_url=ctx.frappe_url,
                # Forward public link origins and role-email fallback map.
                frappe_public_origin=ctx.frappe_public_origin,
                cookbook_public_url=ctx.cookbook_public_url,
                role_emails=ctx.role_emails,
                # Forward typed Frappe queue, priority, and linked SOP identifier.
                frappe_queue=resolved_meta.frappe_queue,
                priority=resolved_meta.priority,
                sop_id=resolved_meta.sop_id,
            )
    except (requests.RequestException, ValueError) as exc:
        # Surface Frappe Desk outages cleanly as HTTP 502 Bad Gateway.
        handler._send_bytes(json.dumps({"error": str(exc)}).encode("utf-8"), "application/json", HTTPStatus.BAD_GATEWAY)
        return

    # Persist cycle execution record and chained `start_cycle_run` audit row atomically.
    rec = ctx.store.record_cycle_run(
        rel_path,
        cycle_label,
        # Pin template revision, SHA-256 digest, and checklist item count.
        template_revision=rev,
        template_sha256=tpl_sha,
        checklist_count=len(items),
        # Store newly created Frappe ticket reference and initiating staff identity.
        frappe_ticket_id=ticket_id,
        frappe_ticket_url=ticket_url,
        actor_email=actor,
        # Tag run with caller RBAC role and optional owning office desk.
        actor_role=role,
        office_id=office_id_for_path(ctx.source_dir, rel_path),
    )
    # Auto-link or spawn a matching /projects/ Epic for this Cookbook SOP cycle run.
    linked_epic_id = req.epic_id
    try:
        # Lazily import ProjectsStore to avoid circular module loading at startup.
        import projects_store as _projects_store

        pstore = _projects_store.ProjectsStore()
        # Spawn a matching Epic automatically when the caller did not specify an existing epic_id.
        if not linked_epic_id:
            if resolved_meta.sop_id:
                # Spawn from the canonical sop_specs.yaml template using root-relative Cookbook links.
                spawned = pstore.spawn_epic_from_sop(
                    resolved_meta.sop_id,
                    cycle_label=cycle_label,
                    owner_office=office_id_for_path(ctx.source_dir, rel_path),
                    # Attribute Epic creation to the verified caller email and RBAC role.
                    actor_email=actor,
                    actor_role=role,
                    cookbook_public_url="/cookbook",
                )
            else:
                # Spawn from a custom campus Cookbook page checklist when no sop_id is declared.
                spawned = pstore.spawn_epic_from_sop(
                    cookbook_path=rel_path,
                    cookbook_title=page_title,
                    cycle_label=cycle_label,
                    # Bind office ownership and actor attribution cleanly on the spawned Epic.
                    owner_office=office_id_for_path(ctx.source_dir, rel_path),
                    actor_email=actor,
                    actor_role=role,
                    # Store root-relative /cookbook path so SQLite links work on any host.
                    cookbook_public_url="/cookbook",
                )
            # Capture the resolved Epic slug returned by spawn_epic_from_sop.
            linked_epic_id = str(spawned.get("epic_id") or "")
        # Attach the newly spawned Frappe ticket to the Epic and mirror custom_epic_id in Frappe.
        if linked_epic_id and pstore.get_epic(linked_epic_id) is not None:
            pstore.add_link(
                linked_epic_id,
                # Identify link as a live Frappe ticket referencing ticket_id.
                link_type="frappe_ticket",
                ref_id=ticket_id,
                # Store cycle title, ticket URL, and SLA metadata for Projects rollups.
                label=f"{page_title} ({cycle_label})",
                url=ticket_url,
                meta={"priority": resolved_meta.priority, "status": "Open", "queue": resolved_meta.frappe_queue},
                # Record actor email and RBAC role on the audit link mutation.
                actor_email=actor,
                actor_role=role,
            )
            # Best-effort stamp of custom_epic_id back onto the live Frappe HD Ticket.
            import projects_api as _projects_api

            _projects_api._sync_frappe_ticket_epic_id(ctx.frappe_url, [ticket_id], linked_epic_id)
    except (OSError, ValueError, ImportError):
        # Keep Cookbook cycle run resilient even if Projects SQLite or Frappe sync is unavailable.
        pass
    log_event(ctx.logger, logging.INFO, "Cookbook cycle run started", path=rel_path, cycle=cycle_label, ticket_id=ticket_id, role=role)
    # Serialize the combined ticket, Kanban, Epic, and SOP provenance JSON response.
    handler._send_bytes(
        json.dumps(
            {
                # Signal newly created Kanban/Frappe cycle ticket.
                "status": "created",
                "already_exists": False,
                "cycle_label": rec["cycle_label"],
                # Return live Helpdesk ticket and Kanban board URLs.
                "ticket_id": ticket_id,
                "ticket_url": ticket_url,
                "kanban_url": f"{ctx.frappe_public_origin}/kanban/",
                # Expose linked Projects Epic ID and workspace route for direct navigation.
                "epic_id": linked_epic_id,
                "projects_url": "/projects/",
                "checklist_count": len(items),
                # Return immutable template revision and SHA-256 provenance digest.
                "template_revision": rev,
                "template_sha256": tpl_sha,
                # Return typed SOP ID, Frappe queue, priority, and stable checklist step IDs.
                "sop_id": resolved_meta.sop_id,
                "frappe_queue": resolved_meta.frappe_queue,
                # Expose resolved ticket priority and ordered step IDs for UI badges.
                "priority": resolved_meta.priority,
                "step_ids": [str(it["step_id"]) for it in items if it.get("step_id")],
            }
        ).encode("utf-8"),
        # Deliver JSON response for immediate Cookbook header pill update.
        "application/json",
    )


_POST_ROUTES: dict[str, Callable[[_CookbookRequestHandler, CookbookContext, str, dict[str, object]], None]] = {
    "/cookbook-api/lock": _handle_lock,
    "/cookbook-api/unlock": _handle_unlock,
    "/cookbook-api/create-tab": _handle_create_tab,
    "/cookbook-api/create": _handle_create_page,
    "/cookbook-api/delete-page": _handle_delete_page,
    "/cookbook-api/delete-tab": _handle_delete_tab,
    "/cookbook-api/reset": _handle_reset,
    "/cookbook-api/save": _handle_save,
    "/cookbook-api/cycle-run": _handle_cycle_run,
}


def handle_cookbook_post(
    handler: _CookbookRequestHandler,
    ctx: CookbookContext,
    path: str,
    role: str,
    payload: dict[str, object],
) -> bool:
    """Handle Cookbook CMS ``POST /cookbook-api/*`` routes; return ``True`` if handled.

    Args:
        handler: Active HTTP request handler.
        ctx: Cookbook CMS dependency context.
        path: Request path string.
        role: Verified caller RBAC role.
        payload: Parsed JSON request body dictionary.

    Returns:
        ``True`` if ``path`` matched a registered Cookbook POST route, else ``False``.
    """
    # Dispatch matching Cookbook POST handler cleanly via `_POST_ROUTES`.
    route = _POST_ROUTES.get(path)
    if route is None:
        return False
    # Invoke route handler and signal route consumption to caller.
    route(handler, ctx, role, payload)
    return True
