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
import matplotlib.font_manager as fm
import matplotlib.gridspec as gridspec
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
from matplotlib.axes import Axes
from matplotlib.colors import LinearSegmentedColormap, Normalize
from matplotlib.patches import Rectangle
from minio import Minio
from minio.error import S3Error
from mlflow import MlflowClient
import mlflow
from numpy.typing import NDArray
from sklearn.metrics import average_precision_score, confusion_matrix, precision_recall_curve

_PREFERRED_SANS = ("Inter", "Helvetica Neue", "Avenir Next", "Lato", "Arial", "DejaVu Sans")
_AVAILABLE_FONTS = {f.name for f in fm.fontManager.ttflist}
_ACTIVE_SANS = [f for f in _PREFERRED_SANS if f in _AVAILABLE_FONTS] or ["DejaVu Sans"]
plt.rcParams.update(
    {
        "font.family": "sans-serif",
        "font.sans-serif": _ACTIVE_SANS,
        "axes.edgecolor": "#e2e8f0",
        "axes.linewidth": 0.75,
        "text.color": "#0f172a",
        "axes.labelcolor": "#334155",
        "xtick.color": "#64748b",
        "ytick.color": "#64748b",
        "figure.facecolor": "#ffffff",
        "axes.facecolor": "#ffffff",
        "savefig.facecolor": "#ffffff",
    }
)

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from scripts.governance_manifest import (
        BASELINE_DIRECT_PII_COLUMNS as _BASELINE_DIRECT_PII,
    )
    from scripts.governance_manifest import (
        load_governance_manifest as _load_governance_manifest,
    )
    from scripts.runtime_secrets import get_secret as _get_secret
except ImportError:
    _BASELINE_DIRECT_PII = frozenset(
        {
            "person_id",
            "canonical_person_id",
            "university_id",
            "constituent_id",
            "ssn",
            "plaintext_ssn",
            "social_security_number",
            "raw_ssn",
            "ssn_hash",
            "email",
            "email_address",
            "first_name",
            "last_name",
            "legal_first_name",
            "legal_last_name",
            "preferred_name",
            "dob",
            "birth_date",
        }
    )
    _load_governance_manifest = None

    def _get_secret(key: str, default: str = "") -> str:
        """Read a secret from ``<KEY>_FILE`` when present, falling back to env var ``key``.

        Args:
            key: Base environment variable name for the secret.
            default: Fallback value when neither file nor environment variable is set.

        Returns:
            Stripped secret value string.
        """
        # Prefer Docker/Kubernetes mounted secret files over plaintext env vars.
        fp = os.getenv(f"{key}_FILE", "").strip()
        if fp and Path(fp).is_file():
            return Path(fp).read_text(encoding="utf-8").strip()
        return os.getenv(key, default).strip()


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

FORBIDDEN_PII_COLUMNS: frozenset[str] = _BASELINE_DIRECT_PII


def assert_no_direct_pii(columns: Sequence[str], *, repo_root: Path = REPO_ROOT) -> None:
    """Enforce zero direct student PII columns before ML training or Parquet export.

    Preserves pseudonymous surrogate join keys (``student_key``, ``person_key``) and
    governed geospatial quasi-identifiers (``home_county_fips``, ``home_postal_prefix``).

    Args:
        columns: Iterable of feature or export column names to validate.
        repo_root: Repository root used to resolve the unified governance manifest.

    Raises:
        ValueError: If any column matches the direct PII denylist.
    """
    # Start from the baseline denylist and union manifest-defined direct PII columns.
    direct_pii = FORBIDDEN_PII_COLUMNS
    if _load_governance_manifest is not None:
        # Union column-catalog direct PII while keeping analytical quasi-identifiers allowed.
        direct_pii = direct_pii | _load_governance_manifest(
            repo_root=repo_root,
            prefer_manifest=False,
        ).direct_pii_columns
    # Compare normalized column names case-insensitively and fail closed on any leak.
    leaked = direct_pii.intersection({c.strip().lower() for c in columns})
    if leaked:
        raise ValueError(f"Direct PII columns forbidden in ML feature table: {sorted(leaked)}")


def compute_expected_calibration_error(
    y_true: NDArray[np.int64],
    y_prob: NDArray[np.float64],
    n_bins: int = 10,
) -> float:
    """Compute binned Expected Calibration Error (ECE) on calibrated probabilities.

    Args:
        y_true: Binary ground-truth labels (0 or 1).
        y_prob: Predicted positive-class probabilities in ``[0, 1]``.
        n_bins: Number of uniform probability bins across ``[0, 1]``.

    Returns:
        Sample-weighted mean absolute calibration error rounded to 6 decimals.
    """
    # Validate equal array lengths and short-circuit empty inputs.
    assert y_true.shape[0] == y_prob.shape[0], "y_true and y_prob length mismatch"
    if y_true.shape[0] == 0:
        return 0.0
    # Construct uniform bin edges and initialize the weighted ECE accumulator.
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = float(y_true.shape[0])
    # Accumulate bin-weighted gap between empirical rate and mean predicted probability.
    for idx in range(n_bins):
        low = float(bins[idx])
        high = float(bins[idx + 1])
        mask = (y_prob >= low) & (y_prob <= high) if idx == n_bins - 1 else (y_prob >= low) & (y_prob < high)
        # Skip empty bins before updating the weighted absolute calibration error.
        cnt = int(np.sum(mask))
        if cnt == 0:
            continue
        ece += (cnt / n) * abs(float(np.mean(y_true[mask])) - float(np.mean(y_prob[mask])))
    # Round final ECE to six decimals for deterministic governance logging.
    return round(float(ece), 6)


def audit_fairlearn_groups(
    y_true: NDArray[np.int64],
    y_pred: NDArray[np.int64],
    sensitive: NDArray[np.object_],
) -> tuple[float, float, dict[str, dict[str, float]]]:
    """Run Microsoft Fairlearn MetricFrame + demographic parity & equal opportunity diffs.

    Args:
        y_true: Binary ground-truth labels (0 or 1).
        y_pred: Binary model predictions (0 or 1).
        sensitive: Protected-attribute group labels aligned with ``y_true``.

    Returns:
        Tuple of ``(demographic_parity_diff, equal_opportunity_diff, by_group_metrics)``.
    """
    # Require at least two distinct subgroups to compute meaningful parity disparities.
    if len(np.unique(sensitive)) < 2:
        return 0.0, 0.0, {}
    # Evaluate core classification rates disaggregated by sensitive subgroup.
    mf = MetricFrame(
        metrics={
            "selection_rate": selection_rate,
            "true_positive_rate": true_positive_rate,
            # Track false-positive rates and subgroup support counts alongside recall.
            "false_positive_rate": false_positive_rate,
            "count": fl_count,
        },
        # Pass ground truth, predictions, and sensitive group vectors to MetricFrame.
        y_true=y_true,
        y_pred=y_pred,
        sensitive_features=sensitive,
    )
    # Serialize per-group metrics into plain JSON-friendly floats.
    by_group: dict[str, dict[str, float]] = {}
    for grp, row in mf.by_group.iterrows():
        by_group[str(grp)] = {str(k): round(float(v), 4) for k, v in row.items()}
    # Compute top-level Fairlearn demographic parity and equal opportunity gaps.
    dp_diff = round(float(demographic_parity_difference(y_true, y_pred, sensitive_features=sensitive)), 6)
    eo_diff = round(float(equal_opportunity_difference(y_true, y_pred, sensitive_features=sensitive)), 6)
    return dp_diff, eo_diff, by_group


def resolve_mlflow_tracking_uri(tracking_uri: str) -> str | None:
    """Return a reachable MLflow tracking URI (handling root or `/mlflow` static-prefix).

    Args:
        tracking_uri: Base HTTP/HTTPS tracking URI configured for MLflow.

    Returns:
        Reachable tracking URI string if ``/health`` responds OK, else ``None``.
    """
    # Strip whitespace and trailing slashes before probing candidate endpoints.
    base = tracking_uri.strip().rstrip("/")
    if not base:
        return None
    candidates = [base] if base.endswith("/mlflow") else [base, f"{base}/mlflow"]
    # Probe each candidate's health endpoint with a short timeout.
    for cand in candidates:
        try:
            resp = requests.get(f"{cand}/health", timeout=2)
            if resp.ok:
                return cand
        # Ignore transient network errors and try the next candidate URL.
        except requests.RequestException:
            continue
    return None


def upload_bytes_to_minio(bucket: str, object_name: str, payload: bytes, content_type: str) -> bool:
    """Upload ML artifact bytes to MinIO using scoped `ml-pipeline-rw` credentials.

    Args:
        bucket: Target S3/MinIO bucket name.
        object_name: Object key path inside ``bucket``.
        payload: Raw artifact bytes to upload.
        content_type: MIME content type for the uploaded object.

    Returns:
        ``True`` if the upload succeeded, or ``False`` when MinIO is unavailable.
    """
    logger = logging.getLogger(__name__)
    try:
        # Prefer the repository runtime-secrets helper when running inside the workspace.
        scripts_dir = REPO_ROOT / "scripts"
        if (scripts_dir / "runtime_secrets.py").is_file():
            if str(scripts_dir) not in sys.path:
                sys.path.insert(0, str(scripts_dir))
            # Load scoped ML pipeline client via workspace secrets helper.
            from runtime_secrets import get_minio_client

            client = get_minio_client("ml-pipeline-rw")
        else:
            # Fall back to environment variables when runtime_secrets is absent.
            endpoint = os.getenv("MINIO_ENDPOINT", "http://127.0.0.1:9000")
            secure = endpoint.startswith("https://")
            host = endpoint.replace("https://", "").replace("http://", "").rstrip("/")
            # Resolve scoped ML/Gold writer access key with local root fallback.
            access_key = (
                os.getenv("MINIO_ML_PIPELINE_ACCESS_KEY")
                or os.getenv("MINIO_GOLD_WRITER_ACCESS_KEY")
                # Fall back to generic AWS or local MinIO root access credentials.
                or os.getenv("AWS_ACCESS_KEY_ID")
                or os.getenv("MINIO_ROOT_USER", "minioadmin")
            )
            # Resolve matching secret key using the same precedence chain.
            secret_key = (
                _get_secret("MINIO_ML_PIPELINE_SECRET_KEY", "")
                or _get_secret("MINIO_GOLD_WRITER_SECRET_KEY", "")
                # Fall back to generic AWS or local MinIO root secret credentials.
                or _get_secret("AWS_SECRET_ACCESS_KEY", "")
                or _get_secret("MINIO_ROOT_PASSWORD", "change_me_local_minio")
            )
            # Instantiate S3-compatible MinIO client against the parsed endpoint.
            client = Minio(host, access_key=access_key, secret_key=secret_key, secure=secure)
        # Ensure the destination bucket exists before writing the object.
        if not client.bucket_exists(bucket):
            client.make_bucket(bucket)
        # Stream payload bytes with explicit content length and MIME type.
        buf = io.BytesIO(payload)
        client.put_object(bucket, object_name, buf, length=len(payload), content_type=content_type)
        return True
    except (S3Error, OSError, ConnectionError, TimeoutError, ValueError, RuntimeError) as exc:
        # Log and degrade gracefully so offline runs still emit local artifacts.
        logger.warning("MinIO upload skipped for s3://%s/%s (%s).", bucket, object_name, exc)
        return False


