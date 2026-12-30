"""EduOSS Platform Landing Portal HTML/CSS/JS renderer and MLflow availability probe."""

from __future__ import annotations

import html
import os
import re
import time
from collections.abc import Callable, Sequence

import requests

from scripts.brand_tokens import (
    BRAND_PALETTE,
    FLAT_PILL_BUTTONS,
    FONT_SANS,
    KANBAN_STATUS_PILLS,
    render_corner_trigger_css,
    render_health_dot_css,
    resolve_service_url,
)
from scripts.statutory_vault import (
    evaluate_platform_health,
    format_campus_clock,
    format_portal_refresh_line,
)
from sso_auth import PLATFORM_LIGHT_THEME_STORAGE_DEFAULTS, render_local_storage_js

_MLFLOW_HEALTH_CACHE: tuple[float, bool] = (0.0, False)



def _is_mlflow_enabled() -> bool:
    """Return whether MLflow link/status should appear on the Platform Portal.

    Supports explicit boolean overrides via ``EDUOSS_ML_ENABLED`` or ``"auto"``
    probing with a 15-second in-memory TTL cache against ``MLFLOW_TRACKING_URI``.

    Returns:
        ``True`` when MLflow is explicitly enabled or reachable in ``auto`` mode.
    """
    # Check explicit boolean disable/enable flags before falling back to `auto` probing.
    raw = os.getenv("EDUOSS_ML_ENABLED", "").strip().lower()
    if raw in {"0", "false", "no"}:
        return False
    # Explicitly enabled (`1`/`true`/`yes`) skips live health checks.
    if raw in {"1", "true", "yes"}:
        return True
    if raw == "auto":
        # Reuse 15s cached probe result so portal page loads stay non-blocking.
        global _MLFLOW_HEALTH_CACHE
        now = time.monotonic()
        cached_at, cached_val = _MLFLOW_HEALTH_CACHE
        # Return cached boolean while inside the 15-second TTL window.
        if now - cached_at < 15.0:
            return cached_val
        # Normalize `/mlflow/health` URL regardless of whether URI ends with `/mlflow`.
        tracking_uri = os.getenv("MLFLOW_TRACKING_URI", "http://mlflow:5000/mlflow").strip().rstrip("/")
        health_url = f"{tracking_uri}/health" if tracking_uri.endswith("/mlflow") else f"{tracking_uri}/mlflow/health"
        ok = False
        try:
            # Fast 600ms HTTP health check prevents portal stalls if `--profile ml` is off.
            resp = requests.get(health_url, timeout=0.6)
            ok = resp.status_code == 200
        # Treat timeouts and DNS/connection errors as MLflow disabled.
        except requests.RequestException:
            ok = False
        # Cache probe timestamp and boolean status for subsequent portal requests.
        _MLFLOW_HEALTH_CACHE = (now, ok)
        return ok
    return True


