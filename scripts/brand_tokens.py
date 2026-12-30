"""Canonical edu-oss UI design tokens shared across Portal, EduAI, and Frappe Kanban."""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class PillToken:
    """Semantic pill surface, border, and foreground colors."""

    bg: str
    border: str
    fg: str


# Core monochrome + brand-blue surfaces shared across Portal, EduAI, Kanban, and Cookbook.
BRAND_PALETTE: dict[str, str] = {
    "bg": "#fafafa",  # Subtle off-white page canvas reducing visual harshness.
    "surface": "#ffffff",  # Primary elevated card surface.
    "surface_subtle": "#f8fafc",  # Secondary panel and code-pill background.
    "border": "rgba(15, 23, 42, 0.08)",  # Default hairline card border.
    "border_strong": "rgba(15, 23, 42, 0.14)",  # Interactive control border (buttons, checkboxes).
    "ink": "#111827",  # Primary high-contrast heading text.
    "text": "#1f2937",  # Body copy foreground color.
    "muted": "#6b7280",  # Secondary metadata, timestamps, and subtitles.
    "accent": "#2563eb",  # Primary institutional brand blue.
    "ok": "#059669",  # Health / pass indicator green.
    "warn": "#d97706",  # Attention / quarantine indicator amber.
    "error": "#dc2626",  # Incident / failure indicator red.
}

# Semantic pill tokens mapped to SLA priorities, sensitivity tags (L1-L4), and task states.
KANBAN_STATUS_PILLS: dict[str, PillToken] = {
    "urgent": PillToken(bg="#fef2f2", border="#fecaca", fg="#b91c1c"),
    "high": PillToken(bg="#fffbeb", border="#fde68a", fg="#b45309"),
    "medium": PillToken(bg="rgba(37, 99, 235, 0.07)", border="rgba(37, 99, 235, 0.18)", fg="#2563eb"),
    "low": PillToken(bg="#f0fdf4", border="#bbf7d0", fg="#15803d"),
    "neutral": PillToken(bg="#f8fafc", border="rgba(15, 23, 42, 0.08)", fg="#374151"),
}

@dataclass(frozen=True)
class FlatPillButtonToken:
    """Flat, unshaded 999px pill button token matching EduAI's button grammar."""

    bg: str
    hover_bg: str
    border: str
    fg: str


FLAT_PILL_BUTTONS: dict[str, FlatPillButtonToken] = {
    "primary": FlatPillButtonToken(bg="#2563eb", hover_bg="#1d4ed8", border="#2563eb", fg="#ffffff"),
    "standard": FlatPillButtonToken(bg="#ffffff", hover_bg="#f8fafc", border="rgba(15, 23, 42, 0.14)", fg="#111827"),
    "quiet": FlatPillButtonToken(bg="#f8fafc", hover_bg="rgba(37, 99, 235, 0.07)", border="rgba(15, 23, 42, 0.08)", fg="#374151"),
    "eduai_ask": FlatPillButtonToken(bg="#111827", hover_bg="#1f2937", border="transparent", fg="#ffffff"),
}

FIELD_RADIUS = "8px"
FONT_SANS = '-apple-system, BlinkMacSystemFont, "SF Pro Text", "Inter", "Segoe UI", sans-serif'
FONT_DISPLAY = '-apple-system, BlinkMacSystemFont, "SF Pro Display", "Inter", sans-serif'
FONT_MONO = '"SF Mono", "Menlo", ui-monospace, monospace'


def brand_css_replacements() -> dict[str, str]:
    """Return canonical ``__TOKEN__`` -> CSS value map shared by static CSS template renderers.

    Returns:
        Mapping of template placeholder strings to resolved EduOSS CSS values.
    """
    # Resolve semantic pill tokens across severity tiers.
    p_med = KANBAN_STATUS_PILLS["medium"]
    p_low = KANBAN_STATUS_PILLS["low"]
    p_high = KANBAN_STATUS_PILLS["high"]
    # Resolve urgent/neutral pills and flat 999px button tokens.
    p_urg = KANBAN_STATUS_PILLS["urgent"]
    p_neu = KANBAN_STATUS_PILLS["neutral"]
    # Resolve primary, standard, and quiet flat pill button tokens.
    btn_pri = FLAT_PILL_BUTTONS["primary"]
    btn_std = FLAT_PILL_BUTTONS["standard"]
    btn_q = FLAT_PILL_BUTTONS["quiet"]
    return {
        # Typography font stacks.
        "__FONT_SANS__": FONT_SANS,
        "__FONT_DISPLAY__": FONT_DISPLAY,
        "__FONT_MONO__": FONT_MONO,
        # Core light canvas, card surface, and subtle tint colors.
        "__BG__": BRAND_PALETTE["bg"],
        "__SURFACE__": BRAND_PALETTE["surface"],
        "__SURFACE_SUBTLE__": BRAND_PALETTE["surface_subtle"],
        # Primary ink, body copy, muted metadata, and hairlines.
        "__INK__": BRAND_PALETTE["ink"],
        "__TEXT__": BRAND_PALETTE["text"],
        "__MUTED__": BRAND_PALETTE["muted"],
        "__BORDER__": BRAND_PALETTE["border"],
        # Strong borders, brand accent, and medium (blue) pill tokens.
        "__BORDER_STRONG__": BRAND_PALETTE["border_strong"],
        "__ACCENT__": BRAND_PALETTE["accent"],
        "__PMED_BG__": p_med.bg,
        "__PMED_BORDER__": p_med.border,
        # Medium foreground and low/complete (green) pill tokens.
        "__PMED_FG__": p_med.fg,
        "__PLOW_BG__": p_low.bg,
        "__PLOW_BORDER__": p_low.border,
        "__PLOW_FG__": p_low.fg,
        # High (amber) and urgent (red) pill tokens.
        "__PHIGH_BG__": p_high.bg,
        "__PHIGH_BORDER__": p_high.border,
        "__PHIGH_FG__": p_high.fg,
        "__PURG_BG__": p_urg.bg,
        # Urgent border/foreground and neutral pill tokens.
        "__PURG_BORDER__": p_urg.border,
        "__PURG_FG__": p_urg.fg,
        "__PNEU_BG__": p_neu.bg,
        "__PNEU_BORDER__": p_neu.border,
        # Neutral foreground, input radius, and primary button tokens.
        "__PNEU_FG__": p_neu.fg,
        "__FIELD_RADIUS__": FIELD_RADIUS,
        "__BTN_PRI_BG__": btn_pri.bg,
        "__BTN_PRI_HOVER__": btn_pri.hover_bg,
        # Primary border/fg and standard button tokens.
        "__BTN_PRI_BORDER__": btn_pri.border,
        "__BTN_PRI_FG__": btn_pri.fg,
        "__BTN_STD_BG__": btn_std.bg,
        "__BTN_STD_HOVER__": btn_std.hover_bg,
        # Standard border/fg and quiet button tokens.
        "__BTN_STD_BORDER__": btn_std.border,
        "__BTN_STD_FG__": btn_std.fg,
        "__BTN_Q_BG__": btn_q.bg,
        "__BTN_Q_HOVER__": btn_q.hover_bg,
        # Quiet button border and foreground.
        "__BTN_Q_BORDER__": btn_q.border,
        "__BTN_Q_FG__": btn_q.fg,
    }


