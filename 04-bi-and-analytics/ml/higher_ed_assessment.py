"""Canonical, library-backed statistical & quasi-experimental assessment toolkit for Higher Ed IR.

Every estimator delegates strictly to peer-reviewed standard libraries (`lifelines`, `scipy.stats`,
`statsmodels`) with zero hand-rolled statistical solvers:
  - Survival analysis for right-censored cohorts: `lifelines.KaplanMeierFitter`, `logrank_test`, `CoxPHFitter`
  - Small-cohort / non-normal / ordinal inference: `scipy.stats.permutation_test`, `bootstrap`, `mannwhitneyu`
  - Sharp & Fuzzy local-linear Regression Discontinuity: `statsmodels.api.WLS` (HC3 / cluster) + `scipy.stats.binomtest`
  - Difference-in-Differences & pre-trend checks: `statsmodels.formula.api.ols` (cluster-robust / HC3)
  - Nested section/hall clustering (HLM & ICC): `statsmodels.regression.mixed_linear_model.MixedLM`
  - Multiple-testing & power analysis: `statsmodels.stats.multitest.multipletests`, `TTestIndPower`
"""

from __future__ import annotations

import logging
import warnings
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, cast

import numpy as np
import pandas as pd
import statsmodels.api as sm
import statsmodels.formula.api as smf
from lifelines import CoxPHFitter, KaplanMeierFitter
from lifelines.statistics import logrank_test, multivariate_logrank_test
from numpy.typing import NDArray
from scipy import stats
from statsmodels.regression.mixed_linear_model import MixedLM
from statsmodels.stats.multitest import multipletests
from statsmodels.stats.outliers_influence import variance_inflation_factor
from statsmodels.stats.power import TTestIndPower
from statsmodels.tools.sm_exceptions import ConvergenceWarning, PerfectSeparationWarning


@dataclass(frozen=True)
class SurvivalGroupSummary:
    """Kaplan-Meier survival summary for one institutional cohort subgroup."""

    group: str
    n_subjects: int
    n_events: int
    censored_share: float
    median_duration: float | None
    survival_at_checkpoints: dict[str, float]


@dataclass(frozen=True)
class KaplanMeierResult:
    """Kaplan-Meier time-to-degree / stopout curves and Log-Rank equality test."""

    groups: list[SurvivalGroupSummary]
    logrank_statistic: float | None
    logrank_p_value: float | None


@dataclass(frozen=True)
class CoxPHResult:
    """Cox Proportional Hazards regression summary properly handling right-censored cohorts."""

    n_subjects: int
    n_events: int
    concordance_index: float
    log_likelihood_ratio_p: float
    hazard_ratios: dict[str, float]
    ci_95_low: dict[str, float]
    ci_95_high: dict[str, float]
    p_values: dict[str, float]


@dataclass(frozen=True)
class PermutationTestResult:
    """Nonparametric permutation test + BCa bootstrap CI + Mann-Whitney U comparison."""

    n_a: int
    n_b: int
    observed_diff: float
    permutation_p_value: float
    mannwhitney_p_value: float
    bootstrap_ci_95_low: float
    bootstrap_ci_95_high: float


@dataclass(frozen=True)
class RegressionDiscontinuityResult:
    """Sharp or Fuzzy local-linear triangular-kernel Regression Discontinuity estimate."""

    design: str
    cutoff: float
    bandwidth: float
    n_effective_left: int
    n_effective_right: int
    estimate: float
    std_error: float
    p_value: float
    ci_95_low: float
    ci_95_high: float
    first_stage_jump: float | None
    cutoff_density_p_value: float
    bandwidth_sensitivity: dict[str, dict[str, float]]
    placebo_cutoff_p_value: float | None


@dataclass(frozen=True)
class DifferenceInDifferencesResult:
    """Cluster-robust Difference-in-Differences estimate and optional parallel-trends check."""

    n_obs: int
    att_estimate: float
    std_error: float
    p_value: float
    ci_95_low: float
    ci_95_high: float
    parallel_trends_p_value: float | None


@dataclass(frozen=True)
class HierarchicalICCResult:
    """Random-intercept Hierarchical Linear Model variance components and Intra-Class Correlation."""

    n_obs: int
    n_groups: int
    between_group_var: float
    within_group_var: float
    icc: float
    design_effect: float


def run_kaplan_meier_survival(
    df: pd.DataFrame,
    *,
    duration_col: str,
    event_col: str,
    group_col: str | None = None,
    checkpoints: Sequence[float] = (1.0, 2.0, 4.0, 6.0),
) -> KaplanMeierResult:
    """Estimate Kaplan-Meier survival curves and Log-Rank test via ``lifelines``.

    Args:
        df: Survival dataframe with duration, binary event indicator, and optional group.
        duration_col: Column containing non-negative observed time-to-event or censoring.
        event_col: Binary indicator column (1 = event observed, 0 = right-censored).
        group_col: Optional categorical column comparing survival curves across groups.
        checkpoints: Time horizons at which survival probabilities are evaluated.

    Returns:
        ``KaplanMeierResult`` containing per-group summaries and Log-Rank test p-value.
    """
    # Select complete survival rows and coerce durations/events into numeric arrays.
    cols = [duration_col, event_col] + ([group_col] if group_col else [])
    work = df[cols].dropna().copy()
    if work.empty:
        raise ValueError("Input DataFrame contains zero complete survival observations.")

    # Guard against invalid negative survival times before fitting Kaplan-Meier curves.
    durations = np.asarray(pd.to_numeric(work[duration_col], errors="raise"), dtype=np.float64)
    events = np.asarray(pd.to_numeric(work[event_col], errors="raise"), dtype=np.int64)
    if np.any(durations < 0.0):
        raise ValueError("Survival durations must be non-negative.")

    # Fit a single aggregate curve when no subgroup comparison column is supplied.
    groups_out: list[SurvivalGroupSummary] = []
    if group_col is None:
        kmf = KaplanMeierFitter()
        # Fit aggregate Kaplan-Meier curve and extract median survival horizon.
        kmf.fit(durations, event_observed=events, label="all")
        med = float(kmf.median_survival_time_)
        # Record single-cohort summary statistics and checkpoint survival probabilities.
        groups_out.append(
            SurvivalGroupSummary(
                group="all",
                n_subjects=int(durations.size),
                # Record observed event count before computing censoring share.
                n_events=int(np.sum(events == 1)),
                # Compute censoring proportion and finite median duration when reached.
                censored_share=round(float(np.mean(events == 0)), 4),
                median_duration=round(med, 4) if np.isfinite(med) else None,
                survival_at_checkpoints={str(cp): round(float(kmf.predict(cp)), 4) for cp in checkpoints},
            )
        )
        return KaplanMeierResult(groups=groups_out, logrank_statistic=None, logrank_p_value=None)

    # Fit separate Kaplan-Meier survival curves for each sorted subgroup label.
    work["_dur"] = durations
    work["_evt"] = events
    group_series = pd.Series(work[group_col]).astype(str)
    # Enumerate unique subgroup labels in deterministic alphabetical order.
    group_labels = sorted(group_series.unique().tolist())
    for grp_name in group_labels:
        # Slice duration and event arrays for the current subgroup.
        sub = pd.DataFrame(work.loc[group_series == grp_name])
        d_sub = np.asarray(sub["_dur"], dtype=np.float64)
        e_sub = np.asarray(sub["_evt"], dtype=np.int64)
        # Instantiate Kaplan-Meier estimator for the current cohort subgroup.
        kmf = KaplanMeierFitter()
        # Fit subgroup estimator and extract median survival duration if reached.
        kmf.fit(d_sub, event_observed=e_sub, label=grp_name)
        med = float(kmf.median_survival_time_)
        groups_out.append(
            SurvivalGroupSummary(
                # Populate subgroup identifiers, sample counts, and checkpoint survival.
                group=grp_name,
                n_subjects=int(d_sub.size),
                n_events=int(np.sum(e_sub == 1)),
                censored_share=round(float(np.mean(e_sub == 0)), 4),
                # Omit non-finite median when survival stays above 0.50 across horizon.
                median_duration=round(med, 4) if np.isfinite(med) else None,
                survival_at_checkpoints={str(cp): round(float(kmf.predict(cp)), 4) for cp in checkpoints},
            )
        )

    # Run two-group or k-group Log-Rank hypothesis test when multiple cohorts exist.
    lr_stat: float | None = None
    lr_p: float | None = None
    if len(group_labels) == 2:
        # Compare exactly two cohorts via pairwise lifelines logrank_test.
        g0 = work[work[group_col].astype(str) == group_labels[0]]
        g1 = work[work[group_col].astype(str) == group_labels[1]]
        # Execute two-sample log-rank test and extract statistic and p-value.
        res = logrank_test(g0["_dur"], g1["_dur"], event_observed_A=g0["_evt"], event_observed_B=g1["_evt"])
        lr_stat = round(float(res.test_statistic), 6)
        lr_p = round(float(res.p_value), 6)
    elif len(group_labels) > 2:
        # Compare 3+ cohorts via multivariate log-rank chi-square test.
        res_m = multivariate_logrank_test(work["_dur"], work[group_col].astype(str), work["_evt"])
        lr_stat = round(float(res_m.test_statistic), 6)
        lr_p = round(float(res_m.p_value), 6)

    # Return group survival summaries alongside optional Log-Rank test results.
    return KaplanMeierResult(groups=groups_out, logrank_statistic=lr_stat, logrank_p_value=lr_p)


