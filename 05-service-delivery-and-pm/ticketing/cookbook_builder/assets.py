"""Static CSS, JavaScript editor, and Zensical TOML asset renderers for the EduOSS Cookbook."""

from __future__ import annotations

import json
from pathlib import Path

from eduoss.core.brand_tokens import brand_css_replacements, render_edit_lock_client_js

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

CSS_PARTIALS: tuple[str, ...] = (
    "css/01_tokens_and_shell.css",
    "css/02_buttons_and_sidebar.css",
    "css/03_cards_and_search.css",
    "css/04_typography_and_tables.css",
    "css/05_editor_modal.css",
)

JS_PARTIALS: tuple[str, ...] = (
    "js/01_manifest_and_nav.js",
    "js/02_markdown_codec.js",
    "js/03_editor_modal.js",
    "js/04_search_and_controls.js",
    "js/05_page_runtime.js",
)


def _load_template(filename: str) -> str:
    return (TEMPLATES_DIR / filename).read_text(encoding="utf-8")


def _load_partials(partials: tuple[str, ...]) -> str:
    return "".join(_load_template(rel) for rel in partials)


def render_extra_css() -> str:
    """Render unified macOS monochrome + pastel `extra.css` aligned with Portal, EduAI & Kanban."""
    text = _load_partials(CSS_PARTIALS)
    for token, val in brand_css_replacements().items():
        text = text.replace(token, val)
    return text


def render_editor_js(
    editable_set: set[str],
    tab_summary: dict[str, object],
) -> str:
    """Render the shared Pop-Up Sheet Editor & card-stack fade `cookbook-editor.js`."""
    extra_editable_json = json.dumps(sorted(editable_set))
    tab_summary_json = json.dumps(tab_summary)
    body = (
        render_edit_lock_client_js() + "\n"
        + _load_partials(JS_PARTIALS)
        .replace("__EDITABLE_PAGES__", extra_editable_json)
        .replace("__TAB_SUMMARY__", tab_summary_json)
    )
    return f"(function () {{\n{body}}})();\n"


def render_zensical_toml(
    cookbook_url: str,
    custom_tabs: list[dict[str, str]],
    custom_pages: list[dict[str, str]],
    allowed_custom_sections: dict[str, str],
) -> str:
    r"""Render `zensical.toml` navigation and theme configuration."""
    custom_nav_lines: dict[str, list[str]] = {sec: [] for sec in allowed_custom_sections}
    for cp in custom_pages:
        if cp["section"] in custom_nav_lines:
            custom_nav_lines[cp["section"]].append(f'    {{ "{cp["title"]}" = "{cp["path"]}" }},')

    custom_tab_nav_blocks: list[str] = []
    for ct in custom_tabs:
        ct_pages = [f'    {{ "{ct["title"]}" = "{ct["path"]}" }},']
        for cp in custom_pages:
            if cp["section"] == ct["slug"]:
                ct_pages.append(f'    {{ "{cp["title"]}" = "{cp["path"]}" }},')
        custom_tab_nav_blocks.append(f'  {{ "{ct["title"]}" = [\n' + "\n".join(ct_pages) + "\n  ] },")

    replacements = {
        "__COOKBOOK_URL__": cookbook_url,
        "__NAV_COOKBOOK_EXTRA__": "\n".join(custom_nav_lines["cookbook"]),
        "__NAV_GOV_EXTRA__": "\n".join(custom_nav_lines["governance"]),
        "__NAV_RUN_EXTRA__": "\n".join(custom_nav_lines["runbooks"]),
        "__NAV_GUIDE_EXTRA__": "\n".join(custom_nav_lines["guides"]),
        "__NAV_CUSTOM_TABS__": "\n".join(custom_tab_nav_blocks),
    }
    text = _load_template("zensical.toml.tmpl")
    for token, val in replacements.items():
        text = text.replace(token, val)
    return text
