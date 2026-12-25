# EduOSS `L2`-Isolated Machine Learning Pipelines (`04-bi-and-analytics/ml`)

## Architecture & FERPA Perimeter
- **Input boundary (`L2_Internal` / `L1_Public` only):** Reads exclusively de-identified Gold marts (`mart_course_bottlenecks`, `mart_ipeds_retention`, `dim_institutional_calendar`) via DuckDB `.to_arrow_table()` zero-copy. Student-level `L3`/`L4` records never enter VSCodium, `lakehouse-ml-features`, or `lakehouse-ml-models`.
- **Gateway DFW Pipeline (`gateway_dfw_xgboost.py`):**
  - Trains an `XGBoost` `QuantileDMatrix` (`tree_method="hist"`) classifier predicting high-DFW bottleneck risk (`dfw_rate_pct >= 20.0`).
  - Applies Platt probability calibration and computes `roc_auc`, `brier_score`, and Expected Calibration Error (`ece`).
  - Extracts `shap.TreeExplainer` per-course drivers (`top_shap_drivers`) and audits Demographic Parity / Equalized Opportunity across Pell-share cohorts.
  - Logs to MLflow (`--profile ml`) when reachable, and always persists versioned Zstd Parquet + JSON model cards to `data/exports/ml/` and MinIO (`lakehouse-ml-features`, `lakehouse-ml-models`).
- **Individual-Level Life-Cycle Retention Pipeline (`student_retention_lifecycle_xgboost.py`):**
  - Consumes a pseudonymized Zstd Parquet feature table exported from **Tabularis** (`EduOSS Analyst Silver/Snapshots (DuckDB)` via `workspace/sql/02_student_retention_lifecycle_to_parquet.sql`) with `sha256` `student_key` and zero direct PII (`assert_no_direct_pii`).
  - Trains 4 context-dependent life-cycle XGBoost models (`adm` -> `cen` -> `mid` -> `eot`) across FTFT and Transfer cohorts on a temporal holdout—using pre-college background (`hs_gpa`, `sat_superscore`) only at `adm` and retiring stale predictors at each subsequent stage as live campus enrollment, midterm progress, and official institutional performance arrive—benchmarks against a `statsmodels` Logit baseline (odds ratios), supports `imbalanced-learn` `TomekLinks`, and audits Pell / First-Gen / Campus equity via Microsoft **`fairlearn.metrics.MetricFrame`** while excluding protected attributes from model training.
  - Logs all 4 milestone runs, `seaborn` confusion matrices, SHAP drivers, and JSON model cards to **MLflow** (`eduoss_student_retention_lifecycle`) and MinIO.
- **macOS OpenMP prerequisite:** On Apple Silicon / macOS hosts, `xgboost` requires `brew install libomp` (Linux Docker images include `libgomp1`).