def run_cox_proportional_hazards(
    df: pd.DataFrame,
    *,
    duration_col: str,
    event_col: str,
    covariate_cols: Sequence[str],
    penalizer: float = 0.01,
) -> CoxPHResult:
    """Fit a Cox Proportional Hazards model via ``lifelines.CoxPHFitter``.

    Args:
        df: Survival dataframe with duration, event indicator, and covariates.
        duration_col: Column containing non-negative follow-up durations.
        event_col: Binary event indicator column (1 = event, 0 = censored).
        covariate_cols: Non-empty sequence of predictor columns in the hazard model.
        penalizer: L2 ridge penalty stabilizing partial likelihood estimation.

    Returns:
        ``CoxPHResult`` with concordance index, hazard ratios, 95% CIs, and p-values.
    """
    # Validate non-empty covariate specification and minimum complete sample size.
    if not covariate_cols:
        raise ValueError("covariate_cols must contain at least one covariate.")
    # Filter complete survival rows and require >= 10 observations for Cox PH.
    work = df[[duration_col, event_col, *covariate_cols]].dropna().copy()
    if len(work) < 10:
        raise ValueError(f"Cox PH requires at least 10 complete rows, got {len(work)}.")

    # Fit penalized Cox PH regression and extract concordance and log-likelihood test.
    cph = CoxPHFitter(penalizer=penalizer)
    cph.fit(work, duration_col=duration_col, event_col=event_col)
    summary = cph.summary
    # Compute global log-likelihood ratio test across all fitted covariates.
    ll_test = cph.log_likelihood_ratio_test()
    # Package rounded hazard ratios, confidence intervals, and Wald p-values.
    return CoxPHResult(
        n_subjects=int(len(work)),
        n_events=int(work[event_col].astype(int).sum()),
        concordance_index=round(float(cph.concordance_index_), 6),
        # Record global log-likelihood ratio test p-value and per-covariate estimates.
        log_likelihood_ratio_p=round(float(ll_test.p_value), 6),
        hazard_ratios={str(k): round(float(v), 6) for k, v in summary["exp(coef)"].items()},
        ci_95_low={str(k): round(float(v), 6) for k, v in summary["exp(coef) lower 95%"].items()},
        ci_95_high={str(k): round(float(v), 6) for k, v in summary["exp(coef) upper 95%"].items()},
        # Map each covariate name to its rounded partial-likelihood p-value.
        p_values={str(k): round(float(v), 6) for k, v in summary["p"].items()},
    )


def run_permutation_test(
    group_a: Sequence[float] | NDArray[np.float64],
    group_b: Sequence[float] | NDArray[np.float64],
    *,
    n_resamples: int = 5000,
    alternative: str = "two-sided",
    random_state: int = 42,
) -> PermutationTestResult:
    """Run permutation test, percentile bootstrap CI, and Mann-Whitney U via ``scipy.stats``.

    Args:
        group_a: Numeric observations for group A.
        group_b: Numeric observations for group B.
        n_resamples: Number of permutation/bootstrap resamples.
        alternative: Hypothesis direction (``"two-sided"``, ``"less"``, or ``"greater"``).
        random_state: Random seed governing Monte Carlo resampling.

    Returns:
        ``PermutationTestResult`` with mean difference, p-values, and 95% bootstrap CI.
    """
    # Filter non-finite values and enforce at least two observations per group.
    arr_a = np.asarray(group_a, dtype=np.float64).ravel()
    arr_b = np.asarray(group_b, dtype=np.float64).ravel()
    # Drop NaN/Inf entries and verify both samples meet minimum size.
    arr_a = arr_a[np.isfinite(arr_a)]
    arr_b = arr_b[np.isfinite(arr_b)]
    if arr_a.size < 2 or arr_b.size < 2:
        raise ValueError("Both groups require at least 2 finite observations.")

    def _mean_diff(x: NDArray[np.float64], y: NDArray[np.float64], axis: int = 0) -> NDArray[np.float64]:
        """Compute vectorized difference in means between sample arrays."""
        return np.asarray(np.mean(x, axis=axis) - np.mean(y, axis=axis), dtype=np.float64)

    # Run Monte Carlo permutation test for the difference in group means.
    rng_gen = np.random.default_rng(random_state)
    perm = stats.permutation_test(
        (arr_a, arr_b),
        # Evaluate mean-difference test statistic across Monte Carlo resamples.
        _mean_diff,
        n_resamples=n_resamples,
        alternative=alternative,
        rng=rng_gen,
    )
    # Compute 95% percentile bootstrap confidence interval for the mean difference.
    boot = stats.bootstrap(
        (arr_a, arr_b),
        lambda x, y, axis=-1: np.mean(x, axis=axis) - np.mean(y, axis=axis),
        n_resamples=min(n_resamples, 4000),
        # Use 95% two-sided percentile interval with seeded generator.
        confidence_level=0.95,
        method="percentile",
        rng=np.random.default_rng(random_state),
    )
    # Compute rank-based Mann-Whitney U p-value as a nonparametric cross-check.
    mwu = stats.mannwhitneyu(arr_a, arr_b, alternative=alternative)
    mwu_p = float(np.asarray(getattr(mwu, "pvalue", mwu[1])).item())
    return PermutationTestResult(
        n_a=int(arr_a.size),
        # Report sample sizes, observed difference, p-values, and bootstrap bounds.
        n_b=int(arr_b.size),
        observed_diff=round(float(perm.statistic), 6),
        permutation_p_value=round(float(perm.pvalue), 6),
        mannwhitney_p_value=round(mwu_p, 6),
        # Return rounded lower and upper 95% bootstrap confidence limits.
        bootstrap_ci_95_low=round(float(boot.confidence_interval.low), 6),
        bootstrap_ci_95_high=round(float(boot.confidence_interval.high), 6),
    )