def render_brand_css_vars(*, indent: str = "  ") -> str:
    """Render canonical ``--edu-*`` CSS custom property declarations for any EduOSS UI surface.

    Args:
        indent: Leading indentation string prepended to every CSS property line.

    Returns:
        Newline-delimited CSS variable declarations ready for ``:root { ... }``.
    """
    # Resolve all five semantic pill tokens before formatting CSS variable declarations.
    p_med = KANBAN_STATUS_PILLS["medium"]
    p_low = KANBAN_STATUS_PILLS["low"]
    p_high = KANBAN_STATUS_PILLS["high"]
    # Resolve urgent and neutral pill tokens.
    p_urg = KANBAN_STATUS_PILLS["urgent"]
    p_neu = KANBAN_STATUS_PILLS["neutral"]
    lines = [
        # Core canvas, surface, and subtle elevation tokens.
        f"--edu-bg: {BRAND_PALETTE['bg']};",
        f"--edu-surface: {BRAND_PALETTE['surface']};",
        f"--edu-surface-subtle: {BRAND_PALETTE['surface_subtle']};",
        f"--edu-border: {BRAND_PALETTE['border']};",
        # Strong border, ink hierarchy, and brand accent tokens.
        f"--edu-border-strong: {BRAND_PALETTE['border_strong']};",
        f"--edu-ink: {BRAND_PALETTE['ink']};",
        f"--edu-text: {BRAND_PALETTE['text']};",
        f"--edu-muted: {BRAND_PALETTE['muted']};",
        # Accent/ok status, field corner radius, and font stacks.
        f"--edu-accent: {BRAND_PALETTE['accent']};",
        f"--edu-ok: {BRAND_PALETTE['ok']};",
        f"--edu-field-radius: {FIELD_RADIUS};",
        f"--edu-font-sans: {FONT_SANS};",
        # Display/mono fonts and medium pill tokens.
        f"--edu-font-display: {FONT_DISPLAY};",
        f"--edu-font-mono: {FONT_MONO};",
        f"--edu-pill-med-bg: {p_med.bg};",
        f"--edu-pill-med-border: {p_med.border};",
        # Medium foreground and low/complete pill tokens.
        f"--edu-pill-med-fg: {p_med.fg};",
        f"--edu-pill-low-bg: {p_low.bg};",
        f"--edu-pill-low-border: {p_low.border};",
        f"--edu-pill-low-fg: {p_low.fg};",
        # High (amber) and urgent (red) pill tokens.
        f"--edu-pill-high-bg: {p_high.bg};",
        f"--edu-pill-high-border: {p_high.border};",
        f"--edu-pill-high-fg: {p_high.fg};",
        f"--edu-pill-urg-bg: {p_urg.bg};",
        # Urgent border/fg and neutral pill tokens.
        f"--edu-pill-urg-border: {p_urg.border};",
        f"--edu-pill-urg-fg: {p_urg.fg};",
        f"--edu-pill-neu-bg: {p_neu.bg};",
        f"--edu-pill-neu-border: {p_neu.border};",
        # Neutral foreground token.
        f"--edu-pill-neu-fg: {p_neu.fg};",
    ]
    return "\n".join(f"{indent}{line}" for line in lines)


PILL_SCALES: dict[str, dict[str, str]] = {
    "badge": {
        "font_size": "0.66rem",
        "font_weight": "600",
        "padding": "0.12rem 0.48rem",
        "line_height": "1.25",
        "letter_spacing": "0.005em",
    },
    "chip": {
        "font_size": "0.72rem",
        "font_weight": "500",
        "height": "26px",
        "padding": "0 10px",
    },
}

ROW_META_GRID_TRACKS = "72px 84px 12px"

