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
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from eduoss.core.clients import connect_duckdb
import mlflow
import mlflow.xgboost as mlflow_xgboost
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import sklearn
import xgboost as xgb
from imblearn.under_sampling import TomekLinks
from mlflow import MlflowClient
from mlflow.data.pandas_dataset import from_pandas as mlflow_from_pandas
from mlflow.models import infer_signature
from numpy.typing import NDArray
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.model_selection import train_test_split

with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message=".*IProgress not found.*")
    import shap

_ML_PARENT = Path(__file__).resolve().parents[1]
if str(_ML_PARENT) not in sys.path:
    sys.path.insert(0, str(_ML_PARENT))

from ml.higher_ed_assessment import fit_binary_logit, prune_collinear_features_vif
from ml.ml_common import (
    DEFAULT_EXPORT_DIR,
    FAIRNESS_PARITY_ALERT_THRESHOLD,
    REPO_ROOT,
    MlflowExperimentSpec,
    assert_no_direct_pii,
    audit_fairlearn_groups,
    compute_expected_calibration_error,
    ensure_mlflow_experiment,
    evaluate_feature_and_score_psi,
    generate_explainability_bundle,
    probe_mlflow_tracking_uri,
    register_model_alias_if_fair,
    render_confusion_matrix_by_stage_png,
    render_lifecycle_progression_png,
    resolve_classification_tags,
    resolve_domain_owner,
    tune_and_fit_calibrated_xgb,
    upload_bytes_to_minio,
)

_INGESTION_DIR = str(REPO_ROOT / "02-elt-and-orchestration" / "ingestion")
if _INGESTION_DIR not in sys.path:
    sys.path.insert(0, _INGESTION_DIR)
from pandera_contracts import build_daily_retention_scores_schema

DEFAULT_RETENTION_PARQUET = DEFAULT_EXPORT_DIR / "student_retention_lifecycle.parquet"
_REPO_SQL_RECIPE = REPO_ROOT / "workspace" / "sql" / "02_student_retention_lifecycle_to_parquet.sql"
_VSC_SQL_RECIPE = Path("/home/eduoss/workspace/projects/sql/02_student_retention_lifecycle_to_parquet.sql")
SQL_RECIPE_PATH = _REPO_SQL_RECIPE if _REPO_SQL_RECIPE.is_file() else _VSC_SQL_RECIPE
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

# Context-dependent life-cycle feature stages (retire pre-college & geospatial background after `adm`
# and retire midterm proxies once official `eot` institutional performance posts).
ADM_GEO_OPTIONAL_FEATURES: tuple[str, ...] = (
    "miles_to_campus",
    "is_rural",
    "is_broadband_desert",
    "median_household_income",
    "pct_poverty",
)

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
    r"""Full multi-milestone life-cycle retention report logged to MLflow & MinIO."""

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
    r"""Resolve the governed Analyst Silver/Snapshots DuckDB path."""
    if explicit_path is not None:
        return explicit_path.resolve()
    raw = os.getenv("ANALYST_DUCKDB_PATH", "").strip()
    if raw:
        cand = Path(raw)
        return cand if cand.is_absolute() else (REPO_ROOT / cand).resolve()
    return REPO_ROOT / "data" / "analyst" / "university_lakehouse_analyst.duckdb"


def _extract_select_from_copy_sql(sql_text: str) -> str:
    r"""Extract the inner SELECT query from the canonical Tabularis `COPY (...) TO` SQL file."""
    cleaned_lines = [ln for ln in sql_text.splitlines() if not ln.lstrip().startswith("--")]
    body = "\n".join(cleaned_lines).strip()
    upper = body.upper()
    start_idx = upper.find("COPY (")
    end_idx = upper.rfind(") TO ")
    if start_idx == -1 or end_idx == -1 or end_idx <= start_idx:
        raise ValueError("Expected `COPY ( ... ) TO ...` wrapper in retention SQL recipe.")
    return body[start_idx + len("COPY (") : end_idx].strip()