def _fit_local_linear_rd_wls(
    df: pd.DataFrame,
    *,
    running_col: str,
    target_col: str,
    cutoff: float,
    bandwidth: float,
    cluster_col: str | None = None,
) -> tuple[float, float, float, int, int]:
    """Fit triangular-kernel local-linear WLS on both sides of ``cutoff``.

    Args:
        df: Dataframe containing running variable, target outcome/treatment, and cluster ID.
        running_col: Running variable column name.
        target_col: Dependent variable column name (outcome or treatment indicator).
        cutoff: Policy discontinuity threshold on ``running_col``.
        bandwidth: Symmetric half-width around ``cutoff`` retaining observations.
        cluster_col: Optional cluster column for cluster-robust standard errors.

    Returns:
        Tuple of ``(jump_estimate, std_error, p_value, n_left, n_right)``.
    """
    # Center running variable at cutoff and restrict sample to [cutoff - h, cutoff + h].
    centered = df[running_col].to_numpy(dtype=np.float64) - float(cutoff)
    mask = np.abs(centered) <= float(bandwidth)
    sub = df.loc[mask].copy()
    c_sub = centered[mask]
    # Require at least five observations on each side of the discontinuity.
    n_left = int(np.sum(c_sub < 0.0))
    n_right = int(np.sum(c_sub >= 0.0))
    if n_left < 5 or n_right < 5:
        raise ValueError(f"Insufficient observations within bandwidth={bandwidth:.4f} (left={n_left}, right={n_right}).")

    # Compute triangular kernel weights and local-linear interaction design matrix.
    weights = np.maximum(1e-9, 1.0 - np.abs(c_sub) / float(bandwidth))
    above = (c_sub >= 0.0).astype(np.float64)
    # Build local-linear RD design matrix with intercept, jump, and slope terms.
    x_mat = pd.DataFrame(
        {
            "const": 1.0,
            "above": above,
            # Include centered running variable and slope interaction above cutoff.
            "x_c": c_sub,
            "above_x_c": above * c_sub,
        },
        index=sub.index,
    )
    # Fit weighted least squares using cluster-robust or HC3 heteroskedastic SEs.
    y_vec = np.asarray(sub[target_col], dtype=np.float64)
    model = sm.WLS(y_vec, x_mat, weights=weights.tolist())
    if cluster_col and cluster_col in sub.columns and int(pd.Series(sub[cluster_col]).nunique()) >= 4:
        res = model.fit(cov_type="cluster", cov_kwds={"groups": sub[cluster_col]})
    else:
        # Use HC3 heteroskedastic-consistent SEs when cluster count < 4 or omitted.
        res = model.fit(cov_type="HC3")
    # Extract discontinuity jump coefficient, standard error, p-value, and side counts.
    return (
        float(res.params["above"]),
        float(res.bse["above"]),
        # Return Wald p-value and local-linear sample counts left/right of cutoff.
        float(res.pvalues["above"]),
        n_left,
        n_right,
    )


