with section_sch as (
    select
        e.term_code,
        e.crn,
        e.college_code,
        e.dept_code,
        count(*) as enrolled_n,
        sum(e.credit_hours_billed) as section_sch,
        avg(case when e.is_dfw then 1.0 else 0.0 end) as section_dfw_rate
    from {{ ref('stg_sis__enrollments') }} as e
    where
        e.counts_in_census is TRUE
        and e.is_primary_component is TRUE
    group by 1, 2, 3, 4
),

inst_alloc as (
    select
        si.term_code,
        ss.college_code,
        ss.dept_code,
        si.person_id as instructor_id,
        fa.tenure_status_code,
        fa.is_adjunct,
        sum(si.workload_fte) as assigned_workload_fte,
        sum(ss.section_sch * (si.responsibility_pct / 100.0)) as attributed_sch,
        avg(ss.section_dfw_rate) as avg_instructor_dfw_rate
    from {{ ref('stg_sis__section_instructors') }} as si
    inner join section_sch as ss
        on si.term_code = ss.term_code and si.crn = ss.crn
    left join {{ ref('stg_sis__faculty_appointments') }} as fa
        on si.person_id = fa.person_id and si.term_code = fa.term_code
    group by 1, 2, 3, 4, 5, 6
),

agg as (
    select
        term_code,
        college_code,
        dept_code,
        count(distinct instructor_id) as faculty_n,
        round(sum(assigned_workload_fte), 2) as total_section_workload_fte,
        round(sum(attributed_sch), 2) as total_attributed_sch,
        count(
            distinct case when tenure_status_code in ('TEN', 'TT') then instructor_id end
        ) as tenured_tt_n,
        count(distinct case when is_adjunct is TRUE then instructor_id end) as adjunct_n,
        round(100.0 * avg(avg_instructor_dfw_rate), 2) as avg_section_dfw_rate_pct
    from inst_alloc
    group by 1, 2, 3
)

select
    term_code,
    college_code,
    dept_code,
    total_section_workload_fte,
    total_attributed_sch,
    avg_section_dfw_rate_pct,
    {{ ferpa_suppress_count('faculty_n') }} as faculty_n_suppressed,
    {{ ferpa_suppression_status('faculty_n') }} as suppression_status,
    round(total_attributed_sch / nullif(total_section_workload_fte, 0), 2) as sch_per_workload_fte,
    {{ ferpa_suppress_value('round(100.0 * tenured_tt_n / faculty_n, 2)', 'faculty_n') }}
        as pct_tenured_or_tt,
    {{ ferpa_suppress_value('round(100.0 * adjunct_n / faculty_n, 2)', 'faculty_n') }}
        as pct_adjunct
from agg
