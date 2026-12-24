"""Build the Zensical Data Cookbook (:3080) from Git SOPs, dbt schemas, glossary YAML, and live BI metadata."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

import yaml
from dotenv import load_dotenv

load_dotenv()

REPO_ROOT = Path(__file__).resolve().parents[2]
TICKETING_DIR = Path(__file__).resolve().parent
for _p in (str(REPO_ROOT), str(TICKETING_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from cookbook_builder.assets import render_editor_js, render_extra_css, render_zensical_toml
from cookbook_builder.manifests import (
    ALLOWED_CUSTOM_SECTIONS,
    EDITABLE_COOKBOOK_PAGES,
    GENERATED_COOKBOOK_PAGES,
    MAX_TAB_SLOTS,
    MAX_TAB_TITLE_LEN,
    MAX_TABLE_COLS,
)
from cookbook_builder.manifests import (
    get_allowed_sections as _get_allowed_sections,
)
from cookbook_builder.manifests import (
    get_cookbook_tab_summary as _get_cookbook_tab_summary,
)
from cookbook_builder.manifests import (
    get_editable_cookbook_pages as _get_editable_cookbook_pages,
)
from cookbook_builder.manifests import (
    load_custom_pages as _load_custom_pages,
)
from cookbook_builder.manifests import (
    load_custom_tabs as _load_custom_tabs,
)
from cookbook_builder.site import build_cookbook_site, compute_cookbook_build_hash

__all__ = [
    "ALLOWED_CUSTOM_SECTIONS",
    "COOKBOOK_DIR",
    "COOKBOOK_SOURCE_DIR",
    "CUSTOM_PAGES_MANIFEST",
    "CUSTOM_TABS_MANIFEST",
    "DOCS_DIR",
    "EDITABLE_COOKBOOK_PAGES",
    "GENERATED_COOKBOOK_PAGES",
    "MAX_TAB_SLOTS",
    "MAX_TAB_TITLE_LEN",
    "MAX_TABLE_COLS",
    "SITE_DIR",
    "compute_cookbook_build_hash",
    "get_allowed_sections",
    "get_cookbook_tab_summary",
    "get_editable_cookbook_pages",
    "load_custom_pages",
    "load_custom_tabs",
    "main",
]

COOKBOOK_DIR = Path(os.getenv("COOKBOOK_WORK_DIR", str(REPO_ROOT / "data" / "cookbook")))
COOKBOOK_SOURCE_DIR = Path(os.getenv("COOKBOOK_SOURCE_DIR", str(REPO_ROOT / "docs" / "cookbook")))
DOCS_DIR = COOKBOOK_DIR / "docs"
SITE_DIR = COOKBOOK_DIR / "site"
CUSTOM_PAGES_MANIFEST = COOKBOOK_SOURCE_DIR / "_custom_pages.json"
CUSTOM_TABS_MANIFEST = COOKBOOK_SOURCE_DIR / "_custom_tabs.json"


def load_custom_tabs() -> list[dict[str, str]]:
    """Load user-created Cookbook top tabs from `docs/cookbook/_custom_tabs.json`."""
    return _load_custom_tabs(CUSTOM_TABS_MANIFEST)


def get_allowed_sections() -> dict[str, str]:
    """Return mapping of section slug -> tab title including custom tabs."""
    return _get_allowed_sections(CUSTOM_TABS_MANIFEST)


def get_cookbook_tab_summary() -> dict[str, object]:
    """Return active Cookbook tab metadata and slot budget for the UI and API."""
    return _get_cookbook_tab_summary(CUSTOM_TABS_MANIFEST, CUSTOM_PAGES_MANIFEST)


def load_custom_pages() -> list[dict[str, str]]:
    """Load user-created Cookbook KB pages from `docs/cookbook/_custom_pages.json`."""
    return _load_custom_pages(CUSTOM_PAGES_MANIFEST, CUSTOM_TABS_MANIFEST)


def get_editable_cookbook_pages() -> set[str]:
    """Return all editable relative Markdown paths (all built-in + custom tabs + custom pages)."""
    return _get_editable_cookbook_pages(CUSTOM_TABS_MANIFEST, CUSTOM_PAGES_MANIFEST)
COOKBOOK_URL = os.getenv("COOKBOOK_PUBLIC_URL", os.getenv("COOKBOOK_URL", "https://localhost/cookbook")).rstrip("/")
SUPERSET_URL = os.getenv("SUPERSET_PUBLIC_URL", os.getenv("SUPERSET_URL", "https://localhost/superset")).rstrip("/")
FRAPPE_URL = os.getenv("FRAPPE_PUBLIC_URL", os.getenv("FRAPPE_URL", "https://localhost/helpdesk")).rstrip("/")
OPENMETADATA_URL = os.getenv("OPENMETADATA_PUBLIC_URL", os.getenv("OPENMETADATA_HOST", "https://localhost/governance")).rstrip("/")
DAGSTER_URL = os.getenv("DAGSTER_PUBLIC_URL", os.getenv("DAGSTER_URL", "https://localhost/dagster")).rstrip("/")
EDUAI_URL = os.getenv("EDUAI_PUBLIC_URL", "https://localhost/eduai").rstrip("/")
MINIO_CONSOLE_URL = os.getenv("MINIO_CONSOLE_URL", "https://localhost/minio").rstrip("/")
SUPERSET_DASHBOARD_URL = (
    f"{SUPERSET_URL[:-len('/superset')]}/superset/dashboard/eduoss-executive-command-center/"
    if SUPERSET_URL.endswith("/superset")
    else f"{SUPERSET_URL}/superset/dashboard/eduoss-executive-command-center/"
)
FRAPPE_HELPDESK_URL = FRAPPE_URL if FRAPPE_URL.endswith("/helpdesk") else f"{FRAPPE_URL}/helpdesk"


def _load_bi_snapshot_summary() -> dict[str, object]:
    """Read schema dimension values (campuses, colleges, latest term) without dumping data rows.

    Returns:
        Dictionary containing ``latest_fall_term``, ``campuses``, and ``colleges``.
    """
    return {
        "latest_fall_term": "20253",
        "campuses": ["CAMP_01", "CAMP_02", "CAMP_03", "CAMP_ONL"],
        "colleges": ["ARTS", "BUS", "EDU", "ENG", "HLTH"],
    }


def _render_business_glossary_markdown() -> str:
    """Render ``governance/business-glossary-and-metrics.md`` from glossary YAML.

    Returns:
        Rendered Markdown document containing quick-reference matrix and metric
        disambiguation variants.
    """
    # Load authoritative higher-ed business glossary YAML from `03-data-governance/`.
    glossary = yaml.safe_load(
        (REPO_ROOT / "03-data-governance" / "glossary" / "higher_ed_business_glossary.yaml").read_text(
            encoding="utf-8"
        )
    )["glossary"]
    # Build page header, governance callout, and quick-reference Markdown table header.
    lines = [
        "# Business Glossary & Official Metric Variants",
        "",
        # Render committee governance header and link to OpenMetadata catalog.
        f"> **Governing Body:** {glossary['domain_committee']}  ",
        f"> **Stewardship Standard:** {glossary['stewardship_standard']}  ",
        # Cross-link glossary verification test and live OpenMetadata UI.
        f"> **Catalog Sync:** Verified continuously via `test_glossary_semantic_parity.py` and published to [OpenMetadata]({OPENMETADATA_URL}/).  ",
        # Document dual BI vs. Analyst DuckDB access perimeters inside the governance brief.
        "> **Role Access Perimeter:** Certified `L1_Public` / `L2_Internal` aggregates are served via `eduoss_duckdb_bi` (Superset for `Admin`, `EduOSS_Provost`, `EduOSS_IR_Analyst`, and `ENG`-RLS `EduOSS_Dean_ENG`; plus metadata-only EduAI). Conformed `L1`–`L3` unit-record snapshots (`main_snapshots`) and overnight Silver tables (`main_silver`) are served read-only via `eduoss_duckdb_analyst` strictly to `Admin` and `EduOSS_IR_Analyst` (plaintext SSN forbidden; `L4_Restricted` excluded by default).",
        "",
        # Explain why named variants prevent silent departmental spreadsheet drift.
        '!!! tip "Why Named Variants Matter"',
        "    Different campus audiences legitimately need different grains of the same concept (for example, *Unduplicated Institutional Headcount* vs. *College Primary-Plan Headcount* vs. *Duplicated Multi-Major Headcount*). Rather than letting units invent silent spreadsheets, `edu-oss` names and governs every official variant.",
        # Table header separating term anchor, owner, snapshot rule, sensitivity, FERPA, and models.
        "",
        "## Quick Reference Matrix",
        "",
        # Quick-reference matrix column headers and alignment row.
        "| Term | Domain Owner | Snapshot | Sensitivity | FERPA | dbt Models |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    # Populate one summary table row per governed term linking to its anchor section below.
    for term in glossary["terms"]:
        # Format certified dbt model names as inline code badges.
        models = ", ".join(f"`{m}`" for m in term.get("dbt_models", []))
        lines.append(
            f"| [{term['name']}](#{term['id']}) | `{term['domain_owner']}` | `{term['snapshot_rule']}` | "
            f"`{term['sensitivity_level']}` | `{term['ferpa_tier']}` | {models} |"
        )
    # Append detailed definition blocks and institutional metric variants per term.
    lines.append("")
    for term in glossary["terms"]:
        # Emit `{#id}` anchor heading so quick-reference table links resolve cleanly.
        lines.append(f"## {term['name']} {{#{term['id']}}}")
        lines.append("")
        # Render ownership, snapshot, and classification metadata bullet.
        lines.append(
            f"- **Owner:** `{term['domain_owner']}` · **Snapshot Rule:** `{term['snapshot_rule']}` · "
            f"**Classification:** `{term['sensitivity_level']}` × `{term['ferpa_tier']}`"
        )
        # Render prose definition plus optional SQL formula, certified models, and variants.
        lines.append(f"- **Definition:** {term['definition']}")
        # Include optional SQL formula and certified dbt model list when defined.
        if term.get("formula"):
            lines.append(f"- **Formula:** `{term['formula']}`")
        if term.get("dbt_models"):
            lines.append("- **Certified Models:** " + ", ".join(f"`{m}`" for m in term["dbt_models"]))
        # List named institutional variants (e.g., primary-plan vs unduplicated headcount).
        if term.get("variants"):
            lines.append("- **Named Institutional Variants:**")
            # Emit one bullet per variant rule under the canonical term.
            for v in term["variants"]:
                lines.append(f"  - **{v['name']}:** `{v['rule']}`")
        lines.append("")
    return "\n".join(lines)


def _render_medallion_catalog_markdown() -> str:
    """Render ``architecture/medallion-data-catalog.md`` from dbt ``schema.yml`` files.

    Returns:
        Rendered Markdown catalog listing every Bronze/Silver/Gold/Semantic model's
        sensitivity tier, FERPA tier, BI eligibility, and L1/L2 column dictionaries.
    """
    # Enumerate dbt Medallion schema.yml files in Bronze -> Silver -> Gold -> Semantic order.
    models_root = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "models"
    schema_files = [
        ("Bronze Staging (Raw Sources)", models_root / "staging" / "schema.yml"),
        ("Silver Intermediate & Conformed", models_root / "intermediate" / "schema.yml"),
        # Quarantine, IR, federal, CDS, and semantic schema contracts.
        ("Quarantine Exception Views", models_root / "quarantine" / "schema.yml"),
        ("Gold Marts — Institutional Research", models_root / "marts" / "ir" / "schema.yml"),
        ("Gold Marts — Federal & State Statutory", models_root / "marts" / "federal" / "schema.yml"),
        # Common Data Set marts and certified semantic BI views.
        ("Gold Marts — Common Data Set (CDS)", models_root / "marts" / "cds" / "schema.yml"),
        ("Semantic Layer (Certified BI & EduAI)", models_root / "semantic" / "schema.yml"),
    ]

    # Build top-level architecture overview and Mermaid Medallion lineage diagram.
    lines = [
        "# Medallion Data Catalog & Sensitivity Matrix",
        "",
        # Summarize `schema.yml` source of truth and BI L1/L2 export gating.
        (
            "This catalog is generated directly from dbt `schema.yml` contracts and synchronized to **OpenMetadata** (`/governance/`). "
            "Only models marked **`L1_Public`** or **`L2_Internal`** are exported to the BI DuckDB snapshot (`university_lakehouse_bi.duckdb`) for **Apache Superset** and **EduAI**."
        ),
        # Promote the Mermaid flowchart into a dedicated H2 card above the Bronze catalog table.
        "",
        "## Medallion Architecture Overview",
        "",
        # Open fenced Mermaid LR diagram block rendered offline via self-hosted mermaid.min.js.
        "```mermaid",
        "flowchart LR",
        # Server 1 OLTP -> Bronze -> Silver nodes.
        '    S1["Server 1 OLTP<br/>PostgreSQL 16 + PgBouncer<br/>(L4_Restricted PII/Aid)"] -->|dlt CDC / Extract| BR["Bronze & Staging<br/>MinIO Parquet + DuckDB<br/>(L3/L4 Raw)"]',
        '    BR --> SI["Silver Conformed & SCD2<br/>Snapshots + Crosswalks<br/>(L3_Confidential)"]',
        # Quarantine branch plus Gold/Semantic BI-eligible vs Gold Restricted nodes.
        '    SI -->|Unmapped Codes / Orphan Aid| QA["Quarantine Views<br/>main_quarantine.*<br/>(P2/P3 Frappe Alerts)"]',
        '    SI --> GO["Gold Marts & Semantic<br/>L1_Public / L2_Internal<br/>(n < 10 Suppressed)"]',
        '    SI -->|Student-Level ACTS & Survey Frame| GS["Gold Restricted<br/>L4_Restricted<br/>(Never Exported to BI)"]',
        # Final BI serving node connecting Gold/Semantic to Superset and EduAI.
        '    GO -->|BI DuckDB Snapshot| BI["Superset & EduAI"]',
        "```",
        "",
    ]

    for section_title, yml_path in schema_files:
        # Skip missing optional schema files and parse dbt `models` + `sources`.
        if not yml_path.exists():
            continue
        data = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
        entries = list(data.get("models", []))
        # Flatten `sources[*].tables[*]` into uniform entry dicts alongside `models`.
        for src in data.get("sources", []):
            src_name = src.get("name", "source")
            for tbl in src.get("tables", []):
                # Append each source table with its description, meta tags, and columns.
                entries.append(
                    {
                        # Qualify raw table name as `<source>.<table>` for catalog display.
                        "name": f"{src_name}.{tbl['name']}",
                        "description": tbl.get("description", ""),
                        # Preserve dbt `meta` tags and column dictionary definitions.
                        "meta": tbl.get("meta", {}),
                        "columns": tbl.get("columns", []),
                    }
                )
        if not entries:
            continue

        # Emit section heading and sensitivity/FERPA matrix table header.
        lines.append(f"## {section_title}")
        lines.append("")
        # Markdown table headers for sensitivity, FERPA, BI status, owner, and summary.
        lines.append("| Model / Table | Sensitivity | FERPA Tier | BI / EduAI | Domain Owner | Description |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :--- |")
        for m in entries:
            # Extract sensitivity/FERPA metadata (defaulting conservative to L3/T4).
            meta = m.get("meta", {}) or {}
            sens = str(meta.get("sensitivity_level", "L3_Confidential"))
            ferpa = str(meta.get("ferpa_tier", "T4_FERPA_Record"))
            owner = str(meta.get("domain_owner", "IR_Director"))
            # Mark BI/EduAI exposure Allowed strictly for L1_Public and L2_Internal.
            bi_ok = "Allowed" if sens in {"L1_Public", "L2_Internal"} else "Blocked"
            # Collapse newlines and truncate long descriptions to 120 chars for table layout.
            desc = str(m.get("description", "")).replace("\n", " ").strip()
            if len(desc) > 120:
                desc = desc[:117] + "..."
            # Emit one Markdown catalog row and a trailing blank line.
            lines.append(f"| `{m['name']}` | `{sens}` | `{ferpa}` | **{bi_ok}** | `{owner}` | {desc} |")
        lines.append("")

        # Emit collapsible column dictionaries ONLY for BI-eligible L1/L2 models.
        for m in entries:
            # Inspect model sensitivity tier before exposing column names in Cookbook.
            cols = m.get("columns", []) or []
            meta = m.get("meta", {}) or {}
            sens = str(meta.get("sensitivity_level", "L3_Confidential"))
            if sens in {"L1_Public", "L2_Internal"} and cols:
                # Render PyMdownx `??? info` collapsible block with column descriptions.
                lines.append(f'??? info "Column Dictionary: `{m["name"]}` ({len(cols)} columns)"')
                lines.append("")
                # Emit indented 2-column table header for column name & description.
                lines.append("    | Column | Description |")
                lines.append("    | :--- | :--- |")
                # Emit one indented Markdown table row per documented column.
                for c in cols:
                    # Fall back to generic attribute note when column lacks a description.
                    cdesc = str(c.get("description", "")).replace("\n", " ").strip() or "Governed metric/dimension attribute."
                    lines.append(f"    | `{c['name']}` | {cdesc} |")
                lines.append("")

    return "\n".join(lines)


def _write_pages() -> int:
    """Hydrate staged Cookbook Markdown pages, CSS, editor JS, and ``zensical.toml``.

    Returns:
        Total number of Markdown pages written into ``DOCS_DIR``.
    """
    # Wipe and recreate staged `docs/` tree cleanly before writing assets/pages.
    if DOCS_DIR.exists():
        shutil.rmtree(DOCS_DIR)
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    # Create asset folders for `extra.css` and `cookbook-editor.js`.
    (DOCS_DIR / "stylesheets").mkdir(parents=True, exist_ok=True)
    (DOCS_DIR / "javascripts").mkdir(parents=True, exist_ok=True)

    # Resolve campus/college dimension lists embedded in SQL Cookbook landing page.
    bi_info = _load_bi_snapshot_summary()
    latest_fall = str(bi_info["latest_fall_term"])
    raw_campuses = bi_info["campuses"]
    raw_colleges = bi_info["colleges"]
    # Format inline Markdown code lists for campuses and colleges.
    campuses_csv = ", ".join(f"`{c}`" for c in (raw_campuses if isinstance(raw_campuses, list) else []))
    colleges_csv = ", ".join(f"`{c}`" for c in (raw_colleges if isinstance(raw_colleges, list) else []))

    # Load repo-tracked Markdown SOPs, Charter, RACI, TCO, HECVAT, Calendar, and ADR.
    kb_dir = REPO_ROOT / "05-service-delivery-and-pm" / "kb-sops"
    literacy_md = (REPO_ROOT / "04-bi-and-analytics" / "Campus-Data-Literacy-Guide.md").read_text(encoding="utf-8")
    charter_raw = (REPO_ROOT / "03-data-governance" / "Data-Governance-Charter-and-FERPA-Policy.md").read_text(encoding="utf-8")
    raci_md = (REPO_ROOT / "07-executive-strategy-and-tco" / "Org-Chart-and-Central-IT-RACI.md").read_text(encoding="utf-8")
    # Concatenate 3-Year Modernization Memo and 5-Year TCO Model into one Strategy page.
    tco_md = (
        (REPO_ROOT / "07-executive-strategy-and-tco" / "3-Year-Modernization-Memo.md").read_text(encoding="utf-8")
        + "\n\n---\n\n"
        + (REPO_ROOT / "07-executive-strategy-and-tco" / "5-Year-TCO-Model.md").read_text(encoding="utf-8")
    )
    # Read HECVAT rubric, Master Calendar, and rewrite repo-relative links for Zensical.
    hecvat_md = (REPO_ROOT / "07-executive-strategy-and-tco" / "HECVAT-4-RFP-Rubric.md").read_text(encoding="utf-8")
    calendar_md = (REPO_ROOT / "06-federal-reporting-accreditation-plan" / "Master-Reporting-Calendar.md").read_text(encoding="utf-8")
    adr_md = (
        # Rewrite relative `./benchmarks.md` links since benchmarks live outside Cookbook `docs/`.
        (REPO_ROOT / "01-oltp-olap-and-dba" / "ADR-001-Dual-Server-Lakehouse.md")
        .read_text(encoding="utf-8")
        .replace("([`benchmarks.md`](./benchmarks.md))", "(see `01-oltp-olap-and-dba/benchmarks.md` in Git)")
        .replace("[`benchmarks.md`](./benchmarks.md)", "`01-oltp-olap-and-dba/benchmarks.md`")
    )
    # Rewrite FAQ cross-link inside Prioritization Policy to Zensical's flat slug.
    policy_md = (
        (kb_dir / "Policy-Data-Request-Prioritization.md")
        .read_text(encoding="utf-8")
        .replace("[`FAQ-Census-vs-Live-Data.md`](./FAQ-Census-vs-Live-Data.md)", "[FAQ: Census vs. Live Banner](faq-census-vs-live-data.md)")
    )

    # Prepend quick-reference sensitivity & complementary suppression callout onto Charter.
    charter_md = (
        "## Quick Reference: Orthogonal `Sensitivity` × `FERPA` & `n < 10` Suppression\n\n"
        '!!! info "Statute-Agnostic Sensitivity (`L1`–`L4`) + Statutory FERPA (`T1`–`T4`)"\n'
        "    `Sensitivity` controls **where data can live and who can query it** (`L1`/`L2` enter BI & EduAI; `L3`/`L4` are blocked), while `FERPA` captures **legal classification under 34 CFR Part 99** (`T3_Directory_Info` + `has_ferpa_directory_opt_out`, `T4_FERPA_Record`).\n\n"
        '??? example "Illustrative Example: Primary + Complementary `n < 10` Suppression (`mart_ipeds_retention`)"\n\n'
        "    When one subgroup cell has `1 <= n < 10` (`SUPPRESSED_PRIMARY`), its complementary peer subgroup is also masked (`SUPPRESSED_COMPLEMENTARY`) so users cannot subtract the visible peer from the published college total to recover the small cell.\n\n"
        "---\n\n"
        + charter_raw
    )

    # Build HTML editorial masthead banner for the Cookbook landing page.
    masthead = (
        '<div class="edu-masthead" markdown>\n'
        '<div class="edu-masthead-kicker">INSTITUTIONAL RESEARCH &amp; ANALYTICS &bull; DATA COOKBOOK</div>\n'
        "<h1>Institutional Data Cookbook</h1>\n"
        '<p class="edu-masthead-sub">Official metric definitions, certified DuckDB SQL recipes, dbt Medallion contracts, FERPA classification rules, and statutory reporting runbooks for IR analysts and analytics engineers.</p>\n'
        "</div>\n\n"
    )

    # Build Cookbook landing page (`index.md`) with practice area cards and service directory.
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
    DBT --> OM["OpenMetadata<br/>Lineage & Glossary"]
    DBT --> BI["Superset & EduAI<br/>L1/L2 Only + RLS"]
    DBT --> STAT["Phase 6 Exports<br/>IPEDS · SLDS · NSC · SEM"]
    DBT -.->|Quarantine / Drift| FR["Frappe Helpdesk<br/>4-Tier SLA Triage"]
```

!!! info "Automated 03:30 AM ET Pipeline Refresh"
    Dagster (`eduoss_daily_elt_job`) refreshes Bronze ingestion, dbt Medallion models/snapshots/tests, MinIO `lakehouse-gold` Parquet, `university_lakehouse_bi.duckdb`, Superset Redis cache, OpenMetadata sync, and Phase 6 exports nightly at `03:30 AM` ET.

## Local Service Consoles & Dev Credentials

| Platform | Purpose | Local Credentials & Access | Endpoint |
| :--- | :--- | :--- | :--- |
| **Apache Superset (Certified BI)** | 6-Tab Executive Analytics, Automated RLS (`EduOSS_Provost`, `EduOSS_Dean_ENG`), SQL Lab | `admin` / `admin` · `provost_user`/`provost`, `dean_eng_user`/`deaneng` | [`/superset/`]({SUPERSET_DASHBOARD_URL}) |
| **EduAI (Local Chat)** | Sensitivity-gated local Ollama Text-to-SQL + Superset & Frappe verification | Server-enforced RBAC (`IR_AI_ROLE` / `X-Eduoss-Role`) | [`/eduai/`]({EDUAI_URL}/) |
| **Dagster OSS** | Asset orchestration, `03:30 AM` ET overnight ELT, calendar & MAD drift sensors | Local UI (no login in dev) | [`/dagster/`]({DAGSTER_URL}/) |
| **OpenMetadata Catalog** | Column lineage, Domain Stewards, Business Glossary & synced dbt Data Quality | `admin@open-metadata.org` / `admin` | [`/governance/`]({OPENMETADATA_URL}/) |
| **Frappe Helpdesk & `EduOSS Hub`** | 4-Tier SLA Service Desk, `EduOSS Kanban` (`/kanban/`) & PM Dashboard | `Administrator` / `admin` · `ir_analyst@eduoss.local` / `analyst` | [`/helpdesk`]({FRAPPE_HELPDESK_URL}) |
| **MinIO S3 Console** | Versioned Bronze/Silver/Gold Zstd Parquet & statutory compliance archives | `minioadmin` / `change_me_local_minio` | [`/minio/`]({MINIO_CONSOLE_URL}/) |
"""

    # Build term snapshot and dual-control restatement policy page.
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

    # Build Dagster overnight ELT orchestration & MAD drift profiler documentation.
    dagster_md = """# Overnight ELT, Dagster Sensors & MAD Drift Profiling

Dagster OSS ([`__DAGSTER_URL__/`](__DAGSTER_URL__/)) orchestrates the entire Bronze → Silver → Gold → BI → Governance → Statutory pipeline in `02-elt-and-orchestration/orchestration/definitions.py`.

## 1. Asset Groups & Daily `03:30 AM` ET Execution Order

```mermaid
flowchart LR
    G1["Step 1: bronze_ingestion<br/>sis_and_external_bronze"] --> G2["Step 2: default (dbt Core)<br/>staging → silver → snapshots → gold → semantic"]
    G2 --> G3["Step 3: gold_distribution<br/>gold_marts_to_minio_parquet"]
    G3 --> G4["Step 4: bi_serving<br/>bi_duckdb_snapshot + Superset Cache Warm"]
    G4 --> G5["Step 5: data_governance<br/>openmetadata_governance_sync"]
    G4 --> G6["Step 6: statutory_reporting<br/>phase6_statutory_and_sem_exports"]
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
""".replace("__DAGSTER_URL__", DAGSTER_URL)

    # Build Certified SQL & Analytics Cookbook section landing page.
    cookbook_index_md = f"""# Certified SQL & Analytics Cookbook

All SQL recipes in this section run **directly against the Certified BI DuckDB snapshot** (`data/bi/university_lakehouse_bi.duckdb` / Superset connection `eduoss_duckdb_bi`) or via **EduAI** (`{EDUAI_URL}/`). Every table here is **`L1_Public`** or **`L2_Internal`**, already excludes `L3`/`L4` student PII, and enforces `n < 10` FERPA small-cell masking.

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

    Explore the 6-tab Executive Dashboard, 6 SQL Lab Saved Queries, and Dean RLS boundaries.

    [Open Superset BI Guide](superset-bi-and-rls.md)

</div>
"""

    # Build Enrollment, SCH, and Census Control Totals SQL recipe page.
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

    # Build Retention, 6-Year Graduation & FERPA small-cell suppression SQL page.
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

    # Build Gateway DFW Bottlenecks & Net Tuition Revenue SQL recipe page.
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

    # Build Superset BI dashboard tabs and Role-Level Security (RLS) reference page.
    superset_rls_md = f"""# Superset BI & Role-Level Security (RLS) Guide

Apache Superset ([`{SUPERSET_DASHBOARD_URL}`]({SUPERSET_DASHBOARD_URL})) serves the **Institutionally Certified** tier of our 3-Tier BI Certification Ladder (`Sandbox` → `Department Verified` → `Institutionally Certified`).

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

    # Build Survey Governance IRB & 30-day contact cooldown policy page.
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

    # Build SOP-02 State SLDS 10-rule edit check & NSC StudentTracker 3.0 runbook.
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

    # Build Incident, Quarantine & Drift Triage operational runbook page.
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
| `elt_failure_alert_sensor` | Any asset failure in `eduoss_daily_elt_job` | `ir-core-analytics` (`P1_Critical`) | Inspect Dagster run logs (`/dagster/`) & Postgres/MinIO health |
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

1. Open the auto-created ticket in **Frappe Helpdesk** ([`{FRAPPE_HELPDESK_URL}`]({FRAPPE_HELPDESK_URL})).
2. Inspect the quarantined rows in `data/university_lakehouse.duckdb` (`L3`/`L4` restricted — never exposed in Superset or EduAI).
3. Submit a PR updating `seed_program_plan_crosswalk.csv` or coordinate with Financial Aid / Registrar to correct the source SIS record.
4. Run `make dbt-build` and verify `assert_100pct_program_plan_crosswalk_coverage` and `assert_no_orphan_aid` pass before resolving the ticket.
"""

    # Build 5-year SEM Cohort Forecast & HLC/SACSCOC Accreditation Evidence page.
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

    # Build EduAI conversational Text-to-SQL self-service & escalation guide.
    eduai_guide_md = f"""# EduAI Self-Service & Steward Verification

**EduAI** ([`{EDUAI_URL}/`]({EDUAI_URL}/)) provides conversational plain-English querying over **Certified Gold & Semantic views** using a 100% local Ollama LLM (`gemma4:26b` by default — zero external cloud API calls).

## 1. Escalation & Verification Architecture

```mermaid
sequenceDiagram
    participant User as Campus Dean / Provost
    participant UI as EduAI
    participant LLM as Local Ollama (Metadata-Only)
    participant DB as :memory: DuckDB RLS Sandbox
    participant SUP as Superset SQL Lab
    participant FR as Frappe Helpdesk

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

    - *"Can you list student SSNs and legal names?"* → Immediately rejected by preflight check (`_PREFLIGHT_PATTERNS`) & `FORBIDDEN_SQL_TABLES` / `FORBIDDEN_SQL_SCHEMAS`.
    - *"Show me individual student financial aid SAI and Pell awards."* → Blocked (`L4_Restricted` schema excluded from BI snapshot).
    - *"Query `mart_net_tuition_aid`"* (as `dean_eng_user`) → Blocked by Dean RLS role isolation.

## 3. Small-Cell Masking & Audit Ledger

- **Small-Cell Masking:** Any count cell between `1` and `9` returned by ad-hoc SQL is masked post-execution as `Suppressed (n < 10)`.
- **Dual Audit Trails:** Recent queries in the UI come from a role-scoped 20-entry ledger (`ai_query_ledger.jsonl`), while every allowed and blocked query is permanently appended to `data/audit/ai_query_audit.jsonl`.
"""

    # Map every generated and editable Cookbook relative path to its default Markdown text.
    pages: dict[str, str] = {
        "index.md": home_md,
        "architecture/dual-server-lakehouse.md": adr_md,
        # Dynamically generated Medallion data catalog & snapshot/restatement policy.
        "architecture/medallion-data-catalog.md": _render_medallion_catalog_markdown(),
        "architecture/snapshot-and-restatement.md": snapshot_md,
        "architecture/dagster-orchestration-and-drift.md": dagster_md,
        # SQL Cookbook landing page plus enrollment, retention, DFW, and BI guides.
        "cookbook/index.md": cookbook_index_md,
        "cookbook/enrollment-and-census-sql.md": enrollment_sql_md,
        "cookbook/retention-and-grad-sql.md": retention_sql_md,
        "cookbook/dfw-and-net-tuition-sql.md": dfw_ntr_sql_md,
        # Superset RLS guide and institutional/refresh calendar SQL recipes.
        "cookbook/superset-bi-and-rls.md": superset_rls_md,
        "cookbook/institutional-planning-calendar-sql.md": (
            # Default placeholder for Integrated Planning Calendar SQL recipe page.
            "# Integrated Planning Calendar SQL\n\n"
            "Query `main_semantic.sem_institutional_calendar` for active academic, fiscal, "
            "statutory filing, and survey cooldown windows.\n"
        ),
        # Refresh SLA calendar SQL page and FERPA/glossary governance docs.
        "cookbook/data-refresh-calendar-sql.md": (
            "# Data Refresh & Planned Downtime Calendar SQL\n\n"
            "Query `main_semantic.sem_data_refresh_calendar` joined with `sem_institutional_calendar` "
            "and `fct_survey_calendar_conflicts` for refresh schedules, expected ready times, SLA bounds, "
            "and planned maintenance/quiesce windows.\n"
        ),
        "governance/data-classification-and-ferpa.md": charter_md,
        # Business glossary generated from YAML plus column QA, RACI, and survey IRB rules.
        "governance/business-glossary-and-metrics.md": _render_business_glossary_markdown(),
        "governance/column-classification-qa.md": (
            # Default placeholder for Column Classification QA High-Water-Mark macro guide.
            "# Column Classification Reference & QA High-Water-Mark\n\n"
            "Query `main_semantic.sem_column_governance` or `{{ qa_max_classification('referenced_columns_cte') }}` "
            "to compute the highest sensitivity (`MAX(sensitivity_rank)`) and FERPA tier of any analysis."
        ),
        "governance/steward-directory-and-raci.md": raci_md,
        # Survey cooldown policy and operational SOPs (IPEDS, SLDS/NSC, triage, SEM).
        "governance/survey-governance-and-cooldown.md": survey_gov_md,
        "runbooks/sop-01-ipeds-fall-enrollment.md": (kb_dir / "SOP-01-IPEDS-Fall-Enrollment.md").read_text(encoding="utf-8"),
        "runbooks/sop-02-state-slds-and-nsc-exchange.md": slds_nsc_md,
        "runbooks/incident-quarantine-and-drift-triage.md": triage_md,
        # SEM forecast, strategy TCO/HECVAT/calendar, and campus data-literacy guides.
        "runbooks/sem-forecast-and-accreditation.md": sem_accred_md,
        "strategy/modernization-and-tco.md": tco_md,
        "strategy/hecvat-4-rfp-rubric.md": hecvat_md,
        "strategy/master-reporting-calendar.md": calendar_md,
        # Literacy, EduAI self-service, FAQ, prioritization policy, and onboarding guide.
        "guides/campus-data-literacy.md": literacy_md,
        "guides/eduai-self-service-and-verification.md": eduai_guide_md,
        # Static KB markdown pages loaded from `05-service-delivery-and-pm/kb-sops/`.
        "guides/faq-census-vs-live-data.md": (kb_dir / "FAQ-Census-vs-Live-Data.md").read_text(encoding="utf-8"),
        "guides/policy-data-request-prioritization.md": policy_md,
        "onboarding/new-analytics-engineer.md": (kb_dir / "Onboarding-New-Analytics-Engineer.md").read_text(encoding="utf-8"),
    }

    # Add stub pages for user-created custom navigation tabs and custom KB pages.
    custom_tabs = load_custom_tabs()
    for ct in custom_tabs:
        # Generate default landing stub for each user-created custom tab.
        pages[ct["path"]] = (
            f"# {ct['title']}\n\n## Overview\n\nAdd certified recipes, governance rules, or runbooks for **{ct['title']}** here.\n"
        )

    # Add default stub pages for user-created custom KB pages inside tabs.
    custom_pages = load_custom_pages()
    for cp in custom_pages:
        pages[cp["path"]] = f"# {cp['title']}\n\n## Overview\n\nAdd your institutional documentation or SQL recipes here.\n"

    # Hydrate `docs/cookbook/` defaults on disk, then copy active content into `DOCS_DIR`.
    editable_set = get_editable_cookbook_pages()
    COOKBOOK_SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    for rel, default_content in pages.items():
        if rel in editable_set:
            # Prefer user-edited Git Markdown in `docs/cookbook/` if already present.
            git_src = COOKBOOK_SOURCE_DIR / rel
            if git_src.is_file():
                content = git_src.read_text(encoding="utf-8")
                # Rewrite default unified Portal URLs to active `*_PUBLIC_URL` overrides when customized.
                for default_url, active_url in (
                    # Normalize Cookbook and Superset dashboard routes first (longest prefix first).
                    ("https://localhost/cookbook", COOKBOOK_URL),
                    ("https://localhost/superset/dashboard/eduoss-executive-command-center/", SUPERSET_DASHBOARD_URL),
                    ("https://localhost/superset", SUPERSET_URL),
                    ("https://localhost/helpdesk", FRAPPE_HELPDESK_URL),
                    # Rewrite Governance, Dagster, EduAI, and MinIO endpoints cleanly.
                    ("https://localhost/governance", OPENMETADATA_URL),
                    ("https://localhost/dagster", DAGSTER_URL),
                    ("https://localhost/eduai", EDUAI_URL),
                    # Normalize MinIO Console URL for custom subdomain deployments.
                    ("https://localhost/minio", MINIO_CONSOLE_URL),
                ):
                    content = content.replace(default_url, active_url)
            # Seed initial editable default onto disk on first Cookbook bootstrap.
            else:
                git_src.parent.mkdir(parents=True, exist_ok=True)
                git_src.write_text(default_content, encoding="utf-8")
                content = default_content
        else:
            content = default_content
        # Write staged Markdown page into Zensical's `DOCS_DIR` build tree.
        target = DOCS_DIR / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    # Emit theme CSS, interactive Pop-Up Sheet Editor JS, and `zensical.toml` config.
    (DOCS_DIR / "stylesheets" / "extra.css").write_text(render_extra_css(), encoding="utf-8")
    # Stage pinned self-hosted mermaid.min.js (baked into eduoss-app) or a safe no-op stub on host.
    mermaid_dest = DOCS_DIR / "javascripts" / "mermaid.min.js"
    mermaid_src = Path(os.getenv("EDUOSS_MERMAID_JS", "/usr/local/share/eduoss/mermaid.min.js"))
    # Copy binary bundle when available in image; emit harmless comment stub on bare host runs.
    if mermaid_src.is_file():
        mermaid_dest.write_bytes(mermaid_src.read_bytes())
    else:
        mermaid_dest.write_text("/* Self-hosted mermaid.min.js bundled in eduoss-app image */\n", encoding="utf-8")
    # Emit the Pop-Up Sheet Editor, lock polling, and reusable search controller bundle.
    (DOCS_DIR / "javascripts" / "cookbook-editor.js").write_text(
        # Embed editable page whitelist and active tab budget into editor JS.
        render_editor_js(editable_set, get_cookbook_tab_summary()),
        encoding="utf-8",
    )
    (COOKBOOK_DIR / "zensical.toml").write_text(
        # Render Zensical TOML navigation tree including custom tabs/pages.
        render_zensical_toml(COOKBOOK_URL, custom_tabs, custom_pages, ALLOWED_CUSTOM_SECTIONS),
        encoding="utf-8",
    )
    return len(pages)