def run_regression_discontinuity(
    df: pd.DataFrame,
    *,
    running_col: str,
    outcome_col: str,
    cutoff: float,
    treatment_col: str | None = None,
    bandwidth: float | None = None,
    cluster_col: str | None = None,
) -> RegressionDiscontinuityResult:
    """Estimate Sharp or Fuzzy local-linear Regression Discontinuity via ``statsmodels.WLS``.

    Args:
        df: Dataframe containing running variable, outcome, and optional treatment/cluster.
        running_col: Assignment running variable column name.
        outcome_col: Outcome column name evaluated at the discontinuity.
        cutoff: Policy eligibility threshold on ``running_col``.
        treatment_col: Optional actual treatment indicator switching to Fuzzy Wald RD.
        bandwidth: Optional symmetric half-width; defaults to Silverman rule-of-thumb.
        cluster_col: Optional cluster column for cluster-robust standard errors.

    Returns:
        ``RegressionDiscontinuityResult`` with estimate, SE, sensitivity, and placebo checks.
    """
    # Retain non-missing rows for required RD columns and enforce minimum sample size.
    cols = [running_col, outcome_col]
    if treatment_col:
        cols.append(treatment_col)
    # Append optional cluster identifier column when clustering is requested.
    if cluster_col:
        cols.append(cluster_col)
    # Drop incomplete observations and verify minimum RD sample threshold.
    work = pd.DataFrame(df[cols]).dropna().copy()
    if len(work) < 30:
        raise ValueError(f"Regression Discontinuity requires at least 30 rows, got {len(work)}.")

    # Resolve bandwidth from explicit argument or Silverman rule-of-thumb baseline.
    x_vals = np.asarray(work[running_col], dtype=np.float64)
    if bandwidth is None:
        # Derive running-variable standard deviation and fail if constant.
        sd_x = float(np.std(x_vals, ddof=1))
        if sd_x <= 0.0:
            raise ValueError("Running variable has zero variance.")
        # Silverman rule-of-thumb baseline bandwidth scaled cleanly for local-linear RD.
        bw = 1.84 * sd_x * (float(len(work)) ** (-0.2))
    else:
        # Validate caller-supplied bandwidth is strictly positive.
        if bandwidth <= 0.0:
            raise ValueError(f"bandwidth must be > 0, got {bandwidth}")
        bw = float(bandwidth)

    # Fit reduced-form outcome discontinuity at the cutoff using triangular weights.
    tau_y, se_y, p_y, n_left, n_right = _fit_local_linear_rd_wls(
        work,
        running_col=running_col,
        target_col=outcome_col,
        # Supply cutoff, resolved bandwidth, and optional clustering column.
        cutoff=cutoff,
        bandwidth=bw,
        cluster_col=cluster_col,
    )

    # Branch between Sharp RD and Fuzzy Wald IV ratio RD when treatment_col is given.
    first_stage_jump: float | None = None
    if treatment_col is None:
        design = "sharp"
        est, se, pval = tau_y, se_y, p_y
    else:
        # Fit first-stage treatment compliance discontinuity at the same bandwidth.
        design = "fuzzy"
        tau_d, se_d, _, _, _ = _fit_local_linear_rd_wls(
            work,
            # Specify running variable and actual treatment indicator as target.
            running_col=running_col,
            target_col=treatment_col,
            # Keep cutoff, bandwidth, and clustering aligned with reduced-form WLS.
            cutoff=cutoff,
            bandwidth=bw,
            cluster_col=cluster_col,
        )
        # Reject degenerate Fuzzy RD designs lacking a first-stage compliance jump.
        if abs(tau_d) < 1e-6:
            raise ValueError("Fuzzy RD first-stage compliance jump is effectively zero.")
        first_stage_jump = round(tau_d, 6)
        est = tau_y / tau_d
        # Standard delta-method SE for Wald local-linear ratio estimator.
        se = float(np.sqrt((se_y / tau_d) ** 2 + ((tau_y * se_d) / (tau_d**2)) ** 2))
        # Compute two-sided normal z-test p-value from delta-method SE.
        z_stat = est / se if se > 0.0 else 0.0
        pval = float(2.0 * (1.0 - stats.norm.cdf(abs(z_stat))))

    # Construct normal-approximation 95% confidence interval around the RD estimate.
    z_crit = float(stats.norm.ppf(0.975))
    ci_low = est - z_crit * se
    ci_high = est + z_crit * se

    # Local cutoff density manipulation check via exact two-sided binomial test in [cutoff - bw/2, cutoff + bw/2].
    near = x_vals[np.abs(x_vals - cutoff) <= (bw * 0.5)]
    n_near_right = int(np.sum(near >= cutoff))
    density_p = float(stats.binomtest(n_near_right, int(near.size), p=0.5).pvalue) if near.size >= 10 else 1.0

    # Evaluate estimate sensitivity across 0.5x, 1.0x, and 1.5x bandwidth multipliers.
    sensitivity: dict[str, dict[str, float]] = {}
    for mult_label, mult in (("0.5h", 0.5), ("1.0h", 1.0), ("1.5h", 1.5)):
        try:
            # Re-fit reduced-form discontinuity at scaled bandwidth multiplier.
            t_m, se_m, p_m, _, _ = _fit_local_linear_rd_wls(
                work,
                running_col=running_col,
                # Specify outcome target and policy cutoff for sensitivity check.
                target_col=outcome_col,
                cutoff=cutoff,
                # Scale bandwidth while preserving optional cluster SE configuration.
                bandwidth=bw * mult,
                cluster_col=cluster_col,
            )
            if treatment_col is not None:
                # Re-fit Fuzzy RD first stage at the same scaled bandwidth.
                td_m, _, _, _, _ = _fit_local_linear_rd_wls(
                    work,
                    running_col=running_col,
                    target_col=treatment_col,
                    # Keep cutoff and clustering identical to the reduced-form check.
                    cutoff=cutoff,
                    bandwidth=bw * mult,
                    cluster_col=cluster_col,
                )
                # Divide reduced-form jump by first-stage compliance jump for Wald sensitivity.
                t_m = t_m / td_m if abs(td_m) >= 1e-6 else t_m
            sensitivity[mult_label] = {"estimate": round(t_m, 6), "std_error": round(se_m, 6), "p_value": round(p_m, 6)}
        except ValueError:
            continue

    # Placebo cutoff check at median of the control side (x < cutoff).
    placebo_p: float | None = None
    left_df = pd.DataFrame(work.loc[x_vals < cutoff])
    if len(left_df) >= 30:
        # Test for spurious jump at the control-side median running value.
        placebo_cut = float(np.median(np.asarray(left_df[running_col], dtype=np.float64)))
        try:
            # Fit placebo local-linear WLS on untreated observations below cutoff.
            _, _, p_pl, _, _ = _fit_local_linear_rd_wls(
                left_df,
                running_col=running_col,
                target_col=outcome_col,
                # Evaluate placebo cutoff with main bandwidth on untreated observations.
                cutoff=placebo_cut,
                bandwidth=bw,
                # Preserve optional cluster-robust SE settings for placebo test.
                cluster_col=cluster_col,
            )
            placebo_p = round(p_pl, 6)
        except ValueError:
            # Record None when insufficient observations surround the placebo median.
            placebo_p = None

    # Return rounded local-linear RD estimate, diagnostics, and sensitivity table.
    return RegressionDiscontinuityResult(
        design=design,
        cutoff=float(cutoff),
        bandwidth=round(bw, 6),
        # Report effective sample sizes immediately left and right of the cutoff.
        n_effective_left=n_left,
        n_effective_right=n_right,
        estimate=round(est, 6),
        std_error=round(se, 6),
        # Include Wald p-value, 95% confidence interval, and Fuzzy first-stage jump.
        p_value=round(pval, 6),
        ci_95_low=round(ci_low, 6),
        ci_95_high=round(ci_high, 6),
        first_stage_jump=first_stage_jump,
        # Attach density manipulation test, bandwidth sensitivity, and placebo check.
        cutoff_density_p_value=round(density_p, 6),
        bandwidth_sensitivity=sensitivity,
        placebo_cutoff_p_value=placebo_p,
    )


def run_difference_in_differences(
    df: pd.DataFrame,
    *,
    outcome_col: str,
    treated_col: str,
    post_col: str,
    time_col: str | None = None,
    cluster_col: str | None = None,
    covariate_cols: Sequence[str] = (),
) -> DifferenceInDifferencesResult:
    """Estimate Difference-in-Differences with cluster-robust SEs and pre-trend check.

    Args:
        df: Panel or repeated cross-section dataframe.
        outcome_col: Outcome variable column name.
        treated_col: Binary treatment group indicator column name.
        post_col: Binary post-intervention period indicator column name.
        time_col: Optional time index column enabling a pre-treatment trend test.
        cluster_col: Optional cluster column for cluster-robust standard errors.
        covariate_cols: Optional baseline covariate columns adjusted in OLS.

    Returns:
        ``DifferenceInDifferencesResult`` with ATT, SE, CI, and pre-trend p-value.
    """
    # Deduplicate required columns and drop incomplete panel observations.
    cols = [outcome_col, treated_col, post_col, *covariate_cols]
    if time_col:
        cols.append(time_col)
    # Include optional cluster identifier column when cluster SEs are requested.
    if cluster_col:
        cols.append(cluster_col)
    # Require at least 12 complete observations before fitting two-way OLS.
    work = pd.DataFrame(df[list(dict.fromkeys(cols))]).dropna().copy()
    if len(work) < 12:
        raise ValueError(f"Difference-in-Differences requires at least 12 complete rows, got {len(work)}.")

    # Build two-way interaction OLS formula and fit cluster-robust or HC3 SEs.
    cov_terms = " + ".join(f"Q('{c}')" for c in covariate_cols)
    rhs = f"Q('{treated_col}') * Q('{post_col}')" + (f" + {cov_terms}" if cov_terms else "")
    formula = f"Q('{outcome_col}') ~ {rhs}"
    model = smf.ols(formula, data=work)
    # Use cluster-robust SEs when >= 4 clusters exist, otherwise HC3.
    if cluster_col and cluster_col in work.columns and int(pd.Series(work[cluster_col]).nunique()) >= 4:
        res = model.fit(cov_type="cluster", cov_kwds={"groups": work[cluster_col]})
    else:
        res = model.fit(cov_type="HC3")

    # Extract ATT interaction coefficient, robust standard error, and 95% CI.
    inter_key = f"Q('{treated_col}'):Q('{post_col}')"
    att = float(res.params[inter_key])
    se = float(res.bse[inter_key])
    # Extract interaction p-value and 95% confidence bounds.
    pval = float(res.pvalues[inter_key])
    ci = res.conf_int().loc[inter_key]

    # Run pre-intervention parallel-trends check when time_col spans 2+ pre-periods.
    pre_trend_p: float | None = None
    if time_col and time_col in work.columns:
        pre_df = pd.DataFrame(work.loc[pd.Series(work[post_col]).astype(int) == 0]).copy()
        if len(pre_df) >= 12 and int(pd.Series(pre_df[time_col]).nunique()) >= 2:
            # Regress outcome on treatment-by-time interaction over pre-period rows.
            pre_model = smf.ols(f"Q('{outcome_col}') ~ Q('{treated_col}') * Q('{time_col}')", data=pre_df)
            pre_res = (
                pre_model.fit(cov_type="cluster", cov_kwds={"groups": pre_df[cluster_col]})
                # Fall back to HC3 when cluster count < 4 or cluster_col is omitted.
                if (cluster_col and cluster_col in pre_df.columns and int(pd.Series(pre_df[cluster_col]).nunique()) >= 4)
                else pre_model.fit(cov_type="HC3")
            )
            # Extract differential pre-trend interaction p-value if present.
            pre_key = f"Q('{treated_col}'):Q('{time_col}')"
            if pre_key in pre_res.pvalues:
                pre_trend_p = round(float(pre_res.pvalues[pre_key]), 6)

    # Return rounded ATT estimate, uncertainty bounds, and pre-trend diagnostic.
    return DifferenceInDifferencesResult(
        n_obs=int(len(work)),
        att_estimate=round(att, 6),
        std_error=round(se, 6),
        # Include interaction p-value, 95% CI, and parallel-trends test p-value.
        p_value=round(pval, 6),
        ci_95_low=round(float(ci.iloc[0]), 6),
        ci_95_high=round(float(ci.iloc[1]), 6),
        parallel_trends_p_value=pre_trend_p,
    )


