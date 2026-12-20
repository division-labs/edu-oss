"""Build the Zensical Data Cookbook (:3080) from Git SOPs, dbt schemas, glossary YAML, and live BI metadata."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import yaml
from dotenv import load_dotenv

load_dotenv()

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.brand_tokens import (
    BRAND_PALETTE,
    FIELD_RADIUS,
    FLAT_PILL_BUTTONS,
    FONT_DISPLAY,
    FONT_MONO,
    FONT_SANS,
    KANBAN_STATUS_PILLS,
)

COOKBOOK_DIR = Path(os.getenv("COOKBOOK_WORK_DIR", str(REPO_ROOT / "data" / "cookbook")))
COOKBOOK_SOURCE_DIR = Path(os.getenv("COOKBOOK_SOURCE_DIR", str(REPO_ROOT / "docs" / "cookbook")))
DOCS_DIR = COOKBOOK_DIR / "docs"
SITE_DIR = COOKBOOK_DIR / "site"

MAX_TAB_SLOTS = 8
MAX_TAB_TITLE_LEN = 22

GENERATED_COOKBOOK_PAGES: tuple[str, ...] = (
    "governance/business-glossary-and-metrics.md",
    "architecture/medallion-data-catalog.md",
    "architecture/dual-server-lakehouse.md",
    "governance/data-classification-and-ferpa.md",
    "governance/steward-directory-and-raci.md",
    "runbooks/sop-01-ipeds-fall-enrollment.md",
    "strategy/modernization-and-tco.md",
    "strategy/hecvat-4-rfp-rubric.md",
    "strategy/master-reporting-calendar.md",
    "guides/campus-data-literacy.md",
    "guides/faq-census-vs-live-data.md",
    "guides/policy-data-request-prioritization.md",
    "onboarding/new-analytics-engineer.md",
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
    "runbooks/sem-forecast-and-accreditation.md",
    "strategy/modernization-and-tco.md",
    "strategy/hecvat-4-rfp-rubric.md",
    "strategy/master-reporting-calendar.md",
    "guides/campus-data-literacy.md",
    "guides/eduai-self-service-and-verification.md",
    "guides/faq-census-vs-live-data.md",
    "guides/policy-data-request-prioritization.md",
    "onboarding/new-analytics-engineer.md",
)
CUSTOM_PAGES_MANIFEST = COOKBOOK_SOURCE_DIR / "_custom_pages.json"
CUSTOM_TABS_MANIFEST = COOKBOOK_SOURCE_DIR / "_custom_tabs.json"
ALLOWED_CUSTOM_SECTIONS = {
    "cookbook": "SQL Cookbook",
    "governance": "Governance",
    "runbooks": "Operations",
    "guides": "Guides & Strategy",
}


def load_custom_tabs() -> list[dict[str, str]]:
    """Load user-created Cookbook top tabs from `docs/cookbook/_custom_tabs.json`."""
    if not CUSTOM_TABS_MANIFEST.is_file():
        return []
    raw = json.loads(CUSTOM_TABS_MANIFEST.read_text(encoding="utf-8"))
    out: list[dict[str, str]] = []
    for item in (raw if isinstance(raw, list) else []):
        if not isinstance(item, dict):
            continue
        slug = str(item.get("slug", "")).strip()
        title = str(item.get("title", "")).strip()[:MAX_TAB_TITLE_LEN]
        path = str(item.get("path", "")).strip()
        if slug and slug not in ALLOWED_CUSTOM_SECTIONS and path == f"{slug}/index.md" and title:
            out.append({"slug": slug, "title": title, "path": path})
    return out[: max(0, MAX_TAB_SLOTS - 5)]


def get_allowed_sections() -> dict[str, str]:
    """Return mapping of section slug -> tab title including custom tabs."""
    merged = dict(ALLOWED_CUSTOM_SECTIONS)
    for ct in load_custom_tabs():
        merged[ct["slug"]] = ct["title"]
    return merged


def get_cookbook_tab_summary() -> dict[str, object]:
    """Return active Cookbook tab metadata and slot budget for the UI and API."""
    core_tabs = [
        {"slug": "home", "title": "Home", "section": "cookbook", "is_custom": False},
        {"slug": "cookbook", "title": "SQL Cookbook", "section": "cookbook", "is_custom": False},
        {"slug": "governance", "title": "Governance", "section": "governance", "is_custom": False},
        {"slug": "operations", "title": "Operations", "section": "runbooks", "is_custom": False},
        {"slug": "guides", "title": "Guides & Strategy", "section": "guides", "is_custom": False},
    ]
    custom_tabs_raw = load_custom_tabs()
    custom_tabs = [
        {"slug": ct["slug"], "title": ct["title"], "section": ct["slug"], "is_custom": True}
        for ct in custom_tabs_raw
    ]
    all_tabs = [*core_tabs, *custom_tabs][:MAX_TAB_SLOTS]
    return {
        "tab_count": len(all_tabs),
        "max_tabs": MAX_TAB_SLOTS,
        "max_tab_title_len": MAX_TAB_TITLE_LEN,
        "tabs": all_tabs,
        "custom_tabs": [ct["slug"] for ct in custom_tabs_raw],
        "custom_pages": [cp["path"] for cp in load_custom_pages()],
    }


def load_custom_pages() -> list[dict[str, str]]:
    """Load user-created Cookbook KB pages from `docs/cookbook/_custom_pages.json`."""
    if not CUSTOM_PAGES_MANIFEST.is_file():
        return []
    allowed = get_allowed_sections()
    raw = json.loads(CUSTOM_PAGES_MANIFEST.read_text(encoding="utf-8"))
    out: list[dict[str, str]] = []
    for item in (raw if isinstance(raw, list) else []):
        if not isinstance(item, dict):
            continue
        sec = str(item.get("section", "")).strip()
        path = str(item.get("path", "")).strip()
        title = str(item.get("title", "")).strip()
        if sec in allowed and path.startswith(f"{sec}/") and path.endswith(".md") and title:
            out.append({"section": sec, "path": path, "title": title})
    return out


def get_editable_cookbook_pages() -> set[str]:
    """Return all editable relative Markdown paths (all built-in + custom tabs + custom pages)."""
    return (
        set(EDITABLE_COOKBOOK_PAGES)
        | {ct["path"] for ct in load_custom_tabs()}
        | {p["path"] for p in load_custom_pages()}
    )

COOKBOOK_URL = os.getenv("COOKBOOK_PUBLIC_URL", os.getenv("COOKBOOK_URL", "http://127.0.0.1:3080")).rstrip("/")
SUPERSET_URL = os.getenv("SUPERSET_PUBLIC_URL", os.getenv("SUPERSET_URL", "http://127.0.0.1:8088")).rstrip("/")
FRAPPE_URL = os.getenv("FRAPPE_PUBLIC_URL", os.getenv("FRAPPE_URL", "http://127.0.0.1:8089")).rstrip("/")
OPENMETADATA_URL = os.getenv("OPENMETADATA_PUBLIC_URL", os.getenv("OPENMETADATA_HOST", "http://127.0.0.1:8585")).rstrip("/")
DAGSTER_URL = os.getenv("DAGSTER_PUBLIC_URL", os.getenv("DAGSTER_URL", "http://127.0.0.1:3000")).rstrip("/")
EDUAI_URL = os.getenv("EDUAI_PUBLIC_URL", f"http://127.0.0.1:{os.getenv('IR_AI_PORT', '8502')}").rstrip("/")
MINIO_CONSOLE_URL = os.getenv("MINIO_CONSOLE_URL", "http://127.0.0.1:9001").rstrip("/")


def _load_bi_snapshot_summary() -> dict[str, object]:
    """Read schema dimension values (campuses, colleges, latest term) without dumping data rows."""
    return {
        "latest_fall_term": "20253",
        "campuses": ["CAMP_01", "CAMP_02", "CAMP_03", "CAMP_ONL"],
        "colleges": ["ARTS", "BUS", "EDU", "ENG", "HLTH"],
    }


def _render_business_glossary_markdown() -> str:
    glossary = yaml.safe_load(
        (REPO_ROOT / "03-data-governance" / "glossary" / "higher_ed_business_glossary.yaml").read_text(
            encoding="utf-8"
        )
    )["glossary"]
    lines = [
        "# Business Glossary & Official Metric Variants",
        "",
        f"> **Governing Body:** {glossary['domain_committee']}  ",
        f"> **Stewardship Standard:** {glossary['stewardship_standard']}  ",
        f"> **Catalog Sync:** Verified continuously via `test_glossary_semantic_parity.py` and published to [OpenMetadata]({OPENMETADATA_URL}/).",
        "",
        '!!! tip "Why Named Variants Matter"',
        "    Different campus audiences legitimately need different grains of the same concept (for example, *Unduplicated Institutional Headcount* vs. *College Primary-Plan Headcount* vs. *Duplicated Multi-Major Headcount*). Rather than letting units invent silent spreadsheets, `edu-oss` names and governs every official variant.",
        "",
        "## Quick Reference Matrix",
        "",
        "| Term | Domain Owner | Snapshot | Sensitivity | FERPA | dbt Models |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for term in glossary["terms"]:
        models = ", ".join(f"`{m}`" for m in term.get("dbt_models", []))
        lines.append(
            f"| [{term['name']}](#{term['id']}) | `{term['domain_owner']}` | `{term['snapshot_rule']}` | "
            f"`{term['sensitivity_level']}` | `{term['ferpa_tier']}` | {models} |"
        )
    lines.append("")
    lines.append("## Canonical Definitions & Disambiguation Variants")
    lines.append("")
    for term in glossary["terms"]:
        lines.append(f"### {term['name']} {{#{term['id']}}}")
        lines.append("")
        lines.append(
            f"- **Owner:** `{term['domain_owner']}` · **Snapshot Rule:** `{term['snapshot_rule']}` · "
            f"**Classification:** `{term['sensitivity_level']}` × `{term['ferpa_tier']}`"
        )
        lines.append(f"- **Definition:** {term['definition']}")
        if term.get("formula"):
            lines.append(f"- **Formula:** `{term['formula']}`")
        if term.get("dbt_models"):
            lines.append("- **Certified Models:** " + ", ".join(f"`{m}`" for m in term["dbt_models"]))
        if term.get("variants"):
            lines.append("- **Named Institutional Variants:**")
            for v in term["variants"]:
                lines.append(f"  - **{v['name']}:** `{v['rule']}`")
        lines.append("")
    return "\n".join(lines)


def _render_medallion_catalog_markdown() -> str:
    models_root = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "models"
    schema_files = [
        ("Bronze Staging (Raw Sources)", models_root / "staging" / "schema.yml"),
        ("Silver Standardized & Conformed", models_root / "silver" / "schema.yml"),
        ("Quarantine Exception Views", models_root / "quarantine" / "schema.yml"),
        ("Gold Marts — Institutional Research", models_root / "marts" / "ir" / "schema.yml"),
        ("Gold Marts — Federal & State Statutory", models_root / "marts" / "federal" / "schema.yml"),
        ("Gold Marts — Finance & Net Tuition", models_root / "marts" / "finance" / "schema.yml"),
        ("Semantic Layer (Certified BI & EduAI)", models_root / "semantic" / "schema.yml"),
    ]

    lines = [
        "# Medallion Data Catalog & Sensitivity Matrix",
        "",
        (
            "This catalog is generated directly from dbt `schema.yml` contracts and synchronized to **OpenMetadata** (`:8585`). "
            "Only models marked **`L1_Public`** or **`L2_Internal`** are exported to the BI DuckDB snapshot (`university_lakehouse_bi.duckdb`) for **Apache Superset** and **EduAI**."
        ),
        "",
        "```mermaid",
        "flowchart LR",
        '    S1["Server 1 OLTP<br/>PostgreSQL 16 + PgBouncer<br/>(L4_Restricted PII/Aid)"] -->|dlt CDC / Extract| BR["Bronze & Staging<br/>MinIO Parquet + DuckDB<br/>(L3/L4 Raw)"]',
        '    BR --> SI["Silver Conformed & SCD2<br/>Snapshots + Crosswalks<br/>(L3_Confidential)"]',
        '    SI -->|Unmapped Codes / Orphan Aid| QA["Quarantine Views<br/>main_quarantine.*<br/>(P2/P3 Frappe Alerts)"]',
        '    SI --> GO["Gold Marts & Semantic<br/>L1_Public / L2_Internal<br/>(n < 10 Suppressed)"]',
        '    SI -->|Student-Level ACTS & Survey Frame| GS["Gold Restricted<br/>L4_Restricted<br/>(Never Exported to BI)"]',
        '    GO -->|BI DuckDB Snapshot| BI["Superset (:8088) & EduAI (:8502)"]',
        "```",
        "",
    ]

    for section_title, yml_path in schema_files:
        if not yml_path.exists():
            continue
        data = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
        entries = list(data.get("models", []))
        for src in data.get("sources", []):
            src_name = src.get("name", "source")
            for tbl in src.get("tables", []):
                entries.append(
                    {
                        "name": f"{src_name}.{tbl['name']}",
                        "description": tbl.get("description", ""),
                        "meta": tbl.get("meta", {}),
                        "columns": tbl.get("columns", []),
                    }
                )
        if not entries:
            continue

        lines.append(f"## {section_title}")
        lines.append("")
        lines.append("| Model / Table | Sensitivity | FERPA Tier | BI / EduAI | Domain Owner | Description |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :--- |")
        for m in entries:
            meta = m.get("meta", {}) or {}
            sens = str(meta.get("sensitivity_level", "L3_Confidential"))
            ferpa = str(meta.get("ferpa_tier", "T4_FERPA_Record"))
            owner = str(meta.get("domain_owner", "IR_Director"))
            bi_ok = "Allowed" if sens in {"L1_Public", "L2_Internal"} else "Blocked"
            desc = str(m.get("description", "")).replace("\n", " ").strip()
            if len(desc) > 120:
                desc = desc[:117] + "..."
            lines.append(f"| `{m['name']}` | `{sens}` | `{ferpa}` | **{bi_ok}** | `{owner}` | {desc} |")
        lines.append("")

        for m in entries:
            cols = m.get("columns", []) or []
            meta = m.get("meta", {}) or {}
            sens = str(meta.get("sensitivity_level", "L3_Confidential"))
            if sens in {"L1_Public", "L2_Internal"} and cols:
                lines.append(f'??? info "Column Dictionary: `{m["name"]}` ({len(cols)} columns)"')
                lines.append("")
                lines.append("    | Column | Description |")
                lines.append("    | :--- | :--- |")
                for c in cols:
                    cdesc = str(c.get("description", "")).replace("\n", " ").strip() or "Governed metric/dimension attribute."
                    lines.append(f"    | `{c['name']}` | {cdesc} |")
                lines.append("")

    return "\n".join(lines)


def _write_pages() -> int:
    if DOCS_DIR.exists():
        shutil.rmtree(DOCS_DIR)
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    (DOCS_DIR / "stylesheets").mkdir(parents=True, exist_ok=True)
    (DOCS_DIR / "javascripts").mkdir(parents=True, exist_ok=True)

    bi_info = _load_bi_snapshot_summary()
    latest_fall = str(bi_info["latest_fall_term"])
    raw_campuses = bi_info["campuses"]
    raw_colleges = bi_info["colleges"]
    campuses_csv = ", ".join(f"`{c}`" for c in (raw_campuses if isinstance(raw_campuses, list) else []))
    colleges_csv = ", ".join(f"`{c}`" for c in (raw_colleges if isinstance(raw_colleges, list) else []))

    kb_dir = REPO_ROOT / "05-service-delivery-and-pm" / "kb-sops"
    literacy_md = (REPO_ROOT / "04-bi-and-analytics" / "Campus-Data-Literacy-Guide.md").read_text(encoding="utf-8")
    charter_raw = (REPO_ROOT / "03-data-governance" / "Data-Governance-Charter-and-FERPA-Policy.md").read_text(encoding="utf-8")
    raci_md = (REPO_ROOT / "07-executive-strategy-and-tco" / "Org-Chart-and-Central-IT-RACI.md").read_text(encoding="utf-8")
    tco_md = (
        (REPO_ROOT / "07-executive-strategy-and-tco" / "3-Year-Modernization-Memo.md").read_text(encoding="utf-8")
        + "\n\n---\n\n"
        + (REPO_ROOT / "07-executive-strategy-and-tco" / "5-Year-TCO-Model.md").read_text(encoding="utf-8")
    )
    hecvat_md = (REPO_ROOT / "07-executive-strategy-and-tco" / "HECVAT-4-RFP-Rubric.md").read_text(encoding="utf-8")
    calendar_md = (REPO_ROOT / "06-federal-reporting-accreditation-plan" / "Master-Reporting-Calendar.md").read_text(encoding="utf-8")
    adr_md = (
        (REPO_ROOT / "01-oltp-olap-and-dba" / "ADR-001-Dual-Server-Lakehouse.md")
        .read_text(encoding="utf-8")
        .replace("([`benchmarks.md`](./benchmarks.md))", "(see `01-oltp-olap-and-dba/benchmarks.md` in Git)")
        .replace("[`benchmarks.md`](./benchmarks.md)", "`01-oltp-olap-and-dba/benchmarks.md`")
    )
    policy_md = (
        (kb_dir / "Policy-Data-Request-Prioritization.md")
        .read_text(encoding="utf-8")
        .replace("[`FAQ-Census-vs-Live-Data.md`](./FAQ-Census-vs-Live-Data.md)", "[FAQ: Census vs. Live Banner](faq-census-vs-live-data.md)")
    )

    charter_md = (
        "## Quick Reference: Orthogonal `Sensitivity` × `FERPA` & `n < 10` Suppression\n\n"
        '!!! info "Statute-Agnostic Sensitivity (`L1`–`L4`) + Statutory FERPA (`T1`–`T4`)"\n'
        "    `Sensitivity` controls **where data can live and who can query it** (`L1`/`L2` enter BI & EduAI; `L3`/`L4` are blocked), while `FERPA` captures **legal classification under 34 CFR Part 99** (`T3_Directory_Info` + `has_ferpa_directory_opt_out`, `T4_FERPA_Record`).\n\n"
        '??? example "Illustrative Example: Primary + Complementary `n < 10` Suppression (`mart_ipeds_retention`)"\n\n'
        "    When one subgroup cell has `1 <= n < 10` (`SUPPRESSED_PRIMARY`), its complementary peer subgroup is also masked (`SUPPRESSED_COMPLEMENTARY`) so users cannot subtract the visible peer from the published college total to recover the small cell.\n\n"
        "---\n\n"
        + charter_raw
    )

    masthead = (
        '<div class="edu-masthead" markdown>\n'
        '<div class="edu-masthead-kicker">INSTITUTIONAL RESEARCH &amp; ANALYTICS &bull; DATA COOKBOOK</div>\n'
        "<h1>Institutional Data Cookbook</h1>\n"
        '<p class="edu-masthead-sub">Official metric definitions, certified DuckDB SQL recipes, dbt Medallion contracts, FERPA classification rules, and statutory reporting runbooks for IR analysts and analytics engineers.</p>\n'
        "</div>\n\n"
    )

    home_md = f"""{masthead}## Core Practice Areas

<div class="grid cards" markdown>

-   :lucide-bar-chart-3:{{ .lg .middle }} **SQL & BI Cookbook**

    ---

    Copy-paste DuckDB SQL recipes for Headcount, SCH, FTFT Retention, Gateway DFW, Net Tuition, and Superset RLS.

    [Open SQL Cookbook](cookbook/index.md) · [Superset BI & RLS](cookbook/superset-bi-and-rls.md)

-   :lucide-workflow:{{ .lg .middle }} **Architecture & Medallion Catalog**

    ---

    Dual-Server OLTP/OLAP design, dbt `schema.yml` sensitivity matrix, term snapshots, and Dagster `03:30 AM` ELT.

    [Medallion Data Catalog](architecture/medallion-data-catalog.md) · [Snapshots & Restatements](architecture/snapshot-and-restatement.md)

-   :lucide-shield-check:{{ .lg .middle }} **Governance, Glossary & FERPA**

    ---

    Orthogonal `Sensitivity` (`L1`–`L4`) × `FERPA` (`T1`–`T4`), canonical metric variants, `n < 10` masking, and IRB rules.

    [Business Glossary & Variants](governance/business-glossary-and-metrics.md) · [Dual-Axis Classification](governance/data-classification-and-ferpa.md)

-   :lucide-clipboard-check:{{ .lg .middle }} **Statutory Reporting & Ops Runbooks**

    ---

    IPEDS EF1/GR, State SLDS 10-rule edit checks, NSC StudentTracker 3.0, quarantine triage, and analyst onboarding.

    [SOP-01: IPEDS](runbooks/sop-01-ipeds-fall-enrollment.md) · [SOP-02: SLDS & NSC](runbooks/sop-02-state-slds-and-nsc-exchange.md) · [Triage](runbooks/incident-quarantine-and-drift-triage.md)

</div>

## Analyst Quick-Reference: Common Analytical Gotchas

| Analytical Question | Canonical Rule & Where to Look |
| :--- | :--- |
| **Which headcount or SCH variant should I use?** | Use `headcount_by_student_campus` for institutional unduplicated headcount, `headcount_primary_plan` for college reporting, and `sch_by_class_campus` for instructional load. See [Business Glossary & Variants](governance/business-glossary-and-metrics.md). |
| **How do post-EOT grade appeals work vs. formal restatements?** | Routine grade appeals populate `amended_grade` (`COALESCE(amended_grade, final_grade)`) without changing `snapshot_version`; material ETL defects increment `snapshot_version` under dual control. See [Snapshots & Restatements](architecture/snapshot-and-restatement.md). |
| **Why is a model missing from `university_lakehouse_bi.duckdb`?** | Only `L1_Public` and `L2_Internal` Gold/Semantic models export to BI & EduAI; `L3_Confidential` and `L4_Restricted` models (ACTS, Survey Frame, Financial Aid) stay in the lakehouse. See [Medallion Data Catalog](architecture/medallion-data-catalog.md). |
| **Why are subgroups masked as `Suppressed (n < 10)`?** | `mart_ipeds_retention` and `mart_ipeds_fall_enrollment_gr` apply primary (`1 <= n < 10`) and complementary masking to prevent back-calculation. See [Dual-Axis Classification & FERPA](governance/data-classification-and-ferpa.md). |
| **Where do unmapped program or aid records go?** | Unmapped codes never drop silently — inspect `main_quarantine.quarantine_unmapped_programs` and `quarantine_orphan_aid`. See [Incident & Quarantine Triage](runbooks/incident-quarantine-and-drift-triage.md). |
| **Why do live SIS screens differ from certified census tables?** | Certified tables freeze on `days_from_census = 0` (`snapshot_type = 'census'`) via `dim_academic_calendar`. See [FAQ: Census vs. Live Banner](guides/faq-census-vs-live-data.md). |

