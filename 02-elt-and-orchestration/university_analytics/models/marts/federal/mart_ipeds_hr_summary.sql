with agg as (
    select
        term_code,
        primary_college_code,
        ipeds_hr_category,
        rank_code,
        tenure_status_code,
        is_adjunct,
        count(distinct person_id) as faculty_n,
        round(sum(fte_allocation), 2) as appointed_fte,
        avg(salary_9mo_equated) as avg_salary_9mo_raw
    from {{ ref('stg_sis__faculty_appointments') }}
    group by 1, 2, 3, 4, 5, 6
)

select
    term_code,
    primary_college_code,
    ipeds_hr_category,
    rank_code,
    tenure_status_code,
    is_adjunct,
    appointed_fte,
    {{ ferpa_suppress_count('faculty_n') }} as faculty_n_suppressed,
    {{ ferpa_suppression_status('faculty_n') }} as suppression_status,
    {{ ferpa_suppress_value('round(avg_salary_9mo_raw, 2)', 'faculty_n') }}
        as avg_salary_9mo_equated_suppressed
from agg