def load_retention_feature_table(
    *,
    parquet_path: Path | None = None,
    analyst_duckdb_path: Path | None = None,
) -> tuple[pa.Table, str]:
    """Load pseudonymized student-level retention features from Tabularis Parquet or Analyst DuckDB."""
    if parquet_path is not None and parquet_path.is_file():
        tbl = pq.read_table(parquet_path)
        assert_no_direct_pii(tbl.column_names)
        return tbl, f"parquet:{parquet_path}"

    db_path = resolve_analyst_duckdb_path(analyst_duckdb_path)
    if not db_path.is_file():
        raise FileNotFoundError(
            f"Neither retention Parquet ({parquet_path}) nor Analyst DuckDB ({db_path}) was found."
        )
    select_sql = _extract_select_from_copy_sql(SQL_RECIPE_PATH.read_text(encoding="utf-8"))
    con = connect_duckdb(db_path, read_only=True)
    try:
        tbl = con.sql(select_sql).to_arrow_table()
    finally:
        con.close()
    assert tbl is not None
    assert_no_direct_pii(tbl.column_names)
    return tbl, f"duckdb:{db_path}"


def resolve_stage_for_days_into_term(days_into_term: int) -> str:
    """Map calendar-censored `days_into_term` to its point-in-time retention lifecycle stage."""
    if days_into_term <= 0:
        return "adm"
    if days_into_term <= 21:
        return "cen"
    if days_into_term <= 75:
        return "mid"
    return "eot"


def resolve_stage_features(stage: str, available_columns: Sequence[str]) -> list[str]:
    """Return active non-protected features for `stage`, adding ACS/RUCA context strictly in `adm`."""
    base = list(MILESTONE_FEATURES[stage])
    if stage == "adm":
        avail = set(available_columns)
        for geo_col in ADM_GEO_OPTIONAL_FEATURES:
            if geo_col in avail and geo_col not in base:
                base.append(geo_col)
    return base


def _prepare_dataframe(table: pa.Table) -> pd.DataFrame:
    """Convert Arrow table to a clean modeling DataFrame with encoded non-protected indicators."""
    assert_no_direct_pii(table.column_names)
    df = table.to_pandas()
    df["is_transfer"] = (df["cohort_admit_type_code"].astype(str) == "TRNS").astype(np.float64)
    df["is_full_time"] = (df["enrollment_load_code"].astype(str) == "FT").astype(np.float64)
    df["is_out_of_state"] = (df["residency_code"].astype(str) != "IN").astype(np.float64)
    if "online_course_share" in df.columns:
        online_share_arr = np.nan_to_num(
            np.asarray(pd.to_numeric(df["online_course_share"], errors="coerce"), dtype=np.float64),
            nan=0.0,
        )
        df["is_online_campus"] = (online_share_arr >= 0.999).astype(np.float64)
    else:
        df["is_online_campus"] = np.zeros(len(df), dtype=np.float64)
    n_courses_arr = np.maximum(np.asarray(pd.to_numeric(df["n_courses"], errors="coerce"), dtype=np.float64), 1.0)
    mid_dfw_arr = np.nan_to_num(np.asarray(pd.to_numeric(df["midterm_dfw_n"], errors="coerce"), dtype=np.float64), nan=0.0)
    eot_dfw_arr = np.nan_to_num(np.asarray(pd.to_numeric(df["eot_dfw_n"], errors="coerce"), dtype=np.float64), nan=0.0)
    df["midterm_dfw_rate"] = np.clip(mid_dfw_arr / n_courses_arr, 0.0, 1.0)
    df["eot_dfw_rate"] = np.clip(eot_dfw_arr / n_courses_arr, 0.0, 1.0)
    all_feat_cols = set().union(*MILESTONE_FEATURES.values()) | {c for c in ADM_GEO_OPTIONAL_FEATURES if c in df.columns}
    for col in all_feat_cols:
        assert col not in PROTECTED_ATTRIBUTES, f"Protected attribute leaked into feature set: {col}"
        col_vals = np.asarray(pd.to_numeric(df[col], errors="coerce"), dtype=np.float64)
        df[col] = np.nan_to_num(col_vals, nan=0.0)
    y_vals = np.asarray(pd.to_numeric(df["attrited_y2"], errors="coerce"), dtype=np.float64)
    df["attrited_y2"] = np.nan_to_num(y_vals, nan=0.0).astype(np.int64)
    return df


