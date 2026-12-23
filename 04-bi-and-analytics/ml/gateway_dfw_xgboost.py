"""Gateway & Developmental Course DFW Risk XGBoost Pipeline (Issue #123).

Implements strictly L2-de-identified Arrow zero-copy feature extraction from
`main_gold.mart_course_bottlenecks`, `main_gold.mart_ipeds_retention`, and
`main_gold.dim_institutional_calendar`, training with `xgboost.QuantileDMatrix`,
Platt probability calibration, `shap.TreeExplainer` attributions, Pell-cohort
demographic parity fairness auditing, and dual MLflow / MinIO model-card logging.
"""

from __future__ import annotations

import io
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
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import requests

with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message=".*IProgress not found.*")
    import shap

import sklearn
import xgboost as xgb
from numpy.typing import NDArray
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.model_selection import GroupShuffleSplit, train_test_split

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EXPORT_DIR = (
    Path(os.getenv("EDUOSS_ML_EXPORT_DIR", "").strip())
    if os.getenv("EDUOSS_ML_EXPORT_DIR", "").strip()
    else (
        Path("/app/data/exports/ml")
        if (Path("/app/data/exports/ml").is_dir() or Path("/app/data/exports").is_dir())
        else REPO_ROOT / "data" / "exports" / "ml"
    )
)
HIGH_DFW_THRESHOLD_PCT = 20.0
FAIRNESS_PARITY_ALERT_THRESHOLD = 0.15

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