SCROLL_DOWN_CHEVRON_SVG = (
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="m6 9 6 6 6-6"/></svg>'
)
SCROLL_TOP_CHEVRONS_SVG = (
    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="m17 11-5-5-5 5"/><path d="m17 17-5-5-5 5"/></svg>'
)

SCROLL_STAGE_MASKS: dict[str, str] = {
    "bottom_only": (
        "linear-gradient(to bottom, #000 0%, #000 calc(100% - 94px), "
        "rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), "
        "rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px))"
    ),
    "top_only": (
        "linear-gradient(to bottom, transparent 0%, transparent 6px, "
        "rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 100%)"
    ),
    "both": (
        "linear-gradient(to bottom, transparent 0%, transparent 6px, "
        "rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, "
        "#000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), "
        "rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), "
        "transparent calc(100% - 37px))"
    ),
}


WORKSPACE_RAIL_WIDTH_PX: int = 242
WORKSPACE_SHELL_OFFSET_PX: int = 28
WORKSPACE_SHELL_MAX_WIDTH: str = "1120px"


def render_workspace_shell_css() -> str:
    """Emit shared workspace shell geometry used identically by `/settings/` and `/projects/`.

    Returns:
        CSS string defining `.settings-shell`, `.va-main`, `.va-inner`, and `.va-header`
        with unified sidebar rail width, content max-width, and equal top/left offsets.
    """
    # Bind shared top/left offset token once for both workspaces.
    off = WORKSPACE_SHELL_OFFSET_PX
    return f"""
.settings-shell {{
  display: grid;
  grid-template-columns: {WORKSPACE_RAIL_WIDTH_PX}px minmax(0, 1fr);
  height: 100vh; width: 100vw; overflow: hidden; position: relative;
}}
.va-main {{
  min-width: 0; height: 100vh; display: flex; flex-direction: column;
  padding: {off}px 68px 16px {off}px; overflow: hidden;
}}
.va-inner {{
  width: 100%; max-width: {WORKSPACE_SHELL_MAX_WIDTH}; margin: 0;
  display: flex; flex-direction: column; height: 100%; min-height: 0;
}}
.va-header {{
  display: flex; align-items: flex-end; justify-content: space-between; gap: 16px;
  margin-bottom: 12px; min-height: 44px; flex-shrink: 0;
}}
.va-header h1 {{ margin: 3px 0 0; font-size: 1.32rem; font-weight: 600; letter-spacing: -0.02em; }}
.va-header-actions {{ display: flex; align-items: center; gap: 8px; flex-shrink: 0; }}
"""


def render_scroll_stage_css() -> str:
    """Emit the canonical EduOSS 5-stop scroll-fade overlay stage CSS (shared by Cookbook & /settings/).

    Returns:
        Minified CSS rule block for `.edu-cards-stage` scroll masks and scroll-to-bottom trigger.
    """
    # Resolve the three edge-fade alpha masks (bottom-only, top-only, and dual-edge).
    m_bot = SCROLL_STAGE_MASKS["bottom_only"]
    m_top = SCROLL_STAGE_MASKS["top_only"]
    m_both = SCROLL_STAGE_MASKS["both"]
    # Emit the scroll stage container, hidden scrollbar rules, mask states, and floating button.
    return f"""
.edu-cards-stage {{ position: relative; flex: 1; min-height: 0; display: flex; flex-direction: column; }}
.edu-cards-scroll {{
  flex: 1; min-height: 0; overflow-y: auto; scrollbar-width: none;
  padding-top: 4px; padding-bottom: 44px;
}}
.edu-cards-scroll::-webkit-scrollbar {{ display: none; }}
.edu-cards-stage[data-scroll-top="0"][data-scroll-bottom="1"] .edu-cards-scroll {{
  -webkit-mask-image: {m_bot}; mask-image: {m_bot};
}}
.edu-cards-stage[data-scroll-top="1"][data-scroll-bottom="0"] .edu-cards-scroll {{
  -webkit-mask-image: {m_top}; mask-image: {m_top};
}}
.edu-cards-stage[data-scroll-top="1"][data-scroll-bottom="1"] .edu-cards-scroll {{
  -webkit-mask-image: {m_both}; mask-image: {m_both};
}}
.eduoss-scroll-btn {{
  position: absolute; left: 50%; bottom: 10px; transform: translateX(-50%);
  width: 26px; height: 26px; border-radius: 999px;
  border: 1px solid rgba(15, 23, 42, 0.1); background: #ffffff; color: #4b5563;
  display: none; align-items: center; justify-content: center; cursor: pointer; z-index: 4; padding: 0;
  transition: border-color 0.14s ease, color 0.14s ease;
}}
.eduoss-scroll-btn:hover {{ border-color: {BRAND_PALETTE["border_strong"]}; color: {BRAND_PALETTE["ink"]}; }}
.edu-cards-stage[data-scroll-bottom="1"] .eduoss-scroll-btn {{ display: inline-flex; }}
.eduoss-top-btn.eduoss-top-btn--stage {{
  position: absolute; left: 50%; top: 8px; right: auto; bottom: auto; transform: translateX(-50%);
  width: 26px; height: 26px; border-radius: 999px;
  border: 1px solid rgba(15, 23, 42, 0.1); background: #ffffff; color: #4b5563;
  display: none; align-items: center; justify-content: center; cursor: pointer; z-index: 4; padding: 0;
  opacity: 1; pointer-events: auto;
  transition: border-color 0.14s ease, color 0.14s ease;
}}
.eduoss-top-btn.eduoss-top-btn--stage:hover {{ border-color: {BRAND_PALETTE["border_strong"]}; color: {BRAND_PALETTE["ink"]}; }}
.edu-cards-stage[data-scroll-top="1"] .eduoss-top-btn.eduoss-top-btn--stage {{ display: inline-flex; }}
""".strip()


