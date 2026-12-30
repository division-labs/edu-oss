{{ config(materialized='table', schema='silver') }}

select
    state_fips,
    state_code,
    hs_grad_median_earnings,
    hhs_fpl_single_usd,
    fvt_discretionary_threshold_usd,
    federal_max_pell_award_usd,
    wiche_hs_grads_base_yr,
    wiche_hs_grads_proj_10yr,
    wiche_hs_grads_pct_change_10yr,
    data_vintage
from {{ source('raw_public', 'state_higher_ed_benchmarks') }}
