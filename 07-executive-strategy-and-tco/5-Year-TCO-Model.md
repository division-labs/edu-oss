# 5-Year Total Cost of Ownership (TCO): AI-Assisted OSS vs. Enterprise SaaS

- **Status:** Reference Template (Phase 7 Baseline — Customize with Institution Vendor Quotes, Implementation Estimates & Dates)

---

## 1. Illustrative Cost Assumptions (Regional/R2 Baseline)

- **Fully Loaded FTE Cost:** `$125,000 / year` (salary + ~32% benefits; `1.5 FTE` dedicated platform/analytics engineering support for OSS vs. `1.0 FTE` vendor-managed admin for SaaS)
- **Institution Profile:** ~18,000 Fall headcount regional/R2 public university (6 colleges, 45 departments, 85 majors; 120,000+ historical person records across 8 years)
- **Compute / Compose-Profile Sizing:** Dual-server on-prem/VPC VMs (`$12,000 / year` for `8 vCPU / 32 GiB RAM` total across `--profile core`, `--profile bi`, `--profile itsm`)
- **Scope Note:** Replace enterprise SaaS list-price ranges and internal FTE rates with institution-specific procurement quotes and DR/migration budgets prior to Board submission (see `ROADMAP.md` `M2.4` / `M2.5`).

## 2. Five-Year Stack Comparison

| Cost Category | Enterprise SaaS Stack (5-Yr) | Low-Cost AI-Assisted OSS Stack (5-Yr) | Delta / Savings |
| :--- | :---: | :---: | :---: |
| Cloud Data Warehouse / Lakehouse Compute & Storage | `$325,000` (Snowflake/Databricks) | `$60,000` (On-Prem/VPC VMs + MinIO/DuckDB) | **`-$265,000`** |
| Ingestion / CDC Connectors | `$180,000` (Fivetran) | `$0` (OSS `dlt` / Debezium) | **`-$180,000`** |
| Transformation & Orchestration | `$240,000` (dbt Cloud + Astronomer) | `$0` (OSS dbt Core + Dagster) | **`-$240,000`** |
| Data Catalog & Governance | `$450,000` (Collibra / Alation) | `$0` (OSS OpenMetadata + OpenSearch) | **`-$450,000`** |
| BI & Visualization Licensing | `$350,000` (Tableau / Power BI) | `$0` (OSS Apache Superset + Redis) | **`-$350,000`** |
| ITSM / Knowledge Base / PM | `$210,000` (ServiceNow / Jira) | `$0` (OSS Frappe Helpdesk / Zensical / GitHub) | **`-$210,000`** |
| AI Coding & Ops Assistants | `$45,000` (Enterprise AI seats) | `$5,000` (Local Ollama; e.g., `gemma4:26b`) | **`-$40,000`** |
| Implementation & Internal FTE Support | `$680,000` (`1.0 FTE` + `$55k` SI) | `$937,500` (`1.5 FTE` internal @ `$125k/yr`) | `+$257,500` |
| **5-Year Total Cost of Ownership** | **`$2,480,000`** | **`$1,002,500`** | **`-$1,477,500 (59.6% Savings)`** |

## 3. Sensitivity & Lock-In Analysis

- **Open-Table Exit Portability:** All Gold marts and historical snapshots live in open **Zstd Parquet / DuckDB** inside S3-compatible MinIO (`lakehouse-gold`). Migrating to Snowflake, BigQuery, or Databricks in Year 4 requires zero proprietary extraction fees.
- **Staffing Leverage:** Automated IPEDS/ACTS/SLDS pipelines (`make dbt-build` + `state_slds_export.py`), Evidence-as-Code (`render_accreditation_matrix.py`), and Frappe Helpdesk KB deflection reclaim an estimated **1.2 FTE/year** (`~$150,000/yr`) of manual compliance reconciliation capacity.