def render_health_dot_css() -> str:
    """Emit flat matte semantic health-dot CSS (green/amber/red, zero shine or gloss).

    Returns:
        CSS string defining `.edu-health-dot` and semantic `.edu-health-dot-{ok,warn,error}` classes.
    """
    # Emit solid matte color tokens with zero box-shadow or gloss.
    return f"""
.edu-health-dot {{
  width: 7px; height: 7px; border-radius: 50%; flex-shrink: 0; display: inline-block;
}}
.edu-health-dot-ok {{ background: {BRAND_PALETTE["ok"]}; }}
.edu-health-dot-warn {{ background: {BRAND_PALETTE["warn"]}; }}
.edu-health-dot-error {{ background: {BRAND_PALETTE["error"]}; }}
""".strip()


def render_corner_trigger_css() -> str:
    """Emit symmetric locked 46x46 dog-ear corner trigger CSS (zero layout shift on hover).

    Returns:
        CSS rule block for fixed bottom-corner triggers and hover tooltip popovers.
    """
    # Use the medium accent pill token for the dog-ear hover tint and border highlight.
    p_med = KANBAN_STATUS_PILLS["medium"]
    return f"""
.edu-corner-trigger {{
  position: fixed; bottom: 0; z-index: 300;
  width: 46px; height: 46px; padding: 0; color: {BRAND_PALETTE["muted"]};
  display: inline-flex; align-items: center; justify-content: center;
  text-decoration: none; cursor: pointer; font-family: inherit;
  transition: background 0.18s ease, border-color 0.18s ease, color 0.18s ease;
}}
.edu-corner-trigger svg {{ width: 17px; height: 17px; display: block; }}
.edu-corner-trigger::after {{
  content: attr(data-tip); position: absolute; bottom: calc(100% + 7px);
  padding: 0.24rem 0.54rem; border-radius: 6px; background: {BRAND_PALETTE["ink"]}; color: #ffffff;
  font-size: 0.69rem; font-weight: 500; white-space: nowrap;
  opacity: 0; pointer-events: none; transform: translateY(3px);
  transition: opacity 0.14s ease, transform 0.14s ease;
}}
.edu-corner-trigger:hover::after {{ opacity: 1; transform: translateY(0); }}
.edu-corner-right {{
  right: 0; border-radius: 14px 0 0 0;
  background: linear-gradient(315deg, rgba(15,23,42,0.03) 0%, rgba(255,255,255,0.92) 56%);
  border: 0; border-top: 1px solid {BRAND_PALETTE["border"]}; border-left: 1px solid {BRAND_PALETTE["border"]};
}}
.edu-corner-right::after {{ right: 10px; }}
.edu-corner-right svg {{ transition: transform 0.22s cubic-bezier(0.22, 1, 0.36, 1); }}
.edu-corner-right:hover {{
  color: {BRAND_PALETTE["accent"]};
  background: linear-gradient(315deg, {p_med.bg} 0%, #ffffff 58%);
  border-color: {p_med.border};
}}
.edu-corner-right:hover svg {{ transform: rotate(14deg); }}
.edu-corner-left {{
  left: 0; border-radius: 0 14px 0 0;
  background: linear-gradient(45deg, rgba(15,23,42,0.03) 0%, rgba(255,255,255,0.92) 56%);
  border: 0; border-top: 1px solid {BRAND_PALETTE["border"]}; border-right: 1px solid {BRAND_PALETTE["border"]};
}}
.edu-corner-left::after {{ left: 10px; }}
.edu-corner-left svg {{ transition: transform 0.22s cubic-bezier(0.22, 1, 0.36, 1); }}
.edu-corner-left:hover {{
  color: {BRAND_PALETTE["accent"]};
  background: linear-gradient(45deg, {p_med.bg} 0%, #ffffff 58%);
  border-color: {p_med.border};
}}
.edu-corner-left:hover svg {{ transform: translate(1px, -1px); }}
""".strip()


