{{ config(materialized='table', schema='gold') }}

-- Federal Financial Value Transparency / Gainful Employment (34 CFR Part 668, Subparts Q & S).
-- Compares program-level Debt-to-Earnings (<= 8% annual or <= 20% discretionary over 150% HHS FPL)
-- and Earnings Premium (> state high-school-graduate median earnings from ACS B20004_003E).

{% set fvt_rate = var('fvt_ge_interest_rate', 0.065) %}

with home_institution as (
    select cast(ipeds_unitid as varchar) as home_unitid
    from {{ ref('seed_campuses') }}
    where is_main_campus is true
    order by campus_code asc
    limit 1
),

home_state_code as (
    select state_code
    from {{ ref('dim_geo_catchment') }}
    where miles_to_campus is not null
    order by miles_to_campus asc, county_fips asc
    limit 1
),

home_state as (
    select
        b.state_code,
        b.hs_grad_median_earnings,
        b.hhs_fpl_single_usd,
        b.fvt_discretionary_threshold_usd,
        b.federal_max_pell_award_usd
    from {{ ref('dim_state_higher_ed_benchmarks') }} as b
    inner join home_state_code as hsc
        on b.state_code = hsc.state_code
    order by b.state_code asc
    limit 1
),

campus_completions as (
    select
        program_code,
        plan_code,
        count(*) as campus_completions_n
    from {{ ref('stg_sis__completions') }}
    group by program_code, plan_code
),

program_benchmarks_dedup as (
    select
        pb.unitid,
        pb.cip_code_6,
        pb.credential_level,
        pb.credential_desc,
        pb.median_earnings_4yr,
        pb.median_debt,
        pb.completions_count
    from {{ ref('dim_program_earnings_benchmarks') }} as pb
    left join home_institution as hi
        on true
    qualify row_number() over (
        partition by pb.cip_code_6
        order by
            case when pb.unitid = hi.home_unitid then 0 else 1 end asc,
            pb.completions_count desc nulls last,
            pb.credential_level desc
    ) = 1
),

program_catalog as (
    select distinct
        program_code,
        plan_code,
        program_title,
        plan_title,
        college_code,
        dept_code,
        cip_code_6,
        ipeds_award_level_code
    from {{ ref('seed_program_plan_crosswalk') }}
    where
        cip_code_6 is not null
        and offering_status_code = 'ACTV'
),

scored as (
    select
        pc.program_code,
        pc.plan_code,
        pc.program_title,
        pc.plan_title,
        pc.college_code,
        pc.dept_code,
        pc.cip_code_6,
        pc.ipeds_award_level_code,
        pb.credential_level,
        pb.credential_desc,
        pb.median_earnings_4yr,
        pb.median_debt,
        pb.completions_count as scorecard_completions_n,
        hs.state_code as benchmark_state_code,
        hs.hs_grad_median_earnings as state_hs_grad_median_earnings,
        hs.fvt_discretionary_threshold_usd,
        lm.real_2025_median_wage as bls_regional_median_wage,
        lm.projected_growth_10yr_pct as bls_growth_10yr_pct,
        coalesce(cc.campus_completions_n, 0) as campus_completions_n,
        -- 34 CFR 668.403 amortization schedule: 10yr (<BA), 15yr (BA/MA), 20yr (Doctoral/First-Prof).
        case
            when coalesce(pb.credential_level, 3) >= 6 then 20
            when coalesce(pb.credential_level, 3) >= 3 then 15
            else 10
        end as amortization_years,
        round(
            case
                when coalesce(pb.median_debt, 0) <= 0 then 0.0
                when coalesce(pb.credential_level, 3) >= 6
                    then pb.median_debt * ({{ fvt_rate }} / (1.0 - power(1.0 + {{ fvt_rate }}, -20)))
                when coalesce(pb.credential_level, 3) >= 3
                    then pb.median_debt * ({{ fvt_rate }} / (1.0 - power(1.0 + {{ fvt_rate }}, -15)))
                else pb.median_debt * ({{ fvt_rate }} / (1.0 - power(1.0 + {{ fvt_rate }}, -10)))
            end,
            2
        ) as annual_loan_payment_usd,
        (pb.median_earnings_4yr - hs.fvt_discretionary_threshold_usd) as discretionary_income_usd,
        (pb.median_earnings_4yr - hs.hs_grad_median_earnings) as earnings_premium_usd
    from program_catalog as pc
    left join campus_completions as cc
        on pc.program_code = cc.program_code and pc.plan_code = cc.plan_code
    left join program_benchmarks_dedup as pb
        on pc.cip_code_6 = pb.cip_code_6
    left join {{ ref('dim_labor_market_cip') }} as lm
        on pc.cip_code_6 = lm.cip_code_6
    left join home_state as hs
        on true
)

select
    program_code,
    plan_code,
    program_title,
    plan_title,
    college_code,
    dept_code,
    cip_code_6,
    ipeds_award_level_code,
    credential_level,
    credential_desc,
    campus_completions_n,
    scorecard_completions_n,
    median_earnings_4yr,
    median_debt,
    amortization_years,
    annual_loan_payment_usd,
    benchmark_state_code,
    state_hs_grad_median_earnings,
    fvt_discretionary_threshold_usd,
    discretionary_income_usd,
    earnings_premium_usd,
    bls_regional_median_wage,
    bls_growth_10yr_pct,
    round(
        case
            when median_earnings_4yr > 0
                then 100.0 * annual_loan_payment_usd / cast(median_earnings_4yr as double)
        end,
        2
    ) as annual_de_ratio_pct,
    round(
        case
            when discretionary_income_usd > 0
                then 100.0 * annual_loan_payment_usd / cast(discretionary_income_usd as double)
        end,
        2
    ) as discretionary_de_ratio_pct,
    case
        when median_earnings_4yr is null or median_debt is null then null
        when (100.0 * annual_loan_payment_usd / nullif(cast(median_earnings_4yr as double), 0)) <= 8.0 then true
        when
            discretionary_income_usd > 0
            and (100.0 * annual_loan_payment_usd / cast(discretionary_income_usd as double)) <= 20.0
            then true
        else false
    end as passes_de_test,
    case
        when earnings_premium_usd is null then null
        when earnings_premium_usd > 0 then true
        else false
    end as passes_ep_test,
    case
        when median_earnings_4yr is null or state_hs_grad_median_earnings is null then 'INSUFFICIENT_DATA'
        when (
            (100.0 * annual_loan_payment_usd / nullif(cast(median_earnings_4yr as double), 0)) <= 8.0
            or (
                discretionary_income_usd > 0
                and (100.0 * annual_loan_payment_usd / cast(discretionary_income_usd as double)) <= 20.0
            )
        ) and earnings_premium_usd > 0 then 'PASS'
        when earnings_premium_usd <= 0 and not (
            (100.0 * annual_loan_payment_usd / nullif(cast(median_earnings_4yr as double), 0)) <= 8.0
            or (
                discretionary_income_usd > 0
                and (100.0 * annual_loan_payment_usd / cast(discretionary_income_usd as double)) <= 20.0
            )
        ) then 'FAIL_BOTH'
        when earnings_premium_usd <= 0 then 'FAIL_EP'
        else 'FAIL_DE'
    end as fvt_ge_status
from scored