def render_portal_html(
    role: str,
    eduoss_env: str | None = None,
    domain: str | None = None,
    subdomain_mode: bool = False,
    *,
    default_env: str = "demo",
    default_security_profile: str = "demo",
    calendar_provider: Callable[[], dict[str, object]] | None = None,
    platform_status_provider: Callable[[], dict[str, object] | None] | None = None,
    ml_enabled_override: bool | None = None,
    console_levels: dict[str, str] | None = None,
) -> str:
    r"""Render the lightweight EduOSS Platform Landing Portal (``/`` behind Caddy).

    Args:
        role: Active RBAC persona gating visible console links & badges.
        eduoss_env: Optional runtime environment override (``demo``, ``sandbox``, ``production``).
        domain: Optional base platform domain for subdomain routing.
        subdomain_mode: When ``True``, links resolve to ``https://<sub>.<domain>/``
            instead of path prefixes (``/eduai/``, ``/superset/``).
        default_env: Fallback ``EDUOSS_ENV`` when env var is unset.
        default_security_profile: Fallback ``EDUOSS_SECURITY_PROFILE``.
        calendar_provider: Optional callable returning active/upcoming institutional
            calendar summary dicts.
        ml_enabled_override: Optional boolean override for MLflow card availability.
        console_levels: Optional mapping of console keys to effective access levels
            (``"none"``, ``"read"``, ``"write"``, ``"admin"``) from composable RBAC.

    Returns:
        Complete rendered HTML document string for the Platform Portal.
    """
    # Resolve active runtime environment and security profile to gate demo SSO shortcuts.
    active_env = (eduoss_env or os.getenv("EDUOSS_ENV", default_env)).strip().lower() or "demo"
    sec_prof = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if active_env == "production" else default_security_profile).strip().lower()
    use_demo_sso = active_env == "demo" and sec_prof != "standup"
    # Validate domain token strictly to avoid injecting unsafe characters into hrefs.
    raw_domain = (domain or os.getenv("EDUOSS_DOMAIN", "localhost")).strip() or "localhost"
    base_domain = raw_domain if re.fullmatch(r"[A-Za-z0-9.-]{1,253}", raw_domain) else "localhost"

    # Determine whether MLflow links should be rendered active or disabled.
    ml_enabled = _is_mlflow_enabled() if ml_enabled_override is None else ml_enabled_override

    def svc_href(subpath: str, subdomain: str, subdomain_path: str = "/") -> str:
        """Resolve a Portal card link consistently across path, demo SSO, and subdomain modes.

        Args:
            subpath: Canonical path-mode route.
            subdomain: Logical service key registered in ``brand_tokens``.
            subdomain_path: Optional path suffix when subdomain routing is active.

        Returns:
            Resolved href string safe for anchor tags.
        """
        # Pick the subdomain-relative path when subdomain routing is enabled.
        target = subdomain_path if subdomain_mode else subpath
        # Delegate to the single-source URL resolver so SSO bridges stay root-relative.
        return resolve_service_url(
            subdomain,
            target if target.startswith("/") else f"/{target}",
            subdomain_mode=subdomain_mode,
            # Pass validated domain and demo SSO toggle cleanly.
            domain=base_domain,
            use_demo_sso=use_demo_sso,
        )

    # Inline minimal Lucide-style SVG icons so the portal loads with zero external CDNs.
    icons: dict[str, str] = {
        # Featured EduAI & Superset BI icons.
        "ai": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l1.9 4.6L18.5 9.5l-4.6 1.9L12 16l-1.9-4.6L5.5 9.5l4.6-1.9L12 3z"/><path d="M5 18l.9 2.1L8 21l-2.1.9L5 24l-.9-2.1L2 21l2.1-.9L5 18z"/></svg>',
        "bi": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"/><rect x="7" y="10" width="3" height="7" rx="1"/><rect x="12" y="6" width="3" height="11" rx="1"/><rect x="17" y="13" width="3" height="4" rx="1"/></svg>',
        # ITSM Helpdesk & Kanban board icons.
        "helpdesk": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v3a2 2 0 0 0 0 4v3a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-3a2 2 0 0 0 0-4V7z"/><path d="M9 10h6"/><path d="M9 14h4"/></svg>',
        "kanban": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/><path d="M15 4v16"/></svg>',
        # Analyst workspace grid, governance shield, and Cookbook documentation icons.
        "hub": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></svg>',
        "gov": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="M9 12l2 2 4-4"/></svg>',
        "docs": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>',
        # Data engineering & ML workbench icons (Dagster, Tabularis, VSCodium, MLflow, MinIO).
        "elt": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="6" r="3"/><circle cx="18" cy="6" r="3"/><circle cx="12" cy="18" r="3"/><path d="M8.5 7.5L11 15"/><path d="M15.5 7.5L13 15"/></svg>',
        "dba": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="6" rx="2"/><rect x="3" y="14" width="18" height="6" rx="2"/><path d="M7 7h.01"/><path d="M7 17h.01"/></svg>',
        "ide": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>',
        # MLflow tracking cube and MinIO object storage cylinder icons.
        "ml": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><polyline points="3.27 6.96 12 12.01 20.73 6.96"/><line x1="12" y1="22.08" x2="12" y2="12"/></svg>',
        "storage": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14a9 3 0 0 0 18 0V5"/><path d="M3 12a9 3 0 0 0 18 0"/></svg>',
    }

    # Define primary featured consoles (EduAI & Superset) available to all four roles.
    featured_consoles = [
        # EduAI Text-to-SQL assistant card (governed L1/L2 + sqlglot AST).
        ("EduAI", "Ask campus data questions in plain English — local Text-to-SQL gated by L1/L2 governance & sqlglot AST.", svc_href("/eduai/", "eduai"), "AI · L1/L2", "Ollama · L1/L2 AST", "ai", {"admin", "provost_user", "dean_eng_user", "ir_analyst_user"}, None),
        # Apache Superset executive BI dashboard card.
        ("Apache Superset", "Institutionally Certified multi-tab executive dashboards with college-scoped RLS & FERPA n < 10 suppression.", svc_href("/superset/", "superset"), "BI · Certified", "6 Tabs · College RLS", "bi", {"admin", "provost_user", "dean_eng_user", "ir_analyst_user"}, None),
    ]
    # Define workspace/governance consoles with demo SSO bridge vs standup OIDC paths.
    workspace_consoles = [
        (
            # Frappe Helpdesk 4-tier SLA portal & Knowledge Base.
            "Frappe Helpdesk",
            "4-Tier SLAs, data requests & Knowledge Base",
            svc_href("/helpdesk", "helpdesk", "/helpdesk"),
            "ITSM · Desk",
            # Icon key, authorized roles, and optional secondary action.
            "helpdesk",
            {"admin", "provost_user", "dean_eng_user", "ir_analyst_user"},
            None,
        ),
        (
            # EduOSS Triage Kanban board scoped to admin and IR analysts.
            "EduOSS Kanban",
            "Scrumban WIP limits, steward queues & triage",
            svc_href("/kanban/", "helpdesk", "/kanban/"),
            # Kanban pill label, icon key, and authorized staff roles.
            "ITSM · Kanban",
            "kanban",
            {"admin", "ir_analyst_user"},
            None,
        ),
        (
            # EduOSS Hub Frappe analyst workspace scoped to Admin and IR Analysts.
            "EduOSS Hub",
            "Analyst workspace, KPI cards & steward shortcuts",
            svc_href("/hub/", "helpdesk", "/hub/"),
            # Hub pill label, icon key, and authorized staff roles.
            "ITSM · Hub",
            "hub",
            {"admin", "ir_analyst_user"},
            None,
        ),
        # OpenMetadata governance catalog and EduOSS Cookbook SOP documentation cards.
        ("OpenMetadata", "Catalog, Business Glossary, lineage & FERPA tags", svc_href("/governance/", "governance"), "Governance", "gov", {"admin", "provost_user", "ir_analyst_user"}, None),
        ("EduOSS Cookbook", "SQL recipes, data catalog, SOPs & live editor", svc_href("/cookbook/", "cookbook"), "Docs · SOPs", "docs", {"admin", "provost_user", "dean_eng_user", "ir_analyst_user"}, None),
    ]
    # Define engineering/ML consoles gated to `admin` and `ir_analyst_user`.
    engineering_consoles = [
        # Dagster ELT pipeline orchestration console.
        ("Dagster OSS", "Medallion ELT pipelines & calendar sensors", svc_href("/dagster/", "dagster"), "ELT · Ops", "elt", {"admin", "ir_analyst_user"}, None),
        (
            "Tabularis",
            # Distinguish admin write/DBA studio from analyst read-only BI access.
            "Postgres Direct, PgBouncer & DuckDB BI"
            if role == "admin"
            else "Read-only PgBouncer & DuckDB BI studio",
            # Route to `/dba/` Tabularis web studio with role-appropriate tag.
            svc_href("/dba/", "dba"),
            "DBM · Admin" if role == "admin" else "DBM · Read-Only",
            # Allow both `admin` and `ir_analyst_user` to open Tabularis studio.
            "dba",
            {"admin", "ir_analyst_user"},
            None,
        ),
        # VSCodium IDE and optional `--profile ml` MLflow tracking server.
        ("VSCodium", "Python 3.12 ML, Jupyter, dbt & SQLFluff IDE", svc_href("/ide/?folder=/home/eduoss/workspace", "ide"), "IDE · ML/dbt", "ide", {"admin", "ir_analyst_user"}, None),
        (
            "MLflow",
            # Surface `--profile ml` memory requirement when MLflow is disabled.
            "XGBoost tracking, SHAP cards & S3 models"
            if ml_enabled
            else "Requires Docker VM >= 10 GiB (--profile ml)",
            # Link to `/mlflow/` path or `mlflow.<domain>` subdomain.
            svc_href("/mlflow/", "mlflow"),
            "ML · Registry",
            # Clear allowed_roles when MLflow is disabled so UI renders a disabled card.
            "ml",
            {"admin", "ir_analyst_user"} if ml_enabled else set(),
            None,
        ),
        (
            # Admin-only MinIO S3 console for versioned Bronze/Gold Parquet & WORM backups.
            "MinIO Console",
            "Versioned Bronze/Gold Parquet & WORM backups",
            svc_href("/minio/", "storage"),
            "S3 · Admin",
            # Restrict S3 console strictly to `admin` role.
            "storage",
            {"admin"},
            None,
        ),
    ]

    # Map portal SVG icon keys to canonical RBAC console identifiers for `console_levels` checks.
    _icon_to_console: dict[str, str] = {
        # Featured AI/BI and ITSM consoles.
        "ai": "eduai",
        "bi": "superset",
        "helpdesk": "helpdesk",
        "kanban": "kanban",
        # Workspace, governance, documentation, and orchestration consoles.
        "hub": "hub",
        "gov": "governance",
        "docs": "cookbook",
        "elt": "dagster",
        # Engineering database studio, IDE, MLflow registry, and S3 storage consoles.
        "dba": "tabularis",
        "ide": "vscodium",
        "ml": "mlflow",
        "storage": "minio",
    }

    def _console_allowed(icon_key: str, allowed_roles: set[str]) -> bool:
        """Determine whether the current principal may launch a given portal console.

        Args:
            icon_key: Portal icon identifier mapped to a canonical RBAC console key.
            allowed_roles: Legacy fallback set of role slugs permitted for the console.

        Returns:
            ``True`` when the console is enabled and permitted for the active principal.
        """
        # Always suppress MLflow when the optional `--profile ml` service is inactive.
        if icon_key == "ml" and not ml_enabled:
            return False
        # Prefer explicit composable RBAC console access levels when supplied by caller.
        if console_levels is not None:
            cname = _icon_to_console.get(icon_key, "")
            if cname and cname in console_levels:
                return console_levels[cname] != "none"
        # Fall back to legacy static role allowlist when `console_levels` is absent.
        return role in allowed_roles

    def _render_hero_cards() -> str:
        """Render the top 2-column hero cards (EduAI & Superset) with role gating.

        Returns:
            Concatenated HTML markup for the two featured hero console cards.
        """
        # Accumulate HTML strings for each featured console in display order.
        out: list[str] = []
        for idx, (title, desc, href, tag, meta_note, icon_key, allowed_roles, _) in enumerate(featured_consoles):
            svg = icons.get(icon_key, "")
            tone = "hero-ai" if idx == 0 else "hero-bi"
            # Render clickable anchor for permitted roles, else disabled card stub.
            if _console_allowed(icon_key, allowed_roles):
                # Escape all dynamic card attributes before embedding in anchor HTML.
                out.append(
                    f"""<a class="card-hero {tone}" href="{html.escape(href)}" target="_blank" rel="noopener noreferrer">
          <div class="hero-top">
            <div class="hero-brand">
              <span class="app-icon app-icon-lg">{svg}</span>
              <div>
                <div class="card-title">{html.escape(title)}</div>
                <div class="hero-meta">{html.escape(meta_note)}</div>
              </div>
            </div>
            <span class="badge">{html.escape(tag)}</span>
          </div>
          <p class="card-desc">{html.escape(desc)}</p>
          <div class="hero-foot"><span>Open console</span><span aria-hidden="true">&rarr;</span></div>
        </a>"""
                )
            else:
                # Render non-interactive restricted card when role lacks permission.
                out.append(
                    f"""<div class="card-hero {tone} card-disabled" aria-disabled="true">
          <div class="hero-top">
            <div class="hero-brand">
              <span class="app-icon app-icon-lg">{svg}</span>
              <div>
                <div class="card-title">{html.escape(title)}</div>
                <div class="hero-meta">{html.escape(meta_note)}</div>
              </div>
            </div>
            <span class="badge badge-disabled">Restricted</span>
          </div>
          <p class="card-desc">{html.escape(desc)}</p>
        </div>"""
                )
        # Join rendered hero cards with newlines for clean source formatting.
        return "\n".join(out)

    def _render_list_rows(console_list: Sequence[tuple[str, str, str, str, str, set[str], tuple[str, str] | None]]) -> str:
        """Render compact bento list rows for Workspace and Engineering modules.

        Args:
            console_list: Sequence of console descriptor tuples ``(title, desc,
                href, tag, icon_key, allowed_roles, sub_action)``.

        Returns:
            Concatenated HTML markup for all rows in the bento card.
        """
        # Accumulate active or disabled `.app-row` elements for the given console group.
        out: list[str] = []
        for title, desc, href, tag, icon_key, allowed_roles, sub_action in console_list:
            svg = icons.get(icon_key, "")
            # Render active link + optional secondary pill when caller's role is allowed.
            if _console_allowed(icon_key, allowed_roles):
                # Build optional secondary pill link if supplied in tuple slot 6.
                sub_html = (
                    f'<a class="row-pill-link" href="{html.escape(sub_action[1])}" target="_blank" rel="noopener noreferrer">{html.escape(sub_action[0])}</a>'
                    if sub_action
                    else ""
                )
                # Emit interactive `.app-row` anchor with icon, description, and badge.
                out.append(
                    f"""<div class="app-row">
          <a class="app-row-main" href="{html.escape(href)}" target="_blank" rel="noopener noreferrer">
            <span class="app-icon">{svg}</span>
            <span class="app-row-text">
              <span class="app-row-title">{html.escape(title)}</span>
              <span class="app-row-desc">{html.escape(desc)}</span>
            </span>
          </a>
          <div class="app-row-actions">
            {sub_html}
            <a class="app-row-badge-link" href="{html.escape(href)}" target="_blank" rel="noopener noreferrer" tabindex="-1" aria-hidden="true"><span class="badge">{html.escape(tag)}</span><span class="chev">&rsaquo;</span></a>
          </div>
        </div>"""
                )
            else:
                # Display required profile/role badge on disabled console rows.
                req_label = (
                    "Profile: ml"
                    if not allowed_roles
                    else ("Admin / Analyst" if "provost_user" not in allowed_roles else "Provost+")
                )
                # Render disabled `.app-row` showing required role/profile tooltip.
                out.append(
                    f"""<div class="app-row card-disabled" aria-disabled="true" title="{html.escape(req_label)}">
          <div class="app-row-main">
            <span class="app-icon">{svg}</span>
            <span class="app-row-text">
              <span class="app-row-title">{html.escape(title)}</span>
              <span class="app-row-desc">{html.escape(desc)}</span>
            </span>
          </div>
          <div class="app-row-actions">
            <span class="badge badge-disabled">{html.escape(req_label)}</span>
          </div>
        </div>"""
                )
        # Join all rendered bento rows into a single HTML fragment.
        return "\n".join(out)

    # Render HTML fragments for hero cards, bento modules, and planning calendar strip.
    hero_cards_html = _render_hero_cards()
    workspace_cards_html = _render_list_rows(workspace_consoles)
    engineering_cards_html = _render_list_rows(engineering_consoles)
    # Fetch calendar payload if `calendar_provider` callback was supplied by caller.
    cal_ctx = calendar_provider() if calendar_provider is not None else {}
    # Route `/eduai/api/calendar` fetch URL matching path vs subdomain mode.
    cal_api_href = svc_href("/eduai/api/calendar", "eduai") if not (subdomain_mode and base_domain not in {"localhost", "127.0.0.1"}) else f"https://eduai.{base_domain}/api/calendar"
    # Resolve live status polling URL and campus timezone for the unified top bar.
    status_api_href = svc_href("/eduai/api/platform-status", "eduai") if not (subdomain_mode and base_domain not in {"localhost", "127.0.0.1"}) else f"https://eduai.{base_domain}/api/platform-status"
    tz_name = os.getenv("EDUOSS_TIMEZONE", "America/New_York").strip() or "America/New_York"
    plat_status = platform_status_provider() if platform_status_provider is not None else None
    health = evaluate_platform_health(plat_status, eduoss_env=active_env)
    # Extract semantic dot class, tooltip, seconds refresh readout, and initial clock.
    health_state = health["state"]
    health_tooltip = health["tooltip"]
    freshness_text = format_portal_refresh_line(plat_status, tz_name=tz_name)
    initial_clock = format_campus_clock(tz_name)
    # Gate quiet top-bar drilldown links strictly by role permissions.
    can_open_settings = role == "admin"
    can_open_dagster = role in {"admin", "ir_analyst_user"} or (
        isinstance(console_levels, dict) and str(console_levels.get("dagster") or "none") != "none"
    )
    # Resolve root-relative Settings and Dagster target URLs.
    settings_href = svc_href("/settings/", "eduai")
    dagster_href = svc_href("/dagster/", "dagster")
    # Render center perimeter label as quiet link for Admin or static text otherwise.
    perimeter_html = (
        f'<a class="perimeter-meta topbar-link" href="{html.escape(settings_href)}" '
        f'title="RBAC &amp; perimeter settings">OIDC &middot; L1/L2 Perimeter</a>'
        if can_open_settings
        # Non-admin roles receive static non-interactive perimeter metadata.
        else '<span class="perimeter-meta">OIDC &middot; L1/L2 Perimeter</span>'
    )
    # Build inner matte health dot and refresh readout span shared by link/static variants.
    freshness_inner = (
        f'<span class="edu-health-dot edu-health-dot-{health_state}" id="edu-health-dot" '
        f'data-health="{health_state}" aria-hidden="true"></span>'
        f'<span id="edu-freshness-text">{html.escape(freshness_text)}</span>'
    )
    # Render right freshness readout as quiet Dagster link for Admin/Analyst roles.
    freshness_html = (
        f'<a class="freshness-line topbar-link" id="edu-freshness-line" href="{html.escape(dagster_href)}" '
        f'target="_blank" rel="noopener noreferrer" title="{html.escape(health_tooltip)}" '
        # Bind ARIA label to the same concise health tooltip for screen readers.
        f'aria-label="{html.escape(health_tooltip)}">{freshness_inner}</a>'
        if can_open_dagster
        # Provost and Dean roles see static status text with concise hover tooltip.
        else f'<span class="freshness-line" id="edu-freshness-line" title="{html.escape(health_tooltip)}" '
        f'aria-label="{html.escape(health_tooltip)}">{freshness_inner}</span>'
    )
    cal_active_raw = cal_ctx.get("active_events", [])
    cal_active: list[dict[str, object]] = cal_active_raw if isinstance(cal_active_raw, list) else []
    # Extract upcoming planning events list safely with type guard.
    cal_upcoming_raw = cal_ctx.get("upcoming_events", [])
    cal_upcoming: list[dict[str, object]] = cal_upcoming_raw if isinstance(cal_upcoming_raw, list) else []
    # Fall back to future-dated `quarter_events` when `upcoming_events` is omitted.
    if not cal_upcoming:
        cal_quarter_raw = cal_ctx.get("quarter_events", [])
        cal_dt_s = str(cal_ctx.get("calendar_date", ""))
        # Filter quarter events starting strictly after the active reference date.
        cal_upcoming = [
            ev
            for ev in (cal_quarter_raw if isinstance(cal_quarter_raw, list) else [])
            if str(ev.get("start_date", "")) > cal_dt_s
        ]
    # Extract survey cooldowns and conflict alerts for the status badge.
    cooldown_raw = cal_ctx.get("cooldown_instruments", [])
    cooldown_items: list[str] = [str(x) for x in cooldown_raw] if isinstance(cooldown_raw, list) else []
    conflict_raw = cal_ctx.get("conflict_alerts", [])
    conflict_items: list[dict[str, object]] = conflict_raw if isinstance(conflict_raw, list) else []

    # Parse active reference date in configured campus timezone when calendar_date is omitted.
    from datetime import date as _date
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo

    # Compute local campus today as fallback when calendar context omits calendar_date.
    fallback_today = _dt.now(ZoneInfo(tz_name)).date().isoformat()
    ref_dt = _date.fromisoformat(str(cal_ctx.get("calendar_date", fallback_today)))

    def _fmt_short_range(start_s: str, end_s: str) -> str:
        """Format ISO start/end dates into compact ``Mon D–D`` range labels.

        Args:
            start_s: ISO-8601 start date string.
            end_s: ISO-8601 end date string.

        Returns:
            Compact display range string (e.g., ``"Oct 15"`` or ``"Oct 15–18"``).
        """
        try:
            # Parse ISO start/end strings and collapse identical or same-month dates.
            sd = _date.fromisoformat(start_s)
            ed = _date.fromisoformat(end_s)
            # Collapse single-day milestones to `Mon D`.
            if sd == ed:
                return f"{sd.strftime('%b')} {sd.day}"
            if sd.month == ed.month and sd.year == ed.year:
                return f"{sd.strftime('%b')} {sd.day}–{ed.day}"
            # Cross-month range formats both month abbreviations.
            return f"{sd.strftime('%b')} {sd.day} – {ed.strftime('%b')} {ed.day}"
        except ValueError:
            return f"{start_s} .. {end_s}"

    def _rel_badge(start_s: str, end_s: str, is_active: bool) -> tuple[str, bool]:
        """Return ``(badge_text, is_imminent_highlight)`` relative to ``ref_dt``.

        Args:
            start_s: ISO-8601 event start date.
            end_s: ISO-8601 event end date.
            is_active: Whether the event is currently active on ``ref_dt``.

        Returns:
            Tuple ``(badge_text, highlight_soon)``.
        """
        try:
            # Parse ISO boundary dates to compute remaining or lead days vs `ref_dt`.
            sd = _date.fromisoformat(start_s)
            ed = _date.fromisoformat(end_s)
            # Active events show remaining days until end_date; upcoming show days until start.
            if is_active:
                rem = (ed - ref_dt).days
                # Highlight active windows ending today or within 3 days.
                if rem == 0:
                    return ("Ends today", True)
                # Highlight active windows ending within 3 calendar days.
                if rem <= 3:
                    return (f"{rem}d left", True)
                return ("Active", False)
            # Highlight events starting tomorrow or within the next 7 days.
            diff = (sd - ref_dt).days
            if diff == 1:
                return ("Tomorrow", True)
            # Highlight upcoming deadlines within the 7-day lookahead window.
            if diff <= 7:
                return (f"In {diff}d", True)
            return (f"In {diff}d", False)
        # Gracefully omit countdown badges on non-ISO or malformed dates.
        except ValueError:
            return ("", False)

    # Human-readable short labels for institutional calendar categories.
    cat_labels: dict[str, str] = {
        # Strategy, campus breaks, statutory filings, budget, academic, and IRB surveys.
        "STRATEGY_ACCRED": "Strategy",
        "BREAK_CLOSURE": "Break",
        "STATUTORY_FILING": "Filing",
        "BUDGET_BOARD": "Budget",
        # Standard academic term milestones and institutional survey windows.
        "ACADEMIC": "Academic",
        "SURVEY_IRB": "Survey",
    }

    def _render_cal_chips(events_list: list[dict[str, object]], empty_msg: str, *, is_active: bool) -> str:
        """Render up to 3 compact milestone rows for Active or Upcoming panes.

        Args:
            events_list: Ordered list of calendar event dictionaries.
            empty_msg: Placeholder label when ``events_list`` is empty.
            is_active: Controls whether badges count down to ``end_date`` or ``start_date``.

        Returns:
            HTML string containing formatted calendar rows or empty placeholder.
        """
        # Render muted empty-state text when no calendar milestones exist.
        if not events_list:
            return f'<span class="cal-empty">{html.escape(empty_msg)}</span>'
        items: list[str] = []
        for ev in events_list[:3]:
            # Map raw category to pill tag and compute date range + countdown badge.
            raw_cat = str(ev.get("event_category", "PLANNING"))
            cat = cat_labels.get(raw_cat, raw_cat.replace("_", " ").title())
            nm = str(ev.get("event_name", ""))
            # Extract ISO boundaries and format compact range + countdown badge.
            st_s = str(ev.get("start_date", ""))
            en_s = str(ev.get("end_date", ""))
            rng = _fmt_short_range(st_s, en_s)
            rel_txt, is_soon = _rel_badge(st_s, en_s, is_active=is_active)
            # Apply urgent/amber/neutral CSS classes based on proximity & filing category.
            if is_soon:
                rel_cls = "cal-rel cal-rel-high"
                dot_cls = "cal-dot cal-dot-high"
            # Emphasize statutory filings with amber dot even when > 7 days away.
            elif raw_cat == "STATUTORY_FILING":
                rel_cls = "cal-rel cal-rel-med"
                dot_cls = "cal-dot cal-dot-med"
            # Default neutral badge/dot styling for routine planning events.
            else:
                rel_cls = "cal-rel"
                dot_cls = "cal-dot"
            # Emit escaped HTML row with category dot, title, range, and relative badge.
            items.append(
                # Category dot + escaped category label.
                f'<div class="cal-item"><span class="cal-tag"><span class="{dot_cls}" aria-hidden="true"></span>{html.escape(cat)}</span>'
                f'<span class="cal-name" title="{html.escape(nm)}">{html.escape(nm)}</span>'
                f'<span class="cal-meta"><span class="cal-dates">{html.escape(rng)}</span>'
                # Append optional countdown pill (`In 3d`, `Ends today`) when computed.
                + (f'<span class="{rel_cls}">{html.escape(rel_txt)}</span>' if rel_txt else "")
                + "</span></div>"
            )
        return "".join(items)

    # Render Active and Upcoming calendar columns plus header status pills.
    active_cal_html = _render_cal_chips(cal_active, "No active milestones", is_active=True)
    quarter_cal_html = _render_cal_chips(cal_upcoming, "No upcoming milestones", is_active=False)

    # Assemble top-right calendar alert pills (conflicts, maintenance, breaks, cooldowns).
    alert_pills: list[str] = []
    alert_level = "high"
    # Promote header alert badge to urgent red when survey conflicts exist.
    if conflict_items:
        alert_pills.append(f"{len(conflict_items)} Survey Conflict{'s' if len(conflict_items) > 1 else ''}")
        alert_level = "urgent"
    # Read scheduled maintenance notices for optional role-filtered banner pills.
    dt_alerts_raw = cal_ctx.get("planned_downtime_alerts", [])
    dt_alerts: list[dict[str, object]] = dt_alerts_raw if isinstance(dt_alerts_raw, list) else []
    # Surface planned maintenance alerts only to roles listed in `visible_roles`.
    for dt_ev in dt_alerts:
        vis = {r.strip() for r in str(dt_ev.get("visible_roles", "admin")).split(",") if r.strip()}
        # Show at most one maintenance pill if caller's role is included.
        if "all" in vis or role in vis:
            alert_pills.append(f"Planned Maintenance {dt_ev.get('calendar_date', '')}")
            break
    # Append campus break / closure and active 30-day survey cooldown pills.
    if cal_ctx.get("is_campus_break_or_closure"):
        alert_pills.append("Campus Break / Closure")
    if cooldown_items:
        alert_pills.append(f"30d Cooldown: {', '.join(cooldown_items)}")
    # Add short-horizon break/statutory filing alerts within 3d / 14d respectively.
    for ev in cal_upcoming[:4]:
        try:
            # Measure calendar days until upcoming break or statutory filing start.
            days_until = (_date.fromisoformat(str(ev.get("start_date", ""))) - ref_dt).days
        except ValueError:
            days_until = 999
        cat = str(ev.get("event_category", ""))
        # Warn 1–3 days before breaks or 1–14 days before statutory filings.
        if cat == "BREAK_CLOSURE" and 0 < days_until <= 3:
            alert_pills.append(f"Break in {days_until}d")
            break
        # Highlight statutory filings opening or due within 14 days.
        if cat == "STATUTORY_FILING" and 0 < days_until <= 14:
            alert_pills.append(f"Statutory filing in {days_until}d")
            break

    # Select urgent vs warning badge styling and bind shared design-token CSS vars.
    issue_cls = "badge-urgent" if alert_level == "urgent" else "badge-warn"
    issue_badge_html = (
        # Render up to 2 highest-priority alert pills, or a green "On track" badge.
        f'<span class="badge {issue_cls}" id="edu-cal-issue">{html.escape(" · ".join(alert_pills[:2]))}</span>'
        if alert_pills
        else '<span class="badge badge-ok" id="edu-cal-issue">On track</span>'
    )
    # Resolve active term badge and Kanban severity pill tokens for inline CSS.
    term_badge = str(cal_ctx.get("term_code") or "Planned Horizon")
    p_urg = KANBAN_STATUS_PILLS["urgent"]
    p_high = KANBAN_STATUS_PILLS["high"]
    # Medium, low, and neutral pill tokens shared across CSS status badges.
    p_med = KANBAN_STATUS_PILLS["medium"]
    p_low = KANBAN_STATUS_PILLS["low"]
    p_neu = KANBAN_STATUS_PILLS["neutral"]

    # Gate the lower-left Projects corner trigger via live RBAC (Admin & IR Analyst by default).
    has_projects_access = (
        console_levels.get("projects", "none") != "none"
        if console_levels is not None
        else role in {"admin", "ir_analyst_user"}
    )
    # Render subtle page-turn corner trigger when the caller can open `/projects/`.
    projects_corner_html = (
        f"""  <a class="edu-corner-trigger edu-corner-left" href="{html.escape(svc_href('/projects/', 'projects'))}" data-tip="Projects" aria-label="Projects">
    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M4 5a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5z"/>
      <path d="M8 9h5"/><path d="M8 13h8"/><path d="M8 17h4"/>
    </svg>
  </a>"""
        # Omit the Projects corner trigger entirely for roles lacking console access.
        if has_projects_access
        else ""
    )
    # Gate the lower-right Settings gear trigger strictly to authorized RBAC roles.
    has_settings_access = (
        console_levels.get("settings", "none") != "none"
        if console_levels is not None
        # Default to admin-only Settings access when no explicit matrix is supplied.
        else role == "admin"
    )
    # Emit the floating Settings gear link only for principals authorized for `/settings/`.
    settings_corner_html = (
        f"""  <a class="edu-corner-trigger edu-corner-right" href="{html.escape(svc_href('/settings/', 'settings'))}" data-tip="Settings" aria-label="Settings">
    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="3"/>
      <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.604.852.997 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>
    </svg>
  </a>"""
        # Omit the Settings corner trigger completely for non-authorized roles.
        if has_settings_access
        else ""
    )

    # Interpolate dynamic portal tokens, console cards, and calendar state into HTML.
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>edu-oss · Platform Portal</title>
  <style>
    :root {{
      --bg: {BRAND_PALETTE["bg"]};
      --surface: {BRAND_PALETTE["surface"]};
      --surface-muted: rgba(255, 255, 255, 0.65);
      --border: {BRAND_PALETTE["border"]};
      --border-strong: {BRAND_PALETTE["border_strong"]};
      --ink: {BRAND_PALETTE["ink"]};
      --text: {BRAND_PALETTE["text"]};
      --muted: {BRAND_PALETTE["muted"]};
      --accent: {BRAND_PALETTE["accent"]};
      --accent-soft: {p_med.bg};
      --accent-border: {p_med.border};
      --ok: {BRAND_PALETTE["ok"]};
    }}
    * {{ box-sizing: border-box; }}
    html, body {{ min-height: 100vh; }}
    body {{
      margin: 0;
      padding: clamp(4.2rem, 9vh, 6.4rem) 2rem 1.5rem;
      display: flex;
      align-items: flex-start;
      justify-content: center;
      font-family: {FONT_SANS};
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
      -webkit-font-smoothing: antialiased;
      text-rendering: optimizeLegibility;
    }}
    .wrap {{ width: 100%; max-width: 1080px; margin: 0 auto; }}
    .masthead {{
      padding-bottom: 0.9rem;
      border-bottom: 1px solid var(--border);
      margin-bottom: 1.0rem;
    }}
    .masthead-bar {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 0.75rem;
      padding-bottom: 0;
      margin-bottom: 0.35rem;
      font-family: "SF Mono", "Menlo", ui-monospace, monospace;
      font-size: 0.7rem;
      letter-spacing: 0.06em;
      text-transform: uppercase;
    }}
    .org-mark {{ font-weight: 600; color: var(--accent); }}
    .masthead-main {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 1.25rem;
    }}
    .title-block {{ max-width: 580px; }}
    h1 {{
      margin: 0 0 0.45rem;
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Inter", "Segoe UI", sans-serif;
      font-size: 1.9rem;
      font-weight: 650;
      letter-spacing: -0.028em;
      color: var(--ink);
      line-height: 1.12;
    }}
    .lead {{ margin: 0; color: var(--muted); font-size: 0.91rem; line-height: 1.48; }}
    .controls {{ display: flex; flex-wrap: wrap; align-items: center; gap: 0.55rem; }}
    .status-group {{
      display: inline-flex;
      align-items: center;
      background: {FLAT_PILL_BUTTONS["standard"].bg};
      border: 1px solid {FLAT_PILL_BUTTONS["standard"].border};
      border-radius: 999px;
      padding: 0.34rem 0.85rem;
      font-size: 0.78rem;
      font-weight: 500;
      color: var(--ink);
      gap: 0.7rem;
    }}
    .pill {{ display: inline-flex; align-items: center; gap: 0.32rem; }}
    .pill strong {{ color: var(--muted); font-weight: 500; }}
    .status-sep {{ width: 1px; height: 12px; background: var(--border-strong); }}
    .btn-out {{
      text-decoration: none;
      background: {FLAT_PILL_BUTTONS["standard"].bg};
      color: {FLAT_PILL_BUTTONS["standard"].fg};
      border: 1px solid {FLAT_PILL_BUTTONS["standard"].border};
      border-radius: 999px;
      padding: 0.35rem 0.9rem;
      font-size: 0.78rem;
      font-weight: 500;
      transition: background 0.14s ease;
    }}
    .btn-out:hover {{
      background: {FLAT_PILL_BUTTONS["standard"].hover_bg};
    }}
    .section {{ margin-top: 0; }}
    .sec-head {{ margin-bottom: 1.1rem; }}
    .sec-kicker {{
      font-family: "SF Mono", "Menlo", ui-monospace, monospace;
      font-size: 0.68rem;
      font-weight: 600;
      letter-spacing: 0.07em;
      text-transform: uppercase;
      color: var(--accent);
      margin-bottom: 0.2rem;
    }}
    h2 {{
      margin: 0 0 0.25rem;
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Inter", "Segoe UI", sans-serif;
      font-size: 1.18rem;
      font-weight: 600;
      letter-spacing: -0.018em;
      color: var(--ink);
    }}
    .sub {{ margin: 0; color: var(--muted); font-size: 0.87rem; }}
    .grid-hero {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 0.85rem;
      margin-bottom: 0.85rem;
    }}
    .bento-pair {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 0.85rem;
      align-items: stretch;
    }}
    @media (max-width: 860px) {{
      body {{ padding: 1.5rem 1.15rem 2rem; }}
      .grid-hero, .bento-pair {{ grid-template-columns: 1fr; }}
    }}
    .card-hero {{
      position: relative;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      text-decoration: none;
      color: inherit;
      border: 1px solid var(--border);
      border-radius: 15px;
      padding: 1.05rem 1.25rem 0.92rem;
      background: #ffffff;
      box-shadow: 0 1px 3px rgba(15, 23, 42, 0.03);
      transition: transform 0.18s ease, border-color 0.18s ease, box-shadow 0.18s ease;
    }}
    .hero-ai, .hero-bi {{
      background: #ffffff;
    }}
    .card-hero:hover {{
      transform: translateY(-2px);
      border-color: var(--border-strong);
      box-shadow: 0 10px 24px rgba(15, 23, 42, 0.065);
    }}
    .card-hero:hover .app-icon-lg {{
      color: var(--accent);
      background: var(--accent-soft);
      border-color: var(--accent-border);
    }}
    .hero-top {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 0.75rem;
      margin-bottom: 0.55rem;
    }}
    .hero-brand {{
      display: flex;
      align-items: center;
      gap: 0.75rem;
    }}
    .hero-meta {{
      font-family: "SF Mono", "Menlo", ui-monospace, monospace;
      font-size: 0.66rem;
      letter-spacing: 0.03em;
      color: var(--muted);
      margin-top: 0.08rem;
    }}
    .card-hero .card-title {{
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Inter", sans-serif;
      font-weight: 650;
      font-size: 1.06rem;
      letter-spacing: -0.022em;
      color: var(--ink);
    }}
    .card-hero .card-desc {{
      margin: 0;
      color: var(--muted);
      font-size: 0.82rem;
      line-height: 1.44;
    }}
    .hero-foot {{
      display: flex;
      align-items: center;
      justify-content: flex-end;
      gap: 0.3rem;
      margin-top: 0.6rem;
      font-size: 0.75rem;
      font-weight: 600;
      color: var(--accent);
      opacity: 0.85;
      transition: opacity 0.16s ease, transform 0.16s ease;
    }}
    .card-hero:hover .hero-foot {{ opacity: 1; transform: translateX(2px); }}
    .bento-module {{
      background: #ffffff;
      border: 1px solid var(--border);
      border-radius: 15px;
      padding: 0.78rem 1rem 0.5rem;
      box-shadow: 0 1px 3px rgba(15, 23, 42, 0.025);
      display: flex;
      flex-direction: column;
    }}
    .module-head {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 0 0.25rem 0.5rem;
      border-bottom: 1px solid var(--border);
      margin-bottom: 0.25rem;
    }}
    .module-kicker {{
      font-family: "SF Mono", "Menlo", ui-monospace, monospace;
      font-size: 0.65rem;
      font-weight: 600;
      letter-spacing: 0.07em;
      text-transform: uppercase;
      color: var(--muted);
    }}
    .app-list {{
      display: flex;
      flex-direction: column;
    }}
    .app-row {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem;
      padding: 0.48rem 0.4rem;
      border-radius: 10px;
      transition: background 0.14s ease;
    }}
    .app-row + .app-row {{
      border-top: 1px solid rgba(15, 23, 42, 0.045);
    }}
    .app-row:not(.card-disabled):hover {{
      background: #f8fafc;
    }}
    .app-row:not(.card-disabled):hover .app-icon {{
      color: var(--accent);
      background: var(--accent-soft);
      border-color: var(--accent-border);
    }}
    .app-row-main {{
      display: flex;
      align-items: center;
      gap: 0.78rem;
      text-decoration: none;
      color: inherit;
      flex: 1;
      min-width: 0;
    }}
    .app-row-text {{
      display: flex;
      flex-direction: column;
      min-width: 0;
    }}
    .app-row-title {{
      font-weight: 600;
      font-size: 0.9rem;
      letter-spacing: -0.012em;
      color: var(--ink);
      line-height: 1.25;
    }}
    .app-row-desc {{
      font-size: 0.77rem;
      color: var(--muted);
      line-height: 1.35;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}
    .app-row-actions {{
      display: inline-flex;
      align-items: center;
      gap: 0.45rem;
      flex-shrink: 0;
    }}
    .app-row-badge-link {{
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      text-decoration: none;
      color: inherit;
    }}
    .chev {{
      color: #9ca3af;
      font-size: 1rem;
      line-height: 1;
      transition: transform 0.14s ease, color 0.14s ease;
    }}
    .app-row:not(.card-disabled):hover .chev {{
      color: var(--accent);
      transform: translateX(2px);
    }}
    .row-pill-link {{
      font-size: 0.69rem;
      font-weight: 600;
      padding: 0.16rem 0.52rem;
      border-radius: 999px;
      background: #f8fafc;
      border: 1px solid var(--border-strong);
      color: var(--ink);
      text-decoration: none;
      white-space: nowrap;
      transition: background 0.14s ease, border-color 0.14s ease, color 0.14s ease;
    }}
    .row-pill-link:hover {{
      background: var(--accent-soft);
      border-color: var(--accent-border);
      color: var(--accent);
    }}
    .card-disabled {{
      opacity: 0.5;
      filter: grayscale(0.75);
      cursor: not-allowed;
      pointer-events: none;
      user-select: none;
    }}
    .app-icon {{
      width: 34px;
      height: 34px;
      border-radius: 9px;
      background: #f8fafc;
      border: 1px solid rgba(15, 23, 42, 0.07);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      color: var(--ink);
      flex-shrink: 0;
      transition: color 0.16s ease, background 0.16s ease, border-color 0.16s ease;
    }}
    .app-icon svg {{ width: 17px; height: 17px; }}
    .app-icon-lg {{
      width: 42px;
      height: 42px;
      border-radius: 11px;
    }}
    .app-icon-lg svg {{ width: 20px; height: 20px; }}
    .badge {{
      font-family: {FONT_SANS};
      font-size: 0.68rem;
      font-weight: 600;
      padding: 0.16rem 0.54rem;
      border-radius: 999px;
      background: {p_med.bg};
      border: 1px solid {p_med.border};
      color: {p_med.fg};
      white-space: nowrap;
      letter-spacing: 0.005em;
    }}
    .badge-neutral {{
      background: {p_neu.bg};
      border-color: {p_neu.border};
      color: {p_neu.fg};
    }}
    .badge-urgent {{
      background: {p_urg.bg};
      border-color: {p_urg.border};
      color: {p_urg.fg};
    }}
    .badge-warn {{
      background: {p_high.bg};
      border-color: {p_high.border};
      color: {p_high.fg};
    }}
    .badge-ok {{
      background: {p_low.bg};
      border-color: {p_low.border};
      color: {p_low.fg};
    }}
    .badge-disabled {{
      background: rgba(15, 23, 42, 0.05);
      border-color: rgba(15, 23, 42, 0.09);
      color: #6b7280;
    }}
    .cal-strip {{
      margin-bottom: 0.95rem;
      background: #ffffff;
      border: 1px solid var(--border);
      border-radius: 15px;
      padding: 0.9rem 1.2rem 0.95rem;
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.025);
    }}
    .cal-bar {{
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      align-items: center;
      gap: 1.25rem;
      padding-bottom: 0.72rem;
      border-bottom: 1px solid var(--border);
      margin-bottom: 0.72rem;
    }}
    @media (max-width: 720px) {{
      .cal-bar {{ grid-template-columns: 1fr; gap: 0.65rem; }}
    }}
    .cal-head-left {{
      display: flex;
      flex-direction: column;
      gap: 0.3rem;
      min-width: 0;
    }}
    .cal-top-row {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.55rem;
    }}
    .cal-label {{
      font-weight: 600;
      font-size: 0.9rem;
      color: var(--ink);
      letter-spacing: -0.015em;
      white-space: nowrap;
    }}
    .cal-meta-strip {{
      display: inline-flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.5rem;
      font-size: 0.77rem;
      font-weight: 500;
      font-variant-numeric: tabular-nums;
      color: var(--muted);
    }}
    .cal-meta-strip strong {{
      color: var(--ink);
      font-weight: 600;
    }}
    .cal-sep {{
      width: 1px;
      height: 11px;
      background: var(--border-strong);
      display: inline-block;
    }}
    .cal-badges {{ display: flex; flex-wrap: wrap; gap: 0.45rem; align-items: center; }}
    .cal-controls {{ display: flex; gap: 0.42rem; align-items: center; justify-self: end; flex-shrink: 0; }}
    .cal-input {{
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.24rem 0.55rem;
      font-size: 0.75rem;
      font-family: inherit;
      font-variant-numeric: tabular-nums;
      background: #fafafa;
      color: var(--ink);
    }}
    .cal-reset-btn {{
      width: 28px;
      height: 28px;
      padding: 0;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: #fafafa;
      color: var(--ink);
      cursor: pointer;
      transition: background 0.14s ease, border-color 0.14s ease, opacity 0.14s ease;
    }}
    .cal-reset-btn:hover:not(:disabled) {{
      background: #ffffff;
      border-color: var(--border-strong);
    }}
    .cal-reset-btn:disabled {{
      opacity: 0.32;
      color: var(--muted);
      cursor: default;
    }}
    .cal-reset-btn svg {{ width: 14px; height: 14px; }}
    .cal-cols {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 1.5rem;
    }}
    @media (max-width: 760px) {{ .cal-cols {{ grid-template-columns: 1fr; gap: 0.85rem; }} }}
    .cal-subhead {{
      font-family: "SF Mono", "Menlo", ui-monospace, monospace;
      font-size: 0.64rem;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--muted);
      margin-bottom: 0.35rem;
    }}
    .cal-list {{ display: flex; flex-direction: column; min-height: 90px; }}
    .cal-item {{
      display: grid;
      grid-template-columns: 4.5rem 1fr auto;
      gap: 0.65rem;
      align-items: center;
      font-size: 0.79rem;
      line-height: 1.3;
      height: 30px;
      padding: 0 0.15rem;
    }}
    .cal-item + .cal-item {{
      border-top: 1px solid rgba(15, 23, 42, 0.05);
    }}
    .cal-tag {{
      display: inline-flex;
      align-items: center;
      gap: 0.36rem;
      font-size: 0.73rem;
      font-weight: 500;
      color: var(--muted);
      white-space: nowrap;
    }}
    .cal-dot {{
      width: 6px;
      height: 6px;
      border-radius: 50%;
      background: #9ca3af;
      flex-shrink: 0;
    }}
    .cal-dot-med {{ background: {p_med.fg}; }}
    .cal-dot-high {{ background: {p_high.fg}; }}
    .cal-name {{ color: var(--ink); font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .cal-meta {{ display: inline-flex; align-items: center; gap: 0.42rem; white-space: nowrap; }}
    .cal-dates {{ font-size: 0.73rem; color: var(--muted); }}
    .cal-rel {{
      font-size: 0.66rem;
      font-weight: 600;
      color: var(--muted);
    }}
    .cal-rel-med {{
      color: {p_med.fg};
    }}
    .cal-rel-high {{
      padding: 0.08rem 0.44rem;
      border-radius: 999px;
      background: {p_high.bg};
      border: 1px solid {p_high.border};
      color: {p_high.fg};
    }}
    .cal-empty {{ font-size: 0.78rem; color: var(--muted); padding: 0.35rem 0; }}
    .freshness-bar {{
      position: fixed;
      top: 0;
      left: 0;
      right: 0;
      z-index: 200;
      padding: 0.44rem 1.25rem;
      display: grid;
      grid-template-columns: 1fr auto 1fr;
      align-items: center;
      gap: 0.75rem;
      background: var(--bg);
      font-size: 0.71rem;
      color: var(--muted);
      font-variant-numeric: tabular-nums;
      font-feature-settings: "tnum" 1;
    }}
    .portal-clock {{
      justify-self: start;
      min-width: 13ch;
      text-align: left;
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
      font-feature-settings: "tnum" 1;
    }}
    .perimeter-meta {{
      justify-self: center;
      white-space: nowrap;
    }}
    .freshness-line {{
      justify-self: end;
      display: inline-flex;
      align-items: center;
      gap: 0.42rem;
      white-space: nowrap;
      cursor: default;
    }}
    .topbar-link {{
      color: inherit;
      text-decoration: none;
      cursor: pointer;
      transition: color 0.14s ease;
    }}
    .topbar-link:hover {{ color: var(--ink); }}
    @media (max-width: 860px) {{
      .freshness-bar {{
        position: static;
        padding: 0.45rem 1rem 0.2rem;
        grid-template-columns: 1fr;
        justify-items: center;
        gap: 0.2rem;
      }}
      body {{
        flex-direction: column;
        align-items: stretch;
        padding-top: 0.4rem;
      }}
      .perimeter-meta, .freshness-line, .portal-clock {{
        justify-self: center;
        text-align: center;
      }}
    }}
    {render_health_dot_css()}
    {render_corner_trigger_css()}
    @media (max-height: 920px) and (min-width: 861px) {{
      body {{ padding: clamp(3.3rem, 7vh, 4.6rem) 2rem 0.85rem; }}
      .masthead {{ padding-bottom: 0.55rem; margin-bottom: 0.68rem; }}
      .masthead-bar {{ padding-bottom: 0; margin-bottom: 0.24rem; }}
      h1 {{ font-size: 1.58rem; margin-bottom: 0.22rem; }}
      .lead {{ font-size: 0.84rem; line-height: 1.34; }}
      .cal-strip {{ padding: 0.6rem 1.05rem 0.62rem; margin-bottom: 0.6rem; }}
      .cal-bar {{ padding-bottom: 0.44rem; margin-bottom: 0.44rem; }}
      .cal-list {{ min-height: 72px; }}
      .cal-item {{ height: 24px; font-size: 0.76rem; }}
      .grid-hero {{ gap: 0.62rem; margin-bottom: 0.62rem; }}
      .bento-pair {{ gap: 0.62rem; }}
      .card-hero {{ padding: 0.72rem 1.05rem 0.64rem; }}
      .hero-top {{ margin-bottom: 0.32rem; }}
      .hero-foot {{ margin-top: 0.35rem; }}
      .bento-module {{ padding: 0.55rem 0.9rem 0.34rem; }}
      .module-head {{ padding-bottom: 0.34rem; margin-bottom: 0.14rem; }}
      .app-row {{ padding: 0.32rem 0.35rem; }}
      .app-icon {{ width: 30px; height: 30px; }}
      .app-icon-lg {{ width: 36px; height: 36px; }}
    }}
  </style>
</head>
<body>
  <div class="freshness-bar" id="edu-freshness-bar" data-status-api="{html.escape(status_api_href)}" role="status" aria-live="off">
    <time class="portal-clock" id="edu-portal-clock" data-tz="{html.escape(tz_name)}" aria-label="Current campus time">{html.escape(initial_clock)}</time>
    {perimeter_html}
    {freshness_html}
  </div>
  <div class="wrap">
    <header class="masthead">
      <div class="masthead-bar">
        <span class="org-mark">division-labs / edu-oss</span>
      </div>
      <div class="masthead-main">
        <div class="title-block">
          <h1>edu-oss Platform Portal</h1>
          <p class="lead">Higher-Education Dual-Server Data Lakehouse, Governance, Certified BI, Statutory Reporting &amp; Local AI</p>
        </div>
        <div class="controls">
          <div class="status-group">
            <span class="pill"><strong>Env</strong>{html.escape(active_env)}</span>
            <span class="status-sep" aria-hidden="true"></span>
            <span class="pill"><strong>Role</strong>{html.escape(role)}</span>
          </div>
          <a class="btn-out" href="/oauth2/sign_out">Sign out</a>
        </div>
      </div>
    </header>
    <section class="cal-strip" id="edu-calendar-panel" data-api="{html.escape(cal_api_href)}" data-source="dim_institutional_calendar">
      <div class="cal-bar">
        <div class="cal-head-left">
          <div class="cal-top-row">
            <span class="cal-label">Where Are We Now?</span>
            {issue_badge_html}
          </div>
          <div class="cal-meta-strip" id="edu-cal-badges">
            <strong id="edu-cal-date">{html.escape(f"{ref_dt.strftime('%b')} {ref_dt.day}, {ref_dt.year}")}</strong>
            <span class="cal-sep" aria-hidden="true"></span>
            <span><span id="edu-cal-fq">{html.escape(str(cal_ctx["fiscal_quarter_label"]))}</span> &middot; <span id="edu-cal-cq">{html.escape(str(cal_ctx["calendar_quarter_label"]))}</span></span>
            <span class="cal-sep" aria-hidden="true"></span>
            <span id="edu-cal-cycle">{html.escape(str(cal_ctx["planning_cycle_code"]))}</span>
            <span class="cal-sep" aria-hidden="true"></span>
            <span id="edu-cal-term">{html.escape(term_badge)}</span>
          </div>
        </div>
        <div class="cal-controls">
          <input type="date" class="cal-input" id="edu-cal-date-input" value="{html.escape(str(cal_ctx["calendar_date"]))}" data-initial="{html.escape(str(cal_ctx["calendar_date"]))}" aria-label="Calendar date" />
          <button type="button" class="cal-reset-btn" id="edu-cal-reset-btn" title="Reset to current date" aria-label="Reset to current date" disabled>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/></svg>
          </button>
        </div>
      </div>
      <div class="cal-cols">
        <div>
          <div class="cal-subhead">Active</div>
          <div class="cal-list" id="edu-cal-active">{active_cal_html}</div>
        </div>
        <div>
          <div class="cal-subhead">Upcoming (<span id="edu-cal-q-label">{html.escape(str(cal_ctx["calendar_quarter_label"]))}</span>)</div>
          <div class="cal-list" id="edu-cal-quarter">{quarter_cal_html}</div>
        </div>
      </div>
    </section>
    <section class="section">
      <div class="grid-hero">{hero_cards_html}</div>
      <div class="bento-pair">
        <div class="bento-module">
          <div class="module-head">
            <span class="module-kicker">Governance &amp; Service Desk</span>
          </div>
          <div class="app-list">{workspace_cards_html}</div>
        </div>
        <div class="bento-module">
          <div class="module-head">
            <span class="module-kicker">ELT, SQL, IDE &amp; ML</span>
          </div>
          <div class="app-list">{engineering_cards_html}</div>
        </div>
      </div>
    </section>
  </div>
{projects_corner_html}
{settings_corner_html}
  <script>
  try {{
    {render_local_storage_js(default_items=PLATFORM_LIGHT_THEME_STORAGE_DEFAULTS)}
  }} catch (_e) {{}}
  (function () {{
    var panel = document.getElementById("edu-calendar-panel");
    var inp = document.getElementById("edu-cal-date-input");
    var resetBtn = document.getElementById("edu-cal-reset-btn");
    if (!panel || !inp) return;
    var MONTHS = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
    var CAT_LABELS = {{
      STRATEGY_ACCRED: "Strategy",
      BREAK_CLOSURE: "Break",
      STATUTORY_FILING: "Filing",
      BUDGET_BOARD: "Budget",
      ACADEMIC: "Academic",
      SURVEY_IRB: "Survey"
    }};
    function esc(s) {{
      return String(s === null || s === undefined ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    }}
    function parseIso(s) {{
      var p = String(s || "").split("-");
      return p.length === 3 ? new Date(Number(p[0]), Number(p[1]) - 1, Number(p[2])) : null;
    }}
    function fmtRange(s, e) {{
      var sd = parseIso(s), ed = parseIso(e);
      if (!sd || !ed) return s + " .. " + e;
      if (s === e) return MONTHS[sd.getMonth()] + " " + sd.getDate();
      if (sd.getMonth() === ed.getMonth() && sd.getFullYear() === ed.getFullYear()) {{
        return MONTHS[sd.getMonth()] + " " + sd.getDate() + "\\u2013" + ed.getDate();
      }}
      return MONTHS[sd.getMonth()] + " " + sd.getDate() + " \\u2013 " + MONTHS[ed.getMonth()] + " " + ed.getDate();
    }}
    function relBadge(s, e, refS, isAct) {{
      var sd = parseIso(s), ed = parseIso(e), rd = parseIso(refS);
      if (!sd || !ed || !rd) return ["", false];
      var dayMs = 86400000;
      if (isAct) {{
        var rem = Math.round((ed - rd) / dayMs);
        if (rem === 0) return ["Ends today", true];
        if (rem <= 3) return [rem + "d left", true];
        return ["Active", false];
      }}
      var diff = Math.round((sd - rd) / dayMs);
      if (diff === 1) return ["Tomorrow", true];
      return ["In " + diff + "d", diff <= 3];
    }}
    function renderItem(ev, refS, isAct) {{
      var rawCat = String(ev.event_category || "PLANNING");
      var cat = CAT_LABELS[rawCat] || rawCat.replace(/_/g, " ");
      var rb = relBadge(ev.start_date, ev.end_date, refS, isAct);
      var relCls = rb[1] ? "cal-rel cal-rel-high" : (rawCat === "STATUTORY_FILING" ? "cal-rel cal-rel-med" : "cal-rel");
      var dotCls = rb[1] ? "cal-dot cal-dot-high" : (rawCat === "STATUTORY_FILING" ? "cal-dot cal-dot-med" : "cal-dot");
      var relHtml = rb[0] ? '<span class="' + relCls + '">' + esc(rb[0]) + "</span>" : "";
      return '<div class="cal-item"><span class="cal-tag"><span class="' + dotCls + '" aria-hidden="true"></span>' + esc(cat) + '</span><span class="cal-name" title="' + esc(ev.event_name) + '">' + esc(ev.event_name) + '</span><span class="cal-meta"><span class="cal-dates">' + esc(fmtRange(ev.start_date, ev.end_date)) + "</span>" + relHtml + "</span></div>";
    }}
    function renderList(el, items, emptyMsg, refS, isAct) {{
      if (!items || !items.length) {{
        el.innerHTML = '<span class="cal-empty">' + esc(emptyMsg) + "</span>";
        return;
      }}
      el.innerHTML = items.slice(0, 3).map(function (ev) {{ return renderItem(ev, refS, isAct); }}).join("");
    }}
    function loadDate(dateStr) {{
      if (!dateStr) return;
      if (resetBtn) {{
        resetBtn.disabled = (dateStr === inp.dataset.initial);
      }}
      fetch(panel.dataset.api + "?date=" + encodeURIComponent(dateStr), {{ credentials: "same-origin" }})
        .then(function (r) {{ return r.ok ? r.json() : null; }})
        .then(function (d) {{
          if (!d) return;
          var rd = parseIso(d.calendar_date);
          document.getElementById("edu-cal-date").textContent = rd ? (MONTHS[rd.getMonth()] + " " + rd.getDate() + ", " + rd.getFullYear()) : d.calendar_date;
          document.getElementById("edu-cal-cq").textContent = d.calendar_quarter_label;
          document.getElementById("edu-cal-fq").textContent = d.fiscal_quarter_label;
          document.getElementById("edu-cal-cycle").textContent = d.planning_cycle_code;
          document.getElementById("edu-cal-term").textContent = d.term_code || "Planned Horizon";
          document.getElementById("edu-cal-q-label").textContent = d.calendar_quarter_label;
          var upItems = (d.upcoming_events && d.upcoming_events.length) ? d.upcoming_events : (d.quarter_events || []).filter(function (ev) {{
            return String(ev.start_date || "") > String(d.calendar_date || "");
          }});
          var issueEl = document.getElementById("edu-cal-issue");
          var alerts = [];
          var isUrgent = false;
          if (d.conflict_alerts && d.conflict_alerts.length) {{
            alerts.push(d.conflict_alerts.length + " Survey Conflict" + (d.conflict_alerts.length > 1 ? "s" : ""));
            isUrgent = true;
          }}
          if (d.is_campus_break_or_closure) alerts.push("Campus Break / Closure");
          if (d.cooldown_instruments && d.cooldown_instruments.length) alerts.push("30d Cooldown: " + d.cooldown_instruments.join(", "));
          if (alerts.length) {{
            issueEl.textContent = alerts.slice(0, 2).join(" \\u00b7 ");
            issueEl.className = isUrgent ? "badge badge-urgent" : "badge badge-warn";
          }} else {{
            issueEl.textContent = "On track";
            issueEl.className = "badge badge-ok";
          }}
          renderList(document.getElementById("edu-cal-active"), d.active_events, "No active milestones", d.calendar_date, true);
          renderList(document.getElementById("edu-cal-quarter"), upItems, "No upcoming milestones", d.calendar_date, false);
        }});
    }}
    inp.addEventListener("change", function () {{ loadDate(inp.value); }});
    if (resetBtn) {{
      resetBtn.addEventListener("click", function () {{
        inp.value = inp.dataset.initial || "";
        loadDate(inp.value);
      }});
    }}
  }})();
  (function () {{
    var clockEl = document.getElementById("edu-portal-clock");
    if (!clockEl) return;
    var tz = clockEl.dataset.tz || "America/New_York";
    var fmt;
    try {{
      fmt = new Intl.DateTimeFormat("en-US", {{
        timeZone: tz,
        hour12: false,
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        timeZoneName: "short"
      }});
    }} catch (_err) {{
      fmt = new Intl.DateTimeFormat("en-US", {{
        hour12: false,
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        timeZoneName: "short"
      }});
    }}
    function tick() {{
      var parts = fmt.formatToParts(new Date());
      var h = "00", m = "00", s = "00", zn = "";
      for (var i = 0; i < parts.length; i++) {{
        if (parts[i].type === "hour") h = parts[i].value === "24" ? "00" : parts[i].value;
        else if (parts[i].type === "minute") m = parts[i].value;
        else if (parts[i].type === "second") s = parts[i].value;
        else if (parts[i].type === "timeZoneName") zn = parts[i].value;
      }}
      clockEl.textContent = h + ":" + m + ":" + s + (zn ? " " + zn : "");
      setTimeout(tick, 1000 - (Date.now() % 1000) + 15);
    }}
    tick();
  }})();
  (function () {{
    var bar = document.getElementById("edu-freshness-bar");
    var line = document.getElementById("edu-freshness-line");
    var dot = document.getElementById("edu-health-dot");
    var txt = document.getElementById("edu-freshness-text");
    if (!bar || !line || !dot || !txt) return;
    var apiUrl = bar.dataset.statusApi || "";
    if (!apiUrl || window.location.protocol === "file:") return;
    var inFlight = false;
    function pollStatus() {{
      if (inFlight || document.visibilityState === "hidden") return;
      inFlight = true;
      fetch(apiUrl, {{ credentials: "same-origin", cache: "no-store" }})
        .then(function (r) {{ return r.ok ? r.json() : null; }})
        .then(function (d) {{
          if (!d || typeof d !== "object") return;
          if (d.portal_line && txt.textContent !== d.portal_line) txt.textContent = d.portal_line;
          if (d.health && d.health.state) {{
            var st = String(d.health.state);
            if (dot.dataset.health !== st) {{
              dot.dataset.health = st;
              dot.className = "edu-health-dot edu-health-dot-" + st;
            }}
          }}
          if (d.health && d.health.tooltip && line.title !== d.health.tooltip) {{
            line.title = d.health.tooltip;
            line.setAttribute("aria-label", d.health.tooltip);
          }}
        }})
        .catch(function () {{}})
        .finally(function () {{ inFlight = false; }});
    }}
    setInterval(pollStatus, 15000);
    document.addEventListener("visibilitychange", function () {{
      if (document.visibilityState === "visible") pollStatus();
    }});
  }})();
  </script>
</body>
</html>
"""