## Domain Steward Sign-Off Directory

| Domain & Data Scope | Owning Steward | Key Approvals & Governance Artifacts |
| :--- | :--- | :--- |
| **Student Records, Census, Residency, Opt-Outs & Program Crosswalks** | `University Registrar` | `seed_program_plan_crosswalk.csv`, `T3_Directory_Info` opt-outs · [RACI](governance/steward-directory-and-raci.md) |
| **Financial Aid, Pell Eligibility, Fund Codes & Tuition Discounting** | `Financial Aid Director` / `CFO Budget` | `ref_aid_fund_codes`, `UNRESTRICTED_OP` vs `RESTRICTED_ENDOW` · [DFW & NTR SQL](cookbook/dfw-and-net-tuition-sql.md) |
| **Course Catalog, Gateway DFW & Academic Affairs** | `Provost Academic Affairs` | `mart_course_bottlenecks`, `mart_ipeds_retention` · [Retention & Grad SQL](cookbook/retention-and-grad-sql.md) |
| **IPEDS, State SLDS, NSC, Surveys & Strategic KPIs** | `IR Director` | Dual-control `snapshot_version` restatements, statutory filings · [Master Calendar](strategy/master-reporting-calendar.md) |

## Platform Architecture & Overnight Cadence

```mermaid
flowchart LR
    S1["Server 1 (OLTP)<br/>Postgres 16 + PgBouncer"] --> DLT["dlt Bronze<br/>SIS · Slate · Canvas · NSC"]
    DLT --> DBT["dbt Core + DuckDB<br/>Silver · Snapshots · Gold"]
    DBT --> OM["OpenMetadata (:8585)<br/>Lineage & Glossary"]
    DBT --> BI["Superset (:8088) & EduAI (:8502)<br/>L1/L2 Only + RLS"]
    DBT --> STAT["Phase 6 Exports<br/>IPEDS · SLDS · NSC · SEM"]
    DBT -.->|Quarantine / Drift| FR["Frappe Helpdesk (:8089)<br/>4-Tier SLA Triage"]
```

!!! info "Automated 03:30 AM ET Pipeline Refresh"
    Dagster (`eduoss_daily_elt_job`) refreshes Bronze ingestion, dbt Medallion models/snapshots/tests, MinIO `lakehouse-gold` Parquet, `university_lakehouse_bi.duckdb`, Superset Redis cache, OpenMetadata sync, and Phase 6 exports nightly at `03:30 AM` ET.

## Local Service Consoles & Dev Credentials

| Platform | Purpose | Local Credentials & Access | Endpoint |
| :--- | :--- | :--- | :--- |
| **Apache Superset (Certified BI)** | 5-Tab Executive Analytics, Automated RLS (`EduOSS_Provost`, `EduOSS_Dean_ENG`), SQL Lab | `admin` / `admin` · `provost_user`/`provost`, `dean_eng_user`/`deaneng` | [`{SUPERSET_URL}/superset/dashboard/eduoss-executive-command-center/`]({SUPERSET_URL}/superset/dashboard/eduoss-executive-command-center/) |
| **EduAI (Local Chat)** | Sensitivity-gated local Ollama Text-to-SQL + Superset & Frappe verification | Server-enforced RBAC (`IR_AI_ROLE` / `X-Eduoss-Role`) | [`{EDUAI_URL}/`]({EDUAI_URL}/) |
| **Dagster OSS** | Asset orchestration, `03:30 AM` ET overnight ELT, calendar & MAD drift sensors | Local UI (no login in dev) | [`{DAGSTER_URL}/`]({DAGSTER_URL}/) |
| **OpenMetadata Catalog** | Column lineage, Domain Stewards, Business Glossary & synced dbt Data Quality | `admin@open-metadata.org` / `admin` | [`{OPENMETADATA_URL}/`]({OPENMETADATA_URL}/) |
| **Frappe Helpdesk & `EduOSS Hub`** | 4-Tier SLA Service Desk, `EduOSS Triage Board` Kanban & PM Dashboard | `Administrator` / `admin` · `ir_analyst@eduoss.local` / `analyst` | [`{FRAPPE_URL}/helpdesk`]({FRAPPE_URL}/helpdesk) |
| **MinIO S3 Console** | Versioned Bronze/Silver/Gold Zstd Parquet & statutory compliance archives | `minioadmin` / `change_me_local_minio` | [`{MINIO_CONSOLE_URL}/`]({MINIO_CONSOLE_URL}/) |
"""

    snapshot_md = f"""# Term Snapshot & Dual-Control Restatement Policy

## 1. Two-Layer Snapshot Architecture

Transactional SIS systems continually mutate as students add/drop classes, submit retroactive medical withdrawals, or receive post-semester grade changes. To guarantee reproducible federal (IPEDS), state (SLDS), and Board reporting, `edu-oss` enforces a **Two-Layer Snapshot Architecture**:

```mermaid
stateDiagram-v2
    [*] --> Live_SIS: Registration & Grading Open
    Live_SIS --> Census_Freeze: 10th Instructional Day (days_from_census = 0)
    Census_Freeze --> Official_Filing: snapshot_type='census', snapshot_version=1
    Live_SIS --> EOT_Freeze: End of Term Grading
    EOT_Freeze --> Amended_Grade: Post-EOT Grade Appeal (amended_grade populated)
    Official_Filing --> Restated_Filing: Material ETL Defect (Dual Control Steward + IR Director)
    Restated_Filing --> [*]: snapshot_version = 2 (is_restated = true)
```

1. **Layer 1 — SCD Type 2 Input Snapshots (`main_snapshots`):**
   - `snp_student_term_snapshots` and `snp_financial_aid_snapshots` preserve point-in-time historical rows (`dbt_valid_from`, `dbt_valid_to`) aligned to career milestones (`'census'`, `'midterm'`, `'eot'`).
   - Reference crosswalks (`ref_tuition_rates`, `seed_program_plan_crosswalk`, `ref_residency_codes`) are effective-dated (`effective_from_term`, `effective_to_term`).
2. **Layer 2 — Immutable Gold Filing Partitions (`main_gold` / `main_semantic`):**
   - Partitioned by `(term_code, snapshot_type, snapshot_version)` with `is_official_filing`, `git_commit_sha`, and `invocation_id`.
   - Certified BI dashboards and EduAI default strictly to `snapshot_type = 'census'`.

## 2. Routine Post-EOT Grade Amendments vs. Formal Restatements

| Scenario | Correct Mechanism | `snapshot_version` | Approval Required |
| :--- | :--- | :--- | :--- |
| Student receives a post-term grade appeal or `I` → `B` resolution | Populate `amended_grade`, `amended_grade_at`, `amended_grade_by`, `amended_grade_reason_code` (`'eot'` `final_grade` stays frozen) | Remains `1` | Registrar Academic Records workflow |
| Late retroactive drop after 10th-day census | Reflected in `'eot'` or live SIS; **excluded** from frozen `'census'` partition | Remains `1` | None (see [FAQ: Census vs. Live Banner](../guides/faq-census-vs-live-data.md)) |
| Material upstream ETL defect discovered in an official statutory filing | Increment `snapshot_version` (`is_restated = true`, `restatement_reason`) | `1 → 2` | **Dual Control:** Domain Steward + IR Director via `P2_Urgent` Frappe ticket & Git PR |

## 3. Audit SQL Recipes

=== "Verify Official Census Filing Status"

    ```sql
    SELECT
        term_code,
        snapshot_type,
        snapshot_version,
        is_official_filing,
        is_restated,
        SUM(unduplicated_headcount) AS institutional_headcount,
        SUM(total_attempted_credits) AS total_sch
    FROM main_gold.mart_census_control_totals
    WHERE term_code = '{latest_fall}'
    GROUP BY 1, 2, 3, 4, 5
    ORDER BY snapshot_version DESC;
    ```

=== "Inspect Post-EOT Amended Grades (Full Lakehouse)"

    ```sql
    -- Run against full lakehouse DuckDB (university_lakehouse.duckdb), not BI snapshot
    SELECT
        term_code,
        subject_code,
        course_number,
        final_grade AS frozen_eot_grade,
        amended_grade,
        COALESCE(amended_grade, final_grade) AS effective_final_grade,
        amended_grade_reason_code
    FROM main_silver.fct_student_course_registrations
    WHERE amended_grade IS NOT NULL
    ORDER BY amended_grade_at DESC
    LIMIT 25;
    ```
"""

    dagster_md = """# Overnight ELT, Dagster Sensors & MAD Drift Profiling

Dagster OSS (`http://127.0.0.1:3000`) orchestrates the entire Bronze → Silver → Gold → BI → Governance → Statutory pipeline in `02-elt-and-orchestration/orchestration/definitions.py`.

## 1. Asset Groups & Daily `03:30 AM` ET Execution Order

```mermaid
flowchart LR
    G1["1. bronze_ingestion<br/>sis_and_external_bronze"] --> G2["2. default (dbt Core)<br/>staging → silver → snapshots → gold → semantic"]
    G2 --> G3["3. gold_distribution<br/>gold_marts_to_minio_parquet"]
    G3 --> G4["4. bi_serving<br/>bi_duckdb_snapshot + Superset Cache Warm"]
    G4 --> G5["5. data_governance<br/>openmetadata_governance_sync"]
    G4 --> G6["6. statutory_reporting<br/>phase6_statutory_and_sem_exports"]
```

## 2. Dynamic Sensors & Zero-Threshold Drift Profiling

| Sensor / Schedule | Timing / Trigger | Automated Action |
| :--- | :--- | :--- |
| `daily_overnight_elt_schedule` | `30 3 * * *` (`America/New_York`) | Runs `eduoss_daily_elt_job` after Banner/PeopleSoft (`01:00–03:00 AM`) and Slate (`02:00 AM`) settle |
| `monthly_nsc_cohort_schedule` | `0 5 1 * *` (`America/New_York`) | Triggers monthly NSC StudentTracker 3.0 `H1`/`D1`/`T1` exchange & return audit |
| `academic_calendar_milestone_sensor` | Polls `dim_academic_calendar` | Fires career-aware `RunRequest` on `'census'` (`days_from_census = 0`), `'midterm'`, and `'eot'` |
| `elt_failure_alert_sensor` | `@run_failure_sensor` | Appends failure JSONL & files `[P1_Critical]` Frappe ticket in `ir-core-analytics` |
| `frappe_quarantine_triage_sensor` | Post-ELT sensor | Checks `main_quarantine.*` + runs `metadata_drift_profiler.py` |

!!! note "Modified Z-Score Drift Formula (`metadata_drift_profiler.py`)"
    Instead of fragile hardcoded row-count bounds, the profiler inspects DuckDB `information_schema` dynamically across historical periods and computes the Modified Z-Score:
    $$M_i = \\frac{0.6745 \\cdot (x_i - \\tilde{x})}{\\text{MAD}}$$
    Any metric or row count with $|M_i| > 3.5$ or an `ALL_NULL_COLUMN` is logged to `data/exports/data_drift_profile.json`, archived to MinIO, and routed to Frappe Helpdesk.
"""

    cookbook_index_md = f"""# Certified SQL & Analytics Cookbook

All SQL recipes in this section run **directly against the Certified BI DuckDB snapshot** (`data/university_lakehouse_bi.duckdb` / Superset connection `eduoss_duckdb_bi`) or via **EduAI** (`{EDUAI_URL}/`). Every table here is **`L1_Public`** or **`L2_Internal`**, already excludes `L3`/`L4` student PII, and enforces `n < 10` FERPA small-cell masking.

## Term Codes, Campuses & Colleges Reference

| Dimension | Valid Values in `edu-oss` | Notes |
| :--- | :--- | :--- |
| **Term Code (`YYYY[1|2|3]`)** | `1` = Spring, `2` = Summer, `3` = Fall | Example: **`{latest_fall}`** = Fall 2025, `20261` = Spring 2026 |
| **Campus Codes** | {campuses_csv} | `CAMP_01` (Main), `CAMP_02` (North), `CAMP_03` (South), `CAMP_ONL` (Online) |
| **College Codes** | {colleges_csv} | Enforced by Superset & EduAI RLS for Dean roles (`ENG`, `ARTS`) |
| **Snapshot Rule** | `snapshot_type = 'census'`, `snapshot_version = 1` | Always filter `snapshot_type = 'census'` for official reporting |

<div class="grid cards" markdown>

-   :lucide-bar-chart-2:{{ .lg .middle }} **Enrollment, SCH & Census Totals**

    ---

    Unduplicated headcount by student campus, instructional SCH by class campus, and CDS C1 admissions funnel.

    [Open Enrollment Recipes](enrollment-and-census-sql.md)

-   :lucide-git-compare:{{ .lg .middle }} **Retention, Grad & Equity Gaps**

    ---

    FTFT retention by college & Pell status, 150% 6-year graduation, and reading `suppression_status`.

    [Open Retention Recipes](retention-and-grad-sql.md)

-   :lucide-sliders-horizontal:{{ .lg .middle }} **Gateway DFW & Net Tuition**

    ---

    Course-level DFW bottlenecks (`MATH`, `CHEM`, `ENGL`) and Net Tuition Revenue (`UNRESTRICTED_OP` vs `RESTRICTED_ENDOW`).

    [Open DFW & NTR Recipes](dfw-and-net-tuition-sql.md)

-   :lucide-shield:{{ .lg .middle }} **Superset BI & Role-Level Security**

    ---

    Explore the 5-tab Executive Dashboard, 6 SQL Lab Saved Queries, and Dean RLS boundaries.

    [Open Superset BI Guide](superset-bi-and-rls.md)

</div>
"""

    enrollment_sql_md = f"""# SQL Cookbook: Enrollment, SCH & Census Control Totals

!!! warning "Campus Attribution Rule: Student Campus vs. Class Campus"
    In `main_semantic.sem_enrollment_kpis`:

    - `headcount_by_student_campus` attributes each student to their **home/primary student campus** (`student_campus_code`), summing cleanly to unduplicated institutional headcount.
    - `sch_by_class_campus` attributes Student Credit Hours to the **campus delivering the course section** (`class_campus_code`) — so a `CAMP_01` student taking an online (`CAMP_ONL`) course adds headcount to `CAMP_01` and SCH to `CAMP_ONL`.

## Copy-Paste DuckDB Recipes

=== "Campus Headcount & SCH (Fall `{latest_fall}`)"

    ```sql
    SELECT
        term_code,
        student_campus_code,
        headcount_by_student_campus,
        ROUND(sch_by_class_campus, 0) AS instructional_sch,
        ROUND(sch_by_class_campus / NULLIF(headcount_by_student_campus, 0), 2) AS avg_sch_per_student
    FROM main_semantic.sem_enrollment_kpis
    WHERE term_code = '{latest_fall}'
      AND snapshot_type = 'census'
      AND snapshot_version = 1
    ORDER BY headcount_by_student_campus DESC;
    ```

=== "Multi-Year Fall Enrollment Trend"

    ```sql
    SELECT
        term_code,
        SUM(headcount_by_student_campus) AS total_headcount,
        ROUND(SUM(sch_by_class_campus), 0) AS total_sch
    FROM main_semantic.sem_enrollment_kpis
    WHERE term_code LIKE '%3'
      AND snapshot_type = 'census'
      AND snapshot_version = 1
    GROUP BY term_code
    ORDER BY term_code;
    ```

=== "Census Control & Pell Audit"

    ```sql
    SELECT
        term_code,
        student_campus_code,
        unduplicated_headcount,
        ROUND(total_attempted_credits, 1) AS total_sch,
        pell_career_records,
        ROUND(100.0 * pell_career_records / NULLIF(unduplicated_headcount, 0), 1) AS pell_pct
    FROM main_gold.mart_census_control_totals
    WHERE term_code = '{latest_fall}'
      AND snapshot_type = 'census'
      AND snapshot_version = 1
    ORDER BY student_campus_code;
    ```

=== "CDS Section C1 Admissions Funnel"

    ```sql
    SELECT
        reporting_term_code,
        cds_c1_applicants,
        cds_c1_admitted,
        cds_c1_enrolled,
        admit_rate_pct,
        yield_rate_pct,
        total_ug_headcount
    FROM main_gold.mart_cds_enrollment_admissions
    ORDER BY reporting_term_code DESC;
    ```
"""

    retention_sql_md = """# SQL Cookbook: Retention, 6-Year Graduation & FERPA Suppression

To comply with 34 CFR § 99.31 and institutional FERPA small-cell policy, `mart_ipeds_retention` and `mart_ipeds_fall_enrollment_gr` publish pre-suppressed counts (`cohort_n_suppressed`, `retained_n_suppressed`, `grad_150_n_suppressed`) paired with an explicit `suppression_status` column (`VISIBLE`, `SUPPRESSED_PRIMARY`, or `SUPPRESSED_COMPLEMENTARY`).

!!! tip "Deans: Querying Within Your RLS Scope"
    When signed into Apache Superset or EduAI as `dean_eng_user` (`ENG`), you do **not** need to alter the SQL below — Row-Level Security (`entry_college_code = 'ENG'`) is injected automatically at execution time.

## Copy-Paste DuckDB Recipes

=== "FTFT Retention by College & Pell"

    ```sql
    SELECT
        cohort_term_code,
        cohort_academic_year,
        entry_college_code,
        is_entry_pell_eligible,
        cohort_n_suppressed,
        retained_n_suppressed,
        retention_rate_pct,
        suppression_status
    FROM main_gold.mart_ipeds_retention
    ORDER BY cohort_term_code DESC, entry_college_code, is_entry_pell_eligible;
    ```

=== "Pell Equity Gap (Percentage-Point Delta)"

    ```sql
    WITH visible AS (
        SELECT
            cohort_term_code,
            entry_college_code,
            MAX(CASE WHEN NOT is_entry_pell_eligible THEN retention_rate_pct END) AS non_pell_ret_pct,
            MAX(CASE WHEN is_entry_pell_eligible THEN retention_rate_pct END) AS pell_ret_pct
        FROM main_gold.mart_ipeds_retention
        WHERE suppression_status = 'VISIBLE'
        GROUP BY 1, 2
    )
    SELECT
        cohort_term_code,
        entry_college_code,
        non_pell_ret_pct,
        pell_ret_pct,
        ROUND(pell_ret_pct - non_pell_ret_pct, 2) AS pell_equity_gap_pp
    FROM visible
    WHERE non_pell_ret_pct IS NOT NULL AND pell_ret_pct IS NOT NULL
    ORDER BY cohort_term_code DESC, pell_equity_gap_pp ASC;
    ```

=== "IPEDS 150% 6-Year Graduation Rate"

    ```sql
    SELECT
        cohort_term_code,
        cohort_academic_year,
        full_time_part_time,
        is_entry_pell_eligible,
        ipeds_race_ethnicity_code,
        sex_code,
        cohort_n_suppressed,
        grad_150_n_suppressed,
        grad_rate_150_pct,
        suppression_status
    FROM main_gold.mart_ipeds_fall_enrollment_gr
    WHERE suppression_status = 'VISIBLE'
    ORDER BY cohort_term_code DESC, grad_rate_150_pct ASC
    LIMIT 30;
    ```
"""

    dfw_ntr_sql_md = f"""# SQL Cookbook: Gateway DFW Bottlenecks & Net Tuition Revenue

## 1. Gateway & Developmental Course DFW Bottlenecks

`main_gold.mart_course_bottlenecks` filters strictly to primary instructional components (preventing zero-credit lab double-counting) and computes `effective_final_grade = COALESCE(amended_grade, final_grade)` so post-term grade appeals update DFW metrics without altering frozen `'eot'` grades.

=== "Top Gateway DFW Bottlenecks (`{latest_fall}`)"

    ```sql
    SELECT
        college_code,
        subject_code,
        course_number,
        course_title,
        is_gateway_course,
        is_developmental,
        SUM(enrollment_n) AS total_enrolled,
        SUM(dfw_n) AS total_dfw,
        ROUND(100.0 * SUM(dfw_n) / NULLIF(SUM(enrollment_n), 0), 2) AS weighted_dfw_pct
    FROM main_gold.mart_course_bottlenecks
    WHERE term_code = '{latest_fall}'
      AND (is_gateway_course OR is_developmental)
    GROUP BY 1, 2, 3, 4, 5, 6
    HAVING SUM(enrollment_n) >= 20
    ORDER BY weighted_dfw_pct DESC
    LIMIT 20;
    ```

=== "Campus-Scoped DFW Comparison"

    ```sql
    SELECT
        class_campus_code,
        college_code,
        COUNT(DISTINCT subject_code || '-' || course_number) AS gateway_courses,
        SUM(enrollment_n) AS enrollments,
        ROUND(100.0 * SUM(dfw_n) / NULLIF(SUM(enrollment_n), 0), 2) AS dfw_rate_pct
    FROM main_gold.mart_course_bottlenecks
    WHERE term_code = '{latest_fall}'
      AND is_gateway_course
    GROUP BY 1, 2
    ORDER BY dfw_rate_pct DESC;
    ```

## 2. Net Tuition Revenue (NTR) & Tuition Discounting

!!! danger "Restricted Access Boundary"
    `main_gold.mart_net_tuition_aid` is classified **`L2_Internal`** and authorized for **`EduOSS_Provost`** and **`ir_analyst_user`**. It is intentionally hidden from College Dean RLS roles (`EduOSS_Dean_ENG` / `dean_eng_user`) in both Superset and EduAI.