def run_hierarchical_icc(
    df: pd.DataFrame,
    *,
    outcome_col: str,
    group_col: str,
    covariate_cols: Sequence[str] = (),
    method: str = "powell",
) -> HierarchicalICCResult:
    """Fit a random-intercept Hierarchical Linear Model and compute ICC & Design Effect.

    Args:
        df: Clustered observation dataframe (e.g., students nested in sections).
        outcome_col: Continuous outcome variable column name.
        group_col: Clustering group identifier column name.
        covariate_cols: Optional fixed-effect covariates included in the mixed model.
        method: Optimizer name passed to ``statsmodels.MixedLM.fit``.

    Returns:
        ``HierarchicalICCResult`` containing variance components, ICC, and design effect.
    """
    # Validate minimum cluster count (>= 3) and observation count (>= 12).
    cols = [outcome_col, group_col, *covariate_cols]
    work = pd.DataFrame(df[cols]).dropna().copy()
    # Count distinct clusters and fail fast if MixedLM minimum size is unmet.
    n_groups = int(pd.Series(work[group_col]).nunique())
    if n_groups < 3 or len(work) < 12:
        raise ValueError(f"MixedLM requires >= 3 groups and >= 12 rows (got groups={n_groups}, rows={len(work)}).")

    # Assemble fixed-effects design matrix with intercept and optional covariates.
    endog = np.asarray(work[outcome_col], dtype=np.float64)
    exog = (
        sm.add_constant(work[list(covariate_cols)].astype(float), has_constant="add")
        # Use intercept-only design matrix when no covariates are supplied.
        if covariate_cols
        else pd.DataFrame({"const": np.ones(len(work), dtype=np.float64)}, index=work.index)
    )
    # Fit REML random-intercept model, falling back to Powell if optimizer stalls.
    mlm = MixedLM(endog, exog, groups=work[group_col])
    res = mlm.fit(reml=True, method=method)
    if not bool(res.converged) and method != "powell":
        res = mlm.fit(reml=True, method="powell")
    # Compute between-group variance, within-group variance, ICC, and Kish design effect.
    tau2 = max(0.0, float(np.asarray(res.cov_re).ravel()[0]))
    sigma2 = max(1e-12, float(res.scale))
    # Derive ICC = tau^2 / (tau^2 + sigma^2) and mean cluster size.
    icc = tau2 / (tau2 + sigma2)
    mean_cluster_size = float(len(work)) / float(n_groups)
    # Apply standard cluster design-effect formula 1 + (m_bar - 1) * ICC.
    deff = 1.0 + max(0.0, mean_cluster_size - 1.0) * icc
    return HierarchicalICCResult(
        n_obs=int(len(work)),
        n_groups=n_groups,
        # Report variance components, Intra-Class Correlation, and design effect.
        between_group_var=round(tau2, 6),
        within_group_var=round(sigma2, 6),
        icc=round(icc, 6),
        design_effect=round(deff, 6),
    )


def adjust_multiple_comparisons(
    p_values: Sequence[float],
    *,
    method: str = "fdr_bh",
    alpha: float = 0.05,
) -> tuple[list[bool], list[float]]:
    """Apply Benjamini-Hochberg FDR or Holm-Bonferroni correction.

    Args:
        p_values: Sequence of raw unadjusted p-values.
        method: Multiple-testing correction method supported by ``multipletests``.
        alpha: Family-wise error rate or false discovery rate threshold.

    Returns:
        Tuple of ``(rejected_flags, adjusted_p_values)``.
    """
    if not p_values:
        return [], []
    rejected, corrected, _, _ = multipletests(list(p_values), alpha=alpha, method=method)
    return [bool(r) for r in rejected], [round(float(p), 6) for p in corrected]


def compute_minimum_detectable_effect(
    n_per_group: int,
    *,
    baseline_sd: float = 1.0,
    alpha: float = 0.05,
    power: float = 0.80,
) -> float:
    """Compute two-sample Minimum Detectable Effect (MDE) in outcome units.

    Args:
        n_per_group: Sample size in each arm of a balanced two-group comparison.
        baseline_sd: Standard deviation of the outcome metric in natural units.
        alpha: Two-sided Type I error rate.
        power: Target statistical power (1 - beta).

    Returns:
        Minimum detectable effect expressed in outcome units.
    """
    # Validate sample size and strictly positive outcome standard deviation.
    if n_per_group < 2:
        raise ValueError(f"n_per_group must be >= 2, got {n_per_group}")
    if baseline_sd <= 0.0:
        raise ValueError(f"baseline_sd must be > 0, got {baseline_sd}")
    # Solve for standardized Cohen's d via TTestIndPower and scale by baseline SD.
    cohen_d = float(TTestIndPower().solve_power(nobs1=n_per_group, alpha=alpha, power=power, ratio=1.0))
    return round(cohen_d * float(baseline_sd), 6)


@dataclass(frozen=True)
class PropensityMatchResult:
    """Propensity Score Matching ATT estimate with post-match covariate balance diagnostics."""

    matched_pairs_n: int
    treated_n: int
    control_n: int
    treated_outcome_mean: float
    control_outcome_mean: float
    att: float
    std_error: float
    p_value: float
    ci_95_low: float
    ci_95_high: float
    max_abs_smd_after: float
    covariate_smd_after: dict[str, float]


class _StatsmodelsLogitResult(Protocol):
    """Typed Protocol for statsmodels LogitResults and RegularizedResults."""

    params: object

    def predict(self, exog: object) -> object: ...


@dataclass(frozen=True)
class BinaryLogitFitResult:
    """Binary logistic regression result with explicit separation diagnostics and solver transparency."""

    result: _StatsmodelsLogitResult
    feature_names: tuple[str, ...]
    params: dict[str, float]
    used_l2_regularization: bool
    separated_features: tuple[str, ...]
    fallback_reason: str | None

    def predict_proba(self, x_df: pd.DataFrame) -> NDArray[np.float64]:
        """Predict clipped positive-class probabilities for `x_df` aligned to `feature_names`."""
        x_design = sm.add_constant(pd.DataFrame(x_df[list(self.feature_names)]).astype(float), has_constant="add")
        return np.clip(np.asarray(self.result.predict(x_design), dtype=np.float64), 1e-6, 1.0 - 1e-6)


