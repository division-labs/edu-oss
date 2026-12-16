select
    e.id as canvas_enrollment_id,
    e.sis_user_id as university_id,
    e.sis_course_id,
    e.sis_section_id,
    e.enrollment_state,
    e.total_activity_time,
    e.last_activity_at,
    e.last_attended_at,
    e.grades__current_score as current_score,
    e.grades__current_grade as current_grade,
    count(s.assignment_id) as sampled_assignments,
    sum(case when s.missing then 1 else 0 end) as missing_assignments,
    sum(case when s.late then 1 else 0 end) as late_assignments
from {{ source('raw_external', 'canvas_enrollments') }} as e
left join {{ source('raw_external', 'canvas_submissions') }} as s
    on
        e.sis_user_id = s.sis_user_id
        and e.sis_section_id = s.sis_section_id
group by 1, 2, 3, 4, 5, 6, 7, 8, 9, 10
