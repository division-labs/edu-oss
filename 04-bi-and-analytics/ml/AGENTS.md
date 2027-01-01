# AGENTS.md: EduOSS ML Pipelines (`04-bi-and-analytics/ml`)

Applies to training, calibration, explainability, and fairness evaluation modules.

## Rules
- Data boundary: read de-identified Gold marts via read-only DuckDB `.to_arrow_table()` or pseudonymized Zstd Parquet slices (`sha256` `student_key` checked via `assert_no_direct_pii`). Never write raw direct PII to `data/exports/ml/`, MinIO `lakehouse-ml-features`, or `lakehouse-ml-models`.
- Temporal & stage isolation: enforce strict temporal holdouts and stage-isolated feature sets (`adm -> cen -> mid -> eot`) with zero future-term leakage.
- Calibration & equity: benchmark against a simple baseline (for example `statsmodels` Logit), compute `roc_auc`, `brier_score`, and `ece`, audit parity with `fairlearn.metrics.MetricFrame` while excluding protected attributes from training features, and log artifacts plus JSON model cards to MLflow and `data/exports/ml/`.
- Code style: reuse shared helpers (`from ml.ml_common import ...`), use `from __future__ import annotations` with strict type hints, and compare floats with `np.allclose` or `math.isclose`.

## Verify
- Python lint (from this directory): `ruff check .`
- Tests (from host repo root): `pytest -q 04-bi-and-analytics/tests/`