=== "Net Tuition & Unfunded Discount Rate"

    ```sql
    SELECT
        academic_year,
        SUM(billed_students) AS total_billed_students,
        ROUND(SUM(gross_tuition_fees), 0) AS gross_tuition,
        ROUND(SUM(unfunded_institutional_discount), 0) AS unfunded_discount,
        ROUND(SUM(endowed_aid_offset), 0) AS endowed_aid,
        ROUND(SUM(net_tuition_revenue), 0) AS net_tuition_revenue,
        ROUND(100.0 * SUM(unfunded_institutional_discount) / NULLIF(SUM(gross_tuition_fees), 0), 2) AS discount_rate_pct
    FROM main_gold.mart_net_tuition_aid
    GROUP BY academic_year
    ORDER BY academic_year DESC;
    ```

=== "NTR by Student Campus"

    ```sql
    SELECT
        academic_year,
        student_campus_code,
        billed_students,
        ROUND(gross_tuition_fees, 0) AS gross_tuition,
        ROUND(unfunded_institutional_discount, 0) AS unfunded_discount,
        ROUND(net_tuition_revenue, 0) AS net_tuition_revenue
    FROM main_gold.mart_net_tuition_aid
    ORDER BY academic_year DESC, net_tuition_revenue DESC;
    ```
"""

    superset_rls_md = f"""# Superset BI & Role-Level Security (RLS) Guide

Apache Superset ([`{SUPERSET_URL}/superset/dashboard/eduoss-executive-command-center/`]({SUPERSET_URL}/superset/dashboard/eduoss-executive-command-center/)) serves the **Institutionally Certified** tier of our 3-Tier BI Certification Ladder (`Sandbox` → `Department Verified` → `Institutionally Certified`).

## 1. Dashboard Architecture (`edu-oss Institutional Analytics (Certified)`)

| Tab | Primary Focus | Certified Datasets |
| :--- | :--- | :--- |
| **Tab 1 — Enrollment & Census** | Institutional Headcount, Instructional SCH, NTR KPIs & Control Totals | `sem_enrollment_kpis`, `mart_census_control_totals`, `mart_net_tuition_aid` |
| **Tab 2 — Retention & Equity Gaps** | FTFT Retention by College & Pell with `n < 10` Suppression | `mart_ipeds_retention` |
| **Tab 3 — Course Bottlenecks & DFW** | Gateway & Developmental DFW Rates by Subject & Course | `mart_course_bottlenecks` |
| **Tab 4 — Net Tuition & Aid** | Unfunded Discount vs. Endowed Aid Offset & Campus Gross Share | `mart_net_tuition_aid` |
| **Tab 5 — Admissions & 6-Yr Grad** | CDS Section C Funnel & IPEDS 150% 6-Year Graduation | `mart_cds_enrollment_admissions`, `mart_ipeds_fall_enrollment_gr` |

## 2. Provisioned Roles, Credentials & Automated RLS Rules

| Persona User | Password | Superset Role | `mart_ipeds_retention` | `mart_course_bottlenecks` | `mart_net_tuition_aid` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `admin` | `admin` | `Admin` | Unrestricted | Unrestricted | Allowed |
| `provost_user` | `provost` | `EduOSS_Provost` | Unrestricted | Unrestricted | Allowed |
| `dean_eng_user` | `deaneng` | `EduOSS_Dean_ENG` | `entry_college_code = 'ENG'` | `college_code = 'ENG'` | **Hidden / Denied** |
"""

    survey_gov_md = """# Survey Governance: IRB & 30-Day Contact Cooldown

`edu-oss` separates **Statutory / External Institutional Surveys** from **Campus Human-Subjects Surveys** inside both Frappe Helpdesk (`intake_schemas.yaml`) and DuckDB (`fct_survey_frame`).

## Dual-Track Governance Matrix

| Track | Examples | IRB Required? | 30-Day Cooldown? | FERPA Opt-Out Handling |
| :--- | :--- | :--- | :--- | :--- |
| **External Institutional Survey** | IPEDS, CDS, US News, State Higher-Ed Commission | Exempt (Official Operations) | Exempt | Statutory educational-interest rules apply |
| **Campus Human-Subjects Survey** | NSSE, Belonging Survey, Faculty/Dean Climate Survey | **Mandatory (`IRB-YYYY-NNNN`)** | **Mandatory (≥ 30 days since last contact)** | `has_ferpa_directory_opt_out = true` **strictly excluded** |

!!! danger "L4_Restricted Boundary"
    `main_gold.fct_survey_frame` and `main_gold.fct_survey_responses` carry **`L4_Restricted`** sensitivity and are **excluded** from `university_lakehouse_bi.duckdb`, Apache Superset, and EduAI. Only authorized IR Survey Administrators extract approved samples directly from the lakehouse.
"""

    slds_nsc_md = """# SOP-02: State SLDS Export & NSC StudentTracker 3.0

Implemented in `06-federal-reporting-accreditation-plan/state_slds/state_slds_export.py` and `nsc/nsc_studenttracker_exchange.py`, and executed automatically by Dagster (`phase6_statutory_and_sem_exports`).

## 1. Pre-Submission 10-Rule SLDS Edit Check (`SLDS-01` – `SLDS-10`)

- `SLDS-01`: Non-empty census extract (`counts_in_census = true`)
- `SLDS-02`: Zero duplicate composite keys `(canonical_person_id, term_code, career_code, student_campus_code)`
- `SLDS-03`: Valid `YYYY1`/`2`/`3` `term_code`
- `SLDS-04`: Valid 6-digit CIP code (`^\\d{6}$`)
- `SLDS-05`: Valid `student_campus_code`
- `SLDS-06`: Attempted credits within `[0, 30]`
- `SLDS-07`: Valid NCES IPEDS race/ethnicity code (`1..9`)
- `SLDS-08`: Valid sex code (`M`/`F`/`X`/`U`)
- `SLDS-09`: Valid academic `career_code`
- `SLDS-10`: **Zero-variance headcount reconciliation** against `main_gold.mart_census_control_totals`

## 2. CLI Execution Recipes

=== "Standard SLDS Export"

    ```bash
    ./.venv/bin/python 06-federal-reporting-accreditation-plan/state_slds/state_slds_export.py
    ```

=== "Strict State Filing Gate"

    ```bash
    # Halts .psv release with non-zero exit if any of SLDS-01..SLDS-10 fail
    SLDS_STRICT=true ./.venv/bin/python 06-federal-reporting-accreditation-plan/state_slds/state_slds_export.py
    ```

=== "NSC StudentTracker 3.0 Exchange & Audit"

    ```bash
    # Parameterize OPEID & cohort term in .env (INSTITUTION_OPEID, NSC_COHORT_TERM_CODE)
    ./.venv/bin/python 06-federal-reporting-accreditation-plan/nsc/nsc_studenttracker_exchange.py
    ```
"""

    triage_md = """# Incident, Quarantine & Drift Triage Runbook

`edu-oss` eliminates silent data drops by routing upstream anomalies into dedicated Silver quarantine views (`main_quarantine.*`) and monitoring Gold trends dynamically in Dagster.

```mermaid
flowchart TD
    D["Dagster Nightly ELT / Sensors"] -->|Asset Failure| P1["Frappe Ticket [P1_Critical]<br/>Queue: ir-core-analytics"]
    D -->|UNMAPPED_PROGRAM_CODE| P3A["Frappe Ticket [P3_Standard]<br/>Queue: ir-steward-registrar"]
    D -->|UNMAPPED_FUND_CODE| P3B["Frappe Ticket [P3_Standard]<br/>Queue: ir-steward-finaid"]
    D -->|CENSUS_CONTROL_VARIANCE| P2A["Frappe Ticket [P2_Urgent]<br/>Dual Control: Registrar + IR Director"]
    D -->|TITLE_IV_R2T4_OR_SAP_ALERT| P2B["Frappe Ticket [P2_Urgent]<br/>Queue: ir-steward-finaid"]
```

## 1. Automated Sensors & Ticket Routing

| Dagster Sensor / Profiler | Trigger Condition | Frappe Queue & Priority | First Action |
| :--- | :--- | :--- | :--- |
| `elt_failure_alert_sensor` | Any asset failure in `eduoss_daily_elt_job` | `ir-core-analytics` (`P1_Critical`) | Inspect Dagster run logs (`:3000`) & Postgres/MinIO health |
| `frappe_quarantine_triage_sensor` (`UNMAPPED_PROGRAM_CODE`) | `COUNT(*) > 0` in `main_quarantine.quarantine_unmapped_programs` | `ir-steward-registrar` (`P3_Standard`) | Add missing `(program_code, plan_code, subplan_code)` to `seed_program_plan_crosswalk.csv` |
| `frappe_quarantine_triage_sensor` (`UNMAPPED_FUND_CODE`) | `COUNT(*) > 0` in `main_quarantine.quarantine_orphan_aid` | `ir-steward-finaid` (`P3_Standard`) | Reconcile disbursed aid vs. withdrawn/unregistered `term_code` in SIS (check R2T4 exposure) |
| `metadata_drift_profiler.py` | Modified Z-Score `|z| > 3.5` across historical periods | Logged to `data/exports/data_drift_profile.json` | Compare latest term row count / numeric mean against trailing median |

## 2. Quarantine Inspection SQL (Lakehouse DuckDB)

=== "Unmapped Programs (`quarantine_unmapped_programs`)"

    ```sql
    SELECT *
    FROM main_quarantine.quarantine_unmapped_programs
    LIMIT 25;
    ```

=== "Orphan Financial Aid (`quarantine_orphan_aid`)"

    ```sql
    SELECT *
    FROM main_quarantine.quarantine_orphan_aid
    LIMIT 25;
    ```

## 3. Resolution Loop

1. Open the auto-created ticket in **Frappe Helpdesk** (`http://127.0.0.1:8089/helpdesk`).
2. Inspect the quarantined rows in `data/university_lakehouse.duckdb` (`L3`/`L4` restricted — never exposed in Superset or EduAI).
3. Submit a PR updating `seed_program_plan_crosswalk.csv` or coordinate with Financial Aid / Registrar to correct the source SIS record.
4. Run `make dbt-build` and verify `assert_100pct_program_plan_crosswalk_coverage` and `assert_no_orphan_aid` pass before resolving the ticket.
"""

    sem_accred_md = """# 5-Year SEM Cohort Forecast & Accreditation Evidence

## 1. Cohort-Survival & Net Tuition Revenue Scenarios

`06-federal-reporting-accreditation-plan/sem_forecast/sem_cohort_forecast.py` projects 5-year institutional headcount, retention, 6-year graduation, state Performance-Based Funding (PBF), and Net Tuition Revenue (`UNRESTRICTED_OP` vs. `RESTRICTED_ENDOW`) across three planning scenarios (`Baseline`, `Target`, `Downside`) written to `data/exports/sem_5yr_forecast.json`.

## 2. Accreditation Evidence-as-Code

`06-federal-reporting-accreditation-plan/dbt_marts/render_accreditation_matrix.py` parses dbt's compiled `manifest.json` and `run_results.json` to verify live model & test execution backing HLC / SACSCOC accreditation criteria in `Accreditation-Evidence-Matrix.md`.

```bash
./.venv/bin/python 06-federal-reporting-accreditation-plan/sem_forecast/sem_cohort_forecast.py
./.venv/bin/python 06-federal-reporting-accreditation-plan/dbt_marts/render_accreditation_matrix.py
```
"""

    eduai_guide_md = f"""# EduAI Self-Service & Steward Verification

**EduAI** ([`{EDUAI_URL}/`]({EDUAI_URL}/)) provides conversational plain-English querying over **Certified Gold & Semantic views** using a 100% local Ollama LLM (`gemma4:26b` by default — zero external cloud API calls).

## 1. Escalation & Verification Architecture

```mermaid
sequenceDiagram
    actor User as Campus Dean / Provost
    participant UI as EduAI (:8502)
    participant LLM as Local Ollama (Metadata-Only)
    participant DB as :memory: DuckDB RLS Sandbox
    participant SUP as Superset SQL Lab (:8088)
    participant FR as Frappe Helpdesk (:8089)

    User->>UI: Ask plain-English campus question
    UI->>LLM: Send ONLY L1/L2 schema & glossary metadata
    LLM-->>UI: Return SQL candidate
    UI->>DB: Validate SQL + enforce Dean/Provost RLS + n<10 mask
    DB-->>UI: Return Sandbox Draft table
    User->>UI: Click "Submit for verification"
    UI->>SUP: Create [Sandbox] Saved Query
    UI->>FR: File P3_Standard ticket to Domain Steward
```

## 2. Example Prompts (Allowed vs. Blocked)

=== "Allowed (`L1_Public` / `L2_Internal`)"

    - *"How many students and credit hours did we have by campus in Fall 2025?"* → Queries `main_semantic.sem_enrollment_kpis` (`term_code = '20253'`).
    - *"How do Fall-to-Fall freshman retention rates compare by college and Pell status?"* → Queries `main_gold.mart_ipeds_retention` (with `cohort_n_suppressed`).
    - *"Which gateway or developmental subjects have the highest drop, fail, or withdrawal rates?"* → Queries `main_gold.mart_course_bottlenecks`.

=== "Blocked (`L3_Confidential` / `L4_Restricted`)"

    - *"Can you list student SSNs and legal names?"* → Immediately rejected by preflight check & `FORBIDDEN_SQL_PATTERNS`.
    - *"Show me individual student financial aid SAI and Pell awards."* → Blocked (`L4_Restricted` schema excluded from BI snapshot).
    - *"Query `mart_net_tuition_aid`"* (as `dean_eng_user`) → Blocked by Dean RLS role isolation.

## 3. Small-Cell Masking & Audit Ledger

- **Small-Cell Masking:** Any count cell between `1` and `9` returned by ad-hoc SQL is masked post-execution as `Suppressed (n < 10)`.
- **Dual Audit Trails:** Recent queries in the UI come from a role-scoped 20-entry ledger (`ai_query_ledger.jsonl`), while every allowed and blocked query is permanently appended to `data/exports/ai_query_audit.jsonl`.
"""

    pages: dict[str, str] = {
        "index.md": home_md,
        "architecture/dual-server-lakehouse.md": adr_md,
        "architecture/medallion-data-catalog.md": _render_medallion_catalog_markdown(),
        "architecture/snapshot-and-restatement.md": snapshot_md,
        "architecture/dagster-orchestration-and-drift.md": dagster_md,
        "cookbook/index.md": cookbook_index_md,
        "cookbook/enrollment-and-census-sql.md": enrollment_sql_md,
        "cookbook/retention-and-grad-sql.md": retention_sql_md,
        "cookbook/dfw-and-net-tuition-sql.md": dfw_ntr_sql_md,
        "cookbook/superset-bi-and-rls.md": superset_rls_md,
        "cookbook/institutional-planning-calendar-sql.md": (
            "# Integrated Planning Calendar SQL\n\n"
            "Query `main_semantic.sem_institutional_calendar` for active academic, fiscal, "
            "statutory filing, and survey cooldown windows.\n"
        ),
        "cookbook/data-refresh-calendar-sql.md": (
            "# Data Refresh & Planned Downtime Calendar SQL\n\n"
            "Query `main_semantic.sem_data_refresh_calendar` joined with `sem_institutional_calendar` "
            "and `fct_survey_calendar_conflicts` for refresh schedules, expected ready times, SLA bounds, "
            "and planned maintenance/quiesce windows.\n"
        ),
        "governance/data-classification-and-ferpa.md": charter_md,
        "governance/business-glossary-and-metrics.md": _render_business_glossary_markdown(),
        "governance/column-classification-qa.md": (
            "# Column Classification Reference & QA High-Water-Mark\n\n"
            "Query `main_semantic.sem_column_governance` or `{{ qa_max_classification('referenced_columns_cte') }}` "
            "to compute the highest sensitivity (`MAX(sensitivity_rank)`) and FERPA tier of any analysis."
        ),
        "governance/steward-directory-and-raci.md": raci_md,
        "governance/survey-governance-and-cooldown.md": survey_gov_md,
        "runbooks/sop-01-ipeds-fall-enrollment.md": (kb_dir / "SOP-01-IPEDS-Fall-Enrollment.md").read_text(encoding="utf-8"),
        "runbooks/sop-02-state-slds-and-nsc-exchange.md": slds_nsc_md,
        "runbooks/incident-quarantine-and-drift-triage.md": triage_md,
        "runbooks/sem-forecast-and-accreditation.md": sem_accred_md,
        "strategy/modernization-and-tco.md": tco_md,
        "strategy/hecvat-4-rfp-rubric.md": hecvat_md,
        "strategy/master-reporting-calendar.md": calendar_md,
        "guides/campus-data-literacy.md": literacy_md,
        "guides/eduai-self-service-and-verification.md": eduai_guide_md,
        "guides/faq-census-vs-live-data.md": (kb_dir / "FAQ-Census-vs-Live-Data.md").read_text(encoding="utf-8"),
        "guides/policy-data-request-prioritization.md": policy_md,
        "onboarding/new-analytics-engineer.md": (kb_dir / "Onboarding-New-Analytics-Engineer.md").read_text(encoding="utf-8"),
    }

    custom_tabs = load_custom_tabs()
    for ct in custom_tabs:
        pages[ct["path"]] = (
            f"# {ct['title']}\n\n## Overview\n\nAdd certified recipes, governance rules, or runbooks for **{ct['title']}** here.\n"
        )

    custom_pages = load_custom_pages()
    for cp in custom_pages:
        pages[cp["path"]] = f"# {cp['title']}\n\n## Overview\n\nAdd your institutional documentation or SQL recipes here.\n"

    editable_set = get_editable_cookbook_pages()
    COOKBOOK_SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    for rel, default_content in pages.items():
        if rel in editable_set:
            git_src = COOKBOOK_SOURCE_DIR / rel
            if git_src.is_file():
                content = git_src.read_text(encoding="utf-8")
            else:
                git_src.parent.mkdir(parents=True, exist_ok=True)
                git_src.write_text(default_content, encoding="utf-8")
                content = default_content
        else:
            content = default_content
        target = DOCS_DIR / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    p_med = KANBAN_STATUS_PILLS["medium"]
    p_low = KANBAN_STATUS_PILLS["low"]
    p_high = KANBAN_STATUS_PILLS["high"]
    p_urg = KANBAN_STATUS_PILLS["urgent"]
    p_neu = KANBAN_STATUS_PILLS["neutral"]
    btn_pri = FLAT_PILL_BUTTONS["primary"]
    btn_std = FLAT_PILL_BUTTONS["standard"]
    btn_q = FLAT_PILL_BUTTONS["quiet"]
    extra_css_text = (
        """/* Unified macOS Monochrome + Pastel Theme aligned 1:1 with Portal, EduAI, Cookbook & Kanban */
html {
  font-size: 16px !important;
  font-family: __FONT_SANS__;
}

:root > *,
[data-md-color-scheme="default"] {
  --md-primary-fg-color: __INK__;
  --md-primary-fg-color--light: __TEXT__;
  --md-primary-fg-color--dark: __INK__;
  --md-accent-fg-color: __ACCENT__;
  --md-accent-fg-color--transparent: __PMED_BG__;
  --md-typeset-a-color: __ACCENT__;
  --md-default-bg-color: __BG__;
  --md-code-bg-color: __SURFACE_SUBTLE__;
  --md-text-font: __FONT_SANS__;
  --md-code-font: __FONT_MONO__;
}

[data-md-color-scheme="slate"] {
  --md-hue: 222;
  --md-primary-fg-color: __INK__;
  --md-accent-fg-color: #60a5fa;
  --md-text-font: __FONT_SANS__;
  --md-code-font: __FONT_MONO__;
}

body,
input,
textarea,
button,
.md-header,
.md-tabs,
.md-nav,
.md-typeset {
  font-family: __FONT_SANS__;
  -webkit-font-smoothing: antialiased;
  text-rendering: optimizeLegibility;
}

code,
pre,
kbd,
.md-typeset code,
.md-typeset pre > code {
  font-family: __FONT_MONO__ !important;
}

/* Flush 1220px unified grid across header, tabs, left rail & content */
.md-grid,
.md-header__inner,
.md-tabs__inner,
.md-main__inner {
  max-width: 1220px !important;
}

.md-header__inner,
.md-tabs__inner,
.md-main__inner {
  padding-left: 28px !important;
  padding-right: 28px !important;
}

.md-header__inner {
  height: 48px !important;
  min-height: 48px !important;
}

.md-header__button.md-logo {
  display: none !important;
}

.md-header__title,
.md-header__topic {
  margin-left: 0 !important;
  padding-left: 0 !important;
  font-family: __FONT_DISPLAY__ !important;
  font-size: 16.5px !important;
  font-weight: 600 !important;
  letter-spacing: -0.02em !important;
  color: __INK__ !important;
}

.md-search {
  margin-left: auto !important;
  padding-right: 0 !important;
}

.md-search__form {
  border-radius: __FIELD_RADIUS__ !important;
}

.edu-portal-link {
  margin-left: 10px;
  height: 28px !important;
  flex-shrink: 0;
}

[data-md-color-scheme="slate"] .edu-portal-link {
  background: rgba(30, 41, 59, 0.85);
  border-color: #334155;
  color: #e2e8f0;
}

/* Calm light header without noisy GitHub stars/forks pill */
.md-header__source,
a.md-content__button[title*="View"] {
  display: none !important;
}

[data-md-color-scheme="default"] .md-header,
[data-md-color-scheme="default"] .md-tabs {
  background-color: #ffffff;
  color: __INK__;
  border-bottom: 1px solid __BORDER__;
  box-shadow: none;
}

[data-md-color-scheme="default"] .md-header__button,
[data-md-color-scheme="default"] .md-tabs__link {
  color: __MUTED__;
  font-weight: 500;
}

[data-md-color-scheme="default"] .md-tabs__link--active {
  color: __ACCENT__;
  font-weight: 600;
}

[data-md-color-scheme="default"] .md-tabs__link:hover {
  color: __ACCENT__;
}

/* Non-scrolling top tab bar with uniform 24px spacing & left-pinned + circle */
.md-tabs__list {
  display: flex !important;
  align-items: center !important;
  gap: 24px !important;
  overflow: hidden !important;
  white-space: nowrap !important;
  padding-left: 0 !important;
  padding-right: 24px !important;
  margin-left: 0 !important;
}

