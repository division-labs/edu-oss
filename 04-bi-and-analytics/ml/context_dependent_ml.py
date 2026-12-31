"""Context-dependent Higher-Ed ML helpers: calibrated binary classifiers, counterfactuals & scenario simulation.

All workflows enforce:
  - Pandera zero-PII & domain-bound schema contracts (`pandera_contracts.py`)
  - True Platt log-odds probability calibration (`output_margin=True`)
  - Fairlearn demographic parity & equalized opportunity auditing (`ml_common.py`)
  - Optional MLflow tracking with graceful degradation when `--profile ml` is off
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

import dice_ml
import mlflow
import numpy as np
import pandas as pd
import statsmodels.api as sm
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

_ML_PARENT = Path(__file__).resolve().parents[1]
if str(_ML_PARENT) not in sys.path:
    sys.path.insert(0, str(_ML_PARENT))

from ml.ml_common import (
    FAIRNESS_PARITY_ALERT_THRESHOLD,
    REPO_ROOT as REPO_ROOT,
    MlflowExperimentSpec,
    audit_fairlearn_groups,
    compute_expected_calibration_error,
    ensure_mlflow_experiment,
    probe_mlflow_tracking_uri,
    resolve_classification_tags,
    resolve_domain_owner,
    tune_and_fit_calibrated_xgb,
)
from pandera_contracts import validate_ml_feature_dataframe

DEFAULT_TRANSFER_MOMENTUM_FEATURES: tuple[str, ...] = (
    "credits_attempted",
    "credits_accepted",
    "credits_applied_to_degree",
    "articulation_efficiency",
    "degree_applicability",
    "credits_lost",
    "first_term_gpa",
)

DEFAULT_AID_YIELD_FEATURES: tuple[str, ...] = (
    "institutional_grant_k",
    "net_price_k",
    "hs_gpa",
    "distance_miles",
    "is_in_state",
)

DEFAULT_XGB_PARAMS: dict[str, object] = {
    "objective": "binary:logistic",
    "eval_metric": "logloss",
    "tree_method": "hist",
    "max_depth": 4,
    "eta": 0.08,
    "seed": 42,
}


@dataclass(frozen=True)
class BinaryClassificationAuditReport:
    """Reusable calibrated binary classifier evaluation & Fairlearn audit summary."""

    n_rows: int
    feature_cols: tuple[str, ...]
    roc_auc: float
    brier_score: float
    ece: float
    demographic_parity_diff: float
    equal_opportunity_diff: float
    fairness_alert: bool
    mlflow_logged: bool


@dataclass(frozen=True)
class AidYieldElasticityReport:
    """Admitted-student Aid Price-Elasticity (`statsmodels.Logit` AME + calibrated classifier audit)."""

    n_rows: int
    roc_auc: float
    brier_score: float
    ece: float
    grant_marginal_effect_per_unit: float
    net_price_elasticity: float
    demographic_parity_diff: float
    equal_opportunity_diff: float
    fairness_alert: bool
    mlflow_logged: bool


@dataclass(frozen=True)
class AidWhatIfScenario:
    """Portfolio-level What-If scenario showing predicted yield, outlay, and Net Tuition Revenue impact."""

    grant_delta: float
    admits_n: int
    expected_enrolled_n: float
    expected_yield_pct: float
    incremental_enrolled_n: float
    expected_grant_outlay_usd: float
    expected_ntr_usd: float
    ntr_delta_usd: float
    cost_per_incremental_deposit_usd: float | None


@dataclass(frozen=True)
class CounterfactualExplanationSummary:
    """Actionable `dice-ml` counterfactual summary with immutable-trait guarantees."""

    query_count: int
    total_counterfactuals_generated: int
    features_varied: tuple[str, ...]
    immutable_features_locked: tuple[str, ...]
    immutable_preserved: bool
    median_feature_deltas: dict[str, float]
    counterfactuals_df: pd.DataFrame


def train_calibrated_binary_classifier(
    df: pd.DataFrame,
    *,
    feature_cols: Sequence[str],
    target_col: str,
    sensitive_col: str,
    bounds: Mapping[str, tuple[float | None, float | None]] | None = None,
    tune_hyperparameters: bool = True,
    param_distributions: Mapping[str, object] | None = None,
    xgb_params: Mapping[str, object] | None = None,
    num_boost_round: int = 75,
    test_size: float = 0.25,
    decision_threshold: float = 0.50,
    random_state: int = 42,
    mlflow_tracking_uri: str | None = None,
    experiment_name: str = "eduoss-binary-classifier",
    run_name: str = "calibrated-xgb",
    extra_metrics: Mapping[str, float] | None = None,
    extra_tags: Mapping[str, str] | None = None,
) -> BinaryClassificationAuditReport:
    """Validate, tune via Successive Halving (`neg_log_loss`), Platt-calibrate, Fairlearn-audit, and log."""
    features = tuple(feature_cols)
    validate_ml_feature_dataframe(df, required_columns=(*features, target_col, sensitive_col), bounds=bounds)
    work = pd.DataFrame(df[[*features, target_col, sensitive_col]]).dropna().copy()
    x_all = np.asarray(work[list(features)].astype(float), dtype=np.float64)
    y_all = np.asarray(work[target_col], dtype=np.int64)
    sens_all = np.asarray(work[sensitive_col].astype(str), dtype=object)

    idx = np.arange(len(work))
    i_tr_full, i_te = train_test_split(
        idx,
        test_size=test_size,
        random_state=random_state,
        stratify=y_all if np.unique(y_all).size == 2 else None,
    )
    i_fit, i_cal = train_test_split(
        i_tr_full,
        test_size=0.25,
        random_state=random_state,
        stratify=y_all[i_tr_full] if np.unique(y_all[i_tr_full]).size == 2 else None,
    )
    fitted = tune_and_fit_calibrated_xgb(
        x_all[i_fit],
        y_all[i_fit],
        x_all[i_cal],
        y_all[i_cal],
        features,
        tune_hyperparameters=tune_hyperparameters and xgb_params is None,
        param_distributions=param_distributions,
        xgb_params=xgb_params,
        num_boost_round=num_boost_round,
        random_state=random_state,
    )
    probs_te = fitted.predict_proba(x_all[i_te])
    preds_te = (probs_te >= decision_threshold).astype(np.int64)
    auc = round(float(np.asarray(roc_auc_score(y_all[i_te], probs_te)).item()), 6) if np.unique(y_all[i_te]).size == 2 else 0.5
    brier = round(float(brier_score_loss(y_all[i_te], probs_te)), 6)
    ece = compute_expected_calibration_error(y_all[i_te], probs_te)
    dp_diff, eo_diff, _ = audit_fairlearn_groups(y_all[i_te], preds_te, sens_all[i_te])
    fairness_alert = dp_diff > FAIRNESS_PARITY_ALERT_THRESHOLD or eo_diff > FAIRNESS_PARITY_ALERT_THRESHOLD

    mlflow_logged = False
    uri = probe_mlflow_tracking_uri(mlflow_tracking_uri) if mlflow_tracking_uri else None
    if uri:
        ctx_sens, ctx_ferpa = resolve_classification_tags(default_sensitivity_rank=2, default_privacy_rank=2)
        ensure_mlflow_experiment(
            MlflowExperimentSpec(
                name=experiment_name,
                description="Calibrated Higher-Ed context-dependent binary classifier with Fairlearn equity audit.",
                sensitivity_level=ctx_sens,
                ferpa_tier=ctx_ferpa,
                ml_family="tabular_xgboost",
                domain_owner=resolve_domain_owner(env_var="EDUOSS_ML_DOMAIN_OWNER"),
            ),
            tracking_uri=uri,
        )
        metrics: dict[str, float] = {
            "roc_auc": auc,
            "brier_score": brier,
            "ece": ece,
            "demographic_parity_diff": dp_diff,
            "equal_opportunity_diff": eo_diff,
        }
        if extra_metrics:
            metrics.update(extra_metrics)
        tags: dict[str, str] = {"fairlearn_status": "ALERT" if fairness_alert else "PASS"}
        if extra_tags:
            tags.update(extra_tags)
        with mlflow.start_run(run_name=run_name):
            mlflow.log_metrics(metrics)
            mlflow.set_tags(tags)
        mlflow_logged = True

    return BinaryClassificationAuditReport(
        n_rows=int(len(work)),
        feature_cols=features,
        roc_auc=auc,
        brier_score=brier,
        ece=ece,
        demographic_parity_diff=dp_diff,
        equal_opportunity_diff=eo_diff,
        fairness_alert=fairness_alert,
        mlflow_logged=mlflow_logged,
    )


def derive_transfer_momentum_features(
    df: pd.DataFrame,
    *,
    attempted_col: str = "credits_attempted",
    accepted_col: str = "credits_accepted",
    applied_col: str = "credits_applied_to_degree",
) -> pd.DataFrame:
    """Derive canonical articulation efficiency, degree applicability, and credits-lost ratios."""
    work = df.copy()
    att = np.maximum(np.nan_to_num(np.asarray(pd.to_numeric(work[attempted_col], errors="coerce"), dtype=np.float64), nan=0.0), 1.0)
    acc = np.nan_to_num(np.asarray(pd.to_numeric(work[accepted_col], errors="coerce"), dtype=np.float64), nan=0.0)
    app = np.nan_to_num(np.asarray(pd.to_numeric(work[applied_col], errors="coerce"), dtype=np.float64), nan=0.0)
    work["articulation_efficiency"] = np.clip(acc / att, 0.0, 1.0)
    work["degree_applicability"] = np.clip(app / np.maximum(acc, 1.0), 0.0, 1.0)
    work["credits_lost"] = np.maximum(0.0, att - app)
    return work


def train_transfer_momentum_model(
    df: pd.DataFrame,
    *,
    target_col: str = "persisted_next_fall",
    sensitive_col: str = "pell_group",
    extra_feature_cols: Sequence[str] = (),
    mlflow_tracking_uri: str | None = None,
) -> BinaryClassificationAuditReport:
    """Derive transfer articulation ratios and train a calibrated, Fairlearn-audited persistence model."""
    work = derive_transfer_momentum_features(df)
    features = (*DEFAULT_TRANSFER_MOMENTUM_FEATURES, *extra_feature_cols)
    return train_calibrated_binary_classifier(
        work,
        feature_cols=features,
        target_col=target_col,
        sensitive_col=sensitive_col,
        bounds={
            "articulation_efficiency": (0.0, 1.0),
            "degree_applicability": (0.0, 1.0),
            "first_term_gpa": (0.0, 4.0),
        },
        mlflow_tracking_uri=mlflow_tracking_uri,
        experiment_name="eduoss-transfer-momentum",
        run_name="transfer-momentum-xgb",
        extra_tags={"input_tables": "stg_sis__transfer_credits,int_student_term_cohort"},
    )


def train_aid_yield_elasticity_model(
    df: pd.DataFrame,
    *,
    feature_cols: Sequence[str] = DEFAULT_AID_YIELD_FEATURES,
    grant_col: str = "institutional_grant_k",
    net_price_col: str = "net_price_k",
    target_col: str = "enrolled",
    sensitive_col: str = "pell_group",
    bounds: Mapping[str, tuple[float | None, float | None]] | None = None,
    mlflow_tracking_uri: str | None = None,
) -> AidYieldElasticityReport:
    """Estimate Aid Price-Elasticity via `statsmodels.Logit.get_margeff()` + calibrated classifier audit."""
    features = tuple(feature_cols)
    eff_bounds = dict(bounds) if bounds is not None else {grant_col: (0.0, None), net_price_col: (0.0, None)}
    validate_ml_feature_dataframe(df, required_columns=(*features, target_col, sensitive_col), bounds=eff_bounds)
    work = pd.DataFrame(df[[*features, target_col, sensitive_col]]).dropna().copy()
    x_df = pd.DataFrame(work[list(features)]).astype(float)
    y_all = np.asarray(work[target_col], dtype=np.int64)

    logit_res = sm.Logit(y_all, sm.add_constant(x_df, has_constant="add")).fit(disp=False, maxiter=200)
    mfx = logit_res.get_margeff(at="overall")
    mfx_map = dict(zip(features, [float(v) for v in mfx.margeff], strict=True))
    grant_ame = round(mfx_map[grant_col], 6)
    mean_yield = max(1e-6, float(np.mean(y_all)))
    mean_net_price = float(x_df[net_price_col].mean())
    own_price_elasticity = round(mfx_map[net_price_col] * (mean_net_price / mean_yield), 6)

    audit = train_calibrated_binary_classifier(
        work,
        feature_cols=features,
        target_col=target_col,
        sensitive_col=sensitive_col,
        bounds=eff_bounds,
        mlflow_tracking_uri=mlflow_tracking_uri,
        experiment_name="eduoss-aid-yield-elasticity",
        run_name="aid-yield-elasticity",
        extra_metrics={
            "grant_marginal_effect_per_unit": grant_ame,
            "net_price_elasticity": own_price_elasticity,
        },
        extra_tags={"input_tables": "mart_net_tuition_aid"},
    )
    return AidYieldElasticityReport(
        n_rows=audit.n_rows,
        roc_auc=audit.roc_auc,
        brier_score=audit.brier_score,
        ece=audit.ece,
        grant_marginal_effect_per_unit=grant_ame,
        net_price_elasticity=own_price_elasticity,
        demographic_parity_diff=audit.demographic_parity_diff,
        equal_opportunity_diff=audit.equal_opportunity_diff,
        fairness_alert=audit.fairness_alert,
        mlflow_logged=audit.mlflow_logged,
    )


def simulate_aid_yield_what_if(
    df: pd.DataFrame,
    *,
    grant_deltas: Sequence[float] = (0.0, 1.0, 2.0, 3.0, 5.0),
    feature_cols: Sequence[str] = DEFAULT_AID_YIELD_FEATURES,
    grant_col: str = "institutional_grant_k",
    net_price_col: str = "net_price_k",
    price_unit_multiplier: float = 1000.0,
    target_col: str = "enrolled",
    sensitive_col: str = "pell_group",
    subgroup_col: str | None = None,
    subgroup_value: str | None = None,
) -> list[AidWhatIfScenario]:
    """Run portfolio-level Admissions Aid What-If NTR simulations via canonical `statsmodels.Logit`."""
    features = tuple(feature_cols)
    req_cols = [*features, target_col, sensitive_col]
    if subgroup_col and subgroup_col not in req_cols:
        req_cols.append(subgroup_col)
    validate_ml_feature_dataframe(df, required_columns=req_cols, bounds={grant_col: (0.0, None), net_price_col: (0.0, None)})
    work = pd.DataFrame(df[req_cols]).dropna().copy()
    x_fit = sm.add_constant(pd.DataFrame(work[list(features)]).astype(float), has_constant="add")
    y_fit = np.asarray(work[target_col], dtype=np.int64)
    logit_res = sm.Logit(y_fit, x_fit).fit(disp=False, maxiter=200)

    eval_df = (
        pd.DataFrame(work.loc[pd.Series(work[subgroup_col]).astype(str) == str(subgroup_value)]).copy()
        if (subgroup_col and subgroup_value is not None)
        else work.copy()
    )
    if eval_df.empty:
        raise ValueError(f"No records matched subgroup {subgroup_col}={subgroup_value!r}.")

    base_x = sm.add_constant(pd.DataFrame(eval_df[list(features)]).astype(float), has_constant="add")
    base_probs = np.clip(np.asarray(logit_res.predict(base_x), dtype=np.float64), 0.0, 1.0)
    base_net_price = np.asarray(eval_df[net_price_col], dtype=np.float64)
    base_grant = np.asarray(eval_df[grant_col], dtype=np.float64)
    base_enrolled = float(np.sum(base_probs))
    base_ntr_usd = float(np.sum(base_probs * base_net_price * price_unit_multiplier))
    base_grant_usd = float(np.sum(base_probs * base_grant * price_unit_multiplier))

    scenarios: list[AidWhatIfScenario] = []
    for delta in grant_deltas:
        d = float(delta)
        sim_df = eval_df[list(features)].astype(float).copy()
        sim_grant = np.maximum(0.0, base_grant + d)
        sim_net_price = np.maximum(0.0, base_net_price - d)
        sim_df[grant_col] = sim_grant
        sim_df[net_price_col] = sim_net_price
        sim_probs = np.clip(np.asarray(logit_res.predict(sm.add_constant(sim_df, has_constant="add")), dtype=np.float64), 0.0, 1.0)

        exp_enrl = float(np.sum(sim_probs))
        inc_enrl = exp_enrl - base_enrolled
        exp_grant_usd = float(np.sum(sim_probs * sim_grant * price_unit_multiplier))
        exp_ntr_usd = float(np.sum(sim_probs * sim_net_price * price_unit_multiplier))
        cost_per_inc = round((exp_grant_usd - base_grant_usd) / inc_enrl, 2) if abs(inc_enrl) > 1e-6 else None

        scenarios.append(
            AidWhatIfScenario(
                grant_delta=round(d, 3),
                admits_n=int(len(eval_df)),
                expected_enrolled_n=round(exp_enrl, 2),
                expected_yield_pct=round(100.0 * exp_enrl / float(len(eval_df)), 2),
                incremental_enrolled_n=round(inc_enrl, 2),
                expected_grant_outlay_usd=round(exp_grant_usd, 2),
                expected_ntr_usd=round(exp_ntr_usd, 2),
                ntr_delta_usd=round(exp_ntr_usd - base_ntr_usd, 2),
                cost_per_incremental_deposit_usd=cost_per_inc,
            )
        )
    return scenarios


class _DiceCounterfactualExample(Protocol):
    final_cfs_df: pd.DataFrame | None


class _DiceCounterfactualResult(Protocol):
    cf_examples_list: Sequence[_DiceCounterfactualExample]


class _DiceExplainerProtocol(Protocol):
    def generate_counterfactuals(
        self,
        query_instances: pd.DataFrame,
        *,
        total_CFs: int,
        desired_class: int | str,
        features_to_vary: list[str] | str,
        permitted_range: dict[str, list[float]] | None,
        random_seed: int | None,
    ) -> _DiceCounterfactualResult: ...


def generate_tabular_counterfactuals(
    df: pd.DataFrame,
    query_instances: pd.DataFrame,
    *,
    feature_cols: Sequence[str],
    target_col: str,
    features_to_vary: Sequence[str],
    immutable_features: Sequence[str] = (),
    categorical_features: Sequence[str] = (),
    permitted_range: Mapping[str, Sequence[float]] | None = None,
    bounds: Mapping[str, tuple[float | None, float | None]] | None = None,
    model: object | None = None,
    backend: str = "sklearn",
    method: str = "random",
    desired_class: int = 1,
    total_cfs: int = 3,
    random_seed: int = 42,
) -> CounterfactualExplanationSummary:
    """Generate actionable `dice-ml` counterfactuals locking declared immutable traits for any tabular classifier."""
    features_tuple = tuple(feature_cols)
    cat_set = set(categorical_features)
    continuous_cols = [c for c in features_tuple if c not in cat_set]

    bad_vary = set(features_to_vary).intersection(set(immutable_features))
    if bad_vary:
        raise ValueError(f"Immutable features cannot be varied in counterfactuals: {sorted(bad_vary)}")
    unknown_vary = set(features_to_vary) - set(features_tuple)
    if unknown_vary:
        raise ValueError(f"Unknown features_to_vary: {sorted(unknown_vary)}")

    validate_ml_feature_dataframe(df, required_columns=(*features_tuple, target_col), bounds=bounds)
    validate_ml_feature_dataframe(query_instances, required_columns=features_tuple, bounds=bounds)

    train_df = pd.DataFrame(df[[*features_tuple, target_col]]).dropna().copy()
    q_df = pd.DataFrame(query_instances[list(features_tuple)]).dropna().reset_index(drop=True).copy()
    if q_df.empty:
        raise ValueError("query_instances contains zero complete rows.")

    for col in continuous_cols:
        train_df[col] = train_df[col].astype(float)
        q_df[col] = q_df[col].astype(float)
    train_df[target_col] = train_df[target_col].astype(int)

    clf = model
    if clf is None:
        if cat_set:
            raise ValueError("Pass a fitted `model` pipeline when `categorical_features` are specified.")
        clf = Pipeline([("scaler", StandardScaler()), ("logit", LogisticRegression(solver="lbfgs", max_iter=500))])
        clf.fit(train_df[list(features_tuple)], train_df[target_col])

    d_data = dice_ml.Data(
        dataframe=train_df,
        continuous_features=continuous_cols,
        outcome_name=target_col,
    )
    d_model = dice_ml.Model(model=clf, backend=backend)
    explainer = cast(_DiceExplainerProtocol, dice_ml.Dice(d_data, d_model, method=method))

    ranges = (
        {k: [float(v[0]), float(v[1])] for k, v in permitted_range.items()}
        if permitted_range is not None
        else None
    )
    cf_result = explainer.generate_counterfactuals(
        q_df,
        total_CFs=total_cfs,
        desired_class=desired_class,
        features_to_vary=list(features_to_vary),
        permitted_range=ranges,
        random_seed=random_seed,
    )

    immutable_cols = tuple(sorted(set(features_tuple) - set(features_to_vary)))
    cf_frames: list[pd.DataFrame] = []
    feature_deltas: dict[str, list[float]] = {c: [] for c in features_to_vary if c not in cat_set}
    immutable_preserved = True

    for idx, cf_obj in enumerate(cf_result.cf_examples_list):
        if cf_obj.final_cfs_df is None or cf_obj.final_cfs_df.empty:
            continue
        cdf = cf_obj.final_cfs_df.copy()
        cdf["query_index"] = idx
        orig_row = q_df.iloc[idx]
        for imm_col in immutable_cols:
            if imm_col in cat_set:
                if not bool((cdf[imm_col].astype(str) == str(orig_row[imm_col])).all()):
                    immutable_preserved = False
            elif not bool(np.allclose(cdf[imm_col].astype(float).to_numpy(), float(orig_row[imm_col]), rtol=1e-5, atol=1e-5)):
                immutable_preserved = False
        for varied_col in feature_deltas:
            if varied_col in cdf.columns:
                deltas = cdf[varied_col].astype(float).to_numpy() - float(orig_row[varied_col])
                feature_deltas[varied_col].extend(float(x) for x in deltas)
        cf_frames.append(cdf)

    empty_cols = pd.Index([*features_tuple, target_col, "query_index"])
    combined = pd.concat(cf_frames, ignore_index=True) if cf_frames else pd.DataFrame(columns=empty_cols)
    median_deltas = {col: round(float(np.median(vals)), 4) for col, vals in feature_deltas.items() if vals}

    return CounterfactualExplanationSummary(
        query_count=int(len(q_df)),
        total_counterfactuals_generated=int(len(combined)),
        features_varied=tuple(features_to_vary),
        immutable_features_locked=immutable_cols,
        immutable_preserved=immutable_preserved,
        median_feature_deltas=median_deltas,
        counterfactuals_df=combined,
    )


def generate_admissions_counterfactuals(
    df: pd.DataFrame,
    query_instances: pd.DataFrame,
    *,
    feature_cols: Sequence[str] = DEFAULT_AID_YIELD_FEATURES,
    target_col: str = "enrolled",
    features_to_vary: Sequence[str] = ("institutional_grant_k", "net_price_k"),
    immutable_features: Sequence[str] | None = None,
    permitted_range: Mapping[str, Sequence[float]] | None = None,
    model: object | None = None,
    total_cfs: int = 3,
    random_seed: int = 42,
) -> CounterfactualExplanationSummary:
    """Convenience wrapper generating admissions aid counterfactuals with immutable student traits locked."""
    locked = (
        tuple(immutable_features)
        if immutable_features is not None
        else tuple(sorted(set(feature_cols) - set(features_to_vary)))
    )
    return generate_tabular_counterfactuals(
        df,
        query_instances,
        feature_cols=feature_cols,
        target_col=target_col,
        features_to_vary=features_to_vary,
        immutable_features=locked,
        permitted_range=permitted_range,
        model=model,
        desired_class=1,
        total_cfs=total_cfs,
        random_seed=random_seed,
    )