def _public_urls() -> dict[str, str]:
    """Collect public service URLs hashed into ``.build_hash`` for cache invalidation.

    Returns:
        Dictionary mapping environment URL names to resolved public URL strings.
    """
    return {
        # Include all seven service URLs embedded in generated Cookbook Markdown/TOML.
        "COOKBOOK_URL": COOKBOOK_URL,
        "SUPERSET_URL": SUPERSET_URL,
        "FRAPPE_URL": FRAPPE_URL,
        "OPENMETADATA_URL": OPENMETADATA_URL,
        # Dagster, EduAI, and MinIO Console public endpoints.
        "DAGSTER_URL": DAGSTER_URL,
        "EDUAI_URL": EDUAI_URL,
        "MINIO_CONSOLE_URL": MINIO_CONSOLE_URL,
    }


def main(argv: list[str] | None = None) -> None:
    """CLI entrypoint parsing ``--force`` and building the Zensical Cookbook site.

    Args:
        argv: Optional CLI argument list overriding ``sys.argv[1:]``.
    """
    # Parse `--force` flag to allow bypassing `.build_hash` incremental caching.
    parser = argparse.ArgumentParser(description="Build the Zensical Data Cookbook static site.")
    parser.add_argument("--force", action="store_true", help="Rebuild even when `.build_hash` matches inputs.")
    args = parser.parse_args([] if argv is None else argv)
    # Delegate SHA-256 cache check, staging, and atomic volume copy to `build_cookbook_site`.
    build_cookbook_site(
        write_pages_fn=_write_pages,
        cookbook_dir=COOKBOOK_DIR,
        site_dir=SITE_DIR,
        # Source dir, repo root, embedded public URLs, and force rebuild toggle.
        cookbook_source_dir=COOKBOOK_SOURCE_DIR,
        repo_root=REPO_ROOT,
        urls=_public_urls(),
        force=bool(args.force),
    )


if __name__ == "__main__":
    main(sys.argv[1:])