def render_ui_primitives_css() -> str:
    """Emit harmonized compact pills, zero-jitter buttons, filter bar, and locked row alignment tracks.

    Returns:
        CSS rule block defining shared `.edu-pill`, `.edu-btn`, `.edu-filter-bar`, `.edu-seg`, and tab classes.
    """
    # Resolve badge/chip dimension scales and blue/green/amber semantic pill tokens.
    badge = PILL_SCALES["badge"]
    chip = PILL_SCALES["chip"]
    p_med = KANBAN_STATUS_PILLS["medium"]
    p_low = KANBAN_STATUS_PILLS["low"]
    # Resolve warning, urgent, and neutral semantic pill tokens.
    p_high = KANBAN_STATUS_PILLS["high"]
    p_urg = KANBAN_STATUS_PILLS["urgent"]
    p_neu = KANBAN_STATUS_PILLS["neutral"]
    # Resolve primary, standard, and quiet flat pill button tokens.
    b_pri = FLAT_PILL_BUTTONS["primary"]
    b_std = FLAT_PILL_BUTTONS["standard"]
    b_q = FLAT_PILL_BUTTONS["quiet"]
    # Emit unified primitive CSS classes referencing the resolved design tokens.
    return f"""
.edu-pill {{
  display: inline-flex; align-items: center; justify-content: center; gap: 0.25rem;
  padding: {badge["padding"]}; border-radius: 999px;
  font-size: {badge["font_size"]}; font-weight: {badge["font_weight"]};
  line-height: {badge["line_height"]}; letter-spacing: {badge["letter_spacing"]};
  border: 1px solid {p_neu.border}; background: {p_neu.bg}; color: {p_neu.fg}; white-space: nowrap;
}}
.edu-pill-blue {{ background: {p_med.bg}; border-color: {p_med.border}; color: {p_med.fg}; }}
.edu-pill-ok {{ background: {p_low.bg}; border-color: {p_low.border}; color: {p_low.fg}; }}
.edu-pill-warn {{ background: {p_high.bg}; border-color: {p_high.border}; color: {p_high.fg}; }}
.edu-pill-urg {{ background: {p_urg.bg}; border-color: {p_urg.border}; color: {p_urg.fg}; }}

.edu-btn {{
  display: inline-flex; align-items: center; justify-content: center; gap: 0.35rem;
  height: 30px; padding: 0 0.78rem; border-radius: 999px;
  font-size: 0.76rem; font-weight: 500; cursor: pointer; font-family: inherit; white-space: nowrap;
  font-variant-numeric: tabular-nums;
  border: 1px solid {b_std.border}; background: {b_std.bg}; color: {b_std.fg};
  transition: background 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}}
.edu-btn:hover {{ background: {b_std.hover_bg}; }}
.edu-btn:disabled {{ opacity: 0.5; cursor: not-allowed; }}
.edu-btn-primary {{ background: {b_pri.bg}; border-color: {b_pri.border}; color: {b_pri.fg}; }}
.edu-btn-primary:hover {{ background: {b_pri.hover_bg}; border-color: {b_pri.hover_bg}; }}
.edu-btn-quiet {{ background: {b_q.bg}; border-color: {b_q.border}; color: {b_q.fg}; }}
.edu-btn-quiet:hover {{ background: {b_q.hover_bg}; color: {p_med.fg}; border-color: {p_med.border}; }}
.edu-btn-warn {{ background: {p_high.bg}; border-color: {p_high.border}; color: {p_high.fg}; }}
.edu-btn-danger {{ background: {p_urg.bg}; border-color: {p_urg.border}; color: {p_urg.fg}; }}
.edu-btn-locked {{ min-width: 102px; }}
.edu-btn-sm {{ height: 26px; padding: 0 0.62rem; font-size: 0.72rem; }}

.edu-filter-bar {{
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px;
  background: {BRAND_PALETTE["surface"]}; border: 1px solid {BRAND_PALETTE["border"]};
  border-radius: 12px; padding: 8px 14px; margin-bottom: 12px; flex-shrink: 0;
}}
.edu-filter-chips {{ display: flex; flex-wrap: wrap; align-items: center; gap: 5px; }}
.edu-chip {{
  display: inline-flex; align-items: center; justify-content: center;
  height: {chip["height"]}; padding: {chip["padding"]}; border-radius: 999px;
  font-size: {chip["font_size"]}; font-weight: {chip["font_weight"]}; font-family: inherit;
  background: {p_neu.bg}; border: 1px solid {p_neu.border}; color: {p_neu.fg};
  cursor: pointer; transition: background 140ms ease, border-color 140ms ease, color 140ms ease;
}}
.edu-chip:hover, .edu-chip.active {{
  background: {p_med.bg}; border-color: {p_med.border}; color: {p_med.fg};
}}
.edu-bar-sep {{ width: 1px; height: 14px; background: rgba(15, 23, 42, 0.1); margin: 0 2px; }}
.edu-field {{
  height: 28px; border: 1px solid {BRAND_PALETTE["border"]}; border-radius: {FIELD_RADIUS};
  padding: 0 0.6rem; font-size: 0.77rem; background: {BRAND_PALETTE["surface_subtle"]};
  color: {BRAND_PALETTE["ink"]}; font-family: inherit;
}}
.edu-field:focus {{ outline: none; border-color: {p_med.border}; background: {BRAND_PALETTE["surface"]}; }}
select.edu-field, .f-row select, .field-select {{
  appearance: none; -webkit-appearance: none;
  padding-right: 28px;
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='none' stroke='%2364748b' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M6 9l6 6 6-6'/%3E%3C/svg%3E");
  background-repeat: no-repeat;
  background-position: right 10px center;
  background-size: 12px 12px;
}}
.edu-seg {{
  display: inline-grid; grid-auto-flow: column; grid-auto-columns: minmax(48px, 1fr);
  border: 1px solid {BRAND_PALETTE["border"]}; border-radius: 999px; overflow: hidden;
  background: {BRAND_PALETTE["surface_subtle"]}; padding: 2px; gap: 1px;
}}
.edu-seg button {{
  border: 0; border-radius: 999px; background: transparent; height: 21px; padding: 0 0.42rem;
  font-size: 0.69rem; font-weight: 500; color: {BRAND_PALETTE["muted"]}; cursor: pointer;
  font-family: inherit; text-align: center; white-space: nowrap;
  transition: background 0.12s ease, color 0.12s ease;
}}
.edu-seg button.on {{ background: {BRAND_PALETTE["surface"]}; color: {BRAND_PALETTE["ink"]}; box-shadow: 0 1px 2px rgba(15,23,42,0.08); }}
.edu-row-meta {{
  display: grid; grid-template-columns: {ROW_META_GRID_TRACKS}; align-items: center; gap: 0.65rem; flex-shrink: 0;
}}
.edu-row-meta .edu-pill {{ width: 100%; justify-content: center; }}
.edu-sub-tabs {{
  display: inline-flex; align-self: flex-start; gap: 2px; padding: 3px; border-radius: 999px;
  background: {BRAND_PALETTE["surface_subtle"]}; border: 1px solid {BRAND_PALETTE["border"]};
  margin-bottom: 1rem; flex-shrink: 0;
}}
.edu-sub-tab {{
  height: 27px; padding: 0 0.82rem; border-radius: 999px; font-size: 0.76rem; font-weight: 500;
  cursor: pointer; border: 1px solid transparent; background: transparent; color: {BRAND_PALETTE["muted"]};
  font-family: inherit; font-variant-numeric: tabular-nums;
  transition: background 0.12s ease, color 0.12s ease, border-color 0.12s ease;
}}
.edu-sub-tab:hover {{ color: {BRAND_PALETTE["ink"]}; }}
.edu-sub-tab.active {{
  background: {BRAND_PALETTE["surface"]}; border-color: {BRAND_PALETTE["border_strong"]}; color: {BRAND_PALETTE["ink"]};
}}
.edu-stat-card {{
  background: {BRAND_PALETTE["surface"]}; border: 1px solid {BRAND_PALETTE["border"]};
  border-radius: 12px; padding: 15px 17px 14px; min-height: 108px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.025);
  display: flex; flex-direction: column; align-items: stretch; justify-content: space-between; text-align: left;
}}
.edu-card-title, .edu-stat-lbl {{
  font-size: 0.85rem; font-weight: 600; color: {BRAND_PALETTE["ink"]};
  letter-spacing: -0.015em; line-height: 1.25;
}}
.edu-stat-val {{
  display: grid; grid-template-columns: 1fr auto 1fr; align-items: baseline; width: 100%;
  margin-top: 10px; font-variant-numeric: tabular-nums;
}}
.edu-stat-num {{
  grid-column: 2; font-size: 1.66rem; font-weight: 600; color: {BRAND_PALETTE["ink"]};
  letter-spacing: -0.03em; line-height: 1.12;
}}
.edu-stat-unit {{
  grid-column: 3; justify-self: start; margin-left: 3px;
  font-size: 0.88rem; font-weight: 400; color: {BRAND_PALETTE["muted"]}; letter-spacing: 0;
}}
.edu-stat-sub {{
  font-size: 0.72rem; color: {BRAND_PALETTE["muted"]}; margin-top: 8px;
  line-height: 1.35; letter-spacing: -0.005em; text-align: center;
}}
.edu-tag-box {{
  display: flex; flex-wrap: wrap; align-items: center; gap: 5px;
  min-height: 32px; padding: 4px 8px; border-radius: {FIELD_RADIUS};
  border: 1px solid {BRAND_PALETTE["border"]}; background: {BRAND_PALETTE["surface_subtle"]};
  cursor: text; transition: border-color 140ms ease, background 140ms ease;
}}
.edu-tag-box:focus-within {{
  border-color: {p_med.border}; background: {BRAND_PALETTE["surface"]};
}}
.edu-tag-chip {{
  display: inline-flex; align-items: center; gap: 4px;
  height: 20px; padding: 0 7px; border-radius: 999px;
  font-size: 0.69rem; font-weight: 500; white-space: nowrap;
  background: {p_med.bg}; border: 1px solid {p_med.border}; color: {p_med.fg};
}}
.edu-tag-chip button {{
  border: 0; background: transparent; color: inherit; opacity: 0.72;
  padding: 0; width: 13px; height: 13px; line-height: 1; font-size: 0.78rem;
  cursor: pointer; display: inline-flex; align-items: center; justify-content: center;
}}
.edu-tag-chip button:hover {{ opacity: 1; }}
.edu-tag-input {{
  flex: 1; min-width: 72px; border: 0 !important; outline: none !important;
  background: transparent !important; padding: 2px 2px !important;
  font-size: 0.77rem; font-family: inherit; color: {BRAND_PALETTE["ink"]};
}}
""".strip()


