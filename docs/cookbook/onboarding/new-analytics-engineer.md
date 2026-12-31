---
brief: First 90-day onboarding checklist covering FERPA/GLBA certification, dbt/Dagster
  workflows, Superset governance, and zero-download Tabularis to VSCodium/MLflow handoffs.
owner: Lead Analytics Engineer & Director of Institutional Research
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: semiannual
sop_id: ONB-01
---

# Onboarding: New Analytics Engineer (30-60-90 Day Plan)

> **Role:** Analytics Engineer / Institutional Research Analyst  
> **Owner:** Lead Analytics Engineer & Director of Institutional Research  
> **Scope:** First 90 days across compliance, dbt/Dagster workflows, Superset, and governance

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
