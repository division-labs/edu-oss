"""Cleanroom verification for Pandera contracts, Lifelines survival, canonical assessment, context ML & Mermaid."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pandera.errors as pa_errors
import pyarrow.parquet as pq
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (
    REPO_ROOT,
    REPO_ROOT / "02-elt-and-orchestration" / "ingestion",
    REPO_ROOT / "04-bi-and-analytics" / "ml",
    REPO_ROOT / "modules" / "public-collector",
):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from context_dependent_ml import (
    generate_admissions_counterfactuals,
    simulate_aid_yield_what_if,
    train_aid_yield_elasticity_model,
    train_transfer_momentum_model,
)
from higher_ed_assessment import (
    adjust_multiple_comparisons,
    compute_minimum_detectable_effect,
    prune_collinear_features_vif,
    run_cox_proportional_hazards,
    run_difference_in_differences,
    run_hierarchical_icc,
    run_kaplan_meier_survival,
    run_permutation_test,
    run_regression_discontinuity,
)
from pandera_contracts import (
    build_daily_retention_scores_schema,
    compile_canonical_entity_schema,
    compile_public_source_schema,
    validate_ml_feature_dataframe,
)
from student_retention_lifecycle_xgboost import (
    ADM_GEO_OPTIONAL_FEATURES,
    resolve_stage_features,
    resolve_stage_for_days_into_term,
    write_daily_retention_scores_partition,
)


def test_dynamic_pandera_contracts_canonical_public_and_zero_pii() -> None:
    """Verify Pandera schemas compile dynamically from canonical_entities.yaml, public_collector & GovernanceManifest."""
    # 1. Dynamic Bronze entity schema compiled from contracts/canonical_entities.yaml.
    term_schema = compile_canonical_entity_schema("sis_student_term_record")
    assert "person_id" in term_schema.columns
    assert "term_code" in term_schema.columns
    bad_pk_df = pd.DataFrame([{"person_id": None, "career_id": 1, "term_code": "20253"}])
    with pytest.raises((pa_errors.SchemaError, pa_errors.SchemaErrors)):
        term_schema.validate(bad_pk_df)

    # 2. Dynamic L1_Public schema compiled from public_collector.contracts.PUBLIC_SOURCE_SCHEMAS.
    acs_schema = compile_public_source_schema("census_acs5")
    assert "zcta" in acs_schema.columns
    with pytest.raises((pa_errors.SchemaError, pa_errors.SchemaErrors)):
        acs_schema.validate(pd.DataFrame([{"wrong_col": 1}]))

    # 3. ML feature validator enforces bounds and blocks direct PII columns dynamically.
    ok_ml = pd.DataFrame([{"student_key": "abc", "first_term_gpa": 3.4}])
    validated = validate_ml_feature_dataframe(ok_ml, required_columns=("student_key", "first_term_gpa"), bounds={"first_term_gpa": (0.0, 4.0)})
    assert len(validated) == 1

    with pytest.raises((pa_errors.SchemaError, pa_errors.SchemaErrors)):
        validate_ml_feature_dataframe(
            pd.DataFrame([{"student_key": "abc", "first_term_gpa": 4.9}]),
            required_columns=("student_key", "first_term_gpa"),
            bounds={"first_term_gpa": (0.0, 4.0)},
        )

    with pytest.raises((pa_errors.SchemaError, pa_errors.SchemaErrors)):
        validate_ml_feature_dataframe(
            pd.DataFrame([{"student_key": "abc", "first_term_gpa": 3.2, "ssn": "123-45-6789"}]),
            required_columns=("student_key", "first_term_gpa"),
        )

    # 4. Daily retention scores schema rejects out-of-range probabilities and invalid stage keys.
    daily_schema = build_daily_retention_scores_schema()
    with pytest.raises((pa_errors.SchemaError, pa_errors.SchemaErrors)):
        daily_schema.validate(
            pd.DataFrame(
                [
                    {
                        "score_date": "2026-09-15",
                        "term_code": "20263",
                        "days_into_term": 20,
                        "stage_key": "invalid_stage",
                        "student_key": "k1",
                        "predicted_attrition_prob": 1.25,
                        "prob_delta_7d": None,
                        "risk_tier": "HIGH",
                        "top_shap_drivers": "{}",
                        "model_version": "v1",
                    }
                ]
            )
        )


def test_lifelines_survival_and_canonical_higher_ed_assessment_methods() -> None:
    """Verify textbook Lifelines survival, SciPy permutation/bootstrap, and Statsmodels RD, DiD, HLM/ICC & FDR/MDE."""
    rng = np.random.default_rng(2026)

    # 1. Lifelines Kaplan-Meier + Cox PH on right-censored student stop-out cohorts.
    n = 600
    is_pell = rng.binomial(1, 0.45, n)
    risk_score = rng.normal(0.0, 1.0, n)
    rate = 0.08 * np.exp(0.65 * is_pell + 0.85 * risk_score)
    true_time = rng.exponential(1.0 / rate)
    censor_time = rng.uniform(2.0, 6.0, n)
    observed_dur = np.minimum(true_time, censor_time)
    event_obs = (true_time <= censor_time).astype(int)
    surv_df = pd.DataFrame(
        {
            "duration_terms": observed_dur,
            "stopped_out": event_obs,
            "pell_group": np.where(is_pell == 1, "Pell", "Non-Pell"),
            "is_pell": is_pell,
            "risk_score": risk_score,
        }
    )

    km = run_kaplan_meier_survival(surv_df, duration_col="duration_terms", event_col="stopped_out", group_col="pell_group")
    assert len(km.groups) == 2
    assert km.logrank_p_value is not None and km.logrank_p_value < 0.01

    cox = run_cox_proportional_hazards(
        surv_df,
        duration_col="duration_terms",
        event_col="stopped_out",
        covariate_cols=("is_pell", "risk_score"),
    )
    assert cox.concordance_index > 0.65
    assert cox.hazard_ratios["risk_score"] > 1.5
    assert cox.p_values["risk_score"] < 0.001

    # 2. Permutation test + bootstrap CI on skewed small cohorts.
    a = rng.exponential(1.0, 22) + 1.2
    b = rng.exponential(1.0, 22)
    perm = run_permutation_test(a, b, n_resamples=2000, random_state=42)
    assert perm.observed_diff > 0.5
    assert perm.permutation_p_value < 0.01
    assert perm.bootstrap_ci_95_low > 0.0

    # 3. Sharp & Fuzzy local-linear Regression Discontinuity around GPA = 2.0 cutoff.
    n_rd = 1600
    gpa = rng.uniform(1.0, 3.0, n_rd)
    above = (gpa >= 2.0).astype(float)
    y_sharp = 0.55 + 0.15 * (gpa - 2.0) + 0.18 * above + rng.normal(0.0, 0.08, n_rd)
    rd_df = pd.DataFrame({"gpa": gpa, "retained": y_sharp})
    sharp_res = run_regression_discontinuity(rd_df, running_col="gpa", outcome_col="retained", cutoff=2.0, bandwidth=0.45)
    assert sharp_res.design == "sharp"
    assert 0.12 <= sharp_res.estimate <= 0.24
    assert sharp_res.p_value < 0.001
    assert sharp_res.cutoff_density_p_value > 0.01
    assert {"0.5h", "1.0h", "1.5h"}.issubset(sharp_res.bandwidth_sensitivity.keys())

    # Fuzzy RD with ~70% compliance jump and true LATE = +0.25.
    comply = rng.binomial(1, np.where(gpa >= 2.0, 0.85, 0.15))
    y_fuzzy = 0.50 + 0.12 * (gpa - 2.0) + 0.25 * comply + rng.normal(0.0, 0.08, n_rd)
    fuzzy_df = pd.DataFrame({"gpa": gpa, "treated": comply, "retained": y_fuzzy})
    fuzzy_res = run_regression_discontinuity(
        fuzzy_df,
        running_col="gpa",
        outcome_col="retained",
        treatment_col="treated",
        cutoff=2.0,
        bandwidth=0.50,
    )
    assert fuzzy_res.design == "fuzzy"
    assert fuzzy_res.first_stage_jump is not None and fuzzy_res.first_stage_jump > 0.55
    assert 0.15 <= fuzzy_res.estimate <= 0.35
    assert fuzzy_res.p_value < 0.001

    # 4. Difference-in-Differences with parallel pre-trends and cluster SEs.
    did_rows = []
    for dept_i in range(16):
        treated = 1 if dept_i < 8 else 0
        dept_fe = rng.normal(0.0, 0.05)
        for t in (0, 1, 2, 3):
            post = 1 if t >= 2 else 0
            for _ in range(15):
                y = 0.70 + dept_fe + 0.02 * t + 0.10 * treated * post + rng.normal(0.0, 0.06)
                did_rows.append({"dept": f"D{dept_i}", "term": t, "treated": treated, "post": post, "pass_rate": y})
    did_res = run_difference_in_differences(
        pd.DataFrame(did_rows),
        outcome_col="pass_rate",
        treated_col="treated",
        post_col="post",
        time_col="term",
        cluster_col="dept",
    )
    assert 0.06 <= did_res.att_estimate <= 0.14
    assert did_res.p_value < 0.001
    assert did_res.parallel_trends_p_value is not None and did_res.parallel_trends_p_value > 0.05

    # 5. Hierarchical Linear Model (HLM & ICC) on strongly section-clustered grades.
    hlm_rows = []
    for sec in range(25):
        sec_eff = rng.normal(0.0, 0.6)
        for _ in range(20):
            hlm_rows.append({"section_id": f"SEC_{sec}", "grade_pts": 2.8 + sec_eff + rng.normal(0.0, 0.5)})
    icc_res = run_hierarchical_icc(pd.DataFrame(hlm_rows), outcome_col="grade_pts", group_col="section_id")
    assert icc_res.icc > 0.35
    assert icc_res.design_effect > 5.0

    # 6. BH-FDR multiple-testing adjustment & Minimum Detectable Effect.
    rejected, adj_p = adjust_multiple_comparisons([0.001, 0.012, 0.045, 0.25, 0.70], method="fdr_bh", alpha=0.05)
    assert rejected[0] is True and rejected[-1] is False
    assert adj_p[0] <= adj_p[1] <= adj_p[-1]
    assert compute_minimum_detectable_effect(200, baseline_sd=0.5) < compute_minimum_detectable_effect(30, baseline_sd=0.5)

    # 7. Iterative VIF collinearity pruning (exact rank-deficiency + near-collinear pair + principled tie-breaking).
    x_ft = rng.binomial(1, 0.7, 300).astype(float)
    x_n_courses = rng.choice([3.0, 4.0, 5.0], size=300)
    x_dfw_n = rng.integers(0, 3, size=300).astype(float)
    x_dfw_rate = x_dfw_n / x_n_courses
    x_gpa = np.clip(rng.normal(3.0, 0.5, 300), 1.0, 4.0)
    vif_df = pd.DataFrame(
        {
            "is_full_time": x_ft,
            "attempted_credits": 9.0 + 6.0 * x_ft,  # Exact linear combination (VIF = inf)
            "eot_dfw_n": x_dfw_n,
            "eot_dfw_rate": x_dfw_rate,  # Richer continuous rate twin
            "term_gpa": x_gpa,
            "const_zero": np.zeros(300),
        }
    )
    vif_res = prune_collinear_features_vif(
        vif_df,
        ("is_full_time", "attempted_credits", "eot_dfw_n", "eot_dfw_rate", "term_gpa", "const_zero"),
        vif_threshold=10.0,
        keep_priority=("attempted_credits",),
    )
    assert "const_zero" not in vif_res.kept_features
    assert "attempted_credits" in vif_res.kept_features and "is_full_time" not in vif_res.kept_features
    assert "eot_dfw_rate" in vif_res.kept_features and "eot_dfw_n" not in vif_res.kept_features
    assert all(v <= 10.0 for v in vif_res.final_vifs.values())


def test_context_dependent_ml_daily_retention_store_and_mermaid_extension(tmp_path: Path) -> None:
    """Verify adm geo retirement, append-only daily retention scores, Transfer Momentum, Aid Yield & VSCodium Mermaid."""
    # 1. Context-dependent feature retirement: ACS/RUCA features appear ONLY in `adm`, never in `cen`/`mid`/`eot`.
    cols_with_geo = ["is_transfer", "hs_gpa", *ADM_GEO_OPTIONAL_FEATURES]
    assert "miles_to_campus" in resolve_stage_features("adm", cols_with_geo)
    for later_stage in ("cen", "mid", "eot"):
        later_feats = resolve_stage_features(later_stage, cols_with_geo)
        assert not set(ADM_GEO_OPTIONAL_FEATURES).intersection(later_feats)

    assert resolve_stage_for_days_into_term(0) == "adm"
    assert resolve_stage_for_days_into_term(14) == "cen"
    assert resolve_stage_for_days_into_term(45) == "mid"
    assert resolve_stage_for_days_into_term(100) == "eot"

    # 2. Append-only Hive-partitioned daily retention scores + 7-day probability delta.
    day1_df = pd.DataFrame(
        [
            {"student_key": "s1", "predicted_attrition_prob": 0.22, "top_shap_drivers": '{"term_gpa": -0.1}'},
            {"student_key": "s2", "predicted_attrition_prob": 0.61, "top_shap_drivers": '{"eot_dfw_rate": 0.4}'},
        ]
    )
    day8_df = pd.DataFrame(
        [
            {"student_key": "s1", "predicted_attrition_prob": 0.34, "top_shap_drivers": '{"midterm_dfw_rate": 0.2}'},
            {"student_key": "s2", "predicted_attrition_prob": 0.55, "top_shap_drivers": '{"midterm_dfw_rate": 0.3}'},
        ]
    )
    p1 = write_daily_retention_scores_partition(
        day1_df, term_code="20263", score_date="2026-09-10", days_into_term=15, model_version="v1", base_export_dir=tmp_path
    )
    p2 = write_daily_retention_scores_partition(
        day8_df, term_code="20263", score_date="2026-09-17", days_into_term=22, model_version="v1", base_export_dir=tmp_path
    )
    assert p1.is_file() and p2.is_file()
    out2 = pq.read_table(p2).to_pandas().set_index("student_key")
    assert out2.loc["s1", "stage_key"] == "mid"
    assert pytest.approx(float(out2.loc["s1", "prob_delta_7d"]), abs=1e-5) == 0.12
    assert pytest.approx(float(out2.loc["s2", "prob_delta_7d"]), abs=1e-5) == -0.06

    # 3. Transfer Momentum & Aid Price-Elasticity models (Pandera + output_margin Platt + Fairlearn).
    rng = np.random.default_rng(77)
    n = 800
    att = rng.uniform(18.0, 60.0, n)
    acc = att * rng.uniform(0.65, 1.0, n)
    app = acc * rng.uniform(0.55, 1.0, n)
    gpa1 = np.clip(rng.normal(2.85, 0.7, n), 0.2, 4.0)
    logit_p = -2.2 + 3.2 * (app / att) + 1.6 * (gpa1 - 2.5)
    persisted = (rng.random(n) < (1.0 / (1.0 + np.exp(-logit_p)))).astype(int)
    xfer_df = pd.DataFrame(
        {
            "credits_attempted": att,
            "credits_accepted": acc,
            "credits_applied_to_degree": app,
            "first_term_gpa": gpa1,
            "persisted_next_fall": persisted,
            "pell_group": np.where(rng.random(n) < 0.45, "Pell", "Non-Pell"),
        }
    )
    tm_rep = train_transfer_momentum_model(xfer_df)
    assert tm_rep.roc_auc > 0.65
    assert 0.0 <= tm_rep.ece <= 0.25

    grant_k = rng.uniform(0.0, 14.0, n)
    sticker_k = rng.uniform(18.0, 32.0, n)
    net_price_k = np.maximum(1.0, sticker_k - grant_k)
    hs_gpa = np.clip(rng.normal(3.3, 0.45, n), 1.8, 4.0)
    dist = rng.exponential(80.0, n)
    in_state = rng.binomial(1, 0.7, n).astype(float)
    yield_logit = -0.3 + 0.14 * grant_k - 0.11 * net_price_k + 0.4 * (hs_gpa - 3.0) - 0.004 * dist + 0.5 * in_state
    enrolled = (rng.random(n) < (1.0 / (1.0 + np.exp(-yield_logit)))).astype(int)
    aid_df = pd.DataFrame(
        {
            "institutional_grant_k": grant_k,
            "net_price_k": net_price_k,
            "hs_gpa": hs_gpa,
            "distance_miles": dist,
            "is_in_state": in_state,
            "enrolled": enrolled,
            "pell_group": np.where(rng.random(n) < 0.4, "Pell", "Non-Pell"),
        }
    )
    aid_rep = train_aid_yield_elasticity_model(aid_df)
    assert aid_rep.roc_auc > 0.70
    assert aid_rep.grant_marginal_effect_per_unit > 0.0
    assert aid_rep.net_price_elasticity < 0.0

    # 3b. Portfolio-level Admissions Aid What-If NTR simulation (baseline -> +$2k -> +$5k grants).
    what_if = simulate_aid_yield_what_if(aid_df, grant_deltas=(0.0, 2.0, 5.0))
    assert len(what_if) == 3
    assert what_if[0].incremental_enrolled_n == 0.0
    assert what_if[1].expected_enrolled_n > what_if[0].expected_enrolled_n
    assert what_if[2].expected_enrolled_n > what_if[1].expected_enrolled_n

    # 3c. Individual actionable `dice-ml` counterfactuals with immutable-trait locking & budget bounds.
    low_yield_admits = aid_df[aid_df["enrolled"] == 0].head(2)[
        ["institutional_grant_k", "net_price_k", "hs_gpa", "distance_miles", "is_in_state"]
    ].copy()
    cf_summary = generate_admissions_counterfactuals(
        aid_df,
        low_yield_admits,
        features_to_vary=("institutional_grant_k", "net_price_k"),
        permitted_range={"institutional_grant_k": [0.0, 20.0], "net_price_k": [0.0, 35.0]},
        total_cfs=2,
    )
    assert cf_summary.total_counterfactuals_generated >= 2
    assert cf_summary.immutable_preserved is True
    assert set(cf_summary.immutable_features_locked) == {"distance_miles", "hs_gpa", "is_in_state"}
    assert "institutional_grant_k" in cf_summary.median_feature_deltas

    # Attempting to vary explicitly locked immutable traits must fail closed with ValueError.
    with pytest.raises(ValueError, match="Immutable features"):
        generate_admissions_counterfactuals(
            aid_df,
            low_yield_admits,
            features_to_vary=("hs_gpa",),
            immutable_features=("hs_gpa", "distance_miles", "is_in_state"),
        )

    # 4. VSCodium Mermaid preview extension declared in deploy/vscodium.Dockerfile.
    vsc_df = (REPO_ROOT / "deploy" / "vscodium.Dockerfile").read_text(encoding="utf-8")
    assert "bierner.markdown-mermaid" in vsc_df
