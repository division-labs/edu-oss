with yr_students as (
    select
        academic_year,
        canonical_person_id,
        ipeds_race_ethnicity_code,
        sex_code,
        case when career_code in ('GR', 'PB', 'LAW', 'MED') then 'GR' else 'UG' end
            as ipeds_student_level,
        max(case when enrollment_load_code = 'FT' then 1 else 0 end) as was_ft_any_term
    from {{ ref('int_student_term_cohort') }}
    where counts_in_census is TRUE
    group by 1, 2, 3, 4, 5
),

headcount_agg as (
    select
        academic_year,
        ipeds_student_level,
        ipeds_race_ethnicity_code,
        sex_code,
        case when was_ft_any_term = 1 then 'FT' else 'PT' end as full_time_part_time,
        count(distinct canonical_person_id) as unduplicated_12mo_headcount
    from yr_students
    group by 1, 2, 3, 4, 5
),

sch_by_level as (
    select
        academic_year,
        case when career_code in ('GR', 'PB', 'LAW', 'MED') then 'GR' else 'UG' end
            as ipeds_student_level,
        round(sum(fte_eligible_credits), 2) as annual_credit_hours,
        round(sum(fte_ipeds_e12_annual_contrib), 2) as ipeds_e12_fte
    from {{ ref('int_student_fte_metrics') }}
    group by 1, 2
)

select
    h.academic_year,
    h.ipeds_student_level,
    h.full_time_part_time,
    h.ipeds_race_ethnicity_code,
    h.sex_code,
    s.annual_credit_hours as level_total_annual_credit_hours,
    s.ipeds_e12_fte as level_ipeds_e12_fte,
    {{ ferpa_suppress_count('h.unduplicated_12mo_headcount') }} as headcount_12mo_suppressed,
    {{ ferpa_suppression_status('h.unduplicated_12mo_headcount') }} as suppression_status,
    '{{ invocation_id }}' as invocation_id
from headcount_agg as h
left join sch_by_level as s
    on
        h.academic_year = s.academic_year
        and h.ipeds_student_level = s.ipeds_student_level
