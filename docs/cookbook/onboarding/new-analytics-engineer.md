---
brief: Analytics Engineer role page linking daily Git, Tabularis, dbt, Dagster, and
  statutory workflows with the 90-day onboarding checklist.
owner: Lead Analytics Engineer & Director of Institutional Research
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: semiannual
sop_id: ONB-01
---

# Analytics Engineer Role

> **Role:** Analytics Engineer / IR Analyst  
> **Owner:** Lead Analytics Engineer & Director of Institutional Research  
> **Scope:** Consoles, recurring workflows, and 90-day onboarding

## Days 1–30: Compliance, Environment & Foundations

- [ ] Complete institutional FERPA & GLBA privacy certification
- [ ] Stand up local Docker Compose stack (Server 1 Postgres, Server 2 MinIO/DuckDB)
- [ ] Review the Higher-Ed Business Glossary & independent Sensitivity (`L1`–`L4`) + FERPA (`T1`–`T4`) tags in OpenMetadata

## Days 31–60: Pipelines, Testing & PR Standards

- [ ] Shadow a `dlt` ingestion run and Dagster term-partitioned backfill
- [ ] Ship first dbt PR passing `sqlfluff` and `dbt build` CI gates (staging → intermediate → mart)
- [ ] Add YAML schema tests and OpenMetadata documentation for a new metric

## Days 61–90: Ownership & Operational Cadence

- [ ] Serve as primary P3 intake triage rotation owner (within WIP limit of 2)
- [ ] Co-lead one statutory compliance dry run (IPEDS, ACTS, or State SLDS edit-check)
- [ ] Author one Zensical Data Cookbook runbook update or ADR

## Role Scope

Role template for **Analytics Engineer / IR Analyst**, grouping console access, recurring workflows, and the 90-day onboarding checklist above. Replicate this layout for other campus roles via `sop_specs.yaml` or `EDUOSS_BLUEPRINT_DIR`.

| Console | Access | Use |
| :--- | :--- | :--- |
| **VSCodium (`/ide/`)** | Read/Write (`scratch/`, `projects/`, `offices/`) | Author SQL, Python, notebooks, and Git branches against `:ro` BI DuckDB |
| **Tabularis (`/dba/`)** | Read-Only (`tabularis-analyst`) | Query Silver/Gold tables and export Parquet to `/exports/ml` |
| **Dagster (`/dagster/`)** | Trigger / Inspect | Monitor overnight ELT, sensors, and quarantine alerts |
| **Superset (`/superset/`)** | Analyst / Explore | Validate certified L1/L2 dashboards and RLS |
| **Cookbook (`/cookbook/`)** | Author / Edit | Maintain SQL recipes, glossary terms, and runbooks |

## Workflows

| Workflow | Cadence | Guide |
| :--- | :--- | :--- |
| **VSCodium Git** | Daily | [VSCodium Git Workflow](vscodium-git-workflow.md) |
| **Parquet Handoff** | Daily | See Tabularis to VSCodium / MLflow steps below |
| **Quarantine Triage** | Daily | [Quarantine & Drift Triage](../runbooks/incident-quarantine-and-drift-triage.md) |
| **Dagster Sensors** | Reference | [Dagster Sensors](../runbooks/dagster-sensors.md) |
| **New Process Sensors** | Per New Process | [New Process Sensors](../runbooks/new-process-sensors.md) |
| **Overnight ELT** | Daily | [Overnight ELT & Drift](../architecture/dagster-orchestration-and-drift.md) |
| **Metric QA** | Per Request | [SQL Cookbook](../cookbook/index.md) and [Business Glossary](../governance/business-glossary-and-metrics.md) |
| **Statutory Filings** | Term / Annual | [SOP-01: IPEDS](../runbooks/sop-01-ipeds-fall-enrollment.md) and [SOP-02: SLDS & NSC](../runbooks/sop-02-state-slds-and-nsc-exchange.md) |

## Zero-Download Tabularis → Parquet → VSCodium / MLflow Handoff Workflow

When preparing custom `L2_Internal` feature tables or analytical extracts for Python, Jupyter, or MLflow without downloading files to your laptop:

1. **Query & Export in Tabularis (`/dba/`):** Open your provisioned `EduOSS Gold/Semantic BI (DuckDB)` connection (or `EduOSS OLTP — IR Analyst (PgBouncer)` for SQL exploration), review starter recipe `workspace/sql/01_gateway_bottlenecks_to_parquet.sql`, and write a Zstd-compressed `L2` Parquet artifact directly into the shared `/exports/ml` mount:

    ```sql
    COPY (
        SELECT
            term_code,
            college_code,
            subject_code,
            course_number,
            SUM(enrollment_n) AS enrolled_n,
            ROUND(
                100.0 * SUM(dfw_n) / NULLIF(SUM(enrollment_n), 0),
                2
            ) AS dfw_rate_pct
        FROM main_gold.mart_course_bottlenecks
        WHERE is_gateway_course = TRUE
        GROUP BY 1, 2, 3, 4
        HAVING SUM(enrollment_n) >= 10
    ) TO '/exports/ml/gateway_bottlenecks_l2.parquet'
      (FORMAT PARQUET, COMPRESSION ZSTD);
    ```

2. **Analyze & Model in VSCodium (`/ide/`):** Open `/home/eduoss/workspace/exports/gateway_bottlenecks_l2.parquet` directly in a Jupyter notebook (`eduoss-venv` kernel) using `duckdb.sql(...)` or `pyarrow.parquet.read_table(...)` with zero browser download and zero `L3`/`L4` lakehouse mount in VSCodium. Engineers also have read-only access to `/home/eduoss/workspace/statutory_reporting` (`06-federal-reporting-accreditation-plan/`) and live read-write access to `/home/eduoss/workspace/ai_prompts/` (`prompt_recipes.yaml` and `rag_eval_suite.yaml`) for zero-Python-coding EduAI prompt A/B evaluation.
3. **Track & Publish:** Log ML and EduAI prompt A/B experiments (`scripts/eval_cookbook_rag.py --decider-eval --live-llm --mlflow`) to **MLflow** (`/mlflow/` + MinIO `lakehouse-ml-models` via `ml-pipeline-rw`), and promote approved Gold marts (`mart_ml_gateway_dfw_risk`) through dbt into `eduoss_duckdb_bi` for Superset consumption.
