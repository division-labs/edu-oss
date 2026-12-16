with sch as (
    select
        term_code,
        class_campus_code,
        sum(sch_by_class_campus) as total_sch
    from {{ ref('mart_course_bottlenecks') }}
    group by 1, 2
)

select
    ct.term_code,
    ct.snapshot_type,
    ct.snapshot_version,
    ct.is_official_filing,
    ct.student_campus_code,
    ct.unduplicated_headcount as headcount_by_student_campus,
    coalesce(sch.total_sch, 0) as sch_by_class_campus
from {{ ref('mart_census_control_totals') }} as ct
left join sch
    on
        ct.term_code = sch.term_code
        and ct.student_campus_code = sch.class_campus_code
where ct.snapshot_type = 'census'
