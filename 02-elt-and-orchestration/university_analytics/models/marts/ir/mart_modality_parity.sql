{{ config(materialized='table', schema='gold') }}

-- Modality & Location Parity Mart (HLC Criteria 3.A / 4.C and SACSCOC Standards 10.6 / 10.7).
-- Disaggregates course success, DFW, and GPA across delivery modality and campus location against In-Person baselines.

with enrolled as (
    select
        term_code,
        class_campus_code,
        college_code,
        course_level_code,
        person_id,
        credit_hours_billed,
        is_dfw,
        counts_as_earned,
        counts_in_gpa,
        effective_grade_points,
        coalesce(upper(instructional_method_code), 'IN_PERSON') as delivery_mode
    from {{ ref('stg_sis__enrollments') }}
    where
        counts_in_census is true
        and is_primary_component is true
),

grouped as (
    select
        term_code,
        class_campus_code,
        college_code,
        course_level_code,
        delivery_mode,
        count(*) as enrollment_n,
        count(distinct person_id) as distinct_students_n,
        round(sum(credit_hours_billed), 2) as total_sch,
        sum(case when is_dfw then 1 else 0 end) as dfw_n,
        round(100.0 * avg(case when is_dfw then 1.0 else 0.0 end), 2) as dfw_rate_pct,
        round(100.0 * avg(case when not is_dfw then 1.0 else 0.0 end), 2) as pass_rate_pct,
        round(avg(case when counts_in_gpa then effective_grade_points end), 3) as avg_grade_points
    from enrolled
    group by 1, 2, 3, 4, 5
),

in_person_baseline as (
    select
        term_code,
        college_code,
        course_level_code,
        round(100.0 * sum(dfw_n) / nullif(sum(enrollment_n), 0), 2) as in_person_dfw_rate_pct,
        round(
            sum(avg_grade_points * enrollment_n) / nullif(sum(case when avg_grade_points is not null then enrollment_n else 0 end), 0),
            3
        ) as in_person_avg_grade_points
    from grouped
    where delivery_mode in ('INPR', 'IN_PERSON', 'FACE_TO_FACE', 'F2F', 'TR', 'P')
    group by 1, 2, 3
)

select
    g.term_code,
    g.class_campus_code,
    g.college_code,
    g.course_level_code,
    g.delivery_mode,
    g.enrollment_n,
    g.distinct_students_n,
    g.total_sch,
    g.dfw_n,
    g.dfw_rate_pct,
    g.pass_rate_pct,
    g.avg_grade_points,
    b.in_person_dfw_rate_pct,
    b.in_person_avg_grade_points,
    {{ ferpa_suppress_count('g.enrollment_n') }} as enrollment_n_suppressed,
    round(g.dfw_rate_pct - b.in_person_dfw_rate_pct, 2) as dfw_gap_vs_in_person_pp,
    round(g.avg_grade_points - b.in_person_avg_grade_points, 3) as gpa_gap_vs_in_person
from grouped as g
left join in_person_baseline as b
    on
        g.term_code = b.term_code
        and g.college_code = b.college_code
        and g.course_level_code = b.course_level_code