def _split_temporal_train_cal_test(
    df: pd.DataFrame,
) -> tuple[NDArray[np.int64], NDArray[np.int64], NDArray[np.int64]]:
    """Split student cohorts temporally so future cohorts never leak into historical training."""
    year_arr = np.asarray(df["cohort_year"], dtype=np.int64)
    years = np.sort(np.unique(year_arr))
    idx_all = np.arange(len(df), dtype=np.int64)
    y_all = df["attrited_y2"].to_numpy(dtype=np.int64)

    if len(years) >= 3:
        cutoff = years[max(1, int(len(years) * 0.70))]
        tr = idx_all[year_arr < cutoff]
        ho = idx_all[year_arr >= cutoff]
    else:
        strat = y_all if int(np.min(np.bincount(y_all))) >= 2 else None
        tr_s, ho_s = train_test_split(idx_all, test_size=0.30, random_state=42, stratify=strat)
        tr = np.asarray(tr_s, dtype=np.int64)
        ho = np.asarray(ho_s, dtype=np.int64)

    if ho.shape[0] >= 12 and np.unique(y_all[ho]).shape[0] >= 2:
        ho_y = y_all[ho]
        ho_strat = ho_y if int(np.min(np.bincount(ho_y))) >= 2 else None
        cal_rel, test_rel = train_test_split(
            np.arange(ho.shape[0], dtype=np.int64),
            test_size=0.60,
            random_state=42,
            stratify=ho_strat,
        )
        idx_cal = ho[np.asarray(cal_rel, dtype=np.int64)]
        idx_test = ho[np.asarray(test_rel, dtype=np.int64)]
        if np.unique(y_all[idx_cal]).shape[0] >= 2 and np.unique(y_all[idx_test]).shape[0] >= 2:
            return tr, idx_cal, idx_test
    return tr, ho, ho