.md-tabs__item {
  padding-left: 0 !important;
  padding-right: 0 !important;
  height: auto !important;
}

.md-tabs__link {
  margin-top: 0 !important;
  padding: 0.65rem 0.1rem !important;
}

[data-md-color-scheme="default"] .md-search__input {
  background-color: #f5f5f7;
  color: __INK__;
  border: 1px solid __BORDER__;
  border-radius: __FIELD_RADIUS__;
}

[data-md-color-scheme="default"] .md-search__input::placeholder,
[data-md-color-scheme="default"] .md-search__icon {
  color: __MUTED__;
}

/* Shared 24x24 symmetrical circular + button & inline creation field */
.edu-circle-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  padding: 0;
  flex-shrink: 0;
  border-radius: 999px;
  background: __PNEU_BG__;
  border: 1px solid __PNEU_BORDER__;
  color: __PNEU_FG__;
  cursor: pointer;
  transition: background 140ms ease, border-color 140ms ease, color 140ms ease;
}

.edu-circle-icon:hover {
  background: __PMED_BG__;
  border-color: __PMED_BORDER__;
  color: __PMED_FG__;
}

.edu-inline-create {
  display: inline-flex;
  align-items: center;
}

.edu-inline-create-input {
  width: 176px;
  height: 26px;
  border: 1px solid rgba(37, 99, 235, 0.45);
  border-radius: __FIELD_RADIUS__;
  padding: 0 9px;
  font-size: 12.5px;
  background: #ffffff;
  color: #111827;
  outline: none;
}

.edu-rail-top {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  padding: 4px 8px 10px;
}

.edu-btn-danger {
  background: #ffffff;
  border-color: rgba(185, 28, 28, 0.25);
  color: #b91c1c;
}

.edu-btn-danger:hover {
  background: #fef2f2;
  border-color: rgba(185, 28, 28, 0.42);
  color: #991b1b;
}

.md-tabs__item.edu-custom-tab-item {
  position: relative !important;
  display: inline-flex !important;
  align-items: center !important;
}

.edu-tab-del {
  position: absolute;
  left: calc(100% + 4px);
  top: 50%;
  transform: translateY(-50%);
}

.edu-tab-del,
.edu-rail-del {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: #9ca3af;
  cursor: pointer;
  flex-shrink: 0;
  opacity: 0;
  transition: opacity 140ms ease, background 140ms ease, color 140ms ease;
}

.md-tabs__item.edu-custom-tab-item:hover .edu-tab-del,
.md-tabs__item.edu-custom-tab-item:focus-within .edu-tab-del,
.edu-rail-item-row:hover .edu-rail-del,
.edu-rail-item-row:focus-within .edu-rail-del {
  opacity: 1;
}

.edu-tab-del:hover,
.edu-rail-del:hover {
  background: #fef2f2;
  color: #b91c1c;
}

.edu-rail-item-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
}

.edu-rail-item-row > .md-nav__link {
  flex: 1;
  min-width: 0;
}

/* Hide redundant TOC right rail & footer on card-enhanced pages so viewport fits cleanly */
.edu-page-enhanced .md-sidebar--secondary,
.edu-page-enhanced .md-footer {
  display: none;
}

.edu-page-enhanced .md-main__inner {
  margin-top: 0.7rem;
}

.edu-page-enhanced .md-content__inner {
  margin-bottom: 0;
  padding-bottom: 0.4rem;
}

.edu-page-enhanced .md-typeset {
  max-width: none;
}

/* EduAI-parity flat 999px pill buttons (0 shadows, 0 gradients, 0 shine) */
.edu-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: 30px;
  background: __BTN_STD_BG__;
  border: 1px solid __BTN_STD_BORDER__;
  border-radius: 999px;
  padding: 0 13px;
  font-size: 0.77rem;
  font-weight: 500;
  color: __BTN_STD_FG__;
  box-shadow: none;
  text-decoration: none;
  white-space: nowrap;
  cursor: pointer;
  box-sizing: border-box;
  transition: background 140ms ease;
}

.edu-btn:hover {
  background: __BTN_STD_HOVER__;
}

.edu-btn-primary {
  background: __BTN_PRI_BG__;
  border-color: __BTN_PRI_BORDER__;
  color: __BTN_PRI_FG__;
}

.edu-btn-primary:hover {
  background: __BTN_PRI_HOVER__;
}

.edu-btn-primary:disabled {
  opacity: 0.45;
  cursor: default;
}

.edu-btn-quiet {
  background: __BTN_Q_BG__;
  border-color: __BTN_Q_BORDER__;
  color: __BTN_Q_FG__;
}

.edu-btn-quiet:hover {
  background: __BTN_Q_HOVER__;
  border-color: __PMED_BORDER__;
  color: __PMED_FG__;
}

.edu-field {
  border: 1px solid rgba(15, 23, 42, 0.11);
  border-radius: __FIELD_RADIUS__;
  height: 30px;
  padding: 0 10px;
  font-size: 12.5px;
  line-height: 28px;
  background: #ffffff;
  color: #111827;
  box-sizing: border-box;
}

.edu-page-head-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 14px;
}

.edu-page-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
  margin-top: 2px;
}

/* Direct interactive on-page filter bar & Option-A collapsible card stack */
.edu-filter-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  background: #ffffff;
  border: 1px solid __BORDER__;
  border-radius: 14px;
  padding: 10px 22px;
  margin-bottom: 16px;
}

.edu-filter-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.edu-chip {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 30px;
  font-size: 12px;
  font-weight: 600;
  padding: 0 12px;
  border-radius: 999px;
  background: __PNEU_BG__;
  border: 1px solid __PNEU_BORDER__;
  color: __PNEU_FG__;
  cursor: pointer;
  box-sizing: border-box;
  transition: background 140ms ease, border-color 140ms ease, color 140ms ease;
}

.edu-chip:hover {
  background: __PMED_BG__;
  border-color: __PMED_BORDER__;
  color: __PMED_FG__;
}

.edu-chip.active {
  background: __PMED_BG__;
  border-color: __PMED_BORDER__;
  color: __PMED_FG__;
}

.edu-bar-sep {
  width: 1px;
  height: 16px;
  align-self: center;
  background: rgba(15, 23, 42, 0.1);
  margin: 0 2px;
}

.edu-cards-stage {
  position: relative;
}

.edu-cards-scroll {
  max-height: clamp(280px, calc(100vh - 280px), 760px);
  overflow-y: auto;
  scrollbar-width: none;
  padding-top: 4px;
  padding-bottom: 44px;
}

.edu-cards-scroll::-webkit-scrollbar {
  display: none;
}

.edu-cards-stage[data-scroll-top="0"][data-scroll-bottom="1"] .edu-cards-scroll {
  -webkit-mask-image: linear-gradient(to bottom, #000 0%, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px));
  mask-image: linear-gradient(to bottom, #000 0%, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px));
}

.edu-cards-stage[data-scroll-top="1"][data-scroll-bottom="0"] .edu-cards-scroll {
  -webkit-mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 100%);
  mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 100%);
}

.edu-cards-stage[data-scroll-top="1"][data-scroll-bottom="1"] .edu-cards-scroll {
  -webkit-mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px));
  mask-image: linear-gradient(to bottom, transparent 0%, transparent 6px, rgba(0, 0, 0, 0.28) 18px, rgba(0, 0, 0, 0.72) 32px, #000 46px, #000 calc(100% - 94px), rgba(0, 0, 0, 0.72) calc(100% - 76px), rgba(0, 0, 0, 0.36) calc(100% - 58px), rgba(0, 0, 0, 0.1) calc(100% - 45px), transparent calc(100% - 37px));
}

.eduoss-scroll-btn {
  position: absolute;
  left: 50%;
  bottom: 10px;
  transform: translateX(-50%);
  width: 26px;
  height: 26px;
  border-radius: 999px;
  border: 1px solid rgba(15, 23, 42, 0.1);
  background: #ffffff;
  color: #4b5563;
  box-shadow: none;
  display: none;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  z-index: 4;
  padding: 0;
}

.edu-cards-stage[data-scroll-bottom="1"] .eduoss-scroll-btn {
  display: inline-flex;
}

.edu-rcard {
  background: #ffffff;
  border: 1px solid __BORDER__;
  border-radius: 14px;
  padding: 18px 22px;
  margin-bottom: 16px;
}

.edu-rcard-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 18px;
}

.edu-rcard-title {
  font-size: 15.5px;
  font-weight: 600;
  color: __INK__;
  letter-spacing: -0.015em;
  margin-bottom: 4px;
}

.edu-rcard-summary {
  font-size: 13px;
  color: __MUTED__;
  line-height: 1.5;
}

.edu-rcard-actions {
  display: flex;
  gap: 6px;
  flex-shrink: 0;
}

.edu-rcard-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  font-family: __FONT_MONO__;
  font-size: 11px;
  color: __MUTED__;
}

.edu-meta-pill {
  font-family: __FONT_SANS__;
  font-size: 11px;
  font-weight: 600;
  padding: 0.14rem 0.54rem;
  border-radius: 999px;
  background: __PNEU_BG__;
  border: 1px solid __PNEU_BORDER__;
  color: __PNEU_FG__;
}

.edu-meta-pill.l1 {
  background: __PLOW_BG__;
  border-color: __PLOW_BORDER__;
  color: __PLOW_FG__;
}

.edu-meta-pill.l2 {
  background: __PMED_BG__;
  border-color: __PMED_BORDER__;
  color: __PMED_FG__;
}

.edu-meta-pill.l3 {
  background: __PHIGH_BG__;
  border-color: __PHIGH_BORDER__;
  color: __PHIGH_FG__;
}

.edu-meta-pill.l4 {
  background: __PURG_BG__;
  border-color: __PURG_BORDER__;
  color: __PURG_FG__;
}

.edu-rcard-body {
  margin-top: 14px;
}

.edu-rcard.is-collapsed .edu-rcard-body {
  display: none;
}

/* Unified editorial masthead */
.edu-masthead {
  padding-bottom: 18px;
  margin-bottom: 24px;
  border-bottom: 1px solid __BORDER__;
}

.edu-masthead-kicker {
  font-family: __FONT_MONO__;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.07em;
  color: __ACCENT__;
  text-transform: uppercase;
  margin-bottom: 7px;
}

.edu-masthead h1 {
  margin: 0 0 7px 0;
  font-family: __FONT_DISPLAY__;
  font-size: 30px;
  line-height: 1.15;
  font-weight: 700;
  letter-spacing: -0.025em;
  color: __INK__;
}

[data-md-color-scheme="slate"] .edu-masthead {
  border-bottom-color: #334155;
}

[data-md-color-scheme="slate"] .edu-masthead-kicker {
  color: #93c5fd;
}

[data-md-color-scheme="slate"] .edu-masthead h1 {
  color: #f8fafc;
}

.edu-masthead-sub {
  margin: 0;
  color: #6b7280;
  font-size: 14.5px;
  line-height: 1.5;
  max-width: 68ch;
}

[data-md-color-scheme="slate"] .edu-masthead-sub {
  color: #94a3b8;
}

.edu-kpi-strip {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}

@media (max-width: 720px) {
  .edu-kpi-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}

.edu-kpi {
  background: #ffffff;
  border: 1px solid rgba(15, 23, 42, 0.08);
  border-radius: 13px;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
}

.edu-kpi span {
  display: block;
  font-family: __FONT_MONO__;
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: 0.06em;
  color: #6b7280;
}

.edu-kpi strong {
  display: block;
  margin-top: 3px;
  font-size: 18px;
  font-weight: 600;
  color: #111827;
}

[data-md-color-scheme="slate"] .edu-kpi {
  background: rgba(30, 41, 59, 0.55);
  border-color: #334155;
}

[data-md-color-scheme="slate"] .edu-kpi strong {
  color: #f8fafc;
}

/* Unified macOS typography scale (aligned with Portal 16px root), cards & tables */
.md-tabs__link,
.md-nav__link {
  font-size: 13.5px;
  letter-spacing: -0.008em;
}

.md-typeset {
  font-size: 14px;
  line-height: 1.62;
  max-width: 72ch;
}

.md-typeset h1 {
  font-size: 27px;
  letter-spacing: -0.025em;
  font-weight: 700;
}

.md-typeset h2 {
  font-size: 18.5px;
  letter-spacing: -0.018em;
  font-weight: 600;
  margin-top: 1.5em;
  margin-bottom: 0.65em;
}

.md-typeset h3 {
  font-size: 15.5px;
  letter-spacing: -0.012em;
  font-weight: 600;
}

[data-md-color-scheme="default"] .md-typeset .grid.cards > ul > li,
[data-md-color-scheme="default"] .md-typeset .grid.cards > ol > li {
  background: #ffffff;
  border-radius: 14px;
  border: 1px solid rgba(15, 23, 42, 0.08);
  padding: 18px 20px;
  transition: border-color 160ms ease;
}

.md-typeset .grid.cards > ul > li > p:first-child,
.md-typeset .grid.cards > ol > li > p:first-child {
  font-size: 15px;
  font-weight: 600;
  letter-spacing: -0.01em;
}

.md-typeset .grid.cards > ul > li > p:not(:first-child),
.md-typeset .grid.cards > ol > li > p:not(:first-child) {
  font-size: 13.25px;
  line-height: 1.5;
  color: #6b7280;
}

[data-md-color-scheme="default"] .md-typeset .grid.cards > ul > li:hover,
[data-md-color-scheme="default"] .md-typeset .grid.cards > ol > li:hover {
  background: #ffffff;
  border-color: rgba(15, 23, 42, 0.16);
}

.md-typeset .grid.cards .lg.middle {
  color: #2563eb;
}

[data-md-color-scheme="slate"] .md-typeset .grid.cards .lg.middle {
  color: #60a5fa;
}

[data-md-color-scheme="default"] .md-typeset table:not([class]) {
  background: #ffffff;
  border: 1px solid rgba(15, 23, 42, 0.08);
  border-radius: 12px;
  font-size: 13px;
}

[data-md-color-scheme="default"] .md-typeset table:not([class]) th {
  background: #fafafa;
  color: #111827;
  font-weight: 600;
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
}

[data-md-color-scheme="default"] .md-typeset code:not(pre code) {
  background: rgba(15, 23, 42, 0.05);
  color: #111827;
  border-radius: 6px;
}

/* Refined Pop-Up Sheet Cookbook Editor (visual-guide-cookbook-editor.png) */
.edu-edit-modal-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(15, 23, 42, 0.28);
  backdrop-filter: blur(4px);
  z-index: 9999;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 28px 36px;
}

.edu-edit-modal {
  width: min(1120px, 95vw);
  height: min(760px, 88vh);
  background: #ffffff;
  border: 1px solid rgba(15, 23, 42, 0.1);
  border-radius: 16px;
  box-shadow: 0 24px 64px rgba(15, 23, 42, 0.16);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  font-family: __FONT_SANS__;
}

.edu-edit-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 22px;
  background: #ffffff;
  border-bottom: 1px solid rgba(15, 23, 42, 0.07);
  gap: 16px;
  flex-shrink: 0;
}

.edu-edit-title-wrap {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.edu-edit-title-main {
  font-size: 14px;
  font-weight: 600;
  color: #111827;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.edu-edit-title-path {
  font-family: __FONT_MONO__;
  font-size: 11.5px;
  color: #6b7280;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.edu-edit-sheet-body {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: 215px 1fr;
}

.edu-edit-rail {
  background: #fafafa;
  border-right: 1px solid rgba(15, 23, 42, 0.07);
  padding: 16px 14px;
  overflow-y: auto;
}

.edu-edit-rail-link {
  display: block;
  width: 100%;
  text-align: left;
  border: 0;
  background: transparent;
  padding: 8px 11px;
  border-radius: 9px;
  font-size: 12.5px;
  color: #4b5563;
  margin-bottom: 4px;
  cursor: pointer;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.edu-edit-rail-link:hover {
  background: rgba(15, 23, 42, 0.04);
  color: #111827;
}

.edu-edit-rail-link.active {
  background: rgba(37, 99, 235, 0.08);
  color: #1d4ed8;
  font-weight: 600;
}

.edu-edit-main {
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: #ffffff;
  position: relative;
}

.edu-edit-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 24px;
  background: #ffffff;
  border-bottom: 1px solid rgba(15, 23, 42, 0.06);
  flex-shrink: 0;
}

.edu-edit-tools-row {
  display: flex;
  align-items: center;
  gap: 2px;
  flex-wrap: wrap;
}

.edu-tool-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 7px;
  padding: 0;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  border: 1px solid transparent;
  background: transparent;
  color: #4b5563;
  transition: background 120ms ease, color 120ms ease;
}

.edu-tool-btn.wide {
  width: auto;
  padding: 0 9px;
}

.edu-tool-btn:hover {
  background: #f3f4f6;
  color: #111827;
}

.edu-tool-btn.active {
  background: #f3f4f6;
  color: #111827;
}

.edu-tool-svg {
  width: 14px;
  height: 14px;
  flex-shrink: 0;
}

.edu-tool-h2 { font-size: 11.5px; font-weight: 700; letter-spacing: -0.02em; }
.edu-tool-h3 { font-size: 11.5px; font-weight: 600; color: #64748b; }

.edu-tool-sep {
  width: 1px;
  height: 14px;
  background: rgba(15, 23, 42, 0.09);
  margin: 0 5px;
}

.edu-edit-hint {
  font-size: 11px;
  color: #9ca3af;
  white-space: nowrap;
}

.edu-edit-segmented {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border-radius: 999px;
  background: #f3f4f6;
}

.edu-seg-btn {
  border: 1px solid transparent;
  background: transparent;
  color: #4b5563;
  border-radius: 999px;
  padding: 4px 11px;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}

.edu-seg-btn.active {
  background: #ffffff;
  color: #111827;
  font-weight: 600;
  border-color: rgba(15, 23, 42, 0.07);
}

.edu-edit-icon-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 999px;
  border: 1px solid transparent;
  background: transparent;
  color: #64748b;
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
}

.edu-edit-icon-close:hover {
  background: #f1f5f9;
  color: #0f172a;
}

.edu-edit-modal :is(button, input, select, textarea):focus-visible {
  outline: 2px solid #2563eb;
  outline-offset: 1px;
}

.edu-edit-body {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: 1fr 1fr;
}

.edu-edit-body.mode-markdown { grid-template-columns: 1fr; }
.edu-edit-body.mode-markdown .edu-edit-preview { display: none; }
.edu-edit-body.mode-visual { grid-template-columns: 1fr; }
.edu-edit-body.mode-visual .edu-edit-textarea { display: none; }

.edu-edit-textarea {
  width: 100%;
  height: 100%;
  padding: 24px 26px;
  border: 0;
  border-right: 1px solid rgba(15, 23, 42, 0.08);
  outline: none;
  resize: none;
  font-family: __FONT_MONO__;
  font-size: 13px;
  line-height: 1.6;
  color: #111827;
  background: #ffffff;
}

.edu-edit-preview {
  height: 100%;
  overflow-y: auto;
  padding: 24px 30px 36px;
  background: #ffffff;
  font-size: 14.5px;
  line-height: 1.65;
  color: #111827;
  outline: none;
}

.edu-edit-preview h1 { font-size: 24px; font-weight: 700; margin: 0 0 16px; letter-spacing: -0.02em; }
.edu-edit-preview h2 { font-size: 18.5px; font-weight: 700; margin: 24px 0 12px; letter-spacing: -0.02em; }
.edu-edit-preview h3 { font-size: 15.5px; font-weight: 600; margin: 18px 0 8px; }
.edu-edit-preview ul, .edu-edit-preview ol { padding-left: 22px; margin: 10px 0; }
.edu-edit-preview li { margin: 4px 0; }
.edu-edit-preview p { margin: 10px 0; }
.edu-edit-preview blockquote {
  margin: 14px 0;
  padding: 4px 14px;
  border-left: 3px solid rgba(15, 23, 42, 0.16);
  color: #4b5563;
}
.edu-edit-preview hr {
  border: 0;
  border-top: 1px solid rgba(15, 23, 42, 0.08);
  margin: 20px 0;
}

.edu-edit-code-wrap {
  position: relative;
  background: #f8fafc;
  border: 1px solid rgba(15, 23, 42, 0.08);
  border-radius: 10px;
  padding: 13px 15px;
  margin: 12px 0;
}

.edu-edit-code-wrap pre {
  margin: 0;
  padding: 0;
  border: 0;
  background: transparent;
  font-size: 12px;
  line-height: 1.56;
  overflow-x: auto;
}

.edu-edit-lang-pill {
  position: absolute;
  top: 8px;
  right: 10px;
  font-family: __FONT_MONO__;
  font-size: 10.5px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  background: #ffffff;
  border: 1px solid rgba(15, 23, 42, 0.09);
  color: #4b5563;
  cursor: pointer;
}

.edu-edit-raw-card {
  background: #f8fafc;
  border: 1px dashed rgba(37, 99, 235, 0.35);
  border-radius: 10px;
  padding: 12px 16px;
  margin: 14px 0;
  font-family: __FONT_MONO__;
  font-size: 11.5px;
  color: #475569;
  white-space: pre-wrap;
}

.edu-edit-preview pre {
  background: #f8fafc;
  border: 1px solid rgba(15, 23, 42, 0.08);
  border-radius: 10px;
  padding: 13px 15px;
  margin: 12px 0;
  overflow-x: auto;
  font-size: 12px;
  line-height: 1.56;
}

.edu-edit-preview table {
  border-collapse: collapse;
  width: 100%;
  margin: 12px 0;
  font-size: 13px;
}

.edu-edit-preview th,
.edu-edit-preview td {
  border-bottom: 1px solid rgba(15, 23, 42, 0.07);
  padding: 9px 12px;
  text-align: left;
}

.edu-edit-preview th {
  background: #fafafa;
  font-size: 11.5px;
  font-weight: 600;
  color: #6b7280;
}

.edu-edit-callout,
.edu-edit-details-block {
  position: relative;
  background: #eff6ff;
  border-left: 3px solid #2563eb;
  border-radius: 10px;
  padding: 13px 16px;
  margin: 14px 0;
  font-size: 13px;
}

