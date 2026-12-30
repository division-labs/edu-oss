{{ config(materialized='table', schema='gold') }}

-- Academic Program Portfolio Metrics Mart.
-- Exposes transparent enrollment demand, completion, DFW, faculty workload, net tuition context, and labor-market metrics
-- without opaque hardcoded quadrant labels so institutional leadership applies campus-specific policy thresholds.

with program_enrollment as (
    select
        t.academic_year,
        p.college_code,
        p.dept_code,
        p.program_code,
        p.plan_code,
        p.cip_code_6,
        count(distinct p.person_id) as headcount_n,
        round(sum(tr.attempted_credits), 2) as sch_total
    from {{ ref('int_program_plan_stack_ranked') }} as p
    inner join {{ sis_source('ref_terms') }} as t
        on p.term_code = t.term_code
    inner join {{ ref('stg_sis__term_records') }} as tr
        on p.person_id = tr.person_id and p.career_id = tr.career_id and p.term_code = tr.term_code
    where p.cip_code_6 is not null
    group by 1, 2, 3, 4, 5, 6
),

program_completions as (
    select
        t.academic_year,
        c.program_code,
        c.plan_code,
        count(*) as completions_n
    from {{ ref('stg_sis__completions') }} as c
    inner join {{ sis_source('ref_terms') }} as t
        on c.award_term_code = t.term_code
    group by 1, 2, 3
),

dept_workload as (
    select
        t.academic_year,
        fw.college_code,
        fw.dept_code,
        round(sum(fw.total_attributed_sch), 2) as dept_attributed_sch,
        round(sum(fw.total_section_workload_fte), 2) as dept_workload_fte,
        round(avg(fw.avg_section_dfw_rate_pct), 2) as dept_avg_dfw_rate_pct
    from {{ ref('mart_faculty_workload') }} as fw
    inner join {{ sis_source('ref_terms') }} as t
        on fw.term_code = t.term_code
    group by 1, 2, 3
),

with_yoy as (
    select
        pe.academic_year,
        pe.college_code,
        pe.dept_code,
        pe.program_code,
        pe.plan_code,
        pe.cip_code_6,
        pe.headcount_n,
        pe.sch_total,
        lag(pe.headcount_n) over (
            partition by pe.program_code, pe.plan_code
            order by pe.academic_year asc
        ) as prior_yr_headcount_n
    from program_enrollment as pe
)

select
    y.academic_year,
    y.college_code,
    y.dept_code,
    y.program_code,
    y.plan_code,
    y.cip_code_6,
    fvt.program_title,
    fvt.plan_title,
    y.headcount_n,
    y.prior_yr_headcount_n,
    y.sch_total,
    dw.dept_avg_dfw_rate_pct,
    lm.soc_code,
    lm.soc_title,
    lm.regional_employment as bls_regional_employment,
    lm.projected_growth_10yr_pct as bls_growth_10yr_pct,
    lm.real_2025_median_wage as bls_real_2025_median_wage,
    fvt.median_earnings_4yr as scorecard_median_earnings_4yr,
    fvt.median_debt as scorecard_median_debt,
    fvt.fvt_ge_status,
    coalesce(pc.completions_n, 0) as completions_n,
    {{ ferpa_suppress_count('y.headcount_n') }} as headcount_n_suppressed,
    round(
        100.0 * (y.headcount_n - y.prior_yr_headcount_n) / nullif(y.prior_yr_headcount_n, 0),
        2
    ) as yoy_headcount_growth_pct,
    round(dw.dept_attributed_sch / nullif(dw.dept_workload_fte, 0.0), 1) as dept_sch_per_faculty_fte
from with_yoy as y
left join program_completions as pc
    on y.academic_year = pc.academic_year and y.program_code = pc.program_code and y.plan_code = pc.plan_code
left join dept_workload as dw
    on y.academic_year = dw.academic_year and y.college_code = dw.college_code and y.dept_code = dw.dept_code
left join {{ ref('dim_labor_market_cip') }} as lm
    on y.cip_code_6 = lm.cip_code_6
left join {{ ref('mart_fvt_ge_readiness') }} as fvt
    on y.program_code = fvt.program_code and y.plan_code = fvt.plan_code and y.cip_code_6 = fvt.cip_code_6
