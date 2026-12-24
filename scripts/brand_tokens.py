"""Canonical edu-oss UI design tokens shared across Portal, EduAI, and Frappe Kanban."""

from __future__ import annotations

from dataclasses import dataclass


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