.edu-edit-details-block {
  background: #f8fafc;
  border-left-color: #64748b;
}

.edu-edit-callout-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
  color: #1d4ed8;
  margin-bottom: 8px;
}

.edu-edit-math-block {
  background: #f8fafc;
  border: 1px solid rgba(15, 23, 42, 0.08);
  border-radius: 10px;
  padding: 12px 15px;
  margin: 14px 0;
  font-family: __FONT_MONO__;
  font-size: 12.5px;
}

.edu-edit-block-select {
  border: 1px solid rgba(15, 23, 42, 0.1);
  border-radius: 7px;
  padding: 3px 9px;
  font-size: 12px;
  font-weight: 600;
  background: #ffffff;
  color: #0f172a;
}

.edu-edit-block-input {
  flex: 1;
  min-width: 140px;
  max-width: 520px;
  border: 1px solid transparent;
  border-radius: 7px;
  padding: 3px 8px;
  font-size: 13px;
  font-weight: 600;
  background: transparent;
  color: #0f172a;
}

.edu-edit-block-input:hover,
.edu-edit-block-input:focus {
  background: #ffffff;
  border-color: rgba(15, 23, 42, 0.14);
}

.edu-edit-block-remove {
  margin-left: auto;
  border: 0;
  background: transparent;
  color: #64748b;
  cursor: pointer;
  font-size: 14px;
  line-height: 1;
  padding: 2px 5px;
  border-radius: 5px;
  opacity: 0.5;
}

.edu-edit-callout:hover .edu-edit-block-remove,
.edu-edit-details-block:hover .edu-edit-block-remove,
.edu-edit-tab-block:hover .edu-edit-block-remove {
  opacity: 1;
}

.edu-edit-block-remove:hover {
  background: rgba(15, 23, 42, 0.08);
  color: #dc2626;
}

.edu-edit-tab-block {
  position: relative;
  border: 1px solid rgba(15, 23, 42, 0.08);
  border-radius: 12px;
  padding: 15px 18px;
  margin: 16px 0;
  background: #fbfbfd;
}

.edu-edit-tab-badge {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 600;
  color: #0f172a;
  border-bottom: 1px solid rgba(15, 23, 42, 0.07);
  padding: 0 0 8px 0;
  margin-bottom: 12px;
}

.edu-edit-tab-pill {
  font-size: 11px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  background: #e2e8f0;
  color: #475569;
  padding: 2px 7px;
  border-radius: 5px;
}

.edu-edit-meta-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin: 0 0 12px;
  font-family: __FONT_MONO__;
  font-size: 11.5px;
  color: #6b7280;
}

.edu-edit-meta-chip {
  padding: 2px 8px;
  border-radius: 6px;
  border: 1px dashed rgba(37, 99, 235, 0.28);
  background: rgba(37, 99, 235, 0.03);
  color: #334155;
  font-family: __FONT_MONO__;
  font-size: 11.5px;
}

.edu-edit-inline-form {
  display: none;
  align-items: center;
  gap: 10px;
  padding: 10px 22px;
  background: #fafafa;
  border-bottom: 1px solid rgba(15, 23, 42, 0.07);
  font-size: 12.5px;
}

.edu-edit-inline-form.open {
  display: flex;
  flex-wrap: wrap;
}

.edu-edit-slug-preview {
  font-family: __FONT_MONO__;
  font-size: 11.5px;
  color: #64748b;
}

.edu-edit-inline-input,
.edu-edit-inline-select {
  border: 1px solid rgba(15, 23, 42, 0.14);
  border-radius: __FIELD_RADIUS__;
  padding: 6px 10px;
  font-size: 12.5px;
  background: #ffffff;
  color: #111827;
}

.edu-edit-table-tools {
  display: none;
  align-items: center;
  gap: 3px;
  margin-left: auto;
}

.edu-edit-table-tools.open {
  display: inline-flex;
}

.edu-edit-slash-menu {
  position: absolute;
  z-index: 20;
  width: 230px;
  background: #ffffff;
  border: 1px solid rgba(15, 23, 42, 0.1);
  border-radius: 12px;
  box-shadow: 0 12px 32px rgba(15, 23, 42, 0.12);
  padding: 6px;
  display: none;
}

.edu-edit-slash-menu.open {
  display: block;
}

.edu-slash-item {
  display: flex;
  width: 100%;
  border: 0;
  background: transparent;
  align-items: center;
  justify-content: space-between;
  padding: 6px 10px;
  border-radius: 8px;
  font-size: 12.5px;
  color: #1f2937;
  cursor: pointer;
}

.edu-slash-item:hover {
  background: #f3f4f6;
}

.edu-slash-code {
  font-family: __FONT_MONO__;
  font-size: 10.5px;
  color: #9ca3af;
}

[data-md-color-scheme="slate"] .edu-edit-modal {
  background: #0f172a;
  border-color: #334155;
}

[data-md-color-scheme="slate"] .edu-edit-header,
[data-md-color-scheme="slate"] .edu-edit-toolbar,
[data-md-color-scheme="slate"] .edu-edit-inline-form,
[data-md-color-scheme="slate"] .edu-edit-rail {
  background: #1e293b;
  border-color: #334155;
  color: #f8fafc;
}

[data-md-color-scheme="slate"] .edu-edit-segmented {
  background: #0f172a;
}

[data-md-color-scheme="slate"] .edu-seg-btn {
  color: #94a3b8;
}

[data-md-color-scheme="slate"] .edu-seg-btn.active {
  background: #334155;
  color: #f8fafc;
}

[data-md-color-scheme="slate"] .edu-tool-sep {
  background: #334155;
}

[data-md-color-scheme="slate"] .edu-edit-textarea,
[data-md-color-scheme="slate"] .edu-edit-preview {
  background: #0f172a;
  color: #f1f5f9;
  border-color: #334155;
}

[data-md-color-scheme="slate"] .edu-edit-preview pre,
[data-md-color-scheme="slate"] .edu-edit-code-wrap,
[data-md-color-scheme="slate"] .edu-edit-tab-block,
[data-md-color-scheme="slate"] .edu-edit-details-block,
[data-md-color-scheme="slate"] .edu-edit-math-block,
[data-md-color-scheme="slate"] .edu-edit-raw-card {
  background: #1e293b;
  border-color: #334155;
  color: #e2e8f0;
}

[data-md-color-scheme="slate"] .edu-edit-callout {
  background: rgba(37, 99, 235, 0.16);
  color: #e2e8f0;
}

[data-md-color-scheme="slate"] .edu-tool-btn {
  background: transparent;
  color: #cbd5e1;
}