FORBIDDEN_PII_COLUMNS: frozenset[str] = frozenset(
    {
        "person_id",
        "canonical_person_id",
        "ssn_hash",
        "email",
        "first_name",
        "last_name",
        "dob",
        "birth_date",
    }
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
    """Resolve the active DuckDB path, preferring explicit path or ``DUCKDB_PATH``.

    Args:
        explicit_path: Optional caller-supplied path overriding env resolution.

    Returns:
        Absolute filesystem path to the full lakehouse or BI DuckDB snapshot.
    """
    if explicit_path is not None:
        return explicit_path.resolve()
    # Respect `DUCKDB_PATH` override before falling back to workspace defaults.
    raw = os.getenv("DUCKDB_PATH", "").strip()
    if raw:
        candidate = Path(raw)
        return candidate if candidate.is_absolute() else (REPO_ROOT / candidate).resolve()
    # Prefer full lakehouse when present (e.g. Dagster); else BI snapshot in VSCodium.
    full_db = REPO_ROOT / "data" / "university_lakehouse.duckdb"
    if full_db.is_file():
        return full_db
    return REPO_ROOT / "data" / "bi" / "university_lakehouse_bi.duckdb"


def extract_l2_feature_table(duckdb_path: Path) -> pa.Table:
    """Extract strictly ``L2_Internal`` course/cohort features via DuckDB Arrow zero-copy.

    Joins ``mart_course_bottlenecks``, ``mart_ipeds_retention``, and
    ``dim_institutional_calendar`` into a PyArrow table and enforces an explicit
    ``FORBIDDEN_PII_COLUMNS`` check before any ML matrix is constructed.

    Args:
        duckdb_path: Path to the full lakehouse or read-only BI DuckDB snapshot.

    Returns:
        Non-empty ``pyarrow.Table`` of de-identified course-term features.

    Raises:
        FileNotFoundError: If ``duckdb_path`` does not exist.
        ValueError: If any forbidden PII column appears or 0 feature rows exist.
    """
    if not duckdb_path.is_file():
        raise FileNotFoundError(f"DuckDB lakehouse not found: {duckdb_path}")

    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        # Join strictly L2_Internal Gold marts into de-identified course-term features.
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
        # Stream DuckDB result columns straight into Arrow memory without Python tuple copies.
        arrow_table = con.sql(query).to_arrow_table()
    finally:
        con.close()

    # Defense-in-depth gate: abort immediately if any PII column ever enters features.
    leaked = FORBIDDEN_PII_COLUMNS.intersection({name.lower() for name in arrow_table.column_names})
    if leaked:
        raise ValueError(f"L2 isolation violation: forbidden PII columns detected in ML features: {sorted(leaked)}")
    # Guard against unpopulated bottleneck tables producing empty training matrices.
    if arrow_table.num_rows == 0:
        raise ValueError("main_gold.mart_course_bottlenecks returned 0 rows; cannot train ML model.")
    return arrow_table


def compute_expected_calibration_error(
    y_true: NDArray[np.int64],
    y_prob: NDArray[np.float64],
    n_bins: int = 10,
) -> float:
    """Compute binned Expected Calibration Error (ECE) on calibrated probabilities.

    Args:
        y_true: Binary ground-truth label array ``{0, 1}``.
        y_prob: Calibrated probability predictions in ``[0, 1]``.
        n_bins: Number of uniform probability bins (defaults to ``10``).

    Returns:
        Scalar ECE value rounded to 6 decimal places.
    """
    assert y_true.shape[0] == y_prob.shape[0], "y_true and y_prob length mismatch"
    if y_true.shape[0] == 0:
        return 0.0
    # Partition `[0, 1]` into `n_bins` equal-width confidence intervals.
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = float(y_true.shape[0])
    # Accumulate bin-size-weighted |accuracy - mean_confidence| across all bins.
    for idx in range(n_bins):
        low = float(bins[idx])
        high = float(bins[idx + 1])
        # Close the final bin upper bound `[low, 1.0]` so probability 1.0 is included.
        if idx == n_bins - 1:
            mask = (y_prob >= low) & (y_prob <= high)
        else:
            mask = (y_prob >= low) & (y_prob < high)
        count = int(np.sum(mask))
        # Skip empty probability bins and accumulate weighted `|acc - conf|` gap.
        if count == 0:
            continue
        # Compute empirical accuracy and mean predicted confidence inside this bin.
        acc = float(np.mean(y_true[mask]))
        conf = float(np.mean(y_prob[mask]))
        ece += (count / n) * abs(acc - conf)
    return round(float(ece), 6)


def compute_pell_fairness_metrics(
    y_true: NDArray[np.int64],
    y_prob: NDArray[np.float64],
    college_pell_share: NDArray[np.float64],
) -> tuple[float, float]:
    """Compute Demographic Parity and Equalized Opportunity differences across Pell-share groups.

    Args:
        y_true: Binary high-DFW ground-truth labels.
        y_prob: Calibrated predicted probabilities.
        college_pell_share: College-level Pell cohort percentage per course row.

    Returns:
        Tuple ``(demographic_parity_diff, equalized_opportunity_diff)``.
    """
    assert y_true.shape == y_prob.shape == college_pell_share.shape
    # Split courses into high- vs low-Pell-share cohorts around the median Pell share.
    median_pell = float(np.median(college_pell_share))
    high_pell = college_pell_share >= median_pell
    low_pell = ~high_pell
    # Return zero disparity if all rows belong to a single Pell-share cohort.
    if int(np.sum(high_pell)) == 0 or int(np.sum(low_pell)) == 0:
        return 0.0, 0.0

    # Measure positive-prediction rate disparity across high/low Pell cohorts.
    pred_pos = y_prob >= 0.5
    rate_high = float(np.mean(pred_pos[high_pell]))
    rate_low = float(np.mean(pred_pos[low_pell]))
    dp_diff = round(abs(rate_high - rate_low), 6)

    # Measure true-positive rate (recall) disparity on actual high-DFW (`y_true == 1`) courses.
    pos_high = high_pell & (y_true == 1)
    pos_low = low_pell & (y_true == 1)
    if int(np.sum(pos_high)) > 0 and int(np.sum(pos_low)) > 0:
        # Compute TPR gap only when both cohorts contain positive high-DFW examples.
        tpr_high = float(np.mean(pred_pos[pos_high]))
        tpr_low = float(np.mean(pred_pos[pos_low]))
        eo_diff = round(abs(tpr_high - tpr_low), 6)
    else:
        eo_diff = 0.0
    # Return rounded `(demographic_parity_diff, equalized_opportunity_diff)`.
    return dp_diff, eo_diff


def _build_feature_matrix(feature_table: pa.Table) -> tuple[NDArray[np.float64], NDArray[np.int64]]:
    """Convert Arrow feature columns to a finite ``float64`` matrix and binary DFW labels.

    Args:
        feature_table: Arrow table returned by ``extract_l2_feature_table``.

    Returns:
        Tuple ``(X_matrix, y_labels)`` with NaN/Inf sanitized to ``0.0``.
    """
    # Convert Arrow numeric columns to contiguous float64 NumPy arrays in FEATURE_COLUMNS order.
    cols = [
        np.asarray(feature_table.column(name).to_numpy(zero_copy_only=False), dtype=np.float64)
        for name in FEATURE_COLUMNS
    ]
    x_mat = np.column_stack(cols).astype(np.float64, copy=False)
    # Replace NaN/Inf cleanly so QuantileDMatrix and Platt logistic regression stay finite.
    x_mat = np.nan_to_num(x_mat, nan=0.0, posinf=0.0, neginf=0.0)
    dfw_arr = np.asarray(feature_table.column("dfw_rate_pct").to_numpy(zero_copy_only=False), dtype=np.float64)
    y_vec = (np.nan_to_num(dfw_arr, nan=0.0) >= HIGH_DFW_THRESHOLD_PCT).astype(np.int64)
    return x_mat, y_vec


def _resolve_mlflow_tracking_uri(tracking_uri: str) -> str | None:
    """Return a reachable MLflow tracking URI (handling root or ``/mlflow`` static-prefix).

    Args:
        tracking_uri: Base MLflow HTTP URL configured via env or caller override.

    Returns:
        Reachable tracking URI string, or ``None`` if MLflow is unconfigured/offline.
    """
    base = tracking_uri.strip().rstrip("/")
    if not base:
        return None
    # Probe both bare URI and `/mlflow` prefix (used behind Caddy reverse proxy).
    candidates = [base] if base.endswith("/mlflow") else [base, f"{base}/mlflow"]
    for cand in candidates:
        try:
            # Fast 2-second `/health` check keeps Dagster/ML runs snappy when MLflow is off.
            resp = requests.get(f"{cand}/health", timeout=2)
            if resp.ok:
                return cand
        # Ignore timeouts/connection refusals and probe remaining candidate URIs.
        except requests.RequestException:
            continue
    return None


def _mlflow_reachable(tracking_uri: str) -> bool:
    """Return ``True`` when MLflow responds healthy on ``tracking_uri``.

    Args:
        tracking_uri: Candidate MLflow tracking server URI.

    Returns:
        ``True`` if an HTTP health probe succeeds, else ``False``.
    """
    return _resolve_mlflow_tracking_uri(tracking_uri) is not None


def _upload_bytes_to_minio(bucket: str, object_name: str, payload: bytes, content_type: str) -> bool:
    """Upload an in-memory artifact buffer to MinIO using scoped ``gold-writer`` credentials.

    Args:
        bucket: Target S3/MinIO bucket name.
        object_name: Object key within ``bucket``.
        payload: Raw bytes payload to upload.
        content_type: MIME content-type header stored on the object.

    Returns:
        ``True`` on successful MinIO upload, ``False`` if MinIO is unreachable.
    """
    from minio.error import S3Error

    logger = logging.getLogger(__name__)
    try:
        scripts_dir = REPO_ROOT / "scripts"
        # Prefer least-privilege `runtime_secrets.get_minio_client` when available.
        if (scripts_dir / "runtime_secrets.py").is_file():
            sys.path.insert(0, str(scripts_dir))
            from runtime_secrets import get_minio_client

            client = get_minio_client("ml-pipeline-rw")
        else:
            # Standalone VSCodium fallback reads ML/gold MinIO keys directly from env.
            from minio import Minio

            endpoint = os.getenv("MINIO_ENDPOINT", "http://127.0.0.1:9000")
            secure = endpoint.startswith("https://")
            host = endpoint.replace("https://", "").replace("http://", "").rstrip("/")
            # Resolve scoped ML/gold writer access key before root dev fallback.
            access_key = (
                # Prefer dedicated ML pipeline key, then gold-writer, AWS, or MinIO root.
                os.getenv("MINIO_ML_PIPELINE_ACCESS_KEY")
                or os.getenv("MINIO_GOLD_WRITER_ACCESS_KEY")
                or os.getenv("AWS_ACCESS_KEY_ID")
                or os.getenv("MINIO_ROOT_USER", "minioadmin")
            )
            # Resolve matching MinIO secret key from ML, gold-writer, or AWS env vars.
            secret_key = (
                # Mirror access-key precedence for the corresponding MinIO secret key.
                os.getenv("MINIO_ML_PIPELINE_SECRET_KEY")
                or os.getenv("MINIO_GOLD_WRITER_SECRET_KEY")
                or os.getenv("AWS_SECRET_ACCESS_KEY")
                or os.getenv("MINIO_ROOT_PASSWORD", "change_me_local_minio")
            )
            # Instantiate S3/MinIO client using resolved credentials and TLS flag.
            client = Minio(host, access_key=access_key, secret_key=secret_key, secure=secure)
        # Ensure bucket exists and stream `BytesIO` buffer to S3 storage.
        if not client.bucket_exists(bucket):
            client.make_bucket(bucket)
        # Wrap payload bytes in `BytesIO` and upload with exact length metadata.
        buf = io.BytesIO(payload)
        client.put_object(bucket, object_name, buf, length=len(payload), content_type=content_type)
        # Return True once object upload completes cleanly.
        return True
    except (S3Error, OSError, ConnectionError, TimeoutError, ValueError, RuntimeError) as exc:
        logger.warning("MinIO upload skipped for s3://%s/%s (%s).", bucket, object_name, exc)
        return False


def _split_grouped_temporal_train_cal_test(
    feature_table: pa.Table,
    y_vec: NDArray[np.int64],
) -> tuple[NDArray[np.int64], NDArray[np.int64], NDArray[np.int64]]:
    """Split rows into non-leaking train / calibration / evaluation indices by course group or later term.

    Args:
        feature_table: PyArrow feature table containing ``college_code``,
            ``subject_code``, ``course_number``, and ``term_seq_num`` columns.
        y_vec: Binary target numpy array (``1`` = high DFW risk).

    Returns:
        Tuple of ``(idx_train, idx_cal, idx_test)`` integer index arrays.
    """
    # Extract course grouping keys and term sequence numbers for leak-free splitting.
    n_rows = y_vec.shape[0]
    idx_all = np.arange(n_rows, dtype=np.int64)
    colleges = feature_table.column("college_code").to_pylist()
    subjects = feature_table.column("subject_code").to_pylist()
    # Combine college, subject, and course number into one grouping identifier per course.
    numbers = feature_table.column("course_number").to_pylist()
    groups = np.array([f"{c}|{s}|{n}" for c, s, n in zip(colleges, subjects, numbers, strict=True)])
    term_seqs = np.asarray(feature_table.column("term_seq_num").to_numpy(zero_copy_only=False), dtype=np.float64)

    # Initialize train and holdout index arrays before trying temporal/grouped splits.
    idx_train: NDArray[np.int64] | None = None
    idx_holdout: NDArray[np.int64] | None = None

    # Prefer temporal holdout on later term(s) when >= 3 distinct terms exist and both splits hold both classes.
    unique_terms = np.unique(term_seqs)
    if unique_terms.shape[0] >= 3:
        # Hold out the latest ~30% of terms when both partitions contain positive & negative examples.
        cutoff_idx = max(1, int(len(unique_terms) * 0.7))
        cutoff_term = unique_terms[cutoff_idx]
        cand_train = idx_all[term_seqs < cutoff_term]
        cand_hold = idx_all[term_seqs >= cutoff_term]
        # Accept temporal holdout only if both partitions carry >= 2 classes.
        if (
            cand_train.shape[0] >= 4
            and cand_hold.shape[0] >= 2
            # Verify both train and temporal holdout preserve binary DFW class balance.
            and np.unique(y_vec[cand_train]).shape[0] >= 2
            and np.unique(y_vec[cand_hold]).shape[0] >= 2
        ):
            idx_train, idx_holdout = cand_train, cand_hold

    # Otherwise split by course group (`college|subject|number`) so the same course never leaks across train/val.
    if idx_train is None or idx_holdout is None:
        unique_groups = np.unique(groups)
        if unique_groups.shape[0] >= 4:
            # Partition disjoint course groups via GroupShuffleSplit.
            gss = GroupShuffleSplit(n_splits=1, test_size=0.30, random_state=42)
            tr_pos, ho_pos = next(gss.split(idx_all, y_vec, groups=groups))
            if np.unique(y_vec[tr_pos]).shape[0] >= 2 and np.unique(y_vec[ho_pos]).shape[0] >= 2:
                idx_train, idx_holdout = idx_all[tr_pos], idx_all[ho_pos]

    # Fall back to stratified random split only on tiny fixtures lacking group/term diversity.
    if idx_train is None or idx_holdout is None:
        stratify_arg: NDArray[np.int64] | None = (
            y_vec if int(np.min(np.bincount(y_vec))) >= 2 else None
        )
        # Split indices 70/30 with stratification when minority class >= 2 rows.
        tr_split, ho_split = train_test_split(
            idx_all,
            test_size=0.30,
            # Keep deterministic seed for reproducible fallback train/holdout splits.
            random_state=42,
            stratify=stratify_arg,
        )
        # Cast returned index lists to contiguous `int64` arrays for NumPy indexing.
        idx_train = np.asarray(tr_split, dtype=np.int64)
        idx_holdout = np.asarray(ho_split, dtype=np.int64)

    # Split holdout into separate calibration & untouched test partitions when large enough to hold both classes.
    if idx_holdout.shape[0] >= 8 and np.unique(y_vec[idx_holdout]).shape[0] >= 2:
        hold_y = y_vec[idx_holdout]
        hold_strat = hold_y if int(np.min(np.bincount(hold_y))) >= 2 else None
        # Halve holdout into separate calibration and untouched test sets.
        cal_rel, test_rel = train_test_split(
            np.arange(idx_holdout.shape[0], dtype=np.int64),
            test_size=0.50,
            # Keep deterministic seed and stratified split for Platt calibration stability.
            random_state=42,
            stratify=hold_strat,
        )
        # Partition holdout indices into disjoint calibration and test arrays.
        idx_cal = idx_holdout[np.asarray(cal_rel, dtype=np.int64)]
        idx_test = idx_holdout[np.asarray(test_rel, dtype=np.int64)]
        if np.unique(y_vec[idx_cal]).shape[0] >= 2 and np.unique(y_vec[idx_test]).shape[0] >= 2:
            return idx_train, idx_cal, idx_test

    # Return shared holdout for tiny datasets where splitting cal/test would lose a class.
    return idx_train, idx_holdout, idx_holdout


def run_gateway_dfw_pipeline(
    duckdb_path: Path | None = None,
    export_dir: Path = DEFAULT_EXPORT_DIR,
    write_to_duckdb: bool | None = None,
    upload_to_minio: bool = True,
    mlflow_tracking_uri: str | None = None,
) -> GatewayDfwMetrics:
    """Train calibrated XGBoost ``QuantileDMatrix`` DFW model, explain via SHAP, and log.

    Pipeline stages:
      1. Extracts strictly ``L2_Internal`` features into PyArrow.
      2. Trains ``xgboost.train`` with ``tree_method='hist'`` and
         ``QuantileDMatrix`` (passing ``ref=dtrain`` on validation so validation
         histogram bin edges stay identical to training).
      3. Fits Platt scaling (``LogisticRegression`` on raw log-odds margins)
         for calibrated probabilities, computing Brier score and ECE.
      4. Computes ``shap.TreeExplainer`` per-row top-3 drivers and Pell-cohort
         Demographic Parity / Equalized Opportunity differences.
      5. Persists Parquet/JSON artifacts locally and optionally to MinIO,
         MLflow, and DuckDB ``main_gold.mart_ml_gateway_dfw_risk``.

    Args:
        duckdb_path: Optional override path to DuckDB.
        export_dir: Output directory for Parquet & JSON model card artifacts.
        write_to_duckdb: Whether to materialize predictions in DuckDB (auto-skips
            when pointing at read-only ``university_lakehouse_bi.duckdb``).
        upload_to_minio: Whether to upload artifacts to MinIO buckets.
        mlflow_tracking_uri: Optional explicit MLflow tracking URI override.

    Returns:
        ``GatewayDfwMetrics`` summarizing evaluation, calibration, fairness,
        and storage flags.
    """
    resolved_db = resolve_duckdb_path(duckdb_path)
    # Never attempt DDL writes against the read-only BI snapshot mounted in VSCodium.
    should_write_duckdb = (
        write_to_duckdb
        if write_to_duckdb is not None
        else (resolved_db.name != "university_lakehouse_bi.duckdb" and os.access(resolved_db, os.W_OK))
    )
    # Materialize L2 feature matrix and enforce finiteness + exact column width.
    feature_table = extract_l2_feature_table(resolved_db)
    x_mat, y_vec = _build_feature_matrix(feature_table)
    assert x_mat.ndim == 2 and x_mat.shape[1] == len(FEATURE_COLUMNS)
    assert np.all(np.isfinite(x_mat))

    # Prepare timestamped run identifier and persist Zstd Parquet feature snapshot.
    export_dir.mkdir(parents=True, exist_ok=True)
    features_path = export_dir / "gateway_dfw_features.parquet"
    predictions_path = export_dir / "gateway_dfw_predictions.parquet"
    run_ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    # Stamp UTC run_id for MLflow, MinIO model cards, and DuckDB lineage.
    run_id = f"xgb_dfw_{run_ts}"

    pq.write_table(feature_table, features_path, compression="zstd")

    # Guard against degenerate single-class test fixtures before stratified splitting.
    unique_classes = np.unique(y_vec)
    has_two_classes = unique_classes.shape[0] >= 2 and x_mat.shape[0] >= 10

    xgb_params: dict[str, object] = {
        # Shallow regularized hist trees prevent overfitting on course-level aggregates.
        "objective": "binary:logistic",
        "eval_metric": "logloss",
        "tree_method": "hist",
        "max_depth": 4,
        # Tuned shrinkage and column/row subsampling for stable DFW calibration.
        "learning_rate": 0.08,
        "subsample": 0.85,
        "colsample_bytree": 0.85,
        # Require >=2 samples per leaf and fix random seed for reproducible splits.
        "min_child_weight": 2.0,
        "seed": 42,
    }

    # Train calibrated XGBoost booster when both positive and negative DFW classes exist.
    if has_two_classes:
        idx_train, idx_cal, idx_val = _split_grouped_temporal_train_cal_test(feature_table, y_vec)
        x_train, x_cal = x_mat[idx_train], x_mat[idx_cal]
        y_train, y_cal = y_vec[idx_train], y_vec[idx_cal]
        # QuantileDMatrix bins continuous features directly for `hist` without an
        # intermediate dense DMatrix copy; passing `ref=dtrain` aligns bin cuts.
        dtrain = xgb.QuantileDMatrix(x_train, label=y_train, feature_names=list(FEATURE_COLUMNS))
        dcal = xgb.QuantileDMatrix(x_cal, label=y_cal, ref=dtrain, feature_names=list(FEATURE_COLUMNS))
        booster = xgb.train(
            # Train 60 histogram-binned gradient boosted rounds against validation logloss.
            xgb_params,
            dtrain,
            num_boost_round=60,
            # Evaluate on calibration holdout silently to track tree convergence.
            evals=[(dcal, "cal")],
            verbose_eval=False,
        )
        # Extract uncalibrated log-odds margins on the calibration split for Platt scaling.
        raw_cal_margins = np.asarray(
            booster.predict(xgb.DMatrix(x_cal, feature_names=list(FEATURE_COLUMNS)), output_margin=True),
            dtype=np.float64,
        )
        raw_all_margins = np.asarray(
            # Predict full-dataset margins to map through fitted calibrator.
            booster.predict(xgb.DMatrix(x_mat, feature_names=list(FEATURE_COLUMNS)), output_margin=True),
            dtype=np.float64,
        )
        # Fit Platt logistic calibrator only when calibration margins have non-zero variance.
        if np.unique(y_cal).shape[0] >= 2 and float(np.std(raw_cal_margins)) > 1e-9:
            calibrator = LogisticRegression(random_state=42)
            calibrator.fit(raw_cal_margins.reshape(-1, 1), y_cal)
            # Predict calibrated positive-class probability across all course rows.
            calibrated_probs = np.asarray(
                calibrator.predict_proba(raw_all_margins.reshape(-1, 1))[:, 1],
                dtype=np.float64,
            )
        else:
            # Fall back to native XGBoost logistic probabilities if margins are flat.
            calibrated_probs = np.asarray(
                booster.predict(xgb.DMatrix(x_mat, feature_names=list(FEATURE_COLUMNS))),
                dtype=np.float64,
            )
    else:
        # Degenerate single-class CI fixture fallback: avoid crashing split/calibration.
        idx_val = np.arange(x_mat.shape[0])
        dtrain = xgb.QuantileDMatrix(x_mat, label=y_vec, feature_names=list(FEATURE_COLUMNS))
        booster = xgb.train(xgb_params, dtrain, num_boost_round=15, verbose_eval=False)
        # Emit clamped empirical prior probabilities when only one label class exists.
        prior = float(np.mean(y_vec))
        calibrated_probs = np.full(x_mat.shape[0], min(0.99, max(0.01, prior)), dtype=np.float64)

    calibrated_probs = np.clip(calibrated_probs, 0.0001, 0.9999)

    # Compute exact tree-path Shapley values for auditability of risk predictions.
    explainer = shap.TreeExplainer(booster)
    shap_raw = explainer.shap_values(x_mat)
    # Handle older SHAP returning `[neg_class, pos_class]` lists or 3D tensors.
    if isinstance(shap_raw, list):
        shap_matrix = np.asarray(shap_raw[-1], dtype=np.float64)
    else:
        shap_matrix = np.asarray(shap_raw, dtype=np.float64)
    # Collapse 3D binary-class SHAP tensors to positive-class attributions.
    if shap_matrix.ndim == 3:
        shap_matrix = shap_matrix[:, :, -1]

    # Summarize global feature importance as mean absolute SHAP magnitude.
    global_shap_importance = {
        FEATURE_COLUMNS[i]: round(float(np.mean(np.abs(shap_matrix[:, i]))), 6)
        for i in range(len(FEATURE_COLUMNS))
    }

    # Extract top-3 per-course SHAP attribution drivers as compact JSON strings.
    top_shap_json_rows: list[str] = []
    for row_idx in range(shap_matrix.shape[0]):
        # Sort features by |SHAP| descending and serialize top 3 signed contributions.
        order = np.argsort(np.abs(shap_matrix[row_idx]))[::-1][:3]
        drivers = {
            FEATURE_COLUMNS[int(col_i)]: round(float(shap_matrix[row_idx, int(col_i)]), 4)
            for col_i in order
        }
        # Persist compact top-3 SHAP drivers JSON string for BI tooltip rendering.
        top_shap_json_rows.append(json.dumps(drivers, separators=(",", ":")))

    # Evaluate out-of-fold ROC-AUC, Brier score, and binned calibration error (ECE).
    eval_y = y_vec[idx_val]
    eval_probs = calibrated_probs[idx_val]
    # Compute ROC-AUC only when validation fold contains both positive and negative labels.
    if np.unique(eval_y).shape[0] >= 2:
        raw_auc = roc_auc_score(eval_y, eval_probs)
        roc_auc = round(float(np.asarray(raw_auc, dtype=np.float64).reshape(-1)[0]), 6)
    else:
        # Handle single-class CI fixtures gracefully without raising `roc_auc_score` ValueError.
        roc_auc = 1.0 if math.isclose(float(np.mean(eval_y)), 1.0, rel_tol=1e-9, abs_tol=1e-9) else 0.5
    brier = round(float(brier_score_loss(eval_y, eval_probs)), 6)
    ece = compute_expected_calibration_error(eval_y, eval_probs)

    # Audit Pell-share cohort equity (Demographic Parity & Equalized Opportunity gaps).
    pell_share = np.asarray(
        # Extract college Pell-share column as NumPy float64 for fairness grouping.
        feature_table.column("college_pell_share_pct").to_numpy(zero_copy_only=False),
        dtype=np.float64,
    )
    # Compute Demographic Parity and Equalized Opportunity gaps on validation split.
    dp_diff, eo_diff = compute_pell_fairness_metrics(eval_y, eval_probs, pell_share[idx_val])
    fairness_alert = dp_diff > FAIRNESS_PARITY_ALERT_THRESHOLD

    # Bucket calibrated risk scores into HIGH (>=0.65), MODERATE (>=0.35), and LOW tiers.
    risk_tiers = [
        "HIGH" if float(p) >= 0.65 else ("MODERATE" if float(p) >= 0.35 else "LOW")
        for p in calibrated_probs
    ]
    scored_utc = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Assemble Arrow prediction table reusing L2 course metadata without copying buffers.
    scored_table = pa.table(
        {
            # Course grain identifiers and instructional classification flags.
            "term_code": feature_table.column("term_code"),
            "class_campus_code": feature_table.column("class_campus_code"),
            "college_code": feature_table.column("college_code"),
            "dept_code": feature_table.column("dept_code"),
            # Course catalog subject/number/title and gateway/developmental flags.
            "subject_code": feature_table.column("subject_code"),
            "course_number": feature_table.column("course_number"),
            "course_title": feature_table.column("course_title"),
            "is_gateway_course": feature_table.column("is_gateway_course"),
            # Observed enrollment volume and actual historical DFW rate.
            "is_developmental": feature_table.column("is_developmental"),
            "enrollment_n": feature_table.column("enrollment_n"),
            "dfw_rate_pct": feature_table.column("dfw_rate_pct"),
            # Model predictions, risk tiers, top-3 SHAP explanations, and lineage columns.
            "predicted_high_dfw_prob": pa.array(np.round(calibrated_probs, 4), type=pa.float64()),
            "risk_tier": pa.array(risk_tiers, type=pa.string()),
            "top_shap_drivers": pa.array(top_shap_json_rows, type=pa.string()),
            "model_version": pa.array([run_id] * feature_table.num_rows, type=pa.string()),
            # Persist cohort parity metric and scoring timestamp per row.
            "demographic_parity_diff": pa.array([dp_diff] * feature_table.num_rows, type=pa.float64()),
            "scored_at_utc": pa.array([scored_utc] * feature_table.num_rows, type=pa.string()),
        }
    )
    pq.write_table(scored_table, predictions_path, compression="zstd")

    # Register Arrow predictions directly into DuckDB `main_gold.mart_ml_gateway_dfw_risk`.
    if should_write_duckdb:
        con_w = duckdb.connect(str(resolved_db))
        try:
            # Zero-copy Arrow registration creates/replaces Gold ML table cleanly.
            con_w.execute("CREATE SCHEMA IF NOT EXISTS main_gold")
            con_w.register("scored_dfw_arrow", scored_table)
            con_w.execute("CREATE OR REPLACE TABLE main_gold.mart_ml_gateway_dfw_risk AS SELECT * FROM scored_dfw_arrow")
        finally:
            con_w.close()

    # Build L2-governed JSON model card recording hyperparameters, calibration, and SHAP.
    model_card = {
        "model_name": "gateway_dfw_risk_xgboost",
        "run_id": run_id,
        "scored_at_utc": scored_utc,
        # Governance metadata matching dbt L2_Internal & FERPA T2 classification.
        "sensitivity_level": "L2_Internal",
        "ferpa_tier": "T2_Deidentified_Suppressed",
        "domain_owner": "Provost_Academic_Affairs",
        "algorithm": "XGBoost QuantileDMatrix + Platt Calibration",
        # Target cutoff, input feature schema, and training hyperparameters.
        "target_definition": f"dfw_rate_pct >= {HIGH_DFW_THRESHOLD_PCT}",
        "feature_columns": list(FEATURE_COLUMNS),
        "hyperparameters": xgb_params,
        # Evaluation, calibration, and Pell fairness summary metrics.
        "metrics": {
            "row_count": int(feature_table.num_rows),
            "positive_rate": round(float(np.mean(y_vec)), 6),
            "roc_auc": roc_auc,
            # Brier probability loss, binned calibration error, and parity gaps.
            "brier_score": brier,
            "expected_calibration_error": ece,
            # Demographic Parity and Equalized Opportunity gaps across Pell cohorts.
            "demographic_parity_diff": dp_diff,
            "equalized_opportunity_diff": eo_diff,
            "fairness_alert": fairness_alert,
        },
        "global_shap_mean_abs": global_shap_importance,
    }
    # Persist JSON model card alongside Parquet snapshots before optional remote logging.
    model_card_path = export_dir / "gateway_dfw_model_card.json"
    model_card_bytes = (json.dumps(model_card, indent=2) + "\n").encode("utf-8")
    model_card_path.write_bytes(model_card_bytes)

    # Probe MLflow tracking server and log model + metrics when `--profile ml` is active.
    tracking_uri = (
        # Honor explicit parameter override before checking `MLFLOW_TRACKING_URI`.
        mlflow_tracking_uri if mlflow_tracking_uri is not None else os.getenv("MLFLOW_TRACKING_URI", "")
    ).strip()
    # Probe `/health` on resolved MLflow URI before importing heavy MLflow modules.
    resolved_mlflow_uri = _resolve_mlflow_tracking_uri(tracking_uri)
    mlflow_logged = False
    if resolved_mlflow_uri is not None:
        # Lazy-import MLflow and pandas (`infer_signature`) only when MLflow is reachable.
        import mlflow
        import mlflow.xgboost as mlflow_xgboost
        import pandas as pd
        from mlflow.models import infer_signature

        # Configure tracking URI and experiment name, silencing verbose env warnings.
        mlflow.set_tracking_uri(resolved_mlflow_uri)
        mlflow.set_experiment("eduoss-gateway-dfw-risk")
        logging.getLogger("mlflow.utils.environment").setLevel(logging.ERROR)
        # Infer strict MLflow input/output signature from 5-row sample dataframe.
        sample_df = pd.DataFrame(x_mat[:5], columns=pd.Index(FEATURE_COLUMNS))
        sig = infer_signature(sample_df, calibrated_probs[:5])
        with mlflow.start_run(run_name=run_id):
            # Log training hyperparameters, evaluation/fairness metrics, and L2 tags.
            mlflow.log_params({k: str(v) for k, v in xgb_params.items()})
            # Record dataset size, positive rate, AUC, Brier, ECE, and fairness metrics.
            mlflow.log_metrics(
                {
                    # Dataset size, positive label rate, and out-of-fold ROC-AUC.
                    "row_count": float(feature_table.num_rows),
                    "positive_rate": float(np.mean(y_vec)),
                    "roc_auc": roc_auc,
                    # Calibration & Pell demographic parity/opportunity gaps.
                    "brier_score": brier,
                    "expected_calibration_error": ece,
                    # Fairness disparity metrics tracked across Pell cohorts.
                    "demographic_parity_diff": dp_diff,
                    "equalized_opportunity_diff": eo_diff,
                }
            )
            # Attach governance classification and fairness alert tags to the MLflow run.
            mlflow.set_tag("sensitivity_level", "L2_Internal")
            mlflow.set_tag("ferpa_tier", "T2_Deidentified_Suppressed")
            mlflow.set_tag("fairness_alert", str(fairness_alert).lower())
            # Save booster in XGBoost UBJ binary format with pinned dependency versions.
            mlflow_xgboost.log_model(
                booster,
                artifact_path="model",
                # Register under canonical gateway DFW model name with inferred I/O signature.
                registered_model_name="gateway_dfw_risk_xgboost",
                signature=sig,
                # Provide 3-row input example so MLflow UI displays expected feature schema.
                input_example=sample_df.iloc[:3],
                # UBJ avoids legacy pickle/JSON warnings in modern XGBoost/MLflow.
                model_format="ubj",
                # Pin runtime ML dependency versions matching current container environment.
                pip_requirements=[
                    f"xgboost=={xgb.__version__}",
                    f"numpy=={np.__version__}",
                    # Pin scikit-learn and pandas versions alongside XGBoost/NumPy.
                    f"scikit-learn=={sklearn.__version__}",
                    f"pandas=={pd.__version__}",
                ],
            )
            # Upload JSON model card artifact alongside logged XGBoost model.
            mlflow.log_artifact(str(model_card_path), artifact_path="model_card")
        mlflow_logged = True

    # Archive features, predictions, and model card to MinIO S3 buckets when enabled.
    minio_logged = False
    if upload_to_minio:
        feat_bucket = os.getenv("MINIO_BUCKET_ML_FEATURES", "lakehouse-ml-features")
        mod_bucket = os.getenv("MINIO_BUCKET_ML_MODELS", "lakehouse-ml-models")
        # Upload Zstd feature Parquet into `lakehouse-ml-features`.
        ok1 = _upload_bytes_to_minio(
            # Target ML feature bucket and deterministic feature-table key.
            feat_bucket,
            "gateway_dfw/features.parquet",
            features_path.read_bytes(),
            "application/octet-stream",
        )
        # Upload immutable versioned model card JSON into `lakehouse-ml-models`.
        ok2 = _upload_bytes_to_minio(
            # Target ML model bucket under immutable `run_id` prefix.
            mod_bucket,
            f"gateway_dfw/{run_id}/model_card.json",
            model_card_bytes,
            "application/json",
        )
        # Upload latest predictions Parquet snapshot for downstream consumers.
        ok3 = _upload_bytes_to_minio(
            # Overwrite `latest/predictions.parquet` so BI/downstream readers see newest scores.
            mod_bucket,
            "gateway_dfw/latest/predictions.parquet",
            predictions_path.read_bytes(),
            "application/octet-stream",
        )
        # Mark MinIO artifact logging succeeded only if all three uploads passed.
        minio_logged = ok1 and ok2 and ok3

    # Return frozen metrics summary dataclass to Dagster asset or CLI entrypoint.
    return GatewayDfwMetrics(
        run_id=run_id,
        row_count=int(feature_table.num_rows),
        positive_rate=round(float(np.mean(y_vec)), 6),
        # Evaluation, calibration, and fairness metrics.
        roc_auc=roc_auc,
        brier_score=brier,
        expected_calibration_error=ece,
        # Demographic Parity and Equalized Opportunity gaps.
        demographic_parity_diff=dp_diff,
        equalized_opportunity_diff=eo_diff,
        # Alert flag, remote logging statuses, and local export paths.
        fairness_alert=fairness_alert,
        mlflow_logged=mlflow_logged,
        minio_logged=minio_logged,
        # Local filesystem paths for Parquet features, predictions, and model card.
        features_parquet_path=str(features_path),
        predictions_parquet_path=str(predictions_path),
        model_card_path=str(model_card_path),
    )


def main() -> int:
    """CLI entrypoint running the L2 Gateway DFW pipeline and printing JSON metrics.

    Returns:
        Exit status ``0`` on completion.
    """
    metrics = run_gateway_dfw_pipeline()
    print(json.dumps(asdict(metrics), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
