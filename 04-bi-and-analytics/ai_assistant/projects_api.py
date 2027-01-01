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
    path: str
    headers: Any

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        status: int = HTTPStatus.OK,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None: ...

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
    """Resolve effective `/projects/` console access (`none` | `read` | `write_trigger` | `admin`) via RBAC."""
    if ctx.rbac_level_resolver is not None:
        lvl = str(ctx.rbac_level_resolver(email, role) or "none").strip().lower()
        if lvl in {"none", "read", "write_trigger", "admin"}:
            return lvl
    if role == "admin":
        return "admin"
    try:
        from eduoss.authz.store import DEFAULT_RBAC_DB_PATH, RbacPolicyStore

        if DEFAULT_RBAC_DB_PATH.is_file():
            eff = RbacPolicyStore(DEFAULT_RBAC_DB_PATH).resolve_access_for_caller(email=email, role=role)
            lvl = str(getattr(eff.permissions.consoles, "projects", "none") or "none").strip().lower()
            if lvl in {"none", "read", "write_trigger", "admin"}:
                return lvl
    except (OSError, ValueError, RuntimeError):
        pass
    return "none"


def load_configured_offices() -> list[dict[str, str]]:
    """Load modular multi-office desks from `EDUOSS_OFFICES_JSON` (reusing `OfficeWorkspaceSpec`)."""
    out = [{"office_id": "all", "display_name": "All Offices"}]
    seen = {"all"}
    raw = os.getenv("EDUOSS_OFFICES_JSON", "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                for item in parsed:
                    if not isinstance(item, dict):
                        continue
                    oid = str(item.get("office_id") or "").strip().lower()
                    name = str(item.get("display_name") or oid.upper()).strip()
                    if oid and oid not in seen:
                        seen.add(oid)
                        out.append({"office_id": oid, "display_name": name})
        except ValueError:
            pass
    if len(out) == 1:
        out.append({"office_id": "ir", "display_name": "Institutional Research"})
    return out


def _safe_cookbook_file(source_dir: Path, rel_path: str) -> Path | None:
    clean = rel_path.strip().lstrip("/")
    if not clean or ".." in Path(clean).parts or not clean.endswith(".md"):
        return None
    root = source_dir.resolve()
    cand = (root / clean).resolve()
    try:
        cand.relative_to(root)
    except ValueError:
        return None
    return cand


def parse_cookbook_checklist(source_dir: Path, rel_path: str) -> list[dict[str, Any]]:
    """Extract `- [ ]` / `- [x]` checklist items (with 0-based index) from a Cookbook Markdown file."""
    target = _safe_cookbook_file(source_dir, rel_path)
    if target is None or not target.is_file():
        return []
    items: list[dict[str, Any]] = []
    in_fence = False
    idx = 0
    for line_no, raw_line in enumerate(target.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = _CHECKLIST_LINE_RE.match(raw_line)
        if m:
            items.append(
                {
                    "index": idx,
                    "line_no": line_no,
                    "checked": m.group(2).lower() == "x",
                    "text": m.group(4).strip(),
                    "path": rel_path,
                }
            )
            idx += 1
    return items


def _resolve_allowed_offices(headers: Mapping[str, str], role: str) -> set[str] | None:
    """Return authorized office slugs from verified proxy header, or None for unrestricted (`all`)."""
    if role == "admin":
        return None
    raw = str(headers.get("X-Eduoss-Cookbook-Offices") or "").strip().lower()
    if not raw or raw == "all":
        return None
    parts = {tok.strip() for tok in raw.split(",") if tok.strip()}
    return None if ("all" in parts or not parts) else parts


def _sync_frappe_ticket_epic_id(frappe_url: str, ticket_ids: list[str], epic_id: str) -> None:
    """Best-effort two-way sync of `custom_epic_id` on Frappe `HD Ticket` (attach or clean unlink)."""
    if not ticket_ids or not frappe_url or os.getenv("EDUOSS_DISABLE_FRAPPE_SYNC", "").strip().lower() in {"1", "true", "yes"}:
        return
    try:
        from frappe_client import SharedFrappeClient, resolve_frappe_secret

        user = os.getenv("FRAPPE_USER", "Administrator")
        pwd = resolve_frappe_secret("FRAPPE_PASSWORD", "admin")
        client = SharedFrappeClient(frappe_url, user, pwd, timeout=3)
        for tid in ticket_ids:
            if str(tid).startswith("LOCAL-"):
                continue
            client.session.put(
                f"{client.base_url}/api/resource/HD Ticket/{tid}",
                json={"custom_epic_id": epic_id},
                timeout=3,
            )
    except (requests.RequestException, OSError, ValueError, ImportError):
        return


from eduoss.core.urls import resolve_service_url


def _resolve_public_url(origin: str, raw_url: str, fallback_path: str, *, service: str = "helpdesk") -> str:
    """Resolve relative console links through the shared `resolve_service_url` helper."""
    candidate = (raw_url or "").strip() or fallback_path
    return resolve_service_url(service, candidate, fallback_origin=origin)


def _browser_origin(public_origin: str) -> str:
    """Return empty origin for reverse-proxied same-origin URLs so browser links work on any hostname (localhost, LAN, VPN)."""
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
    """Return checklist items from Cookbook Markdown `- [ ]` checkboxes, falling back to `sop_specs.yaml` steps."""
    items = parse_cookbook_checklist(cookbook_source_dir, rel_path)
    if items:
        return items
    norm_id = sop_id.strip().upper()
    catalog = _projects_store.load_sop_catalog()
    matched = next(
        (
            sp
            for sp in catalog
            if (norm_id and str(sp.get("id") or "").upper() == norm_id)
            or (rel_path and str(sp.get("output_path") or "").strip() == rel_path.strip())
        ),
        None,
    )
    if matched is None:
        return []
    return [
        {
            "index": idx,
            "line_no": idx + 1,
            "checked": False,
            "text": f"{st.get('step_id', '')}: {st.get('title', '')}".strip(": "),
        }
        for idx, st in enumerate(matched.get("steps") or [])
    ]


def _build_enriched_sop_catalog(ctx: ProjectsContext) -> list[dict[str, Any]]:
    """Combine `sop_specs.yaml` runbooks with auto-discovered custom Cookbook checklist pages."""
    browser_cb_origin = _browser_origin(
        ctx.cookbook_public_url[: -len("/cookbook")] if ctx.cookbook_public_url.endswith("/cookbook") else ctx.cookbook_public_url
    )
    catalog: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for sp in _projects_store.load_sop_catalog():
        rel = str(sp.get("output_path") or "").strip()
        if rel:
            seen_paths.add(rel)
        slug = rel[:-3] if rel.endswith(".md") else rel
        catalog.append(
            {
                **sp,
                "source": "sop_spec",
                "cookbook_url": resolve_service_url(
                    "cookbook_page",
                    f"/cookbook/{slug}/" if slug else "/cookbook/",
                    fallback_origin=browser_cb_origin,
                ),
            }
        )
    if ctx.cookbook_source_dir.is_dir():
        for md in sorted(ctx.cookbook_source_dir.rglob("*.md")):
            if md.name.startswith("_"):
                continue
            rel = md.relative_to(ctx.cookbook_source_dir).as_posix()
            if rel in seen_paths:
                continue
            top_dir = rel.split("/", 1)[0].lower() if "/" in rel else ""
            raw_head = ""
            try:
                raw_head = md.read_text(encoding="utf-8", errors="ignore")[:1200]
            except OSError:
                continue
            is_sop_dir = top_dir in {"runbooks", "sops", "onboarding", "cycles"}
            has_sop_meta = "sop_id:" in raw_head
            if not (is_sop_dir or has_sop_meta):
                continue
            checks = parse_cookbook_checklist(ctx.cookbook_source_dir, rel)
            if not checks:
                continue
            seen_paths.add(rel)
            title = md.stem.replace("-", " ").replace("_", " ").title()
            for line in raw_head.splitlines()[:25]:
                if line.startswith("# "):
                    title = line[2:].strip()
                    break
            slug = rel[:-3] if rel.endswith(".md") else rel
            catalog.append(
                {
                    "id": "",
                    "output_path": rel,
                    "title": title,
                    "brief": f"Campus Cookbook checklist ({rel})",
                    "owner": "Campus Cookbook",
                    "cadence": "On demand / Recurring",
                    "frappe_queue": "ir-core-analytics",
                    "priority": "Medium",
                    "step_count": len(checks),
                    "steps": [{"step_id": f"#{c['index'] + 1}", "title": str(c["text"])[:80]} for c in checks[:12]],
                    "source": "cookbook_custom",
                    "cookbook_url": resolve_service_url("cookbook_page", f"/cookbook/{slug}/", fallback_origin=browser_cb_origin),
                }
            )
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
    """Toggle an Epic-scoped SOP checklist item in SQLite (keeping Cookbook SOP templates reusable across cycles)."""
    epic = ctx.store.get_epic(epic_id)
    sop_id = str(epic.get("sop_id") or "") if epic else ""
    base_items = _resolve_sop_checklist_items(ctx.cookbook_source_dir, rel_path, sop_id=sop_id)
    if not base_items:
        raise FileNotFoundError(f"Cookbook page {rel_path!r} not found or has no checklist items.")
    if item_index < 0 or item_index >= len(base_items):
        raise IndexError(f"Checklist item index {item_index} out of range for {rel_path!r}.")
    item_text = str(base_items[item_index]["text"])
    ctx.store.set_checklist_item_state(
        epic_id,
        rel_path,
        item_index,
        checked=checked,
        item_text=item_text,
        actor_email=actor_email,
        actor_role=actor_role,
    )
    overrides = ctx.store.get_checklist_overrides(epic_id, rel_path)
    return [
        {**it, "checked": overrides.get(int(it["index"]), bool(it["checked"]))}
        for it in base_items
    ]


def _fetch_frappe_tickets_live(frappe_url: str) -> list[dict[str, Any]]:
    """Best-effort fetch of live Frappe `HD Ticket` rows (returns `[]` cleanly when Frappe is offline)."""
    if not frappe_url or os.getenv("EDUOSS_DISABLE_FRAPPE_SYNC", "").strip().lower() in {"1", "true", "yes"}:
        return []
    try:
        from frappe_client import SharedFrappeClient, resolve_frappe_secret

        user = os.getenv("FRAPPE_USER", "Administrator")
        pwd = resolve_frappe_secret("FRAPPE_PASSWORD", "admin")
        client = SharedFrappeClient(frappe_url, user, pwd, timeout=3)
        fields = [
            "name",
            "subject",
            "status",
            "priority",
            "ticket_type",
            "agent_group",
            "creation",
            "modified",
            "custom_epic_id",
            "custom_start_date",
            "custom_due_date",
            "custom_effort_band",
            "custom_work_category",
        ]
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
    """Create a pre-tagged `HD Ticket` in Frappe Helpdesk, falling back cleanly if Frappe is offline."""
    if frappe_url and os.getenv("EDUOSS_DISABLE_FRAPPE_SYNC", "").strip().lower() not in {"1", "true", "yes"}:
        try:
            from frappe_client import SharedFrappeClient, resolve_frappe_secret

            user = os.getenv("FRAPPE_USER", "Administrator")
            pwd = resolve_frappe_secret("FRAPPE_PASSWORD", "admin")
            client = SharedFrappeClient(frappe_url, user, pwd, timeout=5)
            extra: dict[str, Any] = {
                "custom_epic_id": epic["epic_id"],
                "custom_start_date": epic.get("start_date") or "",
                "custom_due_date": epic.get("target_end_date") or "",
                "custom_work_category": epic.get("work_category") or "strategic_project",
            }
            if effort_band:
                extra["custom_effort_band"] = effort_band
            tid = client.create_ticket(
                subject=subject,
                description=description,
                priority=priority,
                agent_group=queue,
                ticket_type=ticket_type,
                raised_by=raised_by,
                extra=extra,
            )
            return tid, f"{frappe_public_origin.rstrip('/')}/helpdesk/tickets/{tid}", True
        except (requests.RequestException, OSError, ValueError, ImportError):
            pass
    local_id = f"LOCAL-{epic['epic_id'][:8].upper()}-{abs(hash(subject)) % 9000 + 1000}"
    return local_id, f"{frappe_public_origin.rstrip('/')}/kanban/", False


def _sync_frappe_ticket_dates(frappe_url: str, ticket_ids: list[str], start_date: str, due_date: str) -> None:
    """Best-effort sync of rescheduled Epic dates onto linked Frappe `HD Ticket` custom date fields."""
    if not ticket_ids or not frappe_url or os.getenv("EDUOSS_DISABLE_FRAPPE_SYNC", "").strip().lower() in {"1", "true", "yes"}:
        return
    try:
        from frappe_client import SharedFrappeClient, resolve_frappe_secret

        user = os.getenv("FRAPPE_USER", "Administrator")
        pwd = resolve_frappe_secret("FRAPPE_PASSWORD", "admin")
        client = SharedFrappeClient(frappe_url, user, pwd, timeout=3)
        for tid in ticket_ids:
            if str(tid).startswith("LOCAL-"):
                continue
            client.session.put(
                f"{client.base_url}/api/resource/HD Ticket/{tid}",
                json={"custom_start_date": start_date, "custom_due_date": due_date},
                timeout=3,
            )
    except (requests.RequestException, OSError, ValueError, ImportError):
        return


def load_calendar_milestones(ctx: ProjectsContext) -> list[dict[str, Any]]:
    """Fetch upcoming and active institutional calendar milestones for Gantt timeline pins."""
    milestones: list[dict[str, Any]] = []
    if ctx.bi_duckdb_path.is_file():
        try:
            con = connect_duckdb(ctx.bi_duckdb_path, read_only=True)
            try:
                has_tbl = con.execute(
                    "SELECT COUNT(*) FROM information_schema.tables "
                    "WHERE table_schema = 'main_semantic' AND table_name = 'sem_institutional_calendar'"
                ).fetchone()
                if has_tbl and int(has_tbl[0]) > 0:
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
                    for name, cat, s_dt, e_dt, term in rows:
                        milestones.append(
                            {
                                "name": str(name or ""),
                                "category": str(cat or "Academic"),
                                "start_date": str(s_dt or "")[:10],
                                "end_date": str(e_dt or s_dt or "")[:10],
                                "term_code": str(term or ""),
                            }
                        )
            finally:
                con.close()
        except (duckdb.Error, OSError, ValueError):
            milestones = []

    if not milestones:
        cal = ctx.calendar_provider()
        for key in ("active_events", "upcoming_events", "quarter_events"):
            raw = cal.get(key)
            if isinstance(raw, list):
                for ev in raw:
                    if not isinstance(ev, dict):
                        continue
                    s_dt = str(ev.get("start_date") or ev.get("date") or "")[:10]
                    if s_dt:
                        milestones.append(
                            {
                                "name": str(ev.get("event_name") or ev.get("name") or "Milestone"),
                                "category": str(ev.get("event_category") or ev.get("category") or "Academic"),
                                "start_date": s_dt,
                                "end_date": str(ev.get("end_date") or s_dt)[:10],
                                "term_code": str(ev.get("term_code") or ""),
                            }
                        )
    # Deduplicate by (name, start_date) and ensure at least basic synthetic landmarks when DuckDB is empty.
    dedup: dict[tuple[str, str], dict[str, Any]] = {}
    for m in milestones:
        dedup[(m["name"], m["start_date"])] = m
    if not dedup:
        today = datetime.now(UTC).date()
        for name, cat, delta in (
            ("10th-Day Census Freeze", "Statutory", 7),
            ("IPEDS EF / GR Filing Lock", "Statutory", 21),
            ("Campus Survey Cooldown Window", "Survey", 35),
        ):
            d_s = (today + timedelta(days=delta)).isoformat()
            dedup[(name, d_s)] = {
                "name": name,
                "category": cat,
                "start_date": d_s,
                "end_date": d_s,
                "term_code": f"AY{today.year}",
            }
    return sorted(dedup.values(), key=lambda x: (x["start_date"], x["name"]))


def _list_available_cookbook_pages(source_dir: Path) -> list[dict[str, str]]:
    """List bindable Cookbook Markdown pages (prioritizing SOPs and runbooks with checklists)."""
    if not source_dir.is_dir():
        return []
    pages: list[dict[str, str]] = []
    for md in sorted(source_dir.rglob("*.md")):
        rel = str(md.relative_to(source_dir)).replace("\\", "/")
        if rel.startswith("_") or "/_" in rel:
            continue
        pages.append({"path": rel, "label": rel.removesuffix(".md").replace("/", " / ")})
    return pages[:80]


def _list_statutory_vault_bundles() -> list[dict[str, Any]]:
    """Best-effort fetch of local MinIO statutory filing vault manifests (#292 synergy)."""
    try:
        from eduoss.governance.statutory_vault import DEFAULT_VAULT_MIRROR_DIR, list_vault_bundles

        mirror_dir = Path(os.getenv("EDUOSS_STATUTORY_MIRROR_DIR", str(DEFAULT_VAULT_MIRROR_DIR)))
        return list_vault_bundles(mirror_dir, bucket=os.getenv("MINIO_BUCKET_STATUTORY", "lakehouse-statutory-filings"))
    except (OSError, ValueError, ImportError):
        return []


def _merge_live_and_archived_tickets(live_tickets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Combine live Frappe tickets with cold `archive_itsm.tickets` (deduped so live rows win)."""
    try:
        from eduoss.governance.retention import load_archived_tickets_for_work_report

        archived = load_archived_tickets_for_work_report()
    except (OSError, ValueError, ImportError):
        return live_tickets
    if not archived:
        return live_tickets
    seen = {str(t.get("name") or "") for t in live_tickets if t.get("name")}
    merged = list(live_tickets)
    for row in archived:
        tid = str(row.get("name") or "")
        if tid and tid not in seen:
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
    """Assemble full hydrated `/projects-api/state` payload with live Frappe + Cookbook rollups."""
    ctx.store.seed_starter_epics()
    eff_office = owner_office
    if allowed_offices is not None and (eff_office == "all" or eff_office not in allowed_offices):
        eff_office = sorted(allowed_offices)[0]
    epics = ctx.store.list_epics(owner_office=eff_office)
    if allowed_offices is not None:
        epics = [e for e in epics if not e.get("owner_office") or str(e["owner_office"]).lower() in allowed_offices]
    live_tickets = _fetch_frappe_tickets_live(ctx.frappe_url)
    frappe_connected = bool(live_tickets)
    tickets_by_id = {str(t.get("name") or ""): t for t in live_tickets}
    tickets_by_epic: dict[str, list[dict[str, Any]]] = {}
    for t in live_tickets:
        ceid = str(t.get("custom_epic_id") or "").strip().lower()
        if ceid:
            tickets_by_epic.setdefault(ceid, []).append(t)

    milestones = load_calendar_milestones(ctx)
    blackout_dates = {
        m["start_date"]
        for m in milestones
        if any(k in m["category"].lower() for k in ("statutory", "freeze", "census", "blackout"))
    }

    enriched_epics: list[dict[str, Any]] = []
    tkt_prefix = "/helpdesk/tickets" if access_level in {"write_trigger", "admin"} else "/help/my-tickets"
    browser_frappe_origin = _browser_origin(ctx.frappe_public_origin)
    browser_cookbook_origin = _browser_origin(
        ctx.cookbook_public_url[: -len("/cookbook")] if ctx.cookbook_public_url.endswith("/cookbook") else ctx.cookbook_public_url
    )
    for ep in epics:
        eid = str(ep["epic_id"])
        linked_tickets: list[dict[str, Any]] = []
        seen_tids: set[str] = set()
        cookbook_pages: list[dict[str, Any]] = []
        platform_links: list[dict[str, Any]] = []

        for lk in ep.get("links") or []:
            lt = str(lk.get("link_type") or "")
            ref = str(lk.get("ref_id") or "")
            if lt in {"frappe_ticket", "external_ticket"}:
                live = tickets_by_id.get(ref) or {}
                if not live and lt == "frappe_ticket" and frappe_connected:
                    lbl_low = str(lk.get("label") or "").strip().lower()
                    if lbl_low:
                        for cand in live_tickets:
                            cand_subj = str(cand.get("subject") or "").strip().lower()
                            if cand_subj and (lbl_low == cand_subj or lbl_low in cand_subj or cand_subj in lbl_low):
                                live = cand
                                break
                eff_ref = str(live.get("name") or ref) if live else ref
                seen_tids.add(ref)
                seen_tids.add(eff_ref)
                meta = lk.get("meta") if isinstance(lk.get("meta"), dict) else {}
                missing_in_frappe = (
                    lt == "frappe_ticket"
                    and frappe_connected
                    and (not live)
                    and (not ref.startswith("LOCAL-"))
                )
                linked_tickets.append(
                    {
                        "link_id": lk["link_id"],
                        "link_type": lt,
                        "ticket_id": eff_ref,
                        "subject": str(live.get("subject") or lk.get("label") or f"Ticket {eff_ref}"),
                        "status": (
                            "Missing in Frappe"
                            if missing_in_frappe
                            else str(live.get("status") or meta.get("status") or "Open")
                        ),
                        "missing": missing_in_frappe,
                        "priority": str(live.get("priority") or meta.get("priority") or "Medium"),
                        "queue": str(live.get("agent_group") or meta.get("queue") or "ir-core-analytics"),
                        "effort_band": str(live.get("custom_effort_band") or meta.get("effort_band") or ""),
                        "url": (
                            resolve_service_url("frappe_ticket", f"{tkt_prefix}/{eff_ref}", fallback_origin=browser_frappe_origin)
                            if lt == "frappe_ticket"
                            else str(lk.get("url") or "")
                        ),
                        "kanban_url": (
                            resolve_service_url("kanban", "/kanban/", fallback_origin=browser_frappe_origin)
                            if lt == "frappe_ticket"
                            else ""
                        ),
                    }
                )
            elif lt == "cookbook_page":
                target_file = _safe_cookbook_file(ctx.cookbook_source_dir, ref)
                page_missing = target_file is None or not target_file.is_file()
                lk_meta = lk.get("meta") if isinstance(lk.get("meta"), dict) else {}
                link_sop_id = str(lk_meta.get("sop_id") or ep.get("sop_id") or "")
                base_checks = _resolve_sop_checklist_items(ctx.cookbook_source_dir, ref, sop_id=link_sop_id)
                overrides = ctx.store.get_checklist_overrides(eid, ref)
                checks = [
                    {**c, "checked": overrides.get(int(c["index"]), bool(c["checked"]))}
                    for c in base_checks
                ]
                cookbook_pages.append(
                    {
                        "link_id": lk["link_id"],
                        "path": ref,
                        "label": str(lk.get("label") or ref),
                        "url": resolve_service_url(
                            "cookbook_page",
                            f"/cookbook/{ref[:-3]}/" if ref.endswith(".md") else f"/cookbook/{ref}/",
                            fallback_origin=browser_cookbook_origin,
                        ),
                        "missing": page_missing,
                        "items": checks,
                        "done": sum(1 for c in checks if c["checked"]),
                        "total": len(checks),
                    }
                )
            else:
                platform_links.append({**lk, "url": _resolve_platform_link_url(lt, str(lk.get("url") or ""))})

        # Surface any Frappe tickets carrying `custom_epic_id == eid` not yet explicitly linked.
        for live in tickets_by_epic.get(eid, []):
            tid = str(live.get("name") or "")
            if tid and tid not in seen_tids:
                seen_tids.add(tid)
                linked_tickets.append(
                    {
                        "link_id": "",
                        "ticket_id": tid,
                        "subject": str(live.get("subject") or f"Ticket {tid}"),
                        "status": str(live.get("status") or "Open"),
                        "priority": str(live.get("priority") or "Medium"),
                        "queue": str(live.get("agent_group") or "ir-core-analytics"),
                        "effort_band": str(live.get("custom_effort_band") or ""),
                        "url": resolve_service_url("frappe_ticket", f"{tkt_prefix}/{tid}", fallback_origin=browser_frappe_origin),
                        "kanban_url": resolve_service_url("kanban", "/kanban/", fallback_origin=browser_frappe_origin),
                    }
                )

        all_checks = [it for pg in cookbook_pages for it in pg["items"]]
        scale = ctx.store.get_effort_scale(str(ep.get("effort_scale_id") or "default"))
        ep_out = dict(ep)
        ep_out["derived_schedule"] = _projects_store.compute_derived_schedule(
            ep_out, scale, blackout_dates=blackout_dates
        )
        ep_out["tickets"] = linked_tickets
        ep_out["cookbook_pages"] = cookbook_pages
        ep_out["platform_links"] = platform_links
        ep_out["rollup"] = _projects_store.compute_epic_rollup(linked_tickets, all_checks, str(ep_out["status"]))
        lock_state = ctx.cookbook_store.get_lock_status(f"epic:{eid}", "")
        ep_out["edit_lock"] = (
            {
                "locked": True,
                "holder": lock_state.get("holder", ""),
                "expires_in_s": lock_state.get("expires_in_s", 0),
            }
            if lock_state.get("locked")
            else None
        )
        enriched_epics.append(ep_out)

    scales = ctx.store.list_effort_scales()
    default_scale = ctx.store.get_effort_scale("default")
    work_report = _projects_store.compute_work_report(
        epics=enriched_epics,
        scale=default_scale,
        frappe_tickets=_merge_live_and_archived_tickets(live_tickets),
        owner_office=owner_office,
        milestones=milestones,
    ).model_dump()

    all_offices = load_configured_offices()
    scoped_offices = (
        [o for o in all_offices if o["office_id"] in allowed_offices]
        if allowed_offices is not None
        else all_offices
    ) or all_offices
    can_write = (access_level in {"write_trigger", "admin"}) and (not _is_gitops_locked())
    can_admin = (access_level == "admin") and (not _is_gitops_locked())
    today_dt = datetime.now(UTC).date()
    calendar_windows = _projects_store.compute_calendar_zoom_windows(today_dt, milestones)

    return {
        "access_level": access_level,
        "can_write": can_write,
        "can_admin": can_admin,
        "gitops_locked": _is_gitops_locked(),
        "owner_office": eff_office,
        "offices": scoped_offices,
        "today": today_dt.isoformat(),
        "calendar_windows": calendar_windows,
        "epics": enriched_epics,
        "milestones": milestones,
        "scales": scales,
        "work_categories": dict(_projects_store.WORK_CATEGORY_LABELS),
        "valid_tags": ctx.store.get_valid_tag_vocabulary(),
        "sop_catalog": _build_enriched_sop_catalog(ctx),
        "available_tickets": [
            {
                "ticket_id": str(t.get("name") or ""),
                "subject": str(t.get("subject") or ""),
                "status": str(t.get("status") or "Open"),
                "priority": str(t.get("priority") or "Medium"),
                "url": resolve_service_url("frappe_ticket", f"/helpdesk/tickets/{t.get('name')}", fallback_origin=browser_frappe_origin),
            }
            for t in live_tickets[:60]
            if t.get("name")
        ],
        "available_cookbook_pages": _list_available_cookbook_pages(ctx.cookbook_source_dir),
        "vault_bundles": _list_statutory_vault_bundles(),
        "work_report": work_report,
        "frappe_connected": bool(live_tickets),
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
    email = handler._resolve_user_email() or role
    level = resolve_projects_access_level(ctx, email, role)
    rank = {"none": 0, "read": 1, "write_trigger": 2, "admin": 3}
    if rank.get(level, 0) < rank.get(minimum, 1):
        _send_json(handler, {"error": f"Projects '{minimum}' access required (current: {level})."}, HTTPStatus.FORBIDDEN)
        return None
    if minimum in {"write_trigger", "admin"} and _is_gitops_locked():
        _send_json(
            handler,
            {"error": "Projects mutations are locked under EDUOSS_STATE_MODE=gitops_locked."},
            HTTPStatus.FORBIDDEN,
        )
        return None
    return email, level


def handle_projects_get(
    handler: _ProjectsRequestHandler,
    ctx: ProjectsContext,
    clean_path: str,
    role: str,
) -> bool:
    """Handle `GET /projects/` and `GET /projects-api/*`; return True if matched."""
    if clean_path in {"/projects", "/projects/"}:
        auth = _require_access(handler, ctx, role, "read")
        if auth is None:
            return True
        email, level = auth
        if ctx.projects_ui_renderer is None:
            _send_json(handler, {"error": "Projects UI renderer not configured."}, HTTPStatus.SERVICE_UNAVAILABLE)
            return True
        allowed_off = _resolve_allowed_offices(handler.headers, role)
        state = build_projects_state_payload(ctx, owner_office="all", access_level=level, allowed_offices=allowed_off)
        html_doc = ctx.projects_ui_renderer(
            principal_email=email,
            role=role,
            access_level=level,
            portal_href="/",
            initial_state=state,
        )
        handler._send_bytes(html_doc.encode("utf-8"), "text/html; charset=utf-8", HTTPStatus.OK)
        return True

    if clean_path == "/projects-api/state":
        auth = _require_access(handler, ctx, role, "read")
        if auth is None:
            return True
        _email, level = auth
        qs = parse_qs(urlparse(handler.path).query)
        office = (qs.get("office") or ["all"])[0].strip().lower() or "all"
        allowed_off = _resolve_allowed_offices(handler.headers, role)
        _send_json(handler, build_projects_state_payload(ctx, owner_office=office, access_level=level, allowed_offices=allowed_off))
        return True

    if clean_path == "/projects-api/export":
        auth = _require_access(handler, ctx, role, "read")
        if auth is None:
            return True
        ctx.store.seed_starter_epics()
        snap = ctx.store.export_snapshot()
        handler._send_bytes(
            json.dumps(snap, indent=2, default=str).encode("utf-8"),
            "application/json",
            HTTPStatus.OK,
            extra_headers={"Content-Disposition": 'attachment; filename="eduoss-projects-export.json"'},
        )
        return True

    if clean_path in {"/projects-api/work-report", "/projects-api/work-report.csv"}:
        auth = _require_access(handler, ctx, role, "read")
        if auth is None:
            return True
        qs = parse_qs(urlparse(handler.path).query)
        office = (qs.get("office") or ["all"])[0].strip().lower() or "all"
        win_raw = (qs.get("window") or ["academic_term"])[0].strip().lower()
        valid_windows: dict[str, ReportWindowKind] = {
            "monthly": "monthly",
            "quarterly": "quarterly",
            "academic_term": "academic_term",
            "fiscal_year": "fiscal_year",
            "custom": "custom",
        }
        window_kind: ReportWindowKind = valid_windows.get(win_raw, "academic_term")
        period_label = (qs.get("period") or [window_kind.replace("_", " ").title()])[0].strip() or "Current Term"
        threshold = int((qs.get("small_bucket_threshold") or ["3"])[0])
        ctx.store.seed_starter_epics()
        epics = ctx.store.list_epics(owner_office=office)
        scale = ctx.store.get_effort_scale("default")
        live_tickets = _fetch_frappe_tickets_live(ctx.frappe_url)
        milestones = load_calendar_milestones(ctx)
        report = _projects_store.compute_work_report(
            epics=epics,
            scale=scale,
            frappe_tickets=_merge_live_and_archived_tickets(live_tickets),
            window_kind=window_kind,
            period_label=period_label,
            owner_office=office,
            small_bucket_threshold=max(0, min(threshold, 50)),
            milestones=milestones,
        )
        if clean_path.endswith(".csv"):
            import csv
            import io

            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(["section", "key", "value", "detail"])
            for cat, fte in sorted(report.fte_share_by_category.items()):
                writer.writerow(["fte_by_category", cat, f"{fte:.2f}", report.period_label])
            for unit, cnt in sorted(report.tickets_by_requesting_unit.items()):
                writer.writerow(["epics_by_unit", unit, str(cnt), f"threshold>={report.small_bucket_threshold}"])
            for cal in report.band_calibration:
                writer.writerow(
                    [
                        "band_calibration",
                        cal.band,
                        str(cal.sized_item_count),
                        f"target={cal.target_min_days}-{cal.target_max_days}d obs_med={cal.observed_median_active_days}d obs_p85={cal.observed_p85_active_days}d",
                    ]
                )
            handler._send_bytes(
                buf.getvalue().encode("utf-8"),
                "text/csv; charset=utf-8",
                HTTPStatus.OK,
                extra_headers={"Content-Disposition": 'attachment; filename="eduoss-work-report.csv"'},
            )
            return True
        _send_json(handler, report.model_dump())
        return True

    audit_m = re.fullmatch(r"/projects-api/epics/([^/]+)/audit", clean_path)
    if audit_m:
        auth = _require_access(handler, ctx, role, "read")
        if auth is None:
            return True
        epic_id = unquote(audit_m.group(1)).strip().lower()
        ok, total = ctx.store.verify_audit_chain()
        _send_json(
            handler,
            {
                "epic_id": epic_id,
                "chain_valid": ok,
                "total_entries": total,
                "events": ctx.store.list_audit_events(entity_id=epic_id, limit=30),
            },
        )
        return True

    return False


def handle_projects_mutation(
    handler: _ProjectsRequestHandler,
    ctx: ProjectsContext,
    method: str,
    clean_path: str,
    role: str,
    payload: dict[str, Any],
) -> bool:
    """Handle `POST`, `PUT`, `PATCH`, and `DELETE` on `/projects-api/*`; return True if matched."""
    if not clean_path.startswith("/projects-api/"):
        return False

    # POST /projects-api/epics — create or update an Epic
    if method == "POST" and clean_path == "/projects-api/epics":
        auth = _require_access(handler, ctx, role, "write_trigger")
        if auth is None:
            return True
        email, _level = auth
        deps_raw = payload.get("depends_on")
        deps = [str(d) for d in deps_raw] if isinstance(deps_raw, list) else None
        try:
            epic = ctx.store.upsert_epic(payload, actor_email=email, actor_role=role, depends_on=deps)
        except (ValidationError, ValueError) as exc:
            _send_json(handler, {"error": format_validation_error(exc)}, HTTPStatus.BAD_REQUEST)
            return True
        log_event(ctx.logger, logging.INFO, "Projects Epic saved", epic_id=epic.get("epic_id"), actor=email)
        _send_json(handler, {"status": "ok", "epic": epic}, HTTPStatus.CREATED)
        return True

    # POST /projects-api/epics/from-sop — symmetrical SOP cycle launcher (Epic + deduplicated Frappe ticket + cycle_run)
    if method == "POST" and clean_path == "/projects-api/epics/from-sop":
        auth = _require_access(handler, ctx, role, "write_trigger")
        if auth is None:
            return True
        email, _level = auth
        sop_id = str(payload.get("sop_id") or "").strip()
        cookbook_path = str(payload.get("cookbook_path") or "").strip()
        if not sop_id and not cookbook_path:
            _send_json(handler, {"error": "sop_id or cookbook_path is required."}, HTTPStatus.BAD_REQUEST)
            return True
        cycle_label = str(payload.get("cycle_label") or payload.get("academic_term") or "").strip()
        academic_term = str(payload.get("academic_term") or cycle_label).strip()
        owner_office = str(payload.get("owner_office") or "").strip().lower()
        allowed_off = _resolve_allowed_offices(handler.headers, role)
        if allowed_off is not None and owner_office and owner_office not in allowed_off:
            _send_json(handler, {"error": f"Role cannot launch cycles for office {owner_office!r}."}, HTTPStatus.FORBIDDEN)
            return True
        catalog_map = {
            (str(sp.get("id") or "").upper() or str(sp.get("output_path") or "")): sp
            for sp in _build_enriched_sop_catalog(ctx)
        }
        matched_spec = catalog_map.get(sop_id.upper() if sop_id else cookbook_path, {})
        try:
            epic = ctx.store.spawn_epic_from_sop(
                sop_id,
                cookbook_path=cookbook_path,
                cookbook_title=str(matched_spec.get("title") or payload.get("title") or ""),
                cycle_label=cycle_label,
                academic_term=academic_term,
                owner_office=owner_office,
                start_date_s=str(payload.get("start_date") or ""),
                target_end_date_s=str(payload.get("target_end_date") or ""),
                actor_email=email,
                actor_role=role,
                cookbook_public_url="/cookbook",
            )
        except (ValidationError, ValueError) as exc:
            _send_json(handler, {"error": format_validation_error(exc)}, HTTPStatus.BAD_REQUEST)
            return True

        already_exists = bool(epic.get("already_exists"))
        spawn_ticket = payload.get("spawn_frappe_ticket", True) is not False
        out_path = str(matched_spec.get("output_path") or cookbook_path).strip()
        eff_cycle = cycle_label or academic_term or str(epic.get("academic_term") or "")
        linked_ticket_id = ""
        frappe_synced = False

        if spawn_ticket and not already_exists:
            existing_run = ctx.cookbook_store.get_cycle_run(out_path, eff_cycle) if (out_path and eff_cycle) else None
            if existing_run is not None:
                linked_ticket_id = str(existing_run["frappe_ticket_id"])
                ctx.store.add_link(
                    str(epic["epic_id"]),
                    link_type="frappe_ticket",
                    ref_id=linked_ticket_id,
                    label=str(epic["title"]),
                    url=str(existing_run["frappe_ticket_url"]),
                    meta={"priority": str(matched_spec.get("priority") or "High"), "status": "Open", "queue": str(matched_spec.get("frappe_queue") or "ir-core-analytics")},
                    actor_email=email,
                    actor_role=role,
                )
                _sync_frappe_ticket_epic_id(ctx.frappe_url, [linked_ticket_id], str(epic["epic_id"]))
                frappe_synced = True
            else:
                checks = _resolve_sop_checklist_items(ctx.cookbook_source_dir, out_path, sop_id=sop_id)
                desc_lines = [
                    f"SOP Cycle: {epic['title']}",
                    f"Cycle / Term: {eff_cycle}",
                    f"Projects Epic: {epic['epic_id']}",
                    *([] if not out_path else [f"Cookbook SOP: {out_path}"]),
                    "",
                    "Checklist:",
                    *[f"{i + 1}. [ ] {c['text']}" for i, c in enumerate(checks)],
                ]
                tid, turl, live_ok = _create_frappe_linked_ticket(
                    ctx.frappe_url,
                    ctx.frappe_public_origin,
                    epic=epic,
                    subject=f"[Cycle: {eff_cycle}] {matched_spec.get('title') or epic['title']}"[:140],
                    description="\n".join(desc_lines),
                    priority=str(matched_spec.get("priority") or "High"),
                    ticket_type="Strategic Project Proposal",
                    queue=str(matched_spec.get("frappe_queue") or "ir-core-analytics"),
                    raised_by=email,
                    effort_band=str(epic.get("effort_band") or ""),
                )
                linked_ticket_id = tid
                frappe_synced = live_ok
                if live_ok:
                    ctx.store.add_link(
                        str(epic["epic_id"]),
                        link_type="frappe_ticket",
                        ref_id=tid,
                        label=f"[Cycle: {eff_cycle}] {matched_spec.get('title') or epic['title']}"[:140],
                        url=turl,
                        meta={
                            "priority": str(matched_spec.get("priority") or "High"),
                            "status": "Open",
                            "queue": str(matched_spec.get("frappe_queue") or "ir-core-analytics"),
                        },
                        actor_email=email,
                        actor_role=role,
                    )
                    if out_path and eff_cycle:
                        target_f = _safe_cookbook_file(ctx.cookbook_source_dir, out_path)
                        raw_txt = target_f.read_text(encoding="utf-8", errors="ignore") if (target_f and target_f.is_file()) else ""
                        ctx.cookbook_store.record_cycle_run(
                            out_path,
                            eff_cycle,
                            template_revision=0,
                            template_sha256=_cookbook_audit_store._sha256_text(raw_txt),
                            checklist_count=len(checks),
                            frappe_ticket_id=tid,
                            frappe_ticket_url=turl,
                            actor_email=email,
                            actor_role=role,
                            office_id=owner_office or "ir",
                        )

        fresh_epic = ctx.store.get_epic(str(epic["epic_id"])) or epic
        _send_json(
            handler,
            {
                "status": "existing" if already_exists else "ok",
                "already_exists": already_exists,
                "epic": fresh_epic,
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
            auth = _require_access(handler, ctx, role, "write_trigger")
            if auth is None:
                return True
            email, _level = auth
            cur_lock = ctx.cookbook_store.get_lock_status(f"epic:{epic_id}", email)
            if cur_lock.get("locked") and str(cur_lock.get("holder") or "").lower() != email.lower():
                _send_json(
                    handler,
                    {"error": f"Currently being edited by {cur_lock.get('holder')} ({cur_lock.get('expires_in_s', 0)}s remaining)."},
                    HTTPStatus.CONFLICT,
                )
                return True
            allowed_off = _resolve_allowed_offices(handler.headers, role)
            target_off = str(payload.get("owner_office") or "").strip().lower()
            if allowed_off is not None and target_off and target_off not in allowed_off:
                _send_json(handler, {"error": f"Office '{target_off}' is outside your authorized desks."}, HTTPStatus.FORBIDDEN)
                return True
            merged = dict(payload)
            merged["epic_id"] = epic_id
            deps_raw = merged.get("depends_on")
            deps = [str(d) for d in deps_raw] if isinstance(deps_raw, list) else None
            exp_ts = str(merged.get("expected_updated_at") or "").strip()
            try:
                epic = ctx.store.upsert_epic(
                    merged,
                    actor_email=email,
                    actor_role=role,
                    depends_on=deps,
                    expected_updated_at=exp_ts,
                )
            except RuntimeError as exc:
                _send_json(handler, {"error": str(exc)}, HTTPStatus.CONFLICT)
                return True
            except (ValidationError, ValueError) as exc:
                _send_json(handler, {"error": format_validation_error(exc)}, HTTPStatus.BAD_REQUEST)
                return True
            _send_json(handler, {"status": "ok", "epic": epic})
            return True
        if method == "DELETE":
            auth = _require_access(handler, ctx, role, "write_trigger")
            if auth is None:
                return True
            email, _level = auth
            try:
                deleted, detached_tids = ctx.store.delete_epic(epic_id, actor_email=email, actor_role=role)
            except PermissionError as exc:
                _send_json(handler, {"error": str(exc)}, HTTPStatus.FORBIDDEN)
                return True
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
        auth = _require_access(handler, ctx, role, "write_trigger")
        if auth is None:
            return True
        email, level = auth
        epic_id = unquote(lock_m.group(1)).strip().lower()
        res_key = f"epic:{epic_id}"
        action = str(payload.get("action") or "acquire").strip().lower()
        ttl_s = max(15.0, min(float(os.getenv("EDUOSS_PROJECTS_LOCK_TTL_S", "60")), 300.0))
        if action == "release":
            force = bool(payload.get("force")) and level == "admin"
            rel = ctx.cookbook_store.release_lock(res_key, email, force=force)
            _send_json(handler, {"status": "released", **rel})
            return True
        if action == "takeover":
            if level != "admin":
                _send_json(handler, {"error": "Only Admin can force-takeover another user's edit lock."}, HTTPStatus.FORBIDDEN)
                return True
            ctx.cookbook_store.release_lock(res_key, email, force=True)
        acquired, info = ctx.cookbook_store.acquire_lock(res_key, email, ttl_s=ttl_s)
        _send_json(handler, {"acquired": acquired, **info}, HTTPStatus.OK if acquired else HTTPStatus.CONFLICT)
        return True

    # PATCH /projects-api/epics/<id>/schedule — drag-reschedule & edge-resize persistence
    sched_m = re.fullmatch(r"/projects-api/epics/([^/]+)/schedule", clean_path)
    if sched_m and method in {"PATCH", "PUT", "POST"}:
        auth = _require_access(handler, ctx, role, "write_trigger")
        if auth is None:
            return True
        email, _level = auth
        epic_id = unquote(sched_m.group(1)).strip().lower()
        cur_lock = ctx.cookbook_store.get_lock_status(f"epic:{epic_id}", email)
        if cur_lock.get("locked") and str(cur_lock.get("holder") or "").lower() != email.lower():
            _send_json(
                handler,
                {"error": f"Locked by {cur_lock.get('holder')} ({cur_lock.get('expires_in_s', 0)}s remaining)."},
                HTTPStatus.CONFLICT,
            )
            return True
        start_s = str(payload.get("start_date") or "").strip()
        end_s = str(payload.get("target_end_date") or "").strip()
        if not start_s or not end_s:
            _send_json(handler, {"error": "start_date and target_end_date are required."}, HTTPStatus.BAD_REQUEST)
            return True
        try:
            epic = ctx.store.update_schedule(
                epic_id,
                start_date=start_s,
                target_end_date=end_s,
                actor_email=email,
                actor_role=role,
            )
        except KeyError as exc:
            _send_json(handler, {"error": str(exc)}, HTTPStatus.NOT_FOUND)
            return True
        except ValueError as exc:
            _send_json(handler, {"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return True
        _sync_frappe_ticket_dates(ctx.frappe_url, list(epic.get("linked_ticket_ids") or []), start_s, end_s)
        _send_json(handler, {"status": "ok", "epic": epic})
        return True

    # POST /projects-api/epics/<id>/tickets — spawn linked Frappe HD Ticket
    tkt_m = re.fullmatch(r"/projects-api/epics/([^/]+)/tickets", clean_path)
    if tkt_m and method == "POST":
        auth = _require_access(handler, ctx, role, "write_trigger")
        if auth is None:
            return True
        email, _level = auth
        epic_id = unquote(tkt_m.group(1)).strip().lower()
        epic = ctx.store.get_epic(epic_id)
        if epic is None:
            _send_json(handler, {"error": f"Epic {epic_id!r} not found."}, HTTPStatus.NOT_FOUND)
            return True
        subject = str(payload.get("subject") or "").strip()[:140]
        if not subject:
            _send_json(handler, {"error": "Ticket subject is required."}, HTTPStatus.BAD_REQUEST)
            return True
        priority = str(payload.get("priority") or "Medium").strip()
        queue = str(payload.get("queue") or "ir-core-analytics").strip()
        ticket_type = str(payload.get("ticket_type") or "Ad-Hoc Data Request").strip()
        effort_band = str(payload.get("effort_band") or "").strip()
        desc = (
            str(payload.get("description") or "").strip()
            or f"Linked to /projects/ Epic '{epic['title']}' ({epic_id})."
        )
        tid, turl, live_synced = _create_frappe_linked_ticket(
            ctx.frappe_url,
            ctx.frappe_public_origin,
            epic=epic,
            subject=subject,
            description=desc,
            priority=priority,
            ticket_type=ticket_type,
            queue=queue,
            raised_by=email,
            effort_band=effort_band,
        )
        link = ctx.store.add_link(
            epic_id,
            link_type="frappe_ticket",
            ref_id=tid,
            label=subject,
            url=turl,
            meta={"priority": priority, "status": "Open", "queue": queue, "effort_band": effort_band, "live_synced": live_synced},
            actor_email=email,
            actor_role=role,
        )
        _send_json(
            handler,
            {"status": "created", "ticket_id": tid, "ticket_url": turl, "live_synced": live_synced, "link": link},
            HTTPStatus.CREATED,
        )
        return True

    # POST /projects-api/epics/<id>/links & DELETE /projects-api/epics/<id>/links/<link_id>
    lnk_m = re.fullmatch(r"/projects-api/epics/([^/]+)/links", clean_path)
    if lnk_m and method == "POST":
        auth = _require_access(handler, ctx, role, "write_trigger")
        if auth is None:
            return True
        email, _level = auth
        epic_id = unquote(lnk_m.group(1)).strip().lower()
        ltype = str(payload.get("link_type") or "").strip()
        ref_id = str(payload.get("ref_id") or "").strip()
        try:
            link = ctx.store.add_link(
                epic_id,
                link_type=ltype,
                ref_id=ref_id,
                label=str(payload.get("label") or "").strip(),
                url=str(payload.get("url") or "").strip(),
                meta=payload.get("meta") if isinstance(payload.get("meta"), dict) else None,
                actor_email=email,
                actor_role=role,
            )
        except KeyError as exc:
            _send_json(handler, {"error": str(exc)}, HTTPStatus.NOT_FOUND)
            return True
        except ValueError as exc:
            _send_json(handler, {"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return True
        if ltype == "frappe_ticket":
            _sync_frappe_ticket_epic_id(ctx.frappe_url, [ref_id], epic_id)
        _send_json(handler, {"status": "ok", "link": link}, HTTPStatus.CREATED)
        return True

    lnk_del_m = re.fullmatch(r"/projects-api/epics/([^/]+)/links/([^/]+)", clean_path)
    if lnk_del_m and method == "DELETE":
        auth = _require_access(handler, ctx, role, "write_trigger")
        if auth is None:
            return True
        email, _level = auth
        epic_id = unquote(lnk_del_m.group(1)).strip().lower()
        link_id = unquote(lnk_del_m.group(2)).strip()
        removed = ctx.store.remove_link(epic_id, link_id, actor_email=email, actor_role=role)
        if removed is None:
            _send_json(handler, {"error": "Link not found."}, HTTPStatus.NOT_FOUND)
            return True
        if removed.get("link_type") == "frappe_ticket":
            _sync_frappe_ticket_epic_id(ctx.frappe_url, [removed["ref_id"]], "")
        _send_json(handler, {"status": "deleted", "link_id": link_id})
        return True

    # POST /projects-api/epics/<id>/checklist/toggle — per-Epic Cookbook SOP checkbox state
    chk_m = re.fullmatch(r"/projects-api/epics/([^/]+)/checklist/toggle", clean_path)
    if chk_m and method == "POST":
        auth = _require_access(handler, ctx, role, "write_trigger")
        if auth is None:
            return True
        email, _level = auth
        epic_id = unquote(chk_m.group(1)).strip().lower()
        rel_path = str(payload.get("path") or "").strip()
        raw_idx = payload.get("index")
        if not rel_path or not isinstance(raw_idx, int):
            _send_json(handler, {"error": "path and integer index are required."}, HTTPStatus.BAD_REQUEST)
            return True
        checked = bool(payload.get("checked"))
        try:
            items = toggle_cookbook_checklist_item(
                ctx,
                epic_id,
                rel_path,
                raw_idx,
                checked=checked,
                actor_email=email,
                actor_role=role,
            )
        except (FileNotFoundError, IndexError, KeyError) as exc:
            _send_json(handler, {"error": str(exc)}, HTTPStatus.NOT_FOUND)
            return True
        _send_json(
            handler,
            {
                "status": "ok",
                "epic_id": epic_id,
                "path": rel_path,
                "items": items,
                "done": sum(1 for c in items if c["checked"]),
                "total": len(items),
            },
        )
        return True

    # PUT /projects-api/scales/<scale_id> — configure EffortScaleConfig & TimeTrackingMode
    scl_m = re.fullmatch(r"/projects-api/scales/([^/]+)", clean_path)
    if scl_m and method in {"PUT", "POST"}:
        auth = _require_access(handler, ctx, role, "admin")
        if auth is None:
            return True
        email, _level = auth
        scale_id = unquote(scl_m.group(1)).strip().lower()
        merged = dict(payload)
        merged["scale_id"] = scale_id
        try:
            cfg = EffortScaleConfig.model_validate(merged)
            saved = ctx.store.save_effort_scale(cfg, actor_email=email, actor_role=role)
        except (ValidationError, ValueError) as exc:
            _send_json(handler, {"error": format_validation_error(exc)}, HTTPStatus.BAD_REQUEST)
            return True
        _send_json(handler, {"status": "ok", "scale": saved})
        return True

    _send_json(handler, {"error": "Unknown Projects API route."}, HTTPStatus.NOT_FOUND)
    return True
