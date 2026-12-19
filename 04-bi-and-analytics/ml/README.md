# EduOSS `L2`-Isolated Machine Learning Pipelines (`04-bi-and-analytics/ml`)

## Architecture & FERPA Perimeter
- **Input boundary (`L2_Internal` / `L1_Public` only):** Reads exclusively de-identified Gold marts (`mart_course_bottlenecks`, `mart_ipeds_retention`, `dim_institutional_calendar`) via DuckDB `.to_arrow_table()` zero-copy. Student-level `L3`/`L4` records never enter VSCodium, `lakehouse-ml-features`, or `lakehouse-ml-models`.
- **Pipeline (`gateway_dfw_xgboost.py`):**
  - Trains an `XGBoost` `QuantileDMatrix` (`tree_method="hist"`) classifier predicting high-DFW bottleneck risk (`dfw_rate_pct >= 20.0`).
  - Applies Platt probability calibration and computes `roc_auc`, `brier_score`, and Expected Calibration Error (`ece`).
  - Extracts `shap.TreeExplainer` per-course drivers (`top_shap_drivers`) and audits Demographic Parity / Equalized Opportunity across Pell-share cohorts.
  - Logs to MLflow (`--profile ml`) when reachable, and always persists versioned Zstd Parquet + JSON model cards to `data/exports/ml/` and MinIO (`lakehouse-ml-features`, `lakehouse-ml-models`).
- **macOS OpenMP prerequisite:** On Apple Silicon / macOS hosts, `xgboost` requires `brew install libomp` (Linux Docker images include `libgomp1`).