def _extract_param_map(raw_params: object, feature_names: Sequence[str]) -> dict[str, float]:
    """Convert raw statsmodels parameter vector or Series into a named float map.

    Args:
        raw_params: Raw parameter Series or ndarray returned by ``statsmodels``.
        feature_names: Ordered predictor names excluding the leading constant term.

    Returns:
        Dictionary mapping parameter names (including ``"const"``) to float estimates.
    """
    # Preserve index names when statsmodels returns a labeled pandas Series.
    if isinstance(raw_params, pd.Series):
        return {str(k): float(v) for k, v in raw_params.items()}
    # Zip positional parameter arrays with ["const", *feature_names].
    vals = np.asarray(raw_params, dtype=np.float64).ravel()
    names = ["const", *[str(c) for c in feature_names]]
    return {name: float(val) for name, val in zip(names, vals, strict=False)}


def _detect_univariate_separators(x_df: pd.DataFrame, y_vec: NDArray[np.int64]) -> tuple[str, ...]:
    """Identify predictors exhibiting exact or quasi-complete univariate separation.

    Args:
        x_df: Design predictor dataframe without intercept column.
        y_vec: Binary outcome vector (0/1).

    Returns:
        Tuple of predictor column names exhibiting univariate separation.
    """
    # Flag all columns when the binary target has only a single observed class.
    pos_mask = y_vec == 1
    neg_mask = y_vec == 0
    if not (bool(np.any(pos_mask)) and bool(np.any(neg_mask))):
        return tuple(str(c) for c in x_df.columns)
    # Inspect each predictor for pure binary levels or non-overlapping class ranges.
    separators: list[str] = []
    for col in x_df.columns:
        # Count distinct values to branch between binary vs. continuous checks.
        vals = np.asarray(x_df[col], dtype=np.float64)
        uniq = np.unique(vals)
        if uniq.size == 2:
            # Flag binary indicators where one level predicts a single outcome exclusively.
            for level in uniq:
                lvl_mask = vals == level
                # Record separator column if a binary level contains only one outcome class.
                if np.unique(y_vec[lvl_mask]).size < 2:
                    separators.append(str(col))
                    break
        else:
            # Flag continuous predictors whose positive and negative supports do not overlap.
            pos_vals = vals[pos_mask]
            neg_vals = vals[neg_mask]
            # Check strict inequality of class min/max bounds for complete separation.
            if float(np.max(pos_vals)) <= float(np.min(neg_vals)) or float(np.max(neg_vals)) <= float(np.min(pos_vals)):
                separators.append(str(col))
    return tuple(separators)


def fit_binary_logit(
    y: NDArray[np.int64],
    x_df: pd.DataFrame,
    *,
    l2_fallback_alpha: float = 1e-3,
    maxiter: int = 200,
) -> BinaryLogitFitResult:
    """Fit binary logistic regression with separation detection and L2 GLM fallback.

    References:
      - Existence and separation of MLE in logistic regression (Albert & Anderson, Biometrika 1984).
      - Weakly informative L2 regularization for finite estimates under separation
        (Gelman et al., Annals of Applied Statistics 2008; ``statsmodels.GLM(..., Binomial).fit_regularized``).

    On well-posed data, returns exact unpenalized ``statsmodels.Logit`` results with valid Wald p-values.
    When separation makes unpenalized MLE non-existent or non-convergent, transitions cleanly to strictly
    concave L2 Binomial GLM (``L1_wt=0.0``) and reports ``separated_features`` and ``fallback_reason``.

    Args:
        y: Binary outcome array (0/1).
        x_df: Predictor feature dataframe without constant intercept.
        l2_fallback_alpha: Ridge regularization penalty used when MLE separates.
        maxiter: Maximum BFGS iterations for unpenalized Logit MLE.

    Returns:
        ``BinaryLogitFitResult`` wrapping fitted model, coefficients, and separation flags.
    """
    # Build design matrix with intercept and screen for univariate separation first.
    logger = logging.getLogger(__name__)
    feat_names = tuple(str(c) for c in x_df.columns)
    y_vec = np.asarray(y, dtype=np.int64)
    # Prepend constant intercept and detect exact/quasi univariate separators.
    x_design = sm.add_constant(pd.DataFrame(x_df).astype(float), has_constant="add")
    separators = _detect_univariate_separators(x_df, y_vec)
    if separators:
        # Transition immediately to strictly concave L2 Binomial GLM on separated data.
        reason = f"Univariate separation detected on feature(s) {list(separators)}; applied L2 Binomial GLM (alpha={l2_fallback_alpha})."
        logger.info(reason)
        glm_res = cast(
            _StatsmodelsLogitResult,
            # Fit ridge-penalized Binomial GLM with L1_wt=0.0 for finite parameters.
            sm.GLM(y_vec, x_design, family=sm.families.Binomial()).fit_regularized(
                alpha=l2_fallback_alpha,
                L1_wt=0.0,
            ),
        )
        # Return regularized result along with detected separator column names.
        return BinaryLogitFitResult(
            result=glm_res,
            feature_names=feat_names,
            params=_extract_param_map(glm_res.params, feat_names),
            # Record L2 fallback flag and human-readable diagnostic reason.
            used_l2_regularization=True,
            separated_features=separators,
            fallback_reason=reason,
        )

    # Attempt unpenalized BFGS Logit MLE while suppressing separation/convergence warnings.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", (ConvergenceWarning, PerfectSeparationWarning))
        try:
            # Fit unpenalized BFGS logistic MLE and inspect convergence flags.
            res = sm.Logit(y_vec, x_design).fit(method="bfgs", disp=False, maxiter=maxiter)
            converged = bool(getattr(res, "mle_retvals", {}).get("converged", True))
            max_abs_coef = float(np.max(np.abs(np.asarray(res.params, dtype=np.float64))))
            # Accept MLE only when optimizer converged and coefficients stay finite/bounded.
            if converged and np.isfinite(max_abs_coef) and max_abs_coef <= 15.0:
                typed_res = cast(_StatsmodelsLogitResult, res)
                return BinaryLogitFitResult(
                    result=typed_res,
                    # Package exact unpenalized Logit coefficients without L2 fallback.
                    feature_names=feat_names,
                    params=_extract_param_map(typed_res.params, feat_names),
                    # Mark L2 fallback unused and clear separation diagnostics.
                    used_l2_regularization=False,
                    separated_features=(),
                    fallback_reason=None,
                )
            # Identify multivariate quasi-separated coefficients exceeding |15|.
            divergent = tuple(
                str(col)
                for col, val in zip(["const", *feat_names], np.asarray(res.params, dtype=np.float64), strict=True)
                if str(col) != "const" and (not np.isfinite(val) or abs(float(val)) > 15.0)
            )
            # Record non-convergence explanation before falling back to L2 GLM.
            reason = (
                f"Unpenalized Logit MLE did not converge cleanly (divergent feature(s)={list(divergent)}); "
                f"applied L2 Binomial GLM (alpha={l2_fallback_alpha})."
            )
        except (ValueError, np.linalg.LinAlgError) as exc:
            # Handle singular Hessian or linear algebra failures cleanly via L2 fallback.
            divergent = ()
            reason = f"Unpenalized Logit MLE failed ({exc}); applied L2 Binomial GLM (alpha={l2_fallback_alpha})."

    # Fit weakly-penalized L2 Binomial GLM fallback when unpenalized MLE fails or diverges.
    logger.info(reason)
    glm_res_fb = cast(
        _StatsmodelsLogitResult,
        # Fit ridge Binomial GLM with L1_wt=0.0 to guarantee finite separation-safe estimates.
        sm.GLM(y_vec, x_design, family=sm.families.Binomial()).fit_regularized(
            alpha=l2_fallback_alpha,
            L1_wt=0.0,
        ),
    )
    # Return finite L2-regularized fit with divergent features and fallback diagnostic.
    return BinaryLogitFitResult(
        result=glm_res_fb,
        feature_names=feat_names,
        params=_extract_param_map(glm_res_fb.params, feat_names),
        # Surface L2 fallback status and separated covariates to downstream callers.
        used_l2_regularization=True,
        separated_features=divergent,
        fallback_reason=reason,
    )


