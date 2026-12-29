"""Full-screen EduOSS Platform Settings (`/settings/`) modular shell & Access & People console."""

from __future__ import annotations

import html
import json
from dataclasses import dataclass
from typing import Any, Literal

from scripts.brand_tokens import (
    BRAND_PALETTE,
    FONT_MONO,
    FONT_SANS,
    KANBAN_STATUS_PILLS,
    SCROLL_DOWN_CHEVRON_SVG,
    SCROLL_TOP_CHEVRONS_SVG,
    render_scroll_stage_css,
    render_ui_primitives_css,
)


@dataclass(frozen=True)
class SettingsSectionSpec:
    """Declarative left-rail section contract for `/settings/` across v0.6 -> v1.0.0 milestones."""

    section_id: str
    title: str
    icon_svg: str
    status: Literal["active", "planned"] = "planned"
    milestone_hint: str = ""


SETTINGS_SECTIONS: tuple[SettingsSectionSpec, ...] = (
    SettingsSectionSpec(
        section_id="access",
        title="Access & People",
        icon_svg='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>',
        status="active",
        milestone_hint="#293",
    ),
    SettingsSectionSpec(
        section_id="general",
        title="General",
        icon_svg='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 3v18"/><path d="M3 12h18"/></svg>',
        status="planned",
        milestone_hint="#336, #338, #343, #344",
    ),
    SettingsSectionSpec(
        section_id="connectors",
        title="Connectors",
        icon_svg='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>',
        status="planned",
        milestone_hint="#329-#335, #343",
    ),
    SettingsSectionSpec(
        section_id="privacy_ai",
        title="Privacy & AI",
        icon_svg='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>',
        status="planned",
        milestone_hint="#256, #345",
    ),
    SettingsSectionSpec(
        section_id="system",
        title="System",
        icon_svg='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="8" rx="2"/><rect x="2" y="13" width="20" height="8" rx="2"/></svg>',
        status="planned",
        milestone_hint="#349, #353-#355",
    ),
    SettingsSectionSpec(
        section_id="backups_export",
        title="Backups & Export",
        icon_svg='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>',
        status="planned",
        milestone_hint="#342, #349, #350",
    ),
)


def _render_rail_items() -> str:
    """Render HTML button markup for each declared left-rail settings section.

    Returns:
        Newline-delimited HTML `<button>` elements for active and planned sections.
    """
    # Collect escaped button fragments for every section in the declarative registry.
    items: list[str] = []
    for sec in SETTINGS_SECTIONS:
        # Active sections render as enabled interactive navigation tabs.
        if sec.status == "active":
            items.append(
                f'<button class="rail-item active" type="button" data-section="{html.escape(sec.section_id)}">'
                f"{sec.icon_svg}<span>{html.escape(sec.title)}</span></button>"
            )
        else:
            # Planned sections render disabled with milestone tooltip context.
            tip = f"Planned ({sec.milestone_hint})" if sec.milestone_hint else "Planned"
            # Emit a disabled button preserving consistent icon/title layout in the rail.
            items.append(
                f'<button class="rail-item rail-planned" type="button" data-section="{html.escape(sec.section_id)}" '
                f'disabled title="{html.escape(tip)}">'
                f"{sec.icon_svg}<span>{html.escape(sec.title)}</span></button>"
            )
    # Join items with indentation matching the surrounding `<nav>` template.
    return "\n        ".join(items)