_INK = "#111827"
_TEXT = "#374151"
_MUTED = "#6b7280"
_GRID = "#f1f5f9"
_BORDER = "#e5e7eb"
_SURFACE = "#fafafa"
# EduOSS brand blue harmonized with canonical SHAP azure -> violet -> crimson
_BLUE = "#2563eb"
_BLUE_SOFT = "#93c5fd"
_EMERALD = "#059669"
_ROSE = "#e11d48"
_SLATE = "#64748b"
_SLATE_SOFT = "#94a3b8"
_SHAP_BLUE = "#008bfb"
_SHAP_MID = "#7c3aed"
_SHAP_RED = "#ff0051"
_W_MED = 500 if "Inter" in _ACTIVE_SANS else "normal"
_W_SEMI = 600 if "Inter" in _ACTIVE_SANS else "bold"

_FEATURE_LABELS: dict[str, str] = {
    "in_person_contact_hours": "In-Person Contact Hrs / Wk",
    "weekly_contact_hours": "Weekly Contact Hrs",
    "is_online_campus": "Online Campus Flag",
    "is_full_time": "Full-Time Load Flag",
    "is_transfer": "Transfer Admit Flag",
    "is_out_of_state": "Out-of-State Residency",
    "on_campus_housing": "On-Campus Housing",
    "hs_gpa": "High School GPA",
    "sat_superscore": "SAT Superscore",
    "transfer_credits_accepted": "Transfer Credits Accepted",
    "attempted_credits": "Attempted Credits",
    "n_courses": "Enrolled Course Count",
    "gateway_n": "Gateway Courses Taken",
    "dev_n": "Developmental Courses",
    "online_course_share": "Online Course Share",
    "midterm_dfw_n": "Midterm DFW Count",
    "midterm_dfw_rate": "Midterm DFW Rate",
    "term_gpa": "First-Term GPA",
    "credit_completion_ratio": "Credit Completion Ratio",
    "eot_dfw_n": "End-of-Term DFW Count",
    "eot_dfw_rate": "End-of-Term DFW Rate",
    "is_sap_early_warning": "SAP Early Warning Flag",
    "enrollment_n": "Course Enrollment (n)",
    "sch_by_class_campus": "Student Credit Hours",
    "is_gateway_course_num": "Gateway Course Flag",
    "is_developmental_num": "Developmental Course Flag",
    "is_summer_term_num": "Summer Term Flag",
    "college_pell_share_pct": "College Pell Share (%)",
    "college_retention_rate_pct": "College Retention Rate (%)",
    "term_seq_num": "Term Sequence Index",
    "prior_term_dfw_rate_pct": "Prior Term DFW Rate (%)",
    "prior_term_enrollment_n": "Prior Term Enrollment",
    "dept_rolling_dfw_rate_pct": "Dept Rolling DFW Rate (%)",
}


def format_feature_label(raw_name: str) -> str:
    """Translate raw SQL/ML feature column names into clean executive chart labels.

    Args:
        raw_name: Raw feature identifier from SQL marts or model feature lists.

    Returns:
        Human-readable label with domain acronyms preserved in uppercase.
    """
    # Return curated executive label when an explicit mapping exists.
    if raw_name in _FEATURE_LABELS:
        return _FEATURE_LABELS[raw_name]
    # Normalize snake_case suffixes and restore higher-ed acronyms.
    cleaned = raw_name.replace("_num", "").replace("_pct", " (%)").replace("_", " ").strip()
    return cleaned.title().replace("Gpa", "GPA").replace("Dfw", "DFW").replace("Sat", "SAT").replace("Sap", "SAP")


def render_confusion_matrix_png(
    y_true: NDArray[np.int64],
    y_pred: NDArray[np.int64],
    title: str,
    *,
    labels: tuple[str, str] = ("Retained", "At Risk"),
    subtitle: str | None = None,
    roc_auc: float | None = None,
) -> bytes:
    """Render a calm, modern EduOSS-styled confusion matrix with soft tinted cells and metric strip.

    Args:
        y_true: Binary ground-truth labels (0 or 1).
        y_pred: Binary predicted labels (0 or 1).
        title: Chart suptitle rendered at top-left.
        labels: Display names for ``(negative_class, positive_class)``.
        subtitle: Optional subtitle override beneath the main title.
        roc_auc: Optional ROC-AUC score prepended to the footer metric pill.

    Returns:
        PNG-encoded bytes of the rendered confusion matrix figure.
    """
    # Compute 2x2 confusion counts and total evaluated record count.
    cm = confusion_matrix(y_true, y_pred, labels=[0, 1])
    tn, fp, fn, tp = (int(cm[0, 0]), int(cm[0, 1]), int(cm[1, 0]), int(cm[1, 1]))
    total = max(tn + fp + fn + tp, 1)
    # Normalize each row to percentages for heatmap shading.
    row_sums = np.maximum(cm.sum(axis=1, keepdims=True), 1)
    row_pct = cm / row_sums * 100.0

    # Derive summary classification metrics for the bottom metric strip.
    precision = tp / max(tp + fp, 1)
    recall = tp / max(tp + fn, 1)
    specificity = tn / max(tn + fp, 1)
    f1 = (2.0 * precision * recall) / max(precision + recall, 1e-12)

    # Configure soft blue sequential palette and clean white figure canvas.
    cmap = LinearSegmentedColormap.from_list("eduoss_soft", ["#fafafa", "#f0f7ff", "#dbeafe", "#bfdbfe"])
    fig, ax = plt.subplots(figsize=(6.2, 4.9), dpi=220, facecolor="#ffffff")
    ax.set_facecolor("#ffffff")

    # Draw row-percentage heatmap tiles without default annotations.
    sns.heatmap(
        row_pct,
        annot=False,
        cmap=cmap,
        # Clamp color mapping to [0%, 100%] and disable colorbar.
        vmin=0.0,
        vmax=100.0,
        cbar=False,
        # Separate tiles cleanly with crisp white gutters.
        linewidths=4.5,
        linecolor="#ffffff",
        square=True,
        # Apply human-readable predicted and actual axis labels.
        xticklabels=[f"Predicted {labels[0]}", f"Predicted {labels[1]}"],
        yticklabels=[f"Actual\n{labels[0]}", f"Actual\n{labels[1]}"],
        ax=ax,
    )

    # Overlay subtle cell borders plus TN/FP/FN/TP tag, count, and row-share text.
    cell_tags = (("TN", "FP"), ("FN", "TP"))
    for i in range(2):
        for j in range(2):
            pct_val = float(row_pct[i, j])
            # Determine diagonal emphasis color for each confusion quadrant.
            cnt_val = int(cm[i, j])
            is_diag = i == j
            tag_color = _BLUE if is_diag and pct_val > 10.0 else _MUTED
            # Frame each heatmap cell with a hairline accent border.
            ax.add_patch(
                Rectangle(
                    # Inset rectangle slightly so white tile gutters stay clean.
                    (j + 0.025, i + 0.025),
                    0.95,
                    0.95,
                    # Highlight high-share diagonal cells in brand blue.
                    fill=False,
                    edgecolor="#bfdbfe" if is_diag and pct_val > 10.0 else _BORDER,
                    linewidth=0.8,
                )
            )
            # Place quadrant code (TN/FP/FN/TP) near the top of the cell.
            ax.text(
                j + 0.5,
                i + 0.25,
                cell_tags[i][j],
                # Center-align uppercase tag text in muted or brand ink.
                ha="center",
                va="center",
                # Style compact tag typography above the record count.
                fontsize=7.8,
                fontweight=_W_MED,
                color=tag_color,
            )
            # Place formatted record count prominently in the cell center.
            ax.text(
                j + 0.5,
                i + 0.52,
                f"{cnt_val:,}",
                # Render large tabular integer count in primary ink.
                ha="center",
                va="center",
                # Emphasize primary cell count size and weight.
                fontsize=15.0,
                fontweight=_W_MED,
                color=_INK,
            )
            # Place row-normalized percentage near the bottom of the cell.
            ax.text(
                j + 0.5,
                i + 0.76,
                f"{pct_val:.1f}%",
                # Use muted secondary typography for the supporting percentage.
                ha="center",
                va="center",
                # Render secondary percentage caption below the main count.
                fontsize=8.2,
                fontweight="normal",
                color=_MUTED,
            )
    # Style tick labels and draw left-aligned title and subtitle header.
    ax.tick_params(axis="both", length=0, pad=10, labelsize=8.6, colors=_TEXT)
    ax.set_yticklabels(ax.get_yticklabels(), rotation=0, va="center")
    fig.suptitle(title, x=0.06, y=0.96, ha="left", va="top", fontsize=11.4, fontweight=_W_MED, color=_INK)
    sub_text = subtitle or f"Holdout evaluation · n = {total:,} records · shading reflects row share"
    # Render subtitle line beneath the suptitle.
    fig.text(0.06, 0.902, sub_text, ha="left", va="top", fontsize=8.1, color=_MUTED)

    # Assemble footer metric summary items, optionally prepending ROC-AUC.
    metrics_parts = [
        f"Precision {precision:.3f}",
        f"Recall {recall:.3f}",
        # Include balanced F1 and true-negative specificity rates.
        f"F1 {f1:.3f}",
        f"Specificity {specificity:.3f}",
    ]
    # Prepend ROC-AUC when provided by the caller.
    if roc_auc is not None:
        metrics_parts.insert(0, f"AUC {roc_auc:.4f}")
    # Render centered rounded pill displaying the summary evaluation metrics.
    fig.text(
        0.50,
        0.052,
        "   ·   ".join(metrics_parts),
        # Center pill text and style with surface background and hairline border.
        ha="center",
        va="center",
        fontsize=7.9,
        fontweight="normal",
        # Apply neutral surface fill and crisp border styling.
        color=_TEXT,
        bbox={"boxstyle": "round,pad=0.45", "facecolor": _SURFACE, "edgecolor": _BORDER, "linewidth": 0.7},
    )
    # Finalize subplot margins before encoding the PNG buffer.
    fig.subplots_adjust(left=0.21, right=0.94, top=0.83, bottom=0.18)
    # Serialize figure to PNG bytes and free matplotlib state.
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=220, facecolor="#ffffff")
    plt.close(fig)
    return buf.getvalue()