def render_frappe_help_brand_css() -> str:
    """Return single-source-of-truth CSS injected into upstream Frappe Helpdesk (/help/).

    Returns:
        Minified CSS rule string aligning Help Center typography with EduOSS brand tokens.
    """
    return (
        f'.font-newsreader{{font-family:{FONT_SANS}!important;'
        f'font-weight:600!important;letter-spacing:-0.025em!important;color:{BRAND_PALETTE["ink"]}!important;}}'
    )


_CONSOLE_SERVICE_SPECS: dict[str, tuple[str, str, str]] = {
    "helpdesk": ("helpdesk", "/helpdesk", "FRAPPE_PUBLIC_URL"),
    "frappe_ticket": ("helpdesk", "/helpdesk", "FRAPPE_PUBLIC_URL"),
    "kanban": ("helpdesk", "/kanban", "FRAPPE_PUBLIC_URL"),
    "hub": ("helpdesk", "/hub", "FRAPPE_PUBLIC_URL"),
    "cookbook": ("cookbook", "/cookbook", "COOKBOOK_PUBLIC_URL"),
    "cookbook_page": ("cookbook", "/cookbook", "COOKBOOK_PUBLIC_URL"),
    "superset": ("superset", "/superset", "SUPERSET_PUBLIC_URL"),
    "dagster": ("dagster", "/dagster", "DAGSTER_PUBLIC_URL"),
    "openmetadata": ("governance", "/governance", "OPENMETADATA_PUBLIC_URL"),
    "governance": ("governance", "/governance", "OPENMETADATA_PUBLIC_URL"),
    "mlflow": ("mlflow", "/mlflow", "MLFLOW_PUBLIC_URL"),
    "statutory_vault": ("minio", "/minio", "MINIO_PUBLIC_URL"),
    "minio": ("minio", "/minio", "MINIO_PUBLIC_URL"),
    "storage": ("minio", "/minio", "MINIO_PUBLIC_URL"),
    "dba": ("dba", "/dba", ""),
    "ide": ("ide", "/ide", ""),
    "eduai": ("eduai", "/eduai", ""),
    "projects": ("projects", "/projects", ""),
    "settings": ("settings", "/settings", ""),
}


