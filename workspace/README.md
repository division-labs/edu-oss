# EduOSS Shared Analyst Workspace (`L2_Internal` / `L1_Public`)

This directory is the persistent, host-backed shared workspace mounted into:
- **VSCodium IDE** (`--profile ide`): `/home/eduoss/workspace/projects` (alongside `exports/` -> `data/exports/ml/`, `ml/` -> `04-bi-and-analytics/ml/`, `scratch/` -> persistent Docker volume `vscodium_scratch`, and read-only `ai_prompts/`, `statutory_reporting/`, and `university_analytics/`). Read-only platform eval scripts and Cookbook docs are mounted under `/app/` so notebooks and offline RAG benchmarks run natively inside `/ide/` with zero access to raw `data/analyst/` or live serving config.
- **Dagster OSS** (`dagster-webserver` & `dagster-daemon`): `/app/workspace`
- **Tabularis Web** (`tabularis` `:rw`, `tabularis-analyst` `:ro`): `workspace/sql/` mounted at `/workspace/sql` (code-only `.sql` scripts)

Together with `data/exports/ml/` (`/home/eduoss/workspace/exports` and `/app/data/exports/ml` in VSCodium, `/exports/ml` in Tabularis, isolated from restricted statutory exports and `data/audit/ai_query_audit.jsonl`) and MinIO buckets (`lakehouse-ml-features`, `lakehouse-ml-models`), analysts prototype queries in Tabularis, export pseudonymized Zstd Parquet directly via `COPY (...) TO '/exports/ml/<name>.parquet' (FORMAT PARQUET, COMPRESSION ZSTD)` with zero local laptop downloads, and version experiments using VSCodium's built-in Source Control sidebar against your internal campus Git remote (`EDUOSS_CAMPUS_GIT_REMOTE`) or local bare origin (`vscodium_git_origin`). See [GIT_WORKFLOW.md](./GIT_WORKFLOW.md) for the step-by-step local team Git workflow inside VSCodium.

## Contents
- `GIT_WORKFLOW.md`: step-by-step VSCodium Git workflow for local teams (zero-egress bare origin, campus Git servers, folder map, troubleshooting, and data hygiene)
- `algorithms/` (Offline Algorithm Playground): plain-Python stage plugins (`starter_overlap_chunker.py`, `starter_acronym_reranker.py`) validated by Pydantic v2 and benchmarked against certified `system_baseline` in MLflow via `python -m eduoss.verify.eval_rag`
- `notebooks/01_gateway_dfw_xgboost_workbench.ipynb`: `L2` course-bottleneck EDA, leakage-free splits, Platt calibration, `TreeSHAP`, Fairlearn parity, and MLflow promotion
- `notebooks/02_student_retention_lifecycle_xgboost.ipynb`: Tabularis Parquet handoff, weekly contact hours EDA, context-dependent life-cycle stages (`adm -> cen -> mid -> eot`), `statsmodels` Logit baseline, XGBoost + SHAP, Fairlearn, and MLflow promotion
- `notebooks/03_higher_ed_assessment_survival_and_what_if.ipynb`: analyst-controlled `lifelines` survival analysis, `statsmodels` Propensity Score Matching, Sharp RD, section HLM/ICC, `scipy.stats` permutation/BH-FDR/MDE, `dice-ml` counterfactuals, and Transfer Momentum
- `sql/01_gateway_bottlenecks_to_parquet.sql`: Tabularis BI DuckDB -> VSCodium Zstd Parquet handoff
- `sql/02_student_retention_lifecycle_to_parquet.sql`: Tabularis Analyst DuckDB -> VSCodium pseudonymized individual-level Parquet handoff (zero direct PII)
- `sql/08_higher_ed_assessment_to_parquet.sql`: Tabularis Analyst DuckDB -> VSCodium pseudonymized Parquet handoff for notebook `03_` (zero direct PII)
- `models/`: local staging directory for exported model cards (S3 artifacts live in `s3://lakehouse-ml-models/`)