def render_shap_drivers_png(
    top_shap: dict[str, float],
    title: str,
    *,
    subtitle: str | None = None,
) -> bytes:
    """Render a refined, minimal horizontal SHAP feature-attribution chart matching EduOSS tokens.

    Args:
        top_shap: Mapping of raw feature names to mean absolute SHAP values.
        title: Chart suptitle rendered at top-left.
        subtitle: Optional subtitle override beneath the main title.

    Returns:
        PNG-encoded bytes of the horizontal SHAP driver bar chart.
    """
    # Select up to the top eight features and scale figure height to row count.
    items = sorted(top_shap.items(), key=lambda kv: kv[1], reverse=True)[:8]
    fig_h = max(3.7, 1.45 + 0.42 * max(len(items), 1))
    fig, ax = plt.subplots(figsize=(6.9, fig_h), dpi=220, facecolor="#ffffff")
    ax.set_facecolor("#ffffff")

    # Plot ranked horizontal bars with brand-blue emphasis on the leading drivers.
    if items:
        ordered = list(reversed(items))
        names = [format_feature_label(k) for k, _ in ordered]
        vals = [float(v) for _, v in ordered]
        # Tier bar fills across primary, secondary, and supporting drivers.
        max_val = max(vals) if vals else 1.0
        colors = [_BLUE if idx == len(vals) - 1 else ("#93c5fd" if idx >= len(vals) - 3 else "#dbe3ec") for idx in range(len(vals))]
        bars = ax.barh(names, vals, height=0.52, color=colors, edgecolor="none", zorder=3)
        ax.set_xlim(0.0, max(max_val * 1.24, 0.01))
        # Annotate each bar tip with its formatted mean |SHAP| magnitude.
        for idx, (bar, val) in enumerate(zip(bars, vals, strict=True)):
            is_top = idx == len(vals) - 1
            # Offset label slightly past the bar tip for clean breathing room.
            ax.text(
                val + max_val * 0.024,
                bar.get_y() + bar.get_height() / 2.0,
                # Format value to 4 decimals and emphasize the #1 driver label.
                f"{val:.4f}",
                va="center",
                ha="left",
                fontsize=8.3,
                # Bold and darken the top driver for quick executive scanning.
                fontweight=_W_MED if is_top else "normal",
                color=_INK if is_top else _MUTED,
            )
    # Configure subtle x-gridlines behind horizontal bars.
    ax.set_xlabel("Mean |SHAP value| (log-odds impact)", fontsize=8.4, color=_MUTED, labelpad=8)
    ax.xaxis.grid(True, linestyle="-", linewidth=0.55, color=_GRID, zorder=0)
    ax.set_axisbelow(True)
    # Strip top, right, and bottom spines for minimalist framing.
    for spine in ("top", "right", "bottom"):
        ax.spines[spine].set_visible(False)
    # Keep a subtle left axis baseline and clean borderless tick styling.
    ax.spines["left"].set_color(_BORDER)
    ax.spines["left"].set_linewidth(0.75)
    ax.tick_params(axis="y", length=0, pad=10, labelsize=8.7, colors=_TEXT)
    ax.tick_params(axis="x", length=0, pad=6, labelsize=8.0, colors=_MUTED)

    # Render title header, tighten layout, and serialize to PNG bytes.
    fig.suptitle(title, x=0.04, y=0.96, ha="left", va="top", fontsize=11.4, fontweight=_W_MED, color=_INK)
    sub_text = subtitle or "TreeSHAP global feature attribution · primary driver highlighted in brand blue"
    fig.text(0.04, 0.892, sub_text, ha="left", va="top", fontsize=8.1, color=_MUTED)
    fig.tight_layout(rect=(0.02, 0.02, 0.98, 0.84))
    # Export figure buffer and release matplotlib memory.
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=220, facecolor="#ffffff")
    plt.close(fig)
    return buf.getvalue()


def render_calibration_curve_png(
    y_true: NDArray[np.int64],
    y_prob: NDArray[np.float64],
    title: str,
    *,
    brier_score: float,
    ece: float,
    threshold: float = 0.30,
    n_bins: int = 10,
    subtitle: str | None = None,
) -> bytes:
    """Render a minimal two-panel reliability diagram + score distribution matching EduOSS tokens.

    Args:
        y_true: Binary ground-truth labels (0 or 1).
        y_prob: Calibrated positive-class probability predictions.
        title: Chart suptitle rendered at top-left.
        brier_score: Precomputed Brier score displayed in the calibration pill.
        ece: Precomputed Expected Calibration Error displayed in the calibration pill.
        threshold: Active decision probability cutoff highlighted vertically.
        n_bins: Number of uniform bins for reliability curve aggregation.
        subtitle: Optional subtitle override beneath the main title.

    Returns:
        PNG-encoded bytes of the two-panel calibration and histogram figure.
    """
    # Sanitize arrays into [0, 1] floats and define uniform reliability bins.
    probs = np.clip(np.asarray(y_prob, dtype=np.float64), 0.0, 1.0)
    truth = np.asarray(y_true, dtype=np.float64)
    edges = np.linspace(0.0, 1.0, n_bins + 1)

    # Collect bin-level mean predicted probability and observed positive rate.
    mean_pred: list[float] = []
    frac_pos: list[float] = []
    # Include the upper boundary in the final bin so probability 1.0 is captured.
    for lo, hi in zip(edges[:-1], edges[1:], strict=True):
        mask = (probs >= lo) & (probs <= hi if hi >= 1.0 else probs < hi)
        # Skip empty probability bins when populating reliability curve points.
        if np.any(mask):
            mean_pred.append(float(np.mean(probs[mask])))
            frac_pos.append(float(np.mean(truth[mask])))

    # Create stacked 2-panel GridSpec with shared probability x-axis.
    fig = plt.figure(figsize=(6.6, 5.2), dpi=220, facecolor="#ffffff")
    gs = gridspec.GridSpec(2, 1, height_ratios=[3.2, 1.05], hspace=0.14)
    ax_top = fig.add_subplot(gs[0])
    ax_bot = fig.add_subplot(gs[1], sharex=ax_top)

    # Plot ideal diagonal calibration reference on the top panel.
    ax_top.set_facecolor("#ffffff")
    ax_top.plot([0.0, 1.0], [0.0, 1.0], linestyle="--", linewidth=0.95, color="#cbd5e1", label="Perfect calibration", zorder=2)
    # Overlay empirical reliability curve whenever at least one bin is populated.
    if mean_pred:
        pred_arr = np.asarray(mean_pred, dtype=np.float64)
        obs_arr = np.asarray(frac_pos, dtype=np.float64)
        # Shade calibration gap between observed and ideal predicted rates.
        ax_top.fill_between(pred_arr, obs_arr, pred_arr, color=_BLUE_SOFT, alpha=0.14, zorder=1)
        # Draw empirical reliability curve with circular bin markers.
        ax_top.plot(
            pred_arr,
            obs_arr,
            color=_BLUE,
            # Style connected markers cleanly with white halos.
            linewidth=1.65,
            marker="o",
            markersize=4.6,
            markerfacecolor=_BLUE,
            # Add white marker outlines and legend entry for the model series.
            markeredgecolor="#ffffff",
            markeredgewidth=1.1,
            label="Platt-calibrated XGBoost",
            zorder=4,
        )
    # Mark active decision cutoff and set top-panel axis limits and grid.
    ax_top.axvline(threshold, linestyle=":", linewidth=1.05, color=_ROSE, alpha=0.85, label=f"Threshold ({threshold:.2f})")
    ax_top.set_xlim(-0.02, 1.02)
    ax_top.set_ylim(-0.03, 1.05)
    ax_top.set_ylabel("Observed rate", fontsize=8.4, color=_MUTED, labelpad=8)
    # Add light horizontal/vertical gridlines behind calibration curves.
    ax_top.grid(True, linestyle="-", linewidth=0.55, color=_GRID, zorder=0)
    # Place borderless three-column legend above the reliability plot.
    ax_top.legend(
        loc="lower left",
        bbox_to_anchor=(-0.01, 1.02),
        ncol=3,
        # Render borderless compact legend across three columns.
        frameon=False,
        fontsize=7.8,
        columnspacing=1.2,
        # Set consistent legend handle width and ink tone.
        handlelength=1.6,
        labelcolor=_TEXT,
    )
    # Display Brier score and ECE inside a bottom-right summary badge.
    ax_top.text(
        0.97,
        0.08,
        f"Brier {brier_score:.4f}   ·   ECE {ece:.4f}",
        # Position badge in axes coordinates with neutral pill styling.
        transform=ax_top.transAxes,
        ha="right",
        va="bottom",
        fontsize=8.0,
        # Style badge text and rounded border box.
        color=_TEXT,
        bbox={"boxstyle": "round,pad=0.4", "facecolor": _SURFACE, "edgecolor": _BORDER, "linewidth": 0.7},
    )
    # Hide redundant top x-tick labels and remove top/right spines.
    plt.setp(ax_top.get_xticklabels(), visible=False)
    for spine in ("top", "right"):
        ax_top.spines[spine].set_visible(False)
    # Soften remaining left and bottom axis borders.
    ax_top.spines["left"].set_color(_BORDER)
    ax_top.spines["bottom"].set_color(_BORDER)

    # Render bottom histogram showing predicted probability density and cutoff.
    ax_bot.set_facecolor("#ffffff")
    ax_bot.hist(probs, bins=24, range=(0.0, 1.0), color="#bfdbfe", edgecolor="#ffffff", linewidth=0.5, zorder=3)
    ax_bot.axvline(threshold, linestyle=":", linewidth=1.05, color=_ROSE, zorder=4)
    ax_bot.set_xlabel("Calibrated predicted risk probability", fontsize=8.4, color=_MUTED, labelpad=7)
    # Configure bottom-panel labels, grid, and matching minimal spines.
    ax_bot.set_ylabel("n", fontsize=8.0, color=_MUTED, labelpad=8)
    ax_bot.grid(axis="y", linestyle="-", linewidth=0.55, color=_GRID, zorder=0)
    for spine in ("top", "right"):
        ax_bot.spines[spine].set_visible(False)
    # Synchronize subtle border colors and borderless ticks across both panels.
    ax_bot.spines["left"].set_color(_BORDER)
    ax_bot.spines["bottom"].set_color(_BORDER)
    ax_bot.tick_params(length=0, pad=6, labelsize=8.0, colors=_MUTED)
    ax_top.tick_params(length=0, pad=6, labelsize=8.0, colors=_MUTED)

    # Add header text, adjust subplot margins, and export PNG bytes.
    fig.suptitle(title, x=0.06, y=0.968, ha="left", va="top", fontsize=11.4, fontweight=_W_MED, color=_INK)
    sub_text = subtitle or f"Reliability curve & score distribution · n = {len(truth):,} holdout records"
    fig.text(0.06, 0.916, sub_text, ha="left", va="top", fontsize=8.1, color=_MUTED)
    fig.subplots_adjust(left=0.12, right=0.96, top=0.80, bottom=0.12)
    # Serialize figure to memory buffer and close the figure handle.
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=220, facecolor="#ffffff")
    plt.close(fig)
    return buf.getvalue()