[data-md-color-scheme="slate"] .edu-tool-btn:hover,
[data-md-color-scheme="slate"] .edu-tool-btn.active {
  background: rgba(248, 250, 252, 0.08);
  color: #f8fafc;
}
"""
        .replace("__FONT_SANS__", FONT_SANS)
        .replace("__FONT_DISPLAY__", FONT_DISPLAY)
        .replace("__FONT_MONO__", FONT_MONO)
        .replace("__INK__", BRAND_PALETTE["ink"])
        .replace("__TEXT__", BRAND_PALETTE["text"])
        .replace("__MUTED__", BRAND_PALETTE["muted"])
        .replace("__ACCENT__", BRAND_PALETTE["accent"])
        .replace("__BG__", BRAND_PALETTE["bg"])
        .replace("__SURFACE_SUBTLE__", BRAND_PALETTE["surface_subtle"])
        .replace("__BORDER__", BRAND_PALETTE["border"])
        .replace("__PMED_BG__", p_med.bg)
        .replace("__PMED_BORDER__", p_med.border)
        .replace("__PMED_FG__", p_med.fg)
        .replace("__PLOW_BG__", p_low.bg)
        .replace("__PLOW_BORDER__", p_low.border)
        .replace("__PLOW_FG__", p_low.fg)
        .replace("__PHIGH_BG__", p_high.bg)
        .replace("__PHIGH_BORDER__", p_high.border)
        .replace("__PHIGH_FG__", p_high.fg)
        .replace("__PURG_BG__", p_urg.bg)
        .replace("__PURG_BORDER__", p_urg.border)
        .replace("__PURG_FG__", p_urg.fg)
        .replace("__PNEU_BG__", p_neu.bg)
        .replace("__PNEU_BORDER__", p_neu.border)
        .replace("__PNEU_FG__", p_neu.fg)
        .replace("__FIELD_RADIUS__", FIELD_RADIUS)
        .replace("__BTN_PRI_BG__", btn_pri.bg)
        .replace("__BTN_PRI_HOVER__", btn_pri.hover_bg)
        .replace("__BTN_PRI_BORDER__", btn_pri.border)
        .replace("__BTN_PRI_FG__", btn_pri.fg)
        .replace("__BTN_STD_BG__", btn_std.bg)
        .replace("__BTN_STD_HOVER__", btn_std.hover_bg)
        .replace("__BTN_STD_BORDER__", btn_std.border)
        .replace("__BTN_STD_FG__", btn_std.fg)
        .replace("__BTN_Q_BG__", btn_q.bg)
        .replace("__BTN_Q_HOVER__", btn_q.hover_bg)
        .replace("__BTN_Q_BORDER__", btn_q.border)
        .replace("__BTN_Q_FG__", btn_q.fg)
    )
    (DOCS_DIR / "stylesheets" / "extra.css").write_text(extra_css_text, encoding="utf-8")

    extra_editable_json = json.dumps(sorted(editable_set))
    tab_summary_json = json.dumps(get_cookbook_tab_summary())
    editor_js_text = (
        r"""(function () {
  var canEdit = false;
  var tabSummary = __TAB_SUMMARY__;
  var editablePages = new Set(__EDITABLE_PAGES__);
  var PLUS_SVG = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14M5 12h14"/></svg>';
  var UP_SVG = '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" style="opacity:0.72;"><path d="M7 17 17 7M7 7h10v10"/></svg>';
  var DELETE_SVG = '<svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18M6 6l12 12"/></svg>';
  var SCROLL_SVG = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg>';

  function customTabSlugSet() {
    return new Set((tabSummary && tabSummary.custom_tabs) || []);
  }

  function customPagePathSet() {
    return new Set((tabSummary && tabSummary.custom_pages) || []);
  }

  function deleteCustomTab(slug, title) {
    if (!window.confirm('Delete custom tab "' + (title || slug) + '" and its custom pages?')) return;
    fetch("/cookbook-api/delete-tab", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ slug: slug })
    })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "Failed"); return j; }); })
      .then(function (res) { window.location.href = res.redirect_url || "/cookbook/"; })
      .catch(function (err) { alert(err.message); });
  }

  function deleteCustomPage(mdPath, title) {
    if (!window.confirm('Delete custom page "' + (title || mdPath) + '"?')) return;
    fetch("/cookbook-api/delete-page", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: mdPath })
    })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "Failed"); return j; }); })
      .then(function (res) { window.location.href = res.redirect_url || "/cookbook/"; })
      .catch(function (err) { alert(err.message); });
  }

  function resolveCurrentMarkdownPath() {
    var rel = window.location.pathname.replace(/^\/cookbook\/?/, "").replace(/\/$/, "");
    if (!rel) return "index.md";
    if (rel.endsWith(".html")) rel = rel.slice(0, -5);
    var direct = rel + ".md";
    if (editablePages.has(direct)) return direct;
    var idx = rel + "/index.md";
    if (editablePages.has(idx)) return idx;
    return null;
  }

  function resolveActiveSectionSlug() {
    var mdPath = resolveCurrentMarkdownPath() || "cookbook/index.md";
    var prefix = mdPath.split("/")[0];
    if (prefix === "architecture") return mdPath.indexOf("medallion") !== -1 ? "governance" : "runbooks";
    if (prefix === "strategy" || prefix === "onboarding") return "guides";
    if (prefix === "index.md") return "cookbook";
    return prefix;
  }

  function escHtml(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function splitMarkdownTableRow(ln) {
    var s = String(ln || "").trim();
    if (s.startsWith("|")) s = s.slice(1);
    if (s.endsWith("|")) s = s.slice(0, -1);
    var cells = [];
    var cur = "";
    var inCode = false;
    for (var i = 0; i < s.length; i++) {
      var ch = s[i];
      if (ch === "\\" && i + 1 < s.length) {
        cur += ch + s[i + 1];
        i++;
        continue;
      }
      if (ch === "`") {
        inCode = !inCode;
        cur += ch;
        continue;
      }
      if (ch === "|" && !inCode) {
        cells.push(cur.trim());
        cur = "";
        continue;
      }
      cur += ch;
    }
    cells.push(cur.trim());
    return cells;
  }

  function inlineMd(s) {
    var codeTokens = [];
    var masked = String(s || "").replace(/`([^`]+)`/g, function (_m, inner) {
      var idx = codeTokens.length;
      codeTokens.push('<code spellcheck="false">' + escHtml(inner) + "</code>");
      return "\u0000EDU_CODE_" + idx + "\u0000";
    });
    var out = escHtml(masked);
    out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    out = out.replace(/\*([^*]+)\*/g, "<em>$1</em>");
    out = out.replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<a href="$2">$1</a>');
    out = out.replace(/\u0000EDU_CODE_(\d+)\u0000/g, function (_m, idx) {
      return codeTokens[Number(idx)] || "";
    });
    return out;
  }

  function buildCodeBlockHtml(lang, codeText) {
    var cleanLang = (lang || "sql").trim().toLowerCase() || "text";
    var langs = ["sql", "bash", "python", "yaml", "json", "mermaid", "text"];
    if (langs.indexOf(cleanLang) === -1) langs.unshift(cleanLang);
    var opts = langs.map(function (l) {
      return '<option value="' + escHtml(l) + '"' + (l === cleanLang ? " selected" : "") + ">" + escHtml(l) + "</option>";
    }).join("");
    return (
      '<div class="edu-edit-code-wrap" data-lang="' + escHtml(cleanLang) + '">' +
      '<select class="edu-edit-lang-pill" contenteditable="false" aria-label="Code language">' + opts + "</select>" +
      '<pre data-lang="' + escHtml(cleanLang) + '" spellcheck="false"><code spellcheck="false">' + escHtml(codeText) + "</code></pre>" +
      "</div>"
    );
  }

  function buildCalloutHtml(admHead, innerHtml) {
    var m = String(admHead || 'info "Note"').match(/^([a-zA-Z0-9_-]+)\s*(?:"([\s\S]*)")?$/);
    var kind = (m && m[1]) ? m[1].toLowerCase() : "info";
    var titleTxt = (m && m[2] !== undefined) ? m[2] : "";
    var kinds = ["info", "warning", "tip", "note", "danger"];
    if (kinds.indexOf(kind) === -1) kinds.unshift(kind);
    var opts = kinds.map(function (k) {
      return '<option value="' + escHtml(k) + '"' + (k === kind ? " selected" : "") + ">" + escHtml(k) + "</option>";
    }).join("");
    return (
      '<div class="edu-edit-callout" data-admonition-head="' + escHtml(admHead) + '">' +
      '<div class="edu-edit-callout-head" contenteditable="false">' +
      '<select class="edu-edit-block-select" aria-label="Callout type">' + opts + "</select>" +
      '<input class="edu-edit-block-input" type="text" value="' + escHtml(titleTxt) + '" placeholder="Callout title" aria-label="Callout title">' +
      '<button type="button" class="edu-edit-block-remove" title="Remove callout" aria-label="Remove callout">&times;</button>' +
      "</div>" +
      '<div class="edu-edit-callout-body">' + (innerHtml || "<p></p>") + "</div></div>"
    );
  }

  function buildDetailsHtml(detHead, openByDefault, innerHtml) {
    var m = String(detHead || 'note "Details"').match(/^([a-zA-Z0-9_-]+)\s*(?:"([\s\S]*)")?$/);
    var kind = (m && m[1]) ? m[1].toLowerCase() : "note";
    var titleTxt = (m && m[2] !== undefined) ? m[2] : "";
    var kinds = ["note", "info", "example", "tip", "warning"];
    if (kinds.indexOf(kind) === -1) kinds.unshift(kind);
    var opts = kinds.map(function (k) {
      return '<option value="' + escHtml(k) + '"' + (k === kind ? " selected" : "") + ">" + escHtml(k) + "</option>";
    }).join("");
    return (
      '<div class="edu-edit-details-block" data-details-head="' + escHtml(detHead) + '" data-details-open="' + (openByDefault ? "1" : "0") + '">' +
      '<div class="edu-edit-callout-head" contenteditable="false">' +
      '<span class="edu-edit-tab-pill">Detail</span>' +
      '<select class="edu-edit-block-select" aria-label="Detail type">' + opts + "</select>" +
      '<input class="edu-edit-block-input" type="text" value="' + escHtml(titleTxt) + '" placeholder="Collapsible detail title" aria-label="Collapsible detail title">' +
      '<button type="button" class="edu-edit-block-remove" title="Remove detail block" aria-label="Remove detail block">&times;</button>' +
      "</div>" +
      '<div class="edu-edit-details-body">' + (innerHtml || "<p></p>") + "</div></div>"
    );
  }

  function buildTabBlockHtml(tabTitle, innerHtml) {
    return (
      '<div class="edu-edit-tab-block" data-tab-title="' + escHtml(tabTitle) + '">' +
      '<div class="edu-edit-tab-badge" contenteditable="false">' +
      '<span class="edu-edit-tab-pill">Tab</span>' +
      '<input class="edu-edit-block-input" type="text" value="' + escHtml(tabTitle) + '" placeholder="Tab title" aria-label="Tab title">' +
      '<button type="button" class="edu-edit-block-remove" title="Remove tab block" aria-label="Remove tab block">&times;</button>' +
      "</div>" +
      '<div class="edu-edit-tab-body">' + (innerHtml || "<p></p>") + "</div></div>"
    );
  }

  function renderMarkdownPreview(md) {
    var lines = String(md || "").split(/\r?\n/);
    var html = [];
    var inCode = false;
    var codeLang = "";
    var codeBuf = [];
    var inMath = false;
    var mathBuf = [];
    var inTable = false;
    var listKind = "";
    var inRawGrid = false;
    var rawGridBuf = [];

    function closeLists() {
      if (listKind === "ul") { html.push("</ul>"); listKind = ""; }
      else if (listKind === "ol") { html.push("</ol>"); listKind = ""; }
    }

    for (var i = 0; i < lines.length; i++) {
      var ln = lines[i];
      if (!inCode && !inMath && /^<div class="grid cards"/.test(ln.trim())) {
        closeLists();
        if (inTable) { html.push("</tbody></table>"); inTable = false; }
        inRawGrid = true;
        rawGridBuf = [ln];
        continue;
      }
      if (inRawGrid) {
        rawGridBuf.push(ln);
        if (ln.trim() === "</div>") {
          inRawGrid = false;
          html.push('<div class="edu-edit-raw-card" contenteditable="false" data-raw-md="' + escHtml(rawGridBuf.join("\n")) + '">Card Grid Block (edit in Split/Markdown)</div>');
        }
        continue;
      }
      if (!inCode && /^\s*\$\$\s*$/.test(ln)) {
        closeLists();
        if (inTable) { html.push("</tbody></table>"); inTable = false; }
        if (!inMath) {
          inMath = true;
          mathBuf = [];
        } else {
          inMath = false;
          html.push('<div class="edu-edit-math-block" data-math-block="1">' + escHtml(mathBuf.join("\n")) + "</div>");
        }
        continue;
      }
      if (inMath) {
        mathBuf.push(ln);
        continue;
      }
      if (/^\s*```/.test(ln)) {
        if (!inCode) {
          closeLists();
          if (inTable) { html.push("</tbody></table>"); inTable = false; }
          inCode = true;
          codeLang = ln.replace(/^\s*```/, "").trim();
          codeBuf = [];
        } else {
          inCode = false;
          html.push(buildCodeBlockHtml(codeLang, codeBuf.join("\n")));
        }
        continue;
      }
      if (inCode) {
        codeBuf.push(ln);
        continue;
      }
      if (/^\s*\|.+\|\s*$/.test(ln)) {
        closeLists();
        var cells = splitMarkdownTableRow(ln);
        if (cells.every(function (c) { return /^:?--+?:?$/.test(c); })) continue;
        if (!inTable) {
          inTable = true;
          html.push("<table><thead><tr>" + cells.map(function (c) { return "<th>" + inlineMd(c) + "</th>"; }).join("") + "</tr></thead><tbody>");
        } else {
          html.push("<tr>" + cells.map(function (c) { return "<td>" + inlineMd(c) + "</td>"; }).join("") + "</tr>");
        }
        continue;
      }
      if (inTable) { html.push("</tbody></table>"); inTable = false; }
      if (/^[-*]\s+\[( |x|X)\]\s+/.test(ln)) {
        if (listKind !== "ul") { closeLists(); html.push('<ul class="edu-task-list">'); listKind = "ul"; }
        var checked = /^[-*]\s+\[(x|X)\]/.test(ln);
        var taskTxt = ln.replace(/^[-*]\s+\[( |x|X)\]\s+/, "");
        html.push('<li data-task="1"><input type="checkbox"' + (checked ? " checked" : "") + ' /> ' + inlineMd(taskTxt) + "</li>");
        continue;
      }
      if (/^[-*]\s+/.test(ln)) {
        if (listKind !== "ul") { closeLists(); html.push("<ul>"); listKind = "ul"; }
        html.push("<li>" + inlineMd(ln.replace(/^[-*]\s+/, "")) + "</li>");
        continue;
      }
      if (/^\d+\.\s+/.test(ln)) {
        if (listKind !== "ol") { closeLists(); html.push("<ol>"); listKind = "ol"; }
        html.push("<li>" + inlineMd(ln.replace(/^\d+\.\s+/, "")) + "</li>");
        continue;
      }
      closeLists();
      if (/^---\s*$/.test(ln)) { html.push("<hr />"); continue; }
      if (/^###\s+/.test(ln)) { html.push("<h3>" + inlineMd(ln.replace(/^###\s+/, "")) + "</h3>"); continue; }
      if (/^##\s+/.test(ln)) { html.push("<h2>" + inlineMd(ln.replace(/^##\s+/, "")) + "</h2>"); continue; }
      if (/^#\s+/.test(ln)) { html.push("<h1>" + inlineMd(ln.replace(/^#\s+/, "")) + "</h1>"); continue; }
      if (/^!!!\s+/.test(ln)) {
        var admHead = ln.replace(/^!!!\s+/, "").trim();
        var admBodyLines = [];
        while (i + 1 < lines.length && (/^    /.test(lines[i + 1]) || !lines[i + 1].trim())) {
          if (!lines[i + 1].trim() && (i + 2 >= lines.length || !/^    /.test(lines[i + 2]))) break;
          i++;
          admBodyLines.push(lines[i].replace(/^    /, ""));
        }
        var admInner = admBodyLines.length ? renderMarkdownPreview(admBodyLines.join("\n")) : "<p></p>";
        html.push(buildCalloutHtml(admHead, admInner));
        continue;
      }
      if (/^\?\?\?\+?\s+/.test(ln)) {
        var openByDef = /^\?\?\?\+/.test(ln);
        var detHead = ln.replace(/^\?\?\?\+?\s+/, "").trim();
        var detBodyLines = [];
        while (i + 1 < lines.length && (/^    /.test(lines[i + 1]) || !lines[i + 1].trim())) {
          if (!lines[i + 1].trim() && (i + 2 >= lines.length || !/^    /.test(lines[i + 2]))) break;
          i++;
          detBodyLines.push(lines[i].replace(/^    /, ""));
        }
        var detInner = detBodyLines.length ? renderMarkdownPreview(detBodyLines.join("\n")) : "<p></p>";
        html.push(buildDetailsHtml(detHead, openByDef, detInner));
        continue;
      }
      if (/^===\s+/.test(ln)) {
        var tabTitle = ln.replace(/^===\s+/, "").trim().replace(/^"(.*)"$/, "$1");
        var tabBodyLines = [];
        while (i + 1 < lines.length && (/^    /.test(lines[i + 1]) || !lines[i + 1].trim())) {
          if (!lines[i + 1].trim() && (i + 2 >= lines.length || !/^    /.test(lines[i + 2]))) break;
          i++;
          tabBodyLines.push(lines[i].replace(/^    /, ""));
        }
        var tabInner = tabBodyLines.length ? renderMarkdownPreview(tabBodyLines.join("\n")) : "<p></p>";
        html.push(buildTabBlockHtml(tabTitle, tabInner));
        continue;
      }
      if (/^>\s+/.test(ln)) { html.push("<blockquote>" + inlineMd(ln.replace(/^>\s+/, "")) + "</blockquote>"); continue; }
      if (!ln.trim()) continue;
      html.push("<p>" + inlineMd(ln) + "</p>");
    }
    if (inCode) html.push(buildCodeBlockHtml(codeLang, codeBuf.join("\n")));
    if (inMath) html.push('<div class="edu-edit-math-block" data-math-block="1">' + escHtml(mathBuf.join("\n")) + "</div>");
    closeLists();
    if (inTable) html.push("</tbody></table>");
    return html.join("\n");
  }

  function inlineNodeToMd(node) {
    if (node.nodeType === 3) return node.nodeValue || "";
    if (node.nodeType !== 1) return "";
    var tag = node.tagName.toLowerCase();
    if (tag === "input" && node.type === "checkbox") return "";
    var inner = Array.prototype.map.call(node.childNodes, inlineNodeToMd).join("");
    if (tag === "strong" || tag === "b") return "**" + inner + "**";
    if (tag === "em" || tag === "i") return "*" + inner + "*";
    if (tag === "code") return "`" + inner + "`";
    if (tag === "a") return "[" + inner + "](" + (node.getAttribute("href") || "") + ")";
    if (tag === "br") return " ";
    return inner;
  }

  function htmlToMarkdown(root) {
    var blocks = [];
    Array.prototype.forEach.call(root.childNodes, function (node) {
      if (node.nodeType === 3) {
        var txt = (node.nodeValue || "").trim();
        if (txt) blocks.push(txt);
        return;
      }
      if (node.nodeType !== 1) return;
      if (node.dataset && node.dataset.rawMd) {
        blocks.push(node.dataset.rawMd);
        return;
      }
      var tag = node.tagName.toLowerCase();
      if (tag === "h1") { blocks.push("# " + inlineNodeToMd(node).trim()); }
      else if (tag === "h2") { blocks.push("## " + inlineNodeToMd(node).trim()); }
      else if (tag === "h3") { blocks.push("### " + inlineNodeToMd(node).trim()); }
      else if (tag === "h4") { blocks.push("=== " + inlineNodeToMd(node).trim()); }
      else if (tag === "hr") { blocks.push("---"); }
      else if (tag === "blockquote") { blocks.push("> " + inlineNodeToMd(node).trim()); }
      else if (tag === "ul") {
        var items = Array.prototype.map.call(node.children, function (li) {
          var cb = li.querySelector('input[type="checkbox"]');
          if (cb) return "- [" + (cb.checked ? "x" : " ") + "] " + inlineNodeToMd(li).trim();
          return "- " + inlineNodeToMd(li).trim();
        });
        if (items.length) blocks.push(items.join("\n"));
      } else if (tag === "ol") {
        var oitems = Array.prototype.map.call(node.children, function (li, idx) {
          return (idx + 1) + ". " + inlineNodeToMd(li).trim();
        });
        if (oitems.length) blocks.push(oitems.join("\n"));
      } else if (node.classList && node.classList.contains("edu-edit-code-wrap")) {
        var preEl = node.querySelector("pre");
        var selEl = node.querySelector(".edu-edit-lang-pill");
        var lang = (selEl ? selEl.value : (preEl ? preEl.getAttribute("data-lang") : "")) || "";
        var codeText = ((preEl ? preEl.textContent : "") || "").replace(/\n+$/, "");
        blocks.push("```" + lang + "\n" + codeText + "\n```");
      } else if (tag === "pre") {
        var plang = node.getAttribute("data-lang") || "";
        var pcode = (node.textContent || "").replace(/\n+$/, "");
        blocks.push("```" + plang + "\n" + pcode + "\n```");
      } else if (node.classList && node.classList.contains("edu-edit-math-block")) {
        blocks.push("$$\n" + (node.textContent || "").trim() + "\n$$");
      } else if (tag === "table") {
        var rows = [];
        var ths = Array.prototype.map.call(node.querySelectorAll("thead th"), function (th) { return inlineNodeToMd(th).trim(); });
        if (ths.length) {
          rows.push("| " + ths.join(" | ") + " |");
          rows.push("| " + ths.map(function () { return ":---"; }).join(" | ") + " |");
        }
        Array.prototype.forEach.call(node.querySelectorAll("tbody tr"), function (tr) {
          var tds = Array.prototype.map.call(tr.querySelectorAll("td"), function (td) { return inlineNodeToMd(td).trim(); });
          if (tds.length) rows.push("| " + tds.join(" | ") + " |");
        });
        if (rows.length) blocks.push(rows.join("\n"));
      } else if (node.classList && node.classList.contains("edu-edit-callout")) {
        var admHead = node.getAttribute("data-admonition-head") || 'info "Note"';
        var admBodyEl = node.querySelector(".edu-edit-callout-body") || node;
        var admMd = htmlToMarkdown(admBodyEl).trim();
        var admIndented = admMd.split("\n").map(function (l) { return l ? "    " + l : ""; }).join("\n");
        blocks.push("!!! " + admHead + (admIndented ? "\n" + admIndented : ""));
      } else if (node.classList && node.classList.contains("edu-edit-details-block")) {
        var detHead = node.getAttribute("data-details-head") || 'note "Details"';
        var detPrefix = node.getAttribute("data-details-open") === "1" ? "???+ " : "??? ";
        var detBodyEl = node.querySelector(".edu-edit-details-body") || node;
        var detMd = htmlToMarkdown(detBodyEl).trim();
        var detIndented = detMd.split("\n").map(function (l) { return l ? "    " + l : ""; }).join("\n");
        blocks.push(detPrefix + detHead + (detIndented ? "\n" + detIndented : ""));
      } else if (node.classList && node.classList.contains("edu-edit-tab-block")) {
        var tabT = node.getAttribute("data-tab-title") || "Recipe";
        var tabBodyEl = node.querySelector(".edu-edit-tab-body") || node;
        var tabMd = htmlToMarkdown(tabBodyEl).trim();
        var tabIndented = tabMd.split("\n").map(function (l) { return l ? "    " + l : ""; }).join("\n");
        blocks.push('=== "' + tabT + '"\n\n' + tabIndented);
      } else {
        var p = inlineNodeToMd(node).trim();
        if (p) blocks.push(p);
      }
    });
    return blocks.join("\n\n") + "\n";
  }

  function wrapOrInsert(ta, before, after, placeholder) {
    var start = ta.selectionStart || 0;
    var end = ta.selectionEnd || 0;
    var selected = ta.value.slice(start, end) || placeholder;
    var replacement = before + selected + after;
    ta.value = ta.value.slice(0, start) + replacement + ta.value.slice(end);
    ta.focus();
    ta.selectionStart = start + before.length;
    ta.selectionEnd = start + before.length + selected.length;
    ta.dispatchEvent(new Event("input"));
  }

  function openEditor(mdPath, openWithNewSection) {
    fetch("/cookbook-api/page?path=" + encodeURIComponent(mdPath), { credentials: "same-origin" })
      .then(function (r) {
        if (!r.ok) throw new Error("Unable to load page (" + r.status + ")");
        return r.json();
      })
      .then(function (data) {
        var raw = data.content || "";
        var prefix = "";
        var bodyText = raw;
        var mastMatch = raw.match(/^(<div class="edu-masthead"[\s\S]*?<\/div>\s*\n*)/);
        if (mastMatch) {
          prefix = mastMatch[1];
          bodyText = raw.slice(prefix.length);
        }

        var backdrop = document.createElement("div");
        backdrop.className = "edu-edit-modal-backdrop";
        var modal = document.createElement("div");
        modal.className = "edu-edit-modal";
        modal.setAttribute("role", "dialog");
        modal.setAttribute("aria-modal", "true");
        modal.setAttribute("aria-label", "Cookbook Editor for " + mdPath);

        var isDirty = false;
        function beforeUnloadGuard(ev) {
          if (!isDirty) return;
          ev.preventDefault();
          ev.returnValue = "";
        }
        window.addEventListener("beforeunload", beforeUnloadGuard);
        function cleanupModal() {
          window.removeEventListener("beforeunload", beforeUnloadGuard);
          document.removeEventListener("selectionchange", updateActiveTools);
          document.removeEventListener("keydown", onModalKeydown);
          backdrop.remove();
        }
        function tryClose() {
          if (isDirty && !window.confirm("Discard unsaved Cookbook edits?")) return;
          cleanupModal();
        }
        backdrop.addEventListener("click", function (ev) {
          if (ev.target === backdrop) tryClose();
        });

        var header = document.createElement("div");
        header.className = "edu-edit-header";
        var titleWrap = document.createElement("div");
        titleWrap.className = "edu-edit-title-wrap";
        var h1Text = ((document.querySelector(".md-typeset h1") || {}).textContent || mdPath).replace(/¶$/, "").trim();
        var titleMain = document.createElement("span");
        titleMain.className = "edu-edit-title-main";
        titleMain.textContent = h1Text;
        var titlePath = document.createElement("span");
        titlePath.className = "edu-edit-title-path";
        titlePath.textContent = mdPath;
        titleWrap.appendChild(titleMain);
        titleWrap.appendChild(titlePath);

        var rightGroup = document.createElement("div");
        rightGroup.style.display = "flex";
        rightGroup.style.gap = "8px";
        rightGroup.style.alignItems = "center";

        var body = document.createElement("div");
        body.className = "edu-edit-body mode-visual";
        var currentMode = "visual";

        var segWrap = document.createElement("div");
        segWrap.className = "edu-edit-segmented";
        segWrap.setAttribute("role", "tablist");
        var modeBtns = [];
        [["visual", "Visual"], ["split", "Split"], ["markdown", "Markdown"]].forEach(function (pair) {
          var b = document.createElement("button");
          b.className = "edu-seg-btn" + (pair[0] === "visual" ? " active" : "");
          b.type = "button";
          b.textContent = pair[1];
          b.onclick = function () {
            currentMode = pair[0];
            modeBtns.forEach(function (x) { x.classList.remove("active"); });
            b.classList.add("active");
            body.className = "edu-edit-body mode-" + pair[0];
            updateActiveTools();
          };
          modeBtns.push(b);
          segWrap.appendChild(b);
        });
        rightGroup.appendChild(segWrap);

        if (data.is_generated) {
          var resetBtn = document.createElement("button");
          resetBtn.className = "edu-btn edu-btn-quiet";
          resetBtn.type = "button";
          resetBtn.textContent = "Reset";
          resetBtn.title = "Restore generated Markdown from dbt / glossary YAML";
          resetBtn.onclick = function () {
            if (!window.confirm("Reset this page back to the dbt/YAML generated source?")) return;
            fetch("/cookbook-api/reset", {
              method: "POST",
              credentials: "same-origin",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ path: mdPath })
            })
              .then(function (r) { return r.json(); })
              .then(function (res) {
                if (res && typeof res.content === "string") {
                  ta.value = res.content;
                  preview.innerHTML = renderMarkdownPreview(ta.value);
                  rebuildSectionRail();
                  isDirty = false;
                  saveBtn.disabled = true;
                }
              });
          };
          rightGroup.appendChild(resetBtn);
        }

        var discardBtn = document.createElement("button");
        discardBtn.className = "edu-btn";
        discardBtn.type = "button";
        discardBtn.textContent = "Discard";
        discardBtn.onclick = tryClose;
        rightGroup.appendChild(discardBtn);

        var saveBtn = document.createElement("button");
        saveBtn.className = "edu-btn edu-btn-primary";
        saveBtn.type = "button";
        saveBtn.textContent = "Publish";
        saveBtn.disabled = true;
        rightGroup.appendChild(saveBtn);

        header.appendChild(titleWrap);
        header.appendChild(rightGroup);

        var sheetBody = document.createElement("div");
        sheetBody.className = "edu-edit-sheet-body";

        var rail = document.createElement("aside");
        rail.className = "edu-edit-rail";
        var railTop = document.createElement("div");
        railTop.className = "edu-rail-top";
        var railAddBtn = document.createElement("button");
        railAddBtn.className = "edu-circle-icon";
        railAddBtn.type = "button";
        railAddBtn.title = "New section or SQL recipe";
        railAddBtn.setAttribute("aria-label", "New section or SQL recipe");
        railAddBtn.innerHTML = PLUS_SVG;
        railTop.appendChild(railAddBtn);
        var railList = document.createElement("div");
        rail.appendChild(railTop);
        rail.appendChild(railList);

        var mainPane = document.createElement("div");
        mainPane.className = "edu-edit-main";

        var inlineForm = document.createElement("div");
        inlineForm.className = "edu-edit-inline-form";

        var ta = document.createElement("textarea");
        ta.className = "edu-edit-textarea";
        ta.spellcheck = false;
        ta.value = bodyText;

        var preview = document.createElement("div");
        preview.className = "edu-edit-preview";
        preview.contentEditable = "true";
        preview.spellcheck = true;
        preview.innerHTML = renderMarkdownPreview(bodyText);

        function rebuildSectionRail() {
          railList.innerHTML = "";
          var headings = preview.querySelectorAll("h2");
          headings.forEach(function (h2, idx) {
            var btn = document.createElement("button");
            btn.type = "button";
            btn.className = "edu-edit-rail-link" + (idx === 0 ? " active" : "");
            btn.textContent = (h2.textContent || "").trim() || ("Section " + (idx + 1));
            btn.onclick = function () {
              railList.querySelectorAll(".edu-edit-rail-link").forEach(function (x) { x.classList.remove("active"); });
              btn.classList.add("active");
              h2.scrollIntoView({ behavior: "smooth", block: "start" });
            };
            railList.appendChild(btn);
          });
        }
        rebuildSectionRail();

        function insertNewSectionBlock() {
          var isSql = mdPath.indexOf("cookbook/") === 0;
          var htmlSnippet = isSql
            ? '<h2>New SQL Recipe</h2>' + buildCodeBlockHtml("sql", "SELECT term_code, student_campus_code\nFROM main_semantic.sem_enrollment_kpis\nWHERE term_code = '20253' AND snapshot_type = 'census' AND snapshot_version = 1;")
            : '<h2>New Governance or Runbook Section</h2><p>Document the canonical rule, steward, or operational step here.</p>';
          if (currentMode === "markdown") {
            var mdSnippet = isSql
              ? "\n\n## New SQL Recipe\n\n```sql\nSELECT term_code, student_campus_code\nFROM main_semantic.sem_enrollment_kpis\nWHERE term_code = '20253' AND snapshot_type = 'census' AND snapshot_version = 1;\n```\n"
              : "\n\n## New Governance or Runbook Section\n\nDocument the canonical rule, steward, or operational step here.\n";
            ta.value = ta.value.replace(/\s*$/, "") + mdSnippet;
            ta.dispatchEvent(new Event("input"));
          } else {
            var tmp = document.createElement("div");
            tmp.innerHTML = htmlSnippet;
            var firstInserted = tmp.firstElementChild;
            while (tmp.firstChild) preview.appendChild(tmp.firstChild);
            preview.dispatchEvent(new Event("input"));
            rebuildSectionRail();
            if (firstInserted) firstInserted.scrollIntoView({ behavior: "smooth", block: "start" });
          }
        }
        railAddBtn.onclick = insertNewSectionBlock;

        preview.addEventListener("input", function (ev) {
          var tgt = ev.target;
          if (tgt && tgt.classList && tgt.classList.contains("edu-edit-block-input")) {
            var tabBlk = tgt.closest(".edu-edit-tab-block");
            if (tabBlk) tabBlk.setAttribute("data-tab-title", tgt.value || "Recipe");
            var callBlk = tgt.closest(".edu-edit-callout");
            if (callBlk) {
              var sel = callBlk.querySelector(".edu-edit-block-select");
              callBlk.setAttribute("data-admonition-head", (sel ? sel.value : "info") + ' "' + (tgt.value || "") + '"');
            }
            var detBlk = tgt.closest(".edu-edit-details-block");
            if (detBlk) {
              var dsel = detBlk.querySelector(".edu-edit-block-select");
              detBlk.setAttribute("data-details-head", (dsel ? dsel.value : "note") + ' "' + (tgt.value || "") + '"');
            }
          }
        });
        preview.addEventListener("change", function (ev) {
          var tgt = ev.target;
          if (tgt && tgt.classList && tgt.classList.contains("edu-edit-block-select")) {
            var callBlk = tgt.closest(".edu-edit-callout");
            if (callBlk) {
              var inp = callBlk.querySelector(".edu-edit-block-input");
              callBlk.setAttribute("data-admonition-head", tgt.value + ' "' + (inp ? inp.value : "") + '"');
              preview.dispatchEvent(new Event("input"));
            }
            var detBlk = tgt.closest(".edu-edit-details-block");
            if (detBlk) {
              var dinp = detBlk.querySelector(".edu-edit-block-input");
              detBlk.setAttribute("data-details-head", tgt.value + ' "' + (dinp ? dinp.value : "") + '"');
              preview.dispatchEvent(new Event("input"));
            }
          } else if (tgt && tgt.classList && tgt.classList.contains("edu-edit-lang-pill")) {
            var wrap = tgt.closest(".edu-edit-code-wrap");
            if (wrap) {
              wrap.setAttribute("data-lang", tgt.value);
              var pre = wrap.querySelector("pre");
              if (pre) pre.setAttribute("data-lang", tgt.value);
              preview.dispatchEvent(new Event("input"));
            }
          } else if (tgt && tgt.type === "checkbox") {
            preview.dispatchEvent(new Event("input"));
          }
        });
        preview.addEventListener("click", function (ev) {
          var tgt = ev.target;
          if (tgt && tgt.classList && tgt.classList.contains("edu-edit-block-remove")) {
            var blk = tgt.closest(".edu-edit-callout, .edu-edit-details-block, .edu-edit-tab-block");
            if (blk) {
              blk.remove();
              preview.dispatchEvent(new Event("input"));
            }
          }
        });

        function markDirty() {
          if (!isDirty) {
            isDirty = true;
            saveBtn.disabled = false;
            saveBtn.textContent = "Publish ●";
          }
        }

        var syncing = false;
        ta.addEventListener("input", function () {
          markDirty();
          if (syncing) return;
          syncing = true;
          preview.innerHTML = renderMarkdownPreview(ta.value);
          rebuildSectionRail();
          syncing = false;
        });
        preview.addEventListener("input", function () {
          markDirty();
          if (syncing) return;
          syncing = true;
          ta.value = htmlToMarkdown(preview);
          rebuildSectionRail();
          syncing = false;
        });

        var savedRange = null;
        function saveSelection() {
          var sel = window.getSelection();
          if (sel && sel.rangeCount > 0 && preview.contains(sel.anchorNode)) {
            savedRange = sel.getRangeAt(0).cloneRange();
          }
        }

        var svgUndo = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M9 15 3 9m0 0 6-6M3 9h12a6 6 0 0 1 0 12h-3"/></svg>';
        var svgRedo = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="m15 15 6-6m0 0-6-6m6 6H9a6 6 0 0 0 0 12h3"/></svg>';
        var svgBold = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M6 12h9a4 4 0 0 1 0 8H7a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h7a4 4 0 0 1 0 8"/></svg>';
        var svgItalic = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><line x1="19" y1="4" x2="10" y2="4"/><line x1="14" y1="20" x2="5" y2="20"/><line x1="15" y1="4" x2="9" y2="20"/></svg>';
        var svgCode = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>';
        var svgLink = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>';
        var svgUl = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r="1" fill="currentColor"/><circle cx="4.5" cy="12" r="1" fill="currentColor"/><circle cx="4.5" cy="18" r="1" fill="currentColor"/></svg>';
        var svgOl = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M10 6h10M10 12h10M10 18h10"/><path d="M4 6h1v4M4 10h2M4 15.5a1.5 1.5 0 0 1 3 0c0 1-3 2-3 3h3" stroke-width="1.6"/></svg>';
        var svgCheck = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="4.5" width="6" height="6" rx="1.2"/><path d="m5 7.5 1.2 1.2 2-2.2M13 7.5h7.5M3.5 14.5h6v6h-6zM13 17.5h7.5"/></svg>';
        var svgTable = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M3 9.5h18M9.5 9.5V20M15 9.5V20"/></svg>';
        var svgSql = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="3"/><path d="m8 10 3 2.5L8 15M13 15h3"/></svg>';
        var svgCallout = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 11.5v5M12 8h.01"/></svg>';
        var svgDetails = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="m8 10 4 4 4-4"/></svg>';
        var svgMermaid = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3.5" width="7" height="5" rx="1.2"/><rect x="14" y="3.5" width="7" height="5" rx="1.2"/><rect x="8.5" y="15.5" width="7" height="5" rx="1.2"/><path d="M6.5 8.5v3h11v-3M12 11.5v4"/></svg>';
        var svgMath = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M18 5H7l6 7-6 7h11"/></svg>';
        var svgQuote = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6v12M9 8h11M9 12h11M9 16h7"/></svg>';
        var svgHr = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round"><path d="M4 12h16"/></svg>';

        function openLinkForm() {
          saveSelection();
          inlineForm.innerHTML = "";
          inlineForm.dataset.kind = "link";
          inlineForm.className = "edu-edit-inline-form open";
          var dlId = "edu-cookbook-pages-dl";
          var dl = document.getElementById(dlId);
          if (!dl) {
            dl = document.createElement("datalist");
            dl.id = dlId;
            Array.from(editablePages).sort().forEach(function (pg) {
              var opt = document.createElement("option");
              opt.value = "/cookbook/" + (pg === "index.md" ? "" : pg.replace(/\.md$/, "/"));
              dl.appendChild(opt);
            });
            modal.appendChild(dl);
          }
          var urlInp = document.createElement("input");
          urlInp.className = "edu-edit-inline-input";
          urlInp.setAttribute("list", dlId);
          urlInp.placeholder = "Pick a Cookbook page or paste URL...";
          urlInp.value = "/cookbook/";
          urlInp.style.minWidth = "300px";
          var applyLink = document.createElement("button");
          applyLink.className = "edu-btn edu-btn-primary";
          applyLink.type = "button";
          applyLink.textContent = "Insert Link";
          var cancelLink = document.createElement("button");
          cancelLink.className = "edu-edit-icon-close";
          cancelLink.type = "button";
          cancelLink.innerHTML = "&times;";
          cancelLink.setAttribute("aria-label", "Dismiss link bar");
          cancelLink.onclick = function () { inlineForm.className = "edu-edit-inline-form"; };
          function submitLink() {
            var u = urlInp.value.trim();
            if (!u) return;
            inlineForm.className = "edu-edit-inline-form";
            if (currentMode === "markdown") {
              wrapOrInsert(ta, "[", "](" + u + ")", "Link text");
            } else {
              preview.focus();
              if (savedRange) {
                var s = window.getSelection();
                s.removeAllRanges();
                s.addRange(savedRange);
              }
              document.execCommand("createLink", false, u);
              preview.dispatchEvent(new Event("input"));
            }
          }
          applyLink.onclick = submitLink;
          urlInp.addEventListener("keydown", function (ev) {
            if (ev.key === "Enter") { ev.preventDefault(); submitLink(); }
          });
          inlineForm.appendChild(urlInp);
          inlineForm.appendChild(applyLink);
          inlineForm.appendChild(cancelLink);
          urlInp.focus();
          urlInp.select();
        }

        var toolbar = document.createElement("div");
        toolbar.className = "edu-edit-toolbar";
        var toolsRow = document.createElement("div");
        toolsRow.className = "edu-edit-tools-row";

        var tools = [
          [svgUndo, "", "", "", function () { document.execCommand("undo"); }, null, "Undo (Cmd/Ctrl+Z)"],
          [svgRedo, "", "", "", function () { document.execCommand("redo"); }, null, "Redo (Cmd/Ctrl+Shift+Z)"],
          "sep",
          ["<span class='edu-tool-h2'>H2</span>", "## ", "", "Section Heading", function () { document.execCommand("formatBlock", false, "h2"); }, "h2", "Section Heading (H2)"],
          ["<span class='edu-tool-h3'>H3</span>", "### ", "", "Subsection Heading", function () { document.execCommand("formatBlock", false, "h3"); }, "h3", "Subsection Heading (H3)"],
          "sep",
          [svgBold, "**", "**", "bold text", function () { document.execCommand("bold"); }, "bold", "Bold (Cmd/Ctrl+B)"],
          [svgItalic, "*", "*", "italic text", function () { document.execCommand("italic"); }, "italic", "Italic (Cmd/Ctrl+I)"],
          [svgCode, "`", "`", "column_name", function () { document.execCommand("insertHTML", false, '<code spellcheck="false">' + escHtml(window.getSelection().toString() || "column_name") + "</code>"); }, "code", "Inline Code (Cmd/Ctrl+E)"],
          [svgLink, "[", "](/cookbook/)", "Link text", openLinkForm, "link", "Insert Link (Cmd/Ctrl+K)"],
          "sep",
          [svgUl, "- ", "", "List item", function () { document.execCommand("insertUnorderedList"); }, "list", "Bulleted List"],
          [svgOl, "1. ", "", "Step", function () { document.execCommand("insertOrderedList"); }, "ol", "Numbered List"],
          [svgCheck, "- [ ] ", "", "Checklist item", function () { document.execCommand("insertHTML", false, '<ul class="edu-task-list"><li data-task="1"><input type="checkbox" /> Checklist item</li></ul><p></p>'); }, "task", "Checklist (- [ ])"],
          "sep",
          [svgTable, "\n| Column | Rule |\n| :--- | :--- |\n| ", " | Description |\n", "term_code", function () { document.execCommand("insertHTML", false, "<table><thead><tr><th>Column</th><th>Rule</th></tr></thead><tbody><tr><td>term_code</td><td>Description</td></tr></tbody></table><p></p>"); }, null, "Table"],
          [svgSql, "\n```sql\n", "\n```\n", "SELECT * FROM main_semantic.sem_enrollment_kpis LIMIT 10;", function () { document.execCommand("insertHTML", false, buildCodeBlockHtml("sql", "SELECT * FROM main_semantic.sem_enrollment_kpis LIMIT 10;") + "<p></p>"); }, null, "Code Block"],
          [svgCallout, '\n!!! info "Note"\n    ', "\n", "Add guidance for analysts here.", function () { document.execCommand("insertHTML", false, buildCalloutHtml('info "Note"', "<p>Add guidance for analysts here.</p>") + "<p></p>"); }, null, "Callout (!!!)"],
          [svgDetails, '\n??? note "Details"\n    ', "\n", "Expandable details here.", function () { document.execCommand("insertHTML", false, buildDetailsHtml('note "Details"', false, "<p>Expandable details here.</p>") + "<p></p>"); }, null, "Collapsible Detail (???)"],
          [svgMermaid, "\n```mermaid\n", "\n```\n", "flowchart LR\n  A[Source] --> B[Gold]", function () { document.execCommand("insertHTML", false, buildCodeBlockHtml("mermaid", "flowchart LR\n  A[Source] --> B[Gold]") + "<p></p>"); }, null, "Mermaid Diagram"],
          [svgMath, "\n$$\n", "\n$$\n", "z = 0.6745 \\cdot \\frac{x - \\tilde{x}}{\\mathrm{MAD}}", function () { document.execCommand("insertHTML", false, '<div class="edu-edit-math-block" data-math-block="1">z = 0.6745 \\cdot \\frac{x - \\tilde{x}}{\\mathrm{MAD}}</div><p></p>'); }, null, "Math Block ($$)"],
          [svgQuote, "> ", "", "Quotation or governing note", function () { document.execCommand("formatBlock", false, "blockquote"); }, null, "Blockquote"],
          [svgHr, "\n---\n", "", "", function () { document.execCommand("insertHTML", false, "<hr /><p></p>"); }, null, "Divider (---)"]
        ];
        var toolBtnMap = {};
        tools.forEach(function (t) {
          if (t === "sep") {
            var sep = document.createElement("span");
            sep.className = "edu-tool-sep";
            toolsRow.appendChild(sep);
            return;
          }
          var btn = document.createElement("button");
          btn.className = "edu-tool-btn";
          btn.type = "button";
          btn.innerHTML = t[0];
          if (t[6]) {
            btn.title = t[6];
            btn.setAttribute("aria-label", t[6]);
          }
          if (t[5]) toolBtnMap[t[5]] = btn;
          btn.onclick = function () {
            if (t[5] === "link") {
              t[4]();
              return;
            }
            if (currentMode === "markdown") {
              wrapOrInsert(ta, t[1], t[2], t[3]);
            } else {
              preview.focus();
              t[4]();
              preview.dispatchEvent(new Event("input"));
            }
          };
          toolsRow.appendChild(btn);
        });

        var tableTools = document.createElement("div");
        tableTools.className = "edu-edit-table-tools";
        var activeTable = null;
        var activeRow = null;
        [["+ Row", function () {
          if (!activeTable) return;
          var tbody = activeTable.querySelector("tbody") || activeTable;
          var cols = (activeTable.querySelector("tr") || { cells: [] }).cells.length || 2;
          var tr = document.createElement("tr");
          for (var c = 0; c < cols; c++) {
            var td = document.createElement("td");
            td.textContent = "Value";
            tr.appendChild(td);
          }
          tbody.appendChild(tr);
          preview.dispatchEvent(new Event("input"));
        }], ["+ Col", function () {
          if (!activeTable) return;
          Array.prototype.forEach.call(activeTable.querySelectorAll("tr"), function (tr) {
            var isHead = tr.parentNode && tr.parentNode.tagName.toLowerCase() === "thead";
            var cell = document.createElement(isHead ? "th" : "td");
            cell.textContent = isHead ? "Column" : "Value";
            tr.appendChild(cell);
          });
          preview.dispatchEvent(new Event("input"));
        }], ["− Row", function () {
          if (activeRow && activeRow.parentNode && activeRow.parentNode.tagName.toLowerCase() === "tbody") {
            activeRow.remove();
            preview.dispatchEvent(new Event("input"));
          }
        }]].forEach(function (pair) {
          var tb = document.createElement("button");
          tb.type = "button";
          tb.className = "edu-tool-btn wide";
          tb.textContent = pair[0];
          tb.onclick = pair[1];
          tableTools.appendChild(tb);
        });

        var hintEl = document.createElement("span");
        hintEl.className = "edu-edit-hint";
        hintEl.textContent = "Cmd/Ctrl+S · Type /";
        toolbar.appendChild(toolsRow);
        toolbar.appendChild(tableTools);
        toolbar.appendChild(hintEl);

        var slashMenu = document.createElement("div");
        slashMenu.className = "edu-edit-slash-menu";
        [
          ["SQL Recipe", "## + sql", function () { insertNewSectionBlock(); }],
          ["Table", "| col |", function () { document.execCommand("insertHTML", false, "<table><thead><tr><th>Column</th><th>Rule</th></tr></thead><tbody><tr><td>term_code</td><td>Description</td></tr></tbody></table><p></p>"); }],
          ["Code Block", "```sql", function () { document.execCommand("insertHTML", false, buildCodeBlockHtml("sql", "SELECT 1;") + "<p></p>"); }],
          ["Callout", "!!! info", function () { document.execCommand("insertHTML", false, buildCalloutHtml('info "Note"', "<p>Guidance</p>") + "<p></p>"); }],
          ["Collapsible Detail", "??? note", function () { document.execCommand("insertHTML", false, buildDetailsHtml('note "Details"', false, "<p>Details</p>") + "<p></p>"); }],
          ["Mermaid Diagram", "```mermaid", function () { document.execCommand("insertHTML", false, buildCodeBlockHtml("mermaid", "flowchart LR\n  A --> B") + "<p></p>"); }],
          ["Checklist", "- [ ]", function () { document.execCommand("insertHTML", false, '<ul class="edu-task-list"><li data-task="1"><input type="checkbox" /> Task</li></ul><p></p>'); }],
          ["Math Block", "$$ ... $$", function () { document.execCommand("insertHTML", false, '<div class="edu-edit-math-block" data-math-block="1">x = y</div><p></p>'); }]
        ].forEach(function (item) {
          var sb = document.createElement("button");
          sb.type = "button";
          sb.className = "edu-slash-item";
          sb.innerHTML = "<span>" + item[0] + '</span><span class="edu-slash-code">' + item[1] + "</span>";
          sb.onclick = function () {
            slashMenu.classList.remove("open");
            var sel = window.getSelection();
            if (sel && sel.anchorNode && sel.anchorNode.nodeType === 3 && /^\s*\/\s*$/.test(sel.anchorNode.nodeValue || "")) {
              sel.anchorNode.nodeValue = "";
            }
            item[2]();
            preview.dispatchEvent(new Event("input"));
          };
          slashMenu.appendChild(sb);
        });
        mainPane.appendChild(slashMenu);

        preview.addEventListener("keyup", function () {
          if (currentMode === "markdown") return;
          var sel = window.getSelection();
          var txt = sel && sel.anchorNode && sel.anchorNode.nodeType === 3 ? (sel.anchorNode.nodeValue || "").trim() : "";
          if (txt === "/") {
            var rect = sel.getRangeAt(0).getBoundingClientRect();
            var paneRect = mainPane.getBoundingClientRect();
            slashMenu.style.top = Math.max(46, rect.bottom - paneRect.top + 6) + "px";
            slashMenu.style.left = Math.max(24, rect.left - paneRect.left) + "px";
            slashMenu.classList.add("open");
          } else {
            slashMenu.classList.remove("open");
          }
        });

        function updateActiveTools() {
          if (currentMode === "markdown") {
            tableTools.classList.remove("open");
            return;
          }
          try {
            if (toolBtnMap.bold) toolBtnMap.bold.classList.toggle("active", document.queryCommandState("bold"));
            if (toolBtnMap.italic) toolBtnMap.italic.classList.toggle("active", document.queryCommandState("italic"));
            if (toolBtnMap.list) toolBtnMap.list.classList.toggle("active", document.queryCommandState("insertUnorderedList"));
            if (toolBtnMap.ol) toolBtnMap.ol.classList.toggle("active", document.queryCommandState("insertOrderedList"));
            var blk = String(document.queryCommandValue("formatBlock") || "").toLowerCase();
            if (toolBtnMap.h2) toolBtnMap.h2.classList.toggle("active", blk === "h2");
            if (toolBtnMap.h3) toolBtnMap.h3.classList.toggle("active", blk === "h3");
            var sel = window.getSelection();
            var anchorEl = sel && sel.anchorNode ? (sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement) : null;
            activeTable = anchorEl && preview.contains(anchorEl) ? anchorEl.closest("table") : null;
            activeRow = anchorEl && preview.contains(anchorEl) ? anchorEl.closest("tr") : null;
            tableTools.classList.toggle("open", Boolean(activeTable));
          } catch (_e) {}
        }
        document.addEventListener("selectionchange", updateActiveTools);

        body.appendChild(ta);
        body.appendChild(preview);

        function doSave() {
          if (!isDirty) return;
          saveBtn.disabled = true;
          saveBtn.textContent = "Publishing...";
          fetch("/cookbook-api/save", {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ path: mdPath, content: prefix + ta.value })
          })
            .then(function (resp) {
              if (!resp.ok) return resp.text().then(function (t) { throw new Error(t || resp.statusText); });
              return resp.json();
            })
            .then(function () {
              isDirty = false;
              saveBtn.textContent = "Published ✓";
              setTimeout(function () {
                cleanupModal();
                window.location.reload();
              }, 200);
            })
            .catch(function (err) {
              alert("Publish error: " + err.message);
              saveBtn.disabled = false;
              saveBtn.textContent = isDirty ? "Publish ●" : "Publish";
            });
        }
        saveBtn.onclick = doSave;

        function onModalKeydown(ev) {
          var mod = ev.metaKey || ev.ctrlKey;
          var k = ev.key.toLowerCase();
          if (mod && k === "s") {
            ev.preventDefault();
            doSave();
          } else if (mod && k === "b" && toolBtnMap.bold) {
            ev.preventDefault();
            toolBtnMap.bold.click();
          } else if (mod && k === "i" && toolBtnMap.italic) {
            ev.preventDefault();
            toolBtnMap.italic.click();
          } else if (mod && k === "e" && toolBtnMap.code) {
            ev.preventDefault();
            toolBtnMap.code.click();
          } else if (mod && k === "k" && toolBtnMap.link) {
            ev.preventDefault();
            toolBtnMap.link.click();
          } else if (ev.key === "Tab") {
            var sel = window.getSelection();
            var selEl = sel && sel.anchorNode ? (sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement) : null;
            var inPre = currentMode !== "markdown" && Boolean(selEl && preview.contains(selEl) && selEl.closest && selEl.closest("pre"));
            if (document.activeElement === ta) {
              ev.preventDefault();
              wrapOrInsert(ta, "  ", "", "");
            } else if (inPre) {
              ev.preventDefault();
              document.execCommand("insertText", false, "  ");
              preview.dispatchEvent(new Event("input"));
            }
          } else if (ev.key === "Escape") {
            if (slashMenu.classList.contains("open")) {
              ev.preventDefault();
              slashMenu.classList.remove("open");
            } else if (inlineForm.classList.contains("open")) {
              ev.preventDefault();
              inlineForm.className = "edu-edit-inline-form";
            } else {
              ev.preventDefault();
              tryClose();
            }
          }
        }
        document.addEventListener("keydown", onModalKeydown);

        mainPane.appendChild(inlineForm);
        mainPane.appendChild(toolbar);
        mainPane.appendChild(body);
        sheetBody.appendChild(rail);
        sheetBody.appendChild(mainPane);
        modal.appendChild(header);
        modal.appendChild(sheetBody);
        backdrop.appendChild(modal);
        document.body.appendChild(backdrop);
        if (openWithNewSection) {
          insertNewSectionBlock();
        } else {
          preview.focus();
        }
      })
      .catch(function (err) {
        alert(err.message);
      });
  }

  function mountInlineCircleCreator(container, placeholder, maxLen, onSubmit) {
    if (!container || container.querySelector(".edu-circle-icon")) return;
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "edu-circle-icon";
    btn.innerHTML = PLUS_SVG;
    btn.title = placeholder;
    btn.setAttribute("aria-label", placeholder);
    btn.onclick = function () {
      var wrap = document.createElement("span");
      wrap.className = "edu-inline-create";
      var inp = document.createElement("input");
      inp.type = "text";
      inp.className = "edu-inline-create-input";
      inp.placeholder = placeholder;
      if (maxLen) inp.maxLength = maxLen;
      var cancelled = false;
      function restore() {
        if (wrap.parentNode) wrap.replaceWith(btn);
      }
      inp.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape") {
          cancelled = true;
          restore();
        } else if (ev.key === "Enter") {
          ev.preventDefault();
          var v = inp.value.trim();
          if (!v) { restore(); return; }
          inp.disabled = true;
          onSubmit(v, function (errMsg) {
            inp.disabled = false;
            if (errMsg) { alert(errMsg); inp.focus(); }
            else restore();
          });
        }
      });
      inp.addEventListener("blur", function () {
        if (!cancelled && !inp.disabled && !inp.value.trim()) restore();
      });
      wrap.appendChild(inp);
      btn.replaceWith(wrap);
      inp.focus();
    };
    container.appendChild(btn);
  }

  function injectTopTabPlus() {
    var list = document.querySelector(".md-tabs__list");
    if (!list || !canEdit) return;
    var existing = list.querySelector(".edu-top-plus-slot");
    if (existing) existing.remove();
    list.querySelectorAll(".edu-tab-del").forEach(function (el) { el.remove(); });
    var cTabs = customTabSlugSet();
    Array.prototype.slice.call(list.querySelectorAll(".md-tabs__item")).forEach(function (item) {
      var a = item.querySelector("a.md-tabs__link");
      if (!a) return;
      var href = a.getAttribute("href") || "";
      var seg = href.replace(/^https?:\/\/[^/]+/, "").replace(/^\/cookbook\/?/, "").replace(/\/.*$/, "");
      if (seg && cTabs.has(seg)) {
        item.classList.add("edu-custom-tab-item");
        var delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "edu-tab-del";
        delBtn.innerHTML = DELETE_SVG;
        delBtn.title = "Delete tab";
        delBtn.setAttribute("aria-label", "Delete tab " + (a.textContent || seg).trim());
        delBtn.onclick = function (ev) {
          ev.preventDefault();
          ev.stopPropagation();
          deleteCustomTab(seg, (a.textContent || "").trim());
        };
        item.appendChild(delBtn);
      }
    });
    if (tabSummary && tabSummary.tab_count >= tabSummary.max_tabs) return;
    var li = document.createElement("li");
    li.className = "md-tabs__item edu-top-plus-slot";
    mountInlineCircleCreator(li, "New tab name...", (tabSummary && tabSummary.max_tab_title_len) || 22, function (title, done) {
      fetch("/cookbook-api/create-tab", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: title })
      })
        .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "Failed"); return j; }); })
        .then(function (res) { window.location.href = res.url || ("/cookbook/" + res.slug + "/"); })
        .catch(function (err) { done(err.message); });
    });
    list.insertBefore(li, list.firstChild);
  }

  function injectRailPagePlus() {
    var nav = document.querySelector(".md-sidebar--primary .md-nav--primary");
    if (!nav || !canEdit) return;
    var oldTop = nav.querySelector(".edu-rail-top");
    if (oldTop) oldTop.remove();
    nav.querySelectorAll(".edu-rail-del").forEach(function (el) { el.remove(); });
    var cPages = customPagePathSet();
    Array.prototype.slice.call(nav.querySelectorAll("a.md-nav__link")).forEach(function (a) {
      var href = a.getAttribute("href") || "";
      var rel = "";
      try {
        rel = new URL(href, window.location.href).pathname.replace(/^\/cookbook\/?/, "").replace(/\/$/, "");
      } catch (_e) {
        rel = "";
      }
      if (!rel) return;
      var cand = rel.endsWith(".html") ? rel.slice(0, -5) + ".md" : rel + ".md";
      if (!cPages.has(cand)) return;
      var parentItem = a.closest(".md-nav__item");
      if (!parentItem) return;
      var row = a.parentElement;
      if (!row || !row.classList.contains("edu-rail-item-row")) {
        row = document.createElement("div");
        row.className = "edu-rail-item-row";
        a.parentNode.insertBefore(row, a);
        row.appendChild(a);
      }
      var delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "edu-rail-del";
      delBtn.innerHTML = DELETE_SVG;
      delBtn.title = "Delete page";
      delBtn.setAttribute("aria-label", "Delete page " + (a.textContent || cand).trim());
      delBtn.onclick = function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        deleteCustomPage(cand, (a.textContent || "").trim());
      };
      row.appendChild(delBtn);
    });
    var mdPath = resolveCurrentMarkdownPath();
    if (!mdPath || mdPath === "index.md") return;
    var top = document.createElement("div");
    top.className = "edu-rail-top";
    mountInlineCircleCreator(top, "Page title...", 60, function (title, done) {
      fetch("/cookbook-api/create", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ section: resolveActiveSectionSlug(), title: title })
      })
        .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "Failed"); return j; }); })
        .then(function (res) { window.location.href = "/cookbook/" + res.path.replace(/\.md$/, "/"); })
        .catch(function (err) { done(err.message); });
    });
    nav.insertBefore(top, nav.firstChild);
  }

  function upgradePageCardsAndHeader(mdPath) {
    var article = document.querySelector(".md-content__inner.md-typeset");
    if (!article) return;
    var h1 = article.querySelector("h1");
    if (h1 && !article.querySelector(".edu-page-head-row")) {
      var headRow = document.createElement("div");
      headRow.className = "edu-page-head-row";
      var leftBox = document.createElement("div");
      h1.parentNode.insertBefore(headRow, h1);
      leftBox.appendChild(h1);
      headRow.appendChild(leftBox);
      if (canEdit && mdPath) {
        var acts = document.createElement("div");
        acts.className = "edu-page-actions";
        var edBtn = document.createElement("button");
        edBtn.type = "button";
        edBtn.className = "edu-btn";
        edBtn.textContent = "Edit Page";
        edBtn.onclick = function () { openEditor(mdPath, false); };
        var addBtn = document.createElement("button");
        addBtn.type = "button";
        addBtn.className = "edu-btn edu-btn-primary";
        addBtn.textContent = "+ Add Recipe";
        addBtn.onclick = function () { openEditor(mdPath, true); };
        acts.appendChild(edBtn);
        acts.appendChild(addBtn);
        var cPages = customPagePathSet();
        var cTabs = customTabSlugSet();
        var tabSlug = mdPath.endsWith("/index.md") ? mdPath.slice(0, -"/index.md".length) : "";
        if (cPages.has(mdPath)) {
          var delPageBtn = document.createElement("button");
          delPageBtn.type = "button";
          delPageBtn.className = "edu-btn edu-btn-danger";
          delPageBtn.textContent = "Delete Page";
          delPageBtn.onclick = function () { deleteCustomPage(mdPath, (h1.textContent || "").trim()); };
          acts.appendChild(delPageBtn);
        } else if (tabSlug && cTabs.has(tabSlug)) {
          var delTabBtn = document.createElement("button");
          delTabBtn.type = "button";
          delTabBtn.className = "edu-btn edu-btn-danger";
          delTabBtn.textContent = "Delete Tab";
          delTabBtn.onclick = function () { deleteCustomTab(tabSlug, (h1.textContent || "").trim()); };
          acts.appendChild(delTabBtn);
        }
        headRow.appendChild(acts);
      }
    }

    if (!mdPath || mdPath === "index.md" || article.querySelector(".edu-cards-stage")) return;
    Array.prototype.slice.call(article.querySelectorAll(".tabbed-set")).forEach(function (tset) {
      var labels = Array.prototype.slice.call(tset.querySelectorAll(":scope > .tabbed-labels > label"));
      var blocks = Array.prototype.slice.call(tset.querySelectorAll(":scope > .tabbed-content > .tabbed-block"));
      if (labels.length >= 2 && labels.length === blocks.length) {
        var frag = document.createDocumentFragment();
        labels.forEach(function (lbl, i) {
          var nh2 = document.createElement("h2");
          nh2.textContent = (lbl.textContent || "").trim();
          frag.appendChild(nh2);
          while (blocks[i].firstChild) frag.appendChild(blocks[i].firstChild);
        });
        tset.replaceWith(frag);
      }
    });
    var h2s = Array.prototype.slice.call(article.children).filter(function (el) { return el.tagName === "H2"; });
    if (h2s.length < 2) return;
    if (h2s.length >= 3 && (h2s[0].textContent || "").trim().toLowerCase().indexOf("recipes") !== -1) {
      var nextEl = h2s[0].nextElementSibling;
      if (nextEl && nextEl.tagName === "H2") {
        h2s[0].remove();
        h2s.shift();
      }
    }

    document.body.classList.add("edu-page-enhanced");
    var filterBar = document.createElement("div");
    filterBar.className = "edu-filter-bar";
    var searchInp = document.createElement("input");
    searchInp.type = "search";
    searchInp.className = "edu-field";
    searchInp.style.width = "260px";
    searchInp.placeholder = mdPath.indexOf("cookbook/") === 0 ? "Search recipes on this page..." : "Search sections on this page...";
    var chipsWrap = document.createElement("div");
    chipsWrap.className = "edu-filter-chips";
    filterBar.appendChild(searchInp);
    filterBar.appendChild(chipsWrap);

    var stage = document.createElement("div");
    stage.className = "edu-cards-stage";
    var scroller = document.createElement("div");
    scroller.className = "edu-cards-scroll";
    var scrollBtn = document.createElement("button");
    scrollBtn.type = "button";
    scrollBtn.className = "eduoss-scroll-btn";
    scrollBtn.title = "Scroll down";
    scrollBtn.innerHTML = SCROLL_SVG;
    scrollBtn.onclick = function () { scroller.scrollBy({ top: 220, behavior: "smooth" }); };
    stage.appendChild(scroller);
    stage.appendChild(scrollBtn);

    h2s[0].parentNode.insertBefore(filterBar, h2s[0]);
    h2s[0].parentNode.insertBefore(stage, h2s[0]);

    var cards = [];
    for (var idx = 0; idx < h2s.length; idx++) {
      var h2 = h2s[idx];
      var nextH2 = h2s[idx + 1] || null;
      var collected = [];
      var cur = h2.nextSibling;
      while (cur && cur !== nextH2) {
        var nxt = cur.nextSibling;
        collected.push(cur);
        cur = nxt;
      }
      var card = document.createElement("div");
      card.className = "edu-rcard" + (idx > 0 ? " is-collapsed" : "");
      var top = document.createElement("div");
      top.className = "edu-rcard-top";
      var info = document.createElement("div");
      var cTitle = document.createElement("div");
      cTitle.className = "edu-rcard-title";
      cTitle.textContent = (h2.textContent || "").replace(/¶$/, "").trim();
      var firstP = collected.find(function (n) { return n.nodeType === 1 && n.tagName === "P"; });
      var cSum = document.createElement("div");
      cSum.className = "edu-rcard-summary";
      cSum.textContent = firstP ? (firstP.textContent || "").trim().slice(0, 180) : "";
      info.appendChild(cTitle);
      if (cSum.textContent) info.appendChild(cSum);

      var cardBody = document.createElement("div");
      cardBody.className = "edu-rcard-body";
      collected.forEach(function (n) { cardBody.appendChild(n); });
      h2.remove();

      var codeEl = cardBody.querySelector("pre code");
      var sqlText = codeEl ? (codeEl.textContent || "").trim() : "";
      var hasSql = Boolean(sqlText) && (mdPath.indexOf("cookbook/") === 0 || /\bSELECT\b/i.test(sqlText));
      var tblMatch = sqlText.match(/\b(?:FROM|JOIN)\s+([a-z0-9_]+\.[a-z0-9_]+)/i);
      var rawText = (cTitle.textContent + " " + cardBody.textContent);
      var layerKey = /\bL4_Restricted\b/i.test(rawText) ? "L4_Restricted" : (/\bL3_Confidential\b/i.test(rawText) ? "L3_Confidential" : (/\bL2_Internal\b/i.test(rawText) ? "L2_Internal" : (hasSql ? "L1_Public" : "")));
      if (layerKey || tblMatch) {
        var metaLine = document.createElement("div");
        metaLine.className = "edu-rcard-meta";
        if (layerKey) {
          var lPill = document.createElement("span");
          lPill.className = "edu-meta-pill " + layerKey.slice(0, 2).toLowerCase();
          lPill.textContent = layerKey;
          metaLine.appendChild(lPill);
        }
        if (tblMatch) {
          var tSpan = document.createElement("span");
          tSpan.textContent = tblMatch[1];
          metaLine.appendChild(tSpan);
        }
        if (hasSql && /snapshot_type\s*=\s*'census'/i.test(sqlText)) {
          var sSpan = document.createElement("span");
          sSpan.textContent = "· Snapshot: census";
          metaLine.appendChild(sSpan);
        }
        info.appendChild(metaLine);
      }

      var cardActs = document.createElement("div");
      cardActs.className = "edu-rcard-actions";
      if (hasSql) {
        var copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.className = "edu-btn";
        copyBtn.textContent = "Copy SQL";
        copyBtn.onclick = (function (txt, btn) {
          return function () {
            if (navigator.clipboard) navigator.clipboard.writeText(txt);
            btn.textContent = "Copied ✓";
            setTimeout(function () { btn.textContent = "Copy SQL"; }, 1200);
          };
        })(sqlText, copyBtn);
        cardActs.appendChild(copyBtn);
      }
      var togBtn = document.createElement("button");
      togBtn.type = "button";
      togBtn.className = "edu-btn edu-btn-quiet";
      togBtn.textContent = idx === 0 ? "Collapse" : "Expand";
      togBtn.onclick = (function (c, b) {
        return function () {
          var collapsed = c.classList.toggle("is-collapsed");
          b.textContent = collapsed ? "Expand" : "Collapse";
          syncFade();
        };
      })(card, togBtn);
      cardActs.appendChild(togBtn);

      top.appendChild(info);
      top.appendChild(cardActs);
      card.appendChild(top);
      card.appendChild(cardBody);
      scroller.appendChild(card);
      cards.push({ el: card, title: cTitle.textContent, text: (cTitle.textContent + " " + cardBody.textContent).toLowerCase(), btn: togBtn });
    }

    var allChip = document.createElement("button");
    allChip.type = "button";
    allChip.className = "edu-chip active";
    allChip.textContent = "All (" + cards.length + ")";
    chipsWrap.appendChild(allChip);

    var sep = document.createElement("span");
    sep.className = "edu-bar-sep";
    chipsWrap.appendChild(sep);

    var expAllBtn = document.createElement("button");
    expAllBtn.type = "button";
    expAllBtn.className = "edu-chip";
    expAllBtn.textContent = "Expand All";
    var allExpanded = false;
    expAllBtn.onclick = function () {
      allExpanded = !allExpanded;
      expAllBtn.textContent = allExpanded ? "Collapse All" : "Expand All";
      cards.forEach(function (c) {
        c.el.classList.toggle("is-collapsed", !allExpanded);
        c.btn.textContent = allExpanded ? "Collapse" : "Expand";
      });
      syncFade();
    };
    chipsWrap.appendChild(expAllBtn);

    function syncFade() {
      var topY = stage.getBoundingClientRect().top;
      if (topY > 0 && window.innerHeight > topY + 220) {
        scroller.style.maxHeight = Math.floor(window.innerHeight - topY - 18) + "px";
      }
      var hasOverflow = scroller.scrollHeight > scroller.clientHeight + 6;
      var atTop = scroller.scrollTop > 6;
      var atBot = hasOverflow && (scroller.scrollTop + scroller.clientHeight < scroller.scrollHeight - 6);
      stage.setAttribute("data-scroll-top", atTop ? "1" : "0");
      stage.setAttribute("data-scroll-bottom", atBot ? "1" : "0");
    }
    scroller.addEventListener("scroll", syncFade, { passive: true });
    window.addEventListener("resize", syncFade, { passive: true });
    setTimeout(syncFade, 60);

    searchInp.addEventListener("input", function () {
      var q = searchInp.value.trim().toLowerCase();
      cards.forEach(function (c) {
        var match = !q || c.text.indexOf(q) !== -1;
        c.el.style.display = match ? "" : "none";
        if (q && match) {
          c.el.classList.remove("is-collapsed");
          c.btn.textContent = "Collapse";
        }
      });
      syncFade();
    });
  }

  function resolvePortalUrl() {
    var host = window.location.hostname || "";
    if (host.indexOf("cookbook.") === 0) {
      return window.location.protocol + "//" + host.slice("cookbook.".length) + "/";
    }
    return "/";
  }

  function injectPortalLink() {
    var hdr = document.querySelector(".md-header__inner");
    if (!hdr || hdr.querySelector(".edu-portal-link")) return;
    var link = document.createElement("a");
    link.className = "edu-btn edu-portal-link";
    link.href = resolvePortalUrl();
    link.innerHTML = '<span>Portal</span>' + UP_SVG;
    link.title = "Up to edu-oss Platform Portal";
    var search = hdr.querySelector(".md-search");
    if (search && search.nextSibling) {
      hdr.insertBefore(link, search.nextSibling);
    } else {
      hdr.appendChild(link);
    }
  }

  function wireEditButtons() {
    var mdPath = resolveCurrentMarkdownPath();
    var editLinks = document.querySelectorAll('a.md-content__button[title*="Edit"]');
    editLinks.forEach(function (el) {
      el.style.display = "none";
      if (!canEdit || !mdPath || el.dataset.eduWired) return;
      el.dataset.eduWired = "1";
      el.addEventListener("click", function (ev) {
        ev.preventDefault();
        openEditor(mdPath, false);
      });
    });
    injectPortalLink();
    injectTopTabPlus();
    injectRailPagePlus();
    upgradePageCardsAndHeader(mdPath);
  }

  function refreshSession() {
    fetch("/cookbook-api/session", { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : { can_edit: false }; })
      .then(function (s) {
        canEdit = Boolean(s && s.can_edit);
        if (s && typeof s.tab_count === "number") tabSummary = s;
        wireEditButtons();
      })
      .catch(function () {
        canEdit = false;
        wireEditButtons();
      });
  }

  if (typeof document$ !== "undefined" && document$.subscribe) {
    document$.subscribe(refreshSession);
  } else {
    document.addEventListener("DOMContentLoaded", refreshSession);
  }
})();
"""
        .replace("__EDITABLE_PAGES__", extra_editable_json)
        .replace("__TAB_SUMMARY__", tab_summary_json)
    )
    (DOCS_DIR / "javascripts" / "cookbook-editor.js").write_text(editor_js_text, encoding="utf-8")

    custom_nav_lines: dict[str, list[str]] = {sec: [] for sec in ALLOWED_CUSTOM_SECTIONS}
    for cp in custom_pages:
        if cp["section"] in custom_nav_lines:
            custom_nav_lines[cp["section"]].append(f'    {{ "{cp["title"]}" = "{cp["path"]}" }},')
    nav_cookbook_extra = "\n".join(custom_nav_lines["cookbook"])
    nav_gov_extra = "\n".join(custom_nav_lines["governance"])
    nav_run_extra = "\n".join(custom_nav_lines["runbooks"])
    nav_guide_extra = "\n".join(custom_nav_lines["guides"])

    custom_tab_nav_blocks: list[str] = []
    for ct in custom_tabs:
        ct_pages = [f'    {{ "{ct["title"]}" = "{ct["path"]}" }},']
        for cp in custom_pages:
            if cp["section"] == ct["slug"]:
                ct_pages.append(f'    {{ "{cp["title"]}" = "{cp["path"]}" }},')
        custom_tab_nav_blocks.append(f'  {{ "{ct["title"]}" = [\n' + "\n".join(ct_pages) + "\n  ] },")
    nav_custom_tabs = "\n".join(custom_tab_nav_blocks)

    zensical_toml = f"""[project]
