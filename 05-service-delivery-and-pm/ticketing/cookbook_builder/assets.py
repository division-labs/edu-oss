"""Static CSS, JavaScript editor, and Zensical TOML asset renderers for the EduOSS Cookbook."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.brand_tokens import (
    BRAND_PALETTE,
    FIELD_RADIUS,
    FLAT_PILL_BUTTONS,
    FONT_DISPLAY,
    FONT_MONO,
    FONT_SANS,
    KANBAN_STATUS_PILLS,
)

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


def _load_template(filename: str) -> str:
    """Read a static Cookbook asset template from ``cookbook_builder/templates/``.

    Args:
        filename: Template file name relative to ``TEMPLATES_DIR``.

    Returns:
        UTF-8 template text content.
    """
    return (TEMPLATES_DIR / filename).read_text(encoding="utf-8")


def render_extra_css() -> str:
    """Render unified macOS monochrome + pastel ``extra.css`` aligned with Portal, EduAI & Kanban.

    Returns:
        Interpolated CSS stylesheet string substituting design-system tokens from
        ``scripts/brand_tokens.py``.
    """
    # Resolve Kanban severity pill & flat pill button color tuples from shared tokens.
    p_med = KANBAN_STATUS_PILLS["medium"]
    p_low = KANBAN_STATUS_PILLS["low"]
    p_high = KANBAN_STATUS_PILLS["high"]
    p_urg = KANBAN_STATUS_PILLS["urgent"]
    # Neutral pill and primary/standard/quiet flat pill button styles.
    p_neu = KANBAN_STATUS_PILLS["neutral"]
    btn_pri = FLAT_PILL_BUTTONS["primary"]
    btn_std = FLAT_PILL_BUTTONS["standard"]
    btn_q = FLAT_PILL_BUTTONS["quiet"]
    # Build token substitution dictionary mapping placeholders to shared design tokens.
    replacements = {
        # Typography font stacks shared across Cookbook, Superset, and EduAI.
        "__FONT_SANS__": FONT_SANS,
        "__FONT_DISPLAY__": FONT_DISPLAY,
        "__FONT_MONO__": FONT_MONO,
        # Core light-mode canvas and surface elevation colors.
        "__BG__": BRAND_PALETTE["bg"],
        "__SURFACE__": BRAND_PALETTE["surface"],
        "__SURFACE_SUBTLE__": BRAND_PALETTE["surface_subtle"],
        # Primary ink, body copy, and muted metadata typography colors.
        "__INK__": BRAND_PALETTE["ink"],
        "__TEXT__": BRAND_PALETTE["text"],
        "__MUTED__": BRAND_PALETTE["muted"],
        # Hairline divider border and WCAG-compliant interactive accent color.
        "__BORDER__": BRAND_PALETTE["border"],
        "__BORDER_STRONG__": BRAND_PALETTE["border_strong"],
        "__ACCENT__": BRAND_PALETTE["accent"],
        # Medium-priority Kanban pill background, border, and foreground tokens.
        "__PMED_BG__": p_med.bg,
        "__PMED_BORDER__": p_med.border,
        "__PMED_FG__": p_med.fg,
        # Low-priority Kanban pill tokens.
        "__PLOW_BG__": p_low.bg,
        "__PLOW_BORDER__": p_low.border,
        "__PLOW_FG__": p_low.fg,
        # High-priority Kanban pill tokens.
        "__PHIGH_BG__": p_high.bg,
        "__PHIGH_BORDER__": p_high.border,
        "__PHIGH_FG__": p_high.fg,
        # Urgent-priority Kanban pill tokens.
        "__PURG_BG__": p_urg.bg,
        "__PURG_BORDER__": p_urg.border,
        "__PURG_FG__": p_urg.fg,
        # Neutral status pill tokens and shared input field radius.
        "__PNEU_BG__": p_neu.bg,
        "__PNEU_BORDER__": p_neu.border,
        "__PNEU_FG__": p_neu.fg,
        "__FIELD_RADIUS__": FIELD_RADIUS,
        # Primary CTA flat-pill button colors (default, hover, border, label).
        "__BTN_PRI_BG__": btn_pri.bg,
        "__BTN_PRI_HOVER__": btn_pri.hover_bg,
        "__BTN_PRI_BORDER__": btn_pri.border,
        "__BTN_PRI_FG__": btn_pri.fg,
        # Standard secondary flat-pill button colors.
        "__BTN_STD_BG__": btn_std.bg,
        "__BTN_STD_HOVER__": btn_std.hover_bg,
        "__BTN_STD_BORDER__": btn_std.border,
        "__BTN_STD_FG__": btn_std.fg,
        # Quiet ghost flat-pill button colors.
        "__BTN_Q_BG__": btn_q.bg,
        "__BTN_Q_HOVER__": btn_q.hover_bg,
        "__BTN_Q_BORDER__": btn_q.border,
        "__BTN_Q_FG__": btn_q.fg,
    }
    # Load CSS template and substitute each placeholder token sequentially.
    text = _load_template("extra.css.tmpl")
    for token, val in replacements.items():
        text = text.replace(token, val)
    return text


def render_editor_js(
    editable_set: set[str],
    tab_summary: dict[str, object],
) -> str:
    """Render the shared Pop-Up Sheet Editor & card-stack fade ``cookbook-editor.js``.

    Args:
        editable_set: Set of relative Markdown paths editable through the UI.
        tab_summary: Active tab inventory and slot budget dict from
            ``get_cookbook_tab_summary``.

    Returns:
        Rendered JavaScript bundle string with JSON manifests embedded.
    """
    # Serialize editable page list and tab budget JSON for client-side injection.
    extra_editable_json = json.dumps(sorted(editable_set))
    tab_summary_json = json.dumps(tab_summary)
    return (
        _load_template("cookbook-editor.js.tmpl")
        # Inject sorted editable paths and active tab inventory into JS bundle.
        .replace("__EDITABLE_PAGES__", extra_editable_json)
        .replace("__TAB_SUMMARY__", tab_summary_json)
    )


def render_zensical_toml(
    cookbook_url: str,
    custom_tabs: list[dict[str, str]],
    custom_pages: list[dict[str, str]],
    allowed_custom_sections: dict[str, str],
) -> str:
    r"""Render ``zensical.toml`` navigation and theme configuration.

    Args:
        cookbook_url: Public Cookbook root URL written to ``site_url``.
        custom_tabs: User-created top-level tab descriptors.
        custom_pages: User-created Markdown page descriptors.
        allowed_custom_sections: Mapping of valid section slugs to display titles.

    Returns:
        Rendered TOML configuration string for Zensical static site builds.
    """
    custom_nav_lines: dict[str, list[str]] = {sec: [] for sec in allowed_custom_sections}
    # Append custom pages into their owning built-in section's navigation block.
    for cp in custom_pages:
        if cp["section"] in custom_nav_lines:
            custom_nav_lines[cp["section"]].append(f'    {{ "{cp["title"]}" = "{cp["path"]}" }},')

    # Build top-level TOML nav arrays for each user-created custom tab and its pages.
    custom_tab_nav_blocks: list[str] = []
    for ct in custom_tabs:
        ct_pages = [f'    {{ "{ct["title"]}" = "{ct["path"]}" }},']
        # Collect any custom pages filed under this custom tab's slug.
        for cp in custom_pages:
            if cp["section"] == ct["slug"]:
                ct_pages.append(f'    {{ "{cp["title"]}" = "{cp["path"]}" }},')
        # Format TOML nested array block for this custom top tab.
        custom_tab_nav_blocks.append(f'  {{ "{ct["title"]}" = [\n' + "\n".join(ct_pages) + "\n  ] },")

    # Substitute Cookbook URL, section extras, and custom top-tab nav blocks into TOML.
    replacements = {
        "__COOKBOOK_URL__": cookbook_url,
        "__NAV_COOKBOOK_EXTRA__": "\n".join(custom_nav_lines["cookbook"]),
        "__NAV_GOV_EXTRA__": "\n".join(custom_nav_lines["governance"]),
        # Inject runbooks, guides, and custom top-level navigation entries.
        "__NAV_RUN_EXTRA__": "\n".join(custom_nav_lines["runbooks"]),
        "__NAV_GUIDE_EXTRA__": "\n".join(custom_nav_lines["guides"]),
        "__NAV_CUSTOM_TABS__": "\n".join(custom_tab_nav_blocks),
    }
    # Load `zensical.toml.tmpl` and replace all placeholder tokens sequentially.
    text = _load_template("zensical.toml.tmpl")
    for token, val in replacements.items():
        text = text.replace(token, val)
    return text
