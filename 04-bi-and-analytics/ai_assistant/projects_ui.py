"""Thin, replaceable `/projects/` Epics, Roadmaps & Interactive Gantt workspace renderer (#301).

Built strictly on the locked-in EduOSS Settings shell (`242px` left rail, fixed top-right `x` close
trigger back to Portal, `.va-header`, `.edu-sub-tabs`, `.list-card`, and `scripts/brand_tokens.py`),
with Plane-inspired grouped navigation (`Roadmap`, `SOP Cycles`, `Work Report`, `Effort Scales`),
date-aligned Term-Card Timeline with in-place ticket/SOP drill-down, and a 440px slide-over inspector.
"""

from __future__ import annotations

import html
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.brand_tokens import (
    BRAND_PALETTE,
    FONT_MONO,
    FONT_SANS,
    KANBAN_STATUS_PILLS,
    SCROLL_DOWN_CHEVRON_SVG,
    SCROLL_TOP_CHEVRONS_SVG,
    render_edit_lock_client_js,
    render_scroll_stage_css,
    render_ui_primitives_css,
)

_ICON_ROADMAP = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" '
    'stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h10"/><path d="M7 12h12"/><path d="M5 18h8"/></svg>'
)
_ICON_SOPS = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" '
    'stroke-linecap="round" stroke-linejoin="round"><path d="M9 11l3 3L22 4"/>'
    '<path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>'
)
_ICON_REPORT = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" '
    'stroke-linecap="round" stroke-linejoin="round"><path d="M18 20V10"/><path d="M12 20V4"/><path d="M6 20v-6"/></svg>'
)
_ICON_SCALES = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" '
    'stroke-linecap="round" stroke-linejoin="round"><line x1="4" y1="21" x2="4" y2="14"/>'
    '<line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/>'
    '<line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/>'
    '<line x1="20" y1="12" x2="20" y2="3"/><line x1="1" y1="14" x2="7" y2="14"/>'
    '<line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/></svg>'
)