def render_settings_html(
    *,
    principal_email: str,
    principal_roles: list[str],
    is_admin: bool,
    gitops_locked: bool,
    allow_ui_l4_grant: bool,
    portal_href: str = "/",
    initial_payload: dict[str, Any] | None = None,
) -> str:
    """Render the full-screen Admin `/settings/` control plane with left rail and slide-over drawers.

    Args:
        principal_email: Authenticated operator email displayed in the settings header.
        principal_roles: Effective RBAC role slugs assigned to the current principal.
        is_admin: Whether the principal holds administrative mutation privileges.
        gitops_locked: True when GitOps custody mode makes UI mutations read-only.
        allow_ui_l4_grant: True when UI role grants are permitted up to L4 read-only ceiling.
        portal_href: Relative or absolute return URL for the EduOSS portal shell.
        initial_payload: Optional preloaded RBAC/sync state dictionary embedded for first paint.

    Returns:
        Complete self-contained HTML5 document string for the `/settings/` console.
    """
    # Load shared brand color palette and status-pill tokens for CSS variables.
    p = BRAND_PALETTE
    p_med = KANBAN_STATUS_PILLS["medium"]
    p_low = KANBAN_STATUS_PILLS["low"]
    # Load high-severity and urgent pill palettes for sync drift and L4 warnings.
    p_high = KANBAN_STATUS_PILLS["high"]
    p_urg = KANBAN_STATUS_PILLS["urgent"]
    # Render reusable UI primitive and scroll-stage stylesheets once per response.
    primitives_css = render_ui_primitives_css()
    scroll_stage_css = render_scroll_stage_css()
    # Normalize optional initial payload and escape closing tags for safe inline JSON script boot.
    init = initial_payload or {}
    boot_json = json.dumps(
        {
            # Embed principal identity and active custody/ceiling flags for client-side hydration.
            "principal_email": principal_email,
            "principal_roles": principal_roles,
            "is_admin": is_admin,
            # Propagate GitOps lock and L4 sensitivity ceiling toggles to client controls.
            "gitops_locked": gitops_locked,
            "allow_ui_l4_grant": allow_ui_l4_grant,
            # Include portal back-navigation link and initial server-rendered state snapshot.
            "portal_href": portal_href,
            "initial": init,
        }
    ).replace("</", "<\\/")

    # Build left-rail navigation markup and status pill labels for custody and sensitivity ceiling.
    rail_items_html = _render_rail_items()
    custody_label = "GitOps Locked" if gitops_locked else "UI Managed"
    custody_cls = "edu-pill edu-pill-warn" if gitops_locked else "edu-pill"
    # Derive sensitivity ceiling badge text and semantic pill class from the L4 grant toggle.
    ceiling_label = "L4 RO" if allow_ui_l4_grant else "L3 Max"
    ceiling_cls = "edu-pill edu-pill-ok" if allow_ui_l4_grant else "edu-pill edu-pill-warn"
    # Summarize downstream service sync status counts from the preloaded state payload.
    sync_raw = init.get("sync")
    sync_rows: list[Any] = sync_raw if isinstance(sync_raw, list) else []
    synced_n = sum(1 for s in sync_rows if isinstance(s, dict) and s.get("status") == "synced")
    total_n = len(sync_rows) or 6

    # Emit an informational read-only banner whenever GitOps lock mode is active.
    gitops_banner = (
        '<div class="notice-banner" role="status">GitOps Lock active (<code>gitops_locked</code>) — UI edits are read-only. Export JSON and submit a Git PR to <code>eduoss.provision.json</code>.</div>'
        if gitops_locked
        else ""
    )

    # Assemble and return the complete standalone HTML document for `/settings/`.
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Settings · EduOSS</title>
  <style>
    :root {{
      --bg: {p["bg"]};
      --surface: {p["surface"]};
      --surface-soft: {p["surface_subtle"]};
      --border: {p["border"]};
      --border-strong: {p["border_strong"]};
      --border-soft: rgba(15, 23, 42, 0.05);
      --ink: {p["ink"]};
      --ink-muted: {p["text"]};
      --ink-subtle: {p["muted"]};
      --brand: {p["accent"]};
      --brand-tint: {p_med.bg};
      --brand-tint-border: {p_med.border};
      --ok-fg: {p_low.fg};
      --ok-bg: {p_low.bg};
      --warn-fg: {p_high.fg};
      --warn-bg: {p_high.bg};
      --warn-bd: {p_high.border};
      --err-fg: {p_urg.fg};
      --err-bg: {p_urg.bg};
      --err-bd: {p_urg.border};
      --font-mono: {FONT_MONO};
    }}
    * {{ box-sizing: border-box; }}
    html, body {{
      margin: 0; padding: 0; height: 100%;
      background: var(--bg); color: var(--ink);
      font-family: {FONT_SANS}; font-size: 14px;
      -webkit-font-smoothing: antialiased;
    }}
    {primitives_css}
    {scroll_stage_css}
    .kicker {{
      font-family: var(--font-mono);
      font-size: 0.65rem; font-weight: 600;
      letter-spacing: 0.06em; text-transform: uppercase;
      color: var(--ink-subtle);
    }}
    .settings-shell {{
      display: grid;
      grid-template-columns: 242px minmax(0, 1fr);
      height: 100vh; width: 100vw; overflow: hidden; position: relative;
    }}
    .settings-close {{
      position: fixed; top: 18px; right: 20px; z-index: 40;
      width: 34px; height: 34px; border-radius: 9px;
      border: 1px solid var(--border); background: var(--surface); color: var(--ink-subtle);
      display: inline-flex; align-items: center; justify-content: center;
      text-decoration: none; cursor: pointer;
      transition: background 0.14s ease, color 0.14s ease, border-color 0.14s ease;
    }}
    .settings-close:hover {{ background: var(--surface-soft); color: var(--ink); border-color: var(--border-strong); }}
    .settings-rail {{
      background: var(--surface); border-right: 1px solid var(--border);
      padding: 20px 14px 16px; display: flex; flex-direction: column; gap: 4px; overflow-y: auto;
    }}
    .rail-brand {{
      display: flex; align-items: center; gap: 10px;
      padding: 2px 8px 14px; border-bottom: 1px solid var(--border-soft); margin-bottom: 10px;
    }}
    .rail-brand-mark {{
      width: 28px; height: 28px; border-radius: 8px; background: var(--brand); color: #fff;
      display: inline-flex; align-items: center; justify-content: center;
      font-weight: 600; font-size: 0.76rem; flex-shrink: 0;
    }}
    .rail-brand-title {{ font-size: 0.9rem; font-weight: 600; color: var(--ink); line-height: 1.2; }}
    .rail-brand-sub {{ font-size: 0.71rem; color: var(--ink-subtle); }}
    .rail-item {{
      display: flex; align-items: center; gap: 9px; width: 100%; height: 34px; padding: 0 10px;
      border-radius: 8px; border: 1px solid transparent; background: transparent;
      color: var(--ink-muted); font-family: inherit; font-size: 0.81rem; font-weight: 500;
      cursor: pointer; text-align: left; transition: background 0.12s ease, color 0.12s ease;
    }}
    .rail-item svg {{ width: 15px; height: 15px; flex-shrink: 0; }}
    .rail-item:hover:not(:disabled) {{ background: var(--surface-soft); color: var(--ink); }}
    .rail-item.active {{ background: var(--brand-tint); border-color: var(--brand-tint-border); color: var(--brand); }}
    .rail-item.rail-planned {{ opacity: 0.46; cursor: not-allowed; }}
    .rail-status {{
      margin-top: auto; padding-top: 12px; border-top: 1px solid var(--border);
      display: flex; flex-direction: column; gap: 7px; font-size: 0.72rem; color: var(--ink-subtle);
    }}
    .rail-stat-row {{ display: flex; align-items: center; justify-content: space-between; gap: 8px; }}
    .rail-user {{
      margin-top: 4px; padding-top: 8px; border-top: 1px solid var(--border-soft);
      font-size: 0.71rem; color: var(--ink-subtle);
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }}
    .va-main {{
      min-width: 0; height: 100vh; display: flex; flex-direction: column;
      padding: 26px 72px 18px 42px; overflow: hidden;
    }}
    .va-inner {{
      width: 100%; max-width: 980px; margin: 0 auto;
      display: flex; flex-direction: column; height: 100%; min-height: 0;
    }}
    .va-header {{
      display: flex; align-items: flex-end; justify-content: space-between; gap: 16px;
      margin-bottom: 14px; min-height: 50px; flex-shrink: 0;
    }}
    .va-header h1 {{ margin: 3px 0 0; font-size: 1.32rem; font-weight: 600; letter-spacing: -0.02em; }}
    .va-header-actions {{ display: flex; align-items: center; gap: 8px; flex-shrink: 0; }}
    .notice-banner {{
      padding: 9px 12px; border-radius: 8px; border: 1px solid var(--warn-bd);
      background: var(--warn-bg); color: var(--warn-fg); font-size: 0.78rem;
      margin-bottom: 12px; flex-shrink: 0;
    }}
    .list-card {{
      background: var(--surface); border: 1px solid var(--border);
      border-radius: 12px; overflow: hidden; margin-bottom: 14px;
    }}
    .list-section-lbl {{
      padding: 7px 16px; background: var(--surface-soft); border-bottom: 1px solid var(--border);
      display: flex; align-items: center; justify-content: space-between;
    }}
    .list-row {{
      display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: 14px;
      padding: 12px 16px; border-bottom: 1px solid var(--border); cursor: pointer;
      transition: background 0.12s ease;
    }}
    .list-row:last-child {{ border-bottom: none; }}
    .list-row:hover {{ background: var(--surface-soft); }}
    .row-main {{ display: flex; align-items: center; gap: 11px; min-width: 0; }}
    .row-text {{ min-width: 0; flex: 1; }}
    .avatar {{
      width: 32px; height: 32px; border-radius: 999px; flex-shrink: 0;
      background: var(--surface-soft); border: 1px solid var(--border);
      display: inline-flex; align-items: center; justify-content: center;
      font-size: 0.71rem; font-weight: 600; color: var(--ink);
    }}
    .avatar-group {{
      border-radius: 8px; background: var(--brand-tint);
      border-color: var(--brand-tint-border); color: var(--brand);
    }}
    .row-title {{
      font-size: 0.86rem; font-weight: 600; color: var(--ink);
      display: flex; align-items: center; gap: 6px;
    }}
    .row-sub {{
      font-size: 0.75rem; color: var(--ink-subtle); margin-top: 2px;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }}
    .row-quiet {{
      font-size: 0.73rem; color: var(--ink-subtle); text-align: right;
      white-space: nowrap; font-variant-numeric: tabular-nums;
    }}
    .row-chev {{ color: var(--ink-subtle); font-size: 0.9rem; text-align: right; }}
    .audit-row {{
      display: grid; grid-template-columns: 126px 88px minmax(0, 1fr) auto;
      align-items: center; gap: 12px; padding: 10px 16px;
      border-bottom: 1px solid var(--border); font-size: 0.77rem;
    }}
    .audit-row:last-child {{ border-bottom: none; }}
    .audit-ts {{ font-family: var(--font-mono); font-size: 0.69rem; color: var(--ink-subtle); }}
    .drawer-backdrop {{
      position: fixed; inset: 0; background: rgba(15, 23, 42, 0.2);
      backdrop-filter: blur(2px); z-index: 50; display: none; justify-content: flex-end;
    }}
    .drawer-backdrop.open {{ display: flex; }}
    .drawer {{
      width: min(560px, 96vw); height: 100vh; background: var(--surface);
      border-left: 1px solid var(--border); display: flex; flex-direction: column;
      box-shadow: -12px 0 36px rgba(15, 23, 42, 0.08);
    }}
    .drawer-head {{
      padding: 16px 20px; border-bottom: 1px solid var(--border);
      display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-shrink: 0;
    }}
    .drawer-head h2 {{ margin: 2px 0 0; font-size: 1.02rem; font-weight: 600; }}
    .drawer-body {{
      padding: 16px 20px 28px; display: flex; flex-direction: column; gap: 14px;
    }}
    .drawer-foot {{
      padding: 12px 20px; border-top: 1px solid var(--border); background: var(--surface-soft);
      display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-shrink: 0;
    }}
    .cap-group {{
      border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px;
      display: flex; flex-direction: column; gap: 9px;
    }}
    .cap-group-title {{
      font-size: 0.76rem; font-weight: 600; color: var(--ink);
      display: flex; align-items: center; justify-content: space-between; gap: 8px;
    }}
    .cap-line {{
      display: flex; align-items: center; justify-content: space-between; gap: 10px;
      padding-top: 7px; border-top: 1px solid var(--border-soft); font-size: 0.78rem;
    }}
    .cap-line:first-of-type {{ border-top: none; padding-top: 0; }}
    .field-group {{ display: flex; flex-direction: column; gap: 4px; }}
    .field-label {{ font-size: 0.72rem; font-weight: 500; color: var(--ink-subtle); }}
    .field-input, .field-select {{
      height: 32px; padding: 0 10px; border-radius: 8px;
      border: 1px solid var(--border-strong); background: var(--surface);
      color: var(--ink); font-family: inherit; font-size: 0.79rem; width: 100%;
    }}
    .check-grid {{
      display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 6px 12px; font-size: 0.77rem;
    }}
    .check-grid label, .check-line {{
      display: flex; align-items: center; gap: 6px; cursor: pointer; font-size: 0.77rem;
    }}
    .role-check {{
      display: flex; align-items: center; justify-content: space-between; gap: 8px;
      padding: 7px 10px; border: 1px solid var(--border); border-radius: 8px;
      background: var(--surface-soft); font-size: 0.78rem; cursor: pointer;
    }}
    .lifecycle-box {{
      border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px;
      display: flex; flex-direction: column; gap: 8px;
    }}
    .lifecycle-box.warn {{ border-color: var(--warn-bd); background: rgba(255, 251, 235, 0.5); }}
    .lifecycle-box.danger {{ border-color: var(--err-bd); background: rgba(254, 242, 242, 0.5); }}
    .toast {{
      position: fixed; bottom: 20px; right: 22px; z-index: 80;
      background: var(--ink); color: #fff; padding: 9px 14px; border-radius: 8px;
      font-size: 0.79rem; display: none;
    }}
    .toast.show {{ display: block; }}
    .empty-state {{ padding: 28px 18px; text-align: center; color: var(--ink-subtle); font-size: 0.82rem; }}
    @media (max-width: 820px) {{
      .settings-shell {{ grid-template-columns: 1fr; }}
      .settings-rail {{ display: none; }}
      .va-main {{ padding: 20px 18px 18px; }}
      .check-grid {{ grid-template-columns: 1fr; }}
      .audit-row {{ grid-template-columns: 1fr auto; }}
    }}
  </style>
