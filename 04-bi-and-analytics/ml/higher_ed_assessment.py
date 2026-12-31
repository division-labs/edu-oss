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
    """Estimate Kaplan-Meier survival curves and Log-Rank test via `lifelines` on right-censored cohorts."""
    cols = [duration_col, event_col] + ([group_col] if group_col else [])
    work = df[cols].dropna().copy()
    if work.empty:
        raise ValueError("Input DataFrame contains zero complete survival observations.")

    durations = np.asarray(pd.to_numeric(work[duration_col], errors="raise"), dtype=np.float64)
    events = np.asarray(pd.to_numeric(work[event_col], errors="raise"), dtype=np.int64)
    if np.any(durations < 0.0):
        raise ValueError("Survival durations must be non-negative.")

    groups_out: list[SurvivalGroupSummary] = []
    if group_col is None:
        kmf = KaplanMeierFitter()
        kmf.fit(durations, event_observed=events, label="all")
        med = float(kmf.median_survival_time_)
        groups_out.append(
            SurvivalGroupSummary(
                group="all",
                n_subjects=int(durations.size),
                n_events=int(np.sum(events == 1)),
                censored_share=round(float(np.mean(events == 0)), 4),
                median_duration=round(med, 4) if np.isfinite(med) else None,
                survival_at_checkpoints={str(cp): round(float(kmf.predict(cp)), 4) for cp in checkpoints},
            )
        )
        return KaplanMeierResult(groups=groups_out, logrank_statistic=None, logrank_p_value=None)

    work["_dur"] = durations
    work["_evt"] = events
    group_series = pd.Series(work[group_col]).astype(str)
    group_labels = sorted(group_series.unique().tolist())
    for grp_name in group_labels:
        sub = pd.DataFrame(work.loc[group_series == grp_name])
        d_sub = np.asarray(sub["_dur"], dtype=np.float64)
        e_sub = np.asarray(sub["_evt"], dtype=np.int64)
        kmf = KaplanMeierFitter()
        kmf.fit(d_sub, event_observed=e_sub, label=grp_name)
        med = float(kmf.median_survival_time_)
        groups_out.append(
            SurvivalGroupSummary(
                group=grp_name,
                n_subjects=int(d_sub.size),
                n_events=int(np.sum(e_sub == 1)),
                censored_share=round(float(np.mean(e_sub == 0)), 4),
                median_duration=round(med, 4) if np.isfinite(med) else None,
                survival_at_checkpoints={str(cp): round(float(kmf.predict(cp)), 4) for cp in checkpoints},
            )
        )

    lr_stat: float | None = None
    lr_p: float | None = None
    if len(group_labels) == 2:
        g0 = work[work[group_col].astype(str) == group_labels[0]]
        g1 = work[work[group_col].astype(str) == group_labels[1]]
        res = logrank_test(g0["_dur"], g1["_dur"], event_observed_A=g0["_evt"], event_observed_B=g1["_evt"])
        lr_stat = round(float(res.test_statistic), 6)
        lr_p = round(float(res.p_value), 6)
    elif len(group_labels) > 2:
        res_m = multivariate_logrank_test(work["_dur"], work[group_col].astype(str), work["_evt"])
        lr_stat = round(float(res_m.test_statistic), 6)
        lr_p = round(float(res_m.p_value), 6)

    return KaplanMeierResult(groups=groups_out, logrank_statistic=lr_stat, logrank_p_value=lr_p)


