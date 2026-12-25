"""Individual-Level Life-Cycle Student Retention XGBoost + SHAP + Fairlearn Pipeline.

Inspired by a context-dependent higher-education life-cycle approach to student retention
(`FTFT` & `Transfer` cohorts across contemporaneous `adm` -> `cen` -> `mid` -> `eot`
milestones). Reads a pseudonymized Zstd Parquet feature extract handed off from Tabularis
(`/home/eduoss/workspace/exports/student_retention_lifecycle.parquet`) or extracts directly
from `data/analyst/university_lakehouse_analyst.duckdb` using `sha256` pseudonymous keys.

Enforces zero direct PII at entry, excludes protected demographic attributes (`is_pell`,
`is_first_gen`, `ipeds_race_ethnicity_code`, `sex_code`) from model training while auditing
them via Microsoft `fairlearn.metrics.MetricFrame`, benchmarks against a `statsmodels` Logit
baseline, and logs runs, SHAP drivers, confusion matrices, and model cards to MLflow & MinIO.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import warnings
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import mlflow
import mlflow.xgboost as mlflow_xgboost
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import sklearn
import statsmodels.api as sm
import xgboost as xgb
from imblearn.under_sampling import TomekLinks
from mlflow import MlflowClient
from mlflow.data.pandas_dataset import from_pandas as mlflow_from_pandas
from mlflow.models import infer_signature
from numpy.typing import NDArray
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.model_selection import train_test_split

with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message=".*IProgress not found.*")
    import shap

_ML_PARENT = Path(__file__).resolve().parents[1]
if str(_ML_PARENT) not in sys.path:
    sys.path.insert(0, str(_ML_PARENT))

from ml.ml_common import (
    DEFAULT_EXPORT_DIR,
    FAIRNESS_PARITY_ALERT_THRESHOLD,
    REPO_ROOT,
    assert_no_direct_pii,
    audit_fairlearn_groups,
    compute_expected_calibration_error,
    generate_explainability_bundle,
    register_model_alias_if_fair,
    render_confusion_matrix_by_stage_png,
    render_lifecycle_progression_png,
    resolve_mlflow_tracking_uri,
    upload_bytes_to_minio,
)

DEFAULT_RETENTION_PARQUET = DEFAULT_EXPORT_DIR / "student_retention_lifecycle.parquet"
SQL_RECIPE_PATH = REPO_ROOT / "workspace" / "sql" / "02_student_retention_lifecycle_to_parquet.sql"
RISK_DECISION_THRESHOLD = 0.30

# Protected attributes are strictly held out from model training and used ONLY for Fairlearn audits.
PROTECTED_ATTRIBUTES: frozenset[str] = frozenset(
    {
        "is_pell",
        "is_first_gen",
        "ipeds_race_ethnicity_code",
        "sex_code",
    }
)

# Context-dependent life-cycle feature stages (retire pre-college background after `adm` and
# retire midterm proxies once official `eot` institutional performance posts).
MILESTONE_FEATURES: dict[str, tuple[str, ...]] = {
    "adm": (
        "is_transfer",
        "is_out_of_state",
        "is_online_campus",
        "hs_gpa",
        "sat_superscore",
        "on_campus_housing",
        "transfer_credits_accepted",
    ),
    "cen": (
        "is_transfer",
        "is_online_campus",
        "on_campus_housing",
        "is_full_time",
        "attempted_credits",
        "weekly_contact_hours",
        "in_person_contact_hours",
        "n_courses",
        "gateway_n",
        "dev_n",
        "online_course_share",
    ),
    "mid": (
        "is_online_campus",
        "on_campus_housing",
        "is_full_time",
        "attempted_credits",
        "weekly_contact_hours",
        "in_person_contact_hours",
        "gateway_n",
        "dev_n",
        "online_course_share",
        "midterm_dfw_n",
        "midterm_dfw_rate",
    ),
    "eot": (
        "is_online_campus",
        "on_campus_housing",
        "is_full_time",
        "attempted_credits",
        "weekly_contact_hours",
        "in_person_contact_hours",
        "term_gpa",
        "credit_completion_ratio",
        "eot_dfw_n",
        "eot_dfw_rate",
        "is_sap_early_warning",
    ),
}


@dataclass(frozen=True)
class MilestoneEvaluation:
    """Evaluation, calibration, SHAP, and Fairlearn equity summary for one life-cycle milestone."""

    milestone: str
    feature_count: int
    roc_auc: float
    brier_score: float
    expected_calibration_error: float
    pell_dp_diff: float
    pell_eo_diff: float
    first_gen_dp_diff: float
    first_gen_eo_diff: float
    fairness_alert: bool
    top_shap_drivers: dict[str, float]
    fairlearn_pell_by_group: dict[str, dict[str, float]]
    fairlearn_campus_by_group: dict[str, dict[str, float]]


@dataclass(frozen=True)
class RetentionLifecycleReport:
    """Full multi-milestone life-cycle retention report logged to MLflow & MinIO."""

    run_id: str
    source_kind: str
    row_count: int
    train_rows: int
    test_rows: int
    attrition_rate: float
    logit_baseline_auc: float
    logit_top_odds_ratios: dict[str, float]
    milestones: dict[str, MilestoneEvaluation]
    mlflow_logged: bool
    minio_logged: bool
    features_parquet_path: str
    predictions_parquet_path: str
    model_card_path: str


def resolve_analyst_duckdb_path(explicit_path: Path | None = None) -> Path:
    """Resolve the governed Analyst Silver/Snapshots DuckDB path.

    Args:
        explicit_path: Optional caller-supplied path overriding environment and defaults.

    Returns:
        Resolved filesystem path to the Analyst DuckDB database file.
    """
    # Honor an explicit CLI/API path before checking environment overrides.
    if explicit_path is not None:
        return explicit_path.resolve()
    # Fall back to ANALYST_DUCKDB_PATH when configured, resolving relative to REPO_ROOT.
    raw = os.getenv("ANALYST_DUCKDB_PATH", "").strip()
    if raw:
        cand = Path(raw)
        return cand if cand.is_absolute() else (REPO_ROOT / cand).resolve()
    # Default to the canonical repository Analyst DuckDB location.
    return REPO_ROOT / "data" / "analyst" / "university_lakehouse_analyst.duckdb"


def _extract_select_from_copy_sql(sql_text: str) -> str:
    """Extract the inner SELECT query from the canonical Tabularis `COPY (...) TO` SQL file.

    Args:
        sql_text: Full SQL recipe text containing a `COPY ( <SELECT> ) TO ...` wrapper.

    Returns:
        Trimmed inner SELECT SQL statement ready for DuckDB execution.

    Raises:
        ValueError: If the SQL text does not contain a valid `COPY ( ... ) TO ` wrapper.
    """
    # Strip leading line comments and normalize case for wrapper delimiter lookup.
    cleaned_lines = [ln for ln in sql_text.splitlines() if not ln.lstrip().startswith("--")]
    body = "\n".join(cleaned_lines).strip()
    upper = body.upper()
    # Locate outer COPY (...) TO boundaries so only the inner SELECT query is executed.
    start_idx = upper.find("COPY (")
    end_idx = upper.rfind(") TO ")
    if start_idx == -1 or end_idx == -1 or end_idx <= start_idx:
        raise ValueError("Expected `COPY ( ... ) TO ...` wrapper in retention SQL recipe.")
    # Return the sliced inner SELECT query without the COPY wrapper.
    return body[start_idx + len("COPY (") : end_idx].strip()


def load_retention_feature_table(
    *,
    parquet_path: Path | None = None,
    analyst_duckdb_path: Path | None = None,
) -> tuple[pa.Table, str]:
    """Load pseudonymized student-level retention features from Tabularis Parquet or Analyst DuckDB.

    Args:
        parquet_path: Optional path to a pre-exported Zstd Parquet feature file.
        analyst_duckdb_path: Optional path to the Analyst DuckDB database fallback.

    Returns:
        Tuple of `(arrow_table, source_kind)` where `source_kind` identifies the loaded source.

    Raises:
        FileNotFoundError: If neither a readable Parquet file nor Analyst DuckDB file exists.
    """
    # Prefer the pre-exported Tabularis Parquet handoff when available on disk.
    if parquet_path is not None and parquet_path.is_file():
        tbl = pq.read_table(parquet_path)
        assert_no_direct_pii(tbl.column_names)
        return tbl, f"parquet:{parquet_path}"

    # Otherwise resolve and verify the read-only Analyst DuckDB snapshot.
    db_path = resolve_analyst_duckdb_path(analyst_duckdb_path)
    if not db_path.is_file():
        raise FileNotFoundError(
            f"Neither retention Parquet ({parquet_path}) nor Analyst DuckDB ({db_path}) was found."
        )
    # Extract the canonical SELECT statement and materialize it directly to Arrow.
    select_sql = _extract_select_from_copy_sql(SQL_RECIPE_PATH.read_text(encoding="utf-8"))
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        tbl = con.execute(select_sql).to_arrow_table()
    finally:
        con.close()
    # Enforce zero direct PII before releasing the extracted table downstream.
    assert tbl is not None
    assert_no_direct_pii(tbl.column_names)
    return tbl, f"duckdb:{db_path}"


def _prepare_dataframe(table: pa.Table) -> pd.DataFrame:
    """Convert Arrow table to a clean modeling DataFrame with encoded non-protected indicators.

    Args:
        table: Pseudonymized student-level PyArrow feature table.

    Returns:
        Modeling DataFrame with numeric milestone features and integer `attrited_y2` labels.
    """
    # Re-verify zero PII and convert Arrow columns to a mutable pandas DataFrame.
    assert_no_direct_pii(table.column_names)
    df = table.to_pandas()
    # Binary-encode non-protected institutional admission, load, residency, and campus flags.
    df["is_transfer"] = (df["cohort_admit_type_code"].astype(str) == "TRNS").astype(np.float64)
    df["is_full_time"] = (df["enrollment_load_code"].astype(str) == "FT").astype(np.float64)
    df["is_out_of_state"] = (df["residency_code"].astype(str) != "IN").astype(np.float64)
    df["is_online_campus"] = (df["entry_campus_code"].astype(str) == "CAMP_ONL").astype(np.float64)
    # Coerce course and DFW counts safely, clamping denominator at 1.0 to avoid zero division.
    n_courses_arr = np.maximum(np.asarray(pd.to_numeric(df["n_courses"], errors="coerce"), dtype=np.float64), 1.0)
    mid_dfw_arr = np.nan_to_num(np.asarray(pd.to_numeric(df["midterm_dfw_n"], errors="coerce"), dtype=np.float64), nan=0.0)
    eot_dfw_arr = np.nan_to_num(np.asarray(pd.to_numeric(df["eot_dfw_n"], errors="coerce"), dtype=np.float64), nan=0.0)
    # Compute bounded [0, 1] midterm and end-of-term DFW shares.
    df["midterm_dfw_rate"] = np.clip(mid_dfw_arr / n_courses_arr, 0.0, 1.0)
    df["eot_dfw_rate"] = np.clip(eot_dfw_arr / n_courses_arr, 0.0, 1.0)
    # Guard against protected-attribute leakage and zero-impute numeric milestone features.
    for col in set().union(*MILESTONE_FEATURES.values()):
        assert col not in PROTECTED_ATTRIBUTES, f"Protected attribute leaked into feature set: {col}"
        col_vals = np.asarray(pd.to_numeric(df[col], errors="coerce"), dtype=np.float64)
        df[col] = np.nan_to_num(col_vals, nan=0.0)
    # Cast year-2 attrition target to clean integer labels.
    y_vals = np.asarray(pd.to_numeric(df["attrited_y2"], errors="coerce"), dtype=np.float64)
    df["attrited_y2"] = np.nan_to_num(y_vals, nan=0.0).astype(np.int64)
    return df


def _split_temporal_train_cal_test(
    df: pd.DataFrame,
) -> tuple[NDArray[np.int64], NDArray[np.int64], NDArray[np.int64]]:
    """Split student cohorts temporally so future cohorts never leak into historical training.

    Args:
        df: Prepared student-level DataFrame containing `cohort_year` and `attrited_y2`.

    Returns:
        Tuple of `(idx_train, idx_cal, idx_test)` 1D integer index arrays.
    """
    # Extract sorted cohort years, positional indices, and binary attrition targets.
    year_arr = np.asarray(df["cohort_year"], dtype=np.int64)
    years = np.sort(np.unique(year_arr))
    idx_all = np.arange(len(df), dtype=np.int64)
    y_all = df["attrited_y2"].to_numpy(dtype=np.int64)

    # Hold out the most recent ~30% of cohort years when at least three cohorts exist.
    if len(years) >= 3:
        cutoff = years[max(1, int(len(years) * 0.70))]
        tr = idx_all[year_arr < cutoff]
        ho = idx_all[year_arr >= cutoff]
    else:
        # Fall back to a stratified 70/30 random split when fewer than three cohorts exist.
        strat = y_all if int(np.min(np.bincount(y_all))) >= 2 else None
        tr_s, ho_s = train_test_split(idx_all, test_size=0.30, random_state=42, stratify=strat)
        tr = np.asarray(tr_s, dtype=np.int64)
        ho = np.asarray(ho_s, dtype=np.int64)

    # Carve a 40/60 calibration-vs-test split out of the holdout cohorts when class balance allows.
    if ho.shape[0] >= 12 and np.unique(y_all[ho]).shape[0] >= 2:
        ho_y = y_all[ho]
        ho_strat = ho_y if int(np.min(np.bincount(ho_y))) >= 2 else None
        # Partition relative holdout positions deterministically before mapping back to DataFrame indices.
        cal_rel, test_rel = train_test_split(
            np.arange(ho.shape[0], dtype=np.int64),
            test_size=0.60,
            # Preserve reproducibility and class balance across the 40/60 calibration/test split.
            random_state=42,
            stratify=ho_strat,
        )
        # Accept the split only if both calibration and test subsets contain both target classes.
        idx_cal = ho[np.asarray(cal_rel, dtype=np.int64)]
        idx_test = ho[np.asarray(test_rel, dtype=np.int64)]
        if np.unique(y_all[idx_cal]).shape[0] >= 2 and np.unique(y_all[idx_test]).shape[0] >= 2:
            return tr, idx_cal, idx_test
    # Reuse the full holdout set for both calibration and evaluation on small/single-class cohorts.
    return tr, ho, ho


def _fit_statsmodels_logit_baseline(
    x_train: pd.DataFrame,
    y_train: NDArray[np.int64],
    x_test: pd.DataFrame,
    y_test: NDArray[np.int64],
) -> tuple[float, dict[str, float]]:
    """Fit an interpretable `statsmodels` Logit baseline on EOT features for odds-ratio benchmarking.

    Args:
        x_train: Training feature DataFrame for the end-of-term milestone.
        y_train: Binary training attrition labels.
        x_test: Holdout test feature DataFrame aligned to `x_train`.
        y_test: Binary holdout attrition labels.

    Returns:
        Tuple of `(test_roc_auc, top_odds_ratios)` where `top_odds_ratios` maps up to six
        strongest non-intercept predictors to exponentiated odds ratios.
    """
    # Drop zero-variance columns to prevent singular design matrices during MLE fitting.
    keep_cols = [c for c in x_train.columns if float(np.std(np.asarray(x_train[c], dtype=np.float64))) > 1e-8]
    if not keep_cols:
        return 0.5, {}
    # Prepend explicit intercept columns to both training and test design matrices.
    x_tr_sm = sm.add_constant(x_train[keep_cols], has_constant="add")
    x_te_sm = sm.add_constant(x_test[keep_cols], has_constant="add")
    try:
        # Suppress convergence chatter while fitting the benchmark logistic regression.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            res = sm.Logit(y_train, x_tr_sm).fit(disp=False, maxiter=100)
        # Score holdout probabilities and compute ROC-AUC when both classes are present.
        probs = np.clip(np.asarray(res.predict(x_te_sm), dtype=np.float64), 0.0, 1.0)
        # Guard against single-class test slices by defaulting ROC-AUC to 0.5.
        auc = (
            round(float(np.asarray(roc_auc_score(y_test, probs)).item()), 4)
            if np.unique(y_test).shape[0] > 1
            else 0.5
        )
        # Exponentiate clipped log-odds coefficients (excluding intercept) into bounded odds ratios.
        odds = {
            str(k): round(float(np.exp(np.clip(float(v), -10.0, 10.0))), 4)
            for k, v in res.params.items()
            if str(k) != "const"
        }
        # Rank the six features whose odds ratios deviate most from neutrality (1.0).
        top_odds = dict(sorted(odds.items(), key=lambda kv: abs(kv[1] - 1.0), reverse=True)[:6])
        return auc, top_odds
    except (ValueError, np.linalg.LinAlgError):
        # Fall back to chance AUC if quasi-complete separation or collinearity breaks MLE.
        return 0.5, {}


def run_student_retention_lifecycle_pipeline(
    *,
    parquet_path: Path | None = None,
    analyst_duckdb_path: Path | None = None,
    export_dir: Path | None = None,
    use_tomek_links: bool = False,
    upload_to_minio: bool = True,
    mlflow_tracking_uri: str | None = None,
) -> RetentionLifecycleReport:
    """Execute end-to-end 4-milestone life-cycle retention XGBoost + Fairlearn + MLflow pipeline.

    Args:
        parquet_path: Optional path to a pseudonymized Parquet feature extract.
        analyst_duckdb_path: Optional path to the Analyst DuckDB snapshot fallback.
        export_dir: Optional directory where Parquet outputs, plots, and model cards are written.
        use_tomek_links: Whether to apply TomekLinks majority-class undersampling during training.
        upload_to_minio: Whether to upload features, predictions, and model card artifacts to MinIO.
        mlflow_tracking_uri: Optional MLflow tracking URI overriding `MLFLOW_TRACKING_URI`.

    Returns:
        `RetentionLifecycleReport` summarizing metrics, equity audits, and output artifact paths.
    """
    # Ensure the export directory exists and mint a UTC-stamped run identifier.
    out_dir = export_dir or DEFAULT_EXPORT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    run_id = f"xgb_ret_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"

    # Load pseudonymized retention features from Tabularis Parquet or Analyst DuckDB.
    raw_table, source_kind = load_retention_feature_table(
        parquet_path=parquet_path,
        analyst_duckdb_path=analyst_duckdb_path,
    )
    # Encode non-protected indicators and partition temporally into train/calibration/test splits.
    df = _prepare_dataframe(raw_table)
    idx_train, idx_cal, idx_test = _split_temporal_train_cal_test(df)
    y_all = df["attrited_y2"].to_numpy(dtype=np.int64)
    y_train, y_cal, y_test = y_all[idx_train], y_all[idx_cal], y_all[idx_test]

    # Resolve MLflow reachability so offline runs degrade gracefully without failing.
    tracking_uri_raw = mlflow_tracking_uri or os.getenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:5000/mlflow")
    resolved_mlflow_uri = resolve_mlflow_tracking_uri(tracking_uri_raw)
    mlflow_logged = False

    # Fit an interpretable EOT statsmodels Logit baseline for AUC and odds-ratio comparison.
    eot_cols = list(MILESTONE_FEATURES["eot"])
    logit_auc, logit_odds = _fit_statsmodels_logit_baseline(
        df.iloc[idx_train][eot_cols],
        y_train,
        # Evaluate the Logit baseline on the identical holdout test split.
        df.iloc[idx_test][eot_cols],
        y_test,
    )

    # Initialize per-milestone evaluation containers and EOT production-scoring holders.
    milestone_evals: dict[str, MilestoneEvaluation] = {}
    scored_eot_probs: NDArray[np.float64] | None = None
    scored_eot_shap: list[str] | None = None
    eot_booster: xgb.Booster | None = None

    # Configure MLflow tracking URI and experiment when a reachable server is available.
    mlflow_active = resolved_mlflow_uri is not None
    if resolved_mlflow_uri is not None:
        mlflow.set_tracking_uri(resolved_mlflow_uri)
        mlflow.set_experiment("eduoss_student_retention_lifecycle")
        # Suppress noisy MLflow environment-inference warnings in headless runs.
        logging.getLogger("mlflow.utils.environment").setLevel(logging.ERROR)

    # Open a parent MLflow run (or no-op context offline) to group all four milestone runs.
    parent_ctx = mlflow.start_run(run_name=run_id) if mlflow_active else nullcontext()
    with parent_ctx:
        if mlflow_active:
            # Log cohort sizing, resampling config, and excluded protected attributes at parent scope.
            mlflow.log_params(
                {
                    "source_kind": source_kind,
                    "row_count": len(df),
                    "train_rows": int(idx_train.shape[0]),
                    # Record test split size, TomekLinks flag, and held-out protected columns.
                    "test_rows": int(idx_test.shape[0]),
                    "use_tomek_links": use_tomek_links,
                    "protected_attributes_excluded": ",".join(sorted(PROTECTED_ATTRIBUTES)),
                }
            )
            # Log baseline AUC alongside L2 sensitivity and fairness governance tags.
            mlflow.log_metric("logit_baseline_auc", logit_auc)
            mlflow.set_tag("sensitivity_level", "L2_Deidentified_Pseudonymous")
            mlflow.set_tag("fairness_framework", "fairlearn.metrics.MetricFrame")
            try:
                # Register a 500-row EOT training sample as an MLflow dataset lineage input.
                ds_source = source_kind.split(":", 1)[1] if ":" in source_kind else source_kind
                ds = mlflow_from_pandas(
                    pd.DataFrame(df[list(MILESTONE_FEATURES["eot"]) + ["attrited_y2"]].head(500)),
                    source=ds_source,
                    # Name the dataset and bind the binary attrition target column.
                    name="student_retention_lifecycle",
                    targets="attrited_y2",
                )
                mlflow.log_input(ds, context="training")
            except (ValueError, TypeError, RuntimeError):
                # Non-fatal if MLflow dataset metadata serialization fails on older servers.
                pass

        # Collect per-stage confusion matrix counts while iterating through all four milestones.
        stage_cm_rows: list[dict[str, int | str]] = []
        for stage, feats in MILESTONE_FEATURES.items():
            # Slice stage-specific training features and optionally clean class boundary via TomekLinks.
            feat_list = list(feats)
            x_tr = df.iloc[idx_train][feat_list].to_numpy(dtype=np.float64)
            y_tr_fit = y_train
            if use_tomek_links and x_tr.shape[0] >= 40 and np.unique(y_train).shape[0] == 2:
                # Undersample ambiguous majority-class borderline examples only when both classes exist.
                resampled = TomekLinks(sampling_strategy="majority").fit_resample(x_tr, y_train)
                x_tr = np.asarray(resampled[0], dtype=np.float64)
                y_tr_fit = np.asarray(resampled[1], dtype=np.int64)
            # Extract calibration, test, and full-cohort matrices for the current milestone.
            x_cal = df.iloc[idx_cal][feat_list].to_numpy(dtype=np.float64)
            x_te = df.iloc[idx_test][feat_list].to_numpy(dtype=np.float64)
            x_all = df[feat_list].to_numpy(dtype=np.float64)

            # Build histogram-quantized training matrix and inference DMatrices with feature names.
            dtrain = xgb.QuantileDMatrix(x_tr, label=y_tr_fit, feature_names=feat_list)
            dcal = xgb.DMatrix(x_cal, feature_names=feat_list)
            dtest = xgb.DMatrix(x_te, feature_names=feat_list)
            dall = xgb.DMatrix(x_all, feature_names=feat_list)

            # Configure shallow regularized histogram trees to curb overfitting on cohort slices.
            params: dict[str, Any] = {
                "objective": "binary:logistic",
                "eval_metric": "logloss",
                "tree_method": "hist",
                # Tree depth, learning rate, and subsampling controls for stable probability estimates.
                "max_depth": 4,
                "eta": 0.07,
                "subsample": 0.8,
                # Feature subsampling, leaf minimum weight, and fixed RNG seed for reproducibility.
                "colsample_bytree": 0.8,
                "min_child_weight": 6,
                "seed": 42,
            }
            # Train booster and generate uncalibrated probabilities across calibration, test, and full sets.
            booster = xgb.train(params, dtrain, num_boost_round=75)
            raw_cal = np.asarray(booster.predict(dcal), dtype=np.float64)
            raw_test = np.asarray(booster.predict(dtest), dtype=np.float64)
            raw_all = np.asarray(booster.predict(dall), dtype=np.float64)

            # Apply Platt scaling on the calibration fold when both outcome classes appear.
            if np.unique(y_cal).shape[0] > 1:
                cal = LogisticRegression(solver="lbfgs")
                cal.fit(raw_cal.reshape(-1, 1), y_cal)
                # Map raw booster scores to calibrated probabilities for test and full scoring sets.
                cal_test = np.asarray(cal.predict_proba(raw_test.reshape(-1, 1))[:, 1], dtype=np.float64)
                cal_all = np.asarray(cal.predict_proba(raw_all.reshape(-1, 1))[:, 1], dtype=np.float64)
            else:
                # Retain raw booster probabilities if the calibration fold is single-class.
                cal_test, cal_all = raw_test, raw_all

            # Threshold calibrated risk probabilities and compute discrimination and calibration metrics.
            preds_test = (cal_test >= RISK_DECISION_THRESHOLD).astype(np.int64)
            # Fall back to 0.5 ROC-AUC if the holdout slice contains only one outcome class.
            auc = (
                round(float(np.asarray(roc_auc_score(y_test, cal_test)).item()), 4)
                if np.unique(y_test).shape[0] > 1
                else 0.5
            )
            # Compute Brier score and expected calibration error on the holdout test split.
            brier = round(float(brier_score_loss(y_test, cal_test)), 4)
            ece = compute_expected_calibration_error(y_test, cal_test)

            # Assemble held-out protected and campus subgroup labels strictly for post-hoc Fairlearn auditing.
            pell_sens = np.where(df.iloc[idx_test]["is_pell"].to_numpy() == 1, "Pell", "Non-Pell").astype(object)
            fg_sens = np.where(df.iloc[idx_test]["is_first_gen"].to_numpy() == 1, "First-Gen", "Continuing-Gen").astype(object)
            camp_sens = df.iloc[idx_test]["entry_campus_code"].astype(str).to_numpy(dtype=object)

            # Measure demographic parity and equalized odds gaps across Pell, First-Gen, and campus cohorts.
            pell_dp, pell_eo, pell_by_grp = audit_fairlearn_groups(y_test, preds_test, pell_sens)
            fg_dp, fg_eo, _ = audit_fairlearn_groups(y_test, preds_test, fg_sens)
            _, _, camp_by_grp = audit_fairlearn_groups(y_test, preds_test, camp_sens)

            # Compute TreeSHAP attributions on up to 600 test students to rank global risk drivers.
            explainer = shap.TreeExplainer(booster)
            shap_sample_n = min(600, x_te.shape[0])
            sv_test = np.asarray(explainer.shap_values(x_te[:shap_sample_n]), dtype=np.float64)
            base_val = float(np.asarray(explainer.expected_value, dtype=np.float64).reshape(-1)[-1])
            # Average absolute SHAP magnitudes and keep the top five features for reporting.
            mean_abs = np.mean(np.abs(sv_test), axis=0)
            top_shap = {
                feat_list[i]: round(float(mean_abs[i]), 5)
                for i in np.argsort(mean_abs)[::-1][:5]
            }

            # Record confusion-matrix cell counts for the cross-milestone trajectory plot.
            stage_cm_rows.append(
                {
                    "label": stage,
                    "tn": int(np.sum((y_test == 0) & (preds_test == 0))),
                    "fp": int(np.sum((y_test == 0) & (preds_test == 1))),
                    # Track true positives and false negatives at the operational decision threshold.
                    "tp": int(np.sum((y_test == 1) & (preds_test == 1))),
                    "fn": int(np.sum((y_test == 1) & (preds_test == 0))),
                }
            )

            # Package milestone performance, equity disparities, and SHAP summaries into a frozen record.
            ev = MilestoneEvaluation(
                milestone=stage,
                feature_count=len(feat_list),
                roc_auc=auc,
                # Store probability calibration diagnostics alongside discrimination AUC.
                brier_score=brier,
                expected_calibration_error=ece,
                pell_dp_diff=pell_dp,
                # Store Pell equalized odds and First-Gen fairness parity gaps.
                pell_eo_diff=pell_eo,
                first_gen_dp_diff=fg_dp,
                first_gen_eo_diff=fg_eo,
                # Flag a fairness alert whenever any protected parity disparity breaches the policy threshold.
                fairness_alert=bool(
                    max(pell_dp, pell_eo, fg_dp, fg_eo) > FAIRNESS_PARITY_ALERT_THRESHOLD
                ),
                # Attach ranked SHAP drivers and per-subgroup Fairlearn audit breakdowns.
                top_shap_drivers=top_shap,
                fairlearn_pell_by_group=pell_by_grp,
                fairlearn_campus_by_group=camp_by_grp,
            )
            milestone_evals[stage] = ev

            # Retain the EOT booster and compute per-student top-3 SHAP explanations for export.
            if stage == "eot":
                eot_booster = booster
                scored_eot_probs = cal_all
                sv_all = np.asarray(explainer.shap_values(x_all), dtype=np.float64)
                # Serialize each student's three strongest signed SHAP contributions as compact JSON.
                scored_eot_shap = [
                    json.dumps(
                        {
                            feat_list[j]: round(float(sv_all[row_i, j]), 4)
                            # Order features by descending absolute SHAP magnitude per student row.
                            for j in np.argsort(np.abs(sv_all[row_i]))[::-1][:3]
                        }
                    )
                    for row_i in range(sv_all.shape[0])
                ]

            # Log nested per-milestone metrics, explainability visuals, and Fairlearn tables to MLflow.
            if mlflow_active:
                mlflow.log_metric(f"auc_{stage}", auc)
                with mlflow.start_run(run_name=f"{run_id}_{stage}", nested=True):
                    # Record milestone feature inventory and split row counts on the child run.
                    mlflow.log_params(
                        {
                            "milestone": stage,
                            "feature_count": len(feat_list),
                            "features": ",".join(feat_list),
                            # Capture exact train/test sizes after optional TomekLinks resampling.
                            "train_rows": int(x_tr.shape[0]),
                            "test_rows": int(x_te.shape[0]),
                        }
                    )
                    # Record discrimination, calibration, and protected-group parity metrics.
                    mlflow.log_metrics(
                        {
                            "roc_auc": auc,
                            "brier_score": brier,
                            "ece": ece,
                            # Track Pell and First-Gen demographic parity and equalized odds diffs.
                            "pell_dp_diff": pell_dp,
                            "pell_eo_diff": pell_eo,
                            "first_gen_dp_diff": fg_dp,
                            "first_gen_eo_diff": fg_eo,
                        }
                    )
                    # Generate and upload ROC, calibration, SHAP, and campus-equity plots for this stage.
                    generate_explainability_bundle(
                        prefix=f"student_retention_{stage}",
                        title_prefix=f"{stage.upper()} Retention Risk",
                        out_dir=out_dir,
                        # Pass ground-truth labels, calibrated probabilities, and sampled SHAP arrays.
                        y_true=y_test,
                        y_prob=cal_test,
                        x_eval=x_te[:shap_sample_n],
                        shap_values=sv_test,
                        # Provide SHAP baseline, feature metadata, and operating threshold.
                        base_value=base_val,
                        feature_names=feat_list,
                        threshold=RISK_DECISION_THRESHOLD,
                        roc_auc=auc,
                        # Include calibration scores and campus-level Fairlearn metrics for plotting.
                        brier_score=brier,
                        ece=ece,
                        subgroup_metrics=camp_by_grp,
                        subgroup_title="Multi-Campus Equity Audit",
                        # Enable MLflow artifact logging for the generated plot bundle.
                        mlflow_active=True,
                    )
                    # Persist and upload full Fairlearn subgroup audit tables as JSON.
                    fl_file = out_dir / f"student_retention_{stage}_fairlearn.json"
                    fl_file.write_text(
                        json.dumps({"pell": pell_by_grp, "campus": camp_by_grp}, indent=2),
                        encoding="utf-8",
                    )
                    # Upload the Fairlearn JSON artifact and mark MLflow logging as active.
                    mlflow.log_artifact(str(fl_file), artifact_path="fairlearn")
                mlflow_logged = True
            elif stage == "eot":
                # Still materialize local EOT explainability visuals when running without MLflow.
                generate_explainability_bundle(
                    prefix="student_retention_eot",
                    title_prefix="EOT Retention Risk",
                    out_dir=out_dir,
                    # Supply holdout ground truth, calibrated EOT probabilities, and SHAP inputs.
                    y_true=y_test,
                    y_prob=cal_test,
                    x_eval=x_te[:shap_sample_n],
                    shap_values=sv_test,
                    # Bind TreeSHAP base value, feature names, and risk decision threshold.
                    base_value=base_val,
                    feature_names=feat_list,
                    threshold=RISK_DECISION_THRESHOLD,
                    roc_auc=auc,
                    # Pass calibration metrics and multi-campus equity tables without MLflow upload.
                    brier_score=brier,
                    ece=ece,
                    subgroup_metrics=camp_by_grp,
                    subgroup_title="Multi-Campus Equity Audit",
                    # Keep artifact writes local-only when MLflow is inactive.
                    mlflow_active=False,
                )

        # Verify EOT scoring completed and mirror the input feature snapshot into `out_dir`.
        assert scored_eot_probs is not None and scored_eot_shap is not None
        features_pq = out_dir / "student_retention_lifecycle.parquet"
        if parquet_path is None or parquet_path.resolve() != features_pq.resolve():
            pq.write_table(raw_table, features_pq, compression="zstd")

        # Bucket calibrated EOT attrition probabilities into advisor-facing risk tiers.
        risk_tiers = [
            "HIGH" if p >= 0.45 else ("MODERATE" if p >= RISK_DECISION_THRESHOLD else "LOW")
            for p in scored_eot_probs
        ]
        # Assemble the pseudonymized student-level predictions and SHAP explanations Arrow table.
        pred_table = pa.table(
            {
                "student_key": df["student_key"].astype(str).tolist(),
                "cohort_year": df["cohort_year"].astype(int).tolist(),
                "cohort_admit_type_code": df["cohort_admit_type_code"].astype(str).tolist(),
                # Preserve institutional grouping keys for downstream BI slicing without PII.
                "entry_campus_code": df["entry_campus_code"].astype(str).tolist(),
                "entry_college_code": df["entry_college_code"].astype(str).tolist(),
                "predicted_attrition_prob_eot": [round(float(p), 6) for p in scored_eot_probs],
                # Attach discretized risk tier, per-student SHAP JSON, and model run stamp.
                "risk_tier": risk_tiers,
                "top_shap_drivers": scored_eot_shap,
                "model_version": [run_id] * len(df),
            }
        )
        # Write compressed student-level risk predictions to Parquet for BI consumption.
        preds_pq = out_dir / "student_retention_lifecycle_predictions.parquet"
        pq.write_table(pred_table, preds_pq, compression="zstd")

        # Build the governance model card capturing provenance, exclusions, baseline, and stage metrics.
        model_card = {
            "model_name": "student_retention_lifecycle_xgboost",
            "run_id": run_id,
            "generated_at_utc": datetime.now(UTC).isoformat(),
            # Record input provenance, sensitivity tier, and held-out protected attributes.
            "source_kind": source_kind,
            "sensitivity_level": "L2_Deidentified_Pseudonymous",
            "protected_attributes_excluded_from_training": sorted(PROTECTED_ATTRIBUTES),
            # Document fairness framework and cohort split row counts.
            "fairness_framework": "fairlearn.metrics.MetricFrame",
            "row_count": len(df),
            "train_rows": int(idx_train.shape[0]),
            # Summarize overall attrition base rate and statsmodels Logit benchmark results.
            "test_rows": int(idx_test.shape[0]),
            "attrition_rate": round(float(np.mean(y_all)), 4),
            "statsmodels_logit_baseline_auc": logit_auc,
            # Embed top odds ratios and full per-milestone evaluation dictionaries.
            "statsmodels_logit_top_odds_ratios": logit_odds,
            "milestones": {k: asdict(v) for k, v in milestone_evals.items()},
        }
        # Persist the JSON model card to disk and retain raw bytes for MinIO upload.
        card_path = out_dir / "student_retention_lifecycle_model_card.json"
        card_bytes = json.dumps(model_card, indent=2).encode("utf-8")
        card_path.write_bytes(card_bytes)

        # Render the life-cycle AUC lift and Pell fairness trajectory chart across milestones.
        prog_png_path = out_dir / "student_retention_lifecycle_progression.png"
        prog_png_path.write_bytes(
            render_lifecycle_progression_png(
                [
                    {
                        # Pack per-milestone AUC and Pell parity metrics for progression plotting.
                        "milestone": k,
                        "roc_auc": v.roc_auc,
                        "pell_dp_diff": v.pell_dp_diff,
                        "pell_eo_diff": v.pell_eo_diff,
                    }
                    # Iterate through milestones in life-cycle chronological order.
                    for k, v in milestone_evals.items()
                ],
                # Overlay the statsmodels Logit benchmark line and descriptive chart title.
                logit_auc,
                "Student Retention Life-Cycle — Stage Lift & Fairlearn Equity Audit",
            )
        )
        # Render the confusion-matrix evolution plot across adm -> cen -> mid -> eot stages.
        cm_stage_png_path = out_dir / "student_retention_confusion_matrix_by_stage.png"
        cm_stage_png_path.write_bytes(
            # Save the rendered multi-stage confusion matrix PNG bytes directly to disk.
            render_confusion_matrix_by_stage_png(
                stage_cm_rows,
                "Confusion Matrix Trajectory Across Semester Milestones",
            )
        )

        # Register the EOT XGBoost booster in MLflow and promote its alias only if fairness passes.
        if mlflow_active and resolved_mlflow_uri is not None and eot_booster is not None:
            eot_feats = list(MILESTONE_FEATURES["eot"])
            sample_df = df.iloc[idx_test[:5]][eot_feats]
            sig = infer_signature(sample_df, scored_eot_probs[idx_test[:5]])
            # Log the UBJ booster with inferred signature, input example, and pinned runtime versions.
            mlflow_xgboost.log_model(
                eot_booster,
                artifact_path="model",
                registered_model_name="student_retention_lifecycle_xgboost",
                # Attach schema signature, sample payload, and portable UBJ serialization format.
                signature=sig,
                input_example=sample_df.iloc[:3],
                model_format="ubj",
                # Pin core numerical dependencies to match the training environment.
                pip_requirements=[
                    f"xgboost=={xgb.__version__}",
                    f"numpy=={np.__version__}",
                    f"scikit-learn=={sklearn.__version__}",
                    # Pin pandas to keep signature DataFrame deserialization consistent.
                    f"pandas=={pd.__version__}",
                ],
            )
            # Attach the JSON model card and life-cycle plots to the parent MLflow run.
            mlflow.log_artifact(str(card_path), artifact_path="model_card")
            mlflow.log_artifact(str(prog_png_path), artifact_path="plots")
            mlflow.log_artifact(str(cm_stage_png_path), artifact_path="plots")
            # Look up the newly registered version to apply fairness-gated alias promotion.
            model_versions = MlflowClient(tracking_uri=resolved_mlflow_uri).search_model_versions(
                "name='student_retention_lifecycle_xgboost'"
            )
            if model_versions:
                # Select the highest version integer and gate alias assignment on EOT fairness status.
                latest_mv = max(model_versions, key=lambda mv: int(mv.version))
                register_model_alias_if_fair(
                    resolved_mlflow_uri,
                    "student_retention_lifecycle_xgboost",
                    # Pass the latest registered version string and EOT fairness alert flag.
                    str(latest_mv.version),
                    fairness_alert=milestone_evals["eot"].fairness_alert,
                )

    # Optionally publish features, predictions, and model card artifacts to MinIO object storage.
    minio_logged = False
    if upload_to_minio:
        # Upload the Zstd feature snapshot to the features bucket.
        ok_f = upload_bytes_to_minio(
            "lakehouse-ml-features",
            f"student_retention/{run_id}_features.parquet",
            # Stream raw feature Parquet bytes with binary octet-stream MIME type.
            features_pq.read_bytes(),
            "application/octet-stream",
        )
        # Upload student-level EOT risk predictions and SHAP explanations to the models bucket.
        ok_p = upload_bytes_to_minio(
            "lakehouse-ml-models",
            f"student_retention/{run_id}_predictions.parquet",
            # Stream compressed prediction Parquet bytes to the ML models bucket.
            preds_pq.read_bytes(),
            "application/octet-stream",
        )
        # Upload the JSON model card alongside predictions and verify all three uploads succeeded.
        ok_c = upload_bytes_to_minio(
            "lakehouse-ml-models",
            f"student_retention/{run_id}_model_card.json",
            # Upload pre-encoded UTF-8 JSON model card bytes.
            card_bytes,
            "application/json",
        )
        minio_logged = ok_f and ok_p and ok_c

    # Return the immutable pipeline report summarizing metrics, governance status, and artifact paths.
    return RetentionLifecycleReport(
        run_id=run_id,
        source_kind=source_kind,
        row_count=len(df),
        # Report temporal split sizes and overall cohort year-2 attrition rate.
        train_rows=int(idx_train.shape[0]),
        test_rows=int(idx_test.shape[0]),
        attrition_rate=round(float(np.mean(y_all)), 4),
        # Include statsmodels Logit baseline comparison and all four milestone evaluations.
        logit_baseline_auc=logit_auc,
        logit_top_odds_ratios=logit_odds,
        milestones=milestone_evals,
        # Record external tracking/storage outcomes and local output file locations.
        mlflow_logged=mlflow_logged,
        minio_logged=minio_logged,
        features_parquet_path=str(features_pq),
        # Expose final predictions Parquet and governance model card paths.
        predictions_parquet_path=str(preds_pq),
        model_card_path=str(card_path),
    )


def main() -> int:
    """Parse CLI arguments, execute the life-cycle retention pipeline, and print JSON results.

    Returns:
        Process exit code (`0` on successful pipeline completion).
    """
    # Define CLI flags for input data sources, output directory, resampling, and MinIO upload.
    parser = argparse.ArgumentParser(description="Run individual-level life-cycle student retention XGBoost pipeline.")
    parser.add_argument("--parquet", type=Path, default=None, help="Path to Tabularis-exported Parquet feature file")
    parser.add_argument("--duckdb", type=Path, default=None, help="Path to Analyst DuckDB snapshot")
    # Add export path override, TomekLinks toggle, and offline MinIO bypass flag.
    parser.add_argument("--export-dir", type=Path, default=None, help="Output directory for Parquet & model card")
    parser.add_argument("--tomek-links", action="store_true", help="Apply imbalanced-learn TomekLinks undersampling")
    parser.add_argument("--no-minio", action="store_true", help="Skip MinIO S3 artifact upload")
    args = parser.parse_args()

    # Auto-discover the default Tabularis Parquet handoff when no explicit input flag is passed.
    default_pq = args.parquet
    if default_pq is None and args.duckdb is None and DEFAULT_RETENTION_PARQUET.is_file():
        default_pq = DEFAULT_RETENTION_PARQUET

    # Execute the full life-cycle pipeline with parsed runtime options.
    report = run_student_retention_lifecycle_pipeline(
        parquet_path=default_pq,
        analyst_duckdb_path=args.duckdb,
        export_dir=args.export_dir,
        # Forward resampling and MinIO upload toggles to the pipeline runner.
        use_tomek_links=args.tomek_links,
        upload_to_minio=not args.no_minio,
    )
    # Emit the structured pipeline summary as formatted JSON to stdout.
    print(json.dumps(asdict(report), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
