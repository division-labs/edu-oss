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
    """Validate an incoming Cookbook JSON payload with Pydantic v2, returning 400 on failure."""
    try:
        return model_cls.model_validate(payload)
    except ValidationError as exc:
        handler._send_bytes(
            json.dumps({"error": format_validation_error(exc)}).encode("utf-8"),
            "application/json",
            HTTPStatus.BAD_REQUEST,
        )
        return None

_MODULE_CACHE: dict[tuple[str, int], dict[str, Any]] = {}
_MODULE_CACHE_LOCK = threading.Lock()


class _CookbookRequestHandler(Protocol):
    path: str

    def _resolve_user_email(self) -> str: ...

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        status: int = HTTPStatus.OK,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None: ...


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
    """Load a hyphenated-path Python module via `load_python_module` with `(path, mtime_ns)` caching."""
    from eduoss.core.env import load_python_module

    resolved = mod_path.resolve()
    mtime_ns = resolved.stat().st_mtime_ns
    cache_key = (str(resolved), mtime_ns)
    with _MODULE_CACHE_LOCK:
        cached = _MODULE_CACHE.get(cache_key)
        if cached is not None:
            return cached
    cache_slug = hashlib.sha256(f"{resolved}:{mtime_ns}".encode("utf-8")).hexdigest()[:12]
    loaded = vars(load_python_module(f"_eduoss_cached_{cache_slug}", resolved))
    with _MODULE_CACHE_LOCK:
        _MODULE_CACHE[cache_key] = loaded
    return loaded


def resolve_cookbook_target(source_dir: Path, rel_path: str) -> Path | None:
    """Resolve `rel_path` strictly inside `source_dir`, returning `None` on traversal or empty path."""
    if not rel_path:
        return None
    root_resolved = source_dir.resolve()
    target = (source_dir / rel_path).resolve()
    if not target.is_relative_to(root_resolved) or target == root_resolved:
        return None
    return target


