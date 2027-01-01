---
brief: Institutional Data Cookbook home covering certified DuckDB SQL recipes, dbt
  Medallion contracts, FERPA governance, and statutory reporting runbooks.
owner: Director of Institutional Research
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: semiannual
rag_eligible: true
---

<div class="edu-masthead" markdown>
<div class="edu-masthead-kicker">INSTITUTIONAL RESEARCH &amp; ANALYTICS &bull; DATA COOKBOOK</div>
<h1>Institutional Data Cookbook</h1>
<p class="edu-masthead-sub">Active institutional knowledge base: Pydantic-validated SOP runbooks driving live Projects and Kanban cycles, governed metric definitions synced across BI and OpenMetadata, certified DuckDB SQL recipes, and a local Ollama hybrid RAG for cited answers.</p>
</div>

## Core Practice Areas

<div class="grid cards" markdown>

-   :lucide-bar-chart-3:{ .lg .middle } **SQL & BI Cookbook**

    ---

    Copy-paste DuckDB SQL recipes for Headcount, SCH, FTFT Retention, Gateway DFW, Net Tuition, and Superset RLS.

    [Open SQL Cookbook](cookbook/index.md) · [Superset BI & RLS](cookbook/superset-bi-and-rls.md)

-   :lucide-workflow:{ .lg .middle } **Architecture & Medallion Catalog**

    ---

    Dual-Server OLTP/OLAP design, dbt `schema.yml` sensitivity matrix, term snapshots, and Dagster `03:30 AM` ELT.

    [Medallion Data Catalog](architecture/medallion-data-catalog.md) · [Snapshots & Restatements](architecture/snapshot-and-restatement.md)

-   :lucide-shield-check:{ .lg .middle } **Governance, Glossary & FERPA**

    ---

    Independent `Sensitivity` (`L1`–`L4`) and `FERPA` (`T1`–`T4`) tags, canonical metric variants, `n < 10` masking, and IRB rules.

    [Business Glossary & Variants](governance/business-glossary-and-metrics.md) · [Dual-Axis Classification](governance/data-classification-and-ferpa.md)

-   :lucide-clipboard-check:{ .lg .middle } **Statutory Reporting & Ops Runbooks**

    ---

    IPEDS EF1/GR, State SLDS 10-rule edit checks, NSC StudentTracker 3.0, quarantine triage, and analyst onboarding.

    [SOP-01: IPEDS](runbooks/sop-01-ipeds-fall-enrollment.md) · [SOP-02: SLDS & NSC](runbooks/sop-02-state-slds-and-nsc-exchange.md) · [Triage](runbooks/incident-quarantine-and-drift-triage.md)

</div>

## Analyst Quick-Reference: Common Analytical Gotchas

| Analytical Question | Canonical Rule & Where to Look |
| :--- | :--- |
| **Which headcount or SCH variant should I use?** | Use `headcount_by_student_campus` for institutional unduplicated headcount, `headcount_primary_plan` for college reporting, and `sch_by_class_campus` for instructional load. See [Business Glossary & Variants](governance/business-glossary-and-metrics.md). |
| **How do post-EOT grade appeals work vs. formal restatements?** | Routine grade appeals populate `amended_grade` (`COALESCE(amended_grade, final_grade)`) without changing `snapshot_version`, while material ETL defects increment `snapshot_version` under Frappe Helpdesk dual control. See [Snapshots & Restatements](architecture/snapshot-and-restatement.md). |
| **Why is a model missing from `university_lakehouse_bi.duckdb`?** | Only `L1_Public` and `L2_Internal` Gold/Semantic models export to BI & EduAI, while `L3_Confidential` and `L4_Restricted` models (ACTS, Survey Frame, Financial Aid) stay in the lakehouse. See [Medallion Data Catalog](architecture/medallion-data-catalog.md). |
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
| **Apache Superset (Certified BI)** | 6-Tab Executive Analytics, Automated RLS (`Provost`, `Dean (ENG)`), SQL Lab | `admin` / `admin` · `provost_user`/`provost`, `dean_eng_user`/`deaneng` | [`/superset/`](https://localhost/superset/dashboard/eduoss-executive-command-center/) |
| **EduAI (Local Chat)** | Sensitivity-gated local Ollama Text-to-SQL, Cookbook hybrid RAG (`Auto \| Data \| Cookbook`) & Superset/Frappe verification | Server-enforced RBAC (`IR_AI_ROLE` / `X-Eduoss-Role`) | [`/eduai/`](https://localhost/eduai/) |
| **Dagster OSS** | Asset orchestration, `03:30 AM` ET overnight ELT, calendar & MAD drift sensors | Local UI (no login in dev) | [`/dagster/`](https://localhost/dagster/) |
| **OpenMetadata Catalog** | Column lineage, Domain Stewards, Business Glossary & synced dbt Data Quality | `admin@open-metadata.org` / `admin` | [`/governance/`](https://localhost/governance/) |
| **Frappe Helpdesk & `Frappe Hub`** | 4-Tier SLA Service Desk, `Frappe Kanban` (`/kanban/`) & PM Dashboard | `Administrator` / `admin` · `ir_analyst@eduoss.local` / `analyst` | [`/helpdesk/`](https://localhost/helpdesk/) |
| **Projects (`/projects/`)** | Epics, term-card Gantt timeline, SOP Cycles, Work Reports & Effort Scales | OIDC SSO (`admin`, `ir_analyst`, hidden from `provost_user`/`dean_eng_user` by default) | [`/projects/`](https://localhost/projects/) |
| **MinIO S3 Console** | Versioned Bronze/Silver/Gold Zstd Parquet & `lakehouse-statutory-filings` vault (`manifest.json`, `receipts/`) | `minioadmin` / `change_me_local_minio` (scoped `statutory-reader` in standup) | [`/minio/`](https://localhost/minio/) |