_DEMO_SSO_BRIDGES: dict[str, str] = {
    "helpdesk": "/sso/frappe",
    "frappe_ticket": "/sso/frappe",
    "kanban": "/sso/frappe",
    "hub": "/sso/frappe",
    "openmetadata": "/sso/openmetadata",
    "governance": "/sso/openmetadata",
    "statutory_vault": "/sso/minio",
    "minio": "/sso/minio",
    "storage": "/sso/minio",
}


def _root_origin(origin: str) -> str:
    """Return bare `scheme://netloc` from an origin or public URL (stripping any service subpath)."""
    parts = urlsplit(origin.strip())
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""


def resolve_service_url(
    service: str,
    raw_path_or_url: str,
    *,
    fallback_origin: str = "",
    subdomain_mode: bool | None = None,
    domain: str | None = None,
    use_demo_sso: bool | None = None,
) -> str:
    """Resolve EduOSS console links across path-based, demo SSO, subdomain, and local modes.

    Args:
        service: Logical console key (e.g., ``helpdesk``, ``superset``, ``cookbook``).
        raw_path_or_url: Relative path or pre-resolved absolute URL.
        fallback_origin: Optional explicit scheme+host origin for non-relative contexts.
        subdomain_mode: Optional override for subdomain routing mode.
        domain: Optional base domain override for subdomain routing.
        use_demo_sso: Optional override enabling demo SSO bridge routes.

    Returns:
        Resolved URL string (root-relative in path mode unless an explicit origin is supplied).
    """
    # Return empty, absolute, or non-root-relative inputs unchanged.
    candidate = (raw_path_or_url or "").strip()
    if not candidate or candidate.startswith(("http://", "https://")):
        return candidate
    # Pass non-root-relative fragments or anchors through verbatim.
    if not candidate.startswith("/"):
        return candidate
    # Look up canonical service routing metadata and resolve subdomain mode.
    svc_key = service.strip().lower()
    spec = _CONSOLE_SERVICE_SPECS.get(svc_key)
    # Honor explicit subdomain_mode override before checking EDUOSS_SUBDOMAIN_MODE env var.
    sub_on = (
        os.getenv("EDUOSS_SUBDOMAIN_MODE", "").strip().lower() in {"1", "true", "yes"}
        if subdomain_mode is None
        else subdomain_mode
    )
    # In subdomain mode, rewrite path prefixes onto dedicated service subdomains.
    base_domain = (domain if domain is not None else os.getenv("EDUOSS_DOMAIN", "localhost")).strip()
    if sub_on and spec and base_domain not in {"", "localhost", "127.0.0.1"}:
        sub, prefix, _ = spec
        # Strip redundant service prefix except for Frappe Helpdesk subpaths.
        suffix = candidate[len(prefix) :] if (prefix and candidate.startswith(prefix) and sub != "helpdesk") else candidate
        if not suffix.startswith("/"):
            suffix = f"/{suffix}"
        return f"https://{sub}.{base_domain}{suffix}"

    # Determine whether demo-mode SSO bridge wrapping is active for this environment.
    active_env = os.getenv("EDUOSS_ENV", "demo").strip().lower() or "demo"
    sec_prof = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if active_env == "production" else "demo").strip().lower()
    demo_sso_on = (active_env == "demo" and sec_prof != "standup") if use_demo_sso is None else use_demo_sso
    bridge = _DEMO_SSO_BRIDGES.get(svc_key, "")
    # Keep `/sso/*` bridge routes anchored strictly at the Portal root origin.
    origin = fallback_origin.rstrip("/")
    is_standalone_loopback_port = origin.startswith(("http://127.0.0.1:", "http://localhost:"))
    root = _root_origin(origin) if origin else ""
    # Never prepend a service subpath onto an already-bridged `/sso/*` Portal route.
    if candidate.startswith("/sso/"):
        return f"{root}{candidate}" if root else candidate

    # Wrap Frappe, OpenMetadata, and MinIO links through demo SSO bridges when active.
    if demo_sso_on and bridge and not is_standalone_loopback_port:
        if bridge == "/sso/frappe" and candidate.rstrip("/") == "/helpdesk":
            bridged = bridge
        elif bridge == "/sso/frappe":
            # Preserve exact Frappe subpath in the `rd` redirect parameter.
            bridged = f"{bridge}?rd={candidate}"
        else:
            bridged = bridge
        return f"{root}{bridged}" if root else bridged

    # Apply explicit fallback origin if provided, stripping duplicated service prefixes.
    if origin:
        prefix = spec[1] if spec else ""
        if prefix and origin.endswith(prefix) and candidate.startswith(prefix):
            return f"{origin}{candidate[len(prefix):]}"
        # Prepend explicit origin when no duplicate prefix exists.
        return f"{origin}{candidate}"
    return candidate


