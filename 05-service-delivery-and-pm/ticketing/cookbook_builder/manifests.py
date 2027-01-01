"""Custom tab/page manifests and editable-path discovery for the EduOSS Cookbook."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

MAX_TAB_SLOTS = 8
MAX_TAB_TITLE_LEN = 22
MAX_TABLE_COLS = 6

GENERATED_COOKBOOK_PAGES: tuple[str, ...] = (
    "governance/business-glossary-and-metrics.md",
    "architecture/medallion-data-catalog.md",
    "architecture/dual-server-lakehouse.md",
    "governance/data-classification-and-ferpa.md",
    "governance/steward-directory-and-raci.md",
    "runbooks/sop-01-ipeds-fall-enrollment.md",
    "runbooks/sop-02-state-slds-and-nsc-exchange.md",
    "runbooks/dagster-sensors.md",
    "runbooks/new-process-sensors.md",
    "strategy/modernization-and-tco.md",
    "strategy/hecvat-4-rfp-rubric.md",
    "strategy/master-reporting-calendar.md",
    "guides/campus-data-literacy.md",
    "guides/faq-census-vs-live-data.md",
    "guides/policy-data-request-prioritization.md",
    "onboarding/new-analytics-engineer.md",
    "onboarding/vscodium-git-workflow.md",
)

EDITABLE_COOKBOOK_PAGES: tuple[str, ...] = (
    "index.md",
    "cookbook/index.md",
    "cookbook/enrollment-and-census-sql.md",
    "cookbook/retention-and-grad-sql.md",
    "cookbook/dfw-and-net-tuition-sql.md",
    "cookbook/superset-bi-and-rls.md",
    "cookbook/institutional-planning-calendar-sql.md",
    "cookbook/data-refresh-calendar-sql.md",
    "architecture/dual-server-lakehouse.md",
    "architecture/medallion-data-catalog.md",
    "architecture/snapshot-and-restatement.md",
    "architecture/dagster-orchestration-and-drift.md",
    "governance/data-classification-and-ferpa.md",
    "governance/business-glossary-and-metrics.md",
    "governance/column-classification-qa.md",
    "governance/steward-directory-and-raci.md",
    "governance/survey-governance-and-cooldown.md",
    "runbooks/sop-01-ipeds-fall-enrollment.md",
    "runbooks/sop-02-state-slds-and-nsc-exchange.md",
    "runbooks/incident-quarantine-and-drift-triage.md",
    "runbooks/dagster-sensors.md",
    "runbooks/new-process-sensors.md",
    "runbooks/sem-forecast-and-accreditation.md",
    "strategy/modernization-and-tco.md",
    "strategy/hecvat-4-rfp-rubric.md",
    "strategy/master-reporting-calendar.md",
    "guides/campus-data-literacy.md",
    "guides/eduai-self-service-and-verification.md",
    "guides/faq-census-vs-live-data.md",
    "guides/policy-data-request-prioritization.md",
    "onboarding/new-analytics-engineer.md",
    "onboarding/vscodium-git-workflow.md",
)

ALLOWED_CUSTOM_SECTIONS = {
    "cookbook": "SQL Cookbook",
    "governance": "Governance",
    "runbooks": "Operations",
    "guides": "Guides & Strategy",
}


def _is_safe_custom_slug(slug: str) -> bool:
    return bool(slug) and "/" not in slug and "\\" not in slug and ".." not in slug and PurePosixPath(slug).parts == (slug,)


def _is_safe_section_md_path(sec: str, path: str) -> bool:
    if not path or "\\" in path or path.startswith("/"):
        return False
    parts = PurePosixPath(path).parts
    return (
        len(parts) >= 2
        and parts[0] == sec
        and ".." not in parts
        and "." not in parts
        and path.endswith(".md")
    )


def load_custom_tabs(custom_tabs_manifest: Path) -> list[dict[str, str]]:
    """Load user-created Cookbook top tabs from `docs/cookbook/_custom_tabs.json`."""
    if not custom_tabs_manifest.is_file():
        return []
    raw = json.loads(custom_tabs_manifest.read_text(encoding="utf-8"))
    out: list[dict[str, str]] = []
    for item in (raw if isinstance(raw, list) else []):
        if not isinstance(item, dict):
            continue
        slug = str(item.get("slug", "")).strip()
        title = str(item.get("title", "")).strip()[:MAX_TAB_TITLE_LEN]
        path = str(item.get("path", "")).strip()
        if _is_safe_custom_slug(slug) and slug not in ALLOWED_CUSTOM_SECTIONS and path == f"{slug}/index.md" and title:
            out.append({"slug": slug, "title": title, "path": path})
    return out[: max(0, MAX_TAB_SLOTS - 5)]


def get_allowed_sections(custom_tabs_manifest: Path) -> dict[str, str]:
    """Return mapping of section slug -> tab title including custom tabs."""
    merged = dict(ALLOWED_CUSTOM_SECTIONS)
    for ct in load_custom_tabs(custom_tabs_manifest):
        merged[ct["slug"]] = ct["title"]
    return merged


def load_custom_pages(
    custom_pages_manifest: Path,
    custom_tabs_manifest: Path,
) -> list[dict[str, str]]:
    """Load user-created Cookbook KB pages from `docs/cookbook/_custom_pages.json`."""
    if not custom_pages_manifest.is_file():
        return []
    allowed = get_allowed_sections(custom_tabs_manifest)
    raw = json.loads(custom_pages_manifest.read_text(encoding="utf-8"))
    out: list[dict[str, str]] = []
    for item in (raw if isinstance(raw, list) else []):
        if not isinstance(item, dict):
            continue
        sec = str(item.get("section", "")).strip()
        path = str(item.get("path", "")).strip()
        title = str(item.get("title", "")).strip()
        if sec in allowed and _is_safe_section_md_path(sec, path) and title:
            out.append({"section": sec, "path": path, "title": title})
    return out


def get_cookbook_tab_summary(
    custom_tabs_manifest: Path,
    custom_pages_manifest: Path,
) -> dict[str, object]:
    """Return active Cookbook tab metadata and slot budget for the UI and API."""
    core_tabs = [
        {"slug": "home", "title": "Home", "section": "cookbook", "is_custom": False},
        {"slug": "cookbook", "title": "SQL Cookbook", "section": "cookbook", "is_custom": False},
        {"slug": "governance", "title": "Governance", "section": "governance", "is_custom": False},
        {"slug": "operations", "title": "Operations", "section": "runbooks", "is_custom": False},
        {"slug": "guides", "title": "Guides & Strategy", "section": "guides", "is_custom": False},
    ]
    custom_tabs_raw = load_custom_tabs(custom_tabs_manifest)
    custom_tabs = [
        {"slug": ct["slug"], "title": ct["title"], "section": ct["slug"], "is_custom": True}
        for ct in custom_tabs_raw
    ]
    all_tabs = [*core_tabs, *custom_tabs][:MAX_TAB_SLOTS]
    return {
        "tab_count": len(all_tabs),
        "max_tabs": MAX_TAB_SLOTS,
        "max_tab_title_len": MAX_TAB_TITLE_LEN,
        "max_table_cols": MAX_TABLE_COLS,
        "tabs": all_tabs,
        "custom_tabs": [ct["slug"] for ct in custom_tabs_raw],
        "custom_pages": [cp["path"] for cp in load_custom_pages(custom_pages_manifest, custom_tabs_manifest)],
    }


def get_editable_cookbook_pages(
    custom_tabs_manifest: Path,
    custom_pages_manifest: Path,
) -> set[str]:
    """Return all editable relative Markdown paths (all built-in + custom tabs + custom pages)."""
    return (
        set(EDITABLE_COOKBOOK_PAGES)
        | {ct["path"] for ct in load_custom_tabs(custom_tabs_manifest)}
        | {p["path"] for p in load_custom_pages(custom_pages_manifest, custom_tabs_manifest)}
    )