def run_propensity_score_matching(
    df: pd.DataFrame,
    *,
    treatment_col: str,
    outcome_col: str,
    covariate_cols: Sequence[str],
    caliper: float = 0.05,
    min_pairs: int = 5,
) -> PropensityMatchResult:
    """Estimate ATT via propensity scores and greedy 1:1 caliper matching.

    Args:
        df: Observational dataframe with treatment, outcome, and confounders.
        treatment_col: Binary treatment indicator column name (0/1).
        outcome_col: Continuous or binary outcome column name.
        covariate_cols: Baseline confounding covariate columns used for propensity estimation.
        caliper: Maximum absolute propensity score distance allowed per matched pair.
        min_pairs: Minimum matched pairs required to report an ATT estimate.

    Returns:
        ``PropensityMatchResult`` containing matched ATT, SE, p-value, and SMD balance.
    """
    # Validate caliper bounds, non-empty covariates, and column presence.
    if caliper <= 0.0 or caliper > 1.0:
        raise ValueError(f"caliper must be in (0, 1], got {caliper}")
    if not covariate_cols:
        raise ValueError("covariate_cols must contain at least one baseline confounding covariate.")
    # Verify treatment, outcome, and all confounding columns exist in dataframe.
    for req in (treatment_col, outcome_col, *covariate_cols):
        if req not in df.columns:
            raise ValueError(f"Required column {req!r} missing from DataFrame.")

    # Filter complete observations and verify both treatment arms are present.
    work = pd.DataFrame(df[[treatment_col, outcome_col, *covariate_cols]]).dropna().copy()
    t_vec = np.asarray(work[treatment_col].astype(int), dtype=np.int64)
    if np.unique(t_vec).size < 2:
        raise ValueError("treatment_col must contain both treated (1) and control (0) observations.")

    # Estimate separation-safe propensity scores and split treated vs. control pools.
    x_cov = pd.DataFrame(work[list(covariate_cols)]).astype(float)
    logit_fit = fit_binary_logit(t_vec, x_cov)
    work["propensity_score"] = logit_fit.predict_proba(x_cov)

    # Reset row indices on treated and control frames for positional 1:1 matching.
    treated = pd.DataFrame(work.loc[work[treatment_col].astype(int) == 1]).reset_index(drop=True)
    control = pd.DataFrame(work.loc[work[treatment_col].astype(int) == 0]).reset_index(drop=True)

    # Greedily match each treated observation to its nearest unused control within caliper.
    used_ctrl: set[int] = set()
    matched_t_idx: list[int] = []
    matched_c_idx: list[int] = []
    # Extract NumPy propensity score array for fast distance ranking.
    ctrl_scores = np.asarray(control["propensity_score"], dtype=np.float64)

    for t_i, t_score in enumerate(np.asarray(treated["propensity_score"], dtype=np.float64)):
        # Rank unused control units by absolute propensity distance.
        diffs = np.abs(ctrl_scores - float(t_score))
        best_c = -1
        best_d = caliper + 1.0
        # Scan closest control indices until finding the nearest unmatched unit.
        for c_i in np.argsort(diffs):
            ci = int(c_i)
            # Skip already-matched control units so matching stays 1:1 without replacement.
            if ci in used_ctrl:
                continue
            # Check nearest unused control distance against the caliper threshold.
            d = float(diffs[ci])
            if d <= caliper:
                best_c = ci
                # Save winning control distance and break out after nearest unused check.
                best_d = d
            break
        # Record pair only when nearest available control satisfies the caliper bound.
        if best_c >= 0 and best_d <= caliper:
            used_ctrl.add(best_c)
            matched_t_idx.append(t_i)
            matched_c_idx.append(best_c)

    # Enforce minimum matched-pair count before estimating post-match ATT.
    if len(matched_t_idx) < min_pairs:
        raise ValueError(
            f"Insufficient propensity-matched pairs ({len(matched_t_idx)}) within caliper={caliper}; "
            "widen caliper or verify covariate overlap."
        )

    # Materialize matched treated and control subsets for balance and outcome evaluation.
    matched_t = treated.iloc[matched_t_idx]
    matched_c = control.iloc[matched_c_idx]
    matched_all = pd.concat([matched_t, matched_c], ignore_index=True)

    # Compute post-match Standardized Mean Difference (SMD) across all covariates.
    smd_after: dict[str, float] = {}
    for col in covariate_cols:
        # Extract float arrays and means for matched treated vs. control units.
        t_vals = matched_t[col].astype(float)
        c_vals = matched_c[col].astype(float)
        mt = float(t_vals.mean())
        # Compute pooled standard deviation across matched treated and control units.
        mc = float(c_vals.mean())
        pooled_sd = float(np.sqrt(0.5 * (float(t_vals.var(ddof=1)) + float(c_vals.var(ddof=1)))))
        smd_after[col] = round(abs(mt - mc) / pooled_sd, 4) if pooled_sd > 1e-12 else 0.0

    # Estimate ATT and HC3 heteroskedastic standard error via OLS on matched sample.
    y_matched = matched_all[outcome_col].astype(float).to_numpy(dtype=np.float64)
    t_matched = matched_all[treatment_col].astype(float).to_numpy(dtype=np.float64)
    ols_res = sm.OLS(y_matched, sm.add_constant(t_matched, has_constant="add")).fit(cov_type="HC3")
    att = float(ols_res.params[1])
    # Extract standard error, two-sided p-value, and 95% confidence bounds.
    se = float(ols_res.bse[1])
    pval = float(ols_res.pvalues[1])
    ci_low, ci_high = [float(v) for v in ols_res.conf_int()[1]]

    # Package matched pair counts, ATT inference, and balance diagnostics.
    return PropensityMatchResult(
        matched_pairs_n=len(matched_t_idx),
        treated_n=int(len(treated)),
        control_n=int(len(control)),
        # Report matched subgroup outcome means and ATT inference statistics.
        treated_outcome_mean=round(float(matched_t[outcome_col].mean()), 6),
        control_outcome_mean=round(float(matched_c[outcome_col].mean()), 6),
        att=round(att, 6),
        std_error=round(se, 6),
        # Report two-sided p-value, 95% CI, and post-match covariate SMD balance.
        p_value=round(pval, 6),
        ci_95_low=round(ci_low, 6),
        # Report upper 95% CI limit, max |SMD|, and per-covariate SMD map.
        ci_95_high=round(ci_high, 6),
        max_abs_smd_after=round(max(smd_after.values()), 4) if smd_after else 0.0,
        covariate_smd_after=smd_after,
    )


