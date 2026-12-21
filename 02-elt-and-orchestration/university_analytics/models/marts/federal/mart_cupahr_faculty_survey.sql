-- CUPA-HR Faculty in Higher Education Salary & Benchmark Survey
with fac_base as (
    select
        rt.academic_year,
        fa.primary_college_code,
        fa.primary_dept_code,
        fa.rank_code,
        fa.tenure_status_code,
        fa.is_adjunct,
        fa.person_id,
        fa.fte_allocation,
        fa.salary_9mo_equated
    from {{ ref('stg_sis__faculty_appointments') }} as fa
    inner join {{ sis_source('ref_terms') }} as rt
        on fa.term_code = rt.term_code
    where
        fa.term_code like '%3'
        and fa.ipeds_hr_category = 'INSTRUCTION'
),

agg as (
    select
        academic_year,
        primary_college_code,
        primary_dept_code,
        rank_code,
        tenure_status_code,
        is_adjunct,
        count(distinct person_id) as faculty_n,
        round(sum(fte_allocation), 2) as appointed_fte,
        avg(salary_9mo_equated) as mean_salary_raw,
        quantile_cont(salary_9mo_equated, 0.50) as median_salary_raw
    from fac_base
    group by 1, 2, 3, 4, 5, 6
)

select
    academic_year,
    primary_college_code,
    primary_dept_code,
    rank_code,
    tenure_status_code,
    is_adjunct,
    appointed_fte,
    {{ ferpa_suppress_count('faculty_n') }} as faculty_n_suppressed,
    {{ ferpa_suppression_status('faculty_n') }} as suppression_status,
    {{ ferpa_suppress_value('round(mean_salary_raw, 2)', 'faculty_n') }}
        as mean_salary_9mo_equated_suppressed,
    {{ ferpa_suppress_value('round(median_salary_raw, 2)', 'faculty_n') }}
        as median_salary_9mo_equated_suppressed,
    '{{ invocation_id }}' as invocation_id
from agg
