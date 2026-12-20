"""Canonical edu-oss UI design tokens shared across Portal, EduAI, and Frappe Kanban."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PillToken:
    """Semantic pill surface, border, and foreground colors."""

    bg: str
    border: str
    fg: str


BRAND_PALETTE: dict[str, str] = {
    "bg": "#fafafa",
    "surface": "#ffffff",
    "surface_subtle": "#f8fafc",
    "border": "rgba(15, 23, 42, 0.08)",
    "border_strong": "rgba(15, 23, 42, 0.14)",
    "ink": "#111827",
    "text": "#1f2937",
    "muted": "#6b7280",
    "accent": "#2563eb",
    "ok": "#059669",
}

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