def render_lifecycle_progression_png(
    stage_rows: Sequence[dict[str, float | str]],
    logit_auc: float,
    title: str,
    *,
    fairness_threshold: float = FAIRNESS_PARITY_ALERT_THRESHOLD,
) -> bytes:
    """Render a minimal two-panel summary of life-cycle AUC lift and Fairlearn subgroup parity.

    Args:
        stage_rows: Ordered stage summary dicts containing ``milestone``,
            ``roc_auc``, ``pell_dp_diff``, and ``pell_eo_diff`` keys.
        logit_auc: End-of-term logistic regression benchmark ROC-AUC.
        title: Chart suptitle rendered at top-left.
        fairness_threshold: Parity disparity threshold drawn as an alert line.

    Returns:
        PNG-encoded bytes of the two-panel lifecycle progression figure.
    """
    # Map stage codes to two-line captions explaining new signal availability.
    stage_captions: dict[str, str] = {
        "adm": "ADM\nPre-College",
        "cen": "CEN\nContact Hrs",
        # Midterm DFW signals and end-of-term GPA enter at MID and EOT.
        "mid": "MID\nMidterm DFW",
        "eot": "EOT\nTerm GPA",
    }
    # Extract aligned milestone indices, tick labels, and ROC-AUC series.
    x_idx = np.arange(len(stage_rows), dtype=np.float64)
    x_labels = [stage_captions.get(str(r["milestone"]).lower(), str(r["milestone"]).upper()) for r in stage_rows]
    aucs = [float(r["roc_auc"]) for r in stage_rows]
    # Extract Pell demographic parity and equal opportunity disparities per stage.
    dp_vals = [float(r["pell_dp_diff"]) for r in stage_rows]
    eo_vals = [float(r["pell_eo_diff"]) for r in stage_rows]

    # Create side-by-side panels and apply consistent EduOSS axis styling.
    fig, (ax_l, ax_r) = plt.subplots(1, 2, figsize=(10.2, 4.4), dpi=220, facecolor="#ffffff")
    for ax in (ax_l, ax_r):
        ax.set_facecolor("#ffffff")
        # Remove top and right frame borders for clean modern axes.
        for spine in ("top", "right"):
            ax.spines[spine].set_visible(False)
        # Apply neutral axis borders and soft horizontal gridlines.
        ax.spines["left"].set_color(_BORDER)
        ax.spines["bottom"].set_color(_BORDER)
        ax.grid(axis="y", linestyle="-", linewidth=0.55, color=_GRID, zorder=0)
        # Remove tick marks while preserving crisp padded axis labels.
        ax.tick_params(axis="x", length=0, pad=8, labelsize=8.2, colors=_TEXT)
        ax.tick_params(axis="y", length=0, pad=6, labelsize=8.0, colors=_MUTED)

    # Plot left-panel stage-censored XGBoost ROC-AUC trajectory.
    ax_l.plot(
        x_idx,
        aucs,
        color=_BLUE,
        # Highlight milestone nodes with white-ringed markers.
        linewidth=1.75,
        marker="o",
        markersize=5.2,
        markerfacecolor=_BLUE,
        # Finish marker edge styling and legend label.
        markeredgecolor="#ffffff",
        markeredgewidth=1.2,
        label="XGBoost (stage-censored)",
        zorder=4,
    )
    # Overlay logistic benchmark line and calibrate left y-axis bounds.
    ax_l.axhline(logit_auc, linestyle="--", linewidth=1.0, color=_EMERALD, alpha=0.85, label=f"statsmodels Logit EOT ({logit_auc:.3f})", zorder=3)
    y_min = max(0.45, min(aucs) - 0.09) if aucs else 0.50
    ax_l.set_ylim(y_min, 1.06)
    # Annotate each milestone marker while avoiding collisions on steep jumps.
    for idx_i, (xi, val) in enumerate(zip(x_idx, aucs, strict=True)):
        y_off = -0.032 if idx_i == 0 and len(aucs) > 1 and aucs[1] - val > 0.15 else 0.026
        va_align = "top" if y_off < 0 else "bottom"
        # Place clamped AUC value label above or below the milestone node.
        ax_l.text(
            xi,
            min(max(val + y_off, y_min + 0.015), 1.035),
            # Format AUC to three decimals with a soft white halo box.
            f"{val:.3f}",
            ha="center",
            va=va_align,
            fontsize=8.2,
            # Ensure label remains legible over gridlines and trend line.
            fontweight=_W_MED,
            color=_INK,
            bbox={"boxstyle": "round,pad=0.14", "facecolor": "#ffffff", "edgecolor": "none", "alpha": 0.9},
            zorder=5,
        )
    # Label left-panel ticks, axes, title, and compact inline legend.
    ax_l.set_xticks(x_idx)
    ax_l.set_xticklabels(x_labels)
    ax_l.set_ylabel("Holdout ROC-AUC", fontsize=8.4, color=_MUTED, labelpad=8)
    ax_l.set_title("Predictive lift across milestones", loc="left", fontsize=9.3, fontweight=_W_MED, color=_TEXT, pad=22)
    # Position two-column legend above the plot frame.
    ax_l.legend(
        loc="lower left",
        bbox_to_anchor=(-0.01, 1.01),
        ncol=2,
        # Style legend without frame chrome.
        frameon=False,
        fontsize=7.6,
        columnspacing=1.1,
        # Apply uniform handle length and readable label ink.
        handlelength=1.5,
        labelcolor=_TEXT,
    )

    # Plot right-panel grouped bars for Pell demographic parity and equal opportunity.
    width = 0.30
    bars_dp = ax_r.bar(x_idx - width / 2.0, dp_vals, width=width, color=_BLUE, alpha=0.88, label="Pell Demographic Parity", zorder=3)
    bars_eo = ax_r.bar(x_idx + width / 2.0, eo_vals, width=width, color=_EMERALD, alpha=0.78, label="Pell Equal Opportunity", zorder=3)
    # Draw horizontal governance alert threshold across all milestones.
    ax_r.axhline(
        fairness_threshold,
        linestyle="--",
        linewidth=1.0,
        # Highlight threshold line in rose for immediate disparity visibility.
        color=_ROSE,
        alpha=0.82,
        label=f"Alert threshold ({fairness_threshold:.2f})",
        zorder=4,
    )
    # Scale right y-axis with headroom for bar value annotations.
    ymax_r = max([fairness_threshold, *dp_vals, *eo_vals, 0.10]) * 1.28
    ax_r.set_ylim(0.0, ymax_r)
    # Annotate every disparity bar with its formatted numeric magnitude.
    for bars in (bars_dp, bars_eo):
        for bar in bars:
            h = float(bar.get_height())
            # Center numeric disparity label just above each bar top.
            ax_r.text(
                bar.get_x() + bar.get_width() / 2.0,
                h + ymax_r * 0.02,
                f"{h:.3f}",
                # Align compact muted value text above the bar.
                ha="center",
                va="bottom",
                fontsize=7.5,
                color=_MUTED,
            )
    # Label right-panel ticks, axes, title, and three-column equity legend.
    ax_r.set_xticks(x_idx)
    ax_r.set_xticklabels(x_labels)
    ax_r.set_ylabel("Absolute subgroup disparity", fontsize=8.4, color=_MUTED, labelpad=8)
    ax_r.set_title("Microsoft Fairlearn equity audit (lower is fairer)", loc="left", fontsize=9.3, fontweight=_W_MED, color=_TEXT, pad=22)
    # Position equity legend above the right panel.
    ax_r.legend(
        loc="lower left",
        bbox_to_anchor=(-0.01, 1.01),
        ncol=3,
        # Use tight horizontal spacing so all three legend items fit cleanly.
        frameon=False,
        fontsize=7.3,
        columnspacing=0.9,
        # Match handle width and primary text ink across legend items.
        handlelength=1.3,
        labelcolor=_TEXT,
    )

    # Render figure suptitle at top-left.
    fig.suptitle(title, x=0.04, y=0.968, ha="left", va="top", fontsize=11.6, fontweight=_W_MED, color=_INK)
    # Render explanatory subtitle on stage censoring and protected-attribute holdout.
    fig.text(
        0.04,
        0.902,
        "Pre-college HS GPA & SAT retire after ADM as weekly contact hours enter at CEN · Protected attributes held out from training",
        # Align explanatory subtitle in muted typography.
        ha="left",
        va="top",
        fontsize=8.1,
        color=_MUTED,
    )
    # Tune two-panel spacing before encoding the figure.
    fig.subplots_adjust(left=0.075, right=0.975, top=0.73, bottom=0.14, wspace=0.22)
    # Encode PNG bytes and close figure handle.
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=220, facecolor="#ffffff")
    plt.close(fig)
    return buf.getvalue()


def render_confusion_matrix_by_stage_png(
    stage_cm_rows: Sequence[dict[str, int | str]],
    title: str,
    *,
    highlight_stage: str = "cen",
    subtitle: str | None = None,
) -> bytes:
    """Render a minimal 4-panel small-multiples Confusion Matrix Trajectory chart (TN/FP/TP/FN).

    Args:
        stage_cm_rows: Ordered stage dicts containing ``label``, ``tn``, ``fp``,
            ``tp``, and ``fn`` holdout counts.
        title: Chart suptitle rendered at top-left.
        highlight_stage: Case-insensitive stage code to shade vertically.
        subtitle: Optional subtitle override beneath the main title.

    Returns:
        PNG-encoded bytes of the four-row confusion-matrix trajectory figure.
    """
    # Map milestone codes to two-line academic calendar labels.
    stage_captions: dict[str, str] = {
        "adm": "ADM\nAdmissions",
        "cen": "CEN\n10th-Day Census",
        # Later milestones add midterm DFW and end-of-term GPA outcomes.
        "mid": "MID\nMidterm Grades",
        "eot": "EOT\nEnd of Term",
    }
    # Build aligned stage x-coordinates and readable tick captions.
    x_idx = np.arange(len(stage_cm_rows), dtype=np.float64)
    x_labels = [stage_captions.get(str(r["label"]).lower(), str(r["label"])) for r in stage_cm_rows]

    # Configure the four confusion-matrix quadrant tracks and semantic colors.
    panels: list[tuple[str, str, str]] = [
        ("tn", "Retained · Match\n(TN)", _EMERALD),
        ("fp", "Retained · False Alarm\n(FP)", _SLATE),
        # At-risk outcome tracks distinguish detected TP from missed FN counts.
        ("tp", "At-Risk · Match\n(TP)", _BLUE),
        ("fn", "At-Risk · Missed\n(FN)", _ROSE),
    ]
    # Compute shared y-axis ceiling rounded to clean 200-record increments.
    all_vals = [int(r[key]) for r in stage_cm_rows for key, _, _ in panels]
    y_max = max(all_vals, default=100)
    y_top = max(int(np.ceil((y_max * 1.22) / 200.0) * 200), 10)

    # Identify column indices matching the highlighted milestone band.
    hi_positions = [i for i, r in enumerate(stage_cm_rows) if str(r["label"]).lower() == highlight_stage.lower()]

    # Allocate four vertically stacked shared-scale subplots.
    fig, axes = plt.subplots(4, 1, figsize=(7.6, 6.4), dpi=220, sharex=True, sharey=True, facecolor="#ffffff")
    fig.subplots_adjust(left=0.23, right=0.96, top=0.85, bottom=0.11, hspace=0.08)

    # Render each confusion quadrant series with highlight shading and count callouts.
    for ax, (key, row_label, color) in zip(axes, panels, strict=True):
        vals = [int(r[key]) for r in stage_cm_rows]
        ax.set_facecolor("#ffffff")
        # Shade the vertical band for the highlighted milestone (typically CEN).
        for hp in hi_positions:
            ax.axvspan(hp - 0.14, hp + 0.14, color="#f1f5f9", alpha=0.95, zorder=0)
        # Plot milestone count line with white-edged circular markers.
        ax.plot(
            x_idx,
            vals,
            color=color,
            # Style series stroke and node markers.
            linewidth=1.65,
            marker="o",
            markersize=4.6,
            markerfacecolor=color,
            # Add crisp white marker border above the translucent fill.
            markeredgecolor="#ffffff",
            markeredgewidth=1.1,
            zorder=4,
        )
        # Fill subtle translucent area under the stage trajectory.
        ax.fill_between(x_idx, 0, vals, color=color, alpha=0.04, zorder=2)
        # Annotate each milestone node with its formatted integer record count.
        for xi, val in zip(x_idx, vals, strict=True):
            ax.text(
                xi,
                min(val + y_top * 0.08, y_top * 0.88),
                # Format integer count above each stage node.
                f"{val:,}",
                ha="center",
                va="bottom",
                fontsize=7.8,
                # Keep label above line elements in primary ink.
                fontweight=_W_MED,
                color=_INK,
                zorder=5,
            )
        # Set shared y-scale, horizontal row label, and light gridlines.
        ax.set_ylim(0, y_top)
        ax.set_ylabel(row_label, rotation=0, ha="right", va="center", labelpad=14, fontsize=8.0, fontweight="normal", color=_TEXT)
        ax.yaxis.grid(True, linestyle="-", linewidth=0.5, color=_GRID, zorder=1)
        ax.spines["top"].set_visible(False)
        # Remove unused spines and style clean bottom divider and ticks.
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_visible(False)
        ax.spines["bottom"].set_color(_BORDER)
        ax.spines["bottom"].set_linewidth(0.75)
        # Apply borderless axis tick labels across both axes.
        ax.tick_params(axis="y", labelsize=7.6, colors=_MUTED, length=0, pad=6)
        ax.tick_params(axis="x", length=0, pad=8, labelsize=8.1, colors=_TEXT)

    # Apply shared milestone ticks on the bottom panel and pad horizontal limits.
    axes[-1].set_xticks(x_idx)
    axes[-1].set_xticklabels(x_labels)
    axes[-1].set_xlim(-0.35, max(len(stage_cm_rows) - 0.65, 0.5))

    # Render title header and serialize figure to PNG bytes.
    fig.suptitle(title, x=0.05, y=0.962, ha="left", va="top", fontsize=11.6, fontweight=_W_MED, color=_INK)
    sub_text = subtitle or "Shared-scale holdout counts across milestones · shaded column highlights 10th-day Census transition"
    fig.text(0.05, 0.912, sub_text, ha="left", va="top", fontsize=8.1, color=_MUTED)
    buf = io.BytesIO()
    # Export PNG buffer and close matplotlib figure.
    fig.savefig(buf, format="png", dpi=220, facecolor="#ffffff")
    plt.close(fig)
    return buf.getvalue()