def _fit_statsmodels_logit_baseline(
    x_train: pd.DataFrame,
    y_train: NDArray[np.int64],
    x_test: pd.DataFrame,
    y_test: NDArray[np.int64],
) -> tuple[float, dict[str, float]]:
    """Fit a VIF-screened `statsmodels` Logit baseline (with L2 GLM fallback under separation)."""
    vif_res = prune_collinear_features_vif(x_train, list(x_train.columns), vif_threshold=10.0)
    keep_cols = list(vif_res.kept_features)
    if not keep_cols:
        return 0.5, {}
    try:
        logit_fit = fit_binary_logit(y_train, pd.DataFrame(x_train[keep_cols]))
        probs = logit_fit.predict_proba(pd.DataFrame(x_test[keep_cols]))
        auc = (
            round(float(np.asarray(roc_auc_score(y_test, probs)).item()), 4)
            if np.unique(y_test).shape[0] > 1
            else 0.5
        )
        odds = {
            str(k): round(float(np.exp(np.clip(float(v), -10.0, 10.0))), 4)
            for k, v in logit_fit.params.items()
            if str(k) != "const"
        }
        top_odds = dict(sorted(odds.items(), key=lambda kv: abs(kv[1] - 1.0), reverse=True)[:6])
        return auc, top_odds
    except (ValueError, np.linalg.LinAlgError):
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
    """Execute end-to-end 4-milestone life-cycle retention XGBoost + Fairlearn + MLflow pipeline."""
    out_dir = export_dir or DEFAULT_EXPORT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    run_id = f"xgb_ret_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"

    raw_table, source_kind = load_retention_feature_table(
        parquet_path=parquet_path,
        analyst_duckdb_path=analyst_duckdb_path,
    )
    df = _prepare_dataframe(raw_table)
    idx_train, idx_cal, idx_test = _split_temporal_train_cal_test(df)
    y_all = df["attrited_y2"].to_numpy(dtype=np.int64)
    y_train, y_cal, y_test = y_all[idx_train], y_all[idx_cal], y_all[idx_test]

    from eduoss.core.urls import resolve_internal_service_url

    tracking_uri_raw = mlflow_tracking_uri or resolve_internal_service_url("mlflow")
    resolved_mlflow_uri = probe_mlflow_tracking_uri(tracking_uri_raw)
    mlflow_logged = False

    eot_cols = list(MILESTONE_FEATURES["eot"])
    logit_auc, logit_odds = _fit_statsmodels_logit_baseline(
        df.iloc[idx_train][eot_cols],
        y_train,
        df.iloc[idx_test][eot_cols],
        y_test,
    )

    milestone_evals: dict[str, MilestoneEvaluation] = {}
    scored_eot_probs: NDArray[np.float64] | None = None
    scored_eot_shap: list[str] | None = None
    eot_booster: xgb.Booster | None = None

    mlflow_active = resolved_mlflow_uri is not None
    retention_owner = resolve_domain_owner("mart_ipeds_retention", env_var="EDUOSS_ML_DOMAIN_OWNER")
    retention_sens, retention_ferpa = resolve_classification_tags("mart_ipeds_retention")
    if resolved_mlflow_uri is not None:
        ensure_mlflow_experiment(
            MlflowExperimentSpec(
                name="eduoss-student-retention-lifecycle",
                description="Longitudinal 4-milestone (ADM/CEN/MID/EOT) student attrition & retention model with Statsmodels Logit baseline, Fairlearn audit & PSI drift checks.",
                sensitivity_level=retention_sens,
                ferpa_tier=retention_ferpa,
                ml_family="tabular_xgboost",
                domain_owner=retention_owner,
            ),
            tracking_uri=resolved_mlflow_uri,
        )
        logging.getLogger("mlflow.utils.environment").setLevel(logging.ERROR)

    parent_ctx = mlflow.start_run(run_name=run_id) if mlflow_active else nullcontext()
    with parent_ctx:
        if mlflow_active:
            mlflow.log_params(
                {
                    "source_kind": source_kind,
                    "row_count": len(df),
                    "train_rows": int(idx_train.shape[0]),
                    "test_rows": int(idx_test.shape[0]),
                    "use_tomek_links": use_tomek_links,
                    "protected_attributes_excluded": ",".join(sorted(PROTECTED_ATTRIBUTES)),
                }
            )
            mlflow.log_metric("logit_baseline_auc", logit_auc)
            mlflow.set_tag("sensitivity_level", retention_sens)
            mlflow.set_tag("ferpa_tier", retention_ferpa)
            mlflow.set_tag("fairness_framework", "fairlearn.metrics.MetricFrame")
            try:
                ds_source = source_kind.split(":", 1)[1] if ":" in source_kind else source_kind
                ds = mlflow_from_pandas(
                    pd.DataFrame(df[list(MILESTONE_FEATURES["eot"]) + ["attrited_y2"]].head(500)),
                    source=ds_source,
                    name="student_retention_lifecycle",
                    targets="attrited_y2",
                )
                mlflow.log_input(ds, context="training")
            except (ValueError, TypeError, RuntimeError):
                pass

        stage_cm_rows: list[dict[str, int | str]] = []
        for stage in MILESTONE_FEATURES:
            feat_list = resolve_stage_features(stage, list(df.columns))
            x_tr = df.iloc[idx_train][feat_list].to_numpy(dtype=np.float64)
            y_tr_fit = y_train
            if use_tomek_links and x_tr.shape[0] >= 40 and np.unique(y_train).shape[0] == 2:
                resampled = TomekLinks(sampling_strategy="majority").fit_resample(x_tr, y_train)
                x_tr = np.asarray(resampled[0], dtype=np.float64)
                y_tr_fit = np.asarray(resampled[1], dtype=np.int64)
            x_cal = df.iloc[idx_cal][feat_list].to_numpy(dtype=np.float64)
            x_te = df.iloc[idx_test][feat_list].to_numpy(dtype=np.float64)
            x_all = df[feat_list].to_numpy(dtype=np.float64)

            fitted = tune_and_fit_calibrated_xgb(
                x_tr,
                y_tr_fit,
                x_cal,
                y_cal,
                feat_list,
                random_state=42,
            )
            booster = fitted.booster
            cal_test = fitted.predict_proba(x_te)
            cal_all = fitted.predict_proba(x_all)

            preds_test = (cal_test >= RISK_DECISION_THRESHOLD).astype(np.int64)
            auc = (
                round(float(np.asarray(roc_auc_score(y_test, cal_test)).item()), 4)
                if np.unique(y_test).shape[0] > 1
                else 0.5
            )
            brier = round(float(brier_score_loss(y_test, cal_test)), 4)
            ece = compute_expected_calibration_error(y_test, cal_test)

            pell_sens = np.where(df.iloc[idx_test]["is_pell"].to_numpy() == 1, "Pell", "Non-Pell").astype(object)
            fg_sens = np.where(df.iloc[idx_test]["is_first_gen"].to_numpy() == 1, "First-Gen", "Continuing-Gen").astype(object)
            camp_sens = df.iloc[idx_test]["entry_campus_code"].astype(str).to_numpy(dtype=object)

            pell_dp, pell_eo, pell_by_grp = audit_fairlearn_groups(y_test, preds_test, pell_sens)
            fg_dp, fg_eo, _ = audit_fairlearn_groups(y_test, preds_test, fg_sens)
            _, _, camp_by_grp = audit_fairlearn_groups(y_test, preds_test, camp_sens)

            explainer = shap.TreeExplainer(booster)
            shap_sample_n = min(600, x_te.shape[0])
            sv_test = np.asarray(explainer.shap_values(x_te[:shap_sample_n]), dtype=np.float64)
            base_val = float(np.asarray(explainer.expected_value, dtype=np.float64).reshape(-1)[-1])
            mean_abs = np.mean(np.abs(sv_test), axis=0)
            top_shap = {
                feat_list[i]: round(float(mean_abs[i]), 5)
                for i in np.argsort(mean_abs)[::-1][:5]
            }

            stage_cm_rows.append(
                {
                    "label": stage,
                    "tn": int(np.sum((y_test == 0) & (preds_test == 0))),
                    "fp": int(np.sum((y_test == 0) & (preds_test == 1))),
                    "tp": int(np.sum((y_test == 1) & (preds_test == 1))),
                    "fn": int(np.sum((y_test == 1) & (preds_test == 0))),
                }
            )

            ev = MilestoneEvaluation(
                milestone=stage,
                feature_count=len(feat_list),
                roc_auc=auc,
                brier_score=brier,
                expected_calibration_error=ece,
                pell_dp_diff=pell_dp,
                pell_eo_diff=pell_eo,
                first_gen_dp_diff=fg_dp,
                first_gen_eo_diff=fg_eo,
                fairness_alert=bool(
                    max(pell_dp, pell_eo, fg_dp, fg_eo) > FAIRNESS_PARITY_ALERT_THRESHOLD
                ),
                top_shap_drivers=top_shap,
                fairlearn_pell_by_group=pell_by_grp,
                fairlearn_campus_by_group=camp_by_grp,
            )
            milestone_evals[stage] = ev

            if stage == "eot":
                eot_booster = booster
                scored_eot_probs = cal_all
                sv_all = np.asarray(explainer.shap_values(x_all), dtype=np.float64)
                scored_eot_shap = [
                    json.dumps(
                        {
                            feat_list[j]: round(float(sv_all[row_i, j]), 4)
                            for j in np.argsort(np.abs(sv_all[row_i]))[::-1][:3]
                        }
                    )
                    for row_i in range(sv_all.shape[0])
                ]

            if mlflow_active:
                mlflow.log_metric(f"auc_{stage}", auc)
                with mlflow.start_run(run_name=f"{run_id}_{stage}", nested=True):
                    mlflow.log_params(
                        {
                            "milestone": stage,
                            "feature_count": len(feat_list),
                            "features": ",".join(feat_list),
                            "train_rows": int(x_tr.shape[0]),
                            "test_rows": int(x_te.shape[0]),
                        }
                    )
                    mlflow.log_metrics(
                        {
                            "roc_auc": auc,
                            "brier_score": brier,
                            "ece": ece,
                            "pell_dp_diff": pell_dp,
                            "pell_eo_diff": pell_eo,
                            "first_gen_dp_diff": fg_dp,
                            "first_gen_eo_diff": fg_eo,
                        }
                    )
                    generate_explainability_bundle(
                        prefix=f"student_retention_{stage}",
                        title_prefix=f"{stage.upper()} Retention Risk",
                        out_dir=out_dir,
                        y_true=y_test,
                        y_prob=cal_test,
                        x_eval=x_te[:shap_sample_n],
                        shap_values=sv_test,
                        base_value=base_val,
                        feature_names=feat_list,
                        threshold=RISK_DECISION_THRESHOLD,
                        roc_auc=auc,
                        brier_score=brier,
                        ece=ece,
                        subgroup_metrics=camp_by_grp,
                        subgroup_title="Multi-Campus Equity Audit",
                        mlflow_active=True,
                    )
                    fl_file = out_dir / f"student_retention_{stage}_fairlearn.json"
                    fl_file.write_text(
                        json.dumps({"pell": pell_by_grp, "campus": camp_by_grp}, indent=2),
                        encoding="utf-8",
                    )
                    mlflow.log_artifact(str(fl_file), artifact_path="fairlearn")
                mlflow_logged = True
            elif stage == "eot":
                generate_explainability_bundle(
                    prefix="student_retention_eot",
                    title_prefix="EOT Retention Risk",
                    out_dir=out_dir,
                    y_true=y_test,
                    y_prob=cal_test,
                    x_eval=x_te[:shap_sample_n],
                    shap_values=sv_test,
                    base_value=base_val,
                    feature_names=feat_list,
                    threshold=RISK_DECISION_THRESHOLD,
                    roc_auc=auc,
                    brier_score=brier,
                    ece=ece,
                    subgroup_metrics=camp_by_grp,
                    subgroup_title="Multi-Campus Equity Audit",
                    mlflow_active=False,
                )

        assert scored_eot_probs is not None and scored_eot_shap is not None
        features_pq = out_dir / "student_retention_lifecycle.parquet"
        if parquet_path is None or parquet_path.resolve() != features_pq.resolve():
            pq.write_table(raw_table, features_pq, compression="zstd")

        risk_tiers = [
            "HIGH" if p >= 0.45 else ("MODERATE" if p >= RISK_DECISION_THRESHOLD else "LOW")
            for p in scored_eot_probs
        ]
        pred_table = pa.table(
            {
                "student_key": df["student_key"].astype(str).tolist(),
                "cohort_year": df["cohort_year"].astype(int).tolist(),
                "cohort_admit_type_code": df["cohort_admit_type_code"].astype(str).tolist(),
                "entry_campus_code": df["entry_campus_code"].astype(str).tolist(),
                "entry_college_code": df["entry_college_code"].astype(str).tolist(),
                "predicted_attrition_prob_eot": [round(float(p), 6) for p in scored_eot_probs],
                "risk_tier": risk_tiers,
                "top_shap_drivers": scored_eot_shap,
                "model_version": [run_id] * len(df),
            }
        )
        preds_pq = out_dir / "student_retention_lifecycle_predictions.parquet"
        pq.write_table(pred_table, preds_pq, compression="zstd")

        model_card = {
            "model_name": "student_retention_lifecycle_xgboost",
            "run_id": run_id,
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "source_kind": source_kind,
            "sensitivity_level": retention_sens,
            "ferpa_tier": retention_ferpa,
            "protected_attributes_excluded_from_training": sorted(PROTECTED_ATTRIBUTES),
            "fairness_framework": "fairlearn.metrics.MetricFrame",
            "row_count": len(df),
            "train_rows": int(idx_train.shape[0]),
            "test_rows": int(idx_test.shape[0]),
            "attrition_rate": round(float(np.mean(y_all)), 4),
            "statsmodels_logit_baseline_auc": logit_auc,
            "statsmodels_logit_top_odds_ratios": logit_odds,
            "milestones": {k: asdict(v) for k, v in milestone_evals.items()},
        }
        card_path = out_dir / "student_retention_lifecycle_model_card.json"
        card_bytes = json.dumps(model_card, indent=2).encode("utf-8")
        card_path.write_bytes(card_bytes)

        prog_png_path = out_dir / "student_retention_lifecycle_progression.png"
        prog_png_path.write_bytes(
            render_lifecycle_progression_png(
                [
                    {
                        "milestone": k,
                        "roc_auc": v.roc_auc,
                        "pell_dp_diff": v.pell_dp_diff,
                        "pell_eo_diff": v.pell_eo_diff,
                    }
                    for k, v in milestone_evals.items()
                ],
                logit_auc,
                "Student Retention Life-Cycle — Stage Lift & Fairlearn Equity Audit",
            )
        )
        cm_stage_png_path = out_dir / "student_retention_confusion_matrix_by_stage.png"
        cm_stage_png_path.write_bytes(
            render_confusion_matrix_by_stage_png(
                stage_cm_rows,
                "Confusion Matrix Trajectory Across Semester Milestones",
            )
        )

        eot_feats = list(MILESTONE_FEATURES["eot"])
        ref_drift_df = df.iloc[idx_train][eot_feats].copy()
        cur_drift_df = df.iloc[idx_test][eot_feats].copy()
        ref_drift_df["risk_prob"] = scored_eot_probs[idx_train]
        cur_drift_df["risk_prob"] = scored_eot_probs[idx_test]
        drift_report = evaluate_feature_and_score_psi(
            ref_drift_df,
            cur_drift_df,
            eot_feats,
            score_col="risk_prob",
        )
        drift_status_payload = {
            "model_name": "student_retention_lifecycle_xgboost",
            "run_id": run_id,
            "calibration_ece": milestone_evals["eot"].expected_calibration_error,
            **drift_report,
        }
        drift_status_path = out_dir / "retention_drift_status.json"
        drift_status_path.write_text(json.dumps(drift_status_payload, indent=2) + "\n", encoding="utf-8")

        if mlflow_active and resolved_mlflow_uri is not None and eot_booster is not None:
            sample_df = df.iloc[idx_test[:5]][eot_feats]
            sig = infer_signature(sample_df, scored_eot_probs[idx_test[:5]])
            raw_max_psi = drift_report.get("max_psi")
            if isinstance(raw_max_psi, (int, float)):
                mlflow.log_metric("max_psi", float(raw_max_psi))
            raw_score_psi = drift_report.get("score_psi")
            if isinstance(raw_score_psi, (int, float)):
                mlflow.log_metric("score_psi", float(raw_score_psi))
            mlflow.log_metric("roc_auc", float(milestone_evals["eot"].roc_auc))
            mlflow.log_metric("demographic_parity_diff", float(milestone_evals["eot"].pell_dp_diff))
            mlflow.set_tag("algorithm", "XGBoost")
            mlflow.set_tag("target", "attrited_y2")
            mlflow.set_tag("input_tables", "int_student_term_cohort,mart_ipeds_retention")
            mlflow.set_tag("output_table", "mart_ipeds_retention")
            if retention_owner:
                mlflow.set_tag("domain_owner", retention_owner)
            mlflow.set_tag("fairlearn_status", "ALERT" if milestone_evals["eot"].fairness_alert else "PASS")
            mlflow.set_tag("drift_status", str(drift_report["status"]))
            mlflow_xgboost.log_model(
                eot_booster,
                artifact_path="model",
                registered_model_name="student_retention_lifecycle_xgboost",
                signature=sig,
                input_example=sample_df.iloc[:3],
                model_format="ubj",
                pip_requirements=[
                    f"xgboost=={xgb.__version__}",
                    f"numpy=={np.__version__}",
                    f"scikit-learn=={sklearn.__version__}",
                    f"pandas=={pd.__version__}",
                ],
            )
            mlflow.log_artifact(str(card_path), artifact_path="model_card")
            mlflow.log_artifact(str(drift_status_path), artifact_path="drift")
            mlflow.log_artifact(str(prog_png_path), artifact_path="plots")
            mlflow.log_artifact(str(cm_stage_png_path), artifact_path="plots")
            model_versions = MlflowClient(tracking_uri=resolved_mlflow_uri).search_model_versions(
                "name='student_retention_lifecycle_xgboost'"
            )
            if model_versions:
                latest_mv = max(model_versions, key=lambda mv: int(mv.version))
                register_model_alias_if_fair(
                    resolved_mlflow_uri,
                    "student_retention_lifecycle_xgboost",
                    str(latest_mv.version),
                    fairness_alert=milestone_evals["eot"].fairness_alert,
                    drift_blocked=bool(drift_report["drift_detected"]),
                )

    minio_logged = False
    if upload_to_minio:
        ok_f = upload_bytes_to_minio(
            "lakehouse-ml-features",
            f"student_retention/{run_id}_features.parquet",
            features_pq.read_bytes(),
            "application/octet-stream",
        )
        ok_p = upload_bytes_to_minio(
            "lakehouse-ml-models",
            f"student_retention/{run_id}_predictions.parquet",
            preds_pq.read_bytes(),
            "application/octet-stream",
        )
        ok_c = upload_bytes_to_minio(
            "lakehouse-ml-models",
            f"student_retention/{run_id}_model_card.json",
            card_bytes,
            "application/json",
        )
        minio_logged = ok_f and ok_p and ok_c

    return RetentionLifecycleReport(
        run_id=run_id,
        source_kind=source_kind,
        row_count=len(df),
        train_rows=int(idx_train.shape[0]),
        test_rows=int(idx_test.shape[0]),
        attrition_rate=round(float(np.mean(y_all)), 4),
        logit_baseline_auc=logit_auc,
        logit_top_odds_ratios=logit_odds,
        milestones=milestone_evals,
        mlflow_logged=mlflow_logged,
        minio_logged=minio_logged,
        features_parquet_path=str(features_pq),
        predictions_parquet_path=str(preds_pq),
        model_card_path=str(card_path),
    )