def office_id_for_path(source_dir: Path, rel_path: str) -> str:
    """Resolve optional `owner_office` desk identifier from `_custom_tabs.json` for `rel_path`."""
    section = rel_path.strip("/").split("/", 1)[0]
    if not section:
        return ""
    tabs_file = source_dir / "_custom_tabs.json"
    if not tabs_file.is_file():
        return ""
    try:
        tabs = json.loads(tabs_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if isinstance(tabs, list):
        for item in tabs:
            if not isinstance(item, dict):
                continue
            try:
                spec = CustomTabSpec.model_validate(item)
            except ValidationError:
                continue
            if spec.slug == section:
                return spec.owner_office
    return ""


def desk_groups_for_path(source_dir: Path, rel_path: str, *, offices_json: str) -> set[str]:
    r"""Resolve optional office-desk OIDC groups from `_custom_tabs.json` + `EDUOSS_OFFICES_JSON`."""
    owner_office = office_id_for_path(source_dir, rel_path)
    if not owner_office or not offices_json.strip():
        return set()
    try:
        offices = json.loads(offices_json)
    except json.JSONDecodeError:
        return set()
    groups: set[str] = set()
    if isinstance(offices, list):
        for off in offices:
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
    r"""Instantiate a tracked Frappe HD Ticket / EduOSS Kanban card from a Cookbook SOP checklist."""
    client = SharedFrappeClient(frappe_url, timeout=10)

    resolved_meta = resolve_page_metadata(page_path, f"# {page_title}\n")
    queue = (frappe_queue or "").strip() or resolved_meta.frappe_queue
    eff_priority = (priority or "").strip() or resolved_meta.priority
    eff_sop_id = (sop_id or "").strip() or resolved_meta.sop_id

    slug = page_path[:-3] if page_path.endswith(".md") else page_path
    if slug == "index":
        cookbook_url = f"{cookbook_public_url}/"
    elif slug.endswith("/index"):
        cookbook_url = f"{cookbook_public_url}/{slug[:-len('index')]}"
    else:
        cookbook_url = f"{cookbook_public_url}/{slug}/"

    from frappe_client import render_ticket_brief_html

    detail_items: list[tuple[str, str]] = [
        ("SOP template", f"{page_title} ({page_path})"),
        ("Cycle", cycle_label),
    ]
    if eff_sop_id:
        detail_items.append(("SOP ID", eff_sop_id))
    detail_items.append(("Template version", f"revision {template_revision} ({template_sha256[:12]})"))

    step_items: list[str] = []
    for item in items:
        sec = str(item.get("section") or "").strip()
        step_id = str(item.get("step_id") or "").strip()
        mark = "[Done] " if item.get("checked") else ""
        prefix_parts = [p for p in (sec, step_id) if p]
        prefix = f"({' / '.join(prefix_parts)}) " if prefix_parts else ""
        step_items.append(f"{mark}{prefix}{item.get('text', '')}")

    kanban_url = f"{frappe_public_origin}/kanban/" if frappe_public_origin else "/kanban/"
    description = render_ticket_brief_html(
        summary=f"Scheduled SOP cycle ticket for {page_title} ({cycle_label}).",
        deliverable="Complete the checklist items below and record any required sign-offs before closing the cycle.",
        details=detail_items,
        next_steps=step_items,
        links=(
            (f"Cookbook SOP: {page_title}", cookbook_url),
            ("Frappe Kanban Board", kanban_url),
        ),
    )

    raised_by = actor_email or role_emails.get(role, f"{role}@eduoss.local")
    ticket_id = client.create_ticket(
        subject=f"[Cycle: {cycle_label}] {page_title}",
        description=description,
        priority=eff_priority,
        agent_group=queue,
        ticket_type="Strategic Project Proposal",
        raised_by=raised_by,
    )
    return ticket_id, f"{frappe_public_origin}/helpdesk/tickets/{ticket_id}"


def _is_cookbook_gitops_locked() -> bool:
    return (
        os.getenv("EDUOSS_COOKBOOK_MODE", "").strip().lower() == "gitops_locked"
        or os.getenv("EDUOSS_RBAC_MODE", "").strip().lower() == "gitops_locked"
    )


def _header_cookbook_offices(handler: _CookbookRequestHandler) -> set[str] | None:
    hdrs = getattr(handler, "headers", None)
    if hdrs is None:
        return None
    raw = str(hdrs.get("X-Eduoss-Cookbook-Offices") or "").strip()
    if not raw:
        return None
    return {tok.strip().lower() for tok in raw.split(",") if tok.strip()}


def _require_editor(
    handler: _CookbookRequestHandler,
    ctx: CookbookContext,
    role: str,
    message: str,
    *,
    rel_path: str = "",
) -> bool:
    if _is_cookbook_gitops_locked():
        handler._send_bytes(
            json.dumps(
                {"error": "Cookbook editing is disabled in gitops_locked mode; submit changes via Git PR."}
            ).encode("utf-8"),
            "application/json",
            HTTPStatus.FORBIDDEN,
        )
        return False
    offices = _header_cookbook_offices(handler)
    owner_office = office_id_for_path(ctx.source_dir, rel_path) if rel_path else ""
    if offices is not None:
        if "all" in offices or (owner_office and owner_office in offices):
            return True
        if owner_office:
            handler._send_bytes(
                json.dumps(
                    {"error": f"Cookbook desk '{owner_office}' is not granted to your active role."}
                ).encode("utf-8"),
                "application/json",
                HTTPStatus.FORBIDDEN,
            )
            return False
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
    """Handle Cookbook CMS `GET /cookbook-api/*` routes; return `True` if handled."""
    if clean_path == "/cookbook-api/session":
        build_mod = load_cached_module(ctx.mod_path)
        tabs_info = build_mod["get_cookbook_tab_summary"]()
        gitops_locked = _is_cookbook_gitops_locked()
        offices = _header_cookbook_offices(handler)
        can_edit = (not gitops_locked) and (role in ctx.edit_roles or bool(offices))
        handler._send_bytes(
            json.dumps(
                {
                    "role": role,
                    "can_edit": can_edit,
                    "gitops_locked": gitops_locked,
                    "cookbook_offices": sorted(offices) if offices is not None else [],
                    **tabs_info,
                }
            ).encode("utf-8"),
            "application/json",
        )
        return True

    if clean_path == "/cookbook-api/lock":
        qs = parse_qs(urlparse(handler.path).query)
        rel_path = (qs.get("path") or [""])[0].strip()
        actor = handler._resolve_user_email() or role
        source_file = resolve_cookbook_target(ctx.source_dir, rel_path) if rel_path else None
        status_obj = ctx.store.get_lock_status(
            rel_path,
            actor,
            include_actor=(role in ctx.edit_roles),
            source_file=source_file,
        )
        handler._send_bytes(json.dumps(status_obj).encode("utf-8"), "application/json")
        return True

    if clean_path == "/cookbook-api/audit":
        if role not in ctx.edit_roles:
            handler._send_bytes(
                b'{"error":"Cookbook audit log requires Admin or IR Analyst role."}',
                "application/json",
                HTTPStatus.FORBIDDEN,
            )
            return True
        qs = parse_qs(urlparse(handler.path).query)
        rel_path = (qs.get("path") or [""])[0].strip() or None
        office_id = (qs.get("office") or [""])[0].strip().lower() or None
        try:
            limit = int((qs.get("limit") or ["50"])[0])
        except ValueError:
            limit = 50
        events = ctx.store.list_audit_events(rel_path, office_id=office_id, limit=limit)
        chain_ok, total_events = ctx.store.verify_chain()
        handler._send_bytes(
            json.dumps({"events": events, "chain_valid": chain_ok, "total_events": total_events}).encode("utf-8"),
            "application/json",
        )
        return True

    if clean_path == "/cookbook-api/cycle-runs":
        qs = parse_qs(urlparse(handler.path).query)
        rel_path = (qs.get("path") or [""])[0].strip() or None
        cal = ctx.calendar_provider()
        default_cycle = str(cal.get("planning_cycle_code") or cal.get("fiscal_year_label") or datetime.now(UTC).strftime("%Y"))
        runs = ctx.store.list_cycle_runs(rel_path, limit=20)
        handler._send_bytes(
            json.dumps(
                {
                    "path": rel_path or "",
                    "default_cycle": default_cycle,
                    "kanban_url": f"{ctx.frappe_public_origin}/kanban/",
                    "runs": runs,
                }
            ).encode("utf-8"),
            "application/json",
        )
        return True

    if clean_path == "/cookbook-api/page":
        if role not in ctx.edit_roles:
            handler._send_bytes(
                b'{"error":"Cookbook editing requires Admin or IR Analyst role."}',
                "application/json",
                HTTPStatus.FORBIDDEN,
            )
            return True
        qs = parse_qs(urlparse(handler.path).query)
        rel_path = (qs.get("path") or [""])[0].strip()
        actor = handler._resolve_user_email() or role
        lock_st = ctx.store.get_lock_status(rel_path, actor)
        if lock_st["locked"] and not lock_st["is_mine"]:
            handler._send_bytes(
                json.dumps({**lock_st, "error": f"Page is currently locked by {lock_st['holder']}."}).encode("utf-8"),
                "application/json",
                HTTPStatus.LOCKED,
            )
            return True
        build_mod = load_cached_module(ctx.mod_path)
        editable = set(build_mod["get_editable_cookbook_pages"]())
        if rel_path not in editable:
            handler._send_bytes(b'{"error":"Page is generated or not editable."}', "application/json", HTTPStatus.BAD_REQUEST)
            return True
        target = resolve_cookbook_target(ctx.source_dir, rel_path)
        if target is None or not target.is_file():
            handler._send_bytes(b'{"error":"Cookbook source page not found."}', "application/json", HTTPStatus.NOT_FOUND)
            return True
        generated_pages = set(build_mod.get("GENERATED_COOKBOOK_PAGES", ()))
        raw_page = target.read_text(encoding="utf-8")
        fm_model, _raw_fm, body_md = split_yaml_frontmatter(raw_page)
        page_meta = resolve_page_metadata(rel_path, raw_page)
        handler._send_bytes(
            json.dumps(
                {
                    "path": rel_path,
                    "content": body_md,
                    "frontmatter": fm_model.model_dump(exclude_none=True) if fm_model is not None else {},
                    "metadata": page_meta.to_dict(),
                    "is_generated": rel_path in generated_pages,
                }
            ).encode("utf-8"),
            "application/json",
        )
        return True

    return False


def _handle_create_tab(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    if not _require_editor(handler, ctx, role, "Cookbook tab creation requires Admin or IR Analyst role."):
        return
    req = _validate_payload(handler, CookbookCreateTabRequest, payload)
    if req is None:
        return
    title = req.title
    build_mod = load_cached_module(ctx.mod_path)
    max_len = int(build_mod["MAX_TAB_TITLE_LEN"])
    max_tabs = int(build_mod["MAX_TAB_SLOTS"])
    if not title or len(title) > max_len:
        handler._send_bytes(
            json.dumps({"error": f"Tab title must be 1-{max_len} characters."}).encode("utf-8"),
            "application/json",
            HTTPStatus.BAD_REQUEST,
        )
        return
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "custom-tab"
    rel_path = f"{slug}/index.md"
    target = resolve_cookbook_target(ctx.source_dir, rel_path)
    if target is None:
        handler._send_bytes(b'{"error":"Invalid cookbook tab path."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    with ctx.edit_lock:
        tabs_summary = build_mod["get_cookbook_tab_summary"]()
        if int(tabs_summary["tab_count"]) >= max_tabs:
            handler._send_bytes(
                json.dumps({"error": f"Maximum of {max_tabs} Cookbook tab slots reached."}).encode("utf-8"),
                "application/json",
                HTTPStatus.BAD_REQUEST,
            )
            return
        tabs_file = ctx.source_dir / "_custom_tabs.json"
        existing_raw = json.loads(tabs_file.read_text(encoding="utf-8")) if tabs_file.is_file() else []
        tab_list = [x for x in (existing_raw if isinstance(existing_raw, list) else []) if isinstance(x, dict)]
        if slug in build_mod["ALLOWED_CUSTOM_SECTIONS"] or any(x.get("slug") == slug for x in tab_list):
            handler._send_bytes(b'{"error":"A Cookbook tab with that name already exists."}', "application/json", HTTPStatus.BAD_REQUEST)
            return
        owner_office = req.owner_office
        validated_tab = CustomTabSpec(slug=slug, title=title, owner_office=owner_office)
        tab_entry: dict[str, str] = {"slug": validated_tab.slug, "title": validated_tab.title, "path": rel_path}
        if validated_tab.owner_office:
            tab_entry["owner_office"] = validated_tab.owner_office
        tab_list.append(tab_entry)
        tabs_file.parent.mkdir(parents=True, exist_ok=True)
        tabs_file.write_text(json.dumps(tab_list, indent=2) + "\n", encoding="utf-8")
        starter_fm = CookbookFrontmatter(
            brief=f"Certified recipes, governance rules, and runbooks for {title}.",
            owner=owner_office or "Institutional Research",
            owner_office=owner_office,
            frappe_queue="ir-core-analytics",
            priority="Medium",
            review_cycle="annual",
        )
        initial_md = attach_yaml_frontmatter(
            f"# {title}\n\n## Overview\n\nAdd certified recipes, governance rules, or runbooks for **{title}** here.\n",
            starter_fm,
        )
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(initial_md, encoding="utf-8")
        build_mod["main"]()
        actor = handler._resolve_user_email() or role
        ctx.store.record_mutation(
            "tab",
            slug,
            "create_tab",
            actor,
            role,
            office_id=owner_office,
            title=title,
            summary=f"Created Cookbook tab '{title}'",
        )
        ctx.store.record_mutation(
            "page",
            rel_path,
            "create",
            actor,
            role,
            parent_key=slug,
            office_id=owner_office,
            title=title,
            content=target.read_text(encoding="utf-8"),
            summary=f"Created tab index page '{rel_path}'",
        )
    log_event(ctx.logger, logging.INFO, "Cookbook tab created", slug=slug, path=rel_path, role=role)
    handler._send_bytes(
        json.dumps({"status": "created", "slug": slug, "path": rel_path, "url": f"/cookbook/{slug}/"}).encode("utf-8"),
        "application/json",
    )


def _handle_create_page(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    if not _require_editor(handler, ctx, role, "Cookbook page creation requires Admin or IR Analyst role."):
        return
    req = _validate_payload(handler, CookbookCreatePageRequest, payload)
    if req is None:
        return
    sec = req.section.lower()
    title = req.title
    build_mod = load_cached_module(ctx.mod_path)
    allowed_sections = build_mod["get_allowed_sections"]()
    if sec not in allowed_sections or not title:
        handler._send_bytes(b'{"error":"Invalid section or empty title."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "custom-page"
    rel_path = f"{sec}/{slug}.md"
    target = resolve_cookbook_target(ctx.source_dir, rel_path)
    if target is None:
        handler._send_bytes(b'{"error":"Invalid cookbook path."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    with ctx.edit_lock:
        manifest_file = ctx.source_dir / "_custom_pages.json"
        existing_raw = json.loads(manifest_file.read_text(encoding="utf-8")) if manifest_file.is_file() else []
        custom_list = [x for x in (existing_raw if isinstance(existing_raw, list) else []) if isinstance(x, dict)]
        if not any(x.get("path") == rel_path for x in custom_list):
            custom_list.append({"section": sec, "path": rel_path, "title": title})
            manifest_file.parent.mkdir(parents=True, exist_ok=True)
            manifest_file.write_text(json.dumps(custom_list, indent=2) + "\n", encoding="utf-8")
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            desk_office = office_id_for_path(ctx.source_dir, rel_path)
            starter_fm = CookbookFrontmatter(
                brief=f"Institutional documentation and certified recipes for {title}.",
                owner=desk_office or "Institutional Research",
                owner_office=desk_office,
                frappe_queue="ir-core-analytics",
                priority="Medium",
                review_cycle="annual",
            )
            target.write_text(
                attach_yaml_frontmatter(
                    f"# {title}\n\n## Overview\n\nAdd your institutional documentation or SQL recipes here.\n",
                    starter_fm,
                ),
                encoding="utf-8",
            )
        build_mod["main"]()
        actor = handler._resolve_user_email() or role
        ctx.store.record_mutation(
            "page",
            rel_path,
            "create",
            actor,
            role,
            parent_key=sec,
            office_id=office_id_for_path(ctx.source_dir, rel_path),
            title=title,
            content=target.read_text(encoding="utf-8"),
            summary=f"Created page '{title}' in '{sec}'",
        )
    log_event(ctx.logger, logging.INFO, "Cookbook page created", path=rel_path, role=role)
    handler._send_bytes(json.dumps({"status": "created", "path": rel_path}).encode("utf-8"), "application/json")


def _handle_delete_page(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    if not _require_editor(handler, ctx, role, "Cookbook page deletion requires Admin or IR Analyst role."):
        return
    req = _validate_payload(handler, CookbookPathRequest, payload)
    if req is None:
        return
    rel_path = req.path
    target = resolve_cookbook_target(ctx.source_dir, rel_path)
    if target is None:
        handler._send_bytes(b'{"error":"Invalid cookbook page path."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    build_mod = load_cached_module(ctx.mod_path)
    section_home_urls = {
        "cookbook": "/cookbook/cookbook/",
        "governance": "/cookbook/governance/business-glossary-and-metrics/",
        "runbooks": "/cookbook/architecture/dual-server-lakehouse/",
        "guides": "/cookbook/guides/campus-data-literacy/",
    }
    with ctx.edit_lock:
        manifest_file = ctx.source_dir / "_custom_pages.json"
        existing_raw = json.loads(manifest_file.read_text(encoding="utf-8")) if manifest_file.is_file() else []
        custom_list = [x for x in (existing_raw if isinstance(existing_raw, list) else []) if isinstance(x, dict)]
        matched = [x for x in custom_list if x.get("path") == rel_path]
        if not matched:
            handler._send_bytes(b'{"error":"Only custom Cookbook pages can be deleted."}', "application/json", HTTPStatus.BAD_REQUEST)
            return
        sec = str(matched[0].get("section", "")).strip()
        remaining = [x for x in custom_list if x.get("path") != rel_path]
        manifest_file.write_text(json.dumps(remaining, indent=2) + "\n", encoding="utf-8")
        if target.is_file():
            target.unlink()
        build_mod["main"]()
        actor = handler._resolve_user_email() or role
        ctx.store.record_mutation(
            "page",
            rel_path,
            "delete",
            actor,
            role,
            parent_key=sec,
            office_id=office_id_for_path(ctx.source_dir, rel_path),
            summary=f"Deleted custom page '{rel_path}'",
        )
    redirect_url = section_home_urls.get(sec, f"/cookbook/{sec}/" if sec else "/cookbook/")
    log_event(ctx.logger, logging.INFO, "Cookbook page deleted", path=rel_path, role=role)
    handler._send_bytes(json.dumps({"status": "deleted", "path": rel_path, "redirect_url": redirect_url}).encode("utf-8"), "application/json")


def _handle_delete_tab(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    if not _require_editor(handler, ctx, role, "Cookbook tab deletion requires Admin or IR Analyst role."):
        return
    req = _validate_payload(handler, CookbookDeleteTabRequest, payload)
    if req is None:
        return
    slug = req.slug
    build_mod = load_cached_module(ctx.mod_path)
    if not slug or slug in build_mod["ALLOWED_CUSTOM_SECTIONS"]:
        handler._send_bytes(b'{"error":"Built-in Cookbook tabs cannot be deleted."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    target_dir = resolve_cookbook_target(ctx.source_dir, slug)
    if target_dir is None:
        handler._send_bytes(b'{"error":"Invalid cookbook tab slug."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    with ctx.edit_lock:
        tabs_file = ctx.source_dir / "_custom_tabs.json"
        existing_raw = json.loads(tabs_file.read_text(encoding="utf-8")) if tabs_file.is_file() else []
        tab_list = [x for x in (existing_raw if isinstance(existing_raw, list) else []) if isinstance(x, dict)]
        if not any(x.get("slug") == slug for x in tab_list):
            handler._send_bytes(b'{"error":"Custom Cookbook tab not found."}', "application/json", HTTPStatus.NOT_FOUND)
            return
        tabs_file.write_text(
            json.dumps([x for x in tab_list if x.get("slug") != slug], indent=2) + "\n",
            encoding="utf-8",
        )
        manifest_file = ctx.source_dir / "_custom_pages.json"
        if manifest_file.is_file():
            pages_raw = json.loads(manifest_file.read_text(encoding="utf-8"))
            if isinstance(pages_raw, list):
                kept = [x for x in pages_raw if isinstance(x, dict) and x.get("section") != slug]
                manifest_file.write_text(json.dumps(kept, indent=2) + "\n", encoding="utf-8")
        if target_dir.is_dir():
            shutil.rmtree(target_dir)
        build_mod["main"]()
        actor = handler._resolve_user_email() or role
        ctx.store.record_mutation(
            "tab",
            slug,
            "delete_tab",
            actor,
            role,
            summary=f"Deleted custom tab '{slug}'",
        )
    log_event(ctx.logger, logging.INFO, "Cookbook tab deleted", slug=slug, role=role)
    handler._send_bytes(json.dumps({"status": "deleted", "slug": slug, "redirect_url": "/cookbook/"}).encode("utf-8"), "application/json")


def _handle_reset(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    if not _require_editor(handler, ctx, role, "Cookbook reset requires Admin or IR Analyst role."):
        return
    req = _validate_payload(handler, CookbookPathRequest, payload)
    if req is None:
        return
    rel_path = req.path
    build_mod = load_cached_module(ctx.mod_path)
    generated_pages = set(build_mod.get("GENERATED_COOKBOOK_PAGES", ()))
    if rel_path not in generated_pages:
        handler._send_bytes(b'{"error":"Only generated pages support reset."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    target = resolve_cookbook_target(ctx.source_dir, rel_path)
    if target is None:
        handler._send_bytes(b'{"error":"Invalid cookbook path."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    with ctx.edit_lock:
        if target.is_file():
            target.unlink()
        build_mod["main"]()
        refreshed = target.read_text(encoding="utf-8") if target.is_file() else ""
        actor = handler._resolve_user_email() or role
        ctx.store.record_mutation(
            "page",
            rel_path,
            "reset",
            actor,
            role,
            parent_key=rel_path.split("/", 1)[0] if "/" in rel_path else "",
            office_id=office_id_for_path(ctx.source_dir, rel_path),
            content=refreshed,
            summary=f"Reset generated page '{rel_path}'",
        )
    handler._send_bytes(json.dumps({"status": "reset", "path": rel_path, "content": refreshed}).encode("utf-8"), "application/json")


def _handle_lock(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    req = _validate_payload(handler, CookbookPathRequest, payload)
    if req is None:
        return
    rel_path = req.path
    if not _require_editor(handler, ctx, role, "Cookbook editing requires Admin or IR Analyst role.", rel_path=rel_path):
        return
    if not rel_path:
        handler._send_bytes(b'{"error":"path is required."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    actor = handler._resolve_user_email() or role
    ok, lock_info = ctx.store.acquire_lock(rel_path, actor, ttl_s=ctx.lock_ttl_s)
    handler._send_bytes(
        json.dumps(lock_info).encode("utf-8"),
        "application/json",
        HTTPStatus.OK if ok else HTTPStatus.LOCKED,
    )


def _handle_unlock(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    req = _validate_payload(handler, CookbookUnlockRequest, payload)
    if req is None:
        return
    rel_path = req.path
    if not _require_editor(handler, ctx, role, "Cookbook editing requires Admin or IR Analyst role.", rel_path=rel_path):
        return
    actor = handler._resolve_user_email() or role
    res = ctx.store.release_lock(rel_path, actor, force=(role == "admin" and req.force))
    handler._send_bytes(json.dumps(res).encode("utf-8"), "application/json")


def _handle_save(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    req = _validate_payload(handler, CookbookSaveRequest, payload)
    if req is None:
        return
    rel_path = req.path
    if not _require_editor(handler, ctx, role, "Cookbook editing requires Admin or IR Analyst role.", rel_path=rel_path):
        return
    new_content = req.content
    actor = handler._resolve_user_email() or role
    lock_st = ctx.store.get_lock_status(rel_path, actor)
    if lock_st["locked"] and not lock_st["is_mine"]:
        handler._send_bytes(
            json.dumps({**lock_st, "error": f"Page is currently locked by {lock_st['holder']}."}).encode("utf-8"),
            "application/json",
            HTTPStatus.LOCKED,
        )
        return
    build_mod = load_cached_module(ctx.mod_path)
    max_table_cols = int(build_mod.get("MAX_TABLE_COLS", 6))
    if find_oversized_table_rows(new_content, max_cols=max_table_cols):
        handler._send_bytes(
            json.dumps(
                {"error": f"Cookbook tables are limited to {max_table_cols} columns so content fits cleanly on screen."}
            ).encode("utf-8"),
            "application/json",
            HTTPStatus.BAD_REQUEST,
        )
        return
    editable = set(build_mod["get_editable_cookbook_pages"]())
    if rel_path not in editable:
        handler._send_bytes(b'{"error":"Page is generated or not editable."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    target = resolve_cookbook_target(ctx.source_dir, rel_path)
    if target is None:
        handler._send_bytes(b'{"error":"Invalid cookbook path."}', "application/json", HTTPStatus.BAD_REQUEST)
        return
    try:
        new_fm, _new_raw_fm, _new_body = split_yaml_frontmatter(new_content)
    except (ValueError, ValidationError) as exc:
        handler._send_bytes(
            json.dumps({"error": f"Invalid YAML frontmatter: {exc}"}).encode("utf-8"),
            "application/json",
            HTTPStatus.BAD_REQUEST,
        )
        return
    with ctx.edit_lock:
        content_to_write = new_content
        if new_fm is None and target.is_file():
            try:
                _old_fm, old_raw_fm, _old_body = split_yaml_frontmatter(target.read_text(encoding="utf-8"))
                if old_raw_fm:
                    content_to_write = attach_yaml_frontmatter(new_content, old_raw_fm)
            except (ValueError, ValidationError):
                pass
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content_to_write, encoding="utf-8")
        build_mod["main"]()
        ctx.store.record_mutation(
            "page",
            rel_path,
            "edit",
            actor,
            role,
            parent_key=rel_path.split("/", 1)[0] if "/" in rel_path else "",
            office_id=office_id_for_path(ctx.source_dir, rel_path),
            content=content_to_write,
            summary=f"Published edits to '{rel_path}'",
            release_actor_lock=True,
        )
    log_event(ctx.logger, logging.INFO, "Cookbook page published", path=rel_path, role=role)
    handler._send_bytes(json.dumps({"status": "published", "path": rel_path}).encode("utf-8"), "application/json")


def _handle_cycle_run(handler: _CookbookRequestHandler, ctx: CookbookContext, role: str, payload: dict[str, object]) -> None:
    if not _require_editor(handler, ctx, role, "Starting a Cookbook cycle run requires Admin or IR Analyst role."):
        return
    req = _validate_payload(handler, CookbookCycleRunRequest, payload)
    if req is None:
        return
    rel_path = req.path
    target = resolve_cookbook_target(ctx.source_dir, rel_path)
    if target is None or not target.is_file():
        handler._send_bytes(b'{"error":"Cookbook page not found."}', "application/json", HTTPStatus.NOT_FOUND)
        return
    raw_md = target.read_text(encoding="utf-8")
    resolved_meta = resolve_page_metadata(rel_path, raw_md)
    items = extract_cycle_checklist_items(rel_path, raw_md)
    if not items:
        handler._send_bytes(
            b'{"error":"This Cookbook page does not contain a task checklist to instantiate."}',
            "application/json",
            HTTPStatus.BAD_REQUEST,
        )
        return
    cal = ctx.calendar_provider()
    default_cycle = str(cal.get("planning_cycle_code") or cal.get("fiscal_year_label") or datetime.now(UTC).strftime("%Y"))
    cycle_label = re.sub(r"\s+", " ", str(payload.get("cycle_label") or default_cycle).strip())[:48]
    if not cycle_label:
        handler._send_bytes(b'{"error":"cycle_label is required."}', "application/json", HTTPStatus.BAD_REQUEST)
        return

    existing = ctx.store.get_cycle_run(rel_path, cycle_label)
    if existing is not None:
        handler._send_bytes(
            json.dumps(
                {
                    "status": "existing",
                    "already_exists": True,
                    "cycle_label": existing["cycle_label"],
                    "ticket_id": existing["frappe_ticket_id"],
                    "ticket_url": existing["frappe_ticket_url"],
                    "kanban_url": f"{ctx.frappe_public_origin}/kanban/",
                    "checklist_count": existing["checklist_count"],
                    "template_revision": existing["template_revision"],
                    "template_sha256": existing["template_sha256"],
                    "sop_id": resolved_meta.sop_id,
                    "frappe_queue": resolved_meta.frappe_queue,
                    "priority": resolved_meta.priority,
                    "step_ids": [str(it["step_id"]) for it in items if it.get("step_id")],
                }
            ).encode("utf-8"),
            "application/json",
        )
        return

    page_title = resolved_meta.title
    page_meta, _ = ctx.store.get_resource_bundle(rel_path, include_actor=False, source_file=target)
    rev = int(str(page_meta.get("revision", 0))) if page_meta is not None else 0
    tpl_sha = _cookbook_audit_store._sha256_text(raw_md)
    actor = handler._resolve_user_email() or role
    try:
        if ctx.submit_cycle_fn is not None:
            sig = inspect.signature(ctx.submit_cycle_fn)
            extra_kw: dict[str, object] = {}
            for k, v in (
                ("frappe_queue", resolved_meta.frappe_queue),
                ("priority", resolved_meta.priority),
                ("sop_id", resolved_meta.sop_id),
            ):
                if k in sig.parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
                    extra_kw[k] = v
            ticket_id, ticket_url = ctx.submit_cycle_fn(
                rel_path,
                page_title,
                cycle_label,
                items,
                template_sha256=tpl_sha,
                template_revision=rev,
                actor_email=actor,
                role=role,
                **extra_kw,
            )
        else:
            ticket_id, ticket_url = submit_cookbook_cycle_to_frappe(
                rel_path,
                page_title,
                cycle_label,
                items,
                template_sha256=tpl_sha,
                template_revision=rev,
                actor_email=actor,
                role=role,
                frappe_url=ctx.frappe_url,
                frappe_public_origin=ctx.frappe_public_origin,
                cookbook_public_url=ctx.cookbook_public_url,
                role_emails=ctx.role_emails,
                frappe_queue=resolved_meta.frappe_queue,
                priority=resolved_meta.priority,
                sop_id=resolved_meta.sop_id,
            )
    except (requests.RequestException, ValueError) as exc:
        handler._send_bytes(json.dumps({"error": str(exc)}).encode("utf-8"), "application/json", HTTPStatus.BAD_GATEWAY)
        return

    rec = ctx.store.record_cycle_run(
        rel_path,
        cycle_label,
        template_revision=rev,
        template_sha256=tpl_sha,
        checklist_count=len(items),
        frappe_ticket_id=ticket_id,
        frappe_ticket_url=ticket_url,
        actor_email=actor,
        actor_role=role,
        office_id=office_id_for_path(ctx.source_dir, rel_path),
    )
    # Synergy (#301): auto-link or spawn a matching /projects/ Epic for this Cookbook SOP cycle run.
    linked_epic_id = req.epic_id
    try:
        import projects_store as _projects_store

        pstore = _projects_store.ProjectsStore()
        if not linked_epic_id:
            if resolved_meta.sop_id:
                spawned = pstore.spawn_epic_from_sop(
                    resolved_meta.sop_id,
                    cycle_label=cycle_label,
                    owner_office=office_id_for_path(ctx.source_dir, rel_path),
                    actor_email=actor,
                    actor_role=role,
                    cookbook_public_url="/cookbook",
                )
            else:
                spawned = pstore.spawn_epic_from_sop(
                    cookbook_path=rel_path,
                    cookbook_title=page_title,
                    cycle_label=cycle_label,
                    owner_office=office_id_for_path(ctx.source_dir, rel_path),
                    actor_email=actor,
                    actor_role=role,
                    cookbook_public_url="/cookbook",
                )
            linked_epic_id = str(spawned.get("epic_id") or "")
        if linked_epic_id and pstore.get_epic(linked_epic_id) is not None:
            pstore.add_link(
                linked_epic_id,
                link_type="frappe_ticket",
                ref_id=ticket_id,
                label=f"{page_title} ({cycle_label})",
                url=ticket_url,
                meta={"priority": resolved_meta.priority, "status": "Open", "queue": resolved_meta.frappe_queue},
                actor_email=actor,
                actor_role=role,
            )
            import projects_api as _projects_api

            _projects_api._sync_frappe_ticket_epic_id(ctx.frappe_url, [ticket_id], linked_epic_id)
    except (OSError, ValueError, ImportError):
        pass
    log_event(ctx.logger, logging.INFO, "Cookbook cycle run started", path=rel_path, cycle=cycle_label, ticket_id=ticket_id, role=role)
    handler._send_bytes(
        json.dumps(
            {
                "status": "created",
                "already_exists": False,
                "cycle_label": rec["cycle_label"],
                "ticket_id": ticket_id,
                "ticket_url": ticket_url,
                "kanban_url": f"{ctx.frappe_public_origin}/kanban/",
                "epic_id": linked_epic_id,
                "projects_url": "/projects/",
                "checklist_count": len(items),
                "template_revision": rev,
                "template_sha256": tpl_sha,
                "sop_id": resolved_meta.sop_id,
                "frappe_queue": resolved_meta.frappe_queue,
                "priority": resolved_meta.priority,
                "step_ids": [str(it["step_id"]) for it in items if it.get("step_id")],
            }
        ).encode("utf-8"),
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
    """Handle Cookbook CMS `POST /cookbook-api/*` routes; return `True` if handled."""
    route = _POST_ROUTES.get(path)
    if route is None:
        return False
    route(handler, ctx, role, payload)
    return True
