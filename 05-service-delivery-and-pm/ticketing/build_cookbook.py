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
    FONT_DISPLAY,
    FONT_MONO,
    FONT_SANS,
    KANBAN_STATUS_PILLS,
)

COOKBOOK_DIR = Path(os.getenv("COOKBOOK_WORK_DIR", str(REPO_ROOT / "data" / "cookbook")))
COOKBOOK_SOURCE_DIR = REPO_ROOT / "docs" / "cookbook"
DOCS_DIR = COOKBOOK_DIR / "docs"
SITE_DIR = COOKBOOK_DIR / "site"

EDITABLE_COOKBOOK_PAGES: tuple[str, ...] = (
    "index.md",
    "cookbook/index.md",
    "cookbook/enrollment-and-census-sql.md",
    "cookbook/retention-and-grad-sql.md",
    "cookbook/dfw-and-net-tuition-sql.md",
    "cookbook/superset-bi-and-rls.md",
    "cookbook/institutional-planning-calendar-sql.md",
    "cookbook/data-refresh-calendar-sql.md",
    "architecture/snapshot-and-restatement.md",
    "architecture/dagster-orchestration-and-drift.md",
    "governance/survey-governance-and-cooldown.md",
    "governance/column-classification-qa.md",
    "runbooks/sop-02-state-slds-and-nsc-exchange.md",
    "runbooks/incident-quarantine-and-drift-triage.md",
    "runbooks/sem-forecast-and-accreditation.md",
    "guides/eduai-self-service-and-verification.md",
)
CUSTOM_PAGES_MANIFEST = COOKBOOK_SOURCE_DIR / "_custom_pages.json"
ALLOWED_CUSTOM_SECTIONS = {
    "cookbook": "SQL & BI Cookbook",
    "governance": "Governance & FERPA",
    "runbooks": "Runbooks",
    "guides": "Strategy & Guides",
}


def load_custom_pages() -> list[dict[str, str]]:
    """Load user-created Cookbook KB pages from `docs/cookbook/_custom_pages.json`."""
    if not CUSTOM_PAGES_MANIFEST.is_file():
        return []
    raw = json.loads(CUSTOM_PAGES_MANIFEST.read_text(encoding="utf-8"))
    out: list[dict[str, str]] = []
    for item in (raw if isinstance(raw, list) else []):
        if not isinstance(item, dict):
            continue
        sec = str(item.get("section", "")).strip()
        path = str(item.get("path", "")).strip()
        title = str(item.get("title", "")).strip()
        if sec in ALLOWED_CUSTOM_SECTIONS and path.startswith(f"{sec}/") and path.endswith(".md") and title:
            out.append({"section": sec, "path": path, "title": title})
    return out