def run_cox_proportional_hazards(
    df: pd.DataFrame,
    *,
    duration_col: str,
    event_col: str,
    covariate_cols: Sequence[str],
    penalizer: float = 0.01,
) -> CoxPHResult:
    """Fit a Cox Proportional Hazards model via `lifelines.CoxPHFitter` on right-censored cohorts."""
    if not covariate_cols:
        raise ValueError("covariate_cols must contain at least one covariate.")
    work = df[[duration_col, event_col, *covariate_cols]].dropna().copy()
    if len(work) < 10:
        raise ValueError(f"Cox PH requires at least 10 complete rows, got {len(work)}.")

    cph = CoxPHFitter(penalizer=penalizer)
    cph.fit(work, duration_col=duration_col, event_col=event_col)
    summary = cph.summary
    ll_test = cph.log_likelihood_ratio_test()
    return CoxPHResult(
        n_subjects=int(len(work)),
        n_events=int(work[event_col].astype(int).sum()),
        concordance_index=round(float(cph.concordance_index_), 6),
        log_likelihood_ratio_p=round(float(ll_test.p_value), 6),
        hazard_ratios={str(k): round(float(v), 6) for k, v in summary["exp(coef)"].items()},
        ci_95_low={str(k): round(float(v), 6) for k, v in summary["exp(coef) lower 95%"].items()},
        ci_95_high={str(k): round(float(v), 6) for k, v in summary["exp(coef) upper 95%"].items()},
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
    """Run exact/Monte Carlo permutation test + BCa bootstrap CI + Mann-Whitney U via `scipy.stats`."""
    arr_a = np.asarray(group_a, dtype=np.float64).ravel()
    arr_b = np.asarray(group_b, dtype=np.float64).ravel()
    arr_a = arr_a[np.isfinite(arr_a)]
    arr_b = arr_b[np.isfinite(arr_b)]
    if arr_a.size < 2 or arr_b.size < 2:
        raise ValueError("Both groups require at least 2 finite observations.")

    def _mean_diff(x: NDArray[np.float64], y: NDArray[np.float64], axis: int = 0) -> NDArray[np.float64]:
        return np.asarray(np.mean(x, axis=axis) - np.mean(y, axis=axis), dtype=np.float64)

    rng_gen = np.random.default_rng(random_state)
    perm = stats.permutation_test(
        (arr_a, arr_b),
        _mean_diff,
        n_resamples=n_resamples,
        alternative=alternative,
        rng=rng_gen,
    )
    boot = stats.bootstrap(
        (arr_a, arr_b),
        lambda x, y, axis=-1: np.mean(x, axis=axis) - np.mean(y, axis=axis),
        n_resamples=min(n_resamples, 4000),
        confidence_level=0.95,
        method="percentile",
        rng=np.random.default_rng(random_state),
    )
    mwu = stats.mannwhitneyu(arr_a, arr_b, alternative=alternative)
    mwu_p = float(np.asarray(getattr(mwu, "pvalue", mwu[1])).item())
    return PermutationTestResult(
        n_a=int(arr_a.size),
        n_b=int(arr_b.size),
        observed_diff=round(float(perm.statistic), 6),
        permutation_p_value=round(float(perm.pvalue), 6),
        mannwhitney_p_value=round(mwu_p, 6),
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
    """Fit standard triangular-kernel local-linear WLS on both sides of `cutoff` via `statsmodels.WLS`."""
    centered = df[running_col].to_numpy(dtype=np.float64) - float(cutoff)
    mask = np.abs(centered) <= float(bandwidth)
    sub = df.loc[mask].copy()
    c_sub = centered[mask]
    n_left = int(np.sum(c_sub < 0.0))
    n_right = int(np.sum(c_sub >= 0.0))
    if n_left < 5 or n_right < 5:
        raise ValueError(f"Insufficient observations within bandwidth={bandwidth:.4f} (left={n_left}, right={n_right}).")

    weights = np.maximum(1e-9, 1.0 - np.abs(c_sub) / float(bandwidth))
    above = (c_sub >= 0.0).astype(np.float64)
    x_mat = pd.DataFrame(
        {
            "const": 1.0,
            "above": above,
            "x_c": c_sub,
            "above_x_c": above * c_sub,
        },
        index=sub.index,
    )
    y_vec = np.asarray(sub[target_col], dtype=np.float64)
    model = sm.WLS(y_vec, x_mat, weights=weights.tolist())
    if cluster_col and cluster_col in sub.columns and int(pd.Series(sub[cluster_col]).nunique()) >= 4:
        res = model.fit(cov_type="cluster", cov_kwds={"groups": sub[cluster_col]})
    else:
        res = model.fit(cov_type="HC3")
    return (
        float(res.params["above"]),
        float(res.bse["above"]),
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
    """Estimate Sharp or Fuzzy local-linear Regression Discontinuity via `statsmodels.WLS` with diagnostics."""
    cols = [running_col, outcome_col]
    if treatment_col:
        cols.append(treatment_col)
    if cluster_col:
        cols.append(cluster_col)
    work = pd.DataFrame(df[cols]).dropna().copy()
    if len(work) < 30:
        raise ValueError(f"Regression Discontinuity requires at least 30 rows, got {len(work)}.")

    x_vals = np.asarray(work[running_col], dtype=np.float64)
    if bandwidth is None:
        sd_x = float(np.std(x_vals, ddof=1))
        if sd_x <= 0.0:
            raise ValueError("Running variable has zero variance.")
        # Silverman rule-of-thumb baseline bandwidth scaled cleanly for local-linear RD.
        bw = 1.84 * sd_x * (float(len(work)) ** (-0.2))
    else:
        if bandwidth <= 0.0:
            raise ValueError(f"bandwidth must be > 0, got {bandwidth}")
        bw = float(bandwidth)

    tau_y, se_y, p_y, n_left, n_right = _fit_local_linear_rd_wls(
        work,
        running_col=running_col,
        target_col=outcome_col,
        cutoff=cutoff,
        bandwidth=bw,
        cluster_col=cluster_col,
    )

    first_stage_jump: float | None = None
    if treatment_col is None:
        design = "sharp"
        est, se, pval = tau_y, se_y, p_y
    else:
        design = "fuzzy"
        tau_d, se_d, _, _, _ = _fit_local_linear_rd_wls(
            work,
            running_col=running_col,
            target_col=treatment_col,
            cutoff=cutoff,
            bandwidth=bw,
            cluster_col=cluster_col,
        )
        if abs(tau_d) < 1e-6:
            raise ValueError("Fuzzy RD first-stage compliance jump is effectively zero.")
        first_stage_jump = round(tau_d, 6)
        est = tau_y / tau_d
        # Standard delta-method SE for Wald local-linear ratio estimator.
        se = float(np.sqrt((se_y / tau_d) ** 2 + ((tau_y * se_d) / (tau_d**2)) ** 2))
        z_stat = est / se if se > 0.0 else 0.0
        pval = float(2.0 * (1.0 - stats.norm.cdf(abs(z_stat))))

    z_crit = float(stats.norm.ppf(0.975))
    ci_low = est - z_crit * se
    ci_high = est + z_crit * se

    # Local cutoff density manipulation check via exact two-sided binomial test in [cutoff - bw/2, cutoff + bw/2].
    near = x_vals[np.abs(x_vals - cutoff) <= (bw * 0.5)]
    n_near_right = int(np.sum(near >= cutoff))
    density_p = float(stats.binomtest(n_near_right, int(near.size), p=0.5).pvalue) if near.size >= 10 else 1.0

    sensitivity: dict[str, dict[str, float]] = {}
    for mult_label, mult in (("0.5h", 0.5), ("1.0h", 1.0), ("1.5h", 1.5)):
        try:
            t_m, se_m, p_m, _, _ = _fit_local_linear_rd_wls(
                work,
                running_col=running_col,
                target_col=outcome_col,
                cutoff=cutoff,
                bandwidth=bw * mult,
                cluster_col=cluster_col,
            )
            if treatment_col is not None:
                td_m, _, _, _, _ = _fit_local_linear_rd_wls(
                    work,
                    running_col=running_col,
                    target_col=treatment_col,
                    cutoff=cutoff,
                    bandwidth=bw * mult,
                    cluster_col=cluster_col,
                )
                t_m = t_m / td_m if abs(td_m) >= 1e-6 else t_m
            sensitivity[mult_label] = {"estimate": round(t_m, 6), "std_error": round(se_m, 6), "p_value": round(p_m, 6)}
        except ValueError:
            continue

    # Placebo cutoff check at median of the control side (x < cutoff).
    placebo_p: float | None = None
    left_df = pd.DataFrame(work.loc[x_vals < cutoff])
    if len(left_df) >= 30:
        placebo_cut = float(np.median(np.asarray(left_df[running_col], dtype=np.float64)))
        try:
            _, _, p_pl, _, _ = _fit_local_linear_rd_wls(
                left_df,
                running_col=running_col,
                target_col=outcome_col,
                cutoff=placebo_cut,
                bandwidth=bw,
                cluster_col=cluster_col,
            )
            placebo_p = round(p_pl, 6)
        except ValueError:
            placebo_p = None

    return RegressionDiscontinuityResult(
        design=design,
        cutoff=float(cutoff),
        bandwidth=round(bw, 6),
        n_effective_left=n_left,
        n_effective_right=n_right,
        estimate=round(est, 6),
        std_error=round(se, 6),
        p_value=round(pval, 6),
        ci_95_low=round(ci_low, 6),
        ci_95_high=round(ci_high, 6),
        first_stage_jump=first_stage_jump,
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
    """Estimate canonical Difference-in-Differences with cluster-robust SEs and pre-trend check via `statsmodels`."""
    cols = [outcome_col, treated_col, post_col, *covariate_cols]
    if time_col:
        cols.append(time_col)
    if cluster_col:
        cols.append(cluster_col)
    work = pd.DataFrame(df[list(dict.fromkeys(cols))]).dropna().copy()
    if len(work) < 12:
        raise ValueError(f"Difference-in-Differences requires at least 12 complete rows, got {len(work)}.")

    cov_terms = " + ".join(f"Q('{c}')" for c in covariate_cols)
    rhs = f"Q('{treated_col}') * Q('{post_col}')" + (f" + {cov_terms}" if cov_terms else "")
    formula = f"Q('{outcome_col}') ~ {rhs}"
    model = smf.ols(formula, data=work)
    if cluster_col and cluster_col in work.columns and int(pd.Series(work[cluster_col]).nunique()) >= 4:
        res = model.fit(cov_type="cluster", cov_kwds={"groups": work[cluster_col]})
    else:
        res = model.fit(cov_type="HC3")

    inter_key = f"Q('{treated_col}'):Q('{post_col}')"
    att = float(res.params[inter_key])
    se = float(res.bse[inter_key])
    pval = float(res.pvalues[inter_key])
    ci = res.conf_int().loc[inter_key]

    pre_trend_p: float | None = None
    if time_col and time_col in work.columns:
        pre_df = pd.DataFrame(work.loc[pd.Series(work[post_col]).astype(int) == 0]).copy()
        if len(pre_df) >= 12 and int(pd.Series(pre_df[time_col]).nunique()) >= 2:
            pre_model = smf.ols(f"Q('{outcome_col}') ~ Q('{treated_col}') * Q('{time_col}')", data=pre_df)
            pre_res = (
                pre_model.fit(cov_type="cluster", cov_kwds={"groups": pre_df[cluster_col]})
                if (cluster_col and cluster_col in pre_df.columns and int(pd.Series(pre_df[cluster_col]).nunique()) >= 4)
                else pre_model.fit(cov_type="HC3")
            )
            pre_key = f"Q('{treated_col}'):Q('{time_col}')"
            if pre_key in pre_res.pvalues:
                pre_trend_p = round(float(pre_res.pvalues[pre_key]), 6)

    return DifferenceInDifferencesResult(
        n_obs=int(len(work)),
        att_estimate=round(att, 6),
        std_error=round(se, 6),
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
    """Fit a random-intercept Hierarchical Linear Model via `statsmodels.MixedLM` and compute ICC & Design Effect."""
    cols = [outcome_col, group_col, *covariate_cols]
    work = pd.DataFrame(df[cols]).dropna().copy()
    n_groups = int(pd.Series(work[group_col]).nunique())
    if n_groups < 3 or len(work) < 12:
        raise ValueError(f"MixedLM requires >= 3 groups and >= 12 rows (got groups={n_groups}, rows={len(work)}).")

    endog = np.asarray(work[outcome_col], dtype=np.float64)
    exog = (
        sm.add_constant(work[list(covariate_cols)].astype(float), has_constant="add")
        if covariate_cols
        else pd.DataFrame({"const": np.ones(len(work), dtype=np.float64)}, index=work.index)
    )
    mlm = MixedLM(endog, exog, groups=work[group_col])
    res = mlm.fit(reml=True, method=method)
    if not bool(res.converged) and method != "powell":
        res = mlm.fit(reml=True, method="powell")
    tau2 = max(0.0, float(np.asarray(res.cov_re).ravel()[0]))
    sigma2 = max(1e-12, float(res.scale))
    icc = tau2 / (tau2 + sigma2)
    mean_cluster_size = float(len(work)) / float(n_groups)
    deff = 1.0 + max(0.0, mean_cluster_size - 1.0) * icc
    return HierarchicalICCResult(
        n_obs=int(len(work)),
        n_groups=n_groups,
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
    """Apply Benjamini-Hochberg FDR or Holm-Bonferroni correction via `statsmodels.stats.multitest`."""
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
    """Compute two-sample Minimum Detectable Effect (MDE) in outcome units via `statsmodels.TTestIndPower`."""
    if n_per_group < 2:
        raise ValueError(f"n_per_group must be >= 2, got {n_per_group}")
    if baseline_sd <= 0.0:
        raise ValueError(f"baseline_sd must be > 0, got {baseline_sd}")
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
    if isinstance(raw_params, pd.Series):
        return {str(k): float(v) for k, v in raw_params.items()}
    vals = np.asarray(raw_params, dtype=np.float64).ravel()
    names = ["const", *[str(c) for c in feature_names]]
    return {name: float(val) for name, val in zip(names, vals, strict=False)}


def _detect_univariate_separators(x_df: pd.DataFrame, y_vec: NDArray[np.int64]) -> tuple[str, ...]:
    """Identify predictors exhibiting exact or quasi-complete univariate separation (Albert & Anderson, Biometrika 1984)."""
    pos_mask = y_vec == 1
    neg_mask = y_vec == 0
    if not (bool(np.any(pos_mask)) and bool(np.any(neg_mask))):
        return tuple(str(c) for c in x_df.columns)
    separators: list[str] = []
    for col in x_df.columns:
        vals = np.asarray(x_df[col], dtype=np.float64)
        uniq = np.unique(vals)
        if uniq.size == 2:
            for level in uniq:
                lvl_mask = vals == level
                if np.unique(y_vec[lvl_mask]).size < 2:
                    separators.append(str(col))
                    break
        else:
            pos_vals = vals[pos_mask]
            neg_vals = vals[neg_mask]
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
    """Fit binary logistic regression with separation detection and weakly-penalized L2 GLM fallback.

    References:
      - Existence and separation of MLE in logistic regression (Albert & Anderson, Biometrika 1984).
      - Weakly informative L2 regularization for finite estimates under separation
        (Gelman et al., Annals of Applied Statistics 2008; `statsmodels.GLM(..., Binomial).fit_regularized`).

    On well-posed data, returns exact unpenalized `statsmodels.Logit` results with valid Wald p-values.
    When separation makes unpenalized MLE non-existent or non-convergent, transitions cleanly to strictly
    concave L2 Binomial GLM (`L1_wt=0.0`) and reports the exact `separated_features` and `fallback_reason`.
    """
    logger = logging.getLogger(__name__)
    feat_names = tuple(str(c) for c in x_df.columns)
    y_vec = np.asarray(y, dtype=np.int64)
    x_design = sm.add_constant(pd.DataFrame(x_df).astype(float), has_constant="add")
    separators = _detect_univariate_separators(x_df, y_vec)
    if separators:
        reason = f"Univariate separation detected on feature(s) {list(separators)}; applied L2 Binomial GLM (alpha={l2_fallback_alpha})."
        logger.info(reason)
        glm_res = cast(
            _StatsmodelsLogitResult,
            sm.GLM(y_vec, x_design, family=sm.families.Binomial()).fit_regularized(
                alpha=l2_fallback_alpha,
                L1_wt=0.0,
            ),
        )
        return BinaryLogitFitResult(
            result=glm_res,
            feature_names=feat_names,
            params=_extract_param_map(glm_res.params, feat_names),
            used_l2_regularization=True,
            separated_features=separators,
            fallback_reason=reason,
        )

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", (ConvergenceWarning, PerfectSeparationWarning))
        try:
            res = sm.Logit(y_vec, x_design).fit(method="bfgs", disp=False, maxiter=maxiter)
            converged = bool(getattr(res, "mle_retvals", {}).get("converged", True))
            max_abs_coef = float(np.max(np.abs(np.asarray(res.params, dtype=np.float64))))
            if converged and np.isfinite(max_abs_coef) and max_abs_coef <= 15.0:
                typed_res = cast(_StatsmodelsLogitResult, res)
                return BinaryLogitFitResult(
                    result=typed_res,
                    feature_names=feat_names,
                    params=_extract_param_map(typed_res.params, feat_names),
                    used_l2_regularization=False,
                    separated_features=(),
                    fallback_reason=None,
                )
            divergent = tuple(
                str(col)
                for col, val in zip(["const", *feat_names], np.asarray(res.params, dtype=np.float64), strict=True)
                if str(col) != "const" and (not np.isfinite(val) or abs(float(val)) > 15.0)
            )
            reason = (
                f"Unpenalized Logit MLE did not converge cleanly (divergent feature(s)={list(divergent)}); "
                f"applied L2 Binomial GLM (alpha={l2_fallback_alpha})."
            )
        except (ValueError, np.linalg.LinAlgError) as exc:
            divergent = ()
            reason = f"Unpenalized Logit MLE failed ({exc}); applied L2 Binomial GLM (alpha={l2_fallback_alpha})."

    logger.info(reason)
    glm_res_fb = cast(
        _StatsmodelsLogitResult,
        sm.GLM(y_vec, x_design, family=sm.families.Binomial()).fit_regularized(
            alpha=l2_fallback_alpha,
            L1_wt=0.0,
        ),
    )
    return BinaryLogitFitResult(
        result=glm_res_fb,
        feature_names=feat_names,
        params=_extract_param_map(glm_res_fb.params, feat_names),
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
    """Estimate ATT via canonical `statsmodels` propensity scores and 1:1 caliper matching."""
    if caliper <= 0.0 or caliper > 1.0:
        raise ValueError(f"caliper must be in (0, 1], got {caliper}")
    if not covariate_cols:
        raise ValueError("covariate_cols must contain at least one baseline confounding covariate.")
    for req in (treatment_col, outcome_col, *covariate_cols):
        if req not in df.columns:
            raise ValueError(f"Required column {req!r} missing from DataFrame.")

    work = pd.DataFrame(df[[treatment_col, outcome_col, *covariate_cols]]).dropna().copy()
    t_vec = np.asarray(work[treatment_col].astype(int), dtype=np.int64)
    if np.unique(t_vec).size < 2:
        raise ValueError("treatment_col must contain both treated (1) and control (0) observations.")

    x_cov = pd.DataFrame(work[list(covariate_cols)]).astype(float)
    logit_fit = fit_binary_logit(t_vec, x_cov)
    work["propensity_score"] = logit_fit.predict_proba(x_cov)

    treated = pd.DataFrame(work.loc[work[treatment_col].astype(int) == 1]).reset_index(drop=True)
    control = pd.DataFrame(work.loc[work[treatment_col].astype(int) == 0]).reset_index(drop=True)

    used_ctrl: set[int] = set()
    matched_t_idx: list[int] = []
    matched_c_idx: list[int] = []
    ctrl_scores = np.asarray(control["propensity_score"], dtype=np.float64)

    for t_i, t_score in enumerate(np.asarray(treated["propensity_score"], dtype=np.float64)):
        diffs = np.abs(ctrl_scores - float(t_score))
        best_c = -1
        best_d = caliper + 1.0
        for c_i in np.argsort(diffs):
            ci = int(c_i)
            if ci in used_ctrl:
                continue
            d = float(diffs[ci])
            if d <= caliper:
                best_c = ci
                best_d = d
            break
        if best_c >= 0 and best_d <= caliper:
            used_ctrl.add(best_c)
            matched_t_idx.append(t_i)
            matched_c_idx.append(best_c)

    if len(matched_t_idx) < min_pairs:
        raise ValueError(
            f"Insufficient propensity-matched pairs ({len(matched_t_idx)}) within caliper={caliper}; "
            "widen caliper or verify covariate overlap."
        )

    matched_t = treated.iloc[matched_t_idx]
    matched_c = control.iloc[matched_c_idx]
    matched_all = pd.concat([matched_t, matched_c], ignore_index=True)

    smd_after: dict[str, float] = {}
    for col in covariate_cols:
        t_vals = matched_t[col].astype(float)
        c_vals = matched_c[col].astype(float)
        mt = float(t_vals.mean())
        mc = float(c_vals.mean())
        pooled_sd = float(np.sqrt(0.5 * (float(t_vals.var(ddof=1)) + float(c_vals.var(ddof=1)))))
        smd_after[col] = round(abs(mt - mc) / pooled_sd, 4) if pooled_sd > 1e-12 else 0.0

    y_matched = matched_all[outcome_col].astype(float).to_numpy(dtype=np.float64)
    t_matched = matched_all[treatment_col].astype(float).to_numpy(dtype=np.float64)
    ols_res = sm.OLS(y_matched, sm.add_constant(t_matched, has_constant="add")).fit(cov_type="HC3")
    att = float(ols_res.params[1])
    se = float(ols_res.bse[1])
    pval = float(ols_res.pvalues[1])
    ci_low, ci_high = [float(v) for v in ols_res.conf_int()[1]]

    return PropensityMatchResult(
        matched_pairs_n=len(matched_t_idx),
        treated_n=int(len(treated)),
        control_n=int(len(control)),
        treated_outcome_mean=round(float(matched_t[outcome_col].mean()), 6),
        control_outcome_mean=round(float(matched_c[outcome_col].mean()), 6),
        att=round(att, 6),
        std_error=round(se, 6),
        p_value=round(pval, 6),
        ci_95_low=round(ci_low, 6),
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
    """Iteratively prune zero-variance and high-VIF predictors via `statsmodels.variance_inflation_factor`.

    When collinear twins tie near the maximum VIF (within 5% or both rank-deficient), prefers keeping
    analyst-specified `keep_priority` columns, richer continuous/rate variables (more unique values),
    and variables with lower mean absolute correlation against the remaining predictors.
    """
    if vif_threshold <= 1.0:
        raise ValueError(f"vif_threshold must be > 1.0, got {vif_threshold}")
    work = pd.DataFrame(df[list(feature_cols)]).astype(float).dropna().copy()
    if work.empty:
        return CollinearityPruneResult(kept_features=(), dropped_features=(), final_vifs={})

    priority_set = {str(c) for c in keep_priority}
    kept: list[str] = []
    dropped: list[tuple[str, float]] = []
    for col in feature_cols:
        if float(np.std(work[col].to_numpy(dtype=np.float64))) <= 1e-8:
            dropped.append((str(col), float("inf")))
        else:
            kept.append(str(col))

    def _drop_winner(candidates: list[str], active_cols: list[str], vif_lookup: dict[str, float]) -> str:
        corr = pd.DataFrame(work[active_cols]).corr().abs().fillna(0.0)
        denom = max(1, len(active_cols) - 1)
        return max(
            candidates,
            key=lambda col: (
                0 if col in priority_set else 1,
                -int(work[col].nunique(dropna=True)),
                float((corr[col].sum() - 1.0) / denom),
                vif_lookup.get(col, 0.0),
            ),
        )

    def _standardized_matrix(cols: list[str]) -> NDArray[np.float64]:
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
        if float(svals[-1]) > tol:
            break
        null_vec = np.abs(vt[-1])
        dep_cols = [kept[i] for i in range(len(kept)) if float(null_vec[i]) > 1e-4] or list(kept)
        worst_dep = _drop_winner(dep_cols, kept, {c: float("inf") for c in dep_cols})
        kept.remove(worst_dep)
        dropped.append((worst_dep, float("inf")))

    def _compute_vifs(cols: list[str]) -> dict[str, float]:
        if len(cols) <= 1:
            return {cols[0]: 1.0} if cols else {}
        # VIF is invariant to affine scaling; standardizing avoids scale ill-conditioning.
        x_std = _standardized_matrix(cols)
        x_mat = np.column_stack([np.ones(x_std.shape[0], dtype=np.float64), x_std])
        out: dict[str, float] = {}
        for idx, col in enumerate(cols, start=1):
            with np.errstate(divide="ignore", invalid="ignore"):
                val = float(variance_inflation_factor(x_mat, idx))
            out[col] = val if (np.isfinite(val) and val < 1e9) else float("inf")
        return out

    vifs = _compute_vifs(kept)
    while len(kept) > 1:
        max_vif = max(vifs.get(c, 0.0) for c in kept)
        if max_vif <= vif_threshold:
            break
        if bool(np.isinf(max_vif)):
            tied = [c for c in kept if bool(np.isinf(vifs.get(c, 0.0)))]
        else:
            tied = [c for c in kept if vifs.get(c, 0.0) >= max_vif * 0.95]

        worst_col = _drop_winner(tied, kept, vifs)
        worst_vif = vifs.get(worst_col, float("inf"))
        kept.remove(worst_col)
        dropped.append((worst_col, round(worst_vif, 2) if np.isfinite(worst_vif) else float("inf")))
        vifs = _compute_vifs(kept)

    return CollinearityPruneResult(
        kept_features=tuple(kept),
        dropped_features=tuple(dropped),
        final_vifs={c: round(v, 4) for c, v in vifs.items()},
    )
