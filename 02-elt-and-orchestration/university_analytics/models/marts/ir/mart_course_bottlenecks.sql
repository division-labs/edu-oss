select
    term_code,
    class_campus_code,
    college_code,
    dept_code,
    subject_code,
    course_number,
    course_title,
    is_gateway_course,
    is_developmental,
    count(*) as enrollment_n,
    sum(credit_hours_billed) as sch_by_class_campus,
    sum(case when is_dfw then 1 else 0 end) as dfw_n,
    round(100.0 * avg(case when is_dfw then 1 else 0 end), 2) as dfw_rate_pct
from {{ ref('stg_sis__enrollments') }}
where
    counts_in_census is TRUE
    and is_primary_component is TRUE
group by 1, 2, 3, 4, 5, 6, 7, 8, 9