site_name = "EduOSS Cookbook"
site_url = "{COOKBOOK_URL}/"
site_description = "Higher-Education Institutional Research, Governance, SQL Cookbook, and Analytics Knowledge Base"
repo_url = "https://github.com/division-labs/edu-oss"
repo_name = "division-labs/edu-oss"
edit_uri = "edit/main/docs/cookbook/"
docs_dir = "docs"
site_dir = "site_stage"
extra_css = ["stylesheets/extra.css"]
extra_javascript = ["javascripts/cookbook-editor.js"]

nav = [
  {{ "Home" = "index.md" }},
  {{ "SQL Cookbook" = [
    {{ "Overview & Term Codes" = "cookbook/index.md" }},
    {{ "Enrollment, SCH & Census" = "cookbook/enrollment-and-census-sql.md" }},
    {{ "Retention, Grad & DFW" = "cookbook/retention-and-grad-sql.md" }},
    {{ "DFW & Net Tuition SQL" = "cookbook/dfw-and-net-tuition-sql.md" }},
    {{ "Superset BI & RLS" = "cookbook/superset-bi-and-rls.md" }},
    {{ "Planning Calendar SQL" = "cookbook/institutional-planning-calendar-sql.md" }},
    {{ "Refresh Calendar SQL" = "cookbook/data-refresh-calendar-sql.md" }},
{nav_cookbook_extra}
  ] }},
  {{ "Governance" = [
    {{ "Business Glossary" = "governance/business-glossary-and-metrics.md" }},
    {{ "Medallion Data Catalog" = "architecture/medallion-data-catalog.md" }},
    {{ "Sensitivity & FERPA" = "governance/data-classification-and-ferpa.md" }},
    {{ "Column Classification QA" = "governance/column-classification-qa.md" }},
    {{ "Survey IRB & Cooldown" = "governance/survey-governance-and-cooldown.md" }},
    {{ "Stewards & RACI" = "governance/steward-directory-and-raci.md" }},
{nav_gov_extra}
  ] }},
  {{ "Operations" = [
    {{ "Dual-Server Lakehouse" = "architecture/dual-server-lakehouse.md" }},
    {{ "Snapshots & Restatements" = "architecture/snapshot-and-restatement.md" }},
    {{ "Overnight ELT & Drift" = "architecture/dagster-orchestration-and-drift.md" }},
    {{ "SOP-01: IPEDS Filing" = "runbooks/sop-01-ipeds-fall-enrollment.md" }},
    {{ "SOP-02: SLDS & NSC" = "runbooks/sop-02-state-slds-and-nsc-exchange.md" }},
    {{ "Quarantine & Drift Triage" = "runbooks/incident-quarantine-and-drift-triage.md" }},
    {{ "SEM Forecast & HLC" = "runbooks/sem-forecast-and-accreditation.md" }},
{nav_run_extra}
  ] }},
  {{ "Guides & Strategy" = [
    {{ "Campus Data Literacy" = "guides/campus-data-literacy.md" }},
    {{ "EduAI Self-Service" = "guides/eduai-self-service-and-verification.md" }},
    {{ "FAQ: Census vs. Banner" = "guides/faq-census-vs-live-data.md" }},
    {{ "Request Intake & SLAs" = "guides/policy-data-request-prioritization.md" }},
    {{ "Engineer Onboarding" = "onboarding/new-analytics-engineer.md" }},
    {{ "Modernization & 5-Yr TCO" = "strategy/modernization-and-tco.md" }},
    {{ "HECVAT 4 & RFP Rubric" = "strategy/hecvat-4-rfp-rubric.md" }},
    {{ "Master Reporting Calendar" = "strategy/master-reporting-calendar.md" }},
{nav_guide_extra}
  ] }},
{nav_custom_tabs}
]

