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
    """Validate, tune, Platt-calibrate, Fairlearn-audit, and optionally log a binary XGB model.

    Args:
        df: Input feature dataframe containing predictors, target, and sensitive column.
        feature_cols: Ordered sequence of numeric predictor column names.
        target_col: Binary target column name (0/1).
        sensitive_col: Subgroup column name used for Fairlearn parity auditing.
        bounds: Optional domain bounds passed to Pandera feature validation.
        tune_hyperparameters: Whether to run Successive Halving hyperparameter tuning.
        param_distributions: Optional custom search space for hyperparameter tuning.
        xgb_params: Optional fixed XGBoost parameters bypassing hyperparameter tuning.
        num_boost_round: Number of boosting rounds when fitting fixed XGBoost parameters.
        test_size: Fraction of rows held out for test evaluation and fairness auditing.
        decision_threshold: Probability cutoff converting calibrated risk to class predictions.
        random_state: Random seed governing stratified splits and model fitting.
        mlflow_tracking_uri: Optional MLflow tracking server URI for metric logging.
        experiment_name: Target MLflow experiment name when tracking is active.
        run_name: MLflow run display name recorded for this training job.
        extra_metrics: Optional extra scalar metrics merged into MLflow run logging.
        extra_tags: Optional extra string tags merged into MLflow run metadata.

    Returns:
        Frozen ``BinaryClassificationAuditReport`` with calibration and fairness metrics.
    """
    # Validate zero-PII schema bounds and materialize dense numeric arrays.
    features = tuple(feature_cols)
    validate_ml_feature_dataframe(df, required_columns=(*features, target_col, sensitive_col), bounds=bounds)
    work = pd.DataFrame(df[[*features, target_col, sensitive_col]]).dropna().copy()
    # Cast predictors to float64, binary target to int64, and sensitive labels to str.
    x_all = np.asarray(work[list(features)].astype(float), dtype=np.float64)
    y_all = np.asarray(work[target_col], dtype=np.int64)
    sens_all = np.asarray(work[sensitive_col].astype(str), dtype=object)

    # Split data into fit, Platt-calibration, and held-out audit folds.
    idx = np.arange(len(work))
    i_tr_full, i_te = train_test_split(
        idx,
        test_size=test_size,
        # Stratify by binary outcome whenever both classes are present.
        random_state=random_state,
        stratify=y_all if np.unique(y_all).size == 2 else None,
    )
    # Reserve 25% of training fold strictly for out-of-fold Platt scaling.
    i_fit, i_cal = train_test_split(
        i_tr_full,
        test_size=0.25,
        # Stratify calibration split cleanly across binary outcomes.
        random_state=random_state,
        stratify=y_all[i_tr_full] if np.unique(y_all[i_tr_full]).size == 2 else None,
    )
    # Tune/fit XGBoost on the fit fold and calibrate log-odds on the calibration fold.
    fitted = tune_and_fit_calibrated_xgb(
        x_all[i_fit],
        y_all[i_fit],
        x_all[i_cal],
        # Pass calibration labels and feature metadata to the calibrated wrapper.
        y_all[i_cal],
        features,
        tune_hyperparameters=tune_hyperparameters and xgb_params is None,
        param_distributions=param_distributions,
        # Forward optional search space, fixed params, boost rounds, and RNG seed.
        xgb_params=xgb_params,
        num_boost_round=num_boost_round,
        random_state=random_state,
    )
    # Score held-out test records and compute discrimination, calibration, and fairness metrics.
    probs_te = fitted.predict_proba(x_all[i_te])
    preds_te = (probs_te >= decision_threshold).astype(np.int64)
    auc = round(float(np.asarray(roc_auc_score(y_all[i_te], probs_te)).item()), 6) if np.unique(y_all[i_te]).size == 2 else 0.5
    brier = round(float(brier_score_loss(y_all[i_te], probs_te)), 6)
    # Evaluate expected calibration error and Fairlearn subgroup parity gaps.
    ece = compute_expected_calibration_error(y_all[i_te], probs_te)
    dp_diff, eo_diff, _ = audit_fairlearn_groups(y_all[i_te], preds_te, sens_all[i_te])
    fairness_alert = dp_diff > FAIRNESS_PARITY_ALERT_THRESHOLD or eo_diff > FAIRNESS_PARITY_ALERT_THRESHOLD

    # Probe optional MLflow server and log governed metrics/tags when reachable.
    mlflow_logged = False
    uri = probe_mlflow_tracking_uri(mlflow_tracking_uri) if mlflow_tracking_uri else None
    if uri:
        # Resolve sensitivity/FERPA metadata tags and initialize MLflow experiment.
        ctx_sens, ctx_ferpa = resolve_classification_tags(default_sensitivity_rank=2, default_privacy_rank=2)
        ensure_mlflow_experiment(
            MlflowExperimentSpec(
                name=experiment_name,
                # Document context-dependent model purpose and governance tags.
                description="Calibrated Higher-Ed context-dependent binary classifier with Fairlearn equity audit.",
                sensitivity_level=ctx_sens,
                ferpa_tier=ctx_ferpa,
                ml_family="tabular_xgboost",
                # Resolve owning institutional domain from environment configuration.
                domain_owner=resolve_domain_owner(env_var="EDUOSS_ML_DOMAIN_OWNER"),
            ),
            tracking_uri=uri,
        )
        # Assemble core evaluation and fairness metrics plus any domain-specific extras.
        metrics: dict[str, float] = {
            "roc_auc": auc,
            "brier_score": brier,
            "ece": ece,
            # Record demographic parity and equal opportunity subgroup differences.
            "demographic_parity_diff": dp_diff,
            "equal_opportunity_diff": eo_diff,
        }
        if extra_metrics:
            metrics.update(extra_metrics)
        # Attach Fairlearn audit status and caller-supplied lineage tags.
        tags: dict[str, str] = {"fairlearn_status": "ALERT" if fairness_alert else "PASS"}
        if extra_tags:
            tags.update(extra_tags)
        # Open an MLflow run and record evaluation metrics and governance tags.
        with mlflow.start_run(run_name=run_name):
            mlflow.log_metrics(metrics)
            mlflow.set_tags(tags)
        mlflow_logged = True

    # Return immutable evaluation and Fairlearn audit summary to caller.
    return BinaryClassificationAuditReport(
        n_rows=int(len(work)),
        feature_cols=features,
        roc_auc=auc,
        # Include discrimination, calibration, and subgroup disparity measurements.
        brier_score=brier,
        ece=ece,
        demographic_parity_diff=dp_diff,
        equal_opportunity_diff=eo_diff,
        # Surface fairness threshold alert flag and MLflow logging indicator.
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
    """Derive canonical transfer articulation and degree-applicability features.

    Args:
        df: Transfer credit dataframe containing attempted, accepted, and applied columns.
        attempted_col: Column name for total transfer credits attempted.
        accepted_col: Column name for transfer credits accepted by the institution.
        applied_col: Column name for accepted credits applied toward degree requirements.

    Returns:
        Copy of ``df`` augmented with articulation and credits-lost columns.
    """
    # Coerce credit counts to non-negative arrays with floor-guarded denominators.
    work = df.copy()
    att = np.maximum(np.nan_to_num(np.asarray(pd.to_numeric(work[attempted_col], errors="coerce"), dtype=np.float64), nan=0.0), 1.0)
    acc = np.nan_to_num(np.asarray(pd.to_numeric(work[accepted_col], errors="coerce"), dtype=np.float64), nan=0.0)
    app = np.nan_to_num(np.asarray(pd.to_numeric(work[applied_col], errors="coerce"), dtype=np.float64), nan=0.0)
    # Compute bounded articulation ratios and non-negative credits lost.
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
    """Derive transfer articulation ratios and train a calibrated persistence model.

    Args:
        df: Input transfer cohort dataframe.
        target_col: Binary persistence target column name.
        sensitive_col: Subgroup column name for Fairlearn equity auditing.
        extra_feature_cols: Additional predictor column names appended to transfer features.
        mlflow_tracking_uri: Optional MLflow tracking URI for experiment logging.

    Returns:
        Calibrated ``BinaryClassificationAuditReport`` for the transfer momentum model.
    """
    # Compute derived transfer articulation features before training calibrated XGBoost.
    work = derive_transfer_momentum_features(df)
    features = (*DEFAULT_TRANSFER_MOMENTUM_FEATURES, *extra_feature_cols)
    # Train calibrated persistence classifier with bounded transfer ratio checks.
    return train_calibrated_binary_classifier(
        work,
        feature_cols=features,
        # Specify binary persistence target, Pell subgroup, and unit-interval bounds.
        target_col=target_col,
        sensitive_col=sensitive_col,
        bounds={
            "articulation_efficiency": (0.0, 1.0),
            # Bound degree applicability to [0, 1] and first-term GPA to [0, 4].
            "degree_applicability": (0.0, 1.0),
            "first_term_gpa": (0.0, 4.0),
        },
        # Configure MLflow tracking metadata and source table lineage tags.
        mlflow_tracking_uri=mlflow_tracking_uri,
        experiment_name="eduoss-transfer-momentum",
        # Attach run display name and upstream dbt transfer lineage tag.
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
    """Estimate Aid Price-Elasticity via Logit AMEs and a calibrated classifier audit.

    Args:
        df: Admitted-student financial aid and yield dataframe.
        feature_cols: Predictor column names included in Logit and XGBoost models.
        grant_col: Column representing institutional grant award in thousands of dollars.
        net_price_col: Column representing student net price in thousands of dollars.
        target_col: Binary enrollment yield outcome column name.
        sensitive_col: Subgroup column name for Fairlearn parity auditing.
        bounds: Optional domain bounds overriding default non-negative price checks.
        mlflow_tracking_uri: Optional MLflow tracking URI for experiment logging.

    Returns:
        ``AidYieldElasticityReport`` combining marginal effects, elasticity, and audit metrics.
    """
    # Validate non-negative financial aid inputs and drop incomplete rows.
    features = tuple(feature_cols)
    eff_bounds = dict(bounds) if bounds is not None else {grant_col: (0.0, None), net_price_col: (0.0, None)}
    validate_ml_feature_dataframe(df, required_columns=(*features, target_col, sensitive_col), bounds=eff_bounds)
    # Materialize clean numeric predictor matrix and binary enrollment labels.
    work = pd.DataFrame(df[[*features, target_col, sensitive_col]]).dropna().copy()
    x_df = pd.DataFrame(work[list(features)]).astype(float)
    y_all = np.asarray(work[target_col], dtype=np.int64)

    # Fit canonical statsmodels Logit and extract overall average marginal effects (AMEs).
    logit_res = sm.Logit(y_all, sm.add_constant(x_df, has_constant="add")).fit(disp=False, maxiter=200)
    mfx = logit_res.get_margeff(at="overall")
    mfx_map = dict(zip(features, [float(v) for v in mfx.margeff], strict=True))
    grant_ame = round(mfx_map[grant_col], 6)
    # Convert net-price marginal effect into dimensionless own-price yield elasticity.
    mean_yield = max(1e-6, float(np.mean(y_all)))
    mean_net_price = float(x_df[net_price_col].mean())
    own_price_elasticity = round(mfx_map[net_price_col] * (mean_net_price / mean_yield), 6)

    # Run calibrated XGBoost + Fairlearn audit logging both elasticity and classifier metrics.
    audit = train_calibrated_binary_classifier(
        work,
        feature_cols=features,
        target_col=target_col,
        # Pass subgroup column, validation bounds, and MLflow experiment metadata.
        sensitive_col=sensitive_col,
        bounds=eff_bounds,
        mlflow_tracking_uri=mlflow_tracking_uri,
        experiment_name="eduoss-aid-yield-elasticity",
        # Attach estimated grant AME and net-price elasticity as extra MLflow metrics.
        run_name="aid-yield-elasticity",
        extra_metrics={
            "grant_marginal_effect_per_unit": grant_ame,
            "net_price_elasticity": own_price_elasticity,
        },
        # Tag upstream dbt mart provenance for governance traceability.
        extra_tags={"input_tables": "mart_net_tuition_aid"},
    )
    return AidYieldElasticityReport(
        n_rows=audit.n_rows,
        roc_auc=audit.roc_auc,
        # Forward calibration metrics and econometric elasticity estimates.
        brier_score=audit.brier_score,
        ece=audit.ece,
        grant_marginal_effect_per_unit=grant_ame,
        net_price_elasticity=own_price_elasticity,
        # Forward Fairlearn disparity metrics and MLflow tracking status.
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
    """Run portfolio-level Admissions Aid What-If NTR simulations via ``statsmodels.Logit``.

    Args:
        df: Admitted-student financial aid dataframe used to fit and simulate yield.
        grant_deltas: Sequence of grant adjustments (in ``grant_col`` units) to evaluate.
        feature_cols: Predictor column names included in the Logit yield model.
        grant_col: Column representing institutional grant amount.
        net_price_col: Column representing student net price.
        price_unit_multiplier: Dollar multiplier converting column units to USD.
        target_col: Binary enrollment yield target column name.
        sensitive_col: Subgroup column validated as part of the feature contract.
        subgroup_col: Optional column filtering simulation to a specific admit segment.
        subgroup_value: Target segment value when ``subgroup_col`` filtering is active.

    Returns:
        List of ``AidWhatIfScenario`` summaries, one per value in ``grant_deltas``.
    """
    # Validate inputs, retain optional subgroup column, and fit baseline Logit yield model.
    features = tuple(feature_cols)
    req_cols = [*features, target_col, sensitive_col]
    if subgroup_col and subgroup_col not in req_cols:
        req_cols.append(subgroup_col)
    # Enforce non-negative grant and net-price bounds before fitting Logit.
    validate_ml_feature_dataframe(df, required_columns=req_cols, bounds={grant_col: (0.0, None), net_price_col: (0.0, None)})
    # Fit logistic yield model over complete admitted-student cases.
    work = pd.DataFrame(df[req_cols]).dropna().copy()
    x_fit = sm.add_constant(pd.DataFrame(work[list(features)]).astype(float), has_constant="add")
    y_fit = np.asarray(work[target_col], dtype=np.int64)
    logit_res = sm.Logit(y_fit, x_fit).fit(disp=False, maxiter=200)

    # Slice evaluation cohort to requested subgroup or evaluate across full admit pool.
    eval_df = (
        pd.DataFrame(work.loc[pd.Series(work[subgroup_col]).astype(str) == str(subgroup_value)]).copy()
        if (subgroup_col and subgroup_value is not None)
        else work.copy()
    )
    # Fail fast when the requested subgroup filter matches zero records.
    if eval_df.empty:
        raise ValueError(f"No records matched subgroup {subgroup_col}={subgroup_value!r}.")

    # Compute baseline expected enrollment, grant outlay, and Net Tuition Revenue (NTR).
    base_x = sm.add_constant(pd.DataFrame(eval_df[list(features)]).astype(float), has_constant="add")
    base_probs = np.clip(np.asarray(logit_res.predict(base_x), dtype=np.float64), 0.0, 1.0)
    # Extract baseline net price and grant arrays for delta simulation.
    base_net_price = np.asarray(eval_df[net_price_col], dtype=np.float64)
    base_grant = np.asarray(eval_df[grant_col], dtype=np.float64)
    # Aggregate baseline expected deposits, USD NTR, and USD grant spend.
    base_enrolled = float(np.sum(base_probs))
    base_ntr_usd = float(np.sum(base_probs * base_net_price * price_unit_multiplier))
    base_grant_usd = float(np.sum(base_probs * base_grant * price_unit_multiplier))

    # Simulate each grant delta by shifting grant up and net price down symmetrically.
    scenarios: list[AidWhatIfScenario] = []
    for delta in grant_deltas:
        d = float(delta)
        # Copy evaluation predictors and shift institutional grant upward by delta.
        sim_df = eval_df[list(features)].astype(float).copy()
        sim_grant = np.maximum(0.0, base_grant + d)
        # Floor shifted grant and net price at zero before re-scoring yield probabilities.
        sim_net_price = np.maximum(0.0, base_net_price - d)
        sim_df[grant_col] = sim_grant
        sim_df[net_price_col] = sim_net_price
        # Predict updated yield probabilities under shifted aid and net-price levers.
        sim_probs = np.clip(np.asarray(logit_res.predict(sm.add_constant(sim_df, has_constant="add")), dtype=np.float64), 0.0, 1.0)

        # Compute incremental enrolled students, outlays, NTR delta, and acquisition cost.
        exp_enrl = float(np.sum(sim_probs))
        inc_enrl = exp_enrl - base_enrolled
        exp_grant_usd = float(np.sum(sim_probs * sim_grant * price_unit_multiplier))
        # Aggregate expected USD NTR and incremental cost per additional deposit.
        exp_ntr_usd = float(np.sum(sim_probs * sim_net_price * price_unit_multiplier))
        cost_per_inc = round((exp_grant_usd - base_grant_usd) / inc_enrl, 2) if abs(inc_enrl) > 1e-6 else None

        # Append rounded portfolio scenario metrics to the comparison list.
        scenarios.append(
            AidWhatIfScenario(
                grant_delta=round(d, 3),
                admits_n=int(len(eval_df)),
                # Record expected enrolled count, yield %, and incremental yield lift.
                expected_enrolled_n=round(exp_enrl, 2),
                expected_yield_pct=round(100.0 * exp_enrl / float(len(eval_df)), 2),
                incremental_enrolled_n=round(inc_enrl, 2),
                expected_grant_outlay_usd=round(exp_grant_usd, 2),
                # Record total NTR, NTR delta vs. baseline, and incremental deposit cost.
                expected_ntr_usd=round(exp_ntr_usd, 2),
                ntr_delta_usd=round(exp_ntr_usd - base_ntr_usd, 2),
                cost_per_incremental_deposit_usd=cost_per_inc,
            )
        )
    return scenarios


class _DiceCounterfactualExample(Protocol):
    """Protocol describing a single DiCE counterfactual result container."""

    final_cfs_df: pd.DataFrame | None


class _DiceCounterfactualResult(Protocol):
    """Protocol describing the collection of counterfactual example objects."""

    cf_examples_list: Sequence[_DiceCounterfactualExample]


class _DiceExplainerProtocol(Protocol):
    """Structural protocol for ``dice_ml.Dice`` explainer instances."""

    def generate_counterfactuals(
        self,
        query_instances: pd.DataFrame,
        *,
        total_CFs: int,
        desired_class: int | str,
        features_to_vary: list[str] | str,
        permitted_range: dict[str, list[float]] | None,
        random_seed: int | None,
    ) -> _DiceCounterfactualResult:
        """Generate counterfactual rows for the given query instances.

        Args:
            query_instances: Query instances dataframe to explain.
            total_CFs: Number of counterfactual examples per query row.
            desired_class: Target outcome class label or ``"opposite"``.
            features_to_vary: Mutable feature subset or ``"all"``.
            permitted_range: Optional per-feature ``[min, max]`` bounds.
            random_seed: Optional RNG seed for counterfactual search.

        Returns:
            ``_DiceCounterfactualResult`` holding generated counterfactual tables.
        """
        ...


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
    """Generate actionable ``dice-ml`` counterfactuals locking declared immutable traits.

    Args:
        df: Training reference dataframe matching the feature and target schema.
        query_instances: Query rows for which counterfactual recourses are requested.
        feature_cols: Full ordered predictor column names expected by the classifier.
        target_col: Binary outcome column name.
        features_to_vary: Mutable feature subset allowed to change in counterfactuals.
        immutable_features: Features explicitly forbidden from ``features_to_vary``.
        categorical_features: Subset of ``feature_cols`` treated as categorical.
        permitted_range: Optional min/max bounds per mutable feature passed to DiCE.
        bounds: Optional Pandera validation bounds enforced on input dataframes.
        model: Optional pre-fitted classifier; defaults to standardized LogisticRegression.
        backend: DiCE model backend identifier (e.g., ``"sklearn"``).
        method: DiCE search method (e.g., ``"random"``).
        desired_class: Target outcome class label sought for counterfactual examples.
        total_cfs: Number of counterfactual examples generated per query row.
        random_seed: Random seed passed to DiCE search for reproducibility.

    Returns:
        ``CounterfactualExplanationSummary`` containing counterfactual rows and deltas.
    """
    # Partition predictors into continuous vs. categorical and guard immutable constraints.
    features_tuple = tuple(feature_cols)
    cat_set = set(categorical_features)
    continuous_cols = [c for c in features_tuple if c not in cat_set]

    # Reject requests attempting to vary immutable traits or unknown column names.
    bad_vary = set(features_to_vary).intersection(set(immutable_features))
    if bad_vary:
        raise ValueError(f"Immutable features cannot be varied in counterfactuals: {sorted(bad_vary)}")
    # Verify every requested mutable feature exists in the declared feature schema.
    unknown_vary = set(features_to_vary) - set(features_tuple)
    if unknown_vary:
        raise ValueError(f"Unknown features_to_vary: {sorted(unknown_vary)}")

    # Validate zero-PII feature schemas on both training data and query rows.
    validate_ml_feature_dataframe(df, required_columns=(*features_tuple, target_col), bounds=bounds)
    validate_ml_feature_dataframe(query_instances, required_columns=features_tuple, bounds=bounds)

    # Drop incomplete records and fail fast if no valid query instances remain.
    train_df = pd.DataFrame(df[[*features_tuple, target_col]]).dropna().copy()
    q_df = pd.DataFrame(query_instances[list(features_tuple)]).dropna().reset_index(drop=True).copy()
    if q_df.empty:
        raise ValueError("query_instances contains zero complete rows.")

    # Cast continuous predictors to float64 and target labels to int for DiCE compatibility.
    for col in continuous_cols:
        train_df[col] = train_df[col].astype(float)
        q_df[col] = q_df[col].astype(float)
    train_df[target_col] = train_df[target_col].astype(int)

    # Fit a default standardized logistic classifier when no model pipeline is supplied.
    clf = model
    if clf is None:
        if cat_set:
            raise ValueError("Pass a fitted `model` pipeline when `categorical_features` are specified.")
        # Fit standardized L-BFGS logistic classifier over complete training rows.
        clf = Pipeline([("scaler", StandardScaler()), ("logit", LogisticRegression(solver="lbfgs", max_iter=500))])
        clf.fit(train_df[list(features_tuple)], train_df[target_col])

    # Construct DiCE data/model wrappers and initialize the counterfactual explainer.
    d_data = dice_ml.Data(
        dataframe=train_df,
        continuous_features=continuous_cols,
        outcome_name=target_col,
    )
    # Bind classifier backend and search method into the typed DiCE explainer protocol.
    d_model = dice_ml.Model(model=clf, backend=backend)
    explainer = cast(_DiceExplainerProtocol, dice_ml.Dice(d_data, d_model, method=method))

    # Normalize optional min/max range constraints and invoke counterfactual generation.
    ranges = (
        {k: [float(v[0]), float(v[1])] for k, v in permitted_range.items()}
        if permitted_range is not None
        else None
    )
    # Invoke DiCE search with requested counterfactual count and mutable column mask.
    cf_result = explainer.generate_counterfactuals(
        q_df,
        # Request configured counterfactual count, target class, and mutable feature mask.
        total_CFs=total_cfs,
        desired_class=desired_class,
        features_to_vary=list(features_to_vary),
        # Apply optional permitted min/max bounds and reproducible RNG seed.
        permitted_range=ranges,
        random_seed=random_seed,
    )

    # Initialize immutable-trait audit state and delta accumulators across query instances.
    immutable_cols = tuple(sorted(set(features_tuple) - set(features_to_vary)))
    cf_frames: list[pd.DataFrame] = []
    feature_deltas: dict[str, list[float]] = {c: [] for c in features_to_vary if c not in cat_set}
    immutable_preserved = True

    # Audit every generated counterfactual set for immutable preservation and feature shifts.
    for idx, cf_obj in enumerate(cf_result.cf_examples_list):
        if cf_obj.final_cfs_df is None or cf_obj.final_cfs_df.empty:
            continue
        # Copy counterfactual table and tag originating query row index.
        cdf = cf_obj.final_cfs_df.copy()
        cdf["query_index"] = idx
        # Compare each immutable feature against the originating query instance.
        orig_row = q_df.iloc[idx]
        for imm_col in immutable_cols:
            # Verify exact string parity for categorical traits and allclose for numeric traits.
            if imm_col in cat_set:
                if not bool((cdf[imm_col].astype(str) == str(orig_row[imm_col])).all()):
                    immutable_preserved = False
            # Compare continuous immutable traits using floating-point tolerance.
            elif not bool(np.allclose(cdf[imm_col].astype(float).to_numpy(), float(orig_row[imm_col]), rtol=1e-5, atol=1e-5)):
                immutable_preserved = False
        # Record continuous feature deltas relative to the original query instance.
        for varied_col in feature_deltas:
            if varied_col in cdf.columns:
                # Compute signed change from original query value across generated CFs.
                deltas = cdf[varied_col].astype(float).to_numpy() - float(orig_row[varied_col])
                feature_deltas[varied_col].extend(float(x) for x in deltas)
        cf_frames.append(cdf)

    # Concatenate per-query counterfactual frames and summarize median recourse deltas.
    empty_cols = pd.Index([*features_tuple, target_col, "query_index"])
    combined = pd.concat(cf_frames, ignore_index=True) if cf_frames else pd.DataFrame(columns=empty_cols)
    median_deltas = {col: round(float(np.median(vals)), 4) for col, vals in feature_deltas.items() if vals}

    # Return structured counterfactual audit summary and combined recourse dataframe.
    return CounterfactualExplanationSummary(
        query_count=int(len(q_df)),
        total_counterfactuals_generated=int(len(combined)),
        # Record varied features and immutable traits locked during DiCE search.
        features_varied=tuple(features_to_vary),
        immutable_features_locked=immutable_cols,
        # Report immutable preservation verification and median feature deltas.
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
    """Generate admissions aid counterfactuals with immutable student traits locked.

    Args:
        df: Training reference dataframe of admitted student records.
        query_instances: Non-enrolled query rows needing aid recourse suggestions.
        feature_cols: Predictor columns used for yield modeling.
        target_col: Binary enrollment outcome column name.
        features_to_vary: Financial aid levers allowed to adjust in counterfactuals.
        immutable_features: Optional explicit immutable trait list; defaults to complement.
        permitted_range: Optional min/max constraints for mutable aid levers.
        model: Optional pre-fitted classifier instance.
        total_cfs: Number of counterfactual examples requested per query row.
        random_seed: Random seed passed to DiCE search.

    Returns:
        ``CounterfactualExplanationSummary`` targeting ``desired_class=1`` enrollment.
    """
    # Lock all non-financial student traits unless caller specifies explicit immutable columns.
    locked = (
        tuple(immutable_features)
        if immutable_features is not None
        else tuple(sorted(set(feature_cols) - set(features_to_vary)))
    )
    # Delegate to the generic tabular counterfactual generator targeting enrollment (class 1).
    return generate_tabular_counterfactuals(
        df,
        query_instances,
        feature_cols=feature_cols,
        # Specify outcome column, mutable aid levers, and locked immutable traits.
        target_col=target_col,
        features_to_vary=features_to_vary,
        immutable_features=locked,
        # Forward optional range constraints and pre-fitted classifier model.
        permitted_range=permitted_range,
        model=model,
        desired_class=1,
        # Request configured counterfactual count and deterministic search seed.
        total_cfs=total_cfs,
        random_seed=random_seed,
    )