</head>
<body>
  <a class="settings-close" href="{html.escape(portal_href)}" aria-label="Close Settings (Esc)" title="Close Settings (Esc)">
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M18 6L6 18M6 6l12 12"/></svg>
  </a>

  <div class="settings-shell">
    <aside class="settings-rail" aria-label="Settings navigation">
      <div class="rail-brand">
        <span class="rail-brand-mark">EO</span>
        <div>
          <div class="rail-brand-title">Settings</div>
          <div class="rail-brand-sub">EduOSS Platform</div>
        </div>
      </div>

      {rail_items_html}

      <div class="rail-status">
        <div class="rail-stat-row"><span>Custody</span><span class="{custody_cls}" id="rail-custody">{custody_label}</span></div>
        <div class="rail-stat-row"><span>Data Ceiling</span><span class="{ceiling_cls}" id="rail-ceiling">{ceiling_label}</span></div>
        <div class="rail-stat-row"><span>Consoles</span><span style="color:var(--ok-fg);font-weight:500;" id="rail-sync">&#9679; {synced_n}/{total_n} Synced</span></div>
        <div class="rail-user" title="{html.escape(principal_email)}">{html.escape(principal_email or 'admin')}</div>
      </div>
    </aside>

    <main class="va-main">
      <div class="va-inner">
        <header class="va-header">
          <div>
            <div class="kicker">Access &amp; People</div>
            <h1 id="ap-heading">Roles</h1>
          </div>
          <div class="va-header-actions">
            <button class="edu-btn edu-btn-quiet" type="button" id="btn-sec-action">Preview Role</button>
            <button class="edu-btn edu-btn-primary edu-btn-locked" type="button" id="btn-pri-action"{' disabled' if gitops_locked else ''}>+ New Role</button>
          </div>
        </header>

        {gitops_banner}

        <nav class="edu-sub-tabs" role="tablist">
          <button class="edu-sub-tab active" type="button" data-tab="roles" id="tab-roles">Roles (0)</button>
          <button class="edu-sub-tab" type="button" data-tab="people" id="tab-people">People &amp; Groups (0)</button>
          <button class="edu-sub-tab" type="button" data-tab="audit" id="tab-audit">Audit &amp; Review</button>
        </nav>

        <div class="edu-filter-bar" id="filter-bar">
          <input class="edu-field" id="search-input" style="width:240px;" type="search" placeholder="Filter roles..." />
          <div class="edu-filter-chips" id="filter-chips"></div>
        </div>

        <div class="edu-cards-stage" id="main-stage" data-scroll-stage data-scroll-top="0" data-scroll-bottom="0">
          <div class="edu-cards-scroll" id="tab-content"></div>
          <button class="eduoss-top-btn eduoss-top-btn--stage" type="button" data-scroll-top-btn aria-label="Back to top" title="Back to top">
            {SCROLL_TOP_CHEVRONS_SVG}
          </button>
          <button class="eduoss-scroll-btn" type="button" data-scroll-btn aria-label="Scroll down" title="Scroll down">
            {SCROLL_DOWN_CHEVRON_SVG}
          </button>
        </div>
      </div>
    </main>
  </div>

  <div class="drawer-backdrop" id="drawer-backdrop" aria-hidden="true">
    <div class="drawer" role="dialog" aria-modal="true">
      <div class="drawer-head">
        <div>
          <div class="kicker" id="drawer-kicker">Details</div>
          <h2 id="drawer-title">Details</h2>
        </div>
        <button class="edu-btn edu-btn-quiet edu-btn-sm" type="button" id="drawer-close">Close</button>
      </div>
      <div class="edu-cards-stage" id="drawer-stage" data-scroll-stage data-scroll-top="0" data-scroll-bottom="0">
        <div class="edu-cards-scroll">
          <div class="drawer-body" id="drawer-body"></div>
        </div>
        <button class="eduoss-top-btn eduoss-top-btn--stage" type="button" data-scroll-top-btn aria-label="Back to top" title="Back to top">
          {SCROLL_TOP_CHEVRONS_SVG}
        </button>
        <button class="eduoss-scroll-btn" type="button" data-scroll-btn aria-label="Scroll down" title="Scroll down">
          {SCROLL_DOWN_CHEVRON_SVG}
        </button>
      </div>
      <div class="drawer-foot" id="drawer-foot"></div>
    </div>
  </div>

  <div class="toast" id="toast"></div>

  <script>
    const BOOT = {boot_json};
    const DEFAULT_CATALOG = {{
      consoles: [
        {{key:'eduai',label:'EduAI'}},{{key:'superset',label:'Apache Superset'}},{{key:'helpdesk',label:'Frappe Helpdesk'}},
        {{key:'kanban',label:'EduOSS Kanban'}},{{key:'hub',label:'EduOSS Hub'}},{{key:'governance',label:'OpenMetadata'}},
        {{key:'cookbook',label:'EduOSS Cookbook'}},{{key:'dagster',label:'Dagster OSS'}},{{key:'tabularis',label:'Tabularis DBM'}},
        {{key:'vscodium',label:'VSCodium IDE'}},{{key:'mlflow',label:'MLflow'}},{{key:'minio',label:'MinIO Storage'}},{{key:'settings',label:'Platform Settings'}}
      ],
      console_levels: [
        {{value:'none',label:'None'}},{{value:'read',label:'View'}},{{value:'write_trigger',label:'Contrib'}},{{value:'admin',label:'Admin'}}
      ],
      duckdb_schemas: ['gold','semantic','snapshots','silver','quarantine'],
      bulk_export_levels: [
        {{value:'none',label:'None'}},{{value:'aggregate_l2',label:'Aggregate L2'}},{{value:'unit_record_l3',label:'Unit Record'}}
      ],
      workflows: [
        {{key:'statutory_trigger',label:'Statutory Trigger'}},{{key:'statutory_download',label:'Statutory Download'}},
        {{key:'statutory_approve',label:'Statutory Approve'}},{{key:'restatement_dual_approve',label:'Dual-Control Restatement'}},
        {{key:'quarantine_resolve',label:'Quarantine Resolve'}},{{key:'ml_promote',label:'ML Promote'}},
        {{key:'dbt_deploy',label:'dbt Deploy'}},{{key:'cookbook_publish',label:'Cookbook Publish'}}
      ],
      workspace_options: {{
        tabularis_tier: ['none','bi_ro','analyst_ro','admin_rw'],
        vscodium_profile: ['none','analyst_notebooks','engineer_full'],
        minio_policy: ['none','statutory_download','ml_rw','admin'],
        eduai_quota_tier: ['none','standard','analyst','unlimited']
      }},
      taxonomy: {{
        sensitivity_axis_label: 'Sensitivity',
        sensitivity_levels: [
          {{tag:'L1_Public',level:1,short_label:'L1'}},{{tag:'L2_Internal',level:2,short_label:'L2'}},
          {{tag:'L3_Confidential',level:3,short_label:'L3'}},{{tag:'L4_Restricted',level:4,short_label:'L4'}}
        ]
      }}
    }};

    const TAB_META = {{
      roles:  {{ h: 'Roles',           sec: 'Preview Role', pri: '+ New Role', search: 'Filter roles...' }},
      people: {{ h: 'People & Groups', sec: '',             pri: '+ Assign',   search: 'Filter people or groups...' }},
      audit:  {{ h: 'Audit & Review',  sec: 'Export',       pri: 'Reconcile',  search: 'Filter activity...' }}
    }};

    let STATE = {{
      tab: 'roles',
      query: '',
      peopleFilter: 'all',
      auditFilter: 'all',
      roles: BOOT.initial.roles || [],
      assignments: BOOT.initial.assignments || [],
      overrides: BOOT.initial.overrides || [],
      sync: BOOT.initial.sync || [],
      audit: BOOT.initial.audit || [],
      audit_valid: BOOT.initial.audit_valid !== false,
      catalog: BOOT.initial.catalog || DEFAULT_CATALOG
    }};

    function esc(s) {{
      return String(s ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
    }}
    function toast(msg) {{
      const el = document.getElementById('toast');
      el.textContent = msg;
      el.classList.add('show');
      clearTimeout(toast._t);
      toast._t = setTimeout(() => el.classList.remove('show'), 2600);
    }}
    function initials(id) {{
      const base = String(id || '?').split('@')[0];
      const parts = base.split(/[._-]+/).filter(Boolean);
      return ((parts[0]?.[0] || '') + (parts[1]?.[0] || parts[0]?.[1] || '')).toUpperCase() || '?';
    }}
    function tierPill(tier) {{
      const short = String(tier || 'L1_Public').split('_')[0];
      const cls = short === 'L4' ? 'edu-pill-warn' : short === 'L3' ? 'edu-pill-blue' : '';
      return `<span class="edu-pill ${{cls}}">${{esc(short)}}</span>`;
    }}
    function statusPill(st) {{
      const cls = st === 'active' || st === 'synced' ? 'edu-pill-ok' : st === 'paused' ? 'edu-pill-warn' : 'edu-pill-urg';
      const label = st.charAt(0).toUpperCase() + st.slice(1);
      return `<span class="edu-pill ${{cls}}">${{esc(label)}}</span>`;
    }}
    function auditCategory(action) {{
      const a = String(action || '').toLowerCase();
      if (a.startsWith('principal.')) return 'lifecycle';
      if (a.startsWith('role.') || a.startsWith('assignment.')) return 'roles';
      return 'system';
    }}
    function auditPill(action) {{
      const a = String(action || '').toLowerCase();
      if (a.includes('revoke')) return '<span class="edu-pill edu-pill-urg">Revoked</span>';
      if (a.includes('pause')) return '<span class="edu-pill edu-pill-warn">Paused</span>';
      if (a.includes('resume')) return '<span class="edu-pill edu-pill-ok">Resumed</span>';
      if (a.includes('role.')) return '<span class="edu-pill edu-pill-blue">Role</span>';
      if (a.includes('assignment.')) return '<span class="edu-pill edu-pill-ok">Grant</span>';
      return '<span class="edu-pill">Sync</span>';
    }}
    async function api(path, opts) {{
      const res = await fetch('/settings/api' + path, Object.assign({{headers:{{'Content-Type':'application/json'}}}}, opts || {{}}));
      const data = await res.json().catch(() => ({{}}));
      if (!res.ok) throw new Error(data.error || ('Request failed (' + res.status + ')'));
      return data;
    }}
    async function refreshState() {{
      const data = await api('/state');
      STATE.roles = data.roles || [];
      STATE.assignments = data.assignments || [];
      STATE.overrides = data.overrides || [];
      STATE.sync = data.sync || [];
      STATE.audit = data.audit || [];
      STATE.audit_valid = data.audit_valid !== false;
      if (data.catalog) STATE.catalog = data.catalog;
      const synced = STATE.sync.filter(s => s.status === 'synced').length;
      const syncEl = document.getElementById('rail-sync');
      if (syncEl) syncEl.innerHTML = `&#9679; ${{synced}}/${{STATE.sync.length || 6}} Synced`;
      render();
    }}
    function syncStage(stage) {{
      const scroller = stage?.querySelector('.edu-cards-scroll');
      if (!stage || !scroller) return;
      stage.setAttribute('data-scroll-top', scroller.scrollTop > 4 ? '1' : '0');
      stage.setAttribute('data-scroll-bottom', (scroller.scrollTop + scroller.clientHeight + 4) < scroller.scrollHeight ? '1' : '0');
    }}
    function syncAllStages() {{
      document.querySelectorAll('[data-scroll-stage]').forEach(syncStage);
    }}
    function buildPrincipals() {{
      const byP = new Map();
      STATE.assignments.forEach(a => {{
        const key = a.principal_type + ':' + a.principal_id;
        if (!byP.has(key)) byP.set(key, {{type: a.principal_type, id: a.principal_id, assignments: [], status: 'active', override: null}});
        byP.get(key).assignments.push(a);
      }});
      STATE.overrides.forEach(ov => {{
        const key = 'user:' + ov.principal_id;
        if (!byP.has(key)) byP.set(key, {{type: 'user', id: ov.principal_id, assignments: [], status: ov.status, override: ov}});
        byP.get(key).status = ov.status;
        byP.get(key).override = ov;
      }});
      return Array.from(byP.values());
    }}
    function renderHeaderAndChips() {{
      const m = TAB_META[STATE.tab];
      document.getElementById('ap-heading').textContent = m.h;
      const secBtn = document.getElementById('btn-sec-action');
      secBtn.textContent = m.sec;
      secBtn.style.display = m.sec ? '' : 'none';
      const priBtn = document.getElementById('btn-pri-action');
      priBtn.textContent = m.pri;
      priBtn.disabled = BOOT.gitops_locked && STATE.tab !== 'audit';
      document.getElementById('search-input').placeholder = m.search;

      const principals = buildPrincipals();
      document.getElementById('tab-roles').textContent = `Roles (${{STATE.roles.length}})`;
      document.getElementById('tab-people').textContent = `People & Groups (${{principals.length}})`;

      const chips = document.getElementById('filter-chips');
      if (STATE.tab === 'roles') {{
        chips.innerHTML = '';
      }} else if (STATE.tab === 'people') {{
        const pCnt = principals.filter(x => x.type === 'user').length;
        const gCnt = principals.filter(x => x.type === 'group').length;
        const rCnt = principals.filter(x => x.status !== 'active' || x.assignments.some(a => a.expires_at)).length;
        chips.innerHTML = `
          <button class="edu-chip ${{STATE.peopleFilter === 'all' ? 'active' : ''}}" data-pf="all">All (${{principals.length}})</button>
          <button class="edu-chip ${{STATE.peopleFilter === 'user' ? 'active' : ''}}" data-pf="user">People (${{pCnt}})</button>
          <button class="edu-chip ${{STATE.peopleFilter === 'group' ? 'active' : ''}}" data-pf="group">IdP Groups (${{gCnt}})</button>
          <span class="edu-bar-sep"></span>
          <button class="edu-chip ${{STATE.peopleFilter === 'review' ? 'active' : ''}}" data-pf="review">Review (${{rCnt}})</button>`;
        chips.querySelectorAll('[data-pf]').forEach(b => b.addEventListener('click', () => {{
          STATE.peopleFilter = b.getAttribute('data-pf');
          render();
        }}));
      }} else {{
        chips.innerHTML = `
          <button class="edu-chip ${{STATE.auditFilter === 'all' ? 'active' : ''}}" data-af="all">All</button>
          <button class="edu-chip ${{STATE.auditFilter === 'lifecycle' ? 'active' : ''}}" data-af="lifecycle">Pause / Revoke</button>
          <button class="edu-chip ${{STATE.auditFilter === 'roles' ? 'active' : ''}}" data-af="roles">Roles &amp; Grants</button>
          <button class="edu-chip ${{STATE.auditFilter === 'system' ? 'active' : ''}}" data-af="system">Sync &amp; Exports</button>`;
        chips.querySelectorAll('[data-af]').forEach(b => b.addEventListener('click', () => {{
          STATE.auditFilter = b.getAttribute('data-af');
          render();
        }}));
      }}
    }}

    function render() {{
      renderHeaderAndChips();
      const q = STATE.query.trim().toLowerCase();
      const box = document.getElementById('tab-content');

      if (STATE.tab === 'roles') {{
        const counts = {{}};
        STATE.assignments.forEach(a => {{ counts[a.role_id] = (counts[a.role_id] || 0) + 1; }});
        const items = STATE.roles.filter(r => !q || (r.display_name + ' ' + r.role_id + ' ' + r.description).toLowerCase().includes(q));
        if (!items.length) {{
          box.innerHTML = '<div class="list-card"><div class="empty-state">No roles match your filter.</div></div>';
        }} else {{
          box.innerHTML = '<div class="list-card">' + items.map(r => {{
            const dp = r.permissions.data_perimeter || {{}};
            const domLabel = (dp.data_domains || ['all']).join(', ');
            const n = counts[r.role_id] || 0;
            const badge = r.is_system ? '<span class="edu-pill edu-pill-blue">System</span>' : '';
            const ferpaNote = dp.allow_ferpa_student_records ? 'FERPA Student Records (RO)' : 'De-identified & Non-FERPA';
            return `<div class="list-row" data-role-id="${{esc(r.role_id)}}">
              <div class="row-main"><div class="row-text">
                <div class="row-title">${{esc(r.display_name)}} ${{badge}}</div>
                <div class="row-sub">${{esc(r.description || r.role_id)}} · ${{ferpaNote}} · Domains: ${{esc(domLabel)}} · RLS: ${{esc(dp.rls_scope || 'all')}}</div>
              </div></div>
              <div class="edu-row-meta">
                ${{tierPill(dp.sensitivity_ceiling)}}
                <span class="row-quiet">${{n}} ${{n === 1 ? 'grant' : 'grants'}}</span>
                <span class="row-chev">&rsaquo;</span>
              </div>
            </div>`;
          }}).join('') + '</div>';
          box.querySelectorAll('[data-role-id]').forEach(el => el.addEventListener('click', () => openRoleDrawer(el.getAttribute('data-role-id'))));
        }}
      }} else if (STATE.tab === 'people') {{
        const allP = buildPrincipals().filter(p => {{
          if (STATE.peopleFilter === 'user' && p.type !== 'user') return false;
          if (STATE.peopleFilter === 'group' && p.type !== 'group') return false;
          if (STATE.peopleFilter === 'review' && p.status === 'active' && !p.assignments.some(a => a.expires_at)) return false;
          if (!q) return true;
          const rolesStr = p.assignments.map(a => a.role_id).join(' ');
          return (p.id + ' ' + rolesStr).toLowerCase().includes(q);
        }});
        const users = allP.filter(x => x.type === 'user');
        const groups = allP.filter(x => x.type === 'group');
        const renderRow = p => {{
          const roleNames = p.assignments.map(a => STATE.roles.find(r => r.role_id === a.role_id)?.display_name || a.role_id).join(', ') || 'No roles';
          const exp = p.assignments.find(a => a.expires_at)?.expires_at;
          const expPill = exp ? `<span class="edu-pill edu-pill-warn">Exp ${{esc(exp.slice(0,10))}}</span>` : '';
          const av = p.type === 'group' ? '<span class="avatar avatar-group">G</span>' : `<span class="avatar">${{esc(initials(p.id))}}</span>`;
          const note = p.override?.reason ? (' · ' + p.override.reason) : '';
          return `<div class="list-row" data-ptype="${{esc(p.type)}}" data-pid="${{esc(p.id)}}">
            <div class="row-main">${{av}}<div class="row-text">
              <div class="row-title">${{p.type === 'group' ? `<code>${{esc(p.id)}}</code>` : esc(p.id)}} ${{expPill}}</div>
              <div class="row-sub">${{esc(roleNames + note)}}</div>
            </div></div>
            <div class="edu-row-meta">
              ${{statusPill(p.status)}}
              <span class="row-quiet">${{p.assignments.length}} ${{p.assignments.length === 1 ? 'role' : 'roles'}}</span>
              <span class="row-chev">&rsaquo;</span>
            </div>
          </div>`;
        }};
        if (!allP.length) {{
          box.innerHTML = '<div class="list-card"><div class="empty-state">No people or IdP groups match your filter.</div></div>';
        }} else {{
          let h = '<div class="list-card">';
          if (users.length) h += '<div class="list-section-lbl"><span class="kicker">People</span></div>' + users.map(renderRow).join('');
          if (groups.length) h += `<div class="list-section-lbl" style="${{users.length ? 'border-top:1px solid var(--border);' : ''}}"><span class="kicker">IdP Groups</span></div>` + groups.map(renderRow).join('');
          box.innerHTML = h + '</div>';
          box.querySelectorAll('[data-pid]').forEach(el => el.addEventListener('click', () => openPrincipalDrawer(el.getAttribute('data-ptype'), el.getAttribute('data-pid'))));
        }}
      }} else {{
        const synced = STATE.sync.filter(s => s.status === 'synced').length;
        const expiring = STATE.assignments.filter(a => a.expires_at).length;
        const statusCard = `<div class="list-card">
          <div class="list-section-lbl"><span class="kicker">Status</span></div>
          <div class="list-row" id="row-open-review">
            <div class="row-main"><div class="row-text">
              <div class="row-title">Access Review &amp; Audit Chain</div>
              <div class="row-sub">SHA-256 ${{STATE.audit_valid ? 'intact' : 'broken'}} · ${{expiring}} expiring · ${{STATE.overrides.length}} paused/revoked</div>
            </div></div>
            <div class="edu-row-meta">
              ${{STATE.audit_valid ? '<span class="edu-pill edu-pill-ok">Verified</span>' : '<span class="edu-pill edu-pill-urg">Broken</span>'}}
              <span class="row-quiet">${{STATE.audit.length}} events</span>
              <span class="row-chev">&rsaquo;</span>
            </div>
          </div>
          <div class="list-row" id="row-open-sync">
            <div class="row-main"><div class="row-text">
              <div class="row-title">Console Sync</div>
              <div class="row-sub">${{STATE.sync.map(s => s.target).join(', ') || 'Superset, Frappe, OpenMetadata, MinIO, PgBouncer, Tabularis'}}</div>
            </div></div>
            <div class="edu-row-meta">
              ${{synced === STATE.sync.length ? '<span class="edu-pill edu-pill-ok">In Sync</span>' : '<span class="edu-pill edu-pill-warn">Drift</span>'}}
              <span class="row-quiet">${{synced}} / ${{STATE.sync.length || 6}}</span>
              <span class="row-chev">&rsaquo;</span>
            </div>
          </div>
        </div>`;
        const filtered = STATE.audit.filter(a => {{
          if (STATE.auditFilter !== 'all' && auditCategory(a.action) !== STATE.auditFilter) return false;
          return !q || JSON.stringify(a).toLowerCase().includes(q);
        }});
        const feedRows = filtered.map(a => `<div class="audit-row">
          <span class="audit-ts">${{esc((a.timestamp_utc || '').replace('T', ' ').slice(5, 16))}} UTC</span>
          ${{auditPill(a.action)}}
          <div><strong>${{esc(a.target)}}</strong> <span style="color:var(--ink-subtle);">· ${{esc(a.action)}}</span></div>
          <span class="row-quiet">${{esc(a.actor)}}</span>
        </div>`).join('');
        box.innerHTML = statusCard + '<div class="list-card"><div class="list-section-lbl"><span class="kicker">Activity</span></div>' + (feedRows || '<div class="empty-state">No audit events recorded yet.</div>') + '</div>';
        document.getElementById('row-open-review')?.addEventListener('click', openReviewDrawer);
        document.getElementById('row-open-sync')?.addEventListener('click', openSyncDrawer);
      }}
      requestAnimationFrame(syncAllStages);
    }}

    function openDrawer(kicker, title, bodyHtml, footHtml) {{
      document.getElementById('drawer-kicker').textContent = kicker;
      document.getElementById('drawer-title').textContent = title;
      document.getElementById('drawer-body').innerHTML = bodyHtml;
      document.getElementById('drawer-foot').innerHTML = footHtml;
      const bd = document.getElementById('drawer-backdrop');
      bd.classList.add('open');
      bd.setAttribute('aria-hidden', 'false');
      const scroller = document.querySelector('#drawer-stage .edu-cards-scroll');
      if (scroller) scroller.scrollTop = 0;
      requestAnimationFrame(syncAllStages);
    }}
    function closeDrawer() {{
      const bd = document.getElementById('drawer-backdrop');
      bd.classList.remove('open');
      bd.setAttribute('aria-hidden', 'true');
    }}
    function wireSegGroups(root) {{
      root.querySelectorAll('.edu-seg').forEach(seg => {{
        seg.querySelectorAll('button').forEach(btn => {{
          btn.addEventListener('click', () => {{
            if (btn.disabled) return;
            seg.querySelectorAll('button').forEach(b => b.classList.remove('on'));
            btn.classList.add('on');
            seg.setAttribute('data-val', btn.getAttribute('data-val'));
          }});
        }});
      }});
    }}

    function openRoleDrawer(roleId) {{
      const existing = roleId ? STATE.roles.find(r => r.role_id === roleId) : null;
      const cat = STATE.catalog || DEFAULT_CATALOG;
      const sLevels = (cat.taxonomy?.sensitivity_levels) || DEFAULT_CATALOG.taxonomy.sensitivity_levels;
      const defaultSens = (sLevels[1] || sLevels[0]).tag;
      const r = existing || {{
        role_id: '', display_name: '', description: '', is_system: false,
        permissions: {{
          consoles: Object.fromEntries(cat.consoles.map(c => [c.key, 'none'])),
          data_perimeter: {{
            sensitivity_ceiling: defaultSens, allow_ferpa_student_records: false,
            data_domains: ['all'], rls_scope: 'all',
            allowed_duckdb_schemas: ['gold', 'semantic'],
            ferpa_small_cell_suppressed: true, identity_columns: 'surrogate_keys_only',
            allow_pii_working_keys: false, allow_bulk_export: 'none'
          }},
          workflows: {{cookbook_offices: [], helpdesk_queues: []}},
          workspaces: {{tabularis_tier: 'none', vscodium_profile: 'none', minio_policy: 'none', eduai_quota_tier: 'standard'}}
        }}
      }};
      const dp = r.permissions.data_perimeter;
      const wf = r.permissions.workflows;
      const ws = r.permissions.workspaces;
      const dis = BOOT.gitops_locked ? ' disabled' : '';

      const consoleLines = cat.consoles.map(c => {{
        const cur = r.permissions.consoles[c.key] || 'none';
        const btns = cat.console_levels.map(l => `<button type="button" data-val="${{l.value}}" class="${{cur === l.value ? 'on' : ''}}"${{dis}}>${{esc(l.label)}}</button>`).join('');
        return `<div class="cap-line"><span>${{esc(c.label)}}</span><span class="edu-seg" data-console="${{c.key}}" data-val="${{cur}}">${{btns}}</span></div>`;
      }}).join('');

      const sensBtns = sLevels.map(t => `<button type="button" data-val="${{esc(t.tag)}}" title="${{esc(t.tag)}}" class="${{dp.sensitivity_ceiling === t.tag ? 'on' : ''}}"${{dis}}>${{esc(t.short_label)}}</button>`).join('');
      const expBtns = cat.bulk_export_levels.map(l => `<button type="button" data-val="${{l.value}}" class="${{(dp.allow_bulk_export || 'none') === l.value ? 'on' : ''}}"${{dis}}>${{esc(l.label)}}</button>`).join('');
      const schemaChecks = cat.duckdb_schemas.map(sc => `<label><input type="checkbox" data-schema="${{sc}}"${{(dp.allowed_duckdb_schemas || []).includes(sc) ? ' checked' : ''}}${{dis}}/> ${{esc(sc)}}</label>`).join('');
      const wfChecks = cat.workflows.map(w => `<label><input type="checkbox" data-wf="${{w.key}}"${{wf[w.key] ? ' checked' : ''}}${{dis}}/> ${{esc(w.label)}}</label>`).join('');
      const wsOpts = cat.workspace_options;

      const body = `
        <div class="cap-group">
          <div class="cap-group-title"><span>Identity</span>${{r.is_system ? '<span class="edu-pill edu-pill-blue">System</span>' : ''}}</div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
            <div class="field-group"><label class="field-label">Role ID (slug)</label><input class="field-input" id="f-role-id" value="${{esc(r.role_id)}}"${{existing ? ' readonly' : ''}} placeholder="e.g. finance_analyst" /></div>
            <div class="field-group"><label class="field-label">Display Name</label><input class="field-input" id="f-display-name" value="${{esc(r.display_name)}}"${{dis}} placeholder="e.g. Finance Analyst" /></div>
          </div>
          <div class="field-group"><label class="field-label">Description</label><input class="field-input" id="f-description" value="${{esc(r.description)}}"${{dis}} /></div>
        </div>
        <div class="cap-group">
          <div class="cap-group-title"><span>1. Apps &amp; Consoles</span><span class="edu-pill">4-Step Grammar</span></div>
          ${{consoleLines}}
        </div>
        <div class="cap-group">
          <div class="cap-group-title"><span>2. Data &amp; Privacy Perimeter</span><span class="edu-pill">Read-Only for Analysts</span></div>
          <div class="cap-line"><span>${{esc(cat.taxonomy?.sensitivity_axis_label || 'Sensitivity')}} Ceiling</span><span class="edu-seg" id="f-tier-seg" data-val="${{esc(dp.sensitivity_ceiling)}}">${{sensBtns}}</span></div>
          <div class="cap-line"><span>Bulk Export</span><span class="edu-seg" id="f-export-seg" data-val="${{esc(dp.allow_bulk_export || 'none')}}">${{expBtns}}</span></div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
            <div class="field-group"><label class="field-label">Data Domains (slugs or all)</label><input class="field-input" id="f-domains" value="${{esc((dp.data_domains || ['all']).join(', '))}}"${{dis}} /></div>
            <div class="field-group"><label class="field-label">Row Scope (RLS)</label><input class="field-input" id="f-rls" value="${{esc(dp.rls_scope || 'all')}}"${{dis}} /></div>
          </div>
          <div class="field-group"><label class="field-label">Allowed DuckDB Layers</label><div class="check-grid">${{schemaChecks}}</div></div>
          <div class="field-group"><label class="field-label">Identity Columns</label>
            <select class="field-select" id="f-id-cols"${{dis}}>
              <option value="surrogate_keys_only"${{dp.identity_columns !== 'names_and_campus_id_ro' ? ' selected' : ''}}>Surrogate Keys Only (student_key)</option>
              <option value="names_and_campus_id_ro"${{dp.identity_columns === 'names_and_campus_id_ro' ? ' selected' : ''}}>Names &amp; Campus ID (Read-Only)</option>
            </select>
          </div>
          <label class="check-line"><input type="checkbox" id="f-ferpa-records"${{dp.allow_ferpa_student_records ? ' checked' : ''}}${{dis}} /> Allow protected FERPA student education records (read-only)</label>
          <label class="check-line"><input type="checkbox" id="f-ferpa"${{dp.ferpa_small_cell_suppressed ? ' checked' : ''}}${{dis}} /> Enforce FERPA n &lt; 10 small-cell suppression</label>
        </div>
        <div class="cap-group">
          <div class="cap-group-title"><span>3. Workflow Gates &amp; Office Desks</span></div>
          <div class="check-grid">${{wfChecks}}</div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
            <div class="field-group"><label class="field-label">Cookbook Desks (owner_office)</label><input class="field-input" id="f-offices" value="${{esc((wf.cookbook_offices || []).join(', '))}}"${{dis}} /></div>
            <div class="field-group"><label class="field-label">Helpdesk Queues</label><input class="field-input" id="f-queues" value="${{esc((wf.helpdesk_queues || []).join(', '))}}"${{dis}} /></div>
          </div>
        </div>
        <div class="cap-group">
          <div class="cap-group-title"><span>4. Workspace Profiles</span></div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
            <div class="field-group"><label class="field-label">Tabularis DBM</label><select class="field-select" id="f-tab"${{dis}}>${{wsOpts.tabularis_tier.map(v => `<option value="${{v}}"${{ws.tabularis_tier === v ? ' selected' : ''}}>${{v}}</option>`).join('')}}</select></div>
            <div class="field-group"><label class="field-label">VSCodium IDE</label><select class="field-select" id="f-vsc"${{dis}}>${{wsOpts.vscodium_profile.map(v => `<option value="${{v}}"${{ws.vscodium_profile === v ? ' selected' : ''}}>${{v}}</option>`).join('')}}</select></div>
            <div class="field-group"><label class="field-label">MinIO IAM</label><select class="field-select" id="f-minio"${{dis}}>${{wsOpts.minio_policy.map(v => `<option value="${{v}}"${{ws.minio_policy === v ? ' selected' : ''}}>${{v}}</option>`).join('')}}</select></div>
            <div class="field-group"><label class="field-label">EduAI Quota</label><select class="field-select" id="f-quota"${{dis}}>${{wsOpts.eduai_quota_tier.map(v => `<option value="${{v}}"${{ws.eduai_quota_tier === v ? ' selected' : ''}}>${{v}}</option>`).join('')}}</select></div>
          </div>
        </div>`;

      const foot = `
        <div>${{existing && !existing.is_system && !BOOT.gitops_locked ? '<button class="edu-btn edu-btn-danger" type="button" id="btn-del-role">Delete</button>' : '<span class="row-quiet">Translates to all connected consoles</span>'}}</div>
        <div style="display:flex;gap:8px;">
          <button class="edu-btn edu-btn-quiet" type="button" id="btn-cancel-role">Cancel</button>
          ${{!BOOT.gitops_locked ? '<button class="edu-btn edu-btn-primary edu-btn-locked" type="button" id="btn-save-role">Save Role</button>' : ''}}
        </div>`;

      openDrawer('Role · 4 Capability Groups', existing ? existing.display_name : 'New Role', body, foot);
      wireSegGroups(document.getElementById('drawer-body'));
      document.getElementById('btn-cancel-role')?.addEventListener('click', closeDrawer);
      document.getElementById('btn-del-role')?.addEventListener('click', async () => {{
        try {{
          await api('/roles/' + encodeURIComponent(existing.role_id), {{method:'DELETE'}});
          toast('Role deleted'); closeDrawer(); await refreshState();
        }} catch (err) {{ toast(err.message); }}
      }});
      document.getElementById('btn-save-role')?.addEventListener('click', async () => {{
        const consoles = {{}};
        document.querySelectorAll('[data-console]').forEach(seg => {{ consoles[seg.getAttribute('data-console')] = seg.getAttribute('data-val'); }});
        const schemas = Array.from(document.querySelectorAll('[data-schema]:checked')).map(cb => cb.getAttribute('data-schema'));
        const workflows = {{
          cookbook_offices: document.getElementById('f-offices').value.split(',').map(s => s.trim()).filter(Boolean),
          helpdesk_queues: document.getElementById('f-queues').value.split(',').map(s => s.trim()).filter(Boolean)
        }};
        document.querySelectorAll('[data-wf]').forEach(cb => {{ workflows[cb.getAttribute('data-wf')] = cb.checked; }});
        const payload = {{
          role_id: document.getElementById('f-role-id').value.trim(),
          display_name: document.getElementById('f-display-name').value.trim(),
          description: document.getElementById('f-description').value.trim(),
          is_system: !!r.is_system,
          permissions: {{
            consoles,
            data_perimeter: {{
              sensitivity_ceiling: document.getElementById('f-tier-seg').getAttribute('data-val'),
              allow_ferpa_student_records: document.getElementById('f-ferpa-records').checked,
              data_domains: document.getElementById('f-domains').value.split(',').map(s => s.trim()).filter(Boolean),
              rls_scope: document.getElementById('f-rls').value.trim() || 'all',
              allowed_duckdb_schemas: schemas.length ? schemas : ['gold', 'semantic'],
              ferpa_small_cell_suppressed: document.getElementById('f-ferpa').checked,
              identity_columns: document.getElementById('f-id-cols').value,
              allow_pii_working_keys: document.getElementById('f-id-cols').value === 'names_and_campus_id_ro',
              allow_bulk_export: document.getElementById('f-export-seg').getAttribute('data-val')
            }},
            workflows,
            workspaces: {{
              tabularis_tier: document.getElementById('f-tab').value,
              vscodium_profile: document.getElementById('f-vsc').value,
              minio_policy: document.getElementById('f-minio').value,
              eduai_quota_tier: document.getElementById('f-quota').value
            }}
          }}
        }};
        try {{
          await api('/roles', {{method:'POST', body: JSON.stringify(payload)}});
          toast('Role saved'); closeDrawer(); await refreshState();
        }} catch (err) {{ toast(err.message); }}
      }});
    }}

    function openPrincipalDrawer(ptype, pid) {{
      const isNew = !pid;
      let curType = ptype || 'user';
      const existingAsgns = pid ? STATE.assignments.filter(a => a.principal_type === curType && a.principal_id === pid) : [];
      const existingRoleIds = new Set(existingAsgns.map(a => a.role_id));
      const ov = curType === 'user' && pid ? STATE.overrides.find(o => o.principal_id === pid) : null;
      const firstScope = existingAsgns.find(a => a.scope_override)?.scope_override || '';
      const firstExp = (existingAsgns.find(a => a.expires_at)?.expires_at || '').slice(0, 10);
      const dis = BOOT.gitops_locked ? ' disabled' : '';

      const roleChecks = STATE.roles.map(r => `
        <label class="role-check">
          <span><input type="checkbox" data-assign-role="${{esc(r.role_id)}}"${{existingRoleIds.has(r.role_id) ? ' checked' : ''}}${{dis}} /> ${{esc(r.display_name)}}</span>
          ${{tierPill(r.permissions.data_perimeter.sensitivity_ceiling)}}
        </label>`).join('');

      const lifecycleHtml = !isNew && curType === 'user' && !BOOT.gitops_locked ? `
        <div class="lifecycle-box warn">
          <div class="cap-group-title"><span>Instant Pause / Resume</span><span class="edu-pill edu-pill-warn">Preserves Roles</span></div>
          <div class="row-sub" style="white-space:normal;">Blocks /internal/authz immediately while keeping role grants intact for one-click Resume or timed auto-resume.</div>
          <div style="display:grid;grid-template-columns:1fr 140px;gap:8px;">
            <input class="field-input" id="ov-pause-reason" value="${{esc(ov?.status === 'paused' ? ov.reason : '')}}" placeholder="Reason (required)" />
            <input class="field-input" id="ov-pause-until" type="date" value="${{esc((ov?.paused_until || '').slice(0, 10))}}" title="Optional auto-resume date" />
          </div>
          <div style="display:flex;gap:8px;">
            <button class="edu-btn edu-btn-warn edu-btn-sm edu-btn-locked" type="button" id="btn-pause">Pause Access</button>
            ${{ov ? '<button class="edu-btn edu-btn-quiet edu-btn-sm edu-btn-locked" type="button" id="btn-resume">Resume Access</button>' : ''}}
          </div>
        </div>
        <div class="lifecycle-box danger">
          <div class="cap-group-title"><span style="color:var(--err-fg);">Global Revoke (Overrides IdP Groups)</span><span class="edu-pill edu-pill-urg">Immediate</span></div>
          <div class="row-sub" style="white-space:normal;">Overrides both direct grants and campus OIDC group memberships; protects the last active Admin.</div>
          <div style="display:flex;gap:8px;">
            <input class="field-input" id="ov-revoke-reason" value="${{esc(ov?.status === 'revoked' ? ov.reason : '')}}" placeholder="Revocation reason (mandatory)" />
            <button class="edu-btn edu-btn-danger edu-btn-sm edu-btn-locked" type="button" id="btn-revoke">Revoke Now</button>
          </div>
        </div>` : '';

      const body = `
        <div class="cap-line">
          <span class="field-label">Principal Type</span>
          <span class="edu-seg" id="p-type-seg" data-val="${{curType}}">
            <button type="button" data-val="user" class="${{curType === 'user' ? 'on' : ''}}"${{!isNew ? ' disabled' : ''}}>Person</button>
            <button type="button" data-val="group" class="${{curType === 'group' ? 'on' : ''}}"${{!isNew ? ' disabled' : ''}}>IdP Group</button>
          </span>
        </div>
        <div class="field-group">
          <label class="field-label" id="p-id-lbl">${{curType === 'group' ? 'OIDC Group Name' : 'Verified Campus Email'}}</label>
          <input class="field-input" id="p-id" value="${{esc(pid || '')}}"${{!isNew ? ' readonly' : ''}} placeholder="analyst@university.edu or eduoss-finance" />
        </div>
        <div class="cap-group">
          <div class="cap-group-title"><span>Assigned Roles (Many-to-Many)</span><span class="edu-pill">${{curType === 'group' ? 'OIDC Group' : 'Direct'}}</span></div>
          <div style="display:flex;flex-direction:column;gap:6px;">${{roleChecks}}</div>
        </div>
        <div class="cap-group">
          <div class="cap-group-title"><span>Optional Scope Override &amp; Expiration</span></div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
            <div class="field-group"><label class="field-label">Row-Level Scope</label><input class="field-input" id="p-scope" value="${{esc(firstScope)}}"${{dis}} placeholder="e.g. college:ENG" /></div>
            <div class="field-group"><label class="field-label">Expires On</label><input class="field-input" id="p-exp" type="date" value="${{esc(firstExp)}}"${{dis}} /></div>
          </div>
        </div>
        ${{lifecycleHtml}}`;

      const foot = `
        <span class="row-quiet">PDP enforces changes in &lt; 1 ms</span>
        <div style="display:flex;gap:8px;">
          <button class="edu-btn edu-btn-quiet" type="button" id="p-cancel">Cancel</button>
          ${{!BOOT.gitops_locked ? '<button class="edu-btn edu-btn-primary edu-btn-locked" type="button" id="p-save">Save Access</button>' : ''}}
        </div>`;

      openDrawer('Access & Lifecycle', isNew ? 'Assign Person or Group' : pid, body, foot);
      wireSegGroups(document.getElementById('drawer-body'));
      document.querySelectorAll('#p-type-seg button').forEach(b => b.addEventListener('click', () => {{
        const lbl = document.getElementById('p-id-lbl');
        if (lbl) lbl.textContent = b.getAttribute('data-val') === 'group' ? 'OIDC Group Name' : 'Verified Campus Email';
      }}));
      document.getElementById('p-cancel')?.addEventListener('click', closeDrawer);
      document.getElementById('p-save')?.addEventListener('click', async () => {{
        const targetType = document.getElementById('p-type-seg').getAttribute('data-val');
        const targetId = document.getElementById('p-id').value.trim().toLowerCase();
        if (!targetId) {{ toast('Principal email or group name is required'); return; }}
        const scope = document.getElementById('p-scope').value.trim();
        const expDate = document.getElementById('p-exp').value.trim();
        const expIso = expDate ? (expDate + 'T23:59:59Z') : '';
        const selected = new Set(Array.from(document.querySelectorAll('[data-assign-role]:checked')).map(cb => cb.getAttribute('data-assign-role')));
        try {{
          for (const rid of selected) {{
            await api('/assignments', {{method:'POST', body: JSON.stringify({{
              principal_type: targetType, principal_id: targetId, role_id: rid,
              scope_override: scope, expires_at: expIso, reason: 'Updated via /settings/'
            }})}});
          }}
          for (const oldRid of existingRoleIds) {{
            if (!selected.has(oldRid)) {{
              await api('/assignments?principal_type=' + encodeURIComponent(targetType) + '&principal_id=' + encodeURIComponent(targetId) + '&role_id=' + encodeURIComponent(oldRid), {{method:'DELETE'}});
            }}
          }}
          toast('Access saved'); closeDrawer(); await refreshState();
        }} catch (err) {{ toast(err.message); }}
      }});
      document.getElementById('btn-pause')?.addEventListener('click', async () => {{
        const untilDate = document.getElementById('ov-pause-until').value.trim();
        try {{
          await api('/overrides', {{method:'POST', body: JSON.stringify({{
            principal_id: pid, status: 'paused',
            reason: document.getElementById('ov-pause-reason').value.trim(),
            paused_until: untilDate ? (untilDate + 'T00:00:00Z') : ''
          }})}});
          toast('Principal paused'); closeDrawer(); await refreshState();
        }} catch (err) {{ toast(err.message); }}
      }});
      document.getElementById('btn-revoke')?.addEventListener('click', async () => {{
        try {{
          await api('/overrides', {{method:'POST', body: JSON.stringify({{
            principal_id: pid, status: 'revoked',
            reason: document.getElementById('ov-revoke-reason').value.trim()
          }})}});
          toast('Principal revoked'); closeDrawer(); await refreshState();
        }} catch (err) {{ toast(err.message); }}
      }});
      document.getElementById('btn-resume')?.addEventListener('click', async () => {{
        try {{
          await api('/overrides/' + encodeURIComponent(pid), {{method:'DELETE'}});
          toast('Principal resumed'); closeDrawer(); await refreshState();
        }} catch (err) {{ toast(err.message); }}
      }});
    }}

    function openSyncDrawer() {{
      const lines = STATE.sync.map(s => `<div class="cap-line"><span>${{esc(s.target.toUpperCase())}}</span>${{statusPill(s.status || 'synced')}}</div>`).join('');
      openDrawer('Downstream Reconciler', 'Console Sync & Drift Check', `
        <div class="cap-group">
          <div class="cap-group-title"><span>Connected Consoles (${{STATE.sync.length}})</span><span class="edu-pill edu-pill-ok">Active</span></div>
          ${{lines}}
        </div>`,
        `<span class="row-quiet">Translates canonical roles per service</span><button class="edu-btn edu-btn-primary edu-btn-locked" type="button" id="btn-sync-now">Reconcile</button>`);
      document.getElementById('btn-sync-now')?.addEventListener('click', async () => {{
        try {{
          await api('/reconcile', {{method:'POST', body: JSON.stringify({{}})}});
          toast('Downstream profiles reconciled'); closeDrawer(); await refreshState();
        }} catch (err) {{ toast(err.message); }}
      }});
    }}

    function openReviewDrawer() {{
      const expiring = STATE.assignments.filter(a => a.expires_at);
      const elevated = STATE.assignments.filter(a => {{
        const role = STATE.roles.find(r => r.role_id === a.role_id);
        const tier = role?.permissions?.data_perimeter?.sensitivity_ceiling || '';
        return a.role_id === 'admin' || tier.startsWith('L3') || tier.startsWith('L4');
      }});
      const reviewItems = [
        ...expiring.map(a => `<div class="cap-line"><span><strong>${{esc(a.principal_id)}}</strong> · ${{esc(a.role_id)}}</span><span class="edu-pill edu-pill-warn">Exp ${{esc(a.expires_at.slice(0,10))}}</span></div>`),
        ...STATE.overrides.map(o => `<div class="cap-line"><span><strong>${{esc(o.principal_id)}}</strong> · ${{esc(o.reason)}}</span>${{statusPill(o.status)}}</div>`)
      ].join('') || '<div class="row-sub">No expiring or suspended principals require review.</div>';
      const elevRows = elevated.map(a => `<div class="cap-line"><span>${{esc(a.principal_type === 'group' ? ('group:' + a.principal_id) : a.principal_id)}}</span><span class="edu-pill edu-pill-blue">${{esc(a.role_id)}}</span></div>`).join('');
      openDrawer('Quarterly Recertification', 'Access Review Queue', `
        <div class="cap-group">
          <div class="cap-group-title"><span>Audit Chain Integrity</span>${{STATE.audit_valid ? '<span class="edu-pill edu-pill-ok">SHA-256 Verified</span>' : '<span class="edu-pill edu-pill-urg">Broken</span>'}}</div>
          <div class="cap-line"><span>Chained RBAC events (rbac_audit.jsonl)</span><span class="row-quiet">${{STATE.audit.length}} events</span></div>
        </div>
        <div class="cap-group"><div class="cap-group-title"><span>Items Requiring Review</span></div>${{reviewItems}}</div>
        <div class="cap-group"><div class="cap-group-title"><span>Elevated Holders (L3/L4 &amp; Admin)</span><span class="row-quiet">${{elevated.length}}</span></div>${{elevRows || '<div class="row-sub">None</div>'}}</div>`,
        `<span class="row-quiet">Feeds quarterly compliance review</span><button class="edu-btn edu-btn-primary edu-btn-locked" type="button" id="btn-review-csv">Export CSV</button>`);
      document.getElementById('btn-review-csv')?.addEventListener('click', () => {{
        const rows = [['principal_type','principal_id','role_id','scope_override','status','expires_at']];
        STATE.assignments.forEach(a => rows.push([a.principal_type, a.principal_id, a.role_id, a.scope_override, a.status, a.expires_at]));
        const csv = rows.map(r => r.map(v => '"' + String(v ?? '').replace(/"/g, '""') + '"').join(',')).join('\\n');
        const a = document.createElement('a');
        a.href = URL.createObjectURL(new Blob([csv], {{type:'text/csv'}}));
        a.download = 'eduoss_access_review.csv';
        a.click();
        toast('Exported access review CSV');
      }});
    }}

    function openPreviewDrawer() {{
      const opts = STATE.roles.map(r => `<option value="${{esc(r.role_id)}}">${{esc(r.display_name)}}</option>`).join('');
      openDrawer('Live Access Preview', 'Preview Role', `
        <div class="field-group"><label class="field-label">Simulate Effective Access As</label><select class="field-select" id="prev-role">${{opts}}</select></div>
        <div id="prev-out" class="cap-group"></div>`,
        `<span class="row-quiet">Evaluated against authz-pdp rules</span><button class="edu-btn edu-btn-primary" type="button" id="prev-done">Done</button>`);
      document.getElementById('prev-done')?.addEventListener('click', closeDrawer);
      const cat = STATE.catalog || DEFAULT_CATALOG;
      const update = () => {{
        const r = STATE.roles.find(x => x.role_id === document.getElementById('prev-role').value);
        if (!r) return;
        const dp = r.permissions.data_perimeter;
        const allowed = cat.consoles.filter(c => r.permissions.consoles[c.key] !== 'none');
        const lines = allowed.map(c => `<div class="cap-line"><span>${{esc(c.label)}}</span><span class="edu-pill edu-pill-ok">${{esc(r.permissions.consoles[c.key])}}</span></div>`).join('');
        document.getElementById('prev-out').innerHTML = `
          <div class="cap-group-title"><span>${{esc(r.display_name)}}</span>${{tierPill(dp.sensitivity_ceiling)}}</div>
          <div class="cap-line"><span>FERPA Student Records</span><span class="edu-pill">${{dp.allow_ferpa_student_records ? 'Allowed (RO)' : 'Blocked'}}</span></div>
          <div class="cap-line"><span>Small-Cell (&lt;10)</span><span class="edu-pill">${{dp.ferpa_small_cell_suppressed ? 'Enforced' : 'Exempt'}}</span></div>
          <div class="cap-line"><span>Domains &amp; RLS</span><span class="row-quiet">${{esc((dp.data_domains || ['all']).join(', '))}} · ${{esc(dp.rls_scope)}}</span></div>
          <div class="cap-line"><span>DuckDB Layers</span><span class="row-quiet">${{esc((dp.allowed_duckdb_schemas || []).join(', '))}}</span></div>
          ${{lines || '<div class="row-sub">No consoles granted</div>'}}`;
      }};
      document.getElementById('prev-role')?.addEventListener('change', update);
      update();
    }}

    document.querySelectorAll('.edu-sub-tab').forEach(btn => btn.addEventListener('click', () => {{
      document.querySelectorAll('.edu-sub-tab').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      STATE.tab = btn.getAttribute('data-tab');
      STATE.query = '';
      document.getElementById('search-input').value = '';
      render();
    }}));
    document.getElementById('search-input')?.addEventListener('input', e => {{ STATE.query = e.target.value; render(); }});
    document.getElementById('btn-sec-action')?.addEventListener('click', async () => {{
      if (STATE.tab === 'roles') openPreviewDrawer();
      else if (STATE.tab === 'audit') {{
        try {{
          const data = await api('/export');
          const a = document.createElement('a');
          a.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {{type:'application/json'}}));
          a.download = 'eduoss.rbac.provision.json';
          a.click();
          toast('Exported GitOps RBAC fragment');
        }} catch (err) {{ toast(err.message); }}
      }}
    }});
    document.getElementById('btn-pri-action')?.addEventListener('click', async () => {{
      if (STATE.tab === 'roles') openRoleDrawer(null);
      else if (STATE.tab === 'people') openPrincipalDrawer('user', '');
      else {{
        try {{
          await api('/reconcile', {{method:'POST', body: JSON.stringify({{}})}});
          toast('Downstream profiles reconciled'); await refreshState();
        }} catch (err) {{ toast(err.message); }}
      }}
    }});
    document.querySelectorAll('[data-scroll-stage]').forEach(stage => {{
      const scroller = stage.querySelector('.edu-cards-scroll');
      scroller?.addEventListener('scroll', () => syncStage(stage));
      stage.querySelector('[data-scroll-top-btn]')?.addEventListener('click', () => scroller?.scrollTo({{top: 0, behavior: 'smooth'}}));
      stage.querySelector('[data-scroll-btn]')?.addEventListener('click', () => scroller?.scrollBy({{top: 220, behavior: 'smooth'}}));
    }});
    document.getElementById('drawer-close')?.addEventListener('click', closeDrawer);
    document.getElementById('drawer-backdrop')?.addEventListener('click', e => {{ if (e.target.id === 'drawer-backdrop') closeDrawer(); }});
    document.addEventListener('keydown', e => {{
      if (e.key === 'Escape') {{
        if (document.getElementById('drawer-backdrop').classList.contains('open')) closeDrawer();
        else window.location.href = BOOT.portal_href || '/';
      }}
    }});

    render();
  </script>
</body>
</html>"""

