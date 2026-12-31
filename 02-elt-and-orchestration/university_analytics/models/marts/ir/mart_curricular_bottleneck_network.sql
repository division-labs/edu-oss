{{ config(materialized='table', schema='gold') }}

-- Curricular Complexity & Bottleneck Network Mart (Heileman, Abdallah, Slim & Hickman, 2018).
-- Computes exact prerequisite DAG Blocking Factor, Delay Factor, and Structural Complexity joined with course DFW rates.

with recursive edges as (
    select
        prereq_course_code,
        dependent_course_code,
        program_family,
        is_corequisite
    from {{ ref('seed_course_prerequisites') }}
    where is_corequisite is false
),

nodes as (
    select prereq_course_code as course_code from edges
    union
    select dependent_course_code as course_code from edges
    union
    select distinct subject_code || '-' || course_number as course_code
    from {{ ref('mart_course_bottlenecks') }}
),

reach (src, dst, path_depth) as (
    select
        prereq_course_code as src,
        dependent_course_code as dst,
        1 as path_depth
    from edges
    union all
    select
        r.src,
        e.dependent_course_code as dst,
        r.path_depth + 1 as path_depth
    from reach as r
    inner join edges as e
        on r.dst = e.prereq_course_code
    where r.path_depth < 12
),

blocking as (
    select
        src as course_code,
        count(distinct dst) as blocking_factor,
        max(path_depth) as max_downstream_depth
    from reach
    group by 1
),

upstream as (
    select
        dst as course_code,
        max(path_depth) as max_upstream_depth
    from reach
    group by 1
),

course_perf as (
    select
        subject_code || '-' || course_number as course_code,
        max(course_title) as course_title,
        max(college_code) as college_code,
        max(dept_code) as dept_code,
        bool_or(is_gateway_course) as is_gateway_course,
        bool_or(is_developmental) as is_developmental,
        sum(enrollment_n) as total_enrollment_n,
        sum(dfw_n) as total_dfw_n,
        round(100.0 * sum(dfw_n) / nullif(sum(enrollment_n), 0), 2) as overall_dfw_rate_pct
    from {{ ref('mart_course_bottlenecks') }}
    group by 1
)

select
    n.course_code,
    cp.course_title,
    cp.college_code,
    cp.dept_code,
    coalesce(cp.is_gateway_course, false) as is_gateway_course,
    coalesce(cp.is_developmental, false) as is_developmental,
    coalesce(cp.total_enrollment_n, 0) as total_enrollment_n,
    coalesce(cp.total_dfw_n, 0) as total_dfw_n,
    coalesce(cp.overall_dfw_rate_pct, 0.0) as overall_dfw_rate_pct,
    coalesce(b.blocking_factor, 0) as blocking_factor,
    (1 + coalesce(u.max_upstream_depth, 0) + coalesce(b.max_downstream_depth, 0)) as delay_factor,
    (
        coalesce(b.blocking_factor, 0)
        + 1
        + coalesce(u.max_upstream_depth, 0)
        + coalesce(b.max_downstream_depth, 0)
    ) as structural_complexity,
    round(coalesce(cp.total_dfw_n, 0) * (1 + coalesce(b.blocking_factor, 0)), 1) as student_dfw_blocked_impact
from nodes as n
left join blocking as b
    on n.course_code = b.course_code
left join upstream as u
    on n.course_code = u.course_code
left join course_perf as cp
    on n.course_code = cp.course_code