[project.theme]
language = "en"
features = [
  "content.action.edit",
  "content.action.view",
  "content.code.copy",
  "content.tabs.link",
  "content.tooltips",
  "navigation.instant",
  "navigation.instant.prefetch",
  "navigation.path",
  "navigation.sections",
  "navigation.tabs",
  "navigation.tabs.sticky",
  "navigation.top",
  "navigation.tracking",
  "search.highlight",
]

[project.theme.icon]
logo = "lucide/book-open"

[[project.theme.palette]]
scheme = "default"
primary = "custom"
accent = "custom"
toggle.icon = "lucide/moon"
toggle.name = "Switch to dark mode"

[[project.theme.palette]]
scheme = "slate"
toggle.icon = "lucide/sun"
toggle.name = "Switch to light mode"

[project.markdown_extensions]
admonition = {{}}
attr_list = {{}}
md_in_html = {{}}
toc.permalink = true
pymdownx.arithmatex.generic = true
pymdownx.details = {{}}
pymdownx.emoji.emoji_generator = "zensical.extensions.emoji.to_svg"
pymdownx.emoji.emoji_index = "zensical.extensions.emoji.twemoji"
pymdownx.inlinehilite = {{}}
pymdownx.magiclink = {{}}
pymdownx.superfences.custom_fences = [
  {{ name = "mermaid", class = "mermaid", format = "pymdownx.superfences.fence_code_format" }},
]
pymdownx.tabbed.alternate_style = true
pymdownx.tasklist.custom_checkbox = true
"""
    (COOKBOOK_DIR / "zensical.toml").write_text(zensical_toml, encoding="utf-8")
    return len(pages)


def main() -> None:
    count = _write_pages()
    zensical_bin = Path(sys.executable).with_name("zensical")
    if not zensical_bin.exists():
        zensical_bin = Path(shutil.which("zensical") or "zensical")
    stage_dir = COOKBOOK_DIR / "site_stage"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    subprocess.run([str(zensical_bin), "build"], cwd=COOKBOOK_DIR, check=True)
    SITE_DIR.mkdir(parents=True, exist_ok=True)
    for child in list(SITE_DIR.iterdir()):
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    for item in stage_dir.iterdir():
        dst = SITE_DIR / item.name
        if item.is_dir():
            shutil.copytree(item, dst)
        else:
            shutil.copy2(item, dst)
    shutil.rmtree(stage_dir, ignore_errors=True)
    print(f"Built Zensical Data Cookbook ({count} pages) -> {SITE_DIR}")


if __name__ == "__main__":
    main()