def render_shap_beeswarm_png(
    shap_values: NDArray[np.float64],
    x_eval: NDArray[np.float64],
    feature_names: Sequence[str],
    title: str,
    *,
    max_features: int = 8,
    subtitle: str | None = None,
) -> bytes:
    """Render a refined directional SHAP beeswarm plot showing both magnitude and feature-value direction.

    Args:
        shap_values: 2D array of SHAP attributions shaped ``(n_samples, n_features)``.
        x_eval: 2D array of raw feature values aligned with ``shap_values``.
        feature_names: Feature column names aligned with columns of ``shap_values``.
        title: Chart suptitle rendered at top-left.
        max_features: Maximum number of top features ranked by mean ``|SHAP|``.
        subtitle: Optional subtitle override beneath the main title.

    Returns:
        PNG-encoded bytes of the directional SHAP beeswarm figure.
    """
    # Cast input matrices to float64 and compute global mean |SHAP| per feature.
    sv = np.asarray(shap_values, dtype=np.float64)
    xv = np.asarray(x_eval, dtype=np.float64)
    mean_abs = np.mean(np.abs(sv), axis=0)
    # Reverse top-k indices so the strongest driver appears at the top row.
    top_idx = [int(i) for i in np.argsort(mean_abs)[::-1][:max_features]]
    ordered_idx = list(reversed(top_idx))

    # Deterministically subsample up to 450 holdout records to avoid overplotting.
    rng = np.random.default_rng(42)
    sample_n = min(sv.shape[0], 450)
    row_sel = rng.choice(sv.shape[0], size=sample_n, replace=False) if sv.shape[0] > sample_n else np.arange(sv.shape[0])

    # Initialize SHAP blue-violet-crimson colormap and dynamic-height canvas.
    cmap = LinearSegmentedColormap.from_list("eduoss_shap_bee", [_SHAP_BLUE, _SHAP_MID, _SHAP_RED])
    fig_h = max(4.0, 1.55 + 0.44 * max(len(ordered_idx), 1))
    fig, ax = plt.subplots(figsize=(7.2, fig_h), dpi=220, facecolor="#ffffff")
    # Set clean white plot background and zero-impact vertical reference line.
    ax.set_facecolor("#ffffff")
    ax.axvline(0.0, color="#cbd5e1", linewidth=0.9, zorder=1)

    # Scatter jittered SHAP values per feature colored by robust [5%, 95%] feature value.
    for y_pos, col_i in enumerate(ordered_idx):
        s_col = sv[row_sel, col_i]
        x_col = xv[row_sel, col_i]
        lo, hi = float(np.nanpercentile(x_col, 5)), float(np.nanpercentile(x_col, 95))
        # Normalize feature values and draw bounded vertical jitter for density visibility.
        norm = np.clip((x_col - lo) / max(hi - lo, 1e-9), 0.0, 1.0)
        jitter = rng.normal(0.0, 0.14, size=s_col.shape[0])
        # Plot jittered SHAP swarm row for this feature.
        ax.scatter(
            s_col,
            y_pos + np.clip(jitter, -0.30, 0.30),
            # Encode low-to-high feature values across the canonical SHAP gradient.
            c=norm,
            cmap=cmap,
            vmin=0.0,
            vmax=1.0,
            # Keep semi-transparent borderless dots for clean overlap blending.
            s=11.0,
            alpha=0.68,
            edgecolors="none",
            zorder=3,
        )

    # Format feature labels, directional x-axis caption, and subtle grid.
    ax.set_yticks(range(len(ordered_idx)))
    ax.set_yticklabels([format_feature_label(feature_names[i]) for i in ordered_idx])
    ax.set_xlabel("SHAP value (left = lower risk · right = higher risk)", fontsize=8.3, color=_MUTED, labelpad=8)
    ax.xaxis.grid(True, linestyle="-", linewidth=0.5, color=_GRID, zorder=0)
    # Remove non-bottom spines and style clean borderless tick labels.
    for spine in ("top", "right", "left"):
        ax.spines[spine].set_visible(False)
    ax.spines["bottom"].set_color(_BORDER)
    ax.spines["bottom"].set_linewidth(0.75)
    # Apply muted tick typography on x and darker feature names on y.
    ax.tick_params(axis="y", length=0, pad=10, labelsize=8.6, colors=_TEXT)
    ax.tick_params(axis="x", length=0, pad=6, labelsize=8.0, colors=_MUTED)

    # Attach slim Low-to-High colorbar explaining feature-value shading.
    sm_bar = plt.cm.ScalarMappable(cmap=cmap, norm=Normalize(vmin=0.0, vmax=1.0))
    sm_bar.set_array([])
    cbar = fig.colorbar(sm_bar, ax=ax, fraction=0.022, pad=0.03, aspect=26)
    cbar.outline.set_visible(False)
    # Label only low/high endpoints to keep the colorbar uncluttered.
    cbar.set_ticks([0.0, 1.0])
    cbar.set_ticklabels(["Low", "High"])
    cbar.ax.tick_params(length=0, labelsize=7.6, colors=_MUTED)
    cbar.set_label("Feature value", fontsize=7.8, color=_MUTED, labelpad=4)

    # Render title header, tighten layout, and export PNG bytes.
    fig.suptitle(title, x=0.04, y=0.962, ha="left", va="top", fontsize=11.4, fontweight=_W_MED, color=_INK)
    sub_text = subtitle or f"Directional TreeSHAP distribution across {sample_n:,} sampled holdout records"
    fig.text(0.04, 0.896, sub_text, ha="left", va="top", fontsize=8.1, color=_MUTED)
    fig.tight_layout(rect=(0.02, 0.02, 0.96, 0.85))
    # Write PNG to memory buffer and close the figure.
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=220, facecolor="#ffffff")
    plt.close(fig)
    return buf.getvalue()


def render_shap_waterfall_png(
    shap_row: NDArray[np.float64],
    x_row: NDArray[np.float64],
    base_value: float,
    pred_prob: float,
    feature_names: Sequence[str],
    title: str,
    *,
    max_features: int = 7,
    subtitle: str | None = None,
) -> bytes:
    """Render an individual-record SHAP waterfall decomposition from base log-odds to final risk.

    Args:
        shap_row: 1D array of SHAP attributions for a single student/record.
        x_row: 1D array of raw feature values for the same record.
        base_value: Expected model log-odds prior before feature contributions.
        pred_prob: Final calibrated risk probability for the explained record.
        feature_names: Feature column names aligned with ``shap_row``.
        title: Chart suptitle rendered at top-left.
        max_features: Maximum individual features displayed before grouping remainder.
        subtitle: Optional subtitle override beneath the main title.

    Returns:
        PNG-encoded bytes of the single-record SHAP waterfall figure.
    """
    # Flatten single-record vectors and select the top contributors by |SHAP|.
    sv = np.asarray(shap_row, dtype=np.float64).reshape(-1)
    xv = np.asarray(x_row, dtype=np.float64).reshape(-1)
    order = [int(i) for i in np.argsort(np.abs(sv))[::-1][:max_features]]
    shown = [(feature_names[i], float(xv[i]), float(sv[i])) for i in order]
    # Aggregate residual features into a single "Other features" row when non-trivial.
    rest = float(np.sum(sv)) - sum(v for _, _, v in shown)
    if abs(rest) > 1e-4:
        shown.append(("Other features", float("nan"), rest))

    # Build cumulative waterfall steps from top (base) to bottom (final)
    rows = list(reversed(shown))
    cum = base_value
    starts: list[float] = []
    widths: list[float] = []
    # Prepare parallel arrays for row labels and directional risk colors.
    labels: list[str] = []
    colors: list[str] = []
    for name, fval, delta in shown:
        starts.append(cum)
        # Advance running log-odds total with this feature's SHAP delta.
        widths.append(delta)
        cum += delta
        # Format feature value suffix and assign risk-increasing vs protective color.
        val_txt = "" if np.isnan(fval) else f" = {fval:.2f}"
        labels.append(f"{format_feature_label(name)}{val_txt}")
        colors.append(_SHAP_RED if delta >= 0.0 else _SHAP_BLUE)

    # Reverse step arrays so the largest driver renders at the top of the y-axis.
    y_pos = np.arange(len(rows), dtype=np.float64)
    starts_r = list(reversed(starts))
    widths_r = list(reversed(widths))
    # Reverse labels and colors in lockstep with step positions.
    labels_r = list(reversed(labels))
    colors_r = list(reversed(colors))

    # Create figure canvas sized proportionally to the displayed feature count.
    fig_h = max(3.9, 1.55 + 0.42 * max(len(rows), 1))
    fig, ax = plt.subplots(figsize=(7.3, fig_h), dpi=220, facecolor="#ffffff")
    ax.set_facecolor("#ffffff")
    # Mark prior base-rate and final predicted log-odds with vertical guides.
    ax.axvline(base_value, linestyle="--", linewidth=0.9, color="#cbd5e1", zorder=1)
    ax.axvline(cum, linestyle=":", linewidth=1.0, color=_BLUE, zorder=1)

    # Pad horizontal axis limits so signed delta annotations never clip.
    lo_x = min([base_value, cum, *[s + min(0.0, w) for s, w in zip(starts_r, widths_r, strict=True)]])
    hi_x = max([base_value, cum, *[s + max(0.0, w) for s, w in zip(starts_r, widths_r, strict=True)]])
    span = max(hi_x - lo_x, 0.5)
    ax.set_xlim(lo_x - span * 0.14, hi_x + span * 0.22)

    # Draw horizontal waterfall segments and compute label anchor offsets.
    for yi, st, wd, col in zip(y_pos, starts_r, widths_r, colors_r, strict=True):
        ax.barh(yi, wd, left=st, height=0.50, color=col, alpha=0.82, edgecolor="none", zorder=3)
        end_x = st + wd
        offset = span * 0.018 if wd >= 0 else -span * 0.018
        # Annotate signed log-odds contribution just outside each bar endpoint.
        ax.text(
            end_x + offset,
            yi,
            f"{wd:+.3f}",
            # Anchor positive deltas to the right of bar tips and negatives to the left.
            va="center",
            ha="left" if wd >= 0 else "right",
            # Match delta label color to its bar's directional risk tone.
            fontsize=8.0,
            fontweight=_W_MED,
            color=col,
        )

    # Configure y-tick labels, log-odds axis caption, and light x-gridlines.
    ax.set_yticks(y_pos)
    ax.set_yticklabels(labels_r)
    ax.set_xlabel("Log-odds contribution (base rate to predicted risk)", fontsize=8.3, color=_MUTED, labelpad=8)
    ax.xaxis.grid(True, linestyle="-", linewidth=0.5, color=_GRID, zorder=0)
    # Strip top/right/left spines and keep a light bottom baseline.
    for spine in ("top", "right", "left"):
        ax.spines[spine].set_visible(False)
    ax.spines["bottom"].set_color(_BORDER)
    # Style borderless tick labels across y (feature names) and x (log-odds).
    ax.tick_params(axis="y", length=0, pad=10, labelsize=8.3, colors=_TEXT)
    ax.tick_params(axis="x", length=0, pad=6, labelsize=8.0, colors=_MUTED)

    # Render title header, tighten layout, and export PNG bytes.
    fig.suptitle(title, x=0.04, y=0.962, ha="left", va="top", fontsize=11.4, fontweight=_W_MED, color=_INK)
    sub_text = subtitle or f"Example high-risk profile · base log-odds {base_value:.2f} to final {cum:.2f} (calibrated risk {pred_prob:.1%})"
    fig.text(0.04, 0.896, sub_text, ha="left", va="top", fontsize=8.1, color=_MUTED)
    fig.tight_layout(rect=(0.02, 0.02, 0.98, 0.85))
    # Serialize PNG output and close figure handle.
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=220, facecolor="#ffffff")
    plt.close(fig)
    return buf.getvalue()


