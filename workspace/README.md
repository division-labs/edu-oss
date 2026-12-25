# EduOSS Shared Analyst Workspace (`L2_Internal` / `L1_Public`)

This directory is the persistent, host-backed shared workspace mounted into:
- **VSCodium IDE** (`--profile ide`): `/home/eduoss/workspace/projects` (alongside `exports/` → `data/exports/ml/`, `ml/` → `04-bi-and-analytics/ml/`, `scratch/` → persistent Docker volume `vscodium_scratch`, and read-only `university_analytics/`)
- **Dagster OSS** (`dagster-webserver` & `dagster-daemon`): `/app/workspace`
- **Tabularis Web** (`tabularis` `:rw`, `tabularis-analyst` `:ro`): `workspace/sql/` mounted at `/workspace/sql` (code-only `.sql` scripts)

Together with `data/exports/ml/` (`/home/eduoss/workspace/exports` and `/app/data/exports/ml` in VSCodium, `/exports/ml` in Tabularis — isolated from restricted statutory exports and `data/audit/ai_query_audit.jsonl`) and MinIO buckets (`lakehouse-ml-features`, `lakehouse-ml-models`), analysts can prototype queries in Tabularis against the `L1`/`L2` BI snapshot (`data/bi/university_lakehouse_bi.duckdb`), export Zstd Parquet directly via `COPY (...) TO '/exports/ml/<name>.parquet' (FORMAT PARQUET, COMPRESSION ZSTD)` with zero local laptop downloads, and inspect or promote pipelines straight into VSCodium and Dagster (`04-bi-and-analytics/ml/`).

## Contents
- `notebooks/01_gateway_dfw_xgboost_workbench.ipynb` — Step-by-step educational notebook teaching `L2` course-bottleneck EDA, leakage-free splits, Platt calibration, `TreeSHAP`, Microsoft `fairlearn`, and MLflow promotion
- `notebooks/02_student_retention_lifecycle_xgboost.ipynb` — Step-by-step educational notebook teaching Tabularis Parquet handoff, weekly contact hours EDA, context-dependent stage transitions (`adm -> cen -> mid -> eot`), `statsmodels` Logit baseline, XGBoost + SHAP, Microsoft `fairlearn`, and MLflow promotion
- `sql/01_gateway_bottlenecks_to_parquet.sql` — Zero-download Tabularis BI DuckDB -> VSCodium Zstd Parquet handoff example
- `sql/02_student_retention_lifecycle_to_parquet.sql` — Zero-download Tabularis Analyst DuckDB -> VSCodium pseudonymized individual-level Parquet handoff (zero direct PII)
- `models/` — Local staging directory for exported model cards (S3 artifacts live in `s3://lakehouse-ml-models/`)