def render_edit_lock_client_js() -> str:
    """Return shared browser edit-lock controller JS (60s idle release, 30s save cooldown).

    Returns:
        Self-initializing JavaScript snippet registering ``window.EduOssEditLock``.
    """
    return """(function(global){
  if (global.EduOssEditLock) return;
  function create(opts){
    var idleMs = typeof opts.idleMs === "number" ? opts.idleMs : 60000;
    var heartbeatMs = typeof opts.heartbeatMs === "number" ? opts.heartbeatMs : 20000;
    var postSaveGraceMs = typeof opts.postSaveGraceMs === "number" ? opts.postSaveGraceMs : 30000;
    var baseRev = opts.baseRevision == null ? "" : String(opts.baseRevision);
    var state = "unlocked";
    var holder = "";
    var expiresInS = 0;
    var lastActivityMs = Date.now();
    var graceUntilMs = 0;
    var destroyed = false;
    var acquiring = false;
    var beatTimer = null;

    function emit(nextState, extra){
      state = nextState;
      if (extra && extra.holder != null) holder = String(extra.holder);
      if (extra && extra.expiresInS != null) expiresInS = Number(extra.expiresInS) || 0;
      if (typeof opts.onStateChange === "function") {
        opts.onStateChange({ state: state, holder: holder, expiresInS: expiresInS, overwritten: state === "overwritten" });
      }
    }

    function stopBeat(){
      if (beatTimer) { global.clearInterval(beatTimer); beatTimer = null; }
    }

    function release(useBeacon, nextState){
      stopBeat();
      if (state === "held") {
        try { if (typeof opts.release === "function") opts.release(!!useBeacon); } catch (_e) {}
      }
      if (!destroyed && nextState) emit(nextState, { holder: "", expiresInS: 0 });
    }

    function startBeat(){
      stopBeat();
      beatTimer = global.setInterval(function(){
        if (destroyed || state !== "held") { stopBeat(); return; }
        var now = Date.now();
        if (graceUntilMs > 0 && now >= graceUntilMs) {
          graceUntilMs = 0;
          release(false, "unlocked");
          return;
        }
        if (now - lastActivityMs >= idleMs) {
          release(false, "idle_released");
          return;
        }
        if (typeof opts.acquire === "function") {
          Promise.resolve(opts.acquire(false)).then(function(res){
            if (destroyed || state !== "held") return;
            if (res && res.acquired === false) {
              stopBeat();
              emit("locked_by_other", { holder: res.holder || "", expiresInS: res.expiresInS || 0 });
            }
          }).catch(function(){});
        }
      }, Math.min(heartbeatMs, Math.max(5000, Math.floor(idleMs / 3))));
    }

    function ensureLock(force){
      if (destroyed || acquiring) return Promise.resolve({ acquired: state === "held" });
      lastActivityMs = Date.now();
      graceUntilMs = 0;
      if (state === "held" && !force) return Promise.resolve({ acquired: true });
      acquiring = true;
      var checkP = (state === "idle_released" && !force && typeof opts.checkRevision === "function")
        ? Promise.resolve(opts.checkRevision()).catch(function(){ return null; })
        : Promise.resolve(null);
      return checkP.then(function(liveRev){
        if (destroyed) { acquiring = false; return { acquired: false }; }
        var dirtyNow = typeof opts.isDirty === "function" ? !!opts.isDirty() : true;
        if (liveRev != null && baseRev !== "" && String(liveRev) !== baseRev) {
          acquiring = false;
          emit(dirtyNow ? "overwritten" : "stale_clean", { holder: "", expiresInS: 0 });
          return { acquired: false, overwritten: dirtyNow, staleClean: !dirtyNow };
        }
        return Promise.resolve(typeof opts.acquire === "function" ? opts.acquire(!!force) : { acquired: true }).then(function(res){
          acquiring = false;
          if (destroyed) return { acquired: false };
          if (res && res.acquired === false) {
            emit("locked_by_other", { holder: res.holder || "", expiresInS: res.expiresInS || 0 });
            return res;
          }
          if (res && res.revision != null && baseRev !== "" && String(res.revision) !== baseRev && state === "idle_released") {
            try { if (typeof opts.release === "function") opts.release(false); } catch (_e) {}
            emit(dirtyNow ? "overwritten" : "stale_clean", { holder: "", expiresInS: 0 });
            return { acquired: false, overwritten: dirtyNow, staleClean: !dirtyNow };
          }
          emit("held", { holder: "", expiresInS: (res && res.expiresInS) || 60 });
          startBeat();
          return { acquired: true };
        }).catch(function(){
          acquiring = false;
          return { acquired: false };
        });
      });
    }

    function onPageHide(){ release(true); }
    global.addEventListener("pagehide", onPageHide);

    return {
      touch: function(){ lastActivityMs = Date.now(); graceUntilMs = 0; return ensureLock(false); },
      noteActivity: function(){ lastActivityMs = Date.now(); graceUntilMs = 0; },
      forceAcquire: function(){ return ensureLock(true); },
      markSaved: function(nextRev){
        if (nextRev != null) baseRev = String(nextRev);
        lastActivityMs = Date.now();
        if (state === "held" && postSaveGraceMs > 0) {
          graceUntilMs = Date.now() + postSaveGraceMs;
        } else if (state === "held") {
          release(false, "unlocked");
        }
      },
      markOverwritten: function(){ stopBeat(); emit("overwritten", { holder: "", expiresInS: 0 }); },
      setBaseRevision: function(rev){ baseRev = rev == null ? "" : String(rev); },
      getState: function(){ return state; },
      destroy: function(){
        if (destroyed) return;
        destroyed = true;
        global.removeEventListener("pagehide", onPageHide);
        release(false);
      }
    };
  }
  global.EduOssEditLock = { create: create };
})(window);"""