def render_shap_dependence_png(
    shap_values: NDArray[np.float64],
    x_eval: NDArray[np.float64],
    feature_names: Sequence[str],
    title: str,
    *,
    subtitle: str | None = None,
) -> bytes:
    """Render a SHAP dependence scatter + binned trend curve for the #1 top driver.

    Args:
        shap_values: 2D array of SHAP attributions shaped ``(n_samples, n_features)``.
        x_eval: 2D array of raw feature values aligned with ``shap_values``.
        feature_names: Feature column names aligned with columns of ``shap_values``.
        title: Chart suptitle rendered at top-left.
        subtitle: Optional subtitle override beneath the main title.

    Returns:
        PNG-encoded bytes of the SHAP dependence scatter and trend figure.
    """
    # Cast arrays to float64 and rank features by global mean |SHAP|.
    sv = np.asarray(shap_values, dtype=np.float64)
    xv = np.asarray(x_eval, dtype=np.float64)
    mean_abs = np.mean(np.abs(sv), axis=0)
    # Select the #1 driver for x/y axes and #2 driver for color interaction.
    top_order = [int(i) for i in np.argsort(mean_abs)[::-1]]
    primary_i = top_order[0]
    interact_i = top_order[1] if len(top_order) > 1 else primary_i

    # Deterministically sample up to 600 points and slice primary/interaction columns.
    rng = np.random.default_rng(17)
    sample_n = min(sv.shape[0], 600)
    sel = rng.choice(sv.shape[0], size=sample_n, replace=False) if sv.shape[0] > sample_n else np.arange(sv.shape[0])
    x_p = xv[sel, primary_i]
    # Normalize the interaction feature over [5%, 95%] percentiles for color encoding.
    y_s = sv[sel, primary_i]
    c_int = xv[sel, interact_i]
    lo, hi = float(np.nanpercentile(c_int, 5)), float(np.nanpercentile(c_int, 95))
    c_norm = np.clip((c_int - lo) / max(hi - lo, 1e-9), 0.0, 1.0)

    # Initialize SHAP dependence colormap and clean white figure canvas.
    cmap = LinearSegmentedColormap.from_list("eduoss_shap_dep", [_SHAP_BLUE, _SHAP_MID, _SHAP_RED])
    fig, ax = plt.subplots(figsize=(6.8, 4.3), dpi=220, facecolor="#ffffff")
    ax.set_facecolor("#ffffff")
    # Draw zero-impact horizontal reference and colored scatter cloud.
    ax.axhline(0.0, linestyle="--", linewidth=0.9, color="#cbd5e1", zorder=1)
    ax.scatter(x_p, y_s, c=c_norm, cmap=cmap, vmin=0.0, vmax=1.0, s=16.0, alpha=0.62, edgecolors="none", zorder=3)

    # Smooth quantile-binned trend line to highlight non-linear tipping points
    qs = np.unique(np.nanpercentile(x_p, np.linspace(0, 100, 11)))
    if qs.shape[0] >= 3:
        bx: list[float] = []
        by: list[float] = []
        # Average feature and SHAP values inside each populated quantile bin.
        for a, b in zip(qs[:-1], qs[1:], strict=True):
            m = (x_p >= a) & (x_p <= b)
            # Require at least five samples per bin to avoid noisy tail averages.
            if int(np.sum(m)) >= 5:
                bx.append(float(np.mean(x_p[m])))
                by.append(float(np.mean(y_s[m])))
        # Overlay trend line whenever at least two quantile means exist.
        if len(bx) >= 2:
            ax.plot(bx, by, color=_INK, linewidth=1.5, alpha=0.82, zorder=4, label="Binned mean trend")

    # Configure axis labels and light background gridlines.
    ax.set_xlabel(format_feature_label(feature_names[primary_i]), fontsize=8.5, color=_MUTED, labelpad=8)
    ax.set_ylabel(f"SHAP impact on risk ({format_feature_label(feature_names[primary_i])})", fontsize=8.2, color=_MUTED, labelpad=8)
    ax.grid(True, linestyle="-", linewidth=0.5, color=_GRID, zorder=0)
    # Remove top and right spines for minimalist chart framing.
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    # Style subtle border spines and borderless tick labels.
    ax.spines["left"].set_color(_BORDER)
    ax.spines["bottom"].set_color(_BORDER)
    ax.tick_params(length=0, pad=6, labelsize=8.0, colors=_MUTED)
    # Show binned-trend legend only when the trend curve was plotted.
    if ax.get_legend_handles_labels()[0]:
        ax.legend(
            loc="lower left",
            bbox_to_anchor=(-0.01, 1.01),
            # Display compact borderless legend above the plot frame.
            ncol=2,
            frameon=False,
            fontsize=7.8,
            # Match legend handle width and dark text tone.
            handlelength=1.5,
            labelcolor=_TEXT,
        )

    # Attach interaction-feature colorbar with clean Low/High endpoints.
    sm_bar = plt.cm.ScalarMappable(cmap=cmap, norm=Normalize(vmin=0.0, vmax=1.0))
    sm_bar.set_array([])
    cbar = fig.colorbar(sm_bar, ax=ax, fraction=0.024, pad=0.03, aspect=24)
    cbar.outline.set_visible(False)
    # Label colorbar endpoints and show the interaction feature name.
    cbar.set_ticks([0.0, 1.0])
    cbar.set_ticklabels(["Low", "High"])
    cbar.ax.tick_params(length=0, labelsize=7.5, colors=_MUTED)
    cbar.set_label(format_feature_label(feature_names[interact_i]), fontsize=7.6, color=_MUTED, labelpad=4)

    # Render title header, tighten layout, and export PNG bytes.
    fig.suptitle(title, x=0.05, y=0.968, ha="left", va="top", fontsize=11.4, fontweight=_W_MED, color=_INK)
    sub_text = subtitle or f"Non-linear tipping point for {format_feature_label(feature_names[primary_i])} · colored by {format_feature_label(feature_names[interact_i])}"
    fig.text(0.05, 0.902, sub_text, ha="left", va="top", fontsize=8.1, color=_MUTED)
    fig.tight_layout(rect=(0.02, 0.02, 0.96, 0.80))
    # Serialize PNG bytes and close figure handle.
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=220, facecolor="#ffffff")
    plt.close(fig)
    return buf.getvalue()


def render_precision_recall_gains_png(
    y_true: NDArray[np.int64],
    y_prob: NDArray[np.float64],
    title: str,
    *,
    subtitle: str | None = None,
) -> bytes:
    """Render a two-panel Precision-Recall curve + Cumulative Gains (Advisor Outreach Capacity) chart.

    Args:
        y_true: Binary ground-truth labels (0 or 1).
        y_prob: Predicted positive-class risk probabilities.
        title: Chart suptitle rendered at top-left.
        subtitle: Optional subtitle override beneath the main title.

    Returns:
        PNG-encoded bytes of the two-panel precision-recall and gains figure.
    """
    # Normalize target/probability inputs and compute empirical base rate.
    truth = np.asarray(y_true, dtype=np.int64)
    probs = np.clip(np.asarray(y_prob, dtype=np.float64), 0.0, 1.0)
    prevalence = float(np.mean(truth)) if truth.size else 0.0

    # Compute Precision-Recall curve points and PR-AUC summary metric.
    prec, rec, _ = precision_recall_curve(truth, probs)
    ap = float(average_precision_score(truth, probs)) if np.unique(truth).shape[0] >= 2 else prevalence

    # Sort cohort by descending predicted risk to rank advisor outreach priority.
    order = np.argsort(probs)[::-1]
    sorted_y = truth[order]
    total_pos = max(int(np.sum(sorted_y)), 1)
    # Compute cumulative contacted share and cumulative positive capture percentages.
    pct_contacted = np.arange(1, len(sorted_y) + 1, dtype=np.float64) / max(len(sorted_y), 1) * 100.0
    pct_caught = np.cumsum(sorted_y) / total_pos * 100.0

    # Initialize side-by-side panels with shared minimal grid and spine styling.
    fig, (ax_l, ax_r) = plt.subplots(1, 2, figsize=(9.8, 4.2), dpi=220, facecolor="#ffffff")
    for ax in (ax_l, ax_r):
        ax.set_facecolor("#ffffff")
        # Remove top and right frame borders across both panels.
        for spine in ("top", "right"):
            ax.spines[spine].set_visible(False)
        # Apply muted borders, light gridlines, and borderless ticks.
        ax.spines["left"].set_color(_BORDER)
        ax.spines["bottom"].set_color(_BORDER)
        ax.grid(True, linestyle="-", linewidth=0.5, color=_GRID, zorder=0)
        ax.tick_params(length=0, pad=6, labelsize=8.0, colors=_MUTED)

    # Plot left-panel Precision-Recall curve with shading above base-rate lift.
    ax_l.plot(rec, prec, color=_BLUE, linewidth=1.7, label=f"XGBoost (PR-AUC {ap:.3f})", zorder=3)
    ax_l.fill_between(rec, prec, prevalence, where=prec >= prevalence, color=_BLUE_SOFT, alpha=0.14, zorder=1)
    ax_l.axhline(prevalence, linestyle="--", linewidth=0.95, color="#cbd5e1", label=f"Base rate ({prevalence:.1%})", zorder=2)
    ax_l.set_xlim(0.0, 1.02)
    # Set left-panel axis labels, title, and compact inline legend.
    ax_l.set_ylim(0.0, 1.05)
    ax_l.set_xlabel("Recall (sensitivity)", fontsize=8.3, color=_MUTED, labelpad=7)
    ax_l.set_ylabel("Precision", fontsize=8.3, color=_MUTED, labelpad=7)
    ax_l.set_title("Precision-Recall trade-off", loc="left", fontsize=9.3, fontweight=_W_MED, color=_TEXT, pad=22)
    # Place borderless two-column legend above the Precision-Recall axes.
    ax_l.legend(
        loc="lower left",
        bbox_to_anchor=(-0.01, 1.01),
        ncol=2,
        # Style legend typography cleanly without frame chrome.
        frameon=False,
        fontsize=7.6,
        columnspacing=1.1,
        # Apply uniform legend handle width and text ink.
        handlelength=1.5,
        labelcolor=_TEXT,
    )

    # Plot right-panel cumulative gains curve versus random outreach diagonal.
    ax_r.plot(pct_contacted, pct_caught, color=_EMERALD, linewidth=1.7, label="Model-ranked outreach", zorder=3)
    ax_r.plot([0.0, 100.0], [0.0, 100.0], linestyle="--", linewidth=0.95, color="#cbd5e1", label="Random outreach", zorder=2)
    top15_idx = min(max(int(len(sorted_y) * 0.15) - 1, 0), max(len(sorted_y) - 1, 0))
    # Call out advisor capture rate at the top-15% risk outreach capacity mark.
    if len(sorted_y) > 0:
        caught_15 = float(pct_caught[top15_idx])
        ax_r.scatter([15.0], [caught_15], color=_EMERALD, s=28.0, edgecolor="#ffffff", linewidth=1.1, zorder=4)
        # Position leader-line callout showing top-15% risk capture percentage.
        ax_r.annotate(
            f"Top 15% catches {caught_15:.0f}%",
            xy=(15.0, caught_15),
            xytext=(28.0, max(caught_15 - 14.0, 15.0)),
            # Style concise callout text with a hairline leader line.
            fontsize=8.0,
            fontweight=_W_MED,
            color=_INK,
            arrowprops={"arrowstyle": "-", "color": "#cbd5e1", "lw": 0.9},
        )
    # Set right-panel percentage limits, labels, and section heading.
    ax_r.set_xlim(0.0, 100.0)
    ax_r.set_ylim(0.0, 104.0)
    ax_r.set_xlabel("Cohort contacted (highest risk first, %)", fontsize=8.3, color=_MUTED, labelpad=7)
    ax_r.set_ylabel("True at-risk records caught (%)", fontsize=8.3, color=_MUTED, labelpad=7)
    # Add right-panel heading for cumulative advisor capacity gains.
    ax_r.set_title("Cumulative gains (advisor capacity)", loc="left", fontsize=9.3, fontweight=_W_MED, color=_TEXT, pad=22)
    # Place matching borderless two-column legend above the gains panel.
    ax_r.legend(
        loc="lower left",
        bbox_to_anchor=(-0.01, 1.01),
        ncol=2,
        # Keep right legend style identical to the left panel.
        frameon=False,
        fontsize=7.6,
        columnspacing=1.1,
        # Match legend line length and ink tone across both subplots.
        handlelength=1.5,
        labelcolor=_TEXT,
    )

    # Render title header, tune subplot margins, and export PNG bytes.
    fig.suptitle(title, x=0.04, y=0.968, ha="left", va="top", fontsize=11.4, fontweight=_W_MED, color=_INK)
    sub_text = subtitle or f"Imbalanced-class precision & outreach efficiency · n = {len(truth):,} holdout records"
    fig.text(0.04, 0.902, sub_text, ha="left", va="top", fontsize=8.1, color=_MUTED)
    fig.subplots_adjust(left=0.08, right=0.97, top=0.73, bottom=0.15, wspace=0.24)
    # Write PNG bytes to memory and release figure handle.
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=220, facecolor="#ffffff")
    plt.close(fig)
    return buf.getvalue()


