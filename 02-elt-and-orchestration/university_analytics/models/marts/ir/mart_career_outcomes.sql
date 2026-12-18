with grad_base as (
    select
        comp.person_id,
        comp.career_id,
        comp.award_term_code,
        comp.program_code,
        comp.plan_code,
        xw.college_code,
        xw.cip_code_6,
        ao.outcome_status_code,
        ao.is_in_field_employment,
        ao.annual_starting_salary_usd
    from {{ ref('stg_sis__completions') }} as comp
    left join {{ ref('seed_program_plan_crosswalk') }} as xw
        on
            comp.program_code = xw.program_code
            and comp.plan_code = xw.plan_code
            and coalesce(comp.subplan_code, '') = coalesce(xw.subplan_code, '')
            and xw.campus_code = '*'
    left join {{ ref('stg_outcomes__alumni') }} as ao
        on
            comp.person_id = ao.person_id
            and comp.career_id = ao.career_id
            and comp.award_term_code = ao.award_term_code
    where comp.is_primary_award is TRUE
),

agg as (
    select
        award_term_code,
        college_code,
        plan_code,
        cip_code_6,
        count(distinct person_id) as graduates_n,
        count(distinct case when outcome_status_code is not NULL then person_id end)
            as known_outcomes_n,
        count(
            distinct case
                when outcome_status_code in ('EMPLOYED_FT', 'EMPLOYED_PT', 'GRAD_SCHOOL', 'MILITARY', 'VOLUNTEER')
                    then person_id
            end
        ) as positive_outcomes_n,
        count(
            distinct case
                when outcome_status_code is not NULL and outcome_status_code <> 'NOT_SEEKING'
                    then person_id
            end
        ) as seeking_outcomes_denom_n,
        count(
            distinct case
                when outcome_status_code in ('EMPLOYED_FT', 'EMPLOYED_PT') and is_in_field_employment
                    then person_id
            end
        ) as in_field_employed_n,
        count(
            distinct case
                when outcome_status_code in ('EMPLOYED_FT', 'EMPLOYED_PT')
                    then person_id
            end
        ) as total_employed_n,
        count(case when outcome_status_code = 'EMPLOYED_FT' and annual_starting_salary_usd is not NULL then 1 end)
            as salary_n,
        quantile_cont(
            case when outcome_status_code = 'EMPLOYED_FT' then annual_starting_salary_usd end,
            0.50
        ) as median_ft_salary_raw
    from grad_base
    group by 1, 2, 3, 4
)

select
    award_term_code,
    college_code,
    plan_code,
    cip_code_6,
    {{ ferpa_suppress_count('graduates_n') }} as graduates_n_suppressed,
    {{ ferpa_suppress_count('known_outcomes_n') }} as known_outcomes_n_suppressed,
    {{ ferpa_suppression_status('graduates_n') }} as suppression_status,
    case
        when graduates_n >= 10
            then round(100.0 * known_outcomes_n / graduates_n, 2)
    end as knowledge_rate_pct,
    case
        when seeking_outcomes_denom_n >= 10
            then round(100.0 * positive_outcomes_n / seeking_outcomes_denom_n, 2)
    end as career_outcomes_rate_pct,
    case
        when total_employed_n >= 10
            then round(100.0 * in_field_employed_n / total_employed_n, 2)
    end as in_field_employment_pct,
    case
        when salary_n >= 10 then round(median_ft_salary_raw, 2)
    end as median_starting_salary_usd_suppressed
from agg
