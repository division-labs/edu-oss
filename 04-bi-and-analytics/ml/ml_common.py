"""Shared ML governance, calibration, Fairlearn auditing, MLflow, MinIO, and plot helpers."""

from __future__ import annotations

import io
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import requests
import seaborn as sns
from fairlearn.metrics import (
    MetricFrame,
    count as fl_count,
    demographic_parity_difference,
    equal_opportunity_difference,
    false_positive_rate,
    selection_rate,
    true_positive_rate,
)
from minio import Minio
from minio.error import S3Error
from mlflow import MlflowClient
from numpy.typing import NDArray
from sklearn.metrics import confusion_matrix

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
FAIRNESS_PARITY_ALERT_THRESHOLD = 0.15

FORBIDDEN_PII_COLUMNS: frozenset[str] = frozenset(
    {
        "person_id",
        "canonical_person_id",
        "university_id",
        "ssn_hash",
        "email",
        "first_name",
        "last_name",
        "legal_first_name",
        "legal_last_name",
        "dob",
        "birth_date",
    }
)


def assert_no_direct_pii(columns: Sequence[str]) -> None:
    """Enforce zero direct student PII columns before ML training or Parquet export."""
    leaked = FORBIDDEN_PII_COLUMNS.intersection({c.strip().lower() for c in columns})
    if leaked:
        raise ValueError(f"Direct PII columns forbidden in ML feature table: {sorted(leaked)}")


def compute_expected_calibration_error(
    y_true: NDArray[np.int64],
    y_prob: NDArray[np.float64],
    n_bins: int = 10,
) -> float:
    """Compute binned Expected Calibration Error (ECE) on calibrated probabilities."""
    assert y_true.shape[0] == y_prob.shape[0], "y_true and y_prob length mismatch"
    if y_true.shape[0] == 0:
        return 0.0
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = float(y_true.shape[0])
    for idx in range(n_bins):
        low = float(bins[idx])
        high = float(bins[idx + 1])
        mask = (y_prob >= low) & (y_prob <= high) if idx == n_bins - 1 else (y_prob >= low) & (y_prob < high)
        cnt = int(np.sum(mask))
        if cnt == 0:
            continue
        ece += (cnt / n) * abs(float(np.mean(y_true[mask])) - float(np.mean(y_prob[mask])))
    return round(float(ece), 6)


def audit_fairlearn_groups(
    y_true: NDArray[np.int64],
    y_pred: NDArray[np.int64],
    sensitive: NDArray[np.object_],
) -> tuple[float, float, dict[str, dict[str, float]]]:
    """Run Microsoft Fairlearn MetricFrame + demographic parity & equal opportunity diffs."""
    if len(np.unique(sensitive)) < 2:
        return 0.0, 0.0, {}
    mf = MetricFrame(
        metrics={
            "selection_rate": selection_rate,
            "true_positive_rate": true_positive_rate,
            "false_positive_rate": false_positive_rate,
            "count": fl_count,
        },
        y_true=y_true,
        y_pred=y_pred,
        sensitive_features=sensitive,
    )
    by_group: dict[str, dict[str, float]] = {}
    for grp, row in mf.by_group.iterrows():
        by_group[str(grp)] = {str(k): round(float(v), 4) for k, v in row.items()}
    dp_diff = round(float(demographic_parity_difference(y_true, y_pred, sensitive_features=sensitive)), 6)
    eo_diff = round(float(equal_opportunity_difference(y_true, y_pred, sensitive_features=sensitive)), 6)
    return dp_diff, eo_diff, by_group


def resolve_mlflow_tracking_uri(tracking_uri: str) -> str | None:
    """Return a reachable MLflow tracking URI (handling root or `/mlflow` static-prefix)."""
    base = tracking_uri.strip().rstrip("/")
    if not base:
        return None
    candidates = [base] if base.endswith("/mlflow") else [base, f"{base}/mlflow"]
    for cand in candidates:
        try:
            resp = requests.get(f"{cand}/health", timeout=2)
            if resp.ok:
                return cand
        except requests.RequestException:
            continue
    return None