def render_threshold_tradeoff_png(
    y_true: NDArray[np.int64],
    y_prob: NDArray[np.float64],
    title: str,
    *,
    active_threshold: float = 0.30,
    subtitle: str | None = None,
) -> bytes:
    """Render an actionable operating-threshold curve balancing Recall, Precision, and Outreach Volume.

    Args:
        y_true: Binary ground-truth labels (0 or 1).
        y_prob: Calibrated positive-class risk probabilities.
        title: Chart suptitle rendered at top-left.
        active_threshold: Production risk threshold highlighted on the curve.
        subtitle: Optional subtitle override beneath the main title.

    Returns:
        PNG-encoded bytes of the operating-threshold trade-off figure.
    """
    # Normalize target/probability vectors and prepare a 41-point threshold sweep.
    truth = np.asarray(y_true, dtype=np.int64)
    probs = np.clip(np.asarray(y_prob, dtype=np.float64), 0.0, 1.0)
    thresholds = np.linspace(0.05, 0.85, 41)
    # Initialize sweep series lists for recall, precision, and flagged share.
    recalls: list[float] = []
    precisions: list[float] = []
    flagged_pcts: list[float] = []
    # Guard positive and total denominators against zero-division on empty slices.
    pos_total = max(int(np.sum(truth == 1)), 1)
    n_total = max(int(truth.size), 1)

    # Evaluate recall, precision, and flagged cohort volume across candidate cutoffs.
    for t in thresholds:
        pred = (probs >= t).astype(np.int64)
        tp = int(np.sum((truth == 1) & (pred == 1)))
        flagged = int(np.sum(pred == 1))
        # Append percentage metrics for this candidate operating point.
        recalls.append(tp / pos_total * 100.0)
        precisions.append((tp / flagged * 100.0) if flagged > 0 else 100.0)
        flagged_pcts.append(flagged / n_total * 100.0)

    # Evaluate exact operating metrics at the active production cutoff.
    act_pred = (probs >= active_threshold).astype(np.int64)
    act_tp = int(np.sum((truth == 1) & (act_pred == 1)))
    act_flag = int(np.sum(act_pred == 1))
    # Convert active operating counts into percentages for markers and callout badge.
    act_rec = act_tp / pos_total * 100.0
    act_prec = (act_tp / act_flag * 100.0) if act_flag > 0 else 0.0
    act_vol = act_flag / n_total * 100.0

    # Render recall, precision, and flagged-volume curves on clean white canvas.
    fig, ax = plt.subplots(figsize=(7.2, 4.3), dpi=220, facecolor="#ffffff")
    ax.set_facecolor("#ffffff")
    ax.plot(thresholds, recalls, color=_BLUE, linewidth=1.7, label="At-risk recall caught (%)", zorder=3)
    ax.plot(thresholds, precisions, color=_EMERALD, linewidth=1.7, label="Alert precision (%)", zorder=3)
    # Add outreach volume dashed curve and highlight the active cutoff vertically.
    ax.plot(thresholds, flagged_pcts, color=_SLATE_SOFT, linewidth=1.45, linestyle="--", label="Cohort flagged for outreach (%)", zorder=3)
    ax.axvline(active_threshold, color=_ROSE, linewidth=1.05, linestyle=":", zorder=2)
    ax.scatter([active_threshold], [act_rec], color=_BLUE, s=28.0, edgecolor="#ffffff", linewidth=1.1, zorder=4)
    ax.scatter([active_threshold], [act_vol], color=_SLATE, s=24.0, edgecolor="#ffffff", linewidth=1.0, zorder=4)

    # Render bottom-right pill summarizing volume, recall, and precision at active cutoff.
    ax.text(
        0.98,
        0.08,
        f"Active cutoff ({active_threshold:.2f}): flags {act_vol:.1f}% · catches {act_rec:.1f}% · precision {act_prec:.1f}%",
        # Position pill in axes-relative coordinates at the lower right.
        transform=ax.transAxes,
        ha="right",
        va="bottom",
        fontsize=7.9,
        # Style pill text with muted border and neutral surface fill.
        color=_TEXT,
        bbox={"boxstyle": "round,pad=0.4", "facecolor": _SURFACE, "edgecolor": _BORDER, "linewidth": 0.7},
    )
    # Set axis bounds, captions, and soft background gridlines.
    ax.set_xlim(0.05, 0.85)
    ax.set_ylim(-2.0, 106.0)
    ax.set_xlabel("Decision threshold (calibrated risk probability)", fontsize=8.3, color=_MUTED, labelpad=7)
    ax.set_ylabel("Percentage (%)", fontsize=8.3, color=_MUTED, labelpad=7)
    # Strip top/right spines and apply borderless muted ticks.
    ax.grid(True, linestyle="-", linewidth=0.5, color=_GRID, zorder=0)
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    ax.spines["left"].set_color(_BORDER)
    # Finish bottom spine color and borderless muted tick styling.
    ax.spines["bottom"].set_color(_BORDER)
    ax.tick_params(length=0, pad=6, labelsize=8.0, colors=_MUTED)
    # Position three-column inline legend above the threshold trade-off plot.
    ax.legend(
        loc="lower left",
        bbox_to_anchor=(-0.01, 1.02),
        # Lay out three legend series horizontally without frame chrome.
        ncol=3,
        frameon=False,
        fontsize=7.8,
        columnspacing=1.2,
        # Set consistent legend line sample width and ink color.
        handlelength=1.6,
        labelcolor=_TEXT,
    )

    # Render title header, tune margins, and export PNG bytes.
    fig.suptitle(title, x=0.05, y=0.968, ha="left", va="top", fontsize=11.4, fontweight=_W_MED, color=_INK)
    sub_text = subtitle or "Decision support for setting advising alert capacity vs. detection coverage"
    fig.text(0.05, 0.904, sub_text, ha="left", va="top", fontsize=8.1, color=_MUTED)
    fig.subplots_adjust(left=0.11, right=0.96, top=0.77, bottom=0.15)
    # Serialize PNG to bytes buffer and close matplotlib figure.
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=220, facecolor="#ffffff")
    plt.close(fig)
    return buf.getvalue()


def _plot_diverging_lollipop_panel(
    ax: Axes,
    y_pos: NDArray[np.float64],
    values: Sequence[float],
    *,
    mean_val: float,
    dot_color: str,
    xlabel: str,
    panel_title: str,
    data_cap: float | None = None,
) -> None:
    """Plot a diverging lollipop panel with guaranteed outer-side non-overlapping value labels.

    Args:
        ax: Target matplotlib ``Axes`` for the lollipop panel.
        y_pos: Vertical coordinates aligned with subgroup rows.
        values: Subgroup metric percentages to plot around ``mean_val``.
        mean_val: Unweighted group mean drawn as the vertical reference line.
        dot_color: Hex color applied to the subgroup dot markers.
        xlabel: Horizontal axis label rendered below ticks.
        panel_title: Left-aligned panel heading above the plot.
        data_cap: Optional upper x-axis cap (e.g., ``100.0`` for recall).
    """
    # Compute panel upper range from observed values or explicit data ceiling.
    vals = [float(v) for v in values]
    hi_data = max([*vals, mean_val, 10.0])
    upper = data_cap if data_cap is not None else min(100.0, hi_data * 1.15)
    # Derive horizontal span and outer label padding offset.
    span = max(upper, 10.0)
    pad = span * 0.038

    # Draw vertical unweighted mean reference and per-subgroup diverging stems.
    ax.axvline(mean_val, linestyle="--", linewidth=0.95, color="#cbd5e1", zorder=1)
    for yi, val in zip(y_pos, vals, strict=True):
        ax.plot([mean_val, val], [yi, yi], color="#cbd5e1", linewidth=1.2, zorder=2)
        ax.scatter([val], [yi], color=dot_color, s=36.0, edgecolor="#ffffff", linewidth=1.0, zorder=3)
        # Determine outward side away from the mean line to prevent label overlap.
        outside_left = val < mean_val
        # Place percentage value label outside the subgroup lollipop dot.
        ax.text(
            val - pad if outside_left else val + pad,
            yi,
            f"{val:.1f}%",
            # Mirror horizontal alignment so labels never cross the lollipop stem.
            va="center",
            ha="right" if outside_left else "left",
            fontsize=8.0,
            color=_TEXT,
            # Mask gridlines gently behind each label with a white translucent pill.
            bbox={"boxstyle": "round,pad=0.10", "facecolor": "#ffffff", "edgecolor": "none", "alpha": 0.85},
            zorder=4,
        )

    # Reserve symmetric outer label margins while restricting visible ticks to [0, upper]
    ax.set_xlim(-span * 0.19, upper + span * 0.24)
    tick_step = 20.0 if upper >= 60.0 else (10.0 if upper >= 25.0 else 5.0)
    ticks = np.arange(0.0, upper + 1e-6, tick_step)
    # Apply readable tick spacing, axis label, and panel title.
    ax.set_xticks(ticks)
    ax.set_xlabel(xlabel, fontsize=8.2, color=_MUTED, labelpad=7)
    ax.set_title(panel_title, loc="left", fontsize=9.1, fontweight=_W_MED, color=_TEXT, pad=8)


