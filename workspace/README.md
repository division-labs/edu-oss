# EduOSS Shared Analyst Workspace (`L2_Internal` / `L1_Public`)

This directory is the persistent, host-backed shared workspace mounted into:
- **VSCodium IDE** (`--profile ide`): `/home/eduoss/workspace/projects`
- **Dagster OSS** (`dagster-webserver` & `dagster-daemon`): `/app/workspace`

Together with `data/exports/ml/` (`/app/data/exports/ml`, isolated from restricted statutory exports and `ai_query_audit.jsonl`) and MinIO buckets (`lakehouse-ml-features`, `lakehouse-ml-models`), analysts can prototype Python/Jupyter ML pipelines interactively in VSCodium against the `L1`/`L2` BI snapshot (`data/university_lakehouse_bi.duckdb`) and promote production pipelines straight into Dagster (`04-bi-and-analytics/ml/`).

## Contents
- `notebooks/01_gateway_dfw_xgboost_workbench.ipynb` — Interactive `QuantileDMatrix` + `SHAP` + MLflow starter notebook
- `models/` — Local staging directory for exported model cards (S3 artifacts live in `s3://lakehouse-ml-models/`)
- `scratch/` — Git-ignored scratch space