def write_daily_retention_scores_partition(
    scored_df: pd.DataFrame,
    *,
    term_code: str,
    score_date: str,
    days_into_term: int,
    model_version: str,
    base_export_dir: Path = DEFAULT_EXPORT_DIR,
    upload_to_minio: bool = False,
) -> Path:
    """Persist Pandera-validated append-only daily retention scores as Hive-partitioned Zstd Parquet."""
    stage_key = resolve_stage_for_days_into_term(days_into_term)
    part_dir = base_export_dir / "student_retention" / "daily_scores" / f"term_code={term_code}" / f"score_date={score_date}"
    part_dir.mkdir(parents=True, exist_ok=True)
    out_path = part_dir / "scores.parquet"

    work = pd.DataFrame(scored_df[["student_key", "predicted_attrition_prob", "top_shap_drivers"]]).copy()
    probs = np.clip(np.asarray(work["predicted_attrition_prob"], dtype=np.float64), 0.0, 1.0)
    work["predicted_attrition_prob"] = np.round(probs, 6)
    work["score_date"] = str(score_date)
    work["term_code"] = str(term_code)
    work["days_into_term"] = int(days_into_term)
    work["stage_key"] = stage_key
    work["risk_tier"] = np.where(probs >= 0.50, "HIGH", np.where(probs >= RISK_DECISION_THRESHOLD, "MODERATE", "LOW"))
    work["model_version"] = str(model_version)

    prior_delta = pd.Series(np.nan, index=work.index, dtype=np.float64)
    term_root = base_export_dir / "student_retention" / "daily_scores" / f"term_code={term_code}"
    prior_files = sorted(
        p for p in term_root.glob("score_date=*/scores.parquet") if p.parent.name < f"score_date={score_date}"
    )
    if prior_files:
        prev_df = pq.read_table(prior_files[-1]).to_pandas()[["student_key", "predicted_attrition_prob"]]
        prev_map = dict(zip(prev_df["student_key"].astype(str), prev_df["predicted_attrition_prob"].astype(float), strict=True))
        prior_delta = pd.Series(
            [
                round(float(p) - prev_map[str(sk)], 6) if str(sk) in prev_map else np.nan
                for sk, p in zip(work["student_key"], work["predicted_attrition_prob"], strict=True)
            ],
            index=work.index,
            dtype=np.float64,
        )
    work["prob_delta_7d"] = prior_delta

    ordered_cols = [
        "score_date",
        "term_code",
        "days_into_term",
        "stage_key",
        "student_key",
        "predicted_attrition_prob",
        "prob_delta_7d",
        "risk_tier",
        "top_shap_drivers",
        "model_version",
    ]
    validated = build_daily_retention_scores_schema().validate(pd.DataFrame(work[ordered_cols]))
    pq.write_table(pa.Table.from_pandas(validated, preserve_index=False), out_path, compression="zstd")

    if upload_to_minio:
        rel_key = f"student_retention/daily_scores/term_code={term_code}/score_date={score_date}/scores.parquet"
        upload_bytes_to_minio("lakehouse-ml-models", rel_key, out_path.read_bytes(), "application/octet-stream")
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run individual-level life-cycle student retention XGBoost pipeline.")
    parser.add_argument("--parquet", type=Path, default=None, help="Path to Tabularis-exported Parquet feature file")
    parser.add_argument("--duckdb", type=Path, default=None, help="Path to Analyst DuckDB snapshot")
    parser.add_argument("--export-dir", type=Path, default=None, help="Output directory for Parquet & model card")
    parser.add_argument("--tomek-links", action="store_true", help="Apply imbalanced-learn TomekLinks undersampling")
    parser.add_argument("--no-minio", action="store_true", help="Skip MinIO S3 artifact upload")
    args = parser.parse_args(argv)

    default_pq = args.parquet
    if default_pq is None and args.duckdb is None and DEFAULT_RETENTION_PARQUET.is_file():
        default_pq = DEFAULT_RETENTION_PARQUET

    report = run_student_retention_lifecycle_pipeline(
        parquet_path=default_pq,
        analyst_duckdb_path=args.duckdb,
        export_dir=args.export_dir,
        use_tomek_links=args.tomek_links,
        upload_to_minio=not args.no_minio,
    )
    print(json.dumps(asdict(report), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
