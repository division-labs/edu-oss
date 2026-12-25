"""Gateway & Developmental Course DFW Risk XGBoost Pipeline (Issue #123).

Implements strictly L2-de-identified Arrow zero-copy feature extraction from
`main_gold.mart_course_bottlenecks`, `main_gold.mart_ipeds_retention`, and
`main_gold.dim_institutional_calendar`, training with `xgboost.QuantileDMatrix`,
Platt probability calibration, `shap.TreeExplainer` attributions, Pell-cohort
demographic parity fairness auditing, and dual MLflow / MinIO model-card logging.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sys
import warnings
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import mlflow
import mlflow.xgboost as mlflow_xgboost
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import sklearn
import xgboost as xgb
from mlflow import MlflowClient
from mlflow.models import infer_signature
from numpy.typing import NDArray
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.model_selection import GroupShuffleSplit, train_test_split

with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message=".*IProgress not found.*")
    import shap

_ML_PARENT = Path(__file__).resolve().parents[1]
if str(_ML_PARENT) not in sys.path:
    sys.path.insert(0, str(_ML_PARENT))

from ml.ml_common import (
    DEFAULT_EXPORT_DIR,
    FAIRNESS_PARITY_ALERT_THRESHOLD,
    FORBIDDEN_PII_COLUMNS as FORBIDDEN_PII_COLUMNS,
    REPO_ROOT,
    assert_no_direct_pii,
    audit_fairlearn_groups,
    compute_expected_calibration_error,
    generate_explainability_bundle,
    register_model_alias_if_fair,
    resolve_mlflow_tracking_uri,
    upload_bytes_to_minio,
)

HIGH_DFW_THRESHOLD_PCT = 20.0

FEATURE_COLUMNS: tuple[str, ...] = (
    "enrollment_n",
    "sch_by_class_campus",
    "is_gateway_course_num",
    "is_developmental_num",
    "is_summer_term_num",
    "college_pell_share_pct",
    "college_retention_rate_pct",
    "term_seq_num",
)


@dataclass(frozen=True)
class GatewayDfwMetrics:
    """Evaluation, calibration, and equity metrics for a trained Gateway DFW model."""

    run_id: str
    row_count: int
    positive_rate: float
    roc_auc: float
    brier_score: float
    expected_calibration_error: float
    demographic_parity_diff: float
    equalized_opportunity_diff: float
    fairness_alert: bool
    mlflow_logged: bool
    minio_logged: bool
    features_parquet_path: str
    predictions_parquet_path: str
    model_card_path: str


def resolve_duckdb_path(explicit_path: Path | None = None) -> Path:
    """Resolve the active DuckDB lakehouse path using precedence rules.

    Checks an explicit caller path first, then ``DUCKDB_PATH``, then the full
    writable lakehouse file, and finally the read-only BI snapshot.

    Args:
        explicit_path: Optional caller-supplied path to a DuckDB database file.

    Returns:
        Resolved path to the selected DuckDB database file.
    """
    # Honor an explicit caller override before inspecting environment or defaults.
    if explicit_path is not None:
        return explicit_path.resolve()
    # Check the DUCKDB_PATH environment variable for containerized or CI overrides.
    raw = os.getenv("DUCKDB_PATH", "").strip()
    if raw:
        candidate = Path(raw)
        return candidate if candidate.is_absolute() else (REPO_ROOT / candidate).resolve()
    # Prefer the full lakehouse when present; otherwise fall back to the BI copy.
    full_db = REPO_ROOT / "data" / "university_lakehouse.duckdb"
    if full_db.is_file():
        return full_db
    return REPO_ROOT / "data" / "bi" / "university_lakehouse_bi.duckdb"


def extract_l2_feature_table(duckdb_path: Path) -> pa.Table:
    """Extract strictly L2 de-identified course/cohort features via DuckDB Arrow zero-copy.

    Joins course bottleneck metrics with college-level IPEDS retention and Pell
    aggregates plus institutional calendar metadata, then verifies no direct PII
    columns are present.

    Args:
        duckdb_path: Path to the DuckDB lakehouse database file.

    Returns:
        PyArrow table containing L2-safe course, term, and college-cohort features.

    Raises:
        FileNotFoundError: If ``duckdb_path`` does not exist on disk.
        ValueError: If ``main_gold.mart_course_bottlenecks`` returns zero rows.
    """
    # Fail early if the expected DuckDB lakehouse file is missing.
    if not duckdb_path.is_file():
        raise FileNotFoundError(f"DuckDB lakehouse not found: {duckdb_path}")

    # Open read-only so concurrent BI readers are never blocked during extraction.
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        # Join course bottlenecks with college Pell/retention priors and term flags.
        query = """
        WITH college_retention AS (
            SELECT
                entry_college_code AS college_code,
                COALESCE(
                    100.0 * SUM(CASE WHEN is_entry_pell_eligible THEN COALESCE(cohort_n_suppressed, 0) ELSE 0 END)
                    / NULLIF(SUM(COALESCE(cohort_n_suppressed, 0)), 0),
                    25.0
                ) AS college_pell_share_pct,
                COALESCE(AVG(retention_rate_pct), 75.0) AS college_retention_rate_pct
            FROM main_gold.mart_ipeds_retention
            GROUP BY 1
        ),
        term_calendar AS (
            SELECT
                term_code,
                MAX(term_seq) AS term_seq_num,
                MAX(CASE WHEN term_season_name = 'SUMMER' THEN 1 ELSE 0 END) AS is_summer_term_num
            FROM main_gold.dim_institutional_calendar
            WHERE term_code IS NOT NULL
            GROUP BY 1
        )
        SELECT
            b.term_code,
            b.class_campus_code,
            b.college_code,
            b.dept_code,
            b.subject_code,
            b.course_number,
            b.course_title,
            b.is_gateway_course,
            b.is_developmental,
            CAST(b.enrollment_n AS BIGINT) AS enrollment_n,
            CAST(b.sch_by_class_campus AS DOUBLE) AS sch_by_class_campus,
            CAST(b.dfw_rate_pct AS DOUBLE) AS dfw_rate_pct,
            CASE WHEN b.is_gateway_course THEN 1.0 ELSE 0.0 END AS is_gateway_course_num,
            CASE WHEN b.is_developmental THEN 1.0 ELSE 0.0 END AS is_developmental_num,
            COALESCE(CAST(tc.is_summer_term_num AS DOUBLE), CASE WHEN RIGHT(b.term_code, 1) = '2' THEN 1.0 ELSE 0.0 END) AS is_summer_term_num,
            COALESCE(CAST(cr.college_pell_share_pct AS DOUBLE), 25.0) AS college_pell_share_pct,
            COALESCE(CAST(cr.college_retention_rate_pct AS DOUBLE), 75.0) AS college_retention_rate_pct,
            COALESCE(CAST(tc.term_seq_num AS DOUBLE), CAST(b.term_code AS DOUBLE)) AS term_seq_num
        FROM main_gold.mart_course_bottlenecks AS b
        LEFT JOIN college_retention AS cr
            ON b.college_code = cr.college_code
        LEFT JOIN term_calendar AS tc
            ON b.term_code = tc.term_code
        ORDER BY b.term_code, b.class_campus_code, b.subject_code, b.course_number
        """
        # Materialize the query result directly into Arrow memory without pandas copying.
        arrow_table = con.sql(query).to_arrow_table()
    finally:
        con.close()

    # Enforce L2 privacy guardrails and confirm training data is non-empty.
    assert_no_direct_pii(arrow_table.column_names)
    if arrow_table.num_rows == 0:
        raise ValueError("main_gold.mart_course_bottlenecks returned 0 rows; cannot train ML model.")
    return arrow_table


def compute_pell_fairness_metrics(
    y_true: NDArray[np.int64],
    y_prob: NDArray[np.float64],
    college_pell_share: NDArray[np.float64],
) -> tuple[float, float]:
    """Compute Fairlearn Demographic Parity and Equal Opportunity across Pell-share cohorts.

    Args:
        y_true: Binary ground-truth high-DFW labels (0 or 1).
        y_prob: Calibrated predicted probabilities for the high-DFW class.
        college_pell_share: College-level Pell-eligible share percentages aligned with ``y_true``.

    Returns:
        Tuple of ``(demographic_parity_diff, equalized_opportunity_diff)`` comparing
        median-split high-Pell and low-Pell college cohorts.
    """
    # Validate aligned 1-D inputs and split cohorts at the median college Pell share.
    assert y_true.shape == y_prob.shape == college_pell_share.shape
    median_pell = float(np.median(college_pell_share))
    groups = np.where(college_pell_share >= median_pell, "high_pell", "low_pell").astype(object)
    # Threshold probabilities at 0.5 and delegate disparity calculation to Fairlearn.
    y_pred = (y_prob >= 0.5).astype(np.int64)
    dp_diff, eo_diff, _ = audit_fairlearn_groups(y_true, y_pred, groups)
    return dp_diff, eo_diff


def _build_feature_matrix(feature_table: pa.Table) -> tuple[NDArray[np.float64], NDArray[np.int64]]:
    """Convert an L2 Arrow feature table into a dense float64 matrix and binary labels.

    Args:
        feature_table: PyArrow table containing ``FEATURE_COLUMNS`` and ``dfw_rate_pct``.

    Returns:
        Tuple ``(x_mat, y_vec)`` of finite float64 features and binary high-DFW labels.
    """
    # Extract ordered model feature columns into float64 NumPy arrays.
    cols = [
        np.asarray(feature_table.column(name).to_numpy(zero_copy_only=False), dtype=np.float64)
        for name in FEATURE_COLUMNS
    ]
    # Stack into a 2-D matrix and replace any NaN/Inf entries with finite zeros.
    x_mat = np.column_stack(cols).astype(np.float64, copy=False)
    x_mat = np.nan_to_num(x_mat, nan=0.0, posinf=0.0, neginf=0.0)
    # Derive binary high-DFW target labels using the institutional bottleneck threshold.
    dfw_arr = np.asarray(feature_table.column("dfw_rate_pct").to_numpy(zero_copy_only=False), dtype=np.float64)
    y_vec = (np.nan_to_num(dfw_arr, nan=0.0) >= HIGH_DFW_THRESHOLD_PCT).astype(np.int64)
    return x_mat, y_vec


def _resolve_mlflow_tracking_uri(tracking_uri: str) -> str | None:
    """Resolve and verify reachability of an MLflow tracking URI.

    Args:
        tracking_uri: Candidate MLflow tracking URI string.

    Returns:
        Reachable tracking URI string, or ``None`` if unavailable.
    """
    # Delegate tracking URI probing to the shared ML utility module.
    return resolve_mlflow_tracking_uri(tracking_uri)


def _mlflow_reachable(tracking_uri: str) -> bool:
    """Check whether an MLflow tracking server is reachable at the given URI.

    Args:
        tracking_uri: Candidate MLflow tracking URI string.

    Returns:
        ``True`` when the tracking server responds, otherwise ``False``.
    """
    # Treat a resolved non-None URI as a reachable MLflow server.
    return resolve_mlflow_tracking_uri(tracking_uri) is not None


def _upload_bytes_to_minio(bucket: str, object_name: str, payload: bytes, content_type: str) -> bool:
    """Upload raw artifact bytes to a MinIO object storage bucket.

    Args:
        bucket: Target MinIO bucket name.
        object_name: Object key path inside the bucket.
        payload: Serialized file bytes to upload.
        content_type: MIME content type for object metadata.

    Returns:
        ``True`` if the upload succeeded, otherwise ``False``.
    """
    # Delegate S3/MinIO object uploads to the shared ML storage helper.
    return upload_bytes_to_minio(bucket, object_name, payload, content_type)


def _split_grouped_temporal_train_cal_test(
    feature_table: pa.Table,
    y_vec: NDArray[np.int64],
) -> tuple[NDArray[np.int64], NDArray[np.int64], NDArray[np.int64]]:
    """Split rows into non-leaking train, calibration, and evaluation indices.

    Prefers a forward-in-time holdout by ``term_seq_num``; falls back to
    course-grouped splitting by ``college|subject|course_number`` and then
    stratified random splitting when sample or class counts are small.

    Args:
        feature_table: PyArrow feature table containing course identity and term columns.
        y_vec: Binary target labels aligned with ``feature_table`` rows.

    Returns:
        Tuple ``(idx_train, idx_cal, idx_test)`` of 1-D int64 index arrays.
    """
    # Build positional indices and read course identity columns for group keys.
    n_rows = y_vec.shape[0]
    idx_all = np.arange(n_rows, dtype=np.int64)
    colleges = feature_table.column("college_code").to_pylist()
    subjects = feature_table.column("subject_code").to_pylist()
    # Combine college, subject, and course number into a composite course group key.
    numbers = feature_table.column("course_number").to_pylist()
    groups = np.array([f"{c}|{s}|{n}" for c, s, n in zip(colleges, subjects, numbers, strict=True)])
    term_seqs = np.asarray(feature_table.column("term_seq_num").to_numpy(zero_copy_only=False), dtype=np.float64)

    # Track resolved train/holdout splits so fallback tiers run only when needed.
    idx_train: NDArray[np.int64] | None = None
    idx_holdout: NDArray[np.int64] | None = None

    # Prefer temporal holdout on later term(s) when >= 3 distinct terms exist and both splits hold both classes.
    unique_terms = np.unique(term_seqs)
    if unique_terms.shape[0] >= 3:
        cutoff_idx = max(1, int(len(unique_terms) * 0.7))
        cutoff_term = unique_terms[cutoff_idx]
        # Partition earlier terms into training and recent terms into holdout.
        cand_train = idx_all[term_seqs < cutoff_term]
        cand_hold = idx_all[term_seqs >= cutoff_term]
        # Accept the temporal split only when both halves meet size and dual-class floors.
        if (
            cand_train.shape[0] >= 4
            and cand_hold.shape[0] >= 2
            and np.unique(y_vec[cand_train]).shape[0] >= 2
            # Ensure the future holdout window contains both positive and negative classes.
            and np.unique(y_vec[cand_hold]).shape[0] >= 2
        ):
            idx_train, idx_holdout = cand_train, cand_hold

    # Otherwise split by course group (`college|subject|number`) so the same course never leaks across train/val.
    if idx_train is None or idx_holdout is None:
        unique_groups = np.unique(groups)
        if unique_groups.shape[0] >= 4:
            gss = GroupShuffleSplit(n_splits=1, test_size=0.30, random_state=42)
            # Materialize the grouped split and retain it only when both classes appear in both halves.
            tr_pos, ho_pos = next(gss.split(idx_all, y_vec, groups=groups))
            if np.unique(y_vec[tr_pos]).shape[0] >= 2 and np.unique(y_vec[ho_pos]).shape[0] >= 2:
                idx_train, idx_holdout = idx_all[tr_pos], idx_all[ho_pos]

    # Final fallback: stratified random split when temporal and grouped splits lack class coverage.
    if idx_train is None or idx_holdout is None:
        stratify_arg: NDArray[np.int64] | None = (
            y_vec if int(np.min(np.bincount(y_vec))) >= 2 else None
        )
        # Partition 70/30 with a fixed seed for deterministic offline reproducibility.
        tr_split, ho_split = train_test_split(
            idx_all,
            test_size=0.30,
            random_state=42,
            # Stratify only when every class has at least two observations.
            stratify=stratify_arg,
        )
        idx_train = np.asarray(tr_split, dtype=np.int64)
        idx_holdout = np.asarray(ho_split, dtype=np.int64)

    # Split holdout into separate calibration & untouched test partitions when large enough to hold both classes.
    if idx_holdout.shape[0] >= 8 and np.unique(y_vec[idx_holdout]).shape[0] >= 2:
        hold_y = y_vec[idx_holdout]
        hold_strat = hold_y if int(np.min(np.bincount(hold_y))) >= 2 else None
        # Carve holdout 50/50 into Platt calibration and untouched evaluation subsets.
        cal_rel, test_rel = train_test_split(
            np.arange(idx_holdout.shape[0], dtype=np.int64),
            test_size=0.50,
            random_state=42,
            # Preserve label balance across calibration and test partitions when possible.
            stratify=hold_strat,
        )
        idx_cal = idx_holdout[np.asarray(cal_rel, dtype=np.int64)]
        idx_test = idx_holdout[np.asarray(test_rel, dtype=np.int64)]
        # Keep separate calibration and test indices only if both contain both classes.
        if np.unique(y_vec[idx_cal]).shape[0] >= 2 and np.unique(y_vec[idx_test]).shape[0] >= 2:
            return idx_train, idx_cal, idx_test

    # Reuse the combined holdout for calibration and evaluation on very small datasets.
    return idx_train, idx_holdout, idx_holdout


def run_gateway_dfw_pipeline(
    duckdb_path: Path | None = None,
    export_dir: Path = DEFAULT_EXPORT_DIR,
    write_to_duckdb: bool | None = None,
    upload_to_minio: bool = True,
    mlflow_tracking_uri: str | None = None,
) -> GatewayDfwMetrics:
    """Train calibrated XGBoost QuantileDMatrix DFW risk model, explain via SHAP, audit fairness, and persist.

    Extracts L2-safe features from DuckDB, trains a gradient-boosted binary
    classifier with Platt probability calibration, computes SHAP attributions
    and Pell-cohort fairness metrics, exports Parquet/JSON/plot artifacts, and
    optionally persists to DuckDB, MLflow, and MinIO.

    Args:
        duckdb_path: Optional explicit path to the DuckDB lakehouse file.
        export_dir: Directory where Parquet features, predictions, model card,
            and explainability plots are written.
        write_to_duckdb: Explicit toggle for materializing predictions back into
            ``main_gold.mart_ml_gateway_dfw_risk``; auto-detected when ``None``.
        upload_to_minio: Whether to upload exported artifacts to MinIO buckets.
        mlflow_tracking_uri: Optional MLflow tracking URI override; defaults to
            the ``MLFLOW_TRACKING_URI`` environment variable.

    Returns:
        ``GatewayDfwMetrics`` summary of model performance, calibration, equity
        audit results, logging status, and local artifact paths.
    """
    # Resolve the active DuckDB path and avoid writing back to read-only BI snapshots.
    resolved_db = resolve_duckdb_path(duckdb_path)
    should_write_duckdb = (
        write_to_duckdb
        if write_to_duckdb is not None
        # Default to writing only when targeting a writable non-BI lakehouse file.
        else (resolved_db.name != "university_lakehouse_bi.duckdb" and os.access(resolved_db, os.W_OK))
    )
    # Extract L2 Arrow features, convert to dense matrices, and assert shape/finiteness.
    feature_table = extract_l2_feature_table(resolved_db)
    x_mat, y_vec = _build_feature_matrix(feature_table)
    assert x_mat.ndim == 2 and x_mat.shape[1] == len(FEATURE_COLUMNS)
    assert np.all(np.isfinite(x_mat))

    # Prepare local export paths and a UTC-stamped run identifier.
    export_dir.mkdir(parents=True, exist_ok=True)
    features_path = export_dir / "gateway_dfw_features.parquet"
    predictions_path = export_dir / "gateway_dfw_predictions.parquet"
    run_ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    # Persist the extracted feature snapshot before model training.
    run_id = f"xgb_dfw_{run_ts}"

    pq.write_table(feature_table, features_path, compression="zstd")

    # Verify sufficient rows and dual-class coverage before invoking train/cal/test splitting.
    unique_classes = np.unique(y_vec)
    has_two_classes = unique_classes.shape[0] >= 2 and x_mat.shape[0] >= 10

    # Configure histogram-based XGBoost hyperparameters for tabular course-risk scoring.
    xgb_params: dict[str, object] = {
        "objective": "binary:logistic",
        "eval_metric": "logloss",
        "tree_method": "hist",
        # Bound tree depth and step size to prevent overfitting small department cohorts.
        "max_depth": 4,
        "learning_rate": 0.08,
        "subsample": 0.85,
        # Regularize feature subsampling, leaf weight, and RNG seed for reproducibility.
        "colsample_bytree": 0.85,
        "min_child_weight": 2.0,
        "seed": 42,
    }

    if has_two_classes:
        # Partition rows without temporal or course-identity leakage into train/cal/eval sets.
        idx_train, idx_cal, idx_val = _split_grouped_temporal_train_cal_test(feature_table, y_vec)
        x_train, x_cal = x_mat[idx_train], x_mat[idx_cal]
        y_train, y_cal = y_vec[idx_train], y_vec[idx_cal]
        # Build memory-efficient QuantileDMatrix inputs anchored on training quantile bins.
        dtrain = xgb.QuantileDMatrix(x_train, label=y_train, feature_names=list(FEATURE_COLUMNS))
        dcal = xgb.QuantileDMatrix(x_cal, label=y_cal, ref=dtrain, feature_names=list(FEATURE_COLUMNS))
        booster = xgb.train(
            xgb_params,
            # Train 60 boosting rounds while monitoring calibration log-loss silently.
            dtrain,
            num_boost_round=60,
            evals=[(dcal, "cal")],
            verbose_eval=False,
        )
        # Compute raw log-odds margins on calibration and full datasets for Platt scaling.
        raw_cal_margins = np.asarray(
            booster.predict(xgb.DMatrix(x_cal, feature_names=list(FEATURE_COLUMNS)), output_margin=True),
            dtype=np.float64,
        )
        # Score the entire feature matrix to produce margins for downstream probability mapping.
        raw_all_margins = np.asarray(
            booster.predict(xgb.DMatrix(x_mat, feature_names=list(FEATURE_COLUMNS)), output_margin=True),
            dtype=np.float64,
        )
        # Fit 1-D logistic Platt calibration when calibration margins vary across both classes.
        if np.unique(y_cal).shape[0] >= 2 and float(np.std(raw_cal_margins)) > 1e-9:
            calibrator = LogisticRegression(random_state=42)
            calibrator.fit(raw_cal_margins.reshape(-1, 1), y_cal)
            calibrated_probs = np.asarray(
                # Extract calibrated positive-class probabilities for every scored course row.
                calibrator.predict_proba(raw_all_margins.reshape(-1, 1))[:, 1],
                dtype=np.float64,
            )
        else:
            # Fall back to uncalibrated booster probabilities if calibration margins are degenerate.
            calibrated_probs = np.asarray(
                booster.predict(xgb.DMatrix(x_mat, feature_names=list(FEATURE_COLUMNS))),
                dtype=np.float64,
            )
    else:
        # Degenerate single-class or tiny-sample fallback: fit a short booster and use empirical prior.
        idx_val = np.arange(x_mat.shape[0])
        dtrain = xgb.QuantileDMatrix(x_mat, label=y_vec, feature_names=list(FEATURE_COLUMNS))
        booster = xgb.train(xgb_params, dtrain, num_boost_round=15, verbose_eval=False)
        # Clamp empirical class prior inside (0.01, 0.99) to keep downstream log metrics finite.
        prior = float(np.mean(y_vec))
        calibrated_probs = np.full(x_mat.shape[0], min(0.99, max(0.01, prior)), dtype=np.float64)

    # Clip probabilities away from exact 0/1 bounds to stabilize calibration and Brier metrics.
    calibrated_probs = np.clip(calibrated_probs, 0.0001, 0.9999)

    # Compute exact TreeSHAP attributions for all rows in the feature matrix.
    explainer = shap.TreeExplainer(booster)
    shap_raw = explainer.shap_values(x_mat)
    # Normalize SHAP output across legacy list-of-arrays and modern ndarray returns.
    if isinstance(shap_raw, list):
        shap_matrix = np.asarray(shap_raw[-1], dtype=np.float64)
    else:
        shap_matrix = np.asarray(shap_raw, dtype=np.float64)
    # Collapse 3-D binary-class SHAP tensors down to the positive-class slice.
    if shap_matrix.ndim == 3:
        shap_matrix = shap_matrix[:, :, -1]

    # Aggregate mean absolute SHAP magnitude per feature for the global model card summary.
    global_shap_importance = {
        FEATURE_COLUMNS[i]: round(float(np.mean(np.abs(shap_matrix[:, i]))), 6)
        for i in range(len(FEATURE_COLUMNS))
    }

    # Serialize each row's top-3 SHAP feature drivers as compact JSON for BI drill-down.
    top_shap_json_rows: list[str] = []
    for row_idx in range(shap_matrix.shape[0]):
        order = np.argsort(np.abs(shap_matrix[row_idx]))[::-1][:3]
        drivers = {
            # Round per-feature log-odds contributions to 4 decimals for compact storage.
            FEATURE_COLUMNS[int(col_i)]: round(float(shap_matrix[row_idx, int(col_i)]), 4)
            for col_i in order
        }
        top_shap_json_rows.append(json.dumps(drivers, separators=(",", ":")))

    # Evaluate discrimination (ROC-AUC) on the untouched validation/test partition.
    eval_y = y_vec[idx_val]
    eval_probs = calibrated_probs[idx_val]
    if np.unique(eval_y).shape[0] >= 2:
        raw_auc = roc_auc_score(eval_y, eval_probs)
        # Convert scalar/array ROC-AUC output cleanly to a rounded Python float.
        roc_auc = round(float(np.asarray(raw_auc, dtype=np.float64).reshape(-1)[0]), 6)
    else:
        roc_auc = 1.0 if math.isclose(float(np.mean(eval_y)), 1.0, rel_tol=1e-9, abs_tol=1e-9) else 0.5
    # Measure probabilistic accuracy (Brier score) and Expected Calibration Error (ECE).
    brier = round(float(brier_score_loss(eval_y, eval_probs)), 6)
    ece = compute_expected_calibration_error(eval_y, eval_probs)

    # Partition evaluation rows by median college Pell share for Fairlearn equity auditing.
    pell_share = np.asarray(
        feature_table.column("college_pell_share_pct").to_numpy(zero_copy_only=False),
        dtype=np.float64,
    )
    # Assign readable cohort labels for downstream subgroup equity plots and reports.
    pell_groups = np.where(
        pell_share[idx_val] >= float(np.median(pell_share[idx_val])),
        "High-Pell College",
        "Lower-Pell College",
    )
    # Compute Demographic Parity and Equalized Opportunity gaps via Fairlearn.
    dp_diff, eo_diff, pell_by_grp = audit_fairlearn_groups(
        eval_y,
        (eval_probs >= 0.5).astype(np.int64),
        pell_groups,
    )
    # Flag the run for governance review when Demographic Parity exceeds the alert threshold.
    fairness_alert = dp_diff > FAIRNESS_PARITY_ALERT_THRESHOLD

    # Map calibrated probabilities into actionable HIGH / MODERATE / LOW advising risk tiers.
    risk_tiers = [
        "HIGH" if float(p) >= 0.65 else ("MODERATE" if float(p) >= 0.35 else "LOW")
        for p in calibrated_probs
    ]
    scored_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Assemble the scored Arrow table combining course grain, predictions, and governance metadata.
    scored_table = pa.table(
        {
            "term_code": feature_table.column("term_code"),
            "class_campus_code": feature_table.column("class_campus_code"),
            "college_code": feature_table.column("college_code"),
            # Preserve department and course catalog keys for Superset drill-through joins.
            "dept_code": feature_table.column("dept_code"),
            "subject_code": feature_table.column("subject_code"),
            "course_number": feature_table.column("course_number"),
            "course_title": feature_table.column("course_title"),
            # Carry gateway/developmental flags and historical volume/DFW baselines.
            "is_gateway_course": feature_table.column("is_gateway_course"),
            "is_developmental": feature_table.column("is_developmental"),
            "enrollment_n": feature_table.column("enrollment_n"),
            "dfw_rate_pct": feature_table.column("dfw_rate_pct"),
            # Attach calibrated risk probabilities, tiers, and top-3 SHAP explanations.
            "predicted_high_dfw_prob": pa.array(np.round(calibrated_probs, 4), type=pa.float64()),
            "risk_tier": pa.array(risk_tiers, type=pa.string()),
            "top_shap_drivers": pa.array(top_shap_json_rows, type=pa.string()),
            # Stamp run lineage, fairness audit gap, and UTC scoring timestamp per row.
            "model_version": pa.array([run_id] * feature_table.num_rows, type=pa.string()),
            "demographic_parity_diff": pa.array([dp_diff] * feature_table.num_rows, type=pa.float64()),
            "scored_at_utc": pa.array([scored_utc] * feature_table.num_rows, type=pa.string()),
        }
    )
    # Persist scored predictions locally using Zstandard-compressed Parquet.
    pq.write_table(scored_table, predictions_path, compression="zstd")

    # Optionally materialize the scored mart directly into the writable DuckDB lakehouse.
    if should_write_duckdb:
        con_w = duckdb.connect(str(resolved_db))
        try:
            # Register the Arrow table zero-copy and atomically replace the Gold ML mart.
            con_w.execute("CREATE SCHEMA IF NOT EXISTS main_gold")
            con_w.register("scored_dfw_arrow", scored_table)
            con_w.execute("CREATE OR REPLACE TABLE main_gold.mart_ml_gateway_dfw_risk AS SELECT * FROM scored_dfw_arrow")
        finally:
            con_w.close()

    # Construct a governance-ready JSON model card capturing lineage, config, and metrics.
    model_card = {
        "model_name": "gateway_dfw_risk_xgboost",
        "run_id": run_id,
        "scored_at_utc": scored_utc,
        # Record FERPA de-identification tier and institutional domain stewardship.
        "sensitivity_level": "L2_Internal",
        "ferpa_tier": "T2_Deidentified_Suppressed",
        "domain_owner": "Provost_Academic_Affairs",
        # Document algorithm, binary target threshold, features, and hyperparameters.
        "algorithm": "XGBoost QuantileDMatrix + Platt Calibration",
        "target_definition": f"dfw_rate_pct >= {HIGH_DFW_THRESHOLD_PCT}",
        "feature_columns": list(FEATURE_COLUMNS),
        "hyperparameters": xgb_params,
        # Embed holdout discrimination, calibration, and Pell fairness audit statistics.
        "metrics": {
            "row_count": int(feature_table.num_rows),
            "positive_rate": round(float(np.mean(y_vec)), 6),
            "roc_auc": roc_auc,
            # Store calibration scores and equity parity diffs alongside the alert flag.
            "brier_score": brier,
            "expected_calibration_error": ece,
            "demographic_parity_diff": dp_diff,
            "equalized_opportunity_diff": eo_diff,
            # Expose boolean fairness gate outcome and global SHAP feature rankings.
            "fairness_alert": fairness_alert,
        },
        "global_shap_mean_abs": global_shap_importance,
    }
    # Write formatted model-card JSON bytes to disk for audit and upload reuse.
    model_card_path = export_dir / "gateway_dfw_model_card.json"
    model_card_bytes = (json.dumps(model_card, indent=2) + "\n").encode("utf-8")
    model_card_path.write_bytes(model_card_bytes)

    # Extract scalar SHAP expected value and render diagnostic & fairness plot bundle.
    exp_val = explainer.expected_value
    base_val = float(np.asarray(exp_val, dtype=np.float64).reshape(-1)[-1])
    plot_bundle = generate_explainability_bundle(
        prefix="gateway_dfw",
        # Configure plot titles, output directory, and evaluation target/probability arrays.
        title_prefix="Gateway Course DFW Risk",
        out_dir=model_card_path.parent,
        y_true=eval_y,
        y_prob=eval_probs,
        # Supply holdout feature values, TreeSHAP attributions, and baseline log-odds.
        x_eval=x_mat[idx_val],
        shap_values=shap_matrix[idx_val],
        base_value=base_val,
        feature_names=FEATURE_COLUMNS,
        # Pass decision threshold and scalar discrimination/calibration summary metrics.
        threshold=0.50,
        roc_auc=roc_auc,
        brier_score=brier,
        ece=ece,
        # Provide class display labels and Pell-cohort subgroup metrics; log to MLflow below.
        labels=("Normal DFW", "High DFW (≥20%)"),
        subgroup_metrics=pell_by_grp,
        subgroup_title="Pell Equity Audit",
        mlflow_active=False,
    )

    # Probe MLflow reachability so offline local runs succeed cleanly without a tracking server.
    tracking_uri = (
        mlflow_tracking_uri if mlflow_tracking_uri is not None else os.getenv("MLFLOW_TRACKING_URI", "")
    ).strip()
    resolved_mlflow_uri = _resolve_mlflow_tracking_uri(tracking_uri)
    # Track whether experiment metadata and artifacts were pushed to MLflow.
    mlflow_logged = False
    if resolved_mlflow_uri is not None:
        # Point MLflow at the live tracking server and silence noisy environment warnings.
        mlflow.set_tracking_uri(resolved_mlflow_uri)
        mlflow.set_experiment("eduoss-gateway-dfw-risk")
        logging.getLogger("mlflow.utils.environment").setLevel(logging.ERROR)
        # Infer a typed MLflow model signature from a small sample DataFrame.
        sample_df = pd.DataFrame(x_mat[:5], columns=pd.Index(FEATURE_COLUMNS))
        sig = infer_signature(sample_df, calibrated_probs[:5])
        with mlflow.start_run(run_name=run_id):
            # Log training hyperparameters and holdout evaluation/equity metrics.
            mlflow.log_params({k: str(v) for k, v in xgb_params.items()})
            mlflow.log_metrics(
                {
                    "row_count": float(feature_table.num_rows),
                    "positive_rate": float(np.mean(y_vec)),
                    # Include discrimination and calibration metrics on the holdout set.
                    "roc_auc": roc_auc,
                    "brier_score": brier,
                    "expected_calibration_error": ece,
                    # Record Fairlearn demographic parity and equalized opportunity gaps.
                    "demographic_parity_diff": dp_diff,
                    "equalized_opportunity_diff": eo_diff,
                }
            )
            # Attach FERPA classification and fairness-gate status tags to the run.
            mlflow.set_tag("sensitivity_level", "L2_Internal")
            mlflow.set_tag("ferpa_tier", "T2_Deidentified_Suppressed")
            mlflow.set_tag("fairness_alert", str(fairness_alert).lower())
            # Register the XGBoost booster in UBJ format with pinned runtime dependencies.
            mlflow_xgboost.log_model(
                booster,
                artifact_path="model",
                registered_model_name="gateway_dfw_risk_xgboost",
                # Supply inferred I/O schema, example rows, and UBJ serialization format.
                signature=sig,
                input_example=sample_df.iloc[:3],
                model_format="ubj",
                pip_requirements=[
                    # Pin exact ML library versions used during training for reproducibility.
                    f"xgboost=={xgb.__version__}",
                    f"numpy=={np.__version__}",
                    f"scikit-learn=={sklearn.__version__}",
                    f"pandas=={pd.__version__}",
                ],
            )
            # Upload the JSON model card and every generated explainability chart.
            mlflow.log_artifact(str(model_card_path), artifact_path="model_card")
            for plot_path in plot_bundle.values():
                mlflow.log_artifact(str(plot_path), artifact_path="plots")
            # Promote the newest registered model version to champion only if fairness passes.
            model_versions = MlflowClient(tracking_uri=resolved_mlflow_uri).search_model_versions(
                "name='gateway_dfw_risk_xgboost'"
            )
            if model_versions:
                latest_mv = max(model_versions, key=lambda mv: int(mv.version))
                # Delegate alias assignment so unfair models are gated from production promotion.
                register_model_alias_if_fair(
                    resolved_mlflow_uri,
                    "gateway_dfw_risk_xgboost",
                    str(latest_mv.version),
                    # Block champion alias promotion whenever a Pell parity alert is raised.
                    fairness_alert=fairness_alert,
                )
        # Mark MLflow logging complete once the run context exits cleanly.
        mlflow_logged = True

    # Optionally publish features, model card, and latest predictions to MinIO object storage.
    minio_logged = False
    if upload_to_minio:
        feat_bucket = os.getenv("MINIO_BUCKET_ML_FEATURES", "lakehouse-ml-features")
        mod_bucket = os.getenv("MINIO_BUCKET_ML_MODELS", "lakehouse-ml-models")
        # Upload the Zstd-compressed feature table to the ML features bucket.
        ok1 = _upload_bytes_to_minio(
            feat_bucket,
            "gateway_dfw/features.parquet",
            features_path.read_bytes(),
            # Use binary octet-stream MIME type for Parquet payloads.
            "application/octet-stream",
        )
        # Upload the run-stamped model card JSON to the ML models bucket.
        ok2 = _upload_bytes_to_minio(
            mod_bucket,
            f"gateway_dfw/{run_id}/model_card.json",
            model_card_bytes,
            # Store model card with JSON content type for browser/API inspection.
            "application/json",
        )
        # Publish latest scored predictions for downstream BI/lakehouse consumers.
        ok3 = _upload_bytes_to_minio(
            mod_bucket,
            "gateway_dfw/latest/predictions.parquet",
            predictions_path.read_bytes(),
            # Use binary octet-stream MIME type for Parquet prediction files.
            "application/octet-stream",
        )
        # Consider MinIO logging successful only when all three uploads succeed.
        minio_logged = ok1 and ok2 and ok3

    # Return an immutable summary dataclass of metrics, status flags, and artifact paths.
    return GatewayDfwMetrics(
        run_id=run_id,
        row_count=int(feature_table.num_rows),
        positive_rate=round(float(np.mean(y_vec)), 6),
        # Report holdout discrimination and probability calibration quality.
        roc_auc=roc_auc,
        brier_score=brier,
        expected_calibration_error=ece,
        # Report Pell-cohort equity gaps and boolean fairness alert flag.
        demographic_parity_diff=dp_diff,
        equalized_opportunity_diff=eo_diff,
        fairness_alert=fairness_alert,
        # Report external tracking/storage outcomes and local artifact file paths.
        mlflow_logged=mlflow_logged,
        minio_logged=minio_logged,
        features_parquet_path=str(features_path),
        predictions_parquet_path=str(predictions_path),
        # Include the serialized governance model card location.
        model_card_path=str(model_card_path),
    )


def main() -> int:
    """Execute the Gateway DFW XGBoost pipeline CLI entrypoint and print JSON metrics.

    Returns:
        Process exit status code (``0`` on successful pipeline execution).
    """
    # Run the end-to-end training pipeline with default settings and emit JSON metrics.
    metrics = run_gateway_dfw_pipeline()
    print(json.dumps(asdict(metrics), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