def render_fairlearn_subgroup_png(
    subgroup_metrics: dict[str, dict[str, float]],
    title: str,
    *,
    fairness_threshold: float = FAIRNESS_PARITY_ALERT_THRESHOLD,
    subtitle: str | None = None,
) -> bytes:
    """Render a minimal Cleveland dot chart comparing Fairlearn subgroup flag rate & recall.

    Args:
        subgroup_metrics: Mapping from subgroup name to Fairlearn metric dicts
            (``selection_rate``, ``true_positive_rate``, and ``count``).
        title: Chart suptitle rendered at top-left.
        fairness_threshold: Parity gap threshold (fraction) that triggers rose coloring.
        subtitle: Optional subtitle override beneath the main title.

    Returns:
        PNG-encoded bytes of the two-panel Fairlearn subgroup audit figure.
    """
    # Extract sorted subgroup labels, row coordinates, and selection percentages.
    groups = sorted(subgroup_metrics.keys())
    y_pos = np.arange(len(groups), dtype=np.float64)
    sel_rates = [float(subgroup_metrics[g].get("selection_rate", 0.0)) * 100.0 for g in groups]
    # Extract subgroup recall percentages and integer cohort support counts.
    tpr_rates = [float(subgroup_metrics[g].get("true_positive_rate", 0.0)) * 100.0 for g in groups]
    counts = [int(round(float(subgroup_metrics[g].get("count", 0.0)))) for g in groups]

    # Compute unweighted group means and max-minus-min percentage-point gaps.
    mean_sel = float(np.mean(sel_rates)) if sel_rates else 0.0
    mean_tpr = float(np.mean(tpr_rates)) if tpr_rates else 0.0
    sel_gap = (max(sel_rates) - min(sel_rates)) if len(sel_rates) >= 2 else 0.0
    tpr_gap = (max(tpr_rates) - min(tpr_rates)) if len(tpr_rates) >= 2 else 0.0

    # Create paired subplots with shared subgroup y-axis and clean horizontal chrome.
    fig_h = max(3.6, 1.55 + 0.48 * max(len(groups), 1))
    fig, (ax_l, ax_r) = plt.subplots(1, 2, figsize=(9.8, fig_h), dpi=220, sharey=True, facecolor="#ffffff")
    for ax in (ax_l, ax_r):
        ax.set_facecolor("#ffffff")
        # Remove unused spines and retain a crisp bottom baseline.
        for spine in ("top", "right", "left"):
            ax.spines[spine].set_visible(False)
        ax.spines["bottom"].set_color(_BORDER)
        # Apply soft vertical gridlines and borderless muted tick labels.
        ax.xaxis.grid(True, linestyle="-", linewidth=0.5, color=_GRID, zorder=0)
        ax.tick_params(length=0, pad=7, labelsize=8.1, colors=_MUTED)

    # Switch dot accents to alert rose whenever a panel exceeds the parity threshold.
    sel_col = _ROSE if (sel_gap / 100.0) > fairness_threshold else _BLUE
    tpr_col = _ROSE if (tpr_gap / 100.0) > fairness_threshold else _EMERALD

    # Draw left demographic-parity lollipop panel (selection rate across groups).
    _plot_diverging_lollipop_panel(
        ax_l,
        y_pos,
        sel_rates,
        # Pass unweighted selection-rate mean, color, and panel title.
        mean_val=mean_sel,
        dot_color=sel_col,
        xlabel="Flagged / selection rate (%)",
        panel_title=f"Demographic parity (gap {sel_gap:.1f} pp)",
    )
    # Draw right equal-opportunity lollipop panel (recall across groups capped at 100%).
    _plot_diverging_lollipop_panel(
        ax_r,
        y_pos,
        tpr_rates,
        # Pass unweighted recall mean, color, and x-axis label.
        mean_val=mean_tpr,
        dot_color=tpr_col,
        xlabel="True positive recall (%)",
        # Display equal-opportunity percentage-point gap with explicit 100% cap.
        panel_title=f"Equal opportunity (gap {tpr_gap:.1f} pp)",
        data_cap=100.0,
    )

    # Populate shared subgroup row labels with formatted sample sizes.
    ax_l.set_yticks(y_pos)
    ax_l.set_yticklabels([f"{g}  (n={c:,})" for g, c in zip(groups, counts, strict=True)], color=_TEXT, fontsize=8.3)

    # Render title header, subtitle note on alert cutoff, and export PNG bytes.
    fig.suptitle(title, x=0.04, y=0.962, ha="left", va="top", fontsize=11.4, fontweight=_W_MED, color=_INK)
    sub_text = subtitle or f"Microsoft Fairlearn subgroup audit · dashed line = unweighted group mean · alert > {fairness_threshold * 100:.0f} pp"
    fig.text(0.04, 0.892, sub_text, ha="left", va="top", fontsize=8.1, color=_MUTED)
    fig.subplots_adjust(left=0.20, right=0.96, top=0.75, bottom=0.17, wspace=0.18)
    # Serialize PNG output to buffer and release matplotlib figure.
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=220, facecolor="#ffffff")
    plt.close(fig)
    return buf.getvalue()


def generate_explainability_bundle(
    *,
    prefix: str,
    title_prefix: str,
    out_dir: Path,
    y_true: NDArray[np.int64],
    y_prob: NDArray[np.float64],
    x_eval: NDArray[np.float64],
    shap_values: NDArray[np.float64],
    base_value: float,
    feature_names: Sequence[str],
    threshold: float,
    roc_auc: float,
    brier_score: float,
    ece: float,
    labels: tuple[str, str] = ("Retained", "At Risk"),
    subgroup_metrics: dict[str, dict[str, float]] | None = None,
    subgroup_title: str = "Subgroup Equity Audit",
    mlflow_active: bool = False,
) -> dict[str, Path]:
    """Generate and optionally log the complete modular EduOSS explainability & decision visual suite.

    Args:
        prefix: Filename prefix applied to every generated PNG artifact.
        title_prefix: Human-readable model title prefix for every chart suptitle.
        out_dir: Output directory where PNG artifacts are written.
        y_true: Binary holdout ground-truth labels (0 or 1).
        y_prob: Calibrated positive-class risk probabilities.
        x_eval: Holdout feature matrix aligned with ``shap_values``.
        shap_values: 2D TreeSHAP attribution matrix shaped ``(n_samples, n_features)``.
        base_value: Expected model log-odds base value for waterfall explanations.
        feature_names: Ordered feature column names aligned with ``shap_values``.
        threshold: Active probability cutoff used for binary predictions.
        roc_auc: Holdout ROC-AUC summary metric.
        brier_score: Holdout Brier calibration score.
        ece: Holdout Expected Calibration Error.
        labels: Display names for ``(negative_class, positive_class)``.
        subgroup_metrics: Optional Fairlearn per-group metrics for subgroup chart.
        subgroup_title: Title suffix used when rendering ``subgroup_metrics``.
        mlflow_active: Whether to also log generated PNGs to the active MLflow run.

    Returns:
        Mapping of generated PNG filenames to their written filesystem ``Path`` objects.
    """
    # Ensure output directory exists and compute top global SHAP magnitudes.
    out_dir.mkdir(parents=True, exist_ok=True)
    sv = np.asarray(shap_values, dtype=np.float64)
    xv = np.asarray(x_eval, dtype=np.float64)
    mean_abs = np.mean(np.abs(sv), axis=0)
    # Build top-8 mean |SHAP| dictionary for the horizontal driver bar chart.
    top_shap = {
        feature_names[int(i)]: round(float(mean_abs[int(i)]), 6)
        for i in np.argsort(mean_abs)[::-1][:8]
    }
    # Derive binary predictions at the active cutoff and select highest-risk record.
    preds = (np.asarray(y_prob, dtype=np.float64) >= threshold).astype(np.int64)
    shap_n = min(len(y_prob), sv.shape[0], xv.shape[0])
    top_risk_i = int(np.argmax(y_prob[:shap_n])) if shap_n > 0 else 0

    # Render core diagnostic, calibration, gains, threshold, and SHAP visuals.
    artifacts: dict[str, bytes] = {
        # Render confusion matrix at the active operating cutoff.
        f"{prefix}_confusion_matrix.png": render_confusion_matrix_png(
            y_true,
            preds,
            f"{title_prefix} — Confusion Matrix",
            # Supply class axis labels and holdout ROC-AUC for the metric strip.
            labels=labels,
            roc_auc=roc_auc,
        ),
        # Render reliability diagram and predicted-risk score histogram.
        f"{prefix}_calibration_curve.png": render_calibration_curve_png(
            y_true,
            y_prob,
            f"{title_prefix} — Calibration & Score Distribution",
            # Supply precomputed calibration summary metrics and decision cutoff.
            brier_score=brier_score,
            ece=ece,
            threshold=threshold,
        ),
        # Render precision-recall and advisor outreach cumulative gains panels.
        f"{prefix}_precision_recall_gains.png": render_precision_recall_gains_png(
            y_true,
            y_prob,
            f"{title_prefix} — Precision-Recall & Outreach Gains",
        ),
        # Render threshold sweep balancing recall, precision, and alert volume.
        f"{prefix}_threshold_tradeoff.png": render_threshold_tradeoff_png(
            y_true,
            y_prob,
            f"{title_prefix} — Operating Threshold & Capacity Trade-Off",
            # Highlight the active operating cutoff along the trade-off curves.
            active_threshold=threshold,
        ),
        # Render global top-8 mean |SHAP| feature importance bars.
        f"{prefix}_shap_drivers.png": render_shap_drivers_png(
            top_shap,
            f"{title_prefix} — Top SHAP Drivers",
        ),
        # Render directional SHAP beeswarm across sampled holdout records.
        f"{prefix}_shap_beeswarm.png": render_shap_beeswarm_png(
            sv,
            xv,
            # Pass aligned feature names and directional beeswarm chart title.
            feature_names,
            f"{title_prefix} — Directional SHAP Beeswarm",
        ),
        # Render non-linear SHAP dependence scatter for the primary driver.
        f"{prefix}_shap_dependence.png": render_shap_dependence_png(
            sv,
            xv,
            # Pass aligned feature names and dependence chart title.
            feature_names,
            f"{title_prefix} — Top Driver Dependence",
        ),
        # Render individual SHAP waterfall for the highest-risk holdout record.
        f"{prefix}_shap_waterfall.png": render_shap_waterfall_png(
            sv[top_risk_i],
            xv[top_risk_i],
            base_value,
            # Pass calibrated probability and feature names for waterfall labeling.
            float(y_prob[top_risk_i]),
            feature_names,
            f"{title_prefix} — Individual Record Explanation",
        ),
    }
    # Conditionally append Fairlearn subgroup parity plot when metrics are supplied.
    if subgroup_metrics:
        artifacts[f"{prefix}_fairlearn_subgroups.png"] = render_fairlearn_subgroup_png(
            subgroup_metrics,
            f"{title_prefix} — {subgroup_title}",
        )

    # Persist every PNG artifact to disk and optionally mirror to MLflow plots/.
    written: dict[str, Path] = {}
    for fname, payload in artifacts.items():
        path = out_dir / fname
        path.write_bytes(payload)
        # Record written path and log to MLflow when a tracking run is active.
        written[fname] = path
        if mlflow_active:
            mlflow.log_artifact(str(path), artifact_path="plots")
    return written


def register_model_alias_if_fair(
    tracking_uri: str,
    model_name: str,
    model_version: str,
    *,
    fairness_alert: bool,
) -> str:
    """Assign `@champion` in MLflow Registry when Fairlearn parity passes, else `@challenger`.

    Args:
        tracking_uri: Reachable MLflow tracking server URI.
        model_name: Registered model name in MLflow Model Registry.
        model_version: Model version identifier to bind the alias to.
        fairness_alert: ``True`` if Fairlearn subgroup disparity breached the threshold.

    Returns:
        Assigned registry alias string (``"champion"`` or ``"challenger"``).
    """
    # Downgrade to challenger alias when fairness parity checks raise an alert.
    alias = "challenger" if fairness_alert else "champion"
    client = MlflowClient(tracking_uri=tracking_uri)
    client.set_registered_model_alias(model_name, alias, str(model_version))
    return alias