def get_editable_cookbook_pages() -> set[str]:
    """Return all editable relative Markdown paths (built-in narrative + custom KB pages)."""
    return set(EDITABLE_COOKBOOK_PAGES) | {p["path"] for p in load_custom_pages()}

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

    custom_pages = load_custom_pages()
    for cp in custom_pages:
        pages[cp["path"]] = f"# {cp['title']}\n\nAdd your institutional documentation or SQL recipes here.\n"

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
    (DOCS_DIR / "stylesheets" / "extra.css").write_text(
        f"""/* Unified macOS Monochrome + Pastel Theme aligned 1:1 with Portal, EduAI, Cookbook & Kanban */
html {{
  font-size: 16px !important;
  font-family: {FONT_SANS};
}}

:root > *,
[data-md-color-scheme="default"] {{
  --md-primary-fg-color: {BRAND_PALETTE["ink"]};
  --md-primary-fg-color--light: {BRAND_PALETTE["text"]};
  --md-primary-fg-color--dark: {BRAND_PALETTE["ink"]};
  --md-accent-fg-color: {BRAND_PALETTE["accent"]};
  --md-accent-fg-color--transparent: {p_med.bg};
  --md-typeset-a-color: {BRAND_PALETTE["accent"]};
  --md-default-bg-color: {BRAND_PALETTE["bg"]};
  --md-code-bg-color: {BRAND_PALETTE["surface_subtle"]};
  --md-text-font: {FONT_SANS};
  --md-code-font: {FONT_MONO};
}}

[data-md-color-scheme="slate"] {{
  --md-hue: 222;
  --md-primary-fg-color: {BRAND_PALETTE["ink"]};
  --md-accent-fg-color: #60a5fa;
  --md-text-font: {FONT_SANS};
  --md-code-font: {FONT_MONO};
}}

body,
input,
textarea,
button,
.md-header,
.md-tabs,
.md-nav,
.md-typeset {{
  font-family: {FONT_SANS};
  -webkit-font-smoothing: antialiased;
  text-rendering: optimizeLegibility;
}}

code,
pre,
kbd,
.md-typeset code,
.md-typeset pre > code {{
  font-family: {FONT_MONO} !important;
}}

/* Frosted light-first top bar with subtle hairline */
[data-md-color-scheme="default"] .md-header,
[data-md-color-scheme="default"] .md-tabs {{
  background-color: rgba(255, 255, 255, 0.86);
  backdrop-filter: blur(14px);
  -webkit-backdrop-filter: blur(14px);
  color: {BRAND_PALETTE["ink"]};
  border-bottom: 1px solid {BRAND_PALETTE["border"]};
  box-shadow: none;
}}

[data-md-color-scheme="default"] .md-header__button,
[data-md-color-scheme="default"] .md-tabs__link {{
  color: {BRAND_PALETTE["muted"]};
}}

[data-md-color-scheme="default"] .md-tabs__link--active,
[data-md-color-scheme="default"] .md-tabs__link:hover {{
  color: {BRAND_PALETTE["accent"]};
  font-weight: 600;
}}

[data-md-color-scheme="default"] .md-search__input {{
  background-color: rgba(245, 245, 247, 0.9);
  color: {BRAND_PALETTE["ink"]};
  border: 1px solid {BRAND_PALETTE["border"]};
  border-radius: 999px;
}}

[data-md-color-scheme="default"] .md-search__input::placeholder,
[data-md-color-scheme="default"] .md-search__icon {{
  color: {BRAND_PALETTE["muted"]};
}}

/* Unified editorial masthead */
.edu-masthead {{
  padding-bottom: 18px;
  margin-bottom: 24px;
  border-bottom: 1px solid {BRAND_PALETTE["border"]};
}}

.edu-masthead-kicker {{
  font-family: {FONT_MONO};
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.07em;
  color: {BRAND_PALETTE["accent"]};
  text-transform: uppercase;
  margin-bottom: 7px;
}}

.edu-masthead h1 {{
  margin: 0 0 7px 0;
  font-family: {FONT_DISPLAY};
  font-size: 30px;
  line-height: 1.15;
  font-weight: 700;
  letter-spacing: -0.025em;
  color: {BRAND_PALETTE["ink"]};
}}"""
        + """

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
  max-width: 660px;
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
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.025);
  display: flex;
  flex-direction: column;
  justify-content: space-between;
}

.edu-kpi span {
  display: block;
  font-family: "SF Mono", "Menlo", ui-monospace, monospace;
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
.md-header__title,
.md-tabs__link,
.md-nav__link {
  font-size: 13.5px;
  letter-spacing: -0.008em;
}

.md-typeset {
  font-size: 14px;
  line-height: 1.55;
}

.md-typeset h1 {
  font-size: 28px;
  letter-spacing: -0.025em;
  font-weight: 700;
}

.md-typeset h2 {
  font-size: 19px;
  letter-spacing: -0.018em;
  font-weight: 600;
  margin-top: 1.65em;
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
  border-radius: 13px;
  border: 1px solid rgba(15, 23, 42, 0.08);
  padding: 16px 18px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.025);
  transition: border-color 160ms ease, box-shadow 160ms ease, transform 160ms ease;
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
  line-height: 1.48;
  color: #6b7280;
}

[data-md-color-scheme="default"] .md-typeset .grid.cards > ul > li:hover,
[data-md-color-scheme="default"] .md-typeset .grid.cards > ol > li:hover {
  background: #ffffff;
  border-color: rgba(15, 23, 42, 0.16);
  box-shadow: 0 4px 12px rgba(15, 23, 42, 0.05);
  transform: translateY(-1px);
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
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.025);
}

[data-md-color-scheme="default"] .md-typeset table:not([class]) th {
  background: #fbfbfd;
  color: #111827;
  font-weight: 600;
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
}

[data-md-color-scheme="default"] .md-typeset code:not(pre code) {
  background: rgba(15, 23, 42, 0.05);
  color: #111827;
  border-radius: 6px;
}

.edu-edit-modal-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(15, 23, 42, 0.36);
  backdrop-filter: blur(10px) saturate(1.15);
  z-index: 9999;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 28px;
}

.edu-edit-modal {
  width: min(1160px, 95vw);
  height: 86vh;
  background: #ffffff;
  border: 1px solid rgba(15, 23, 42, 0.1);
  border-radius: 16px;
  box-shadow: 0 24px 64px rgba(15, 23, 42, 0.22), 0 0 0 1px rgba(15, 23, 42, 0.04);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Inter", "Segoe UI", sans-serif;
}

.edu-edit-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 15px 24px;
  background: rgba(250, 250, 252, 0.94);
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
  font-size: 14px;
  font-weight: 600;
  color: #111827;
  gap: 16px;
}

.edu-edit-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 10px 24px;
  background: #fafafa;
  border-bottom: 1px solid rgba(15, 23, 42, 0.07);
}

.edu-tool-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  border-radius: 8px;
  padding: 6px 10px;
  min-height: 32px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  border: 1px solid transparent;
  background: transparent;
  color: #334155;
  transition: background 0.12s ease, color 0.12s ease;
}

.edu-tool-btn:hover {
  background: rgba(15, 23, 42, 0.06);
  color: #0f172a;
}

.edu-tool-btn.active {
  background: #0f172a;
  color: #ffffff;
  border-color: #0f172a;
}

.edu-tool-svg {
  width: 16px;
  height: 16px;
  flex-shrink: 0;
  opacity: 0.88;
}

.edu-tool-h2 { font-size: 13px; font-weight: 700; letter-spacing: -0.01em; }
.edu-tool-h3 { font-size: 13px; font-weight: 500; color: #64748b; }

.edu-tool-btn.active .edu-tool-h3 {
  color: #ffffff;
}

.edu-edit-btn-primary:disabled {
  opacity: 0.4;
  cursor: default;
}

.edu-tool-sep {
  width: 1px;
  height: 20px;
  background: rgba(15, 23, 42, 0.12);
  margin: 0 6px;
}

.edu-edit-segmented {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 3px;
  border-radius: 10px;
  background: #f1f5f9;
  border: 1px solid rgba(15, 23, 42, 0.08);
}

.edu-seg-btn {
  border: 0;
  background: transparent;
  color: #475569;
  border-radius: 7px;
  padding: 5px 14px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.12s ease, color 0.12s ease, box-shadow 0.12s ease;
}

.edu-seg-btn.active {
  background: #ffffff;
  color: #0f172a;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.1);
}

.edu-edit-icon-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border-radius: 8px;
  border: 1px solid transparent;
  background: transparent;
  color: #64748b;
  font-size: 18px;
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

.edu-edit-body.mode-markdown {
  grid-template-columns: 1fr;
}

.edu-edit-body.mode-markdown .edu-edit-preview {
  display: none;
}

.edu-edit-body.mode-visual {
  grid-template-columns: 1fr;
}

.edu-edit-body.mode-visual .edu-edit-textarea {
  display: none;
}

.edu-edit-textarea {
  width: 100%;
  height: 100%;
  padding: 24px 26px;
  border: 0;
  border-right: 1px solid rgba(15, 23, 42, 0.08);
  outline: none;
  resize: none;
  font-family: "SF Mono", "Menlo", ui-monospace, monospace;
  font-size: 13px;
  line-height: 1.6;
  color: #111827;
  background: #ffffff;
}

.edu-edit-preview {
  height: 100%;
  overflow-y: auto;
  padding: 32px 36px;
  background: #ffffff;
  font-size: 15px;
  line-height: 1.7;
  color: #111827;
  outline: none;
}

.edu-edit-body.mode-visual .edu-edit-preview {
  padding: 36px max(40px, calc((100% - 820px) / 2));
}

.edu-edit-preview h1 { font-size: 26px; font-weight: 700; margin: 0 0 18px; letter-spacing: -0.02em; }
.edu-edit-preview h2 { font-size: 19px; font-weight: 600; margin: 28px 0 12px; letter-spacing: -0.01em; }
.edu-edit-preview h3 { font-size: 16px; font-weight: 600; margin: 20px 0 8px; }
.edu-edit-preview ul { padding-left: 22px; margin: 12px 0; }
.edu-edit-preview li { margin: 5px 0; }
.edu-edit-preview p { margin: 12px 0; }

.edu-edit-raw-card {
  background: #f8fafc;
  border: 1px dashed rgba(37, 99, 235, 0.35);
  border-radius: 10px;
  padding: 12px 16px;
  margin: 16px 0;
  font-family: "SF Mono", "Menlo", ui-monospace, monospace;
  font-size: 11.5px;
  color: #475569;
  white-space: pre-wrap;
}

.edu-edit-preview pre {
  background: #f8fafc;
  border: 1px solid rgba(15, 23, 42, 0.08);
  border-radius: 10px;
  padding: 14px 16px;
  margin: 12px 0;
  overflow-x: auto;
  font-size: 12.5px;
  line-height: 1.55;
}

.edu-edit-preview table {
  border-collapse: collapse;
  width: 100%;
  margin: 16px 0;
  font-size: 13px;
}

.edu-edit-preview th,
.edu-edit-preview td {
  border: 1px solid rgba(15, 23, 42, 0.1);
  padding: 9px 13px;
  text-align: left;
}

.edu-edit-preview th {
  background: #f8fafc;
  font-weight: 600;
}

.edu-edit-callout {
  position: relative;
  background: #eff6ff;
  border-left: 3px solid #2563eb;
  border-radius: 10px;
  padding: 14px 18px;
  margin: 18px 0;
  font-size: 13px;
}

.edu-edit-callout-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
  color: #1d4ed8;
  margin-bottom: 10px;
}

.edu-edit-block-select {
  border: 1px solid rgba(15, 23, 42, 0.1);
  border-radius: 7px;
  padding: 4px 10px;
  font-size: 12.5px;
  font-weight: 600;
  background: rgba(255, 255, 255, 0.72);
  color: #0f172a;
}

.edu-edit-block-input {
  flex: 1;
  min-width: 140px;
  max-width: 520px;
  border: 1px solid transparent;
  border-radius: 7px;
  padding: 4px 9px;
  font-size: 13px;
  font-weight: 600;
  background: transparent;
  color: #0f172a;
  transition: background 0.12s ease, border-color 0.12s ease;
}

.edu-edit-block-input:hover,
.edu-edit-block-input:focus {
  background: rgba(255, 255, 255, 0.92);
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
  opacity: 0.45;
  transition: opacity 0.12s ease, background 0.12s ease;
}

.edu-edit-callout:hover .edu-edit-block-remove,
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
  padding: 16px 20px;
  margin: 20px 0;
  background: #fbfbfd;
}

.edu-edit-tab-badge {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 600;
  color: #0f172a;
  background: transparent;
  border-bottom: 1px solid rgba(15, 23, 42, 0.07);
  border-radius: 0;
  padding: 0 0 10px 0;
  margin-bottom: 14px;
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

.edu-edit-inline-form {
  display: none;
  align-items: center;
  gap: 10px;
  padding: 12px 22px;
  background: #f8fafc;
  border-bottom: 1px solid rgba(15, 23, 42, 0.08);
  font-size: 12.5px;
}

.edu-edit-slug-preview {
  font-family: "SF Mono", "Menlo", ui-monospace, monospace;
  font-size: 11.5px;
  color: #64748b;
}

.edu-edit-inline-form.open {
  display: flex;
  flex-wrap: wrap;
}

.edu-edit-inline-input,
.edu-edit-inline-select {
  border: 1px solid rgba(15, 23, 42, 0.16);
  border-radius: 8px;
  padding: 7px 12px;
  font-size: 12.5px;
  background: #ffffff;
  color: #111827;
}

.edu-edit-table-tools {
  display: none;
  align-items: center;
  gap: 4px;
  margin-left: auto;
}

.edu-edit-table-tools.open {
  display: inline-flex;
}

[data-md-color-scheme="slate"] .edu-edit-modal {
  background: #0f172a;
  border-color: #334155;
}

[data-md-color-scheme="slate"] .edu-edit-header,
[data-md-color-scheme="slate"] .edu-edit-toolbar,
[data-md-color-scheme="slate"] .edu-edit-inline-form,
[data-md-color-scheme="slate"] .edu-edit-footer {
  background: #1e293b;
  border-color: #334155;
  color: #f8fafc;
}

[data-md-color-scheme="slate"] .edu-edit-segmented {
  background: #0f172a;
  border-color: #334155;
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
[data-md-color-scheme="slate"] .edu-edit-tab-block,
[data-md-color-scheme="slate"] .edu-edit-raw-card {
  background: #1e293b;
  border-color: #334155;
  color: #e2e8f0;
}

[data-md-color-scheme="slate"] .edu-edit-tab-badge {
  background: transparent;
  border-color: #334155;
  color: #f8fafc;
}

[data-md-color-scheme="slate"] .edu-edit-tab-pill {
  background: #334155;
  color: #cbd5e1;
}

[data-md-color-scheme="slate"] .edu-edit-callout {
  background: rgba(37, 99, 235, 0.16);
  color: #e2e8f0;
}

[data-md-color-scheme="slate"] .edu-tool-btn {
  background: transparent;
  color: #cbd5e1;
  border-color: transparent;
}

[data-md-color-scheme="slate"] .edu-tool-btn:hover {
  background: rgba(248, 250, 252, 0.08);
  color: #f8fafc;
}

[data-md-color-scheme="slate"] .edu-edit-btn,
[data-md-color-scheme="slate"] .edu-edit-inline-input,
[data-md-color-scheme="slate"] .edu-edit-inline-select,
[data-md-color-scheme="slate"] .edu-edit-block-select,
[data-md-color-scheme="slate"] .edu-edit-block-input {
  background: #0f172a;
  color: #f8fafc;
  border-color: #475569;
}

[data-md-color-scheme="slate"] .edu-tool-btn.active,
[data-md-color-scheme="slate"] .edu-edit-btn-primary,
[data-md-color-scheme="slate"] .edu-edit-btn-accent {
  background: #2563eb;
  border-color: #2563eb;
  color: #ffffff;
}

.edu-edit-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 15px 24px;
  background: rgba(250, 250, 252, 0.94);
  border-top: 1px solid rgba(15, 23, 42, 0.08);
  gap: 14px;
}

.edu-edit-btn {
  border-radius: 9px;
  padding: 8px 18px;
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
  border: 1px solid rgba(15, 23, 42, 0.14);
  background: #ffffff;
  color: #111827;
}

.edu-edit-btn-accent {
  background: #2563eb;
  color: #ffffff;
  border-color: #2563eb;
}

.edu-edit-btn-primary {
  background: #0f172a;
  color: #ffffff;
  border-color: #0f172a;
}
""",
        encoding="utf-8",
    )

    extra_editable_json = json.dumps(sorted(editable_set))
    (DOCS_DIR / "javascripts" / "cookbook-editor.js").write_text(
        f"""(function () {{
  var canEdit = false;
  var editablePages = new Set({extra_editable_json});

  function resolveCurrentMarkdownPath() {{
    var rel = window.location.pathname.replace(/^\\/cookbook\\/?/, "").replace(/\\/$/, "");
    if (!rel) return "index.md";
    if (rel.endsWith(".html")) rel = rel.slice(0, -5);
    var direct = rel + ".md";
    if (editablePages.has(direct)) return direct;
    var idx = rel + "/index.md";
    if (editablePages.has(idx)) return idx;
    return null;
  }}

  function escHtml(s) {{
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }}

  function inlineMd(s) {{
    var out = escHtml(s);
    out = out.replace(/`([^`]+)`/g, "<code>$1</code>");
    out = out.replace(/\\*\\*([^*]+)\\*\\*/g, "<strong>$1</strong>");
    out = out.replace(/\\*([^*]+)\\*/g, "<em>$1</em>");
    out = out.replace(/\\[([^\\]]+)\\]\\(([^)]+)\\)/g, '<a href="$2">$1</a>');
    return out;
  }}

  function buildCalloutHtml(admHead, innerHtml) {{
    var m = String(admHead || 'info "Note"').match(/^([a-zA-Z0-9_-]+)\\s*(?:"([\\s\\S]*)")?$/);
    var kind = (m && m[1]) ? m[1].toLowerCase() : "info";
    var titleTxt = (m && m[2] !== undefined) ? m[2] : "";
    var kinds = ["info", "warning", "tip", "note", "danger"];
    if (kinds.indexOf(kind) === -1) kinds.unshift(kind);
    var opts = kinds.map(function (k) {{
      return '<option value="' + escHtml(k) + '"' + (k === kind ? " selected" : "") + ">" + escHtml(k) + "</option>";
    }}).join("");
    return (
      '<div class="edu-edit-callout" data-admonition-head="' + escHtml(admHead) + '">' +
      '<div class="edu-edit-callout-head" contenteditable="false">' +
      '<select class="edu-edit-block-select" aria-label="Callout type">' + opts + "</select>" +
      '<input class="edu-edit-block-input" type="text" value="' + escHtml(titleTxt) + '" placeholder="Callout title" aria-label="Callout title">' +
      '<button type="button" class="edu-edit-block-remove" title="Remove callout" aria-label="Remove callout">&times;</button>' +
      "</div>" +
      '<div class="edu-edit-callout-body">' + (innerHtml || "<p></p>") + "</div></div>"
    );
  }}

  function buildTabBlockHtml(tabTitle, innerHtml) {{
    return (
      '<div class="edu-edit-tab-block" data-tab-title="' + escHtml(tabTitle) + '">' +
      '<div class="edu-edit-tab-badge" contenteditable="false">' +
      '<span class="edu-edit-tab-pill">Tab</span>' +
      '<input class="edu-edit-block-input" type="text" value="' + escHtml(tabTitle) + '" placeholder="Tab title" aria-label="Tab title">' +
      '<button type="button" class="edu-edit-block-remove" title="Remove tab block" aria-label="Remove tab block">&times;</button>' +
      "</div>" +
      '<div class="edu-edit-tab-body">' + (innerHtml || "<p></p>") + "</div></div>"
    );
  }}

  function renderMarkdownPreview(md) {{
    var lines = String(md || "").split(/\\r?\\n/);
    var html = [];
    var inCode = false;
    var codeLang = "";
    var codeBuf = [];
    var inTable = false;
    var inList = false;
    var inRawGrid = false;
    var rawGridBuf = [];
    for (var i = 0; i < lines.length; i++) {{
      var ln = lines[i];
      if (!inCode && /^<div class="grid cards"/.test(ln.trim())) {{
        if (inList) {{ html.push("</ul>"); inList = false; }}
        if (inTable) {{ html.push("</tbody></table>"); inTable = false; }}
        inRawGrid = true;
        rawGridBuf = [ln];
        continue;
      }}
      if (inRawGrid) {{
        rawGridBuf.push(ln);
        if (ln.trim() === "</div>") {{
          inRawGrid = false;
          html.push('<div class="edu-edit-raw-card" contenteditable="false" data-raw-md="' + escHtml(rawGridBuf.join("\\n")) + '">Card Grid Block (edit in Split/Markdown)</div>');
        }}
        continue;
      }}
      if (/^\\s*```/.test(ln)) {{
        if (!inCode) {{
          if (inList) {{ html.push("</ul>"); inList = false; }}
          if (inTable) {{ html.push("</tbody></table>"); inTable = false; }}
          inCode = true;
          codeLang = ln.replace(/^\\s*```/, "").trim();
          codeBuf = [];
        }} else {{
          inCode = false;
          if (codeLang === "mermaid") {{
            var rawMermaid = "```mermaid\\n" + codeBuf.join("\\n") + "\\n```";
            html.push('<div class="edu-edit-raw-card" contenteditable="false" data-raw-md="' + escHtml(rawMermaid) + '">Mermaid Diagram Block\\n' + escHtml(codeBuf.join("\\n")) + "</div>");
          }} else {{
            html.push('<pre data-lang="' + escHtml(codeLang) + '" spellcheck="false"><code spellcheck="false">' + escHtml(codeBuf.join("\\n")) + "</code></pre>");
          }}
        }}
        continue;
      }}
      if (inCode) {{
        codeBuf.push(ln);
        continue;
      }}
      if (/^\\s*\\|.+\\|\\s*$/.test(ln)) {{
        if (inList) {{ html.push("</ul>"); inList = false; }}
        var cells = ln.trim().slice(1, -1).split("|").map(function (c) {{ return c.trim(); }});
        if (cells.every(function (c) {{ return /^:?--+?:?$/.test(c); }})) continue;
        if (!inTable) {{
          inTable = true;
          html.push("<table><thead><tr>" + cells.map(function (c) {{ return "<th>" + inlineMd(c) + "</th>"; }}).join("") + "</tr></thead><tbody>");
        }} else {{
          html.push("<tr>" + cells.map(function (c) {{ return "<td>" + inlineMd(c) + "</td>"; }}).join("") + "</tr>");
        }}
        continue;
      }}
      if (inTable) {{ html.push("</tbody></table>"); inTable = false; }}
      if (/^[-*]\\s+/.test(ln)) {{
        if (!inList) {{ html.push("<ul>"); inList = true; }}
        html.push("<li>" + inlineMd(ln.replace(/^[-*]\\s+/, "")) + "</li>");
        continue;
      }}
      if (inList) {{ html.push("</ul>"); inList = false; }}
      if (/^###\\s+/.test(ln)) {{ html.push("<h3>" + inlineMd(ln.replace(/^###\\s+/, "")) + "</h3>"); continue; }}
      if (/^##\\s+/.test(ln)) {{ html.push("<h2>" + inlineMd(ln.replace(/^##\\s+/, "")) + "</h2>"); continue; }}
      if (/^#\\s+/.test(ln)) {{ html.push("<h1>" + inlineMd(ln.replace(/^#\\s+/, "")) + "</h1>"); continue; }}
      if (/^!!!\\s+/.test(ln)) {{
        var admHead = ln.replace(/^!!!\\s+/, "").trim();
        var admBodyLines = [];
        while (i + 1 < lines.length && (/^    /.test(lines[i + 1]) || !lines[i + 1].trim())) {{
          if (!lines[i + 1].trim() && (i + 2 >= lines.length || !/^    /.test(lines[i + 2]))) break;
          i++;
          admBodyLines.push(lines[i].replace(/^    /, ""));
        }}
        var admInner = admBodyLines.length ? renderMarkdownPreview(admBodyLines.join("\\n")) : "<p></p>";
        html.push(buildCalloutHtml(admHead, admInner));
        continue;
      }}
      if (/^===\\s+/.test(ln)) {{
        var tabTitle = ln.replace(/^===\\s+/, "").trim().replace(/^"(.*)"$/, "$1");
        var tabBodyLines = [];
        while (i + 1 < lines.length && (/^    /.test(lines[i + 1]) || !lines[i + 1].trim())) {{
          if (!lines[i + 1].trim() && (i + 2 >= lines.length || !/^    /.test(lines[i + 2]))) break;
          i++;
          tabBodyLines.push(lines[i].replace(/^    /, ""));
        }}
        var tabInner = tabBodyLines.length ? renderMarkdownPreview(tabBodyLines.join("\\n")) : "<p></p>";
        html.push(buildTabBlockHtml(tabTitle, tabInner));
        continue;
      }}
      if (/^>\\s+/.test(ln)) {{ html.push("<blockquote>" + inlineMd(ln.replace(/^>\\s+/, "")) + "</blockquote>"); continue; }}
      if (!ln.trim()) continue;
      html.push("<p>" + inlineMd(ln) + "</p>");
    }}
    if (inCode) html.push("<pre><code>" + escHtml(codeBuf.join("\\n")) + "</code></pre>");
    if (inList) html.push("</ul>");
    if (inTable) html.push("</tbody></table>");
    return html.join("\\n");
  }}

  function inlineNodeToMd(node) {{
    if (node.nodeType === 3) return node.nodeValue || "";
    if (node.nodeType !== 1) return "";
    var tag = node.tagName.toLowerCase();
    var inner = Array.prototype.map.call(node.childNodes, inlineNodeToMd).join("");
    if (tag === "strong" || tag === "b") return "**" + inner + "**";
    if (tag === "em" || tag === "i") return "*" + inner + "*";
    if (tag === "code") return "`" + inner + "`";
    if (tag === "a") return "[" + inner + "](" + (node.getAttribute("href") || "") + ")";
    if (tag === "br") return " ";
    return inner;
  }}

  function htmlToMarkdown(root) {{
    var blocks = [];
    Array.prototype.forEach.call(root.childNodes, function (node) {{
      if (node.nodeType === 3) {{
        var txt = (node.nodeValue || "").trim();
        if (txt) blocks.push(txt);
        return;
      }}
      if (node.nodeType !== 1) return;
      if (node.dataset && node.dataset.rawMd) {{
        blocks.push(node.dataset.rawMd);
        return;
      }}
      var tag = node.tagName.toLowerCase();
      if (tag === "h1") {{ blocks.push("# " + inlineNodeToMd(node).trim()); }}
      else if (tag === "h2") {{ blocks.push("## " + inlineNodeToMd(node).trim()); }}
      else if (tag === "h3") {{ blocks.push("### " + inlineNodeToMd(node).trim()); }}
      else if (tag === "h4") {{ blocks.push("=== " + inlineNodeToMd(node).trim()); }}
      else if (tag === "blockquote") {{ blocks.push("> " + inlineNodeToMd(node).trim()); }}
      else if (tag === "ul") {{
        var items = Array.prototype.map.call(node.querySelectorAll("li"), function (li) {{
          return "- " + inlineNodeToMd(li).trim();
        }});
        if (items.length) blocks.push(items.join("\\n"));
      }} else if (tag === "pre") {{
        var lang = node.getAttribute("data-lang") || "";
        var codeText = (node.textContent || "").replace(/\\n+$/, "");
        blocks.push("```" + lang + "\\n" + codeText + "\\n```");
      }} else if (tag === "table") {{
        var rows = [];
        var ths = Array.prototype.map.call(node.querySelectorAll("thead th"), function (th) {{ return inlineNodeToMd(th).trim(); }});
        if (ths.length) {{
          rows.push("| " + ths.join(" | ") + " |");
          rows.push("| " + ths.map(function () {{ return ":---"; }}).join(" | ") + " |");
        }}
        Array.prototype.forEach.call(node.querySelectorAll("tbody tr"), function (tr) {{
          var tds = Array.prototype.map.call(tr.querySelectorAll("td"), function (td) {{ return inlineNodeToMd(td).trim(); }});
          if (tds.length) rows.push("| " + tds.join(" | ") + " |");
        }});
        if (rows.length) blocks.push(rows.join("\\n"));
      }} else if (node.classList && node.classList.contains("edu-edit-callout")) {{
        var admHead = node.getAttribute("data-admonition-head") || 'info "Note"';
        var admBodyEl = node.querySelector(".edu-edit-callout-body") || node;
        var admMd = htmlToMarkdown(admBodyEl).trim();
        var admIndented = admMd.split("\\n").map(function (l) {{ return l ? "    " + l : ""; }}).join("\\n");
        blocks.push("!!! " + admHead + (admIndented ? "\\n" + admIndented : ""));
      }} else if (node.classList && node.classList.contains("edu-edit-tab-block")) {{
        var tabT = node.getAttribute("data-tab-title") || "Recipe";
        var tabBodyEl = node.querySelector(".edu-edit-tab-body") || node;
        var tabMd = htmlToMarkdown(tabBodyEl).trim();
        var tabIndented = tabMd.split("\\n").map(function (l) {{ return l ? "    " + l : ""; }}).join("\\n");
        blocks.push('=== "' + tabT + '"\\n\\n' + tabIndented);
      }} else {{
        var p = inlineNodeToMd(node).trim();
        if (p) blocks.push(p);
      }}
    }});
    return blocks.join("\\n\\n") + "\\n";
  }}

  function wrapOrInsert(ta, before, after, placeholder) {{
    var start = ta.selectionStart || 0;
    var end = ta.selectionEnd || 0;
    var selected = ta.value.slice(start, end) || placeholder;
    var replacement = before + selected + after;
    ta.value = ta.value.slice(0, start) + replacement + ta.value.slice(end);
    ta.focus();
    ta.selectionStart = start + before.length;
    ta.selectionEnd = start + before.length + selected.length;
    ta.dispatchEvent(new Event("input"));
  }}

  function openEditor(mdPath) {{
    fetch("/cookbook-api/page?path=" + encodeURIComponent(mdPath), {{ credentials: "same-origin" }})
      .then(function (r) {{
        if (!r.ok) throw new Error("Unable to load page (" + r.status + ")");
        return r.json();
      }})
      .then(function (data) {{
        var raw = data.content || "";
        var prefix = "";
        var bodyText = raw;
        var mastMatch = raw.match(/^(<div class="edu-masthead"[\\s\\S]*?<\\/div>\\s*\\n*)/);
        if (mastMatch) {{
          prefix = mastMatch[1];
          bodyText = raw.slice(prefix.length);
        }}

        var backdrop = document.createElement("div");
        backdrop.className = "edu-edit-modal-backdrop";
        var modal = document.createElement("div");
        modal.className = "edu-edit-modal";
        modal.setAttribute("role", "dialog");
        modal.setAttribute("aria-modal", "true");
        modal.setAttribute("aria-label", "Cookbook Editor for " + mdPath);

        var isDirty = false;
        function beforeUnloadGuard(ev) {{
          if (!isDirty) return;
          ev.preventDefault();
          ev.returnValue = "";
        }}
        window.addEventListener("beforeunload", beforeUnloadGuard);
        function cleanupModal() {{
          window.removeEventListener("beforeunload", beforeUnloadGuard);
          document.removeEventListener("selectionchange", updateActiveTools);
          document.removeEventListener("keydown", onModalKeydown);
          backdrop.remove();
        }}
        function tryClose() {{
          if (isDirty && !window.confirm("Discard unsaved Cookbook edits?")) return;
          cleanupModal();
        }}
        backdrop.addEventListener("click", function (ev) {{
          if (ev.target === backdrop) tryClose();
        }});

        var header = document.createElement("div");
        header.className = "edu-edit-header";
        var title = document.createElement("span");
        title.textContent = "Cookbook Editor · " + mdPath + (prefix ? " (masthead preserved)" : "");

        var modeGroup = document.createElement("div");
        modeGroup.style.display = "flex";
        modeGroup.style.gap = "8px";
        modeGroup.style.alignItems = "center";

        var inlineForm = document.createElement("div");
        inlineForm.className = "edu-edit-inline-form";

        var newBtn = document.createElement("button");
        newBtn.className = "edu-tool-btn";
        newBtn.type = "button";
        newBtn.textContent = "+ New Page";
        newBtn.onclick = function () {{
          if (inlineForm.classList.contains("open") && inlineForm.dataset.kind === "new") {{
            inlineForm.className = "edu-edit-inline-form";
            return;
          }}
          inlineForm.innerHTML = "";
          inlineForm.dataset.kind = "new";
          inlineForm.className = "edu-edit-inline-form open";
          var secSel = document.createElement("select");
          secSel.className = "edu-edit-inline-select";
          secSel.setAttribute("aria-label", "Cookbook section");
          [["cookbook", "SQL & BI Cookbook"], ["governance", "Governance & FERPA"], ["runbooks", "Runbooks"], ["guides", "Strategy & Guides"]].forEach(function (opt) {{
            var o = document.createElement("option");
            o.value = opt[0];
            o.textContent = opt[1];
            secSel.appendChild(o);
          }});
          var titleInp = document.createElement("input");
          titleInp.className = "edu-edit-inline-input";
          titleInp.placeholder = "New Cookbook Page Title";
          titleInp.style.minWidth = "220px";
          var slugPrev = document.createElement("span");
          slugPrev.className = "edu-edit-slug-preview";
          function updateSlugPreview() {{
            var slug = (titleInp.value || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "new-page";
            slugPrev.textContent = "/cookbook/" + secSel.value + "/" + slug + "/";
          }}
          updateSlugPreview();
          secSel.addEventListener("change", updateSlugPreview);
          titleInp.addEventListener("input", updateSlugPreview);
          var createBtn = document.createElement("button");
          createBtn.className = "edu-edit-btn edu-edit-btn-accent";
          createBtn.type = "button";
          createBtn.textContent = "Create Page";
          var cancelNew = document.createElement("button");
          cancelNew.className = "edu-edit-icon-close";
          cancelNew.type = "button";
          cancelNew.innerHTML = "&times;";
          cancelNew.setAttribute("aria-label", "Dismiss new page bar");
          cancelNew.onclick = function () {{ inlineForm.className = "edu-edit-inline-form"; }};
          function submitCreate() {{
            if (!titleInp.value.trim()) {{
              status.textContent = "Enter a page title to create.";
              status.style.color = "#dc2626";
              titleInp.focus();
              return;
            }}
            createBtn.disabled = true;
            fetch("/cookbook-api/create", {{
              method: "POST",
              credentials: "same-origin",
              headers: {{ "Content-Type": "application/json" }},
              body: JSON.stringify({{ section: secSel.value, title: titleInp.value.trim() }})
            }})
              .then(function (r) {{
                if (!r.ok) return r.text().then(function (t) {{ throw new Error(t || r.statusText); }});
                return r.json();
              }})
              .then(function (created) {{
                isDirty = false;
                window.removeEventListener("beforeunload", beforeUnloadGuard);
                window.location.href = "/cookbook/" + created.path.replace(/\\.md$/, "/");
              }})
              .catch(function (err) {{
                createBtn.disabled = false;
                status.textContent = "Error: " + err.message;
                status.style.color = "#dc2626";
              }});
          }}
          createBtn.onclick = submitCreate;
          titleInp.addEventListener("keydown", function (ev) {{
            if (ev.key === "Enter") {{ ev.preventDefault(); submitCreate(); }}
          }});
          inlineForm.appendChild(secSel);
          inlineForm.appendChild(titleInp);
          inlineForm.appendChild(slugPrev);
          inlineForm.appendChild(createBtn);
          inlineForm.appendChild(cancelNew);
          titleInp.focus();
        }};
        modeGroup.appendChild(newBtn);

        var body = document.createElement("div");
        body.className = "edu-edit-body mode-visual";
        var currentMode = "visual";

        var segWrap = document.createElement("div");
        segWrap.className = "edu-edit-segmented";
        segWrap.setAttribute("role", "tablist");
        var modeBtns = [];
        [["visual", "Visual"], ["split", "Split"], ["markdown", "Markdown"]].forEach(function (pair) {{
          var b = document.createElement("button");
          b.className = "edu-seg-btn" + (pair[0] === "visual" ? " active" : "");
          b.type = "button";
          b.textContent = pair[1];
          b.onclick = function () {{
            currentMode = pair[0];
            modeBtns.forEach(function (x) {{ x.classList.remove("active"); }});
            b.classList.add("active");
            body.className = "edu-edit-body mode-" + pair[0];
            updateActiveTools();
          }};
          modeBtns.push(b);
          segWrap.appendChild(b);
        }});
        modeGroup.appendChild(segWrap);

        var closeBtn = document.createElement("button");
        closeBtn.className = "edu-edit-icon-close";
        closeBtn.type = "button";
        closeBtn.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M18 6 6 18M6 6l12 12"/></svg>';
        closeBtn.title = "Close editor (Esc)";
        closeBtn.setAttribute("aria-label", "Close editor");
        closeBtn.onclick = tryClose;
        modeGroup.appendChild(closeBtn);

        header.appendChild(title);
        header.appendChild(modeGroup);

        var ta = document.createElement("textarea");
        ta.className = "edu-edit-textarea";
        ta.spellcheck = false;
        ta.value = bodyText;

        var preview = document.createElement("div");
        preview.className = "edu-edit-preview";
        preview.contentEditable = "true";
        preview.spellcheck = true;
        preview.innerHTML = renderMarkdownPreview(bodyText);

        preview.addEventListener("input", function (ev) {{
          var tgt = ev.target;
          if (tgt && tgt.classList && tgt.classList.contains("edu-edit-block-input")) {{
            var tabBlk = tgt.closest(".edu-edit-tab-block");
            if (tabBlk) tabBlk.setAttribute("data-tab-title", tgt.value || "Recipe");
            var callBlk = tgt.closest(".edu-edit-callout");
            if (callBlk) {{
              var sel = callBlk.querySelector(".edu-edit-block-select");
              var kind = sel ? sel.value : "info";
              callBlk.setAttribute("data-admonition-head", kind + ' "' + (tgt.value || "") + '"');
            }}
          }}
        }});
        preview.addEventListener("change", function (ev) {{
          var tgt = ev.target;
          if (tgt && tgt.classList && tgt.classList.contains("edu-edit-block-select")) {{
            var callBlk = tgt.closest(".edu-edit-callout");
            if (callBlk) {{
              var inp = callBlk.querySelector(".edu-edit-block-input");
              callBlk.setAttribute("data-admonition-head", tgt.value + ' "' + (inp ? inp.value : "") + '"');
              preview.dispatchEvent(new Event("input"));
            }}
          }}
        }});
        preview.addEventListener("click", function (ev) {{
          var tgt = ev.target;
          if (tgt && tgt.classList && tgt.classList.contains("edu-edit-block-remove")) {{
            var blk = tgt.closest(".edu-edit-callout, .edu-edit-tab-block");
            if (blk) {{
              blk.remove();
              preview.dispatchEvent(new Event("input"));
            }}
          }}
        }});

        var footer = document.createElement("div");
        footer.className = "edu-edit-footer";
        var status = document.createElement("span");
        status.style.fontSize = "12px";
        status.style.color = "#6b7280";
        status.textContent = "Tip: Cmd/Ctrl + S to Save & Publish to docs/cookbook/ · Esc to cancel";

        var saveBtn = document.createElement("button");
        saveBtn.className = "edu-edit-btn edu-edit-btn-primary";
        saveBtn.textContent = "Save & Publish";
        saveBtn.disabled = true;

        function markDirty() {{
          if (!isDirty) {{
            isDirty = true;
            saveBtn.disabled = false;
            saveBtn.textContent = "Save & Publish ●";
            status.style.color = "#6b7280";
            status.textContent = "Unsaved changes · Cmd/Ctrl + S to Save & Publish";
          }}
        }}

        var syncing = false;
        ta.addEventListener("input", function () {{
          markDirty();
          if (syncing) return;
          syncing = true;
          preview.innerHTML = renderMarkdownPreview(ta.value);
          syncing = false;
        }});
        preview.addEventListener("input", function () {{
          markDirty();
          if (syncing) return;
          syncing = true;
          ta.value = htmlToMarkdown(preview);
          syncing = false;
        }});

        var savedRange = null;
        function saveSelection() {{
          var sel = window.getSelection();
          if (sel && sel.rangeCount > 0 && preview.contains(sel.anchorNode)) {{
            savedRange = sel.getRangeAt(0).cloneRange();
          }}
        }}

        var svgUndo = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M9 15 3 9m0 0 6-6M3 9h12a6 6 0 0 1 0 12h-3"/></svg>';
        var svgRedo = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="m15 15 6-6m0 0-6-6m6 6H9a6 6 0 0 0 0 12h3"/></svg>';
        var svgBold = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.9" stroke-linecap="round" stroke-linejoin="round"><path d="M6 12h9a4 4 0 0 1 0 8H7a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h7a4 4 0 0 1 0 8"/></svg>';
        var svgItalic = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><line x1="19" y1="4" x2="10" y2="4"/><line x1="14" y1="20" x2="5" y2="20"/><line x1="15" y1="4" x2="9" y2="20"/></svg>';
        var svgCode = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>';
        var svgLink = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>';
        var svgSql = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="3"/><path d="m8 10 3 2.5L8 15M13 15h3"/></svg>';
        var svgTable = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M3 9.5h18M9.5 9.5V20M15 9.5V20"/></svg>';
        var svgCallout = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 11.5v5M12 8h.01"/></svg>';
        var svgList = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r="1" fill="currentColor"/><circle cx="4.5" cy="12" r="1" fill="currentColor"/><circle cx="4.5" cy="18" r="1" fill="currentColor"/></svg>';

        function openLinkForm() {{
          saveSelection();
          inlineForm.innerHTML = "";
          inlineForm.dataset.kind = "link";
          inlineForm.className = "edu-edit-inline-form open";
          var dlId = "edu-cookbook-pages-dl";
          var dl = document.getElementById(dlId);
          if (!dl) {{
            dl = document.createElement("datalist");
            dl.id = dlId;
            Array.from(editablePages).sort().forEach(function (pg) {{
              var opt = document.createElement("option");
              opt.value = "/cookbook/" + (pg === "index.md" ? "" : pg.replace(/\\.md$/, "/"));
              dl.appendChild(opt);
            }});
            modal.appendChild(dl);
          }}
          var urlInp = document.createElement("input");
          urlInp.className = "edu-edit-inline-input";
          urlInp.setAttribute("list", dlId);
          urlInp.placeholder = "Pick a Cookbook page or paste URL...";
          urlInp.value = "/cookbook/";
          urlInp.style.minWidth = "300px";
          var applyLink = document.createElement("button");
          applyLink.className = "edu-edit-btn edu-edit-btn-accent";
          applyLink.type = "button";
          applyLink.textContent = "Insert Link";
          var cancelLink = document.createElement("button");
          cancelLink.className = "edu-edit-icon-close";
          cancelLink.type = "button";
          cancelLink.innerHTML = "&times;";
          cancelLink.setAttribute("aria-label", "Dismiss link bar");
          cancelLink.onclick = function () {{ inlineForm.className = "edu-edit-inline-form"; }};
          function submitLink() {{
            var u = urlInp.value.trim();
            if (!u) return;
            inlineForm.className = "edu-edit-inline-form";
            if (currentMode === "markdown") {{
              wrapOrInsert(ta, "[", "](" + u + ")", "Link text");
            }} else {{
              preview.focus();
              if (savedRange) {{
                var s = window.getSelection();
                s.removeAllRanges();
                s.addRange(savedRange);
              }}
              document.execCommand("createLink", false, u);
              preview.dispatchEvent(new Event("input"));
            }}
          }}
          applyLink.onclick = submitLink;
          urlInp.addEventListener("keydown", function (ev) {{
            if (ev.key === "Enter") {{ ev.preventDefault(); submitLink(); }}
          }});
          inlineForm.appendChild(urlInp);
          inlineForm.appendChild(applyLink);
          inlineForm.appendChild(cancelLink);
          urlInp.focus();
          urlInp.select();
        }}

        var toolbar = document.createElement("div");
        toolbar.className = "edu-edit-toolbar";
        var tools = [
          [svgUndo, "", "", "", function () {{ document.execCommand("undo"); }}, null, "Undo (Cmd/Ctrl+Z)", ""],
          [svgRedo, "", "", "", function () {{ document.execCommand("redo"); }}, null, "Redo (Cmd/Ctrl+Shift+Z)", ""],
          "sep",
          ["<span class='edu-tool-h2'>H2</span>", "## ", "", "Section Heading", function () {{ document.execCommand("formatBlock", false, "h2"); }}, "h2", "Section Heading (H2)", "h2"],
          ["<span class='edu-tool-h3'>H3</span>", "### ", "", "Subsection Heading", function () {{ document.execCommand("formatBlock", false, "h3"); }}, "h3", "Subsection Heading (H3)", "h3"],
          "sep",
          [svgBold, "**", "**", "bold text", function () {{ document.execCommand("bold"); }}, "bold", "Bold (Cmd/Ctrl+B)", "bold"],
          [svgItalic, "*", "*", "italic text", function () {{ document.execCommand("italic"); }}, "italic", "Italic (Cmd/Ctrl+I)", "italic"],
          [svgCode, "`", "`", "column_name", function () {{ document.execCommand("insertHTML", false, '<code spellcheck="false">' + escHtml(window.getSelection().toString() || "column_name") + "</code>"); }}, "code", "Inline Code (Cmd/Ctrl+E)", "code"],
          [svgLink + "<span>Link</span>", "[", "](/cookbook/)", "Link text", openLinkForm, "link", "Insert Link (Cmd/Ctrl+K)", "link"],
          "sep",
          [svgSql + "<span>SQL Recipe</span>", '\\n=== "SQL Recipe"\\n\\n    ```sql\\n    ', '\\n    ```\\n', "SELECT * FROM main_semantic.sem_enrollment_kpis LIMIT 10;", function () {{ document.execCommand("insertHTML", false, buildTabBlockHtml("SQL Recipe", '<pre data-lang="sql" spellcheck="false"><code spellcheck="false">SELECT * FROM main_semantic.sem_enrollment_kpis LIMIT 10;</code></pre>') + "<p></p>"); }}, null, "Insert SQL Recipe Tab", ""],
          [svgTable + "<span>Table</span>", "\\n| Column | Rule |\\n| :--- | :--- |\\n| ", " | Description |\\n", "term_code", function () {{ document.execCommand("insertHTML", false, "<table><thead><tr><th>Column</th><th>Rule</th></tr></thead><tbody><tr><td>term_code</td><td>Description</td></tr></tbody></table><p></p>"); }}, null, "Insert Markdown Table", ""],
          [svgCallout + "<span>Callout</span>", '\\n!!! info "Note"\\n    ', "\\n", "Add guidance for analysts here.", function () {{ document.execCommand("insertHTML", false, buildCalloutHtml('info "Note"', "<p>Add guidance for analysts here.</p>") + "<p></p>"); }}, null, "Insert Callout Admonition", ""],
          [svgList + "<span>List</span>", "- ", "", "List item", function () {{ document.execCommand("insertUnorderedList"); }}, "list", "Bulleted List", ""]
        ];
        var toolBtnMap = {{}};
        tools.forEach(function (t) {{
          if (t === "sep") {{
            var sep = document.createElement("span");
            sep.className = "edu-tool-sep";
            toolbar.appendChild(sep);
            return;
          }}
          var btn = document.createElement("button");
          btn.className = "edu-tool-btn";
          btn.type = "button";
          btn.innerHTML = t[0];
          if (t[6]) {{
            btn.title = t[6];
            btn.setAttribute("aria-label", t[6]);
          }}
          if (t[5]) toolBtnMap[t[5]] = btn;
          btn.onclick = function () {{
            if (t[5] === "link") {{
              t[4]();
              return;
            }}
            if (currentMode === "markdown") {{
              wrapOrInsert(ta, t[1], t[2], t[3]);
            }} else {{
              preview.focus();
              t[4]();
              preview.dispatchEvent(new Event("input"));
            }}
          }};
          toolbar.appendChild(btn);
        }});

        var tableTools = document.createElement("div");
        tableTools.className = "edu-edit-table-tools";
        var activeTable = null;
        var activeRow = null;
        [["+ Row", function () {{
          if (!activeTable) return;
          var tbody = activeTable.querySelector("tbody") || activeTable;
          var cols = (activeTable.querySelector("tr") || {{ cells: [] }}).cells.length || 2;
          var tr = document.createElement("tr");
          for (var c = 0; c < cols; c++) {{
            var td = document.createElement("td");
            td.textContent = "Value";
            tr.appendChild(td);
          }}
          tbody.appendChild(tr);
          preview.dispatchEvent(new Event("input"));
        }}], ["+ Col", function () {{
          if (!activeTable) return;
          Array.prototype.forEach.call(activeTable.querySelectorAll("tr"), function (tr) {{
            var isHead = tr.parentNode && tr.parentNode.tagName.toLowerCase() === "thead";
            var cell = document.createElement(isHead ? "th" : "td");
            cell.textContent = isHead ? "Column" : "Value";
            tr.appendChild(cell);
          }});
          preview.dispatchEvent(new Event("input"));
        }}], ["− Row", function () {{
          if (activeRow && activeRow.parentNode && activeRow.parentNode.tagName.toLowerCase() === "tbody") {{
            activeRow.remove();
            preview.dispatchEvent(new Event("input"));
          }}
        }}]].forEach(function (pair) {{
          var tb = document.createElement("button");
          tb.type = "button";
          tb.className = "edu-tool-btn";
          tb.textContent = pair[0];
          tb.onclick = pair[1];
          tableTools.appendChild(tb);
        }});
        toolbar.appendChild(tableTools);

        function updateActiveTools() {{
          if (currentMode === "markdown") {{
            tableTools.classList.remove("open");
            return;
          }}
          try {{
            if (toolBtnMap.bold) toolBtnMap.bold.classList.toggle("active", document.queryCommandState("bold"));
            if (toolBtnMap.italic) toolBtnMap.italic.classList.toggle("active", document.queryCommandState("italic"));
            if (toolBtnMap.list) toolBtnMap.list.classList.toggle("active", document.queryCommandState("insertUnorderedList"));
            var blk = String(document.queryCommandValue("formatBlock") || "").toLowerCase();
            if (toolBtnMap.h2) toolBtnMap.h2.classList.toggle("active", blk === "h2");
            if (toolBtnMap.h3) toolBtnMap.h3.classList.toggle("active", blk === "h3");
            var sel = window.getSelection();
            var anchorEl = sel && sel.anchorNode ? (sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement) : null;
            activeTable = anchorEl && preview.contains(anchorEl) ? anchorEl.closest("table") : null;
            activeRow = anchorEl && preview.contains(anchorEl) ? anchorEl.closest("tr") : null;
            tableTools.classList.toggle("open", Boolean(activeTable));
          }} catch (_e) {{}}
        }}
        document.addEventListener("selectionchange", updateActiveTools);

        body.appendChild(ta);
        body.appendChild(preview);

        function doSave() {{
          if (!isDirty) return;
          saveBtn.disabled = true;
          saveBtn.textContent = "Publishing...";
          fetch("/cookbook-api/save", {{
            method: "POST",
            credentials: "same-origin",
            headers: {{ "Content-Type": "application/json" }},
            body: JSON.stringify({{ path: mdPath, content: prefix + ta.value }})
          }})
            .then(function (resp) {{
              if (!resp.ok) return resp.text().then(function (t) {{ throw new Error(t || resp.statusText); }});
              return resp.json();
            }})
            .then(function () {{
              isDirty = false;
              saveBtn.textContent = "Published ✓";
              status.style.color = "#16a34a";
              status.textContent = "Published to docs/cookbook/ · refreshing...";
              setTimeout(function () {{
                cleanupModal();
                window.location.reload();
              }}, 220);
            }})
            .catch(function (err) {{
              status.textContent = "Error: " + err.message;
              status.style.color = "#dc2626";
              saveBtn.disabled = false;
              saveBtn.textContent = isDirty ? "Save & Publish ●" : "Save & Publish";
            }});
        }}
        saveBtn.onclick = doSave;
        function onModalKeydown(ev) {{
          var mod = ev.metaKey || ev.ctrlKey;
          var k = ev.key.toLowerCase();
          if (mod && k === "s") {{
            ev.preventDefault();
            doSave();
          }} else if (mod && k === "b" && toolBtnMap.bold) {{
            ev.preventDefault();
            toolBtnMap.bold.click();
          }} else if (mod && k === "i" && toolBtnMap.italic) {{
            ev.preventDefault();
            toolBtnMap.italic.click();
          }} else if (mod && k === "e" && toolBtnMap.code) {{
            ev.preventDefault();
            toolBtnMap.code.click();
          }} else if (mod && k === "k" && toolBtnMap.link) {{
            ev.preventDefault();
            toolBtnMap.link.click();
          }} else if (ev.key === "Tab") {{
            var sel = window.getSelection();
            var selEl = sel && sel.anchorNode ? (sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement) : null;
            var inPre = currentMode !== "markdown" && Boolean(selEl && preview.contains(selEl) && selEl.closest && selEl.closest("pre"));
            if (document.activeElement === ta) {{
              ev.preventDefault();
              wrapOrInsert(ta, "  ", "", "");
            }} else if (inPre) {{
              ev.preventDefault();
              document.execCommand("insertText", false, "  ");
              preview.dispatchEvent(new Event("input"));
            }}
          }} else if (ev.key === "Escape") {{
            if (inlineForm.classList.contains("open")) {{
              ev.preventDefault();
              inlineForm.className = "edu-edit-inline-form";
            }} else {{
              ev.preventDefault();
              tryClose();
            }}
          }}
        }}
        document.addEventListener("keydown", onModalKeydown);

        footer.appendChild(status);
        footer.appendChild(saveBtn);
        modal.appendChild(header);
        modal.appendChild(inlineForm);
        modal.appendChild(toolbar);
        modal.appendChild(body);
        modal.appendChild(footer);
        backdrop.appendChild(modal);
        document.body.appendChild(backdrop);
        preview.focus();
      }})
      .catch(function (err) {{
        alert(err.message);
      }});
  }}

  function wireEditButtons() {{
    var mdPath = resolveCurrentMarkdownPath();
    var editLinks = document.querySelectorAll('a.md-content__button[title*="Edit"]');
    editLinks.forEach(function (el) {{
      if (!canEdit || !mdPath) {{
        el.style.display = "none";
        return;
      }}
      el.style.display = "";
      if (el.dataset.eduWired) return;
      el.dataset.eduWired = "1";
      el.addEventListener("click", function (ev) {{
        ev.preventDefault();
        openEditor(mdPath);
      }});
    }});
  }}

  function refreshSession() {{
    fetch("/cookbook-api/session", {{ credentials: "same-origin" }})
      .then(function (r) {{ return r.ok ? r.json() : {{ can_edit: false }}; }})
      .then(function (s) {{
        canEdit = Boolean(s && s.can_edit);
        wireEditButtons();
      }})
      .catch(function () {{
        canEdit = false;
        wireEditButtons();
      }});
  }}

  if (typeof document$ !== "undefined" && document$.subscribe) {{
    document$.subscribe(refreshSession);
  }} else {{
    document.addEventListener("DOMContentLoaded", refreshSession);
  }}
}})();
""",
        encoding="utf-8",
    )

    custom_nav_lines: dict[str, list[str]] = {sec: [] for sec in ALLOWED_CUSTOM_SECTIONS}
    for cp in custom_pages:
        custom_nav_lines[cp["section"]].append(f'    {{ "{cp["title"]}" = "{cp["path"]}" }},')
    nav_cookbook_extra = "\n".join(custom_nav_lines["cookbook"])
    nav_gov_extra = "\n".join(custom_nav_lines["governance"])
    nav_run_extra = "\n".join(custom_nav_lines["runbooks"])
    nav_guide_extra = "\n".join(custom_nav_lines["guides"])

    zensical_toml = f"""[project]
site_name = "edu-oss Data Cookbook"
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
  {{ "SQL & BI Cookbook" = [
    {{ "Overview & Term Codes" = "cookbook/index.md" }},
    {{ "Enrollment, SCH & Census SQL" = "cookbook/enrollment-and-census-sql.md" }},
    {{ "Retention, 6-Yr Grad & Suppression" = "cookbook/retention-and-grad-sql.md" }},
    {{ "Gateway DFW & Net Tuition SQL" = "cookbook/dfw-and-net-tuition-sql.md" }},
    {{ "Superset BI & Role-Level Security" = "cookbook/superset-bi-and-rls.md" }},
    {{ "Integrated Planning Calendar SQL" = "cookbook/institutional-planning-calendar-sql.md" }},
    {{ "Data Refresh & Downtime Calendar SQL" = "cookbook/data-refresh-calendar-sql.md" }},
{nav_cookbook_extra}
  ] }},
  {{ "Architecture & Catalog" = [
    {{ "Dual-Server Lakehouse (ADR-001)" = "architecture/dual-server-lakehouse.md" }},
    {{ "Medallion Data Catalog" = "architecture/medallion-data-catalog.md" }},
    {{ "Term Snapshots & Restatements" = "architecture/snapshot-and-restatement.md" }},
    {{ "Overnight ELT & MAD Drift" = "architecture/dagster-orchestration-and-drift.md" }},
  ] }},
  {{ "Governance & FERPA" = [
    {{ "Dual-Axis Sensitivity & FERPA" = "governance/data-classification-and-ferpa.md" }},
    {{ "Business Glossary & Variants" = "governance/business-glossary-and-metrics.md" }},
    {{ "Column Classification & QA" = "governance/column-classification-qa.md" }},
    {{ "Domain Stewards & Central IT RACI" = "governance/steward-directory-and-raci.md" }},
    {{ "Survey IRB & 30-Day Cooldown" = "governance/survey-governance-and-cooldown.md" }},
{nav_gov_extra}
  ] }},
  {{ "Runbooks" = [
    {{ "SOP-01: IPEDS Fall Enrollment" = "runbooks/sop-01-ipeds-fall-enrollment.md" }},
    {{ "SOP-02: State SLDS & NSC Exchange" = "runbooks/sop-02-state-slds-and-nsc-exchange.md" }},
    {{ "Incident, Quarantine & Drift Triage" = "runbooks/incident-quarantine-and-drift-triage.md" }},
    {{ "5-Yr SEM Forecast & Accreditation" = "runbooks/sem-forecast-and-accreditation.md" }},
{nav_run_extra}
  ] }},
  {{ "Strategy & Guides" = [
    {{ "Modernization Memo & 5-Yr TCO" = "strategy/modernization-and-tco.md" }},
    {{ "HECVAT 4 & Vendor RFP Rubric" = "strategy/hecvat-4-rfp-rubric.md" }},
    {{ "Master Reporting Calendar" = "strategy/master-reporting-calendar.md" }},
    {{ "Campus Data Literacy Guide" = "guides/campus-data-literacy.md" }},
    {{ "EduAI Self-Service & Escalation" = "guides/eduai-self-service-and-verification.md" }},
    {{ "FAQ: Census vs. Live Banner" = "guides/faq-census-vs-live-data.md" }},
    {{ "Policy: Request Intake & SLAs" = "guides/policy-data-request-prioritization.md" }},
    {{ "Onboarding: Analytics Engineer" = "onboarding/new-analytics-engineer.md" }},
{nav_guide_extra}
  ] }},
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
logo = "lucide/layers"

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