def upload_bytes_to_minio(bucket: str, object_name: str, payload: bytes, content_type: str) -> bool:
    """Upload ML artifact bytes to MinIO using scoped `ml-pipeline-rw` credentials."""
    logger = logging.getLogger(__name__)
    try:
        scripts_dir = REPO_ROOT / "scripts"
        if (scripts_dir / "runtime_secrets.py").is_file():
            if str(scripts_dir) not in sys.path:
                sys.path.insert(0, str(scripts_dir))
            from runtime_secrets import get_minio_client

            client = get_minio_client("ml-pipeline-rw")
        else:
            endpoint = os.getenv("MINIO_ENDPOINT", "http://127.0.0.1:9000")
            secure = endpoint.startswith("https://")
            host = endpoint.replace("https://", "").replace("http://", "").rstrip("/")
            access_key = (
                os.getenv("MINIO_ML_PIPELINE_ACCESS_KEY")
                or os.getenv("MINIO_GOLD_WRITER_ACCESS_KEY")
                or os.getenv("AWS_ACCESS_KEY_ID")
                or os.getenv("MINIO_ROOT_USER", "minioadmin")
            )
            secret_key = (
                os.getenv("MINIO_ML_PIPELINE_SECRET_KEY")
                or os.getenv("MINIO_GOLD_WRITER_SECRET_KEY")
                or os.getenv("AWS_SECRET_ACCESS_KEY")
                or os.getenv("MINIO_ROOT_PASSWORD", "change_me_local_minio")
            )
            client = Minio(host, access_key=access_key, secret_key=secret_key, secure=secure)
        if not client.bucket_exists(bucket):
            client.make_bucket(bucket)
        buf = io.BytesIO(payload)
        client.put_object(bucket, object_name, buf, length=len(payload), content_type=content_type)
        return True
    except (S3Error, OSError, ConnectionError, TimeoutError, ValueError, RuntimeError) as exc:
        logger.warning("MinIO upload skipped for s3://%s/%s (%s).", bucket, object_name, exc)
        return False


def render_confusion_matrix_png(
    y_true: NDArray[np.int64],
    y_pred: NDArray[np.int64],
    title: str,
    *,
    labels: tuple[str, str] = ("Retained", "At Risk"),
) -> bytes:
    """Render an Okabe-Ito colorblind-safe seaborn confusion matrix heatmap as PNG bytes."""
    cm = confusion_matrix(y_true, y_pred, labels=[0, 1])
    fig, ax = plt.subplots(figsize=(4.6, 3.8), dpi=130)
    sns.heatmap(
        cm,
        annot=True,
        fmt="d",
        cmap=sns.light_palette("#0072B2", as_cmap=True),
        cbar=False,
        xticklabels=[f"Pred {labels[0]}", f"Pred {labels[1]}"],
        yticklabels=[f"Actual {labels[0]}", f"Actual {labels[1]}"],
        ax=ax,
    )
    ax.set_title(title, fontsize=11, pad=10)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def render_shap_drivers_png(top_shap: dict[str, float], title: str) -> bytes:
    """Render an Okabe-Ito horizontal bar plot of top mean(|SHAP|) drivers as PNG bytes."""
    items = list(top_shap.items())[:8]
    fig, ax = plt.subplots(figsize=(5.4, 3.4), dpi=130)
    if items:
        names = [k for k, _ in reversed(items)]
        vals = [v for _, v in reversed(items)]
        ax.barh(names, vals, color="#0072B2", edgecolor="#0f172a", linewidth=0.4)
        ax.set_xlabel("Mean |SHAP value|", fontsize=9)
    ax.set_title(title, fontsize=11, pad=8)
    ax.grid(axis="x", linestyle="--", alpha=0.35)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def register_model_alias_if_fair(
    tracking_uri: str,
    model_name: str,
    model_version: str,
    *,
    fairness_alert: bool,
) -> str:
    """Assign `@champion` in MLflow Registry when Fairlearn parity passes, else `@challenger`."""
    alias = "challenger" if fairness_alert else "champion"
    client = MlflowClient(tracking_uri=tracking_uri)
    client.set_registered_model_alias(model_name, alias, str(model_version))
    return alias