def render_projects_html(
    *,
    principal_email: str,
    role: str,
    access_level: str,
    portal_href: str = "/",
    initial_state: dict[str, Any] | None = None,
) -> str:
    """Render the Settings-aligned `/projects/` workspace consuming `/projects-api/*`."""
    p = BRAND_PALETTE
    p_med = KANBAN_STATUS_PILLS["medium"]
    p_low = KANBAN_STATUS_PILLS["low"]
    p_high = KANBAN_STATUS_PILLS["high"]
    p_urg = KANBAN_STATUS_PILLS["urgent"]
    primitives_css = render_ui_primitives_css()
    scroll_stage_css = render_scroll_stage_css()
    edit_lock_js = render_edit_lock_client_js()
    state = initial_state or {}
    state_json = json.dumps(state, default=str).replace("</", "<\\/")
    can_write = bool(state.get("can_write"))
    gitops_locked = bool(state.get("gitops_locked"))
    raw_epics = state.get("epics")
    epics_list: list[Any] = raw_epics if isinstance(raw_epics, list) else []
    active_n = sum(1 for e in epics_list if isinstance(e, dict) and e.get("status") == "active")
    total_n = len(epics_list)
    frappe_connected = bool(state.get("frappe_connected"))

    custody_label = "GitOps Locked" if gitops_locked else ("UI Managed" if can_write else "View Only")
    custody_cls = "edu-pill edu-pill-warn" if gitops_locked else "edu-pill"
    frappe_html = (
        '<span style="color:var(--ok-fg);font-weight:500;">&#9679; Synced</span>'
        if frappe_connected
        else '<span style="color:var(--ink-subtle);font-weight:500;">&#9675; Local</span>'
    )
    gitops_banner = (
        '<div class="notice-banner" role="status">GitOps Lock active (<code>gitops_locked</code>) — UI edits are read-only.</div>'
        if gitops_locked
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Projects · EduOSS</title>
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
      --ok-bd: {p_low.border};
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
    .rail-item:hover {{ background: var(--surface-soft); color: var(--ink); }}
    .rail-item.active {{ background: var(--brand-tint); border-color: var(--brand-tint-border); color: var(--brand); }}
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
      padding: 20px 68px 14px 36px; overflow: hidden;
    }}
    .va-inner {{
      width: 100%; max-width: 1120px; margin: 0 auto;
      display: flex; flex-direction: column; height: 100%; min-height: 0;
    }}
    .va-header {{
      display: flex; align-items: flex-end; justify-content: space-between; gap: 16px;
      margin-bottom: 10px; min-height: 44px; flex-shrink: 0;
    }}
    .va-header h1 {{ margin: 3px 0 0; font-size: 1.32rem; font-weight: 600; letter-spacing: -0.02em; }}
    .va-header-actions {{ display: flex; align-items: center; gap: 8px; flex-shrink: 0; }}
    .notice-banner {{
      padding: 9px 12px; border-radius: 8px; border: 1px solid var(--warn-bd);
      background: var(--warn-bg); color: var(--warn-fg); font-size: 0.78rem;
      margin-bottom: 12px; flex-shrink: 0;
    }}
    .subbar-row {{
      display: flex; align-items: center; justify-content: space-between; gap: 12px;
      margin-bottom: 12px; flex-shrink: 0; flex-wrap: wrap;
    }}
    .subbar-row .edu-sub-tabs {{ margin-bottom: 0; }}

    /* Settings-style Term Cards with Pixel-Exact Date-Aligned Timeline */
    .list-card {{
      background: var(--surface); border: 1px solid var(--border);
      border-radius: 12px; overflow: hidden; margin-bottom: 10px;
    }}
    .term-card-head {{
      display: grid; grid-template-columns: 312px minmax(0, 1fr);
      background: var(--surface-soft); border-bottom: 1px solid var(--border);
      height: 42px; align-items: stretch;
    }}
    .term-head-l {{
      padding: 0 14px; display: flex; align-items: center; justify-content: space-between;
    }}
    .term-head-r {{
      position: relative; border-left: 1px solid var(--border); overflow: hidden;
    }}
    .tl-tick-lbl {{
      position: absolute; top: 4px; bottom: auto; height: 16px;
      display: flex; align-items: center; padding-left: 6px;
      border-left: 1px solid var(--border-soft);
      font-family: var(--font-mono); font-size: 0.62rem; font-weight: 600; color: var(--ink-subtle);
      white-space: nowrap; pointer-events: none;
    }}
    .tl-ms-idx {{
      position: absolute; top: 22px; transform: translateX(-50%);
      min-width: 18px; height: 18px; padding: 0 6px; border-radius: 999px;
      background: linear-gradient(180deg, rgba(255, 255, 255, 0.96) 0%, rgba(243, 244, 246, 0.92) 100%);
      backdrop-filter: blur(6px); -webkit-backdrop-filter: blur(6px);
      border: 1px solid rgba(15, 23, 42, 0.14);
      box-shadow: 0 1px 3px rgba(15, 23, 42, 0.06), inset 0 1px 0 rgba(255, 255, 255, 0.9);
      color: var(--ink);
      font-family: var(--font-mono); font-size: 0.58rem; font-weight: 600;
      display: inline-flex; align-items: center; justify-content: center;
      z-index: 6; cursor: pointer; white-space: nowrap;
      transition: transform 180ms cubic-bezier(0.22, 1, 0.36, 1), background 160ms ease, border-color 160ms ease, box-shadow 160ms ease, color 160ms ease;
    }}
    .tl-ms-idx.merged {{
      padding: 0 8px;
      background: linear-gradient(180deg, rgba(239, 246, 255, 0.95) 0%, rgba(219, 234, 254, 0.88) 100%);
      border-color: var(--brand-tint-border);
      color: var(--brand);
    }}
    .tl-ms-idx:hover, .tl-ms-idx.hl {{
      background: var(--brand); border-color: var(--brand); color: #fff;
      transform: translateX(-50%) scale(1.08);
      box-shadow: 0 3px 10px rgba(37, 99, 235, 0.24);
      z-index: 9;
    }}
    .ms-popover {{
      position: fixed; z-index: 70; min-width: 240px; max-width: 340px;
      background: rgba(255, 255, 255, 0.96); backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px);
      border: 1px solid var(--border-strong); border-radius: 12px;
      box-shadow: 0 10px 28px rgba(15, 23, 42, 0.12);
      padding: 8px 10px; pointer-events: none;
      opacity: 0; transform: translate(-50%, 4px);
      transition: opacity 130ms ease, transform 130ms cubic-bezier(0.22, 1, 0.36, 1);
    }}
    .ms-popover.show {{ opacity: 1; transform: translate(-50%, 0); }}
    .ms-pop-row {{
      display: flex; align-items: center; gap: 8px; padding: 4px 2px;
      font-size: 0.74rem; color: var(--ink);
    }}
    .ms-pop-row + .ms-pop-row {{ border-top: 1px solid var(--border-soft); }}
    .ms-pop-name {{ flex: 1; min-width: 0; font-weight: 500; line-height: 1.3; }}
    .ms-pop-date {{ flex-shrink: 0; font-family: var(--font-mono); font-size: 0.64rem; color: var(--ink-subtle); }}
    .term-body {{ position: relative; }}
    .term-row {{
      display: grid; grid-template-columns: 312px minmax(0, 1fr);
      border-bottom: 1px solid var(--border-soft); min-height: 48px;
      transition: background 0.12s ease;
    }}
    .term-row:last-child {{ border-bottom: 0; }}
    .term-row:hover {{ background: #fafbfd; }}
    .term-row-l {{
      padding: 7px 12px 7px 10px; display: flex; align-items: center; gap: 7px;
      cursor: pointer; min-width: 0;
    }}
    .row-exp-btn {{
      width: 22px; height: 22px; border: 0; border-radius: 6px; background: transparent;
      color: var(--ink-subtle); cursor: pointer; flex-shrink: 0;
      display: inline-flex; align-items: center; justify-content: center; font-size: 0.72rem;
    }}
    .row-exp-btn:hover {{ background: rgba(15, 23, 42, 0.06); color: var(--ink); }}
    .row-text {{ min-width: 0; flex: 1; display: flex; flex-direction: column; gap: 1px; }}
    .row-title {{
      font-size: 0.81rem; font-weight: 600; color: var(--ink);
      display: flex; align-items: center; gap: 7px; min-width: 0;
    }}
    .row-title-txt {{
      flex: 1; min-width: 0; overflow: hidden; white-space: nowrap;
      -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 18px), transparent 100%);
      mask-image: linear-gradient(to right, #000 calc(100% - 18px), transparent 100%);
    }}
    .row-meta {{
      font-size: 0.7rem; color: var(--ink-subtle);
      display: flex; align-items: center; gap: 6px; flex-wrap: nowrap;
      white-space: nowrap; overflow: hidden;
      -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 14px), transparent 100%);
      mask-image: linear-gradient(to right, #000 calc(100% - 14px), transparent 100%);
    }}
    .st-dot {{ width: 7px; height: 7px; border-radius: 50%; flex-shrink: 0; background: #64748b; }}
    .st-dot.active {{ background: var(--brand); }}
    .st-dot.completed {{ background: var(--ok-fg); }}
    .st-dot.on_hold {{ background: var(--warn-fg); }}

    .term-row-r {{ position: relative; border-left: 1px solid var(--border); overflow: hidden; }}
    .tl-grid-line {{
      position: absolute; top: 0; bottom: 0; width: 1px;
      background: rgba(15, 23, 42, 0.045); pointer-events: none;
    }}
    .tl-ms-line {{
      position: absolute; top: 0; bottom: 0; width: 0;
      border-left: 1px dashed rgba(100, 116, 139, 0.28); pointer-events: none; z-index: 2;
    }}
    .tl-today-line {{
      position: absolute; top: 0; bottom: 0; width: 1.5px;
      background: var(--brand); opacity: 0.7; pointer-events: none; z-index: 3;
    }}
    .tl-today-dot {{
      position: absolute; top: 39px; transform: translateX(-50%);
      width: 7px; height: 7px; border-radius: 50%;
      background: var(--brand);
      box-shadow: 0 0 0 2px var(--surface-soft);
      z-index: 8; cursor: help;
    }}
    .gantt-bar {{
      position: absolute; top: 11px; height: 26px; border-radius: 8px;
      border: 1px solid var(--brand-tint-border); background: var(--brand-tint); color: var(--ink);
      display: flex; align-items: center; padding: 0 9px;
      font-size: 0.72rem; font-weight: 500; cursor: grab; user-select: none; overflow: hidden; z-index: 5;
      transition: box-shadow 120ms ease, border-color 120ms ease;
    }}
    .gantt-bar:hover {{ box-shadow: 0 3px 10px rgba(15, 23, 42, 0.08); border-color: var(--brand); }}
    .gantt-bar.readonly {{ cursor: pointer; }}
    .gantt-bar.status-completed {{ background: var(--ok-bg); border-color: var(--ok-bd); }}
    .gantt-bar.status-on_hold {{ background: var(--warn-bg); border-color: var(--warn-bd); }}
    .gantt-bar.status-planned {{ background: #f3f4f6; border-color: rgba(15, 23, 42, 0.12); }}
    .gantt-bar-fill {{
      position: absolute; left: 0; top: 0; bottom: 0;
      background: rgba(37, 99, 235, 0.14); pointer-events: none;
    }}
    .gantt-bar.status-completed .gantt-bar-fill {{ background: rgba(5, 150, 105, 0.18); }}
    .gantt-bar.status-on_hold .gantt-bar-fill {{ background: rgba(217, 119, 6, 0.16); }}
    .gantt-bar-label {{
      position: relative; z-index: 1; white-space: nowrap; overflow: hidden; width: 100%;
      -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 14px), transparent 100%);
      mask-image: linear-gradient(to right, #000 calc(100% - 14px), transparent 100%);
    }}
    .gantt-handle {{ position: absolute; top: 0; bottom: 0; width: 7px; cursor: ew-resize; z-index: 2; }}
    .gantt-handle-l {{ left: 0; }}
    .gantt-handle-r {{ right: 0; }}

    /* In-Place Drill-Down Sub-Panel inside Term Card */
    .drill-panel {{
      background: #fcfcfd; border-bottom: 1px solid var(--border);
      padding: 10px 16px 12px 40px;
      display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px;
    }}
    .drill-col {{ display: flex; flex-direction: column; gap: 5px; }}
    .drill-item {{
      display: flex; align-items: center; justify-content: space-between; gap: 8px;
      padding: 5px 9px; border-radius: 8px; border: 1px solid var(--border);
      background: var(--surface); font-size: 0.74rem;
    }}
    .drill-item a {{
      color: var(--ink); text-decoration: none; font-weight: 500; overflow: hidden; white-space: nowrap; flex: 1; min-width: 0;
      transition: color 120ms ease;
      -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 16px), transparent 100%);
      mask-image: linear-gradient(to right, #000 calc(100% - 16px), transparent 100%);
    }}
    .drill-item a:hover {{ color: var(--brand); }}
    .drill-chk {{
      display: flex; align-items: center; gap: 7px; font-size: 0.74rem; padding: 2px 0; cursor: pointer;
    }}
    .drill-chk span {{
      flex: 1; min-width: 0; overflow: hidden; white-space: nowrap; transition: color 120ms ease;
      -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 16px), transparent 100%);
      mask-image: linear-gradient(to right, #000 calc(100% - 16px), transparent 100%);
    }}
    .drill-chk code, .chk-item code {{
      font-family: var(--font-mono); font-size: 0.68rem; transition: color 120ms ease, border-color 120ms ease;
      background: var(--surface-soft); border: 1px solid var(--border);
      border-radius: 4px; padding: 0 4px;
    }}
    .drill-chk:hover span, .chk-item:hover span {{ color: var(--brand); }}
    .drill-chk:hover code, .chk-item:hover code {{ color: var(--brand); border-color: var(--brand-tint-border); }}
    .drill-chk.done span {{ text-decoration: line-through; color: var(--ink-subtle); }}

    .ms-strip {{
      display: grid; grid-template-columns: 60px minmax(0, 1fr); column-gap: 10px; align-items: start;
      padding: 4px 2px 2px; background: transparent; border: 0; flex-shrink: 0;
    }}
    .ms-pills {{ display: flex; flex-wrap: wrap; align-items: center; gap: 6px; min-width: 0; }}
    .cite-label {{
      display: inline-flex; align-items: center; align-self: start; height: 21px;
      font-size: 0.68rem; color: #9ca3af; font-weight: 500;
      line-height: 1; white-space: nowrap;
    }}
    .ms-pill {{
      position: relative;
      display: inline-flex; align-items: center; gap: 5px;
      height: 21px; padding: 0 0.5rem;
      border-radius: 6px;
      background: #f3f4f6;
      border: 0;
      color: #4b5563;
      font-size: 0.67rem; font-weight: 500; line-height: 1;
      white-space: nowrap;
      flex: 0 1 auto; max-width: 210px; min-width: 0; overflow: hidden;
      cursor: default;
      transition: background 140ms ease, color 140ms ease;
    }}
    .ms-pill:hover, .ms-pill.hl {{
      background: #e5e7eb; color: #111827;
    }}
    .ms-num {{
      font-family: var(--font-mono); font-size: 0.61rem; font-weight: 600;
      color: #6b7280; flex-shrink: 0;
    }}
    .ms-pill-name {{
      display: block; flex: 1; min-width: 0; overflow: hidden; white-space: nowrap;
    }}
    .ms-pill.is-clipped .ms-pill-name {{
      -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 16px), transparent 100%);
      mask-image: linear-gradient(to right, #000 calc(100% - 16px), transparent 100%);
    }}
    .ms-pill-date {{
      flex-shrink: 0; font-size: 0.63rem; font-weight: 600;
      color: var(--brand); font-variant-numeric: tabular-nums;
    }}
    .tkt-link {{
      display: inline-flex; align-items: center; gap: 6px; min-width: 0; max-width: 100%;
      text-decoration: none; color: var(--ink);
    }}
    .tkt-link:hover .tkt-id, .tkt-link:hover .tkt-subj {{ color: var(--brand); }}
    .tkt-id {{
      flex-shrink: 0; font-size: 0.72rem; font-weight: 600; transition: color 120ms ease;
      color: var(--ink); font-variant-numeric: tabular-nums;
    }}
    .tkt-tag {{
      flex-shrink: 0; height: 18px; padding: 0 6px; font-size: 0.61rem;
    }}
    .tkt-subj {{
      min-width: 0; flex: 1; overflow: hidden; white-space: nowrap;
      font-weight: 500; color: var(--ink); transition: color 120ms ease;
      -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 16px), transparent 100%);
      mask-image: linear-gradient(to right, #000 calc(100% - 16px), transparent 100%);
    }}
    .drawer-sec select.edu-field, .drawer-sec input.edu-field {{
      min-width: 0; width: 100%; max-width: 100%;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }}
    .unsched-pill {{
      position: absolute; top: 12px; left: 12px; height: 24px;
      padding: 0 10px; border-radius: 999px;
      background: var(--surface-soft); border: 1px dashed var(--border-strong);
      color: var(--ink-subtle); font-size: 0.71rem; font-weight: 500;
      display: inline-flex; align-items: center; cursor: pointer; z-index: 5;
    }}
    .unsched-pill:hover {{ border-color: var(--brand); color: var(--brand); }}
    .detach-btn {{
      border: 0; background: transparent; color: var(--ink-subtle);
      width: 20px; height: 20px; border-radius: 6px; cursor: pointer; flex-shrink: 0;
      display: inline-flex; align-items: center; justify-content: center; font-size: 0.78rem;
    }}
    .detach-btn:hover {{ background: rgba(225, 29, 72, 0.1); color: var(--err-fg); }}
    .row-lock-cue {{
      display: inline-flex; align-items: center; color: var(--ink-subtle); opacity: 0.72;
      flex-shrink: 0; margin-left: 2px;
    }}
    .row-lock-cue svg {{ width: 11px; height: 11px; display: block; }}
    .lock-banner {{
      display: flex; align-items: center; justify-content: space-between; gap: 8px;
      padding: 7px 10px; border-radius: 8px; font-size: 0.74rem;
      background: var(--warn-bg); border: 1px solid var(--warn-bd); color: var(--warn-fg);
    }}
    .tl-ms-line.hl {{ border-left-color: var(--brand); border-left-width: 1.5px; opacity: 0.9; }}
    .sop-step-grid {{
      display: flex; flex-wrap: wrap; align-items: center;
      gap: 6px; margin-top: 2px;
    }}
    .sop-step-pill {{
      position: relative;
      display: inline-flex; align-items: center;
      padding: 0.18rem 0.56rem; border-radius: 6px;
      background: #f3f4f6; color: #4b5563;
      font-size: 0.69rem; font-weight: 500;
      flex: 0 1 auto; max-width: 340px; min-width: 0; overflow: hidden; white-space: nowrap;
      transition: background 140ms ease, color 140ms ease;
    }}
    .sop-step-pill:hover {{ background: #e5e7eb; color: #111827; }}
    .sop-step-pill span {{
      display: block; overflow: hidden; white-space: nowrap; width: 100%;
    }}
    .sop-step-pill.is-clipped span {{
      -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 14px), transparent 100%);
      mask-image: linear-gradient(to right, #000 calc(100% - 14px), transparent 100%);
    }}

    /* Grouped List, SOP Cycles, Work Report & Scales Cards */
    .list-section-lbl {{
      padding: 8px 16px; background: var(--surface-soft); border-bottom: 1px solid var(--border);
      display: flex; align-items: center; justify-content: space-between;
    }}
    .epic-list-row {{
      display: grid; grid-template-columns: minmax(200px, 1.8fr) 100px 96px 146px 88px 52px;
      gap: 10px; align-items: center; padding: 11px 16px;
      border-bottom: 1px solid var(--border-soft); cursor: pointer; font-size: 0.8rem;
      font-variant-numeric: tabular-nums;
    }}
    .epic-list-row:last-child {{ border-bottom: 0; }}
    .epic-list-row:hover {{ background: #fafbfd; }}
    .kpi-row {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin-bottom: 12px; }}
    .kpi-card, .panel-card {{
      background: var(--surface); border: 1px solid var(--border);
      border-radius: 12px; padding: 15px 17px 14px;
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.025);
    }}
    .kpi-lbl {{
      font-size: 0.75rem; font-weight: 500; color: var(--ink-subtle);
      letter-spacing: -0.005em; line-height: 1.25;
    }}
    .kpi-val {{
      font-size: 1.56rem; font-weight: 600; color: var(--ink);
      margin-top: 6px; letter-spacing: -0.03em; line-height: 1.12;
      font-variant-numeric: tabular-nums;
    }}
    .kpi-unit {{
      font-size: 0.9rem; font-weight: 400; color: var(--ink-subtle);
      letter-spacing: 0; margin-left: 2px;
    }}
    .kpi-sub {{
      font-size: 0.73rem; color: var(--ink-subtle); margin-top: 7px;
      line-height: 1.35; letter-spacing: -0.005em;
    }}
    .two-col {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }}
    .card-h {{
      font-size: 0.85rem; font-weight: 600; color: var(--ink); margin: 0 0 12px;
      letter-spacing: -0.015em;
      display: flex; justify-content: space-between; align-items: center;
    }}
    .data-tbl {{ width: 100%; border-collapse: collapse; font-size: 0.78rem; font-variant-numeric: tabular-nums; }}
    .data-tbl th {{
      text-align: left; font-size: 0.71rem; font-weight: 500;
      letter-spacing: -0.005em; color: var(--ink-subtle);
      padding: 6px 8px 8px; border-bottom: 1px solid var(--border);
    }}
    .data-tbl td {{ padding: 8px 8px; border-bottom: 1px solid var(--border-soft); color: var(--ink-muted); }}
    .bar-track {{ height: 7px; border-radius: 999px; background: #f1f5f9; overflow: hidden; margin-top: 4px; }}
    .bar-fill {{ height: 100%; background: var(--brand); border-radius: 999px; }}

    /* Slide-Over Inspector Drawer (matching Settings) */
    .scrim {{
      position: fixed; inset: 0; background: rgba(15, 23, 42, 0.2);
      backdrop-filter: blur(2px); z-index: 45;
      opacity: 0; pointer-events: none; transition: opacity 150ms ease;
    }}
    .scrim.open {{ opacity: 1; pointer-events: auto; }}
    .drawer {{
      position: fixed; top: 0; right: 0; bottom: 0; width: min(500px, 96vw);
      background: var(--surface); border-left: 1px solid var(--border);
      box-shadow: -12px 0 36px rgba(15, 23, 42, 0.08); z-index: 50;
      transform: translateX(100%); transition: transform 180ms cubic-bezier(0.22, 1, 0.36, 1);
      display: flex; flex-direction: column;
    }}
    .drawer.open {{ transform: translateX(0); }}
    .drawer-head {{
      padding: 16px 20px; border-bottom: 1px solid var(--border);
      display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-shrink: 0;
    }}
    .drawer-title {{ font-size: 1.0rem; font-weight: 600; color: var(--ink); margin: 2px 0 0; }}
    .drawer-body {{
      padding: 16px 20px 28px;
      display: flex; flex-direction: column; gap: 14px;
    }}
    .drawer-foot {{
      padding: 12px 20px; border-top: 1px solid var(--border); background: var(--surface-soft);
      display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-shrink: 0;
    }}
    .drawer-sec {{
      border: 1px solid var(--border); border-radius: 10px; padding: 12px 13px;
      display: flex; flex-direction: column; gap: 9px; background: var(--surface);
    }}
    .f-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }}
    .f-row {{ display: flex; flex-direction: column; gap: 3px; }}
    .f-row.full {{ grid-column: 1 / -1; }}
    .f-row label {{ font-size: 0.7rem; font-weight: 500; color: var(--ink-subtle); }}
    .f-row input, .f-row select, .f-row textarea {{
      width: 100%; border: 1px solid var(--border); border-radius: 8px;
      padding: 6px 8px; font-size: 0.78rem; font-family: inherit;
      color: var(--ink); background: var(--surface-soft);
    }}
    .f-row input:focus, .f-row select:focus, .f-row textarea:focus {{
      outline: none; border-color: var(--brand-tint-border); background: var(--surface);
    }}
    .chk-item {{
      display: flex; align-items: flex-start; gap: 8px; font-size: 0.76rem;
      padding: 5px 0; border-bottom: 1px solid var(--border-soft); cursor: pointer;
    }}
    .chk-item span {{ transition: color 120ms ease; }}
    .chk-item:last-child {{ border-bottom: 0; }}
    .chk-item.done span {{ text-decoration: line-through; color: var(--ink-subtle); }}
    .cb-page-link {{
      font-weight: 600; color: var(--ink); text-decoration: none; transition: color 120ms ease;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }}
    .cb-page-link:hover {{ color: var(--brand); }}
    .link-row {{
      display: flex; align-items: center; justify-content: space-between; gap: 8px;
      padding: 6px 8px; border: 1px solid var(--border); border-radius: 8px;
      background: var(--surface-soft); font-size: 0.75rem;
    }}
    .link-row a {{ color: var(--ink); text-decoration: none; font-weight: 500; transition: color 120ms ease; }}
    .link-row a:hover {{ color: var(--brand); }}
    .toast {{
      position: fixed; bottom: 20px; right: 22px; z-index: 80;
      background: var(--ink); color: #fff; padding: 9px 14px; border-radius: 8px;
      font-size: 0.79rem; opacity: 0; pointer-events: none; transition: opacity 150ms ease;
    }}
    .toast.show {{ opacity: 1; }}
    .empty-state {{ padding: 28px 18px; text-align: center; color: var(--ink-subtle); font-size: 0.82rem; }}

    @media (max-width: 980px) {{
      .va-main {{ padding: 22px 24px 16px; }}
      .term-card-head, .term-row {{ grid-template-columns: 230px minmax(0, 1fr); }}
      .kpi-row {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      .two-col, .drill-panel {{ grid-template-columns: 1fr; }}
    }}
    @media (max-width: 820px) {{
      .settings-shell {{ grid-template-columns: 1fr; }}
      .settings-rail {{ display: none; }}
      .va-main {{ padding: 16px 18px 14px; }}
      .epic-list-row {{ grid-template-columns: 1fr auto; }}
      .ms-strip {{ grid-template-columns: 1fr; row-gap: 4px; }}
    }}
    @media (max-width: 560px) {{
      .kpi-row {{ grid-template-columns: 1fr; }}
    }}
    @media print {{
      html, body, .settings-shell, .va-main, .va-inner, .edu-cards-stage, .edu-cards-scroll {{
        height: auto !important; overflow: visible !important; display: block !important; background: #fff !important;
      }}
      .settings-rail, .settings-close, .va-header-actions, .subbar-row, .edu-filter-bar,
      .edu-seg, .edu-btn, .eduoss-scroll-btn, .eduoss-top-btn, .drawer, .scrim {{ display: none !important; }}
      .va-main {{ padding: 0 !important; }}
      .edu-stat-card, .panel-card, .list-card {{ break-inside: avoid; box-shadow: none !important; }}
    }}
  </style>
</head>
<body>
  <a class="settings-close" href="{html.escape(portal_href)}" id="btn-close-projects" aria-label="Close Projects (Esc)" title="Close Projects (Esc)">
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M18 6L6 18M6 6l12 12"/></svg>
  </a>

  <div class="settings-shell">
    <aside class="settings-rail" aria-label="Projects navigation">
      <div class="rail-brand">
        <span class="rail-brand-mark">EO</span>
        <div>
          <div class="rail-brand-title">Projects</div>
          <div class="rail-brand-sub">EduOSS Platform</div>
        </div>
      </div>

      <button class="rail-item active" type="button" data-section="roadmap">{_ICON_ROADMAP}<span>Roadmap</span></button>
      <button class="rail-item" type="button" data-section="sops">{_ICON_SOPS}<span>SOP Cycles</span></button>
      <button class="rail-item" type="button" data-section="report">{_ICON_REPORT}<span>Work Report</span></button>
      <button class="rail-item" type="button" data-section="scales">{_ICON_SCALES}<span>Effort Scales</span></button>

      <div class="rail-status">
        <div class="rail-stat-row"><span>Active</span><span class="edu-pill edu-pill-blue" id="rail-active">{active_n} of {total_n}</span></div>
        <div class="rail-stat-row"><span>Custody</span><span class="{custody_cls}" id="rail-custody">{custody_label}</span></div>
        <div class="rail-stat-row"><span>Frappe</span><span id="rail-frappe">{frappe_html}</span></div>
        <div class="rail-user" title="{html.escape(principal_email)} ({html.escape(role)} · {html.escape(access_level)})">{html.escape(principal_email or role)}</div>
      </div>
    </aside>

    <main class="va-main">
      <div class="va-inner">
        <header class="va-header">
          <div>
            <div class="kicker" id="va-kicker">Planning</div>
            <h1 id="va-heading">Roadmap</h1>
          </div>
          <div class="va-header-actions" id="va-actions">
            {'' if not can_write else '<button class="edu-btn edu-btn-quiet" type="button" id="btn-goto-sops">+ From SOP</button><button class="edu-btn edu-btn-primary edu-btn-locked" type="button" id="btn-new-epic">+ New Epic</button>'}
          </div>
        </header>

        {gitops_banner}

        <div class="subbar-row" id="roadmap-subbar">
          <nav class="edu-sub-tabs" role="tablist" aria-label="Roadmap views">
            <button class="edu-sub-tab active" type="button" data-sub="timeline" id="sub-timeline">Timeline ({total_n})</button>
            <button class="edu-sub-tab" type="button" data-sub="term" id="sub-term">By Term</button>
            <button class="edu-sub-tab" type="button" data-sub="category" id="sub-category">By Category</button>
            <button class="edu-sub-tab" type="button" data-sub="initiative" id="sub-initiative">By Initiative</button>
          </nav>
          <div style="display:flex;align-items:center;gap:8px" id="timeline-zoom-wrap">
            <div class="edu-seg" id="zoom-seg" role="group" aria-label="Timeline zoom">
              <button type="button" data-zoom="month">Month</button>
              <button type="button" data-zoom="term" class="on">Term</button>
              <button type="button" data-zoom="year">Year</button>
            </div>
          </div>
        </div>

        <div class="edu-filter-bar" id="filter-bar">
          <input class="edu-field" id="search-input" style="width:230px" type="search" placeholder="Filter epics or tags..." />
          <div class="edu-filter-chips" id="status-chips">
            <button type="button" class="edu-chip active" data-status="all">All</button>
            <button type="button" class="edu-chip" data-status="active">Active</button>
            <button type="button" class="edu-chip" data-status="planned">Planned</button>
            <button type="button" class="edu-chip" data-status="on_hold">On Hold</button>
            <button type="button" class="edu-chip" data-status="completed">Completed</button>
            <button type="button" class="edu-chip" data-status="archived">Archived</button>
            <span class="edu-bar-sep"></span>
            <select class="edu-field" id="office-select" aria-label="Office filter" style="height:26px"></select>
            <select class="edu-field" id="cat-filter" aria-label="Work category filter" style="height:26px">
              <option value="all">All Categories</option>
            </select>
          </div>
        </div>

        <div class="edu-cards-stage" id="main-stage" data-scroll-stage data-scroll-top="0" data-scroll-bottom="0">
          <div class="edu-cards-scroll" id="stage-body"></div>
          <button class="eduoss-top-btn eduoss-top-btn--stage" type="button" id="btn-scroll-top" aria-label="Back to top" title="Back to top">
            {SCROLL_TOP_CHEVRONS_SVG}
          </button>
          <button class="eduoss-scroll-btn" type="button" id="btn-scroll-down" aria-label="Scroll down" title="Scroll down">
            {SCROLL_DOWN_CHEVRON_SVG}
          </button>
        </div>

        <div class="ms-strip" id="ms-legend" style="margin-top:8px;display:none"></div>
      </div>
    </main>
  </div>

  <div class="scrim" id="drawer-scrim"></div>
  <aside class="drawer" id="epic-drawer" aria-label="Epic inspector">
    <div class="drawer-head">
      <div style="min-width:0">
        <div class="kicker" id="drawer-kicker">Epic</div>
        <h2 class="drawer-title" id="drawer-title">Epic</h2>
      </div>
      <button type="button" class="edu-btn edu-btn-quiet edu-btn-sm" id="btn-close-drawer">Close</button>
    </div>
    <div class="edu-cards-stage" id="drawer-stage" data-scroll-stage data-scroll-top="0" data-scroll-bottom="0">
      <div class="edu-cards-scroll" id="drawer-scroll">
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
  </aside>

  <div class="ms-popover" id="ms-popover" role="tooltip"></div>
  <div class="toast" id="toast"></div>

  <script>
  {edit_lock_js}
  (function() {{
    let STATE = {state_json};
    const ME = {json.dumps(principal_email.strip().lower())};
    let activeSection = "roadmap";
    let roadmapSub = "timeline";
    let statusFilter = "all";
    let catFilter = "all";
    let searchQuery = "";
    let zoomMode = "term";
    let reportWindow = "academic_term";
    let expanded = new Set();
    let selectedEpicId = null;
    let activeLockCtrl = null;
    let drawerLockBanner = null;
    let drawerDirty = false;
    const LOCK_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>';
    function otherLock(ep) {{
      const lk = ep && ep.edit_lock;
      if (!lk || !lk.locked) return null;
      return String(lk.holder || "").toLowerCase() !== ME ? lk : null;
    }}
    function collectDrawerDraftText() {{
      const parts = [];
      [["Title", "ed-title"], ["Term", "ed-term"], ["Requesting Unit", "ed-unit"], ["Notes", "ed-desc"]].forEach(([lbl, id]) => {{
        const el = document.getElementById(id);
        if (el && el.value.trim()) parts.push(lbl + ": " + el.value.trim());
      }});
      const chips = Array.from(document.querySelectorAll("#ed-tags-box .edu-tag-chip span")).map(s => s.textContent.trim()).filter(Boolean);
      if (chips.length) parts.push("Tags: " + chips.join(", "));
      return parts.join("\\n");
    }}
    function updateDrawerLockSlot() {{
      const slot = document.getElementById("drawer-lock-slot");
      if (!slot) return;
      if (!drawerLockBanner) {{ slot.innerHTML = ""; return; }}
      const b = drawerLockBanner;
      const btns = Array.isArray(b.actions) ? b.actions : (b.actionLabel ? [{{ label: b.actionLabel, onClick: b.onAction }}] : []);
      slot.innerHTML =
        '<div class="lock-banner"><span>' + b.html + '</span>' +
          (btns.length ? '<div style="display:flex;gap:5px;flex-shrink:0">' + btns.map((a, i) => '<button type="button" class="edu-btn edu-btn-quiet edu-btn-sm" data-lock-act="' + i + '">' + esc(a.label) + '</button>').join("") + '</div>' : '') +
        '</div>';
      slot.querySelectorAll("[data-lock-act]").forEach(btn => {{
        const act = btns[Number(btn.getAttribute("data-lock-act"))];
        if (act && typeof act.onClick === "function") btn.addEventListener("click", act.onClick);
      }});
    }}
    function destroyEpicLock() {{
      if (activeLockCtrl) {{ activeLockCtrl.destroy(); activeLockCtrl = null; }}
      drawerLockBanner = null;
      drawerDirty = false;
    }}
    function createEpicLockController(ep) {{
      destroyEpicLock();
      if (!STATE.can_write || !ep || !ep.epic_id || !window.EduOssEditLock) return null;
      const eid = ep.epic_id;
      activeLockCtrl = window.EduOssEditLock.create({{
        idleMs: 60000,
        heartbeatMs: 20000,
        postSaveGraceMs: 30000,
        baseRevision: ep.updated_at_utc || "",
        isDirty: () => drawerDirty,
        acquire: async (force) => {{
          const r = await fetch("/projects-api/epics/" + encodeURIComponent(eid) + "/lock", {{
            method: "POST",
            credentials: "same-origin",
            headers: {{ "Content-Type": "application/json" }},
            body: JSON.stringify({{ action: force ? "takeover" : "acquire" }})
          }});
          const j = await r.json().catch(() => ({{}}));
          return {{ acquired: r.ok && j.acquired !== false, holder: j.holder || "", expiresInS: j.expires_in_s || 0 }};
        }},
        release: (useBeacon) => {{
          const payload = JSON.stringify({{ action: "release" }});
          const url = "/projects-api/epics/" + encodeURIComponent(eid) + "/lock";
          if (useBeacon && navigator.sendBeacon) {{
            navigator.sendBeacon(url, new Blob([payload], {{ type: "application/json" }}));
            return;
          }}
          fetch(url, {{ method: "POST", credentials: "same-origin", headers: {{ "Content-Type": "application/json" }}, body: payload, keepalive: true }}).catch(() => {{}});
        }},
        checkRevision: async () => {{
          const st = await api("GET", "/projects-api/state?office=" + encodeURIComponent(document.getElementById("office-select").value || "all"));
          const live = (st.epics || []).find(x => x.epic_id === eid);
          return live ? (live.updated_at_utc || "") : null;
        }},
        onStateChange: async (ev) => {{
          const sv = document.getElementById("btn-save-epic");
          if (ev.state === "held" || ev.state === "unlocked") {{
            if (sv) sv.disabled = false;
            drawerLockBanner = null;
            updateDrawerLockSlot();
          }} else if (ev.state === "stale_clean") {{
            drawerLockBanner = null;
            drawerDirty = false;
            await refreshState();
          }} else if (ev.state === "idle_released") {{
            drawerLockBanner = {{
              html: "Paused after inactivity. Keep editing to continue."
            }};
            updateDrawerLockSlot();
          }} else if (ev.state === "overwritten") {{
            if (sv) sv.disabled = true;
            drawerLockBanner = {{
              html: "Saved by someone else while you stepped away.",
              actions: [
                {{
                  label: "Copy mine & refresh",
                  onClick: async () => {{
                    try {{ await navigator.clipboard.writeText(collectDrawerDraftText()); toast("Copied your changes"); }} catch (_e) {{}}
                    drawerDirty = false;
                    drawerLockBanner = null;
                    await refreshState();
                  }}
                }},
                {{
                  label: "Refresh",
                  onClick: async () => {{ drawerDirty = false; drawerLockBanner = null; await refreshState(); }}
                }}
              ]
            }};
            updateDrawerLockSlot();
          }} else if (ev.state === "locked_by_other") {{
            if (sv) sv.disabled = true;
            drawerLockBanner = {{
              html: "Being edited by <strong>" + esc(ev.holder || "a teammate") + "</strong>",
              actions: STATE.can_admin ? [{{
                label: "Take over",
                onClick: async () => {{
                  const res = await activeLockCtrl.forceAcquire();
                  if (res && res.acquired) {{ toast("Ready to edit"); await refreshState(); }}
                }}
              }}] : []
            }};
            updateDrawerLockSlot();
          }}
        }}
      }});
      return activeLockCtrl;
    }}

    const CAT_LABELS = Object.assign({{
      statutory_reporting: "Statutory & Regulatory",
      accreditation_review: "Accreditation & Program Review",
      strategic_project: "Strategic Initiative",
      surveys_assessment: "Surveys & Assessment",
      integrations_onboarding: "Integrations & Onboarding",
      governance_sops: "Governance & SOPs",
      data_quality_ops: "Data Quality & Operations",
      ad_hoc_request: "Ad-Hoc Request"
    }}, STATE.work_categories || {{}});
    (function populateCategoryFilter() {{
      const cf = document.getElementById("cat-filter");
      if (!cf) return;
      cf.innerHTML = '<option value="all">All Categories</option>' +
        Object.entries(CAT_LABELS).map(([k, v]) => '<option value="' + esc(k) + '">' + esc(v) + '</option>').join("");
    }})();
    const STATUS_LABELS = {{
      planned: "Planned",
      active: "Active",
      on_hold: "On Hold",
      completed: "Completed",
      archived: "Archived"
    }};

    function esc(v) {{
      return String(v == null ? "" : v)
        .replace(/&/g, "&amp;").replace(/</g, "&lt;")
        .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
    }}
    function mountTagInput(container, initialTags, opts) {{
      const cfg = opts || {{}};
      const readOnly = !!cfg.readOnly;
      const allowed = Array.isArray(cfg.allowedTags) ? cfg.allowedTags.map(t => String(t).trim().toLowerCase()).filter(Boolean) : null;
      const allowedSet = allowed ? new Set(allowed) : null;
      const listId = allowed ? ("tag-dl-" + Math.random().toString(36).slice(2, 8)) : "";
      const placeholder = cfg.placeholder || "Add tag (Enter, Tab, or ,)...";
      const normalize = s => String(s || "").trim().toLowerCase().replace(/\\s+/g, "-").replace(/[^a-z0-9._-]/g, "").slice(0, 32);
      const tags = [];
      (initialTags || []).forEach(t => {{
        const n = normalize(t);
        if (n && !tags.includes(n) && (!allowedSet || allowedSet.has(n))) tags.push(n);
      }});
      function resolveCandidate(rawPart) {{
        const n = normalize(rawPart);
        if (!n) return "";
        if (!allowedSet) return n;
        if (allowedSet.has(n)) return n;
        const prefixHits = allowed.filter(v => v.startsWith(n) && !tags.includes(v));
        return prefixHits.length === 1 ? prefixHits[0] : "";
      }}
      function notify() {{
        if (typeof cfg.onChange === "function") cfg.onChange(tags.slice());
      }}
      function draw(focusAfter) {{
        const dlHtml = listId
          ? '<datalist id="' + listId + '">' + allowed.filter(v => !tags.includes(v)).map(v => '<option value="' + esc(v) + '"></option>').join("") + '</datalist>'
          : '';
        container.innerHTML =
          tags.map((t, idx) =>
            '<span class="edu-tag-chip"><span>' + esc(t) + '</span>' +
              (readOnly ? '' : '<button type="button" data-rm-tag="' + idx + '" aria-label="Remove ' + esc(t) + '">&times;</button>') +
            '</span>'
          ).join("") +
          (readOnly ? '' : '<input type="text" class="edu-tag-input"' + (listId ? ' list="' + listId + '"' : '') + ' placeholder="' + esc(tags.length ? "Add tag..." : placeholder) + '"/>' + dlHtml);
        if (readOnly) return;
        const inp = container.querySelector(".edu-tag-input");
        container.querySelectorAll("[data-rm-tag]").forEach(btn => {{
          btn.addEventListener("click", ev => {{
            ev.stopPropagation();
            tags.splice(Number(btn.getAttribute("data-rm-tag")), 1);
            notify();
            draw(true);
          }});
        }});
        function commitRaw(raw) {{
          let added = false;
          const rejected = [];
          String(raw || "").split(",").forEach(part => {{
            const cleaned = normalize(part);
            if (!cleaned) return;
            const resolved = resolveCandidate(cleaned);
            if (resolved) {{
              if (!tags.includes(resolved)) {{ tags.push(resolved); added = true; }}
            }} else {{
              rejected.push(cleaned);
            }}
          }});
          if (rejected.length) toast("Unknown tag: " + rejected.join(", ") + " (manage tags in Effort Scales)");
          if (added) notify();
          return added;
        }}
        inp.addEventListener("keydown", ev => {{
          if (ev.key === "Enter" || ev.key === "," || (ev.key === "Tab" && inp.value.trim())) {{
            ev.preventDefault();
            commitRaw(inp.value);
            draw(true);
          }} else if (ev.key === "Backspace" && !inp.value && tags.length) {{
            tags.pop();
            notify();
            draw(true);
          }}
        }});
        inp.addEventListener("change", () => {{
          if (allowedSet && allowedSet.has(normalize(inp.value))) {{
            commitRaw(inp.value);
            draw(true);
          }}
        }});
        inp.addEventListener("blur", () => {{
          if (inp.value.trim()) {{ commitRaw(inp.value); draw(false); }}
        }});
        if (focusAfter) inp.focus();
      }}
      container.addEventListener("click", () => {{
        const inp = container.querySelector(".edu-tag-input");
        if (inp) inp.focus();
      }});
      draw(false);
      return {{
        getTags: () => {{
          const inp = container.querySelector(".edu-tag-input");
          if (inp && inp.value.trim()) {{
            String(inp.value).split(",").forEach(part => {{
              const resolved = resolveCandidate(part);
              if (resolved && !tags.includes(resolved)) tags.push(resolved);
            }});
          }}
          return tags.slice();
        }}
      }};
    }}

    function ticketStatusPillCls(tk) {{
      if (tk && tk.missing) return "edu-pill-warn";
      const s = String((tk && tk.status) || "").toLowerCase();
      if (s === "closed" || s === "resolved" || s === "completed" || s === "archived") return "edu-pill-ok";
      if (s.includes("progress") || s === "replied" || s === "qa") return "edu-pill-blue";
      if (s.includes("hold") || s.includes("wait") || s.includes("block")) return "edu-pill-warn";
      return "";
    }}

    function renderTicketTitleHtml(tk) {{
      let raw = String(tk.subject || "").trim();
      let tagHtml = "";
      const m = raw.match(/^\\[([^\\]]+)\\]\\s*(.*)$/);
      if (m) {{
        const key = m[1].trim();
        const low = key.toLowerCase();
        let cls = "edu-pill-blue";
        if (low.includes("p1") || low.includes("crit") || low.includes("emerg")) cls = "edu-pill-urg";
        else if (low.includes("p2") || low.includes("urg") || low.includes("high")) cls = "edu-pill-warn";
        else if (low.includes("p4") || low.includes("strat") || low.includes("low")) cls = "edu-pill-ok";
        const label = key.replace(/_/g, " ");
        tagHtml = '<span class="edu-pill ' + cls + ' tkt-tag">' + esc(label) + '</span>';
        raw = (m[2] || "").trim() || raw;
      }}
      return '<a class="tkt-link" href="' + esc(tk.url) + '" target="_blank" rel="noopener" title="' + esc('#' + tk.ticket_id + ' ' + (tk.subject || '')) + '">' +
        '<span class="tkt-id">#' + esc(tk.ticket_id) + '</span>' +
        tagHtml +
        '<span class="tkt-subj">' + esc(raw) + '</span>' +
      '</a>';
    }}

    function fmtInlineMd(v) {{
      return esc(v)
        .replace(/\\*\\*([^*]+)\\*\\*/g, "<strong>$1</strong>")
        .replace(/`([^`]+)`/g, "<code>$1</code>");
    }}
    function stripInlineMd(v) {{
      return String(v == null ? "" : v).replace(/\\*\\*/g, "").replace(/`/g, "");
    }}
    function shortStepTitle(v) {{
      const clean = stripInlineMd(v);
      const m = clean.match(/^([^:]{3,64}):\\s+/);
      return m ? m[1] : (clean.length > 78 ? clean.slice(0, 75) + "..." : clean);
    }}
    function toast(msg) {{
      const el = document.getElementById("toast");
      el.textContent = msg;
      el.classList.add("show");
      clearTimeout(el._t);
      el._t = setTimeout(() => el.classList.remove("show"), 2500);
    }}
    async function api(method, url, body) {{
      const opts = {{ method, headers: {{ "Content-Type": "application/json" }} }};
      if (body !== undefined) opts.body = JSON.stringify(body);
      const r = await fetch(url, opts);
      const data = await r.json().catch(() => ({{}}));
      if (!r.ok) throw new Error(data.error || ("Request failed (" + r.status + ")"));
      return data;
    }}
    async function refreshState() {{
      const office = document.getElementById("office-select").value || "all";
      STATE = await api("GET", "/projects-api/state?office=" + encodeURIComponent(office));
      renderAll();
      if (selectedEpicId) {{
        const found = (STATE.epics || []).find(e => e.epic_id === selectedEpicId);
        if (found) renderDrawer(found, false);
        else closeDrawer();
      }}
    }}

    function parseIso(s) {{
      if (!s) return null;
      const parts = String(s).slice(0, 10).split("-").map(Number);
      if (parts.length !== 3 || parts.some(isNaN)) return null;
      return new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]));
    }}
    function fmtIso(d) {{ return d.toISOString().slice(0, 10); }}
    function fmtShort(s) {{
      const d = parseIso(s);
      if (!d) return "";
      return d.toLocaleDateString("en-US", {{ month: "short", day: "numeric", timeZone: "UTC" }});
    }}
    function addDays(d, n) {{ return new Date(d.getTime() + n * 86400000); }}
    function diffDays(a, b) {{ return Math.round((b.getTime() - a.getTime()) / 86400000); }}

    function filteredEpics() {{
      return (STATE.epics || []).filter(ep => {{
        if (statusFilter === "all" && ep.status === "archived") return false;
        if (statusFilter !== "all" && ep.status !== statusFilter) return false;
        if (catFilter !== "all" && ep.work_category !== catFilter) return false;
        if (searchQuery) {{
          const hay = (ep.title + " " + ep.epic_id + " " + (ep.tags || []).join(" ") + " " + ep.requesting_unit + " " + (ep.initiative_id || "")).toLowerCase();
          if (!hay.includes(searchQuery)) return false;
        }}
        return true;
      }});
    }}

    function syncStage(stage) {{
      if (!stage) return;
      const scroller = stage.querySelector(".edu-cards-scroll");
      if (!scroller) return;
      const topOn = scroller.scrollTop > 8 ? "1" : "0";
      const botOn = (scroller.scrollTop + scroller.clientHeight) < (scroller.scrollHeight - 8) ? "1" : "0";
      stage.setAttribute("data-scroll-top", topOn);
      stage.setAttribute("data-scroll-bottom", botOn);
    }}
    function syncScrollChevrons() {{
      document.querySelectorAll("[data-scroll-stage]").forEach(syncStage);
    }}

    function renderRailMeta() {{
      const sel = document.getElementById("office-select");
      const cur = sel.value || STATE.owner_office || "all";
      sel.innerHTML = (STATE.offices || []).map(o =>
        '<option value="' + esc(o.office_id) + '"' + (o.office_id === cur ? " selected" : "") + '>' + esc(o.display_name) + '</option>'
      ).join("");
      const epics = STATE.epics || [];
      const act = epics.filter(e => e.status === "active").length;
      document.getElementById("rail-active").textContent = act + " of " + epics.length;
      const subTl = document.getElementById("sub-timeline");
      if (subTl) subTl.textContent = "Timeline (" + filteredEpics().length + ")";
    }}

    function buildTimelineRange(epics) {{
      const today = parseIso(STATE.today) || new Date();
      const cw = (STATE.calendar_windows && STATE.calendar_windows[zoomMode]) || null;
      let minD = (cw && parseIso(cw.start)) || addDays(today, zoomMode === "month" ? -10 : (zoomMode === "year" ? -30 : -16));
      let maxD = (cw && parseIso(cw.end)) || addDays(minD, zoomMode === "month" ? 30 : (zoomMode === "year" ? 364 : 120));
      const totalDays = Math.max(14, diffDays(minD, maxD));
      const pctOf = d => Math.max(0, Math.min(100, (diffDays(minD, d) / totalDays) * 100));

      const tickCount = 6;
      const step = Math.max(1, Math.round(totalDays / tickCount));
      const ticks = [];
      for (let i = 0; i < tickCount; i++) {{
        const td = addDays(minD, i * step);
        const lbl = td.toLocaleDateString("en-US", {{ month: "short", day: zoomMode === "year" ? undefined : "numeric", year: zoomMode === "year" ? "2-digit" : undefined, timeZone: "UTC" }});
        ticks.push({{ date: td, pct: pctOf(td), label: lbl }});
      }}
      const visibleMs = [];
      let idx = 0;
      (STATE.milestones || []).forEach(m => {{
        const md = parseIso(m.start_date);
        if (!md || md < minD || md > maxD) return;
        idx += 1;
        visibleMs.push({{ idx, name: m.name, date: m.start_date, pct: pctOf(md) }});
      }});
      return {{ today, minD, maxD, totalDays, pctOf, ticks, visibleMs, todayPct: pctOf(today) }};
    }}

    function renderTermCardTimeline(epics) {{
      const scroller = document.getElementById("stage-body");
      const legendEl = document.getElementById("ms-legend");
      if (!epics.length) {{
        const zeroAll = !(STATE.epics || []).length;
        scroller.innerHTML = '<div class="list-card"><div class="empty-state">' +
          (zeroAll
            ? '<div style="margin-bottom:10px">No epics yet. Start from a Cookbook SOP cycle or create your first Epic.</div>' +
              (STATE.can_write ? '<div style="display:inline-flex;gap:8px"><button type="button" class="edu-btn edu-btn-quiet" id="empty-from-sop">+ From SOP</button><button type="button" class="edu-btn edu-btn-primary" id="empty-new-epic">+ New Epic</button></div>' : '')
            : 'No epics match the current filters.') +
        '</div></div>';
        const b1 = document.getElementById("empty-from-sop");
        const b2 = document.getElementById("empty-new-epic");
        if (b1) b1.addEventListener("click", () => {{ const s = document.querySelector('.rail-item[data-section="sops"]'); if (s) s.click(); }});
        if (b2) b2.addEventListener("click", openNewEpicDrawer);
        legendEl.style.display = "none";
        return;
      }}
      const tl = buildTimelineRange(epics);

      const groups = new Map();
      epics.forEach(ep => {{
        const k = ep.academic_term || "Unscheduled";
        if (!groups.has(k)) groups.set(k, []);
        groups.get(k).push(ep);
      }});
      // Calendar-neutral chronological ordering by earliest start_date inside each term group.
      const sortedGroups = Array.from(groups.entries()).sort((a, b) => {{
        const minDate = list => list.map(x => x.start_date || "9999-99-99").sort()[0] || "9999-99-99";
        return minDate(a[1]).localeCompare(minDate(b[1]));
      }});

      const tickHeadHtml = tl.ticks.map(t =>
        '<div class="tl-tick-lbl" style="left:' + t.pct.toFixed(3) + '%">' + esc(t.label) + '</div>'
      ).join("");
      // Zoom-aware liquid blob clustering: nearby milestones smoothly merge into a span-centered capsule
      // (and split back into individual droplets when zooming in to Month).
      const mergePct = zoomMode === "month" ? 1.8 : (zoomMode === "year" ? 5.2 : 3.8);
      const msClusters = [];
      tl.visibleMs.forEach(m => {{
        const prev = msClusters[msClusters.length - 1];
        if (prev && Math.abs(m.pct - prev.lastPct) < mergePct) {{
          prev.endIdx = m.idx;
          prev.lastPct = m.pct;
          prev.centerPct = (prev.firstPct + prev.lastPct) / 2;
          prev.spanPct = Math.max(0, prev.lastPct - prev.firstPct);
          prev.items.push(m);
        }} else {{
          msClusters.push({{
            startIdx: m.idx, endIdx: m.idx,
            firstPct: m.pct, lastPct: m.pct, centerPct: m.pct, spanPct: 0,
            items: [m]
          }});
        }}
      }});
      const msClusterByKey = {{}};
      const msHeadHtml = msClusters.map((cl, ci) => {{
        const isMerged = cl.items.length > 1;
        const lbl = isMerged ? (cl.startIdx + "–" + cl.endIdx) : String(cl.startIdx);
        const ids = cl.items.map(i => String(i.idx)).join(",");
        const key = "c" + ci;
        msClusterByKey[key] = cl.items;
        const extraW = isMerged ? ('min-width:' + Math.max(30, Math.round(cl.spanPct * 6.5)) + 'px;') : '';
        const safePct = Math.max(2.5, Math.min(97.5, cl.centerPct));
        return '<span class="tl-ms-idx' + (isMerged ? ' merged' : '') + '" data-ms-cluster="' + key + '" data-ms-ids="' + ids + '" style="left:' + safePct.toFixed(3) + '%;' + extraW + '" tabindex="0">' + lbl + '</span>';
      }}).join("");
      const gridLinesHtml = tl.ticks.map(t =>
        '<div class="tl-grid-line" style="left:' + t.pct.toFixed(3) + '%"></div>'
      ).join("") + tl.visibleMs.map(m =>
        '<div class="tl-ms-line" data-ms-id="' + m.idx + '" style="left:' + m.pct.toFixed(3) + '%"></div>'
      ).join("") + '<div class="tl-today-line" style="left:' + tl.todayPct.toFixed(3) + '%"></div>';

      scroller.innerHTML = sortedGroups.map(([termName, list]) => {{
        const rowsHtml = list.map(ep => {{
          const s = parseIso(ep.start_date);
          const e = parseIso(ep.target_end_date);
          const hasDates = !!(s && e);
          const leftPct = hasDates ? tl.pctOf(s) : 0;
          const rightPct = hasDates ? Math.max(leftPct + 4, tl.pctOf(e)) : 0;
          const widthPct = hasDates ? Math.min(100 - leftPct, rightPct - leftPct) : 0;
          const pct = ep.rollup ? ep.rollup.pct : 0;
          const bandLbl = (ep.derived_schedule && ep.derived_schedule.band_label) || "";
          const barLbl = hasDates
            ? (fmtShort(ep.start_date) + " &rarr; " + fmtShort(ep.target_end_date) + (bandLbl && bandLbl !== "Unsized" ? " · " + esc(bandLbl) : ""))
            : "Unscheduled";
          const tCount = (ep.tickets || []).length;
          const cDone = ep.rollup ? ep.rollup.check_done : 0;
          const cTot = ep.rollup ? ep.rollup.check_total : 0;
          const hasKids = tCount > 0 || cTot > 0 || (ep.platform_links || []).length > 0;
          const isExp = expanded.has(ep.epic_id);
          const lockedByOther = otherLock(ep);
          const canDrag = STATE.can_write && !lockedByOther;
          const roCls = canDrag ? "" : " readonly";
          const handles = canDrag
            ? '<span class="gantt-handle gantt-handle-l" data-edge="start"></span><span class="gantt-handle gantt-handle-r" data-edge="end"></span>'
            : "";
          const lockCueHtml = lockedByOther
            ? '<span class="row-lock-cue" title="Being edited by ' + esc(lockedByOther.holder) + '">' + LOCK_SVG + '</span>'
            : '';

          const metaBits = [
            esc(CAT_LABELS[ep.work_category] || ep.work_category),
            tCount ? (tCount + " tkt") : null,
            cTot ? (cDone + "/" + cTot + " SOP") : null,
            (ep.depends_on && ep.depends_on.length) ? ("Blocked (" + ep.depends_on.length + ")") : null,
            pct + "%"
          ].filter(Boolean).join(" &middot; ");

          let drillHtml = "";
          if (isExp) {{
            const tkCol = (ep.tickets || []).map(tk =>
              '<div class="drill-item">' +
                renderTicketTitleHtml(tk) +
                '<span class="edu-pill ' + ticketStatusPillCls(tk) + '" style="font-size:0.62rem;flex-shrink:0">' + esc(tk.status) + '</span>' +
              '</div>'
            ).join("") || '<div style="font-size:0.72rem;color:var(--ink-subtle)">No linked tickets.</div>';
            const sopItems = (ep.cookbook_pages || []).flatMap(pg => pg.items || []);
            const sopCol = sopItems.length
              ? sopItems.slice(0, 6).map(it =>
                  '<label class="drill-chk' + (it.checked ? " done" : "") + '" title="' + esc(stripInlineMd(it.text)) + '">' +
                    '<input type="checkbox" data-inline-epic="' + esc(ep.epic_id) + '" data-chk-path="' + esc(it.path) + '" data-chk-idx="' + it.index + '"' + (it.checked ? " checked" : "") + (STATE.can_write ? "" : " disabled") + '/>' +
                    '<span>' + fmtInlineMd(it.text) + '</span>' +
                  '</label>'
                ).join("")
              : ((ep.platform_links || []).map(lk =>
                  '<div class="drill-item"><a href="' + esc(lk.url || "#") + '" target="_blank" rel="noopener">' + esc(lk.label || lk.ref_id) + '</a><span class="edu-pill" style="font-size:0.62rem">' + esc(lk.link_type) + '</span></div>'
                ).join("") || '<div style="font-size:0.72rem;color:var(--ink-subtle)">No SOP checklist bound.</div>');
            drillHtml =
              '<div class="drill-panel">' +
                '<div class="drill-col"><span class="edu-card-title" style="font-size:0.73rem">Frappe Tickets</span>' + tkCol + '</div>' +
                '<div class="drill-col"><span class="edu-card-title" style="font-size:0.73rem">Cookbook SOP &amp; Links</span>' + sopCol + '</div>' +
              '</div>';
          }}

          return (
            '<div class="term-row" data-epic-row="' + esc(ep.epic_id) + '">' +
              '<div class="term-row-l" data-open-epic="' + esc(ep.epic_id) + '">' +
                '<button type="button" class="row-exp-btn" data-toggle="' + esc(ep.epic_id) + '" aria-label="Expand epic">' +
                  (hasKids ? (isExp ? "&#9662;" : "&#9656;") : "&middot;") +
                '</button>' +
                '<div class="row-text">' +
                  '<div class="row-title"><span class="st-dot ' + esc(ep.status) + '"></span><span class="row-title-txt" title="' + esc(ep.title) + '">' + esc(ep.title) + '</span>' + lockCueHtml + '</div>' +
                  '<div class="row-meta">' + metaBits + '</div>' +
                '</div>' +
              '</div>' +
              '<div class="term-row-r">' +
                gridLinesHtml +
                (hasDates
                  ? '<div class="gantt-bar status-' + esc(ep.status) + roCls + '" data-epic-id="' + esc(ep.epic_id) + '" style="left:' + leftPct.toFixed(3) + '%;width:' + widthPct.toFixed(3) + '%" title="' + esc(ep.title + ' · ' + ep.start_date + ' to ' + ep.target_end_date) + '">' +
                      '<div class="gantt-bar-fill" style="width:' + pct + '%"></div>' +
                      '<span class="gantt-bar-label">' + barLbl + '</span>' +
                      handles +
                    '</div>'
                  : '<button type="button" class="unsched-pill" data-open-epic="' + esc(ep.epic_id) + '">Unscheduled — Set dates</button>') +
              '</div>' +
            '</div>' +
            drillHtml
          );
        }}).join("");

        return (
          '<div class="list-card">' +
            '<div class="term-card-head">' +
              '<div class="term-head-l"><span class="edu-card-title" style="font-size:0.8rem">' + esc(termName) + '</span><span style="font-size:0.72rem;font-weight:500;color:var(--ink-subtle);font-variant-numeric:tabular-nums">' + list.length + (list.length === 1 ? ' Epic' : ' Epics') + '</span></div>' +
              '<div class="term-head-r">' + tickHeadHtml + '<span class="tl-today-dot" style="left:' + tl.todayPct.toFixed(3) + '%" title="Today · ' + esc(fmtShort(STATE.today)) + '"></span>' + msHeadHtml + '</div>' +
            '</div>' +
            '<div class="term-body">' + rowsHtml + '</div>' +
          '</div>'
        );
      }}).join("");

      const popEl = document.getElementById("ms-popover");
      function showMsPopover(anchorEl, items) {{
        if (!popEl || !items || !items.length) return;
        const rect = anchorEl.getBoundingClientRect();
        popEl.innerHTML = items.map(it =>
          '<div class="ms-pop-row">' +
            '<span class="ms-num">' + it.idx + '</span>' +
            '<span class="ms-pop-name">' + esc(it.name) + '</span>' +
            '<span class="ms-pop-date">' + esc(fmtShort(it.date)) + '</span>' +
          '</div>'
        ).join("");
        const cx = Math.max(150, Math.min(window.innerWidth - 170, rect.left + rect.width / 2));
        popEl.style.left = cx + "px";
        popEl.style.top = (rect.bottom + 8) + "px";
        popEl.classList.add("show");
      }}
      function hideMsPopover() {{
        if (popEl) popEl.classList.remove("show");
      }}
      function markClippedPills(root) {{
        root.querySelectorAll(".ms-pill, .sop-step-pill").forEach(pill => {{
          const txt = pill.querySelector(".ms-pill-name") || pill.querySelector("span");
          if (txt) pill.classList.toggle("is-clipped", txt.scrollWidth > txt.clientWidth + 1);
        }});
      }}
      function highlightMsIds(idList, on) {{
        idList.forEach(mid => {{
          scroller.querySelectorAll('.tl-ms-line[data-ms-id="' + mid + '"]').forEach(el => el.classList.toggle("hl", on));
          legendEl.querySelectorAll('.ms-pill[data-hl-ms="' + mid + '"]').forEach(el => el.classList.toggle("hl", on));
        }});
        scroller.querySelectorAll('.tl-ms-idx').forEach(el => {{
          const ids = (el.getAttribute("data-ms-ids") || "").split(",");
          if (idList.some(id => ids.includes(id))) el.classList.toggle("hl", on);
        }});
      }}
      scroller.querySelectorAll('.tl-ms-idx[data-ms-cluster]').forEach(blob => {{
        const items = msClusterByKey[blob.getAttribute("data-ms-cluster")] || [];
        const ids = (blob.getAttribute("data-ms-ids") || "").split(",").filter(Boolean);
        blob.addEventListener("mouseenter", () => {{ highlightMsIds(ids, true); showMsPopover(blob, items); }});
        blob.addEventListener("mouseleave", () => {{ highlightMsIds(ids, false); hideMsPopover(); }});
        blob.addEventListener("focus", () => {{ highlightMsIds(ids, true); showMsPopover(blob, items); }});
        blob.addEventListener("blur", () => {{ highlightMsIds(ids, false); hideMsPopover(); }});
      }});

      if (tl.visibleMs.length) {{
        legendEl.style.display = "grid";
        legendEl.innerHTML =
          '<span class="cite-label">Calendar</span>' +
          '<div class="ms-pills">' +
            tl.visibleMs.slice(0, 8).map(m =>
              '<span class="ms-pill" data-hl-ms="' + m.idx + '" title="' + esc(m.name + ' · ' + m.date) + '">' +
                '<span class="ms-num">' + m.idx + '</span>' +
                '<span class="ms-pill-name">' + esc(m.name) + '</span>' +
                '<span class="ms-pill-date">' + esc(fmtShort(m.date)) + '</span>' +
              '</span>'
            ).join("") +
          '</div>';
        requestAnimationFrame(() => markClippedPills(legendEl));
        legendEl.querySelectorAll("[data-hl-ms]").forEach(pill => {{
          const mid = pill.getAttribute("data-hl-ms");
          pill.addEventListener("mouseenter", () => highlightMsIds([mid], true));
          pill.addEventListener("mouseleave", () => highlightMsIds([mid], false));
        }});
      }} else {{
        legendEl.style.display = "none";
      }}

      scroller.querySelectorAll("[data-toggle]").forEach(btn => {{
        btn.addEventListener("click", ev => {{
          ev.stopPropagation();
          const eid = btn.getAttribute("data-toggle");
          if (expanded.has(eid)) expanded.delete(eid);
          else expanded.add(eid);
          renderSection();
        }});
      }});
      scroller.querySelectorAll("[data-open-epic]").forEach(el => {{
        el.addEventListener("click", () => openEpicById(el.getAttribute("data-open-epic")));
      }});
      scroller.querySelectorAll("input[data-inline-epic]").forEach(cb => {{
        cb.addEventListener("change", async () => {{
          const eid = cb.getAttribute("data-inline-epic");
          try {{
            await api("POST", "/projects-api/epics/" + encodeURIComponent(eid) + "/checklist/toggle", {{
              path: cb.getAttribute("data-chk-path"),
              index: Number(cb.getAttribute("data-chk-idx")),
              checked: cb.checked
            }});
            toast("SOP checklist synced");
            await refreshState();
          }} catch (err) {{
            toast(err.message);
            cb.checked = !cb.checked;
          }}
        }});
      }});
      scroller.querySelectorAll(".gantt-bar").forEach(bar => {{
        bar.addEventListener("pointerdown", ev => {{
          const eid = bar.getAttribute("data-epic-id");
          const ep = (STATE.epics || []).find(x => x.epic_id === eid);
          if (!ep) return;
          if (!STATE.can_write) {{ openEpicById(eid); return; }}
          const lane = bar.parentElement;
          const laneW = Math.max(200, lane.getBoundingClientRect().width);
          const pxPerDay = laneW / tl.totalDays;
          const edge = ev.target && ev.target.getAttribute ? ev.target.getAttribute("data-edge") : null;
          const startX = ev.clientX;
          const origLeftPct = parseFloat(bar.style.left) || 0;
          const origWidthPct = parseFloat(bar.style.width) || 10;
          let moved = false;

          function onMove(mv) {{
            const dx = mv.clientX - startX;
            if (Math.abs(dx) > 4) moved = true;
            if (!moved) return;
            const dPct = (dx / laneW) * 100;
            if (edge === "start") {{
              const nl = Math.max(0, Math.min(origLeftPct + origWidthPct - 3, origLeftPct + dPct));
              bar.style.left = nl.toFixed(3) + "%";
              bar.style.width = (origWidthPct - (nl - origLeftPct)).toFixed(3) + "%";
            }} else if (edge === "end") {{
              bar.style.width = Math.max(3, Math.min(100 - origLeftPct, origWidthPct + dPct)).toFixed(3) + "%";
            }} else {{
              bar.style.left = Math.max(0, Math.min(100 - origWidthPct, origLeftPct + dPct)).toFixed(3) + "%";
            }}
          }}
          async function onUp(upEv) {{
            window.removeEventListener("pointermove", onMove);
            window.removeEventListener("pointerup", onUp);
            if (!moved) {{ openEpicById(eid); return; }}
            const deltaDays = Math.round((upEv.clientX - startX) / pxPerDay);
            if (deltaDays === 0) {{ renderSection(); return; }}
            const s0 = parseIso(ep.start_date) || tl.today;
            const e0 = parseIso(ep.target_end_date) || addDays(s0, 14);
            let ns = s0, ne = e0;
            if (edge === "start") {{ ns = addDays(s0, deltaDays); if (ns > ne) ns = ne; }}
            else if (edge === "end") {{ ne = addDays(e0, deltaDays); if (ne < ns) ne = ns; }}
            else {{ ns = addDays(s0, deltaDays); ne = addDays(e0, deltaDays); }}
            try {{
              await api("PATCH", "/projects-api/epics/" + encodeURIComponent(eid) + "/schedule", {{
                start_date: fmtIso(ns),
                target_end_date: fmtIso(ne)
              }});
              toast("Schedule updated");
              await refreshState();
            }} catch (err) {{
              toast(err.message);
              renderSection();
            }}
          }}
          window.addEventListener("pointermove", onMove);
          window.addEventListener("pointerup", onUp);
        }});
      }});
    }}

    function renderGroupedList(epics, mode) {{
      const scroller = document.getElementById("stage-body");
      document.getElementById("ms-legend").style.display = "none";
      if (!epics.length) {{
        scroller.innerHTML = '<div class="list-card"><div class="empty-state">No epics match the current filters.</div></div>';
        return;
      }}
      const groups = new Map();
      epics.forEach(ep => {{
        const key = mode === "category"
          ? (CAT_LABELS[ep.work_category] || ep.work_category)
          : (mode === "initiative" ? (ep.initiative_id || "General Portfolio") : (ep.academic_term || "Unscheduled"));
        if (!groups.has(key)) groups.set(key, []);
        groups.get(key).push(ep);
      }});
      scroller.innerHTML = Array.from(groups.entries()).map(([gName, list]) =>
        '<div class="list-card">' +
          '<div class="list-section-lbl">' +
            '<span class="edu-card-title" style="font-size:0.8rem">' + esc(gName) + '</span>' +
            '<span style="font-size:0.72rem;font-weight:500;color:var(--ink-subtle);font-variant-numeric:tabular-nums">' + list.length + (list.length === 1 ? ' Epic' : ' Epics') + '</span>' +
          '</div>' +
          list.map(ep => {{
            const pct = ep.rollup ? ep.rollup.pct : 0;
            const bandLbl = (ep.derived_schedule && ep.derived_schedule.band_label) || "Unsized";
            const tCount = (ep.tickets || []).length;
            const cDone = ep.rollup ? ep.rollup.check_done : 0;
            const cTot = ep.rollup ? ep.rollup.check_total : 0;
            const pillCls = ep.status === "completed" ? "edu-pill-ok" : (ep.status === "active" ? "edu-pill-blue" : (ep.status === "on_hold" ? "edu-pill-warn" : ""));
            return (
              '<div class="epic-list-row" data-open-epic="' + esc(ep.epic_id) + '">' +
                '<div><div style="font-weight:600;color:var(--ink)">' + esc(ep.title) + '</div>' +
                '<div style="font-size:0.72rem;color:var(--ink-subtle);margin-top:2px">' + esc(ep.requesting_unit || "Institutional Research") + (ep.sop_id ? ' · ' + esc(ep.sop_id) : '') + '</div></div>' +
                '<span class="edu-pill ' + pillCls + '">' + esc(STATUS_LABELS[ep.status] || ep.status) + '</span>' +
                '<span class="edu-pill">' + esc(bandLbl) + '</span>' +
                '<span style="font-size:0.73rem;color:var(--ink-subtle)">' + esc(fmtShort(ep.start_date)) + ' &rarr; ' + esc(fmtShort(ep.target_end_date)) + '</span>' +
                '<span style="font-size:0.72rem;color:var(--ink-subtle)">' + tCount + ' tkt · ' + cDone + '/' + cTot + '</span>' +
                '<span style="font-size:0.78rem;text-align:right;font-weight:600;color:var(--ink)">' + pct + '%</span>' +
              '</div>'
            );
          }}).join("") +
        '</div>'
      ).join("");
      scroller.querySelectorAll("[data-open-epic]").forEach(el =>
        el.addEventListener("click", () => openEpicById(el.getAttribute("data-open-epic")))
      );
    }}

    function openCycleLaunchDrawer(sop, preset) {{
      destroyEpicLock();
      selectedEpicId = null;
      const pre = preset || {{}};
      const today = STATE.today || new Date().toISOString().slice(0, 10);
      const startDef = pre.start_date || today;
      const isStat = !!(sop.id && sop.id.toUpperCase().startsWith("SOP-"));
      const endDef = pre.target_end_date || fmtIso(addDays(parseIso(startDef) || new Date(), isStat ? 28 : 42));
      const termDef = pre.cycle_label || (function() {{
        const d = parseIso(startDef) || new Date();
        const m = d.getUTCMonth() + 1;
        const y = d.getUTCFullYear();
        return (m >= 8 ? "Fall " : (m >= 5 ? "Summer " : "Spring ")) + y;
      }})();
      const officeOpts = (STATE.offices || []).filter(o => o.office_id !== "all");
      const curOffice = document.getElementById("office-select").value;
      const defOffice = (curOffice && curOffice !== "all") ? curOffice : ((officeOpts[0] && officeOpts[0].office_id) || "ir");

      document.getElementById("drawer-kicker").textContent = "SOP Cycle" + (sop.id ? " · " + sop.id : "");
      document.getElementById("drawer-title").textContent = "Start SOP Cycle";
      const body = document.getElementById("drawer-body");
      const foot = document.getElementById("drawer-foot");
      body.innerHTML =
        '<div class="drawer-sec">' +
          '<div class="edu-card-title" style="font-size:0.86rem">' + esc(sop.title) + '</div>' +
          '<div style="font-size:0.75rem;color:var(--ink-subtle)">' + esc(sop.cadence || sop.brief || "") + '</div>' +
          '<div class="f-grid" style="margin-top:4px">' +
            '<div class="f-row full"><label>Cycle / Term Label</label><input id="cyc-label" value="' + esc(termDef) + '" placeholder="e.g. Fall 2026 or FY2027"/></div>' +
            '<div class="f-row"><label>Start Date</label><input type="date" id="cyc-start" value="' + esc(startDef) + '"/></div>' +
            '<div class="f-row"><label>Target End Date</label><input type="date" id="cyc-end" value="' + esc(endDef) + '"/></div>' +
            '<div class="f-row full"><label>Owner Office</label><select id="cyc-office">' +
              officeOpts.map(o => '<option value="' + esc(o.office_id) + '"' + (o.office_id === defOffice ? " selected" : "") + '>' + esc(o.display_name) + '</option>').join("") +
            '</select></div>' +
          '</div>' +
          '<label class="chk-item" style="margin-top:4px">' +
            '<input type="checkbox" id="cyc-frappe" checked/>' +
            '<span>Create linked Frappe / Kanban tracking ticket in <strong>' + esc(sop.frappe_queue || "ir-core-analytics") + '</strong>' + (STATE.frappe_connected ? '' : ' (auto-skips while Frappe is in Local Mode)') + '</span>' +
          '</label>' +
        '</div>' +
        '<div class="drawer-sec">' +
          '<div class="edu-card-title" style="font-size:0.78rem">Checklist Preview (' + (sop.step_count || (sop.steps || []).length) + ' steps)</div>' +
          (sop.steps || []).map(st =>
            '<div style="font-size:0.75rem;color:var(--ink-muted);padding:3px 0;border-bottom:1px solid var(--border-soft)">' +
              '<strong>' + esc(st.step_id) + '</strong> · ' + esc(stripInlineMd(st.title)) +
            '</div>'
          ).join("") +
        '</div>';
      foot.innerHTML =
        '<div>' + (sop.cookbook_url ? '<a class="edu-btn edu-btn-quiet edu-btn-sm" style="text-decoration:none" href="' + esc(sop.cookbook_url) + '" target="_blank" rel="noopener">Open Runbook &nearr;</a>' : '') + '</div>' +
        '<div style="display:flex;gap:8px"><button type="button" class="edu-btn edu-btn-quiet" id="btn-cancel-cycle">Cancel</button><button type="button" class="edu-btn edu-btn-primary" id="btn-launch-cycle">Launch Cycle</button></div>';
      document.getElementById("btn-cancel-cycle").addEventListener("click", closeDrawer);

      document.getElementById("btn-launch-cycle").addEventListener("click", async () => {{
        const cLabel = document.getElementById("cyc-label").value.trim();
        if (!cLabel) {{ toast("Cycle / Term label is required"); return; }}
        try {{
          const res = await api("POST", "/projects-api/epics/from-sop", {{
            sop_id: sop.id || "",
            cookbook_path: sop.output_path || "",
            title: sop.title || "",
            cycle_label: cLabel,
            academic_term: cLabel,
            owner_office: document.getElementById("cyc-office").value,
            start_date: document.getElementById("cyc-start").value,
            target_end_date: document.getElementById("cyc-end").value,
            spawn_frappe_ticket: document.getElementById("cyc-frappe").checked
          }});
          selectedEpicId = res.epic.epic_id;
          toast(res.already_exists ? "Cycle already exists — opened existing Epic" : ("Launched cycle" + (res.frappe_synced ? " + Frappe ticket #" + res.ticket_id : "")));
          await refreshState();
        }} catch (err) {{ toast(err.message); }}
      }});
      document.getElementById("drawer-scrim").classList.add("open");
      document.getElementById("epic-drawer").classList.add("open");
      const dsEl = document.getElementById("drawer-scroll");
      if (dsEl) dsEl.scrollTop = 0;
      requestAnimationFrame(syncScrollChevrons);
    }}

    function renderSopCycles() {{
      const scroller = document.getElementById("stage-body");
      document.getElementById("ms-legend").style.display = "none";
      const sops = STATE.sop_catalog || [];
      if (!sops.length) {{
        scroller.innerHTML = '<div class="list-card"><div class="empty-state">No SOP specifications or Cookbook checklists found.</div></div>';
        return;
      }}

      scroller.innerHTML = sops.map((sop, idx) => {{
        const linkedEpics = (STATE.epics || []).filter(e =>
          (sop.id && (e.sop_id || "").toUpperCase() === sop.id.toUpperCase()) ||
          (sop.output_path && (e.cookbook_pages || []).some(p => p.path === sop.output_path))
        );
        const badgeTxt = sop.source === "cookbook_custom" ? "Campus Checklist" : (sop.id || "SOP");
        return (
          '<div class="list-card">' +
            '<div class="list-section-lbl">' +
              '<span style="display:flex;align-items:center;gap:8px;font-size:0.75rem;color:var(--ink-subtle)">' +
                '<span class="edu-pill">' + esc(badgeTxt) + '</span>' +
                '<span>' + esc(sop.frappe_queue || "ir-core-analytics") + ' · ' + (sop.step_count || (sop.steps || []).length) + ' steps</span>' +
              '</span>' +
              '<div style="display:flex;align-items:center;gap:6px">' +
                (sop.cookbook_url ? '<a class="edu-btn edu-btn-quiet edu-btn-sm" style="text-decoration:none" href="' + esc(sop.cookbook_url) + '" target="_blank" rel="noopener">Runbook &nearr;</a>' : '') +
                (STATE.can_write ? '<button type="button" class="edu-btn edu-btn-primary edu-btn-sm" data-launch-sop="' + idx + '">+ Start Cycle</button>' : '<span class="edu-pill">View only</span>') +
              '</div>' +
            '</div>' +
            '<div style="padding:14px 16px;display:flex;flex-direction:column;gap:8px">' +
              '<div class="edu-card-title" style="font-size:0.88rem">' + esc(sop.title) + '</div>' +
              '<div style="font-size:0.78rem;color:var(--ink-muted)">' + esc(sop.brief) + '</div>' +
              '<div class="sop-step-grid">' +
                (sop.steps || []).map(st => '<span class="sop-step-pill" title="' + esc(stripInlineMd(st.step_id + ' · ' + st.title)) + '"><span>' + esc(stripInlineMd(st.step_id + ' · ' + st.title)) + '</span></span>').join("") +
              '</div>' +
              (linkedEpics.length
                ? '<div style="margin-top:6px;padding-top:9px;border-top:1px solid var(--border-soft);display:flex;flex-wrap:wrap;gap:6px;align-items:center"><span class="kpi-lbl" style="margin-right:4px">Cycles</span>' +
                    linkedEpics.map(ep =>
                      '<button type="button" class="edu-chip' + (ep.status === "active" ? " active" : "") + '" data-open-epic="' + esc(ep.epic_id) + '">' +
                        '<span class="st-dot ' + esc(ep.status) + '" style="margin-right:5px"></span>' +
                        esc(ep.title) + ' · ' + (ep.rollup ? ep.rollup.pct : 0) + '%' +
                        ((ep.tickets || []).length ? ' · ' + ep.tickets.length + ' tkt' : '') +
                      '</button>'
                    ).join("") +
                  '</div>'
                : '') +
            '</div>' +
          '</div>'
        );
      }}).join("");

      scroller.querySelectorAll("[data-launch-sop]").forEach(btn =>
        btn.addEventListener("click", () => {{
          const sop = sops[Number(btn.getAttribute("data-launch-sop"))];
          if (sop) openCycleLaunchDrawer(sop, {{}});
        }})
      );
      scroller.querySelectorAll("[data-open-epic]").forEach(btn =>
        btn.addEventListener("click", () => openEpicById(btn.getAttribute("data-open-epic")))
      );
      requestAnimationFrame(() => {{
        scroller.querySelectorAll(".sop-step-pill").forEach(pill => {{
          const sp = pill.querySelector("span");
          if (sp) pill.classList.toggle("is-clipped", sp.scrollWidth > sp.clientWidth + 1);
        }});
      }});
    }}

    function renderWorkReport() {{
      const scroller = document.getElementById("stage-body");
      document.getElementById("ms-legend").style.display = "none";
      const wr = STATE.work_report || {{}};
      const fl = wr.frappe_flow || {{}};
      const catRows = Object.entries(wr.fte_share_by_category || {{}});
      const totalFte = catRows.reduce((a, [, v]) => a + Number(v || 0), 0) || 1;
      const unitRows = Object.entries(wr.tickets_by_requesting_unit || {{}});
      const cals = wr.band_calibration || [];
      const office = document.getElementById("office-select").value || "all";

      const TTM_LABELS = {{
        flow_derived: "Flow-derived",
        coarse_fte_blocks: "FTE blocks",
        explicit_hours: "Explicit hours"
      }};
      const sizedN = fl.sized_ticket_count || 0;
      const unsizedN = fl.unsized_ticket_count || 0;
      const totalSizedDenom = sizedN + unsizedN;
      const ttmLabel = TTM_LABELS[wr.time_tracking_mode || "flow_derived"] || "Flow-derived";
      const winEpics = unitRows.reduce((a, [, c]) => a + Number(c || 0), 0);
      const totalHrs = (STATE.epics || []).reduce((a, e) => a + Number(e.hours_logged || 0), 0);
      const hrsNote = wr.time_tracking_mode === "explicit_hours" ? (" · " + totalHrs.toFixed(1) + "h logged") : "";
      const tktOpen = fl.tickets_opened || 0;
      const tktClosed = fl.tickets_closed || 0;
      const tktBadge = tktOpen > 0
        ? ('<span class="edu-pill">' + tktClosed + '/' + tktOpen + ' tickets closed' + (fl.sla_attainment_pct != null ? (' · ' + fl.sla_attainment_pct + '% SLA') : '') + '</span>')
        : '';

      scroller.innerHTML =
        '<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:12px">' +
          '<div style="font-size:0.78rem;font-weight:600;color:var(--ink)">' + esc(wr.period_label || "Current Term") + '</div>' +
          '<div style="display:flex;align-items:center;gap:8px">' +
            '<a class="edu-btn edu-btn-quiet edu-btn-sm" style="text-decoration:none" href="/projects-api/work-report.csv?window=' + encodeURIComponent(reportWindow) + '&office=' + encodeURIComponent(office) + '">Export CSV</a>' +
            '<a class="edu-btn edu-btn-quiet edu-btn-sm" style="text-decoration:none" href="/projects-api/export">Snapshot JSON</a>' +
            '<div class="edu-seg" id="report-win-seg">' +
              '<button type="button" data-win="monthly"' + (reportWindow === "monthly" ? ' class="on"' : '') + '>Month</button>' +
              '<button type="button" data-win="academic_term"' + (reportWindow === "academic_term" ? ' class="on"' : '') + '>Term</button>' +
              '<button type="button" data-win="quarterly"' + (reportWindow === "quarterly" ? ' class="on"' : '') + '>Fiscal Qtr</button>' +
              '<button type="button" data-win="fiscal_year"' + (reportWindow === "fiscal_year" ? ' class="on"' : '') + '>Fiscal Year</button>' +
            '</div>' +
          '</div>' +
        '</div>' +
        '<div class="kpi-row">' +
          '<div class="edu-stat-card"><div class="edu-stat-lbl">Epics</div><div class="edu-stat-val"><span class="edu-stat-num">' + winEpics + '</span></div><div class="edu-stat-sub">' + (wr.completed_epics || 0) + ' completed · ' + esc(ttmLabel) + hrsNote + '</div></div>' +
          '<div class="edu-stat-card"><div class="edu-stat-lbl">Active Flow</div><div class="edu-stat-val"><span class="edu-stat-num">' + (fl.median_active_business_days || 0) + '</span><span class="edu-stat-unit">d</span></div><div class="edu-stat-sub">Median active · P85 ' + (fl.p85_active_business_days || 0) + 'd</div></div>' +
          '<div class="edu-stat-card"><div class="edu-stat-lbl">Wait (On Hold)</div><div class="edu-stat-val"><span class="edu-stat-num">' + (fl.median_wait_on_hold_days || 0) + '</span><span class="edu-stat-unit">d</span></div><div class="edu-stat-sub">Median hold · P85 ' + (fl.p85_wait_on_hold_days || 0) + 'd</div></div>' +
          '<div class="edu-stat-card"><div class="edu-stat-lbl">Opt-In Sizing</div><div class="edu-stat-val"><span class="edu-stat-num">' + sizedN + '</span><span class="edu-stat-unit">/ ' + totalSizedDenom + '</span></div><div class="edu-stat-sub">' + unsizedN + ' unsized</div></div>' +
        '</div>' +
        '<div class="two-col">' +
          '<div class="panel-card">' +
            '<h3 class="card-h"><span>FTE Allocation by Category</span><span class="edu-pill">' + totalFte.toFixed(2) + ' FTE</span></h3>' +
            (catRows.length ? catRows.map(([k, v]) => {{
              const pct = Math.round((Number(v) / totalFte) * 100);
              return '<div style="margin-bottom:9px"><div style="display:flex;justify-content:space-between;font-size:0.76rem"><span>' + esc(CAT_LABELS[k] || k) + '</span><span>' + Number(v).toFixed(2) + ' FTE (' + pct + '%)</span></div><div class="bar-track"><div class="bar-fill" style="width:' + pct + '%"></div></div></div>';
            }}).join("") : '<div style="font-size:0.76rem;color:var(--ink-subtle)">No active FTE allocations.</div>') +
            '<h3 class="card-h" style="margin-top:16px"><span>Work by Requesting Unit</span>' + tktBadge + '</h3>' +
            '<table class="data-tbl"><thead><tr><th>Unit</th><th>Epics</th></tr></thead><tbody>' +
              (unitRows.length ? unitRows.map(([u, c]) => '<tr><td>' + esc(u) + '</td><td>' + c + '</td></tr>').join("") : '<tr><td colspan="2">No unit data.</td></tr>') +
            '</tbody></table>' +
          '</div>' +
          '<div class="panel-card">' +
            '<h3 class="card-h"><span>Effort Band Calibration</span><span class="edu-pill">System calibration</span></h3>' +
            '<table class="data-tbl"><thead><tr><th>Band</th><th>Target</th><th>Obs. Med</th><th>Obs. P85</th><th>Items</th></tr></thead><tbody>' +
              cals.map(c => {{
                const tgt = c.target_min_days === c.target_max_days ? (c.target_min_days + 'd') : (c.target_min_days + '-' + c.target_max_days + 'd');
                return '<tr><td><strong>' + esc(c.band) + '</strong></td><td>' + tgt + '</td><td>' + c.observed_median_active_days + 'd</td><td>' + c.observed_p85_active_days + 'd</td><td>' + c.sized_item_count + '</td></tr>';
              }}).join("") +
            '</tbody></table>' +
          '</div>' +
        '</div>' +
        '<div style="font-size:0.71rem;color:var(--ink-subtle);margin-top:10px;padding:0 2px">Aggregated by office, category, and requesting unit (buckets &lt; ' + (wr.small_bucket_threshold || 3) + ' grouped, no individual rankings).</div>';

      scroller.querySelectorAll("#report-win-seg button").forEach(btn =>
        btn.addEventListener("click", async () => {{
          reportWindow = btn.getAttribute("data-win");
          try {{
            STATE.work_report = await api("GET", "/projects-api/work-report?window=" + encodeURIComponent(reportWindow) + "&office=" + encodeURIComponent(office));
            renderWorkReport();
          }} catch (err) {{ toast(err.message); }}
        }})
      );
    }}

    function renderScales() {{
      const scroller = document.getElementById("stage-body");
      document.getElementById("ms-legend").style.display = "none";
      const scale = (STATE.scales || [])[0] || {{ scale_id: "default", mode: "banded", time_tracking_mode: "flow_derived", coordination_buffers: {{ internal_days: 0, cross_office_days: 10, external_vendor_days: 15 }}, bands: [] }};
      const dis = STATE.can_admin ? "" : " disabled";
      let draftBands = (scale.bands || []).map(b => ({{
        band: b.band || "",
        unit: b.unit || "days",
        min_value: Number(b.min_value ?? 1),
        max_value: Number(b.max_value ?? 1),
        default_value: Number(b.default_value ?? 1),
        tags: Array.isArray(b.tags) ? b.tags.slice() : []
      }}));

      function drawBandsTable() {{
        const tb = document.getElementById("sc-bands-body");
        if (!tb) return;
        tb.innerHTML = draftBands.map((b, i) =>
          '<tr data-bidx="' + i + '">' +
            '<td><input class="edu-field" style="width:74px" data-bf="band" value="' + esc(b.band) + '"' + dis + '/></td>' +
            '<td><select class="edu-field" data-bf="unit"' + dis + '>' +
              ["hours","days","weeks","terms"].map(u => '<option value="' + u + '"' + (b.unit === u ? " selected" : "") + '>' + u + '</option>').join("") +
            '</select></td>' +
            '<td><input class="edu-field" style="width:68px" type="number" step="0.5" min="0.25" data-bf="min_value" value="' + esc(b.min_value) + '"' + dis + '/></td>' +
            '<td><input class="edu-field" style="width:68px" type="number" step="0.5" min="0.25" data-bf="max_value" value="' + esc(b.max_value) + '"' + dis + '/></td>' +
            '<td><input class="edu-field" style="width:68px" type="number" step="0.5" min="0.25" data-bf="default_value" value="' + esc(b.default_value) + '"' + dis + '/></td>' +
            '<td><div class="edu-tag-box" data-band-tags="' + i + '"></div></td>' +
            (STATE.can_admin ? '<td style="width:28px;text-align:right"><button type="button" class="detach-btn" data-rm-band="' + i + '" title="Remove band" aria-label="Remove band">&times;</button></td>' : '') +
          '</tr>'
        ).join("");
        tb.querySelectorAll("[data-band-tags]").forEach(box => {{
          const rowIdx = Number(box.getAttribute("data-band-tags"));
          mountTagInput(box, draftBands[rowIdx].tags, {{
            readOnly: !STATE.can_admin,
            placeholder: "Add tag...",
            onChange: next => {{ draftBands[rowIdx].tags = next; }}
          }});
        }});
        tb.querySelectorAll("[data-bf]").forEach(el => {{
          const sync = () => {{
            const rowIdx = Number(el.closest("tr").getAttribute("data-bidx"));
            const f = el.getAttribute("data-bf");
            draftBands[rowIdx][f] = (f === "min_value" || f === "max_value" || f === "default_value") ? Number(el.value || 0) : el.value;
          }};
          el.addEventListener("input", sync);
          el.addEventListener("change", sync);
        }});
        tb.querySelectorAll("[data-rm-band]").forEach(btn => {{
          btn.addEventListener("click", () => {{
            const idx = Number(btn.getAttribute("data-rm-band"));
            if (draftBands.length <= 1) {{ toast("Keep at least one effort band"); return; }}
            draftBands.splice(idx, 1);
            drawBandsTable();
          }});
        }});
      }}

      scroller.innerHTML =
        '<div class="panel-card">' +
          '<h3 class="card-h"><span>Effort Scale &amp; Time Tracking</span>' +
            (STATE.can_admin
              ? '<div style="display:flex;gap:6px"><button type="button" class="edu-btn edu-btn-quiet edu-btn-sm" id="btn-add-band">+ Add Band</button><button type="button" class="edu-btn edu-btn-primary edu-btn-sm" id="btn-save-scale">Save Scale</button></div>'
              : '<span class="edu-pill">Admin editable</span>') +
          '</h3>' +
          '<div class="f-grid" style="margin-bottom:14px">' +
            '<div class="f-row"><label>Sizing Mode</label><select id="sc-mode"' + dis + '>' +
              '<option value="banded"' + (scale.mode === "banded" ? " selected" : "") + '>Banded (Opt-In)</option>' +
              '<option value="none"' + (scale.mode === "none" ? " selected" : "") + '>Dates Only (None)</option>' +
              '<option value="custom"' + (scale.mode === "custom" ? " selected" : "") + '>Custom</option>' +
            '</select></div>' +
            '<div class="f-row"><label>Time Tracking Mode</label><select id="sc-ttm"' + dis + '>' +
              '<option value="flow_derived"' + (scale.time_tracking_mode === "flow_derived" ? " selected" : "") + '>Flow-Derived (Zero Timesheets)</option>' +
              '<option value="coarse_fte_blocks"' + (scale.time_tracking_mode === "coarse_fte_blocks" ? " selected" : "") + '>Coarse % FTE Blocks</option>' +
              '<option value="explicit_hours"' + (scale.time_tracking_mode === "explicit_hours" ? " selected" : "") + '>Explicit Hours</option>' +
            '</select></div>' +
            '<div class="f-row"><label>Cross-Office Buffer (business days)</label><input type="number" id="sc-buf-cross" min="0" max="60" value="' + (scale.coordination_buffers ? scale.coordination_buffers.cross_office_days : 10) + '"' + dis + '/></div>' +
            '<div class="f-row"><label>External / Vendor Buffer (business days)</label><input type="number" id="sc-buf-ext" min="0" max="90" value="' + (scale.coordination_buffers ? scale.coordination_buffers.external_vendor_days : 15) + '"' + dis + '/></div>' +
          '</div>' +
          '<table class="data-tbl"><thead><tr><th>Band</th><th>Unit</th><th>Min</th><th>Max</th><th>Default</th><th>Tags</th>' + (STATE.can_admin ? '<th></th>' : '') + '</tr></thead><tbody id="sc-bands-body"></tbody></table>' +
        '</div>';

      drawBandsTable();
      const addBandBtn = document.getElementById("btn-add-band");
      if (addBandBtn) {{
        addBandBtn.addEventListener("click", () => {{
          draftBands.push({{ band: "XL", unit: "weeks", min_value: 4, max_value: 6, default_value: 5, tags: ["multi-term"] }});
          drawBandsTable();
        }});
      }}
      const saveBtn = document.getElementById("btn-save-scale");
      if (saveBtn) {{
        saveBtn.addEventListener("click", async () => {{
          const bandsOut = draftBands.map(b => ({{
            band: String(b.band || "").trim(),
            unit: b.unit || "days",
            min_value: Number(b.min_value),
            max_value: Number(b.max_value),
            default_value: Number(b.default_value),
            tags: Array.isArray(b.tags) ? b.tags.filter(Boolean) : String(b.tags || "").split(",").map(s => s.trim()).filter(Boolean)
          }}));
          for (const b of bandsOut) {{
            if (!b.band) {{ toast("Every effort band needs a label"); return; }}
            if (b.min_value > b.max_value || b.default_value < b.min_value || b.default_value > b.max_value) {{
              toast("Band " + b.band + ": Default must sit between Min and Max");
              return;
            }}
          }}
          const updated = Object.assign({{}}, scale, {{
            mode: document.getElementById("sc-mode").value,
            time_tracking_mode: document.getElementById("sc-ttm").value,
            bands: bandsOut,
            coordination_buffers: {{
              internal_days: (scale.coordination_buffers && scale.coordination_buffers.internal_days) || 0,
              cross_office_days: Number(document.getElementById("sc-buf-cross").value || 10),
              external_vendor_days: Number(document.getElementById("sc-buf-ext").value || 15)
            }}
          }});
          delete updated.band_labels;
          delete updated.updated_by;
          delete updated.updated_at_utc;
          try {{
            await api("PUT", "/projects-api/scales/" + encodeURIComponent(scale.scale_id || "default"), updated);
            toast("Effort scale saved");
            await refreshState();
          }} catch (err) {{ toast(err.message); }}
        }});
      }}
    }}

    function renderSection() {{
      const metaMap = {{
        roadmap: ["Planning", "Roadmap"],
        sops: ["Planning", "SOP Cycles"],
        report: ["Insights", "Work Report"],
        scales: ["Insights", "Effort Scales"]
      }};
      const [kicker, heading] = metaMap[activeSection] || ["Projects", "Roadmap"];
      document.getElementById("va-kicker").textContent = kicker;
      document.getElementById("va-heading").textContent = heading;
      document.getElementById("roadmap-subbar").style.display = activeSection === "roadmap" ? "flex" : "none";
      document.getElementById("timeline-zoom-wrap").style.display = (activeSection === "roadmap" && roadmapSub === "timeline") ? "flex" : "none";
      document.getElementById("filter-bar").style.display = activeSection === "roadmap" ? "flex" : "none";
      const vaAct = document.getElementById("va-actions");
      if (vaAct) vaAct.style.display = activeSection === "roadmap" ? "flex" : "none";

      if (activeSection === "roadmap") {{
        const list = filteredEpics();
        if (roadmapSub === "timeline") renderTermCardTimeline(list);
        else renderGroupedList(list, roadmapSub);
      }} else if (activeSection === "sops") {{
        renderSopCycles();
      }} else if (activeSection === "report") {{
        renderWorkReport();
      }} else {{
        renderScales();
      }}
      requestAnimationFrame(syncScrollChevrons);
    }}

    function openEpicById(eid) {{
      const ep = (STATE.epics || []).find(x => x.epic_id === eid);
      if (!ep) return;
      if (selectedEpicId !== eid) createEpicLockController(ep);
      selectedEpicId = eid;
      renderDrawer(ep, false);
      document.getElementById("drawer-scrim").classList.add("open");
      document.getElementById("epic-drawer").classList.add("open");
      const dsEl = document.getElementById("drawer-scroll");
      if (dsEl) dsEl.scrollTop = 0;
      requestAnimationFrame(syncScrollChevrons);
    }}
    function openNewEpicDrawer() {{
      destroyEpicLock();
      selectedEpicId = null;
      const today = STATE.today || new Date().toISOString().slice(0, 10);
      const endD = fmtIso(addDays(parseIso(today) || new Date(), 21));
      renderDrawer({{
        epic_id: "", title: "", description: "", work_category: "strategic_project",
        owner_office: (document.getElementById("office-select").value === "all" ? "ir" : document.getElementById("office-select").value) || "ir",
        requesting_unit: "", initiative_id: "", academic_term: "", effort_band: "",
        tags: ["ad-hoc"], epic_fte: 0.5, coordination_tier: "internal",
        start_date: today, target_end_date: endD, status: "planned",
        depends_on: [], tickets: [], cookbook_pages: [], platform_links: [],
        rollup: {{ pct: 0, completed: 0, total: 0 }}
      }}, true);
      document.getElementById("drawer-scrim").classList.add("open");
      document.getElementById("epic-drawer").classList.add("open");
      const dsEl = document.getElementById("drawer-scroll");
      if (dsEl) dsEl.scrollTop = 0;
      requestAnimationFrame(syncScrollChevrons);
    }}
    function closeDrawer() {{
      selectedEpicId = null;
      document.getElementById("drawer-scrim").classList.remove("open");
      document.getElementById("epic-drawer").classList.remove("open");
      destroyEpicLock();
    }}

    function renderDrawer(ep, isNew) {{
      document.getElementById("drawer-kicker").textContent = isNew
        ? "New Epic"
        : ("Epic · " + (CAT_LABELS[ep.work_category] || ep.work_category || "Planning") + (ep.academic_term ? " · " + ep.academic_term : ""));
      document.getElementById("drawer-title").textContent = isNew ? "New Epic" : ep.title;
      const lockedByOther = !isNew ? otherLock(ep) : null;
      const ro = !STATE.can_write || !!lockedByOther;
      const dis = ro ? " disabled" : "";
      if (lockedByOther) {{
        drawerLockBanner = {{
          html: "Being edited by <strong>" + esc(lockedByOther.holder) + "</strong>",
          actions: STATE.can_admin ? [{{
            label: "Take over",
            onClick: async () => {{
              const ctrl = activeLockCtrl || createEpicLockController(ep);
              if (!ctrl) return;
              const res = await ctrl.forceAcquire();
              if (res && res.acquired) {{ toast("Ready to edit"); await refreshState(); }}
            }}
          }}] : []
        }};
      }}
      const scale = (STATE.scales || [])[0] || {{ bands: [] }};
      const otherEpics = (STATE.epics || []).filter(x => x.epic_id !== ep.epic_id);
      const ds = ep.derived_schedule || {{}};

      const ticketsHtml = (ep.tickets || []).map(tk =>
        '<div class="link-row">' +
          '<div style="min-width:0;flex:1;overflow:hidden">' +
            renderTicketTitleHtml(tk) +
          '</div>' +
          '<div style="display:flex;align-items:center;gap:5px;flex-shrink:0">' +
            '<span class="edu-pill ' + ticketStatusPillCls(tk) + '">' + esc(tk.status) + '</span>' +
            (tk.kanban_url ? '<a href="' + esc(tk.kanban_url) + '" target="_blank" rel="noopener" style="font-size:0.68rem;color:var(--brand)">Kanban</a>' : '') +
            ((!ro && tk.link_id) ? '<button type="button" class="detach-btn" data-detach-link="' + esc(tk.link_id) + '" title="Detach ticket" aria-label="Detach ticket">&times;</button>' : '') +
          '</div>' +
        '</div>'
      ).join("") || '<div style="font-size:0.74rem;color:var(--ink-subtle)">No linked tickets yet.</div>';

      const cbHtml = (ep.cookbook_pages || []).map(pg =>
        '<div style="margin-bottom:8px">' +
          '<div style="display:flex;justify-content:space-between;align-items:center;gap:6px;font-size:0.75rem;margin-bottom:4px">' +
            '<a class="cb-page-link" href="' + esc(pg.url) + '" target="_blank" rel="noopener">' + esc(pg.label) + '</a>' +
            '<div style="display:flex;align-items:center;gap:5px;flex-shrink:0">' +
              (pg.missing ? '<span class="edu-pill edu-pill-warn">Page moved</span>' : '<span class="edu-pill edu-pill-ok">' + pg.done + '/' + pg.total + '</span>') +
              ((!ro && pg.link_id) ? '<button type="button" class="detach-btn" data-detach-link="' + esc(pg.link_id) + '" title="Unbind Cookbook page" aria-label="Unbind Cookbook page">&times;</button>' : '') +
            '</div>' +
          '</div>' +
          (pg.items || []).map(it =>
            '<label class="chk-item' + (it.checked ? ' done' : '') + '">' +
              '<input type="checkbox" data-chk-path="' + esc(pg.path) + '" data-chk-idx="' + it.index + '"' + (it.checked ? ' checked' : '') + dis + '/>' +
              '<span>' + fmtInlineMd(it.text) + '</span>' +
            '</label>'
          ).join("") +
        '</div>'
      ).join("") || '<div style="font-size:0.74rem;color:var(--ink-subtle)">No Cookbook SOP checklist bound yet.</div>';

      const linksHtml = (ep.platform_links || []).map(lk =>
        '<div class="link-row">' +
          '<a href="' + esc(lk.url || "#") + '" target="_blank" rel="noopener" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">' + esc(lk.label || lk.ref_id) + '</a>' +
          '<div style="display:flex;align-items:center;gap:5px;flex-shrink:0">' +
            '<span class="edu-pill">' + esc(lk.link_type) + '</span>' +
            ((!ro && lk.link_id) ? '<button type="button" class="detach-btn" data-detach-link="' + esc(lk.link_id) + '" title="Remove link" aria-label="Remove link">&times;</button>' : '') +
          '</div>' +
        '</div>'
      ).join("") || '<div style="font-size:0.74rem;color:var(--ink-subtle)">No platform links attached.</div>';

      const isStatutoryPerm = ep.retention_class === "statutory_permanent";
      const curDeps = Array.isArray(ep.depends_on) ? ep.depends_on.slice() : [];
      const officeOpts = (STATE.offices || []).filter(o => o.office_id !== "all");

      const body = document.getElementById("drawer-body");
      body.innerHTML =
        '<div id="drawer-lock-slot"></div>' +
        '<div class="drawer-sec">' +
          '<div style="display:flex;justify-content:space-between;align-items:center"><span class="edu-card-title" style="font-size:0.78rem">Overview &amp; Schedule</span><span style="font-size:0.72rem;color:var(--ink-subtle);font-variant-numeric:tabular-nums">' + (ep.rollup ? ep.rollup.pct : 0) + '% complete</span></div>' +
          '<div class="f-grid">' +
            '<div class="f-row full"><label>Title</label><input id="ed-title" value="' + esc(ep.title) + '"' + dis + '/></div>' +
            '<div class="f-row"><label>Status</label><select id="ed-status"' + dis + '>' +
              ["planned","active","on_hold","completed","archived"].map(s => '<option value="' + s + '"' + (ep.status === s ? " selected" : "") + '>' + STATUS_LABELS[s] + '</option>').join("") +
            '</select></div>' +
            '<div class="f-row"><label>Category</label><select id="ed-cat"' + dis + '>' +
              Object.entries(CAT_LABELS).map(([k, v]) => '<option value="' + k + '"' + (ep.work_category === k ? " selected" : "") + '>' + v + '</option>').join("") +
            '</select></div>' +
            '<div class="f-row"><label>Start Date</label><input type="date" id="ed-start" value="' + esc(ep.start_date) + '"' + dis + '/></div>' +
            '<div class="f-row"><label>Target End Date</label><input type="date" id="ed-end" value="' + esc(ep.target_end_date) + '"' + dis + '/></div>' +
            (scale.mode === "none" ? '' :
              '<div class="f-row"><label>Effort Band (Opt-In)</label><select id="ed-band"' + dis + '>' +
                '<option value="">Unsized</option>' +
                (scale.bands || []).map(b => '<option value="' + esc(b.band) + '"' + (ep.effort_band === b.band ? " selected" : "") + '>' + esc((scale.band_labels && scale.band_labels[b.band]) || b.band) + '</option>').join("") +
              '</select></div>') +
            '<div class="f-row"><label>Allocated FTE</label><input type="number" step="0.1" min="0.1" max="20" id="ed-fte" value="' + esc(ep.epic_fte || 0.5) + '"' + dis + '/></div>' +
            (scale.time_tracking_mode === "explicit_hours"
              ? '<div class="f-row"><label>Hours Logged</label><input type="number" step="0.5" min="0" max="5000" id="ed-hours" value="' + esc(ep.hours_logged || 0) + '"' + dis + '/></div>'
              : '') +
            '<div class="f-row"><label>Coordination Buffer</label><select id="ed-coord"' + dis + '>' +
              '<option value="internal"' + (ep.coordination_tier === "internal" ? " selected" : "") + '>Internal (+0d)</option>' +
              '<option value="cross_office"' + (ep.coordination_tier === "cross_office" ? " selected" : "") + '>Cross-Office</option>' +
              '<option value="external_vendor"' + (ep.coordination_tier === "external_vendor" ? " selected" : "") + '>External / Vendor</option>' +
            '</select></div>' +
            '<div class="f-row"><label>Term</label><input id="ed-term" value="' + esc(ep.academic_term) + '" placeholder="e.g. Fall 2026"' + dis + '/></div>' +
            '<div class="f-row"><label>Office</label><select id="ed-office"' + dis + '>' +
              officeOpts.map(o => '<option value="' + esc(o.office_id) + '"' + ((ep.owner_office || "ir") === o.office_id ? " selected" : "") + '>' + esc(o.display_name) + '</option>').join("") +
            '</select></div>' +
            '<div class="f-row"><label>Initiative (Optional)</label><input id="ed-init" value="' + esc(ep.initiative_id || "") + '" placeholder="e.g. Student Success 2028"' + dis + '/></div>' +
            '<div class="f-row full"><label>Requesting Unit</label><input id="ed-unit" value="' + esc(ep.requesting_unit) + '"' + dis + '/></div>' +
            '<div class="f-row full"><label>Tags</label><div class="edu-tag-box" id="ed-tags-box"></div></div>' +
            '<div class="f-row full"><label>Blocked By (Dependencies)</label>' +
              '<div id="ed-deps-pills" style="display:flex;flex-wrap:wrap;gap:5px;margin-bottom:5px">' +
                curDeps.map(did => {{
                  const o = otherEpics.find(x => x.epic_id === did);
                  return '<span class="edu-pill" data-dep-chip="' + esc(did) + '">' + esc(o ? o.title : did) + (ro ? '' : ' <button type="button" class="detach-btn" style="width:14px;height:14px" data-rm-dep="' + esc(did) + '">&times;</button>') + '</span>';
                }}).join("") +
              '</div>' +
              (ro ? '' : '<select id="ed-dep-add"><option value="">+ Add prerequisite epic...</option>' +
                otherEpics.filter(o => !curDeps.includes(o.epic_id)).map(o => '<option value="' + esc(o.epic_id) + '">' + esc(o.title) + '</option>').join("") +
              '</select>') +
            '</div>' +
            '<div class="f-row full"><label>Notes</label><textarea id="ed-desc" rows="5" style="min-height:96px;line-height:1.48;resize:vertical"' + dis + '>' + esc(ep.description) + '</textarea></div>' +
          '</div>' +
          (ds.total_business_days ? '<div style="font-size:0.72rem;color:var(--ink-subtle)">Derived schedule: ' + ds.active_days + 'd active + ' + ds.buffer_days + 'd buffer' + (ds.projected_end_date ? ' &rarr; ' + ds.projected_end_date : '') + '</div>' : '') +
        '</div>' +
        (isNew ? '' :
          '<div class="drawer-sec">' +
            '<div style="display:flex;justify-content:space-between;align-items:center"><span class="edu-card-title" style="font-size:0.78rem">Linked Tickets (Frappe)</span><span style="font-size:0.72rem;color:var(--ink-subtle);font-variant-numeric:tabular-nums">' + (ep.tickets || []).length + '</span></div>' +
            ticketsHtml +
            (ro ? '' : '<div style="display:flex;gap:6px;margin-top:4px;min-width:0">' +
              '<input id="new-tkt-subj" class="edu-field" placeholder="New linked ticket subject..." style="flex:1;min-width:0"/>' +
              '<button type="button" class="edu-btn edu-btn-sm" id="btn-spawn-tkt" style="flex-shrink:0">+ Ticket</button>' +
            '</div>' +
            ((STATE.available_tickets || []).length ? '<details style="font-size:0.73rem;color:var(--ink-subtle)"><summary style="cursor:pointer">Attach existing Frappe ticket</summary>' +
              '<div style="display:flex;gap:6px;margin-top:6px;min-width:0"><select id="sel-attach-tkt" class="edu-field" style="flex:1;min-width:0">' +
                STATE.available_tickets.map(t => '<option value="' + esc(t.ticket_id) + '" title="' + esc('#' + t.ticket_id + ' ' + t.subject) + '">#' + esc(t.ticket_id) + ' ' + esc(t.subject) + '</option>').join("") +
              '</select><button type="button" class="edu-btn edu-btn-sm" id="btn-attach-tkt" style="flex-shrink:0">Attach</button></div></details>' : '')) +
          '</div>' +
          '<div class="drawer-sec">' +
            '<div style="display:flex;justify-content:space-between;align-items:center"><span class="edu-card-title" style="font-size:0.78rem">Cookbook SOP Checklist</span><span style="font-size:0.72rem;color:var(--ink-subtle)">In-place sync</span></div>' +
            cbHtml +
            (ro || !(STATE.available_cookbook_pages || []).length ? '' : '<details style="font-size:0.73rem;color:var(--ink-subtle)"><summary style="cursor:pointer">Link Cookbook page</summary>' +
              '<div style="display:flex;gap:6px;margin-top:6px;min-width:0"><select id="sel-attach-cb" class="edu-field" style="flex:1;min-width:0">' +
                STATE.available_cookbook_pages.map(p => '<option value="' + esc(p.path) + '" title="' + esc(p.label) + '">' + esc(p.label) + '</option>').join("") +
              '</select><button type="button" class="edu-btn edu-btn-sm" id="btn-attach-cb" style="flex-shrink:0">Bind</button></div></details>') +
          '</div>' +
          '<div class="drawer-sec">' +
            '<div class="edu-card-title" style="font-size:0.78rem">Platform Links &amp; Audit</div>' +
            linksHtml +
            (ro ? '' : '<details style="font-size:0.73rem;color:var(--ink-subtle)"><summary style="cursor:pointer">Add platform or statutory vault link</summary>' +
              '<div class="f-grid" style="margin-top:6px">' +
                '<select id="sel-lnk-type" class="edu-field"><option value="superset">Superset</option><option value="dagster">Dagster</option><option value="openmetadata">OpenMetadata</option><option value="mlflow">MLflow</option><option value="statutory_vault">Statutory Vault</option><option value="external_ticket">External Ticket (ServiceNow / Jira)</option></select>' +
                '<input id="inp-lnk-label" class="edu-field" placeholder="Label..."/>' +
                '<input id="inp-lnk-url" class="edu-field" placeholder="/superset/... or manifest hash" style="grid-column:1/-1"/>' +
                '<button type="button" class="edu-btn edu-btn-sm" id="btn-add-lnk" style="grid-column:1/-1">Add Link</button>' +
              '</div></details>') +
            '<div id="drawer-audit" style="font-size:0.7rem;color:var(--ink-subtle);margin-top:4px"></div>' +
          '</div>'
        );

      const foot = document.getElementById("drawer-foot");
      if (ro) {{
        foot.innerHTML =
          '<span style="font-size:0.72rem;color:var(--ink-subtle)">' + (lockedByOther ? 'Read-only while locked' : 'Read-only view') + '</span>' +
          '<button type="button" class="edu-btn edu-btn-quiet" id="btn-cancel-epic">Close</button>';
        const cBtn = document.getElementById("btn-cancel-epic");
        if (cBtn) cBtn.addEventListener("click", closeDrawer);
      }} else {{
        foot.innerHTML =
          '<div style="display:flex;align-items:center;gap:6px">' +
            (isNew ? '<span style="font-size:0.72rem;color:var(--ink-subtle)">Synced to Projects &amp; Frappe</span>' : (
              (ep.status !== "archived" ? '<button type="button" class="edu-btn edu-btn-quiet edu-btn-sm" id="btn-arch-epic">Archive</button>' : '') +
              (isStatutoryPerm
                ? '<span class="edu-pill edu-pill-warn" title="Statutory retention: archive only">Statutory</span>'
                : '<button type="button" class="edu-btn edu-btn-danger edu-btn-sm" id="btn-del-epic">Delete</button>')
            )) +
          '</div>' +
          '<div style="display:flex;align-items:center;gap:8px">' +
            '<button type="button" class="edu-btn edu-btn-quiet" id="btn-cancel-epic">Cancel</button>' +
            '<button type="button" class="edu-btn edu-btn-primary" id="btn-save-epic">' + (isNew ? 'Create Epic' : 'Save Changes') + '</button>' +
          '</div>';
        const cBtn = document.getElementById("btn-cancel-epic");
        if (cBtn) cBtn.addEventListener("click", closeDrawer);
      }}

      const tagsBoxEl = document.getElementById("ed-tags-box");
      const initialEpicTags = (Array.isArray(ep.tags) && ep.tags.length) ? ep.tags : ["ad-hoc"];
      const tagsCtrl = tagsBoxEl ? mountTagInput(tagsBoxEl, initialEpicTags, {{
        readOnly: ro,
        allowedTags: STATE.valid_tags || ["ad-hoc"],
        placeholder: "Select tag (Enter, Tab, or ,)...",
        onChange: () => {{
          if (!isNew && activeLockCtrl) {{ drawerDirty = true; activeLockCtrl.touch(); }}
        }}
      }}) : null;

      updateDrawerLockSlot();
      if (!ro) {{
        // Lazy lock on first edit intent (opening drawer to read never locks)
        if (!isNew && activeLockCtrl) {{
          body.querySelectorAll("input, select, textarea").forEach(el => {{
            el.addEventListener("input", () => {{ drawerDirty = true; activeLockCtrl.touch(); }});
            el.addEventListener("change", () => {{ drawerDirty = true; activeLockCtrl.touch(); }});
          }});
        }}
        const depAddSel = document.getElementById("ed-dep-add");
        if (depAddSel) {{
          depAddSel.addEventListener("change", () => {{
            const v = depAddSel.value;
            if (v && !curDeps.includes(v)) {{
              curDeps.push(v);
              ep.depends_on = curDeps.slice();
              renderDrawer(ep, isNew);
            }}
          }});
        }}
        body.querySelectorAll("[data-rm-dep]").forEach(btn => {{
          btn.addEventListener("click", () => {{
            const did = btn.getAttribute("data-rm-dep");
            ep.depends_on = curDeps.filter(x => x !== did);
            renderDrawer(ep, isNew);
          }});
        }});
        body.querySelectorAll("[data-detach-link]").forEach(btn => {{
          btn.addEventListener("click", async () => {{
            try {{
              await api("DELETE", "/projects-api/epics/" + encodeURIComponent(ep.epic_id) + "/links/" + encodeURIComponent(btn.getAttribute("data-detach-link")));
              toast("Link detached");
              await refreshState();
            }} catch (err) {{ toast(err.message); }}
          }});
        }});
        const saveBtn = document.getElementById("btn-save-epic");
        if (saveBtn) {{
          saveBtn.addEventListener("click", async () => {{
            const titleVal = document.getElementById("ed-title").value.trim();
            const startVal = document.getElementById("ed-start").value;
            const endVal = document.getElementById("ed-end").value;
            if (titleVal.length < 2) {{ toast("Title is required"); return; }}
            if (startVal && endVal && endVal < startVal) {{ toast("Target end date cannot precede start date"); return; }}
            const payload = {{
              epic_id: ep.epic_id || "",
              title: titleVal,
              description: document.getElementById("ed-desc").value.trim(),
              status: document.getElementById("ed-status").value,
              work_category: document.getElementById("ed-cat").value,
              owner_office: (document.getElementById("ed-office") && document.getElementById("ed-office").value) || ep.owner_office || "ir",
              requesting_unit: document.getElementById("ed-unit").value.trim(),
              initiative_id: document.getElementById("ed-init").value.trim(),
              academic_term: document.getElementById("ed-term").value.trim(),
              effort_band: (document.getElementById("ed-band") && document.getElementById("ed-band").value) || "",
              epic_fte: Number(document.getElementById("ed-fte").value || 0.5),
              hours_logged: document.getElementById("ed-hours") ? Number(document.getElementById("ed-hours").value || 0) : Number(ep.hours_logged || 0),
              coordination_tier: document.getElementById("ed-coord").value,
              start_date: startVal,
              target_end_date: endVal,
              tags: (function() {{
                const out = tagsCtrl ? tagsCtrl.getTags() : [];
                return out.length ? out : ["ad-hoc"];
              }})(),
              depends_on: curDeps.slice(),
              expected_updated_at: isNew ? "" : (ep.updated_at_utc || "")
            }};
            try {{
              const res = isNew
                ? await api("POST", "/projects-api/epics", payload)
                : await api("PUT", "/projects-api/epics/" + encodeURIComponent(ep.epic_id), payload);
              selectedEpicId = res.epic.epic_id;
              drawerDirty = false;
              if (activeLockCtrl && res.epic) activeLockCtrl.markSaved(res.epic.updated_at_utc || "");
              toast(isNew ? "Epic created" : "Epic saved");
              await refreshState();
            }} catch (err) {{
              if (String(err.message || "").includes("modified by another user")) {{
                if (activeLockCtrl) activeLockCtrl.markOverwritten();
              }} else {{
                toast(err.message);
              }}
            }}
          }});
        }}
        const archBtn = document.getElementById("btn-arch-epic");
        if (archBtn) {{
          archBtn.addEventListener("click", async () => {{
            try {{
              await api("PUT", "/projects-api/epics/" + encodeURIComponent(ep.epic_id), Object.assign({{}}, ep, {{ status: "archived", expected_updated_at: ep.updated_at_utc || "" }}));
              toast("Epic archived");
              closeDrawer();
              await refreshState();
            }} catch (err) {{ toast(err.message); }}
          }});
        }}
        const delBtn = document.getElementById("btn-del-epic");
        if (delBtn) {{
          delBtn.addEventListener("click", async () => {{
            if (delBtn.getAttribute("data-confirm") !== "1") {{
              delBtn.setAttribute("data-confirm", "1");
              delBtn.textContent = "Confirm Delete";
              return;
            }}
            try {{
              await api("DELETE", "/projects-api/epics/" + encodeURIComponent(ep.epic_id));
              toast("Epic deleted (linked tickets kept intact)");
              closeDrawer();
              await refreshState();
            }} catch (err) {{ toast(err.message); }}
          }});
        }}
        const spawnTkt = document.getElementById("btn-spawn-tkt");
        if (spawnTkt) {{
          spawnTkt.addEventListener("click", async () => {{
            const subj = document.getElementById("new-tkt-subj").value.trim();
            if (!subj) return;
            try {{
              await api("POST", "/projects-api/epics/" + encodeURIComponent(ep.epic_id) + "/tickets", {{
                subject: subj, effort_band: ep.effort_band || ""
              }});
              toast("Linked ticket created");
              await refreshState();
            }} catch (err) {{ toast(err.message); }}
          }});
        }}
        const attachTktBtn = document.getElementById("btn-attach-tkt");
        if (attachTktBtn) {{
          attachTktBtn.addEventListener("click", async () => {{
            const tid = document.getElementById("sel-attach-tkt").value;
            const found = (STATE.available_tickets || []).find(t => t.ticket_id === tid);
            if (!tid) return;
            try {{
              await api("POST", "/projects-api/epics/" + encodeURIComponent(ep.epic_id) + "/links", {{
                link_type: "frappe_ticket", ref_id: tid,
                label: found ? found.subject : ("Ticket " + tid),
                url: found ? found.url : ("/helpdesk/tickets/" + tid),
                meta: found ? {{ status: found.status, priority: found.priority }} : {{}}
              }});
              toast("Ticket attached");
              await refreshState();
            }} catch (err) {{ toast(err.message); }}
          }});
        }}
        const attachCbBtn = document.getElementById("btn-attach-cb");
        if (attachCbBtn) {{
          attachCbBtn.addEventListener("click", async () => {{
            const rel = document.getElementById("sel-attach-cb").value;
            if (!rel) return;
            try {{
              await api("POST", "/projects-api/epics/" + encodeURIComponent(ep.epic_id) + "/links", {{
                link_type: "cookbook_page", ref_id: rel,
                label: rel.replace(/\\.md$/, "").replace(/\\//g, " / "),
                url: (STATE.cookbook_url || "/cookbook/").replace(/\\/$/, "") + "/" + rel.replace(/\\.md$/, "") + "/"
              }});
              toast("Cookbook page bound");
              await refreshState();
            }} catch (err) {{ toast(err.message); }}
          }});
        }}
        const addLnkBtn = document.getElementById("btn-add-lnk");
        if (addLnkBtn) {{
          addLnkBtn.addEventListener("click", async () => {{
            const ltype = document.getElementById("sel-lnk-type").value;
            const lbl = document.getElementById("inp-lnk-label").value.trim();
            const urlVal = document.getElementById("inp-lnk-url").value.trim();
            if (!lbl && !urlVal) return;
            try {{
              await api("POST", "/projects-api/epics/" + encodeURIComponent(ep.epic_id) + "/links", {{
                link_type: ltype, ref_id: urlVal || lbl, label: lbl || urlVal, url: urlVal
              }});
              toast("Link attached");
              await refreshState();
            }} catch (err) {{ toast(err.message); }}
          }});
        }}
        body.querySelectorAll("input[data-chk-path]").forEach(cb => {{
          cb.addEventListener("change", async () => {{
            try {{
              await api("POST", "/projects-api/epics/" + encodeURIComponent(ep.epic_id) + "/checklist/toggle", {{
                path: cb.getAttribute("data-chk-path"),
                index: Number(cb.getAttribute("data-chk-idx")),
                checked: cb.checked
              }});
              toast("SOP checklist synced");
              await refreshState();
            }} catch (err) {{
              toast(err.message);
              cb.checked = !cb.checked;
            }}
          }});
        }});
      }}
      if (!isNew && ep.epic_id) {{
        api("GET", "/projects-api/epics/" + encodeURIComponent(ep.epic_id) + "/audit").then(a => {{
          const el = document.getElementById("drawer-audit");
          if (!el) return;
          const evs = (a.events || []).slice(0, 5);
          el.innerHTML = (a.chain_valid ? "Audit chain verified · " : "Audit mismatch · ") + evs.length + " recent" +
            evs.map(e => '<div style="margin-top:3px">' + esc(e.timestamp_utc.slice(0, 16)) + ' · ' + esc(e.summary) + '</div>').join("");
        }}).catch(() => {{}});
      }}
    }}

    function renderAll() {{
      renderRailMeta();
      renderSection();
    }}

    document.querySelectorAll(".settings-rail .rail-item").forEach(btn => {{
      btn.addEventListener("click", () => {{
        activeSection = btn.getAttribute("data-section");
        document.querySelectorAll(".settings-rail .rail-item").forEach(b => b.classList.toggle("active", b === btn));
        renderSection();
      }});
    }});
    document.querySelectorAll("#roadmap-subbar .edu-sub-tab").forEach(tab => {{
      tab.addEventListener("click", () => {{
        roadmapSub = tab.getAttribute("data-sub");
        document.querySelectorAll("#roadmap-subbar .edu-sub-tab").forEach(t => t.classList.toggle("active", t === tab));
        renderSection();
      }});
    }});
    document.querySelectorAll("#status-chips .edu-chip").forEach(ch => {{
      ch.addEventListener("click", () => {{
        statusFilter = ch.getAttribute("data-status");
        document.querySelectorAll("#status-chips .edu-chip").forEach(c => c.classList.toggle("active", c === ch));
        renderAll();
      }});
    }});
    document.getElementById("cat-filter").addEventListener("change", ev => {{ catFilter = ev.target.value; renderAll(); }});
    document.getElementById("search-input").addEventListener("input", ev => {{ searchQuery = ev.target.value.trim().toLowerCase(); renderAll(); }});
    document.getElementById("office-select").addEventListener("change", refreshState);
    document.querySelectorAll("#zoom-seg button").forEach(btn => {{
      btn.addEventListener("click", () => {{
        zoomMode = btn.getAttribute("data-zoom");
        document.querySelectorAll("#zoom-seg button").forEach(b => b.classList.toggle("on", b === btn));
        renderSection();
      }});
    }});

    const newBtn = document.getElementById("btn-new-epic");
    if (newBtn) newBtn.addEventListener("click", openNewEpicDrawer);
    const sopBtn = document.getElementById("btn-goto-sops");
    if (sopBtn) sopBtn.addEventListener("click", () => {{
      const s = document.querySelector('.rail-item[data-section="sops"]');
      if (s) s.click();
    }});
    document.getElementById("btn-close-drawer").addEventListener("click", closeDrawer);
    document.getElementById("drawer-scrim").addEventListener("click", closeDrawer);

    document.querySelectorAll("[data-scroll-stage]").forEach(stage => {{
      const sc = stage.querySelector(".edu-cards-scroll");
      if (!sc) return;
      sc.addEventListener("scroll", () => syncStage(stage), {{ passive: true }});
      const tBtn = stage.querySelector("[data-scroll-top-btn], #btn-scroll-top");
      const dBtn = stage.querySelector("[data-scroll-btn], #btn-scroll-down");
      if (tBtn) tBtn.addEventListener("click", () => sc.scrollTo({{ top: 0, behavior: "smooth" }}));
      if (dBtn) dBtn.addEventListener("click", () => sc.scrollBy({{ top: 220, behavior: "smooth" }}));
    }});

    window.addEventListener("keydown", ev => {{
      if (ev.key === "Escape") {{
        if (document.getElementById("epic-drawer").classList.contains("open")) closeDrawer();
        else window.location.href = document.getElementById("btn-close-projects").getAttribute("href");
        return;
      }}
      const tag = (ev.target && ev.target.tagName) || "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (ev.key === "c" && STATE.can_write) {{ ev.preventDefault(); openNewEpicDrawer(); }}
      else if (ev.key === "/") {{ ev.preventDefault(); const s = document.getElementById("search-input"); if (s) s.focus(); }}
      else if (["1","2","3","4"].includes(ev.key)) {{
        const items = Array.from(document.querySelectorAll(".settings-rail .rail-item"));
        const target = items[Number(ev.key) - 1];
        if (target) target.click();
      }}
    }});

    renderAll();
  }})();
  </script>
</body>
</html>"""