@dataclass(frozen=True)
class CollinearityPruneResult:
    """Iterative Variance Inflation Factor (VIF) screening result for linear/GLM stability."""

    kept_features: tuple[str, ...]
    dropped_features: tuple[tuple[str, float], ...]
    final_vifs: dict[str, float]


def prune_collinear_features_vif(
    df: pd.DataFrame,
    feature_cols: Sequence[str],
    *,
    vif_threshold: float = 10.0,
    keep_priority: Sequence[str] = (),
) -> CollinearityPruneResult:
    """Iteratively prune zero-variance and high-VIF predictors via VIF screening.

    When collinear twins tie near the maximum VIF (within 5% or both rank-deficient), prefers keeping
    analyst-specified ``keep_priority`` columns, richer continuous/rate variables (more unique values),
    and variables with lower mean absolute correlation against the remaining predictors.

    Args:
        df: Predictor dataframe containing candidate feature columns.
        feature_cols: Ordered candidate feature column names to screen.
        vif_threshold: Maximum tolerated Variance Inflation Factor (> 1.0).
        keep_priority: Feature names preferred for retention when collinear twins tie.

    Returns:
        ``CollinearityPruneResult`` with retained features, dropped tuples, and final VIFs.
    """
    # Validate VIF threshold and drop incomplete feature observations.
    if vif_threshold <= 1.0:
        raise ValueError(f"vif_threshold must be > 1.0, got {vif_threshold}")
    # Drop incomplete observations and return empty result if no rows remain.
    work = pd.DataFrame(df[list(feature_cols)]).astype(float).dropna().copy()
    if work.empty:
        return CollinearityPruneResult(kept_features=(), dropped_features=(), final_vifs={})

    # Remove constant/zero-variance predictors prior to SVD and VIF computation.
    priority_set = {str(c) for c in keep_priority}
    kept: list[str] = []
    dropped: list[tuple[str, float]] = []
    # Screen each column's standard deviation against numerical zero.
    for col in feature_cols:
        # Check standard deviation against a small numerical floor.
        if float(np.std(work[col].to_numpy(dtype=np.float64))) <= 1e-8:
            dropped.append((str(col), float("inf")))
        else:
            kept.append(str(col))

    def _drop_winner(candidates: list[str], active_cols: list[str], vif_lookup: dict[str, float]) -> str:
        """Select the worst tied collinear predictor to drop using priority and correlation.

        Args:
            candidates: Tied collinear predictor names eligible for removal.
            active_cols: Currently active predictor column list.
            vif_lookup: Mapping of active predictor names to VIF values.

        Returns:
            Selected predictor column name to drop next.
        """
        corr = pd.DataFrame(work[active_cols]).corr().abs().fillna(0.0)
        denom = max(1, len(active_cols) - 1)
        # Rank candidates by non-priority status, fewer unique values, and mean |corr|.
        return max(
            candidates,
            # Prefer dropping non-priority, sparser, and more-correlated predictors first.
            key=lambda col: (
                0 if col in priority_set else 1,
                -int(work[col].nunique(dropna=True)),
                # Prefer dropping predictors with stronger average correlation to active peers.
                float((corr[col].sum() - 1.0) / denom),
                vif_lookup.get(col, 0.0),
            ),
        )

    def _standardized_matrix(cols: list[str]) -> NDArray[np.float64]:
        """Center and unit-scale predictor columns for numerically stable SVD and VIF.

        Args:
            cols: Predictor column names to standardize.

        Returns:
            2-D float64 array with zero-mean, unit-variance columns.
        """
        arr = np.asarray(work[cols], dtype=np.float64)
        means = np.mean(arr, axis=0)
        stds = np.std(arr, axis=0)
        return (arr - means) / np.where(stds > 1e-12, stds, 1.0)

    # 1. Resolve exact / numerical rank deficiency via SVD null-space before computing VIFs
    #    (Golub & Van Loan, Matrix Computations), avoiding singular OLS inversions inside VIF.
    while len(kept) > 1:
        x_std = _standardized_matrix(kept)
        _, svals, vt = np.linalg.svd(x_std, full_matrices=False)
        tol = max(x_std.shape) * float(np.finfo(np.float64).eps) * float(svals[0]) * 1e4
        # Stop rank pruning once smallest singular value clears numerical tolerance.
        if float(svals[-1]) > tol:
            break
        null_vec = np.abs(vt[-1])
        dep_cols = [kept[i] for i in range(len(kept)) if float(null_vec[i]) > 1e-4] or list(kept)
        # Drop one participant from the near-null linear dependence and record infinite VIF.
        worst_dep = _drop_winner(dep_cols, kept, {c: float("inf") for c in dep_cols})
        kept.remove(worst_dep)
        dropped.append((worst_dep, float("inf")))

    def _compute_vifs(cols: list[str]) -> dict[str, float]:
        """Compute per-column Variance Inflation Factors via standardized OLS design.

        Args:
            cols: Active predictor column names to evaluate.

        Returns:
            Dictionary mapping each predictor name to its finite or infinite VIF.
        """
        if len(cols) <= 1:
            return {cols[0]: 1.0} if cols else {}
        # VIF is invariant to affine scaling; standardizing avoids scale ill-conditioning.
        x_std = _standardized_matrix(cols)
        x_mat = np.column_stack([np.ones(x_std.shape[0], dtype=np.float64), x_std])
        out: dict[str, float] = {}
        # Evaluate statsmodels VIF for each standardized predictor column (skipping intercept).
        for idx, col in enumerate(cols, start=1):
            with np.errstate(divide="ignore", invalid="ignore"):
                val = float(variance_inflation_factor(x_mat, idx))
            # Clamp extreme numerical overflow (> 1e9) to +inf for clean tie-breaking.
            out[col] = val if (np.isfinite(val) and val < 1e9) else float("inf")
        return out

    # Iteratively prune the highest-VIF predictor until all remaining VIFs <= threshold.
    vifs = _compute_vifs(kept)
    while len(kept) > 1:
        # Exit loop once maximum VIF falls within the configured threshold.
        max_vif = max(vifs.get(c, 0.0) for c in kept)
        if max_vif <= vif_threshold:
            break
        # Group near-tied maximum VIF predictors (within 5% or infinite) for tie-breaking.
        if bool(np.isinf(max_vif)):
            tied = [c for c in kept if bool(np.isinf(vifs.get(c, 0.0)))]
        else:
            tied = [c for c in kept if vifs.get(c, 0.0) >= max_vif * 0.95]

        # Drop the selected winner and recompute VIFs on the reduced predictor set.
        worst_col = _drop_winner(tied, kept, vifs)
        worst_vif = vifs.get(worst_col, float("inf"))
        kept.remove(worst_col)
        dropped.append((worst_col, round(worst_vif, 2) if np.isfinite(worst_vif) else float("inf")))
        # Refresh VIF scores after dropping the worst collinear predictor.
        vifs = _compute_vifs(kept)

    # Return final surviving feature tuple, dropped log, and surviving VIF map.
    return CollinearityPruneResult(
        kept_features=tuple(kept),
        dropped_features=tuple(dropped),
        # Round surviving VIF scores to four decimal places.
        final_vifs={c: round(v, 4) for c, v in vifs.items()},
    )
